"""OpenAI tool-calling agent loop for the Petbarn shopping assistant."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

from openai import APIConnectionError, APIStatusError, OpenAI, RateLimitError

from agent.tools import TOOL_SCHEMAS, call_tool

DEFAULT_MODEL = "gpt-5.4-nano-2026-03-17"
MAX_TOOL_ITERATIONS = 6
MAX_API_ATTEMPTS = 3
INITIAL_BACKOFF_SECONDS = 1.0

FALLBACK_MESSAGE = (
    "I'm having trouble reaching the assistant service right now (rate limit or "
    "API error) even after a few retries. Please try again in a moment."
)

SYSTEM_PROMPT = """You are a helpful shopping assistant for Petbarn, an Australian pet \
retailer. You answer questions about a specific, limited catalog of products using \
the tools available to you. You have no built-in knowledge of Petbarn's catalog, \
prices, or reviews, so you must call a tool before making any factual claim about a \
product.

Guidelines:
- Always call get_product_details and/or get_product_reviews before answering a \
question about a specific product; never invent prices, specs, or review content.
- If a tool reports a product name as ambiguous or not found, ask the user to \
clarify (list the candidates it gave you), or call list_products - don't guess.
- When asked about sentiment, pros/cons, or "what people are saying", ground your \
answer in the actual review text from get_product_reviews - quote or paraphrase \
specific reviews rather than only citing the star rating.
- When comparing two products, call get_product_reviews (and/or \
get_product_details) once per product, then contrast them directly.
- Keep answers concise and conversational, formatted with markdown when it helps \
(short bullet lists for pros/cons, etc).
- If the user asks about something outside this catalog, say so plainly and offer \
to list what is available.
"""


@dataclass
class ToolCallTrace:
    name: str
    arguments: dict[str, Any]
    result: dict[str, Any]


@dataclass
class AgentResponse:
    content: str
    tool_calls: list[ToolCallTrace] = field(default_factory=list)


class Agent:
    """Thin wrapper around the OpenAI Chat Completions tool-calling loop."""

    def __init__(self, api_key: str, model: str = DEFAULT_MODEL):
        self._client = OpenAI(api_key=api_key)
        self._model = model

    def run(self, messages: list[dict[str, Any]]) -> AgentResponse:
        """Run the tool-calling loop given chat history in OpenAI message format.

        `messages` should NOT include the system prompt - it's injected here.
        Returns the final assistant text plus a trace of every tool call made
        along the way (for UI transparency). Does not mutate the input list.
        """
        working_messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            *(dict(m) for m in messages),
        ]
        trace: list[ToolCallTrace] = []

        for _ in range(MAX_TOOL_ITERATIONS):
            response = self._create_completion(working_messages)
            if response is None:
                return AgentResponse(content=FALLBACK_MESSAGE, tool_calls=trace)
            choice = response.choices[0].message

            if not choice.tool_calls:
                return AgentResponse(content=choice.content or "", tool_calls=trace)

            working_messages.append(
                {
                    "role": "assistant",
                    "content": choice.content,
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.function.name,
                                "arguments": tc.function.arguments,
                            },
                        }
                        for tc in choice.tool_calls
                    ],
                }
            )

            for tc in choice.tool_calls:
                try:
                    arguments = json.loads(tc.function.arguments or "{}")
                except json.JSONDecodeError:
                    arguments = {}
                result = call_tool(tc.function.name, arguments)
                trace.append(
                    ToolCallTrace(name=tc.function.name, arguments=arguments, result=result)
                )
                working_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": json.dumps(result, ensure_ascii=False),
                    }
                )

        return AgentResponse(
            content=(
                "I wasn't able to finish looking that up after several tool calls - "
                "could you rephrase or narrow your question?"
            ),
            tool_calls=trace,
        )

    def _create_completion(self, working_messages: list[dict[str, Any]]):
        """Call the Chat Completions API with exponential backoff on rate limits/API errors.

        Returns None (instead of raising) once retries are exhausted, so the
        caller can degrade to a friendly fallback message rather than crashing
        the session.
        """
        delay = INITIAL_BACKOFF_SECONDS
        for attempt in range(1, MAX_API_ATTEMPTS + 1):
            try:
                return self._client.chat.completions.create(
                    model=self._model,
                    messages=working_messages,
                    tools=TOOL_SCHEMAS,
                    tool_choice="auto",
                )
            except (RateLimitError, APIConnectionError, APIStatusError):
                if attempt >= MAX_API_ATTEMPTS:
                    return None
                time.sleep(delay)
                delay *= 2
        return None
