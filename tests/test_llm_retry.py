"""Unit tests for agent/llm.py's retry/backoff behavior (HLD 3.7, LLD 4.5).

Mocks the OpenAI client so these tests don't call the real API or depend on
API keys / network access.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from openai import APIConnectionError, RateLimitError

# openai 3.x vendors its HTTP client as `httpx2` rather than depending on
# the real `httpx` package, so its error classes expect httpx2 request/
# response objects.
import httpx2

from agent import llm


def _rate_limit_error() -> RateLimitError:
    request = httpx2.Request("POST", "https://api.openai.com/v1/chat/completions")
    response = httpx2.Response(429, request=request)
    return RateLimitError("rate limited", response=response, body=None)


def _connection_error() -> APIConnectionError:
    request = httpx2.Request("POST", "https://api.openai.com/v1/chat/completions")
    return APIConnectionError(request=request)


@pytest.fixture
def agent(monkeypatch):
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)  # skip real backoff delays
    a = llm.Agent(api_key="test-key")
    a._client = MagicMock()
    return a


def test_create_completion_retries_then_succeeds(agent):
    ok_response = MagicMock()
    agent._client.chat.completions.create.side_effect = [_rate_limit_error(), ok_response]

    result = agent._create_completion([{"role": "user", "content": "hi"}])

    assert result is ok_response
    assert agent._client.chat.completions.create.call_count == 2


def test_create_completion_gives_up_after_max_attempts(agent):
    agent._client.chat.completions.create.side_effect = _connection_error()

    result = agent._create_completion([{"role": "user", "content": "hi"}])

    assert result is None
    assert agent._client.chat.completions.create.call_count == llm.MAX_API_ATTEMPTS


def test_run_returns_fallback_message_when_api_unavailable(agent):
    agent._client.chat.completions.create.side_effect = _connection_error()

    response = agent.run([{"role": "user", "content": "hi"}])

    assert response.content == llm.FALLBACK_MESSAGE
    assert response.tool_calls == []


def test_run_returns_plain_text_when_no_tool_calls(agent):
    message = MagicMock(tool_calls=None, content="Hello there!")
    completion = MagicMock()
    completion.choices = [MagicMock(message=message)]
    agent._client.chat.completions.create.return_value = completion

    response = agent.run([{"role": "user", "content": "hi"}])

    assert response.content == "Hello there!"
    assert response.tool_calls == []
