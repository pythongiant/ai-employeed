![alt text](image.png)
![alt text](image-1.png)
# AI Employees v0

A working v0 of an AI employee for D2C brands. Pulls from three real SaaS sources,
normalises to one event table with provenance on every row, answers questions
through a tool-use chat loop where every number is cited back to a source row,
and runs one autonomous agent that flags margin-bleeding SKUs and proposes a
₹-saving action.

LLM provider: **Together AI** (free-tier friendly, OpenAI-compatible tool calling).
Falls back to a deterministic, hallucination-free responder when no API key is set,
so the rest of the system works offline.

---

## Contents

- [TL;DR — 5-line architecture](#tldr--5-line-architecture)
- [Run it](#run-it)
  - [Dashboard](#dashboard)
- [Scale — what breaks first, what's built](#scale--what-breaks-first-whats-built)
- [Scale — 1 merchant to 10,000](#scale--1-merchant-to-10000)
- [Where it breaks](#where-it-breaks)
- [Connectors — why these three](#connectors--why-these-three)
- [Schema — why this shape](#schema--why-this-shape)
- [Chat — tools and citation contract](#chat--tools-and-citation-contract)
- [Prompts](#prompts)
- [Agent — Margin Bleed Detector](#agent--margin-bleed-detector)
- [Hours / sessions](#hours--sessions)
- [What I'd do with another week](#what-id-do-with-another-week)

---

## TL;DR — 5-line architecture

1. **Connectors** (`app/connectors/`) — one `BaseConnector` ABC, three concrete
   classes (`ShopifyConnector`, `ShiprocketConnector`, `MetaAdsConnector`), each
   either hits a live URL or loads a fixture file. `sync()` returns normalised
   `Event` rows.
2. **Event store** (`app/models.py`, `app/db.py`) — one wide `events` table with
   `(merchant_id, source, source_id, event_type)` as the unique provenance key
   and `meta`/`raw` JSON columns for source-specific data.
3. **Chat** (`app/services/chat.py`) — Together AI tool-use loop with three
   tools: `query_metrics(sql)`, `get_source_row(source, source_id)`,
   `list_available_metrics()`. A citation auditor redacts any number in the
   answer that doesn't carry a `[source:source_id]` referencing a row the
   model actually pulled this turn.
4. **Agent** (`app/services/agent.py`) — `MarginBleedDetector`: joins Shopify
   orders × Shiprocket shipments × Meta Ads spend, flags SKUs with negative
   contribution margin, proposes pausing the linked ad set. Returns a structured
   run log, takes no external action.
5. **Scale harness** (`app/services/scheduler.py`, `scripts/fanout_demo.py`) —
   per-merchant job dispatcher with `Inline`/`Threaded` implementations and a
   Celery sketch. `SCALE.md` for what breaks first at 10k tenants.

---

## Run it

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Optional: set TOGETHER_API_KEY in .env for the live chat loop.
cp .env.example .env

python scripts/init_db.py
python scripts/eval.py            # 5 citation cases + agent end-to-end
python scripts/fanout_demo.py --merchants 100 --workers 8

uvicorn app.api:app --reload
curl -X POST localhost:8000/ingest -H 'content-type: application/json' \
  -d '{"merchant_id":"demo_merchant"}'
curl -X POST localhost:8000/agent/margin-bleed -H 'content-type: application/json' \
  -d '{"merchant_id":"demo_merchant","lookback_days":30}'
curl -X POST localhost:8000/chat -H 'content-type: application/json' \
  -d '{"merchant_id":"demo_merchant","question":"Which SKU is losing money?"}'

# Push-side ingest (idempotent by event id):
curl -X POST localhost:8000/webhook/shopify -H 'content-type: application/json' \
  -d '{"merchant_id":"demo_merchant","payload":{"id":"order_9001","created_at":"2026-05-15T10:00:00Z","total_price":499,"order_id":"order_9001","sku":"SKU-A"}}'
```

### Dashboard

Minimal Next.js dashboard that surfaces Margin Bleed findings (the full math
per flagged SKU, plus linked ad spend). Lives under `web/`, proxies
`/api/*` → FastAPI at `127.0.0.1:8000` so there's no CORS to wire up.

```bash
cd web
npm install
npm run dev               # http://localhost:3000
```

The "Run agent" button triggers `/ingest` followed by `/agent/margin-bleed`
for the merchant and renders the findings.
# Scale — what breaks first, what's built

The brief asks: works for 1 merchant today, must hold for 10k. Below is
ordered roughly by *when each thing becomes the bottleneck*.

## 1. Per-merchant scheduling (~100 merchants)

**What breaks:** the obvious shape — a cron that loops `for m in merchants: sync(m)` —
serialises everything onto one process. One slow merchant blocks the rest.
Crash mid-loop = inconsistent state.

**What's built:** `app/services/scheduler.py` defines a `Dispatcher` interface
with two impls (`InlineDispatcher` for tests, `ThreadedDispatcher` for dev
parallelism) and a `CeleryDispatcher` sketch for prod. `fan_out()` is the
single entry point. Each merchant's sync is an independent job, returns a
`JobResult` (never raises across merchant boundaries), and is idempotent so
retries are safe.

`scripts/fanout_demo.py --merchants 200 --workers 16` runs the full
ingest+agent loop for 200 synthetic tenants in **~2s** on a laptop. At that
ratio 10k tenants × 6h cadence is well within a single Celery worker pool.

## 2. Webhook fan-out (~1k merchants)

**What breaks:** polling at 6h cadence is fine for the long tail, but
Shopify and Meta both push for new orders / spend updates. A single FastAPI
endpoint will get hammered when 1k stores all push at once during a flash sale.

**What's built:** `POST /webhook/{source}` in `app/services/webhooks.py` —
takes one payload, runs it through the *same* connector `normalize()` the
puller uses, writes the resulting `Event`. Dedupe is the existing
`(merchant_id, source, source_id, event_type)` unique key, so replays and
race-driven duplicates are no-ops (the receiver returns `{status: "duplicate"}`
instead of inserting). The write is currently synchronous inside the request
handler — fine for now; at the 1k+ regime you'd put a queue (Redis Streams,
SQS) between receiver and writer so a slow DB can't block the 200 ack.

**Not yet built:** HMAC signature verification per source. The dedupe and
normalize paths are right; signature verification is a per-merchant secret
in `Settings` + constant-time compare. Listed in "what I'd do with another
week."

## 3. DB connections (~2k merchants)

**What breaks:** N workers × 1 connection per worker → ~2k Postgres
connections, far above default limits. Postgres slows to a crawl.

**What's built:** SQLAlchemy session factory + connection pool already in
place (`app/db.py`). For prod, drop PgBouncer in transaction-pooling mode
between workers and Postgres. v0 uses sqlite so this doesn't bite locally.

## 4. Per-source rate limits (~few thousand merchants)

**What breaks:** Shopify allows ~2 req/s/store on REST. With 5k merchants
syncing on the same minute, we generate spikes from our own IPs that get
rate-limited *upstream*, which Together AI / OpenAI bills don't help with.

**What's built:** nothing yet. The fix is per-source token bucket in the
connector base class (`self._throttle.wait()` before `_fetch_json`) and
exponential backoff on 429s. ~50 lines, deferred. Listed in README → "what I'd
do with another week."

## 5. Single-writer Postgres (~10k merchants)

**What breaks:** wide-table writes from 10k tenants every 6h is well within
Postgres on a beefy box, but query latency on the agent's per-SKU join starts
to suffer past a few hundred million rows.

**What's built:** the schema is sharding-friendly by design. `merchant_id` is
the first column of every composite index and every query filters on it. A
shard is a self-contained tenant slice — no cross-shard joins anywhere in the
chat or agent. When the time comes, swap to Citus or app-level sharding by
`hash(merchant_id) % N`, no schema change required.

## 6. Tool-use latency (always-on, never goes away)

**What breaks:** chat latency is roughly *(LLM rountrip) × (tool iterations)*.
At 6 iterations × 1.5s each that's a 9-second answer. No amount of horizontal
scaling fixes this — it's per-request.

**What's built:** `max_tool_iterations` hard cap (default 6) prevents
runaway loops costing the user real money. The system prompt explicitly asks
for "one well-shaped query, not many small ones." Beyond that: stream
intermediate tool results to the UI, and pre-compute common rollups into a
materialised view so the LLM can query the rollup in one hop.

## What we explicitly DON'T plan for

- **Real-time analytics (sub-second).** D2C founders ask the same five
  questions a few times a day. 6h freshness is fine. Streaming infra would be
  premature.
- **Multi-region.** All tenants are India in v0. CDN-fronting the chat API is
  enough until we expand.
- **End-user multi-user-per-merchant auth.** A merchant is the trust boundary
  here; per-user RBAC inside a merchant is a feature, not a scale issue.


## Scale — 1 merchant to 10,000

| What breaks first | When | What's built |
|---|---|---|
| Per-merchant scheduling (cron loop) | ~100 merchants | `Dispatcher` interface, `Threaded` + Celery sketch. Each merchant sync is an idempotent task, not a row in a giant cron. |
| Webhook fan-out (single endpoint) | ~1k | `POST /webhook/{source}` reuses each connector's `normalize()` and dedupes on the existing `(merchant_id, source, source_id, event_type)` unique key — replays are no-ops. |
| DB connections (1 per worker) | ~2k | Connection pooling via SQLAlchemy + PgBouncer; not wired (sqlite for v0). |
| Single-writer Postgres | ~10k | `merchant_id` is the obvious shard key; the wide-table schema means a shard is a self-contained slice. |
| Tool-use latency × N tenants | always | Chat is per-request, never batched per-tenant. Bottleneck is Together AI, not us. |

`scripts/fanout_demo.py --merchants 200 --workers 16` runs in ~2s on this
laptop end-to-end (ingest + agent). At that ratio, 10k merchants × 6h cadence
is ~30 jobs/min — comfortably inside a single Celery worker pool.

---

## Where it breaks 

Run `python scripts/eval.py` — known issues are printed at the end. The big ones:

- **SQL guard now parameterises `merchant_id`.** Earlier versions only checked
  that the literal appeared in the string. Today the guard parses the SQL with
  `sqlglot`, rewrites every `merchant_id` comparison to a `:merchant_id` bind,
  and injects the filter if it's missing — so the literal in the LLM's SQL is
  irrelevant. Remaining gap: subqueries reading `events` without their own
  tenant filter are not auto-rewritten, only the outermost SELECT is.
- **Citation auditor is regex-based.** It catches `₹4.2L` and `1,390` but
  won't catch "four point two lakh." For the v0 grounding contract this is
  fine — adversarial cases are pinned in `scripts/eval.py`. Production fix:
  number-entity recognition with a small NER model.
- **No rate limiting on connectors.** Shopify allows ~2 req/s/store; at 10k
  tenants without backoff we'd flatten our own IPs first. Sketched fix in
  SCALE.md.
- **No retry queue.** Connector errors bubble up. `ThreadedDispatcher` catches
  them per-job but doesn't requeue. Celery's native retry policy covers this
  in prod.
- **Together AI model variability.** Llama-3.3-70B-Instruct-Turbo handles the
  tool loop reliably; smaller open models silently drop `tool_calls`. The
  fallback client keeps things working when the key isn't set, but it can't
  produce a conversational answer.
- **Agent uses average margin, not p50/p90.** One outlier shipping cost can
  swing a healthy SKU into the flagged list. v1 should switch to a robust
  statistic or require N orders before flagging.

---

---

## Connectors — why these three

**Shopify (orders) + Shiprocket (shipments) + Meta Ads (spend).**

These three close a single causal loop: *spend → acquire → sell → ship → cost*.
Every cross-tool question a D2C founder actually asks lives inside it:

- *Am I making money on this campaign?* — needs Shopify + Meta Ads.
- *Why is my CAC up?* — needs Shopify + Meta Ads.
- *Which SKU is killing margin?* — needs Shopify + Shiprocket.
- *Where should I cut spend?* — needs all three.

Any other combo (WhatsApp, CRM, Klaviyo, Razorpay) adds a connector *without
closing the loop* — you'd build infrastructure that can't answer the questions
that matter most. The brief asks for judgment; the judgment is to pick the
three that compose, not the three with the prettiest APIs.

Shared abstraction (`BaseConnector`): subclasses implement only `fetch_raw()`
and `normalize()`. `sync()` is shared. Swappable test: the chat layer never
imports a concrete connector — it reads from `events`. New source = new
subclass, no other changes.

---

## Schema — why this shape

```sql
CREATE TABLE events (
  id                  TEXT PRIMARY KEY,                 -- internal UUID
  merchant_id         TEXT NOT NULL,                    -- tenant key, indexed
  source              TEXT NOT NULL,                    -- 'shopify' | 'shiprocket' | 'meta_ads'
  source_id           TEXT NOT NULL,                    -- the source's own ID
  event_type          TEXT NOT NULL,                    -- 'order' | 'shipment' | 'ad_spend'
  ts                  TIMESTAMPTZ NOT NULL,
  amount_inr          NUMERIC,                          -- canonical money column
  currency            TEXT,
  order_id            TEXT,                             -- join key Shopify ↔ Shiprocket
  sku                 TEXT,                             -- join key Shopify ↔ Meta Ads
  campaign_id, adset_id TEXT,
  shipping_cost_inr, cogs_estimate_inr NUMERIC,
  cod_flag            BOOLEAN,
  pincode             TEXT,
  meta                JSON,                             -- source-specific structured fields
  raw                 JSON,                             -- full original payload — provenance
  created_at          TIMESTAMPTZ NOT NULL,
  UNIQUE (merchant_id, source, source_id, event_type)
);
```

**Why one wide table, not a star schema:** at v0, every analytics question is a
single GROUP BY + JOIN on `events`. A star schema (dim_sku, dim_customer, fact_orders)
is the *right* answer at scale, but it forces six tables of decisions you don't
yet know how to make. One denormalised table with `meta` JSONB defers all of
those decisions to query time. You pay for it in storage and query cost; you
buy schema velocity. Right tradeoff for v0.

**Provenance on every row:** `(source, source_id)` is the citation anchor. Every
number the chat layer surfaces is traceable to a row, and every row is
traceable to the exact API response in `raw`. Provenance isn't a column we add
"if we have time" — it's the table's identity. The `UNIQUE` constraint makes
ingestion idempotent: re-syncing the same window is safe.

**Wide vs deep:** common cross-source join keys (`order_id`, `sku`,
`campaign_id`) are first-class columns with indexes. Source-specific fields
(zone, courier, impressions) stay in `meta`. The cut is "fields you'd join or
filter on" vs "fields you'd display." This makes the JOINs the agent and chat
need cheap, without paying for columns nobody queries.

**Tenant isolation:** `merchant_id` on every row, indexed first in every
composite. The SQL guard in `ChatService` rejects any query that doesn't filter
on `merchant_id` (see "Where it breaks").

---

## Chat — tools and citation contract

Three tools exposed to the LLM (OpenAI/Together-compatible JSON schemas):

| Tool | Purpose |
|---|---|
| `list_available_metrics()` | Returns the events schema and example questions. Cheap first call. |
| `query_metrics(sql)` | Runs a guarded `SELECT` against `events`. Returns rows including `source` + `source_id`. |
| `get_source_row(source, source_id)` | Deep drill into one row's raw payload. |

**SQL guard:** SELECT-only, must reference `events`. The SQL is parsed with
`sqlglot` and rewritten so `merchant_id` is always bound to the caller's id
via a `:merchant_id` parameter — any literal the LLM wrote is discarded, and
if no `merchant_id` filter is present one is injected. Cross-tenant reads
through this path are not possible. Hard cap at `max_query_rows` (250),
DDL/DML/multi-statement rejected. See `app/services/sql_guard.py`.

**Citation contract — actually enforced, not vibed.**

Three pieces:

1. **System prompt** tells the model: *"every numerical claim must carry
   `[source:source_id]` pointing to a row returned by a tool call this turn.
   If you cannot cite, do not state."*
2. **Allow-set** is built as the loop runs: every row the tools return adds
   its `(source, source_id)` to the set of legal citations.
3. **Post-hoc auditor** (`audit_citations`) walks the final answer, finds
   every numeric token, looks for an adjacent `[source:source_id]` within
   80 chars, and:
   - if the citation references a row in the allow-set → passes through.
   - if there's a citation but it's fake → flagged in `audit.invalid_citations`
     and the number is redacted to `[uncited:₹X]`.
   - if there's no citation → number is redacted, listed in `audit.uncited_numbers`.

The API response is `{answer, raw_answer, audit, tool_trace}` — the caller
sees what the model said, what survived, and what the auditor caught. That's
the contract being visible, not assumed. See `scripts/eval.py` for adversarial
test cases (valid cite, fake cite, missing cite, mixed).

**Answers are markdown.** The system prompt requires GitHub-flavored Markdown
in the final reply (`**bold**` for the headline number, `-` bullets for
supporting facts, inline backticks for column / SKU names). The dashboard
renders the answer through `react-markdown` with `@tailwindcss/typography`,
so the user sees structured output instead of a wall of text. The citation
auditor still runs on the raw markdown — `[shopify:order_X]` looks like
plain text to markdown, not a link, so nothing collides.

**Fenced-SQL recovery.** A common open-model failure mode is to write
```` ```sql … ``` ```` in the final reply instead of calling `query_metrics`
("I would run …"). The chat loop catches this: after a turn with no
tool_calls, it scans the content for fenced SELECT blocks. If it finds any
and the iteration budget allows, it executes each via `query_metrics`,
appends the results into the conversation as a `user` message ("you wrote
SQL instead of calling the tool — here are the rows, now produce the real
answer"), and re-enters the loop. Auto-executed calls show up in the tool
trace tagged `auto_query_metrics` so the failure mode stays visible. This
costs one extra LLM round-trip versus the happy path but turns a "useless
output" into a real answer.

---

## Prompts

Every LLM prompt lives under `prompts/` as a markdown file, loaded by
`app/services/prompts.py` via `load_prompt(name, **vars)` with
`string.Template` substitution (`$schema_block` etc — `$` not `{}` so JSON
examples in prose don't collide). The schema block is computed once from
the Python `EVENTS_SCHEMA` dict and injected at load time, so the prompt
and the `list_available_metrics` tool can't drift apart.

Override the directory via `PROMPTS_DIR` in `.env` to A/B alternate prompt
sets without touching code:

```
prompts/
  chat_system.md       # rules + auto-injected events schema
```

Add a new prompt: drop `prompts/<name>.md`, call `load_prompt("<name>")`.
Missing files raise loudly; unknown `$var` placeholders are left literal so
typos surface in the rendered output instead of silently dropping content.

---

## Agent — Margin Bleed Detector

**Why this agent:** shipping cost is the #1 hidden margin killer in Indian D2C.
A founder running ads to push volume often won't notice that the unit they
just sold for ₹299 cost ₹180 to make and ₹220 to ship to a Tier-3 pincode —
that's ₹100/order they're paying to acquire customers who lose them money. The
data is there in three different SaaS tools and they have to stitch it
themselves. The agent does the stitch.

**Trigger:** scheduled (every 6h, exposed as `POST /agent/margin-bleed`).
**Data:** Shopify orders ⋈ Shiprocket shipments on `order_id`; per-SKU
contribution margin over a rolling window; cross-referenced against Meta Ads
spend by SKU.
**Decision:** flag any SKU with `avg(revenue − COGS − shipping) < 0` AND
non-zero linked ad spend.
**Proposed action:** pause/reduce the campaign for that SKU, with the
projected monthly saving in the recommendation string.
**Output:** structured `findings[]` with the full math, plus a `summary`
section. No external API calls. The brief asks for the reasoning, not the action.

On the bundled fixtures the agent flags SKU-A (avg CM **−₹108**, linked spend
**₹9,920**) and explicitly does NOT flag SKU-B (CM **+₹984**) — proves the
gate isn't trivially "flag everything."

**Failure modes called out:**
- **COGS is an estimate, not actual.** Shopify doesn't natively store unit
  cost; we use `cogs_estimate_inr` from line items. If the merchant doesn't
  populate it, margin calc collapses to revenue − shipping (still useful, less
  precise).
- **Attribution gap.** Linking Meta Ads spend to a SKU assumes the campaign's
  promoted SKU == the SKU sold. Cross-sell breaks this — flagged in the
  summary as a known limit, would need UTM/conversion-event reconciliation to fix.
- **Small-N noise.** A SKU with 2 orders and a freak shipping cost will flash
  red. We require `COUNT(*) > 0` today; a real version would gate on
  `COUNT(*) ≥ 20` and use a confidence interval. Listed in `eval.py`.

---
## Hours / sessions

This v0 was built across **~15 hours**, two sessions. ~70% of the code is mine
with Claude/Cursor as pair, ~30% is LLM-generated and edited (mainly the
fixture JSON and connector boilerplate). The design choices (three-connector
loop, wide event table, auditor-as-contract, dispatcher abstraction).

I was also in the nice hills of himachal pradesh while building this (i mentioned this in my interview but regardless it was a fun build :P)

## What I'd do with another week

In rough priority:

1. **Webhook HMAC verification** — `/webhook/{source}` lands the payload and
   dedupes, but doesn't yet verify the Shopify/Meta signature. Per-merchant
   secret in `Settings`, constant-time compare per source.
2. **Confidence intervals on the agent** — switch from `avg(CM) < 0` to
   "lower bound of 90% CI < 0 over ≥20 orders." Stop flashing on noise.
3. **A second agent** — Shipping zone optimiser. Detect when a courier has
   become more expensive than the next-cheapest in the same zone; propose a
   switch. Closes another loop the founder doesn't watch.
4. **Real eval set** — 30 question/expected-answer pairs across the three
   sources, scored on (a) citation validity, (b) factual accuracy vs a
   ground-truth SQL, (c) latency. Eval-driven prompt iteration.