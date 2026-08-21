# Petbarn Product Assistant

A GenAI + scraping proof-of-concept: a Streamlit chatbot that answers questions
about a real, scraped catalog of [Petbarn](https://www.petbarn.com.au) products
by dynamically calling tools to look up product details and customer reviews,
rather than guessing from an LLM's training data.

## What it does

Ask things like:

- "What are people saying about the price and quality of the Black Hawk Lamb and Rice dog food?"
- "Compare the reviews between the Black Hawk Lamb and Rice and Black Hawk Chicken and Rice dog food."
- "List the main pros and cons based on recent customer feedback for the Kong Classic Dog Toy."

The assistant (OpenAI `gpt-4o-mini`) is given two tools and calls them as
needed to ground every factual claim in real data:

| Tool | Purpose |
|---|---|
| `get_product_details` | specs, pricing (member + regular), brand, description for a product |
| `get_product_reviews` | star ratings, recommendation rate, and individual customer review text |

A third helper tool, `list_products`, lets the model recover gracefully (list
what's available) instead of guessing when a product name is ambiguous or not
in the catalog. Every tool call is shown in an expander under the assistant's
reply, so you can see exactly what it looked up.

## Architecture

```
scraper/petbarn.py     live scraping: product JSON-LD + Bazaarvoice reviews API
scripts/scrape_products.py   offline ingestion: runs the scraper over 10 curated
                              product URLs, writes data/products.json
data/products.json     cached scrape: the assistant's data source at chat time
agent/catalog.py       loads the cache, fuzzy-matches free-text product names
agent/tools.py         tool schemas (OpenAI function-calling format) + dispatcher
agent/llm.py           the tool-calling agent loop (OpenAI Chat Completions)
app.py                 Streamlit chat UI
```

**Chat-time tool calls read from the cache, not live Petbarn.** This was a
deliberate choice, in line with the brief's own guidance to favor a robust,
cached architecture over live scraping on the critical path:

- Consistent latency and no dependency on Petbarn being reachable/unchanged
  at demo time.
- Doesn't hammer Petbarn's servers on every chat message.
- The scraper itself (`scraper/petbarn.py`) is fully reusable outside the
  ingestion script - re-run `scripts/scrape_products.py` any time to refresh
  the cache with current prices/reviews.

### How the scraping actually works

Petbarn's product pages are a Next.js app backed by Adobe Commerce
(Magento) via a GraphQL gateway. Rather than driving a headless browser:

- **Product details** come from the `ProductGroup`/`Product`
  `application/ld+json` block every product page embeds (schema.org
  structured data for SEO) - name, brand, price, member price, size,
  rating summary. The fuller marketing description (ingredients, feeding
  guidance) isn't in that block, so it's read from the page's plain-text
  "Description" panel instead.
- **Reviews** come from Petbarn's own review provider, Bazaarvoice, via the
  public `apps.bazaarvoice.com/bfd/...` feed that the product page's
  frontend calls client-side. It needs a handful of browser-like headers
  (`Referer`, `Origin`, `Sec-Fetch-*`) and a `Bv-Bfd-Token` - which turned
  out to be a static, non-secret value (`26118,main_site,en_AU`) rather
  than a per-session credential, so plain `requests` calls work fine. This
  was found by inspecting network traffic in a real browser session, not by
  bypassing any access control.

No headless browser is used or required at runtime, which keeps the
deployment simple (pure Python, no browser binaries).

### Product catalog (10 products)

Dog food, cat food, a dog toy, cat litter, and treats - including a
same-brand pair (Black Hawk Lamb & Rice vs Chicken & Rice) so the
"compare product X and Y" example has an obvious pair to try. See the
sidebar in the app, or `scripts/scrape_products.py`, for the full list.

## Running locally

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync
cp .env.example .env   # then fill in OPENAI_API_KEY
uv run streamlit run app.py
```

Open the printed local URL. If you don't set `OPENAI_API_KEY`, the app will
prompt you to paste one in-browser for that session instead (not persisted).

### Refreshing the scraped data

```bash
uv run python scripts/scrape_products.py
```

Overwrites `data/products.json` with a fresh scrape of the 10 curated
products (prices and reviews on Petbarn change over time).

## Deployment (Streamlit Community Cloud)

1. Push this repo to GitHub (already has a remote configured).
2. Go to [share.streamlit.io](https://share.streamlit.io), sign in, and
   click "New app". Point it at this repo, branch `main`, main file `app.py`.
3. In the app's **Settings → Secrets**, add:
   ```toml
   OPENAI_API_KEY = "sk-..."
   ```
4. Deploy. Community Cloud picks up `uv.lock` automatically (it's checked
   into the repo), so no separate `requirements.txt` is needed.

The app is stateless aside from the read-only `data/products.json` cache, so
no database or persistent storage is required.

## Design decisions & tradeoffs

- **OpenAI `gpt-4o-mini` via Chat Completions tool-calling** - cheap,
  reliable native function-calling, minimal moving parts for a 4-6 hour POC.
  Swapping providers would mean changing `agent/llm.py` only; the tool
  schemas and dispatcher (`agent/tools.py`) are provider-agnostic.
- **Cached scrape as the runtime data source, live scraper as a reusable
  module** - see "How the scraping actually works" above. If a truly live
  on-demand mode were needed, `scraper/petbarn.py`'s `scrape_product()`
  could be called directly from a tool instead of `agent/catalog.py`; I
  chose not to wire that up by default since it trades reliability for
  freshness the assignment doesn't require.
- **Fuzzy product-name matching with explicit ambiguity handling**
  (`agent/catalog.py`) - the LLM passes free-text product names, which may
  be partial ("Kong toy") or ambiguous ("Royal Canin" matches two catalog
  products). Rather than silently picking one, the resolver returns an
  `ambiguous`/`not_found` signal with candidates, which the system prompt
  instructs the model to surface to the user instead of guessing.
  `list_products` is provided as an explicit fallback tool for the same
  reason.
- **Tool-call transparency in the UI** - each assistant reply has an
  expander showing exactly which tools were called, with what arguments,
  and what they returned. This was a product-mindset choice: it makes the
  "agentic" behavior visible and debuggable rather than a black box.
- **Rating summary vs. review sample** - `get_product_reviews` returns the
  product's true aggregate rating/count (all reviews on Petbarn) alongside
  a sample of up to 20 individual reviews sorted by helpfulness, and says so
  explicitly in the tool result, so the model doesn't conflate "reviews I
  can see" with "all reviews that exist."

## Limitations / what I'd do with more time

- The catalog is fixed at 10 products; there's no live search across all of
  Petbarn.
- Sentiment/pros-cons extraction is done by the LLM reasoning over raw
  review text at answer time rather than a separate precomputed sentiment
  pipeline - simpler and arguably more faithful to per-question nuance, but
  means it's recomputed on every relevant question rather than cached.
- No automated tests; verification here was manual (see the tool call
  traces in the UI for each response).
- No rate limiting/retry/backoff in the scraper beyond a fixed delay between
  requests in the ingestion script - fine for a one-off 10-product scrape,
  not for scaling to the full catalog.
