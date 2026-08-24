# Petbarn Product Assistant

A Streamlit chatbot that answers questions about Petbarn products using scraped product and review data.

## Running locally

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync
cp .env.example .env   # then fill in OPENAI_API_KEY
uv run streamlit run app.py
```

Open the printed local URL (defaults to http://localhost:8501).

Two optional settings (env var or Streamlit secret, both have defaults):
`MODEL_NAME` (defaults to `gpt-5.4-nano-2026-03-17`) and `CACHE_PATH` (defaults to
`data/products.json`) — see `.env.example`.

## Running with Docker

```bash
docker build -t petbarn-assistant .
docker run -p 8501:8501 -e OPENAI_API_KEY=sk-... petbarn-assistant
```

Open http://localhost:8501.
