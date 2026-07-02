"""Segmentation Proxy — internal mechanics (illustrative).

The proxy sits between the source system and Synerise. By the time the proxy
runs, the source system has already:

  * imported the promotion set into Synerise with ``targetSegment = null``
    (the promotions exist, but target nobody yet),
  * transformed the *same* set into **promotion segmentation rules** — one row
    per promotion: a promotion ``code`` plus the audience-defining attributes,
  * handed those rules to this proxy.

This module is everything the proxy does with those rules. It mirrors steps
[5]–[9] of the flow diagram:

  [5] analyse each row  → build one audience QUERY per row
      dedup identical queries → the set of UNIQUE queries
  [6] (option) if the unique queries exceed a threshold → ALERT (but continue)
  [7] for each unique query → create a Synerise SEGMENT, receive its UUID
  [8] attach that UUID back onto every row that shares the query
  [9] build the ``/promotion/batch`` payload that enriches each promotion with
      ``targetType = SEGMENT``, ``targetSegment = [<uuid>]``

Why the query model looks the way it does
------------------------------------------
Synerise segment filters can't freely express ``(a OR b) AND (c OR d)`` because
of operator-precedence / parenthesis rules. But that same audience *is* exactly

    attribute_A IN [a, b]  AND  attribute_B IN [c, d]

which needs no parentheses — just AND between array conditions. So a query here
is a **list of conditions joined by AND**, and each condition matches one
attribute against an **array of values (IN)**. Multiple values inside one
attribute are the only place "OR" lives, and it is array membership.

The whole module is pure and dependency-free (only the stdlib) so it can be
read top-to-bottom as documentation of the proxy's behaviour.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

# If a run produces more unique queries than this, the proxy raises an alert and
# keeps going (step [6 - option]). Each unique query becomes one Synerise
# segment, so this is really a guard on how many segments a single batch creates.
UNIQUE_QUERY_ALERT_THRESHOLD = 100

# A cell means "no condition on this attribute" when it is empty or this marker.
ALL_CUSTOMERS = "all customers"

# Values inside one attribute cell are separated by this (e.g. "SP,RJ").
DEFAULT_SEP = ","


# --------------------------------------------------------------------------- #
# Query model
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Condition:
    """One attribute matched against an array of values with IN semantics.

    ``param`` is the Synerise attribute name (used verbatim), ``values`` is the
    array the attribute must be IN. Conditions are always AND-ed together.
    """

    param: str
    values: tuple[str, ...]

    @property
    def pretty(self) -> str:
        return f"{self.param} IN [{', '.join(self.values)}]"


@dataclass
class Query:
    """An audience: a list of conditions joined by AND (empty = all customers)."""

    conditions: list[Condition] = field(default_factory=list)

    @property
    def is_all_customers(self) -> bool:
        return not self.conditions

    @property
    def pretty(self) -> str:
        if self.is_all_customers:
            return ALL_CUSTOMERS
        return " AND ".join(c.pretty for c in self.conditions)

    @property
    def signature(self) -> tuple:
        """Canonical, order-independent identity of the query.

        Two rows describe the *same* audience — and therefore must collapse to
        one segment — regardless of the order their attributes/values appear in.
        "SP,RJ" and "RJ,SP" share a signature; so do rows that fill the same
        columns in a different order.
        """
        return tuple(sorted((c.param, tuple(sorted(c.values))) for c in self.conditions))


def _split(cell: Any, sep: str = DEFAULT_SEP) -> list[str]:
    """Split a raw cell into trimmed, non-empty array members."""
    return [part.strip() for part in str(cell).split(sep) if part.strip()]


def _is_all_customers(cell: Any) -> bool:
    text = str(cell or "").strip().lower()
    return text == "" or text == ALL_CUSTOMERS


def build_row_query(
    row: dict[str, Any], attribute_columns: Iterable[str], sep: str = DEFAULT_SEP
) -> Query:
    """[5a] Turn one rule row into a query, skipping null (all-customers) columns."""
    conditions: list[Condition] = []
    for column in attribute_columns:
        cell = row.get(column, "")
        if _is_all_customers(cell):
            continue
        values = _split(cell, sep)
        if values:
            conditions.append(Condition(param=column, values=tuple(values)))
    return Query(conditions=conditions)


# --------------------------------------------------------------------------- #
# Segment payload (real Synerise shape) + simulated creation
# --------------------------------------------------------------------------- #
def build_segment_payload(name: str, query: Query) -> dict[str, Any]:
    """The exact POST body sent to ``/analytics/profiles/segmentations``.

    The filter only needs the FLAT ``expressions`` stream (ATTRIBUTE nodes
    interleaved with AND OPERATOR nodes); Synerise rebuilds the nested tree.
    Each IN condition is a STRING_ARRAY constraint whose value is a JSON array.
    """
    expressions: list[dict[str, Any]] = []
    for idx, cond in enumerate(query.conditions):
        if idx > 0:
            expressions.append({"type": "OPERATOR", "name": "", "logic": "AND"})
        expressions.append(
            {
                "type": "ATTRIBUTE",
                "name": "",
                "matching": True,
                "attribute": {
                    "expressions": [
                        {
                            "constraint": {
                                "type": "STRING_ARRAY",
                                "logic": "IN",
                                "value": {"type": "CONSTANT", "constant": list(cond.values)},
                            },
                            "attribute": {"type": "PARAM", "param": cond.param},
                        }
                    ]
                },
            }
        )
    return {
        "name": name,
        "description": "",
        "analysis": {
            "title": name,
            "description": "",
            "segments": [
                {
                    "title": name,
                    "description": "",
                    "filter": {"matching": True, "expressions": expressions},
                }
            ],
        },
    }


def simulated_segment_uuid(query: Query, name: str = "") -> str:
    """Deterministic UUID-shaped id derived from the query signature.

    Stands in for the real ``POST .../segmentations`` response so the demo runs
    offline. Deterministic on purpose: the same audience always yields the same
    id across reruns, which makes the dedup story easy to see. ``name`` is unused
    here (the simulator needs no name) but kept for a uniform callback signature.
    To run live, pass a ``create_segment`` that actually calls Synerise — see
    README → "Wiring to a live Synerise".
    """
    digest = hashlib.sha1(repr(query.signature).encode("utf-8")).hexdigest()
    return f"{digest[:8]}-{digest[8:12]}-{digest[12:16]}-{digest[16:20]}-{digest[20:32]}"


# --------------------------------------------------------------------------- #
# The pipeline
# --------------------------------------------------------------------------- #
@dataclass
class UniqueQuery:
    """One distinct audience the batch needs, plus the promotions that share it."""

    number: int  # 1-based, first-seen order — drives the segment name suffix
    query: Query
    member_codes: list[str] = field(default_factory=list)
    segment_name: str = ""
    segment_uuid: str = ""

    @property
    def payload(self) -> dict[str, Any]:
        return build_segment_payload(self.segment_name, self.query)


@dataclass
class EnrichedRow:
    """A rule row after the proxy attached its segment (step [8])."""

    code: str
    query: Query
    segment_uuid: str  # "" for all-customers rows (nothing to target)


@dataclass
class ProxyResult:
    """Everything the pipeline produced, one field per diagram stage."""

    rows: list[EnrichedRow]
    unique_queries: list[UniqueQuery]
    all_customers_codes: list[str]
    alert: str | None  # set when the unique-query threshold is exceeded

    def promotion_batch_payload(self) -> dict[str, Any]:
        """[9] Body of ``POST /promotion/batch`` that enriches each promotion.

        Only rows that resolved to a segment are enriched; all-customers rows
        keep ``targetSegment = null`` (they already target everyone).
        """
        promotions = [
            {
                "code": r.code,
                "targetType": "SEGMENT",
                "targetSegment": [r.segment_uuid],
            }
            for r in self.rows
            if r.segment_uuid
        ]
        return {"promotions": promotions}


def run(
    rows: list[dict[str, Any]],
    attribute_columns: Iterable[str],
    *,
    code_column: str = "code",
    name_prefix: str = "promo",
    sep: str = DEFAULT_SEP,
    create_segment: Callable[[Query, str], str] = simulated_segment_uuid,
    alert_threshold: int = UNIQUE_QUERY_ALERT_THRESHOLD,
) -> ProxyResult:
    """Run the full proxy pipeline over a set of promotion segmentation rules.

    ``create_segment(query, name)`` returns a segment UUID. It defaults to the
    offline simulator; pass a function that calls Synerise to run for real.
    """
    attribute_columns = list(attribute_columns)

    # [5] Analyse each row and dedup identical queries into unique ones. First
    #     appearance decides the number/order, so names are stable and readable.
    by_signature: dict[tuple, UniqueQuery] = {}
    all_customers_codes: list[str] = []
    row_query: dict[str, Query] = {}

    for row in rows:
        code = str(row.get(code_column, "")).strip()
        query = build_row_query(row, attribute_columns, sep)
        row_query[code] = query

        if query.is_all_customers:
            all_customers_codes.append(code)
            continue

        sig = query.signature
        if sig not in by_signature:
            by_signature[sig] = UniqueQuery(number=len(by_signature) + 1, query=query)
        by_signature[sig].member_codes.append(code)

    unique_queries = list(by_signature.values())

    # [6 - option] More unique queries than the guard allows → alert, don't stop.
    alert = None
    if len(unique_queries) > alert_threshold:
        alert = (
            f"{len(unique_queries)} unique queries exceed the threshold of "
            f"{alert_threshold} — this batch will create that many segments."
        )

    # [7] Create one segment per unique query and remember its UUID.
    for uq in unique_queries:
        uq.segment_name = f"{name_prefix}_{uq.number:02d}"
        uq.segment_uuid = create_segment(uq.query, uq.segment_name)

    # [8] Attach the segment UUID back onto every row that shares its query.
    sig_to_uuid = {uq.query.signature: uq.segment_uuid for uq in unique_queries}
    enriched = [
        EnrichedRow(
            code=code,
            query=query,
            segment_uuid="" if query.is_all_customers else sig_to_uuid[query.signature],
        )
        for code, query in row_query.items()
    ]

    return ProxyResult(
        rows=enriched,
        unique_queries=unique_queries,
        all_customers_codes=all_customers_codes,
        alert=alert,
    )
