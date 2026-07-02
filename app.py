"""Segmentation Proxy — a walkthrough of the proxy's internal mechanics.

Run from the workspace root:
    .venv/bin/streamlit run SegmentationProxy/app.py

This is an *illustrative* app. It takes a table of promotion segmentation rules
(what the source system hands the proxy) and walks through exactly what the proxy
does with them — analysing rows, deduping into unique queries, creating one
segment per unique query, and enriching each promotion with its segment UUID.

Segment creation is simulated offline (deterministic UUIDs) so the demo runs
without a Synerise key, but every payload shown is the real API shape.
"""

from __future__ import annotations

import json

import pandas as pd
import streamlit as st

import proxy as P

# Attribute columns that define an audience. The column name IS the Synerise
# attribute param, sent verbatim. Edit this list to match the real workspace.
ATTRIBUTE_COLUMNS = [
    "region",
    "purchase_habit",
    "age_bracket",
    "gender",
]
CODE_COLUMN = "code"
ALL_COLUMNS = [CODE_COLUMN, *ATTRIBUTE_COLUMNS]

st.set_page_config(page_title="Segmentation Proxy — mechanics", layout="wide")


# --------------------------------------------------------------------------- #
# Seed data
# --------------------------------------------------------------------------- #
def _seed_df() -> pd.DataFrame:
    """A small set of rules with intentional duplicates and one all-customers row."""
    rows = [
        {CODE_COLUMN: "PROMO-1001", "region": "north,south", "purchase_habit": "frequent"},
        {CODE_COLUMN: "PROMO-1002", "region": "south,north", "purchase_habit": "frequent"},  # dup of 1001
        {CODE_COLUMN: "PROMO-1003", "region": "north"},
        {CODE_COLUMN: "PROMO-1004", "age_bracket": "18-24", "gender": "F"},
        {CODE_COLUMN: "PROMO-1005", "region": "north"},  # dup of 1003
        {CODE_COLUMN: "PROMO-1006"},  # all customers — no segment
    ]
    df = pd.DataFrame(rows)
    for col in ALL_COLUMNS:
        if col not in df.columns:
            df[col] = ""
    return df[ALL_COLUMNS].fillna("")


if "df" not in st.session_state:
    st.session_state["df"] = _seed_df()


# --------------------------------------------------------------------------- #
# Header
# --------------------------------------------------------------------------- #
st.title("Segmentation Proxy")
st.caption(
    "The layer between the **source system** and **Synerise**. The source system "
    "has already imported the promotions with `targetSegment = null` and derived the "
    "*segmentation rules* below. This app shows what the proxy does next — "
    "steps **[5]–[9]** of the flow."
)

with st.sidebar:
    st.header("Configuration")
    prefix = st.text_input("Segment name prefix", value="promo")
    threshold = st.number_input(
        "Unique-query alert threshold",
        min_value=1,
        value=P.UNIQUE_QUERY_ALERT_THRESHOLD,
        help="If a batch produces more unique queries than this, the proxy "
        "raises an alert and continues (step [6 - option]).",
    )
    st.divider()
    st.markdown(
        "**Attribute columns** (each becomes a Synerise attribute param):\n\n"
        + "\n".join(f"- `{c}`" for c in ATTRIBUTE_COLUMNS)
    )
    st.divider()
    upload = st.file_uploader("Load rules CSV", type=["csv"])
    if upload is not None and st.button("Import CSV"):
        df = pd.read_csv(upload, dtype=str).fillna("")
        for col in ALL_COLUMNS:
            if col not in df.columns:
                df[col] = ""
        st.session_state["df"] = df[ALL_COLUMNS]
        st.rerun()


# --------------------------------------------------------------------------- #
# Input · Promotion segmentation rules
# --------------------------------------------------------------------------- #
st.subheader("Input · Promotion segmentation rules")
st.caption(
    "One row per promotion: a `code` plus audience attributes. In a cell, "
    "`A,B` means *attribute IN [A, B]*; an empty cell means *no condition*. "
    "A row with no conditions is **all customers**."
)
edited = st.data_editor(
    st.session_state["df"],
    num_rows="dynamic",
    use_container_width=True,
    hide_index=True,
    key="editor",
)

rows = edited.fillna("").to_dict("records")
result = P.run(
    rows,
    ATTRIBUTE_COLUMNS,
    code_column=CODE_COLUMN,
    name_prefix=prefix,
    alert_threshold=int(threshold),
)

st.divider()


# --------------------------------------------------------------------------- #
# [5] Analyse each row → build a query, dedup into unique queries
# --------------------------------------------------------------------------- #
st.subheader("[5] Analyse each row · build unique queries")
st.caption(
    "Each row becomes an AND-of-IN **query**. Identical queries collapse by a "
    "canonical signature — `SP,RJ` and `RJ,SP` are the same audience, so they "
    "share one query."
)

per_row = pd.DataFrame(
    {
        "code": r.code,
        "query": r.query.pretty,
        "→ unique query #": (
            "—"
            if r.query.is_all_customers
            else next(
                uq.number for uq in result.unique_queries
                if uq.query.signature == r.query.signature
            )
        ),
    }
    for r in result.rows
)
st.dataframe(per_row, hide_index=True, use_container_width=True)

n_rows = len(result.rows)
n_unique = len(result.unique_queries)
n_all = len(result.all_customers_codes)
st.markdown(
    f"**{n_rows}** rows → **{n_unique}** unique quer{'y' if n_unique == 1 else 'ies'}"
    + (f"  ·  **{n_all}** all-customers row(s) skipped" if n_all else "")
)

# [6 - option] Alert if too many unique queries.
if result.alert:
    st.warning(f"⚠️ ALERT [6] — {result.alert}")


# --------------------------------------------------------------------------- #
# [7] For each unique query, create a segment
# --------------------------------------------------------------------------- #
st.subheader("[7] Create one segment per unique query")
st.caption(
    "Each unique query is created once in Synerise and returns a UUID. "
    "*(Simulated here — deterministic UUID from the query signature.)*"
)
st.dataframe(
    pd.DataFrame(
        {
            "#": uq.number,
            "segment name": uq.segment_name,
            "segment UUID": uq.segment_uuid,
            "query": uq.query.pretty,
            "shared by": ", ".join(uq.member_codes),
        }
        for uq in result.unique_queries
    ),
    hide_index=True,
    use_container_width=True,
)

if result.unique_queries:
    with st.expander("Inspect the segment payload (real Synerise API shape)"):
        pick = st.selectbox(
            "Unique query",
            result.unique_queries,
            format_func=lambda uq: f"{uq.segment_name} — {uq.query.pretty}",
        )
        st.code(json.dumps(pick.payload, indent=2, ensure_ascii=False), language="json")


# --------------------------------------------------------------------------- #
# [8] Attach segment UUIDs back onto each row
# --------------------------------------------------------------------------- #
st.subheader("[8] Attach segment UUIDs to each promotion")
st.caption(
    "Every row gets the UUID of its query's segment. Rows sharing a query share "
    "the same UUID; all-customers rows get none."
)
st.dataframe(
    pd.DataFrame(
        {
            "code": r.code,
            "query": r.query.pretty,
            "targetSegment": r.segment_uuid or "— (all customers, stays null)",
        }
        for r in result.rows
    ),
    hide_index=True,
    use_container_width=True,
)


# --------------------------------------------------------------------------- #
# [9] Enrich promotions · POST /promotion/batch
# --------------------------------------------------------------------------- #
st.subheader("[9] Enrich promotions · POST /promotion/batch")
st.caption(
    "The proxy pushes the resolved segments back onto the existing promotions "
    "(imported earlier with `targetSegment = null`). This is the final body."
)
payload = result.promotion_batch_payload()
st.markdown(
    f"**{len(payload['promotions'])}** promotion(s) enriched"
    + (f"  ·  **{n_all}** left as all-customers" if n_all else "")
)
st.code(json.dumps(payload, indent=2, ensure_ascii=False), language="json")
st.download_button(
    "⬇ Download /promotion/batch payload (JSON)",
    data=json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8"),
    file_name="promotion_batch.json",
    mime="application/json",
)

st.divider()
st.caption(
    "Result in Synerise: the promotion set — imported with `targetSegment = "
    "null` — now carries defined segmentations. **DONE.**"
)
