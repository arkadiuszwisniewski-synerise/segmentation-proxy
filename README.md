# Segmentation Proxy

An **illustrative** local app that shows the internal mechanics of the
Segmentation Proxy — the layer that sits between the **source system** and
**Synerise** and turns a set of promotions into audience-targeted promotions.

It runs offline: segment creation is *simulated* (deterministic UUIDs), but every
payload the app shows is the real Synerise API shape. Point it at a live
workspace when you want to (see [Wiring to a live Synerise](#wiring-to-a-live-synerise)).

> Throughout this document, **source system** means the system of record for
> promotions (also called the *root system*) — the system that imports the
> promotions into Synerise before the proxy runs.

---

## Where the proxy fits

```
  SOURCE SYSTEM                    SEGMENTATION PROXY                      SYNERISE
 ┌───────────────┐   rules    ┌─────────────────────────────┐   POST    ┌───────────────┐
 │ promotion set │──────────► │ [5] analyse rows            │  batch    │ promotions    │
 │               │            │     → build unique queries  │ ────────► │  with defined │
 │ imported with │            │ [6] alert if > N queries    │           │  segmentations│
 │ targetSegment │            │ [7] create 1 segment/query  │           │               │
 │   = null      │            │ [8] attach UUIDs to rows    │           │   ✓ DONE      │
 └───────────────┘            │ [9] POST /promotion/batch   │           └───────────────┘
                              └─────────────────────────────┘
```

Before the proxy runs, two things have already happened:

1. The source system has imported every promotion into Synerise
   **with `targetSegment = null`** — the promotions exist, but target nobody.
2. The *promotion segmentation rules* have been derived — one row per
   promotion, with the audience-defining attributes.

The proxy takes those rules and does the rest (steps **[5]–[9]** below).

---

## Getting the rules into the proxy

The proxy's input is a **rules file** — one row per promotion: the promotion
`code` plus its audience-defining attributes (`sample_rules.csv` shows the
shape). The source system can produce this file in two ways.

### Option A — the source system generates the file directly

The source system produces **two artifacts** in one run:

1. **Promotions import** — the promotions are imported into Synerise with
   `targetSegment = null`.
2. **Segmentation-rules file** — one row per promotion, handed to the proxy
   for processing.

### Option B — the rules travel inside the promotion payload

Simpler on the source-system side: it performs **only the import**, and the
rules ride along inside each promotion. The proxy then extracts them.

1. The source system imports the promotions to Synerise, embedding the rules
   in each promotion payload's `params`:

   ```json
   "params": {
     "segmentationRules": [
       { "state": "A,B,C" },
       { "dna": "cosmetics" }
     ]
   }
   ```

2. The proxy fetches the newly imported promotions with
   [`GET /promotions/diff`](https://hub.synerise.com/api-reference/loyalty-and-engagement#tag/Promotions/operation/ViewBusinessProfilePromotionsDiff),
   passing the import timestamp so only the **new** promotions are returned.

3. The proxy builds the rules file from those payloads: **column 1 is the
   promotion `code`**; the following columns come from parsing
   `params.segmentationRules`. Promotions where `segmentationRules` is `[]`,
   `null`, or absent are skipped — they get no segment.

> **Demo scope.** This app is demonstration-level and starts *after* the rules
> file exists. It covers the situation where either **(a)** the source system
> generated the file (Option A), or **(b)** Option B was used and the file has
> **already been parsed** out of the promotion set. The fetch-and-parse part of
> Option B (steps 2–3 above) is **not** implemented here.

---

## What the proxy does — steps [5]–[9]

| Step  | What happens | In the code |
|-------|--------------|-------------|
| **[5]** | Each rule row becomes an **AND-of-IN query**. Identical queries collapse to one via a canonical, order-independent signature (`north,south` ≡ `south,north`). | `build_row_query`, `Query.signature` |
| **[6]** | If the batch produces more **unique queries** than the threshold (default 100), raise an **ALERT** and continue — each unique query is one segment. | `run(..., alert_threshold=...)` |
| **[7]** | Create **one segment per unique query** in Synerise; keep its UUID. Deduping first means a promotion targeting `north` and another targeting `north` create **one** segment, not two. | `build_segment_payload`, `create_segment` |
| **[8]** | Attach the segment UUID back onto **every** row that shares that query. | `run` → `EnrichedRow` |
| **[9]** | Build `POST /promotion/batch` that enriches each promotion with `targetType = SEGMENT`, `targetSegment = [<uuid>]`. | `ProxyResult.promotion_batch_payload` |

### Why the query model looks like this

Synerise segment filters can't freely express `(a OR b) AND (c OR d)` because of
operator-precedence rules. But that audience *is exactly*:

```
attribute_A IN [a, b]  AND  attribute_B IN [c, d]
```

So a query is a **list of conditions joined by AND**, and each condition matches
one attribute against an **array of values (IN)**. Multiple values inside one
attribute are the only "OR", expressed as array membership. No parentheses needed.

---

## Run it locally

Requires Python 3.9+.

```bash
# from this folder
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

streamlit run app.py
```

Streamlit opens `http://localhost:8501` in your browser.

Then:

1. Edit the **rules table** (or load a CSV — `sample_rules.csv` is included).
2. Watch each step render live: unique queries, created segments, attached
   UUIDs, and the final `/promotion/batch` payload.
3. Expand **"Inspect the segment payload"** to see the exact Synerise API body.
4. Download the enrichment payload as JSON.

The included `sample_rules.csv` is designed to show the mechanics: 6 promotions
collapse to **3** unique queries (two dedup pairs), and one all-customers row
creates no segment.

---

## Files

| File | Purpose |
|------|---------|
| `proxy.py` | The mechanics, pure and dependency-free. Reads top-to-bottom as a spec. |
| `app.py` | Streamlit walkthrough — one section per diagram step. |
| `synerise.py` | Minimal API client (auth + create segmentation) for optional live mode. |
| `sample_rules.csv` | Example rules with intentional duplicates. |
| `requirements.txt` | `streamlit`, `pandas`, `requests`. |

---

## Wiring to a live Synerise

**In the app.** Paste an API key into the **Synerise connection** panel in the
sidebar. The key is kept only in the browser session — never written to disk or
logged. With a key set, step **[7]** shows a **"Create segments live"** button;
until you press it the app stays offline with simulated UUIDs. (Creation is
gated behind that button on purpose: Streamlit reruns the whole script on every
interaction, so segments must never be created on an incidental rerun.)

**In code.** The pipeline is decoupled from the API. `proxy.run()` takes a
`create_segment(query, name)` callback returning a segment UUID; it defaults to
the offline simulator. To create real segments, pass one backed by the included
`synerise.py` client:

```python
import proxy as P
import synerise

token = synerise.authenticate(api_key)  # API key → Bearer JWT

def create_real_segment(query: P.Query, name: str) -> str:
    return synerise.create_segmentation(token, P.build_segment_payload(name, query))

result = P.run(rows, ATTRIBUTE_COLUMNS, create_segment=create_real_segment)
send_to_synerise(result.promotion_batch_payload())  # POST /promotion/batch
```

`synerise.py` implements the API-key → JWT exchange
(`POST /uauth/v2/auth/login/profile`) and `POST /analytics/profiles/segmentations`.
See the [Synerise API docs](https://api.synerise.com) for the full contract.

> **Note.** This app is for demonstration. It shows *what* the proxy does and the
> shape of what it sends — it is not the production service.
