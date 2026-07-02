# Segmentation Proxy

An **illustrative** local app that shows the internal mechanics of the
Segmentation Proxy — the layer that sits between the **source system** and
**Synerise** and turns a set of promotions into audience-targeted promotions.

It runs offline: segment creation is *simulated* (deterministic UUIDs), but every
payload the app shows is the real Synerise API shape. Point it at a live
workspace when you want to (see [Wiring to a live Synerise](#wiring-to-a-live-synerise)).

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

Before the proxy runs, the source system has already imported every promotion into
Synerise **with `targetSegment = null`** (they exist, but target nobody) and
derived the *promotion segmentation rules* — one row per promotion, with the
audience-defining attributes. The proxy takes those rules and does the rest.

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
| `sample_rules.csv` | Example rules with intentional duplicates. |
| `requirements.txt` | `streamlit`, `pandas`. |

---

## Wiring to a live Synerise

The pipeline is decoupled from the API by design. `proxy.run()` takes a
`create_segment` callback that maps a query to a segment UUID; it defaults to the
offline simulator. To create real segments, pass a function that authenticates
and calls `POST /analytics/profiles/segmentations` with `build_segment_payload`:

```python
import proxy as P

def create_real_segment(query: P.Query) -> str:
    payload = P.build_segment_payload("promo_seg", query)
    return synerise_client.create_segmentation(token, payload)  # returns the UUID

result = P.run(rows, ATTRIBUTE_COLUMNS, create_segment=create_real_segment)
send_to_synerise(result.promotion_batch_payload())  # POST /promotion/batch
```

Authentication is an API-key → JWT exchange (`POST /uauth/v2/auth/login/profile`),
after which the segmentation endpoints are called with a `Bearer` token and the
`api-version` header. See the [Synerise API docs](https://api.synerise.com) for
the exact contract.

> **Note.** This app is for demonstration. It shows *what* the proxy does and the
> shape of what it sends — it is not the production service.
