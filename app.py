"""Streamlit chatbot for the Petbarn product-catalog GenAI POC.

The assistant answers questions about a curated set of Petbarn products by
calling tools (agent/tools.py) that read from a pre-scraped cache
(data/products.json, built by scripts/scrape_products.py) rather than
guessing from the LLM's own training data.
"""

from __future__ import annotations

import dataclasses
import os

import streamlit as st
from dotenv import load_dotenv

from agent.catalog import list_catalog
from agent.llm import Agent, DEFAULT_MODEL

load_dotenv()

st.set_page_config(page_title="Petbarn Product Assistant", page_icon="🐾", layout="wide")

EXAMPLE_PROMPTS = [
    "What are people saying about the price and quality of the Black Hawk Lamb and Rice dog food?",
    "Compare the reviews between the Black Hawk Lamb and Rice and Black Hawk Chicken and Rice dog food.",
    "List the main pros and cons based on recent customer feedback for the Kong Classic Dog Toy.",
    "Which cat food has better reviews, Royal Canin Indoor or Hill's Science Diet Sensitive Stomach & Skin?",
    "What does the Breeders Choice Cat Litter cost and what's it made of?",
]


def resolve_api_key() -> str | None:
    try:
        if "OPENAI_API_KEY" in st.secrets:
            return st.secrets["OPENAI_API_KEY"]
    except Exception:
        pass
    if os.environ.get("OPENAI_API_KEY"):
        return os.environ["OPENAI_API_KEY"]
    return st.session_state.get("manual_api_key")


def resolve_model() -> str:
    try:
        if "MODEL_NAME" in st.secrets:
            return st.secrets["MODEL_NAME"]
    except Exception:
        pass
    return os.environ.get("MODEL_NAME", DEFAULT_MODEL)


@st.cache_resource(show_spinner=False)
def get_agent(api_key: str, model: str) -> Agent:
    return Agent(api_key=api_key, model=model)


def render_tool_trace(tool_calls: list[dict]) -> None:
    if not tool_calls:
        return
    with st.expander(f"🔧 {len(tool_calls)} tool call(s)", expanded=False):
        for tc in tool_calls:
            st.markdown(f"**`{tc['name']}`**  `{tc['arguments']}`")
            st.json(tc["result"], expanded=False)


def render_sidebar() -> None:
    with st.sidebar:
        st.header("🐾 Petbarn Product Assistant")
        st.caption(
            "Ask about pricing, specs, or what customers think of products in "
            "the catalog below. Answers are grounded in real scraped Petbarn "
            "product data and customer reviews - the model calls tools rather "
            "than guessing."
        )

        st.subheader("Catalog")
        for p in list_catalog():
            rating = p.get("rating_value")
            count = p.get("rating_count")
            rating_str = f"⭐ {rating:.2f} ({count})" if rating else "no rating"
            st.markdown(f"- **{p['name']}**  \n  {p['brand']} · {rating_str}")

        st.divider()
        st.subheader("Try asking")
        for prompt in EXAMPLE_PROMPTS:
            if st.button(prompt, key=f"example-{prompt}", use_container_width=True):
                st.session_state.pending_prompt = prompt

        st.divider()
        if st.button("Clear conversation", use_container_width=True):
            st.session_state.messages = []
            st.rerun()


def render_missing_key_notice() -> str | None:
    st.info(
        "This app needs an OpenAI API key to run the chatbot. Paste one below "
        "to try it out - it's used only for this browser session and never "
        "stored."
    )
    key = st.text_input("OpenAI API key", type="password", key="manual_api_key_input")
    if key:
        st.session_state.manual_api_key = key
        st.rerun()
    return None


def main() -> None:
    render_sidebar()

    st.title("Petbarn Product Assistant")
    st.caption(
        "GenAI + scraping POC · agentic chatbot over a real, scraped Petbarn "
        "product & review catalog"
    )

    api_key = resolve_api_key()
    if not api_key:
        render_missing_key_notice()
        st.stop()

    if "messages" not in st.session_state:
        st.session_state.messages = []

    for msg in st.session_state.messages:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            if msg["role"] == "assistant":
                render_tool_trace(msg.get("tool_trace", []))

    pending_prompt = st.session_state.pop("pending_prompt", None)
    prompt = st.chat_input("Ask about a product, e.g. 'What do people think of the Kong toy?'")
    prompt = prompt or pending_prompt
    prompt = prompt.strip() if prompt else prompt

    if not prompt:
        return

    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    with st.chat_message("assistant"):
        with st.spinner("Looking that up..."):
            try:
                agent = get_agent(api_key, resolve_model())
                history = [
                    {"role": m["role"], "content": m["content"]}
                    for m in st.session_state.messages
                ]
                response = agent.run(history)
            except Exception as exc:  # noqa: BLE001 - surface any API/tool error in the chat itself
                response = None
                st.error(f"Something went wrong: {exc}")

        if response is not None:
            st.markdown(response.content)
            tool_trace = [dataclasses.asdict(tc) for tc in response.tool_calls]
            render_tool_trace(tool_trace)
            st.session_state.messages.append(
                {
                    "role": "assistant",
                    "content": response.content,
                    "tool_trace": tool_trace,
                }
            )


if __name__ == "__main__":
    main()
