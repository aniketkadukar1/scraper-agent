# Low-Level Design — Petbarn Product Assistant

Companion to `HLD.md`. This is a module-by-module walkthrough of the actual
code, for someone about to read or modify it.

## 1. Module dependency graph

```mermaid
graph LR
    app["app.py"] --> catalog["agent/catalog.py"]
    app --> llm["agent/llm.py"]
    llm --> tools["agent/tools.py"]
    tools --> catalog
    scrape["scripts/scrape_products.py"] --> scraper["scraper/petbarn.py"]
    catalog -.reads.-> json[("data/products.json")]
    scrape -.writes.-> json
```

`scraper/petbarn.py` has no dependency on anything under `agent/` — it's a
standalone HTTP+parsing module reusable outside this project. The runtime
(`agent/*`, `app.py`) never imports it.

---

## 2. `scraper/petbarn.py`

**Purpose**: turn one Petbarn product URL into a fully-populated dict
(details + reviews), using two independent data sources.

### Constants

- `_BV_HEADERS["Bv-Bfd-Token"] = "26118,main_site,en_AU"` — the value that
  makes the Bazaarvoice feed accept the request. Discovered by inspecting
  real browser network traffic; it's a static client/displaycode/locale
  triple, not a per-session secret, which is why hardcoding it here is
  fine (see HLD § 3 note).
- `_LD_JSON_RE` — matches `<script type="application/ld+json">...</script>`
  blocks in the page HTML.
- `_DESCRIPTION_PANEL_RE` — matches the plain-text "Description" accordion
  panel (`data-identifier-id="description-text"`), which carries the real
  marketing copy that the JSON-LD's `description` field does not.

### Functions

```python
_extract_ld_json_blocks(html: str) -> list[dict]
```
Finds every `ld+json` script block and `json.loads`s it, skipping any that
fail to parse. A Petbarn PDP has ~5 blocks (`Organization`, `Website`,
`ItemPage`, `ProductGroup`, `BreadcrumbList`) — only `ProductGroup` matters
here.

```python
_find_product_group(blocks, product_id) -> (group: dict, variant: dict)
```
Scans blocks for `@type == "ProductGroup"`, then within its `hasVariant`
list finds the entry whose `sku` matches the product id parsed from the
URL (e.g. `127959` from `.../black-hawk-lamb-rice-adult-dog-food/127959`).
Falls back to the first variant if no exact SKU match. Raises
`ScrapeError` if no `ProductGroup` block exists at all — this is the one
place scraping a single product can hard-fail.

```python
_extract_description(html, fallback) -> str | None
```
Regex-extracts the description panel's inner text, strips any nested HTML
tags, unescapes entities (`&amp;` → `&`), and falls back to the JSON-LD
description (SEO boilerplate) if the panel isn't found — so a layout
change degrades gracefully instead of breaking the whole scrape.

```python
_member_price(offer: dict) -> float | None
```
JSON-LD encodes the loyalty-member price as one entry in
`offer["priceSpecification"]` flagged with `validForMemberTier`; this pulls
it out.

```python
fetch_product_details(url) -> dict
```
1. GET the page.
2. Extract JSON-LD, find the matching `ProductGroup`/variant pair.
3. Extract the rich description from HTML.
4. Return a normalized dict: `id, name, brand, category, description,
   size, url, image, price_regular_aud, price_member_aud, currency,
   rating_value, rating_count`.

```python
fetch_reviews(product_id, limit=20) -> list[dict]
```
GETs `apps.bazaarvoice.com/.../reviews.json` filtered to
`productid:eq:<id>`, English AU locale, text reviews only
(`isratingsonly:eq:false`), sorted `totalpositivefeedbackcount:desc` (most
helpful first — a deliberate choice so both strong positive and strong
critical reviews surface within the first `limit`, rather than just
whatever's most recent). Normalizes each result to: `id, rating, title,
text, author, location, date, recommended, verified_purchase,
helpful_votes`.

```python
scrape_product(url, review_limit=20) -> dict
```
Composes the two calls above, adds `reviews` and a `scraped_at` UTC
timestamp. This is the one function `scripts/scrape_products.py` calls per
URL.

**Error handling**: `ScrapeError` (a `RuntimeError` subclass) for
structural parse failures; `requests.raise_for_status()` propagates HTTP
errors. Both are plain exceptions — retry/backoff is deliberately not
implemented here (see README § Limitations); the caller decides what to do
with a failure.

---

## 3. `scripts/scrape_products.py`

Not a library — a script, run manually (`uv run python
scripts/scrape_products.py`) to (re)build `data/products.json`.

- `PRODUCT_URLS`: the 10 curated product URLs (hardcoded — this is a fixed
  demo catalog, not a crawler).
- Loop: call `scrape_product(url)` per URL; on any exception, print the
  error and **continue** rather than aborting the whole run — one bad
  product shouldn't block the other nine. Sleeps
  `DELAY_BETWEEN_REQUESTS_SECONDS` (1.5s) between requests to be a
  reasonably polite client.
- If every single product failed, exits non-zero without touching the
  existing cache file (so a bad run can't silently wipe good data).
- Otherwise writes the full list to `data/products.json` with
  `ensure_ascii=False` (keeps real Unicode characters like curly quotes
  instead of `\uXXXX` escapes) and `indent=2` (readable diffs when
  re-scraped).

---

## 4. `agent/catalog.py`

**Purpose**: resolve whatever product name string the LLM passes (which is
really the user's own free-text phrasing, echoed by the model) to exactly
one record in `data/products.json` — or explicitly say why it can't.

```python
load_products() -> list[dict]          # @lru_cache(maxsize=1)
```
Reads and parses `data/products.json` once per process; every subsequent
call is a cached dict return, not a disk read. Raises `FileNotFoundError`
with a instructive message if the cache hasn't been built yet.

### Matching algorithm

```python
_normalize(text) -> str
```
Lowercases and strips everything except `[a-z0-9 ]` — so punctuation,
case, and `&` vs "and" don't cause mismatches.

```python
_score(query_norm, product) -> float   # in [0.0, 1.0]
```
`haystack = "{brand} {name}"` (normalized). Score is the **max** of two
signals, plus a bonus:

1. `SequenceMatcher(None, query_norm, name).ratio()` — character-level
   similarity (`difflib`), good for typos/near-matches on the product name.
2. `token_overlap` = `|query_tokens ∩ haystack_tokens| / |query_tokens|` —
   word-level recall, good for partial queries like `"kong toy"` or
   `"royal canin"` that are subsets of the full name.
3. `+0.2` bonus if the normalized query is literally a substring of the
   haystack.
4. Exact match short-circuit: `query_norm == name or query_norm == brand`
   → `1.0`.

Result is clamped to `1.0`.

```python
find_matches(query, limit=5) -> list[(score, product)]
```
Scores every catalog product, sorted descending, returns the top `limit`.

```python
resolve_product(query) -> dict
```
The actual decision function tools call. Three possible shapes:

| Condition | Return |
|---|---|
| best score < `_MIN_SCORE` (0.35) | `{"not_found": True, "available": [names...]}` |
| `best_score - runner_up_score >= _CONFIDENT_MARGIN` (0.15) | `{"match": <product dict>}` |
| otherwise (close tie between ≥2 candidates) | `{"ambiguous": True, "candidates": [names...]}` |

The margin check is what makes `"royal canin"` (which ties 1.0/1.0 between
the dog and cat product on token overlap) come back `ambiguous` instead of
silently picking one — see HLD-referenced README for the reasoning.
`candidates` in the ambiguous case is every match within `_CONFIDENT_MARGIN`
of the best score, not just the top 2.

```python
list_catalog() -> list[dict]
```
Projects the full cache down to display fields (`name, brand, category,
rating_value, rating_count`) for the `list_products` tool and the sidebar.

---

## 5. `agent/tools.py`

**Purpose**: the boundary between "OpenAI function-calling protocol" and
"actual Python". Two parts: `TOOL_SCHEMAS` (declarative, sent to the API)
and the implementations + dispatcher (executed locally when the API asks).

### `TOOL_SCHEMAS`

A list of 3 OpenAI tool definitions (`{"type": "function", "function":
{name, description, parameters: <JSON Schema>}}`). The `description`
fields are written to tell the *model* when to call each tool (e.g.
`get_product_reviews`'s description explicitly says "call it once per
product" for comparisons) — this is effectively prompt engineering embedded
in the schema.

### Implementations

```python
get_product_details(product_name: str) -> dict
```
`resolve_product` → on failure, `_disambiguation_error(...)`; on success,
project the record to the fields relevant to "details": name, brand,
category, description, size, both prices, currency, overall rating +
count, product URL. Deliberately excludes `reviews` and internal fields
(`id`, `image`, `scraped_at`).

```python
get_product_reviews(product_name: str, max_reviews: int = 8) -> dict
```
Same resolution step, then:
- Clamps `max_reviews` into `[1, min(len(all_reviews), 20)]`.
- Computes `pct_reviewers_recommend_in_sample` from the **full** cached
  review set (up to 20), not just the truncated `reviews` list returned —
  so the percentage doesn't shift depending on how many reviews were
  requested. Only counts reviews where `recommended` is not `None`
  (Bazaarvoice reviews don't all set this field).
- Returns `overall_rating`/`overall_rating_count` (Petbarn's true
  aggregate across *all* reviews, e.g. 1238) alongside `sample_size`
  (how many text reviews we actually cached, e.g. 20) and an explicit
  `note` string distinguishing the two — this stops the model from
  treating "20 reviews I can see" as "1238 reviews total say X".

```python
list_products() -> dict
```
Thin wrapper over `catalog.list_catalog()`.

```python
_disambiguation_error(resolution) -> dict
```
Shared by both product-lookup tools: turns `catalog.resolve_product`'s
`ambiguous`/`not_found` result into a tool-result payload with an
`"error"` key and an instruction string, so the model sees a structured
reason to ask the user rather than a bare failure.

```python
call_tool(name: str, arguments: dict) -> dict
```
Dispatcher used by `agent/llm.py`. Looks `name` up in a `_DISPATCH` dict of
lambdas (`{"get_product_details": lambda args: get_product_details(**args),
...}`), calls it, and catches `TypeError` (e.g. the model passing an
unexpected/missing argument) into an `{"error": "invalid_arguments"}`
payload instead of crashing the chat turn. Unknown tool names →
`{"error": "unknown_tool"}`.

---

## 6. Data schema (`data/products.json`)

One JSON array of 10 objects, each shaped:

```jsonc
{
  "id": "127959",                     // Petbarn SKU, from the product URL
  "name": "Black Hawk Lamb And Rice Adult Dog Food",
  "brand": "Black Hawk",
  "category": "Dog Food",
  "description": "Black Hawk Lamb & Rice Holistic Adult Formula is...",
  "size": "20kg",
  "url": "https://www.petbarn.com.au/p/.../127959",
  "image": "https://www.petbarn.com.au/media/.../127959_....jpg",
  "price_regular_aud": 200.99,
  "price_member_aud": 142.0,
  "currency": "AUD",
  "rating_value": 4.794,              // Petbarn's aggregate, ALL reviews
  "rating_count": 1238,               // ditto
  "scraped_at": "2026-08-21T11:52:04.037315+00:00",
  "reviews": [                        // up to 20, most-helpful first
    {
      "id": "1172534489",
      "rating": 1,
      "title": "Skin issues made worse.",
      "text": "I bought this product for my daughters Border Collie X...",
      "author": "Love Border Collies",
      "location": "Willunga SA",
      "date": "2024-10-10T23:23:53.000+00:00",
      "recommended": false,
      "verified_purchase": false,
      "helpful_votes": 12
    }
    // ...
  ]
}
```

---

## 7. `agent/llm.py`

```python
class Agent:
    def __init__(self, api_key: str, model: str = "gpt-4o-mini"): ...
    def run(self, messages: list[dict]) -> AgentResponse: ...
```

`messages` is the chat history in OpenAI format (`{"role": "user"/
"assistant", "content": str}`, **without** a system message — `run()`
prepends `SYSTEM_PROMPT` itself, so callers never construct that part).

### The loop (up to `MAX_TOOL_ITERATIONS = 6` rounds)

```mermaid
flowchart TD
    Start(["run(messages)"]) --> Prep["prepend SYSTEM_PROMPT"]
    Prep --> Call["chat.completions.create(model, messages, tools=TOOL_SCHEMAS)"]
    Call --> Check{"response has\ntool_calls?"}
    Check -- no --> Return(["return AgentResponse(content, trace)"])
    Check -- yes --> Append["append assistant message\n(with tool_calls)"]
    Append --> Exec["for each tool_call:\njson.loads(arguments) -> call_tool() -> append role=tool message"]
    Exec --> Iter{"iterations\n< 6?"}
    Iter -- yes --> Call
    Iter -- no --> Bail(["return fallback\napology message"])
```

- Every tool call, whether one or several (the model can request multiple
  in parallel, as it does for "compare X and Y"), is executed and appended
  as a separate `{"role": "tool", "tool_call_id": ..., "content":
  json.dumps(result)}` message before the loop calls the API again.
- `json.loads(tc.function.arguments or "{}")` — defensively treats an
  empty/malformed arguments string as `{}` rather than raising, so a
  slightly malformed tool call doesn't crash the turn (the resulting
  `TypeError` from a missing required arg is instead caught inside
  `call_tool` and returned to the model as data, which can self-correct on
  the next round).
- `ToolCallTrace(name, arguments, result)` is recorded for **every** tool
  call across **every** round, returned as part of `AgentResponse` — this
  is what `app.py` renders in the "🔧 tool calls" expander.
- If 6 rounds pass without a final text answer (shouldn't normally happen
  with 3 simple tools), the loop gives up with a canned apology rather than
  looping forever or throwing.

### `SYSTEM_PROMPT`

Plain-text instructions covering: always call a tool before stating a fact
about a product; treat `ambiguous`/`not_found` tool results as a cue to ask
the user, not guess; ground sentiment/pros-cons answers in actual review
text; call `get_product_reviews` once per product for comparisons; keep
answers concise/markdown-formatted; admit when something's outside the
catalog.

---

## 8. `app.py`

Streamlit's execution model reruns the whole script top-to-bottom on every
interaction, so all "memory" lives in `st.session_state`.

### Session state keys

| Key | Set by | Read by |
|---|---|---|
| `messages` | chat loop | history render, sent to `Agent.run` |
| `pending_prompt` | sidebar example-prompt buttons | consumed once at the top of the chat-input handling, then popped |
| `manual_api_key` | the in-browser key input (fallback path) | `resolve_api_key()` |

### `resolve_api_key() -> str | None`

Priority order: `st.secrets["OPENAI_API_KEY"]` (Streamlit Cloud secrets,
wrapped in `try/except` since `st.secrets` raises if no secrets file
exists at all, e.g. local dev without one) → `os.environ["OPENAI_API_KEY"]`
(`.env` via `python-dotenv`, loaded at module import time) →
`st.session_state["manual_api_key"]` (pasted in-browser). If none are set,
`main()` calls `render_missing_key_notice()` and `st.stop()`s before
touching the agent.

### `get_agent(api_key) -> Agent`

`@st.cache_resource` — constructs one `Agent` (and thus one `OpenAI`
client) per unique API key per Streamlit server process, reused across
reruns/turns instead of reconnecting every message.

### Chat turn flow in `main()`

1. Render every message already in `st.session_state.messages` (each
   assistant message carries its own `tool_trace`, so history keeps
   showing past tool calls on rerun, not just the latest one).
2. Get new input: either `st.chat_input(...)` or a popped
   `pending_prompt` from an example-prompt button click (buttons can't
   write directly into `st.chat_input`, so this is the workaround —
   clicking a button stores the prompt and triggers a rerun, and the next
   run picks it up here as if it had been typed).
3. Append the user message, render it immediately.
4. Call `agent.run(history)` inside a spinner; catch any exception broadly
   (`Exception`) and surface it as `st.error(...)` in the chat itself
   rather than crashing the whole app.
5. Render the assistant's markdown answer + tool-trace expander, append to
   `st.session_state.messages` (with `dataclasses.asdict` turning the
   `ToolCallTrace` list into plain dicts for storage/re-render).

### Sidebar (`render_sidebar`)

Static catalog list (from `catalog.list_catalog()`), 5 example-prompt
buttons (`EXAMPLE_PROMPTS`), and a "Clear conversation" button that resets
`st.session_state.messages` and reruns.

---

## 9. Error / edge-case matrix

| Situation | Handled where | Behavior |
|---|---|---|
| User names a product not in the catalog | `catalog.resolve_product` → `tools._disambiguation_error` | Tool returns `not_found` + full catalog list; system prompt tells the model to say so and offer alternatives |
| User names an ambiguous product ("Royal Canin") | same | Tool returns `ambiguous` + close candidates; model either asks the user or (observed in testing) looks up all candidates itself and presents them |
| Model sends malformed tool arguments | `agent/tools.py::call_tool` | `TypeError` caught, returned as `{"error": "invalid_arguments"}` tool result instead of crashing |
| Model loops without ever answering | `agent/llm.py::Agent.run` | Hard cap at 6 rounds, then a canned apology |
| `data/products.json` missing | `agent/catalog.py::load_products` | `FileNotFoundError` with a message pointing at the ingestion script |
| No OpenAI key configured | `app.py::main` | In-browser password-style input, `st.stop()` until provided |
| Any exception during `agent.run` | `app.py::main` | Caught, shown via `st.error`, conversation state left intact for retry |
| One product fails to scrape | `scripts/scrape_products.py` | Logged, skipped, ingestion continues for the rest |
| Petbarn description panel missing/changed | `scraper/petbarn.py::_extract_description` | Falls back to the (worse but present) JSON-LD boilerplate description |
