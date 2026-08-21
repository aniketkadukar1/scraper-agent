# High-Level Design — Petbarn Product Assistant

## 1. Purpose

A Streamlit chatbot that answers natural-language questions about a curated
set of Petbarn products (pricing, specs, customer sentiment) by calling
tools that read real scraped data, instead of letting the LLM answer from
its own (unreliable, un-grounded) training knowledge.

## 2. System Context

Three external systems are involved, at two different times:

| System | Used by | When |
|---|---|---|
| `petbarn.com.au` (product pages) | `scraper/petbarn.py` | Offline, during ingestion |
| `apps.bazaarvoice.com` (Petbarn's review provider) | `scraper/petbarn.py` | Offline, during ingestion |
| OpenAI API (`gpt-4o-mini`) | `agent/llm.py` | Live, on every chat turn |

Petbarn and Bazaarvoice are **not** called while a user is chatting — only
during the offline ingestion step. The only live network dependency at chat
time is OpenAI.

## 3. Component Architecture

```mermaid
graph TB
    subgraph Offline["Offline ingestion (run manually / periodically)"]
        Script["scripts/scrape_products.py"]
        Scraper["scraper/petbarn.py"]
        Script -->|scrape_product url| Scraper
    end

    PB[("petbarn.com.au\nJSON-LD + description HTML")]
    BV[("apps.bazaarvoice.com\nreviews.json feed")]
    Scraper -->|HTTP GET| PB
    Scraper -->|HTTP GET| BV
    Script -->|writes| Data[("data/products.json")]

    subgraph Runtime["Streamlit app (deployed / local)"]
        UI["app.py\nChat UI"]
        Agent["agent/llm.py\nAgent (tool-calling loop)"]
        Tools["agent/tools.py\nTool schemas + dispatcher"]
        Catalog["agent/catalog.py\nFuzzy product matcher"]
        UI --> Agent
        Agent --> Tools
        Tools --> Catalog
    end

    Catalog -->|reads, cached in memory| Data
    Agent <-->|chat.completions.create\ntools=TOOL_SCHEMAS| OpenAI[("OpenAI API\ngpt-4o-mini")]
    User(("User browser")) <--> UI
```

**Key architectural decision:** the runtime path (bottom box) never touches
Petbarn or Bazaarvoice directly — it only reads the JSON file the offline
path produced. This decouples "is Petbarn's site up/unchanged right now"
from "does the demo work right now." See README.md § Design decisions for
the reasoning.

## 4. Major Components

| Component | File(s) | Responsibility |
|---|---|---|
| Live scraper | `scraper/petbarn.py` | HTTP calls + parsing for one product's details and reviews |
| Ingestion script | `scripts/scrape_products.py` | Drives the scraper over 10 curated URLs, writes the cache |
| Data cache | `data/products.json` | Source of truth at chat time |
| Catalog / matcher | `agent/catalog.py` | Loads the cache once, fuzzy-matches free-text names to records |
| Tools | `agent/tools.py` | OpenAI function-calling schemas + Python implementations |
| Agent loop | `agent/llm.py` | Drives the OpenAI tool-calling conversation to a final answer |
| UI | `app.py` | Streamlit chat interface, session state, tool-trace display |

## 5. Runtime Data Flow (one chat turn)

```mermaid
sequenceDiagram
    actor U as User
    participant UI as app.py
    participant A as Agent (agent/llm.py)
    participant O as OpenAI API
    participant T as Tools (agent/tools.py)
    participant C as Catalog (agent/catalog.py)

    U->>UI: "Compare reviews for X and Y"
    UI->>A: agent.run(chat_history)
    A->>O: chat.completions.create(messages, tools)
    O-->>A: tool_calls: get_product_reviews(X), get_product_reviews(Y)
    A->>T: call_tool("get_product_reviews", {product_name: X})
    T->>C: resolve_product(X)
    C-->>T: {match: <product X record>}
    T-->>A: reviews + rating summary for X
    A->>T: call_tool("get_product_reviews", {product_name: Y})
    T->>C: resolve_product(Y)
    C-->>T: {match: <product Y record>}
    T-->>A: reviews + rating summary for Y
    A->>O: chat.completions.create(messages + tool results)
    O-->>A: final answer text
    A-->>UI: AgentResponse(content, tool_calls trace)
    UI-->>U: renders markdown answer + "🔧 tool calls" expander
```

## 6. Offline Ingestion Flow

```mermaid
sequenceDiagram
    participant Dev as Developer
    participant Script as scripts/scrape_products.py
    participant Scraper as scraper/petbarn.py
    participant PB as petbarn.com.au
    participant BV as apps.bazaarvoice.com

    Dev->>Script: uv run python scripts/scrape_products.py
    loop 10 curated product URLs
        Script->>Scraper: scrape_product(url)
        Scraper->>PB: GET product page
        PB-->>Scraper: HTML (ProductGroup JSON-LD + description panel)
        Scraper->>BV: GET reviews.json?productid=...
        BV-->>Scraper: up to 20 reviews, sorted by helpfulness
        Scraper-->>Script: {details..., reviews: [...]}
    end
    Script->>Script: json.dumps(products)
    Script-->>Dev: writes data/products.json
```

## 7. Data Model (summary — see LLD § 6 for exact fields)

Each cached product is one JSON object with: identity (`id`, `name`,
`brand`, `category`), commerce (`price_regular_aud`, `price_member_aud`,
`size`), content (`description`), rating summary
(`rating_value`, `rating_count`), and a `reviews` array (rating, title,
text, recommended flag, verified-purchase flag, date, helpful votes).

## 8. Technology Stack

| Layer | Choice | Why |
|---|---|---|
| LLM | OpenAI `gpt-4o-mini` via Chat Completions | Cheap, reliable native tool-calling |
| Scraping | `requests` only | Both data sources turned out to be plain HTTP/JSON; no headless browser needed |
| UI | Streamlit (`st.chat_message`/`st.chat_input`) | Required by the brief; fastest path to a hosted chat UI |
| Dependency mgmt | `uv` (`pyproject.toml` + `uv.lock`) | Fast, and Streamlit Community Cloud reads `uv.lock` directly |
| Data storage | Flat JSON file | 10 products, read-only at runtime — no database justified |

## 9. Deployment View

Single-process Streamlit app on Streamlit Community Cloud, stateless except
for the read-only `data/products.json` bundled in the repo. Secret
(`OPENAI_API_KEY`) supplied via the platform's Secrets manager, read in
`app.py::resolve_api_key()`. No database, queue, or background worker.

## 10. Non-Functional Notes

- **Reliability**: chat-time behavior doesn't depend on Petbarn's uptime or
  markup staying stable.
- **Cost**: `gpt-4o-mini` + at most ~6 tool round-trips per question keeps
  per-conversation cost low.
- **Latency**: dominated by OpenAI round-trips (typically 2 per turn: one to
  request tool calls, one to produce the final answer); tool execution
  itself is in-memory dict lookups, effectively free.
- **Security**: no user-supplied input reaches the scraper or a shell;
  `product_name` only ever flows into an in-memory fuzzy string match.
