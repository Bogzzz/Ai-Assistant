"""Thin async wrapper around the Ollama HTTP API.

Adds a `chat_with_tools` helper that returns the parsed response (content +
optional tool_calls) so the caller can run the tool-execution loop.
"""

from collections.abc import AsyncIterator
from typing import Any

import httpx

OLLAMA_URL = "http://localhost:11434"
MODEL = "llama3.1:8b"

# Ollama defaults num_ctx to 2048 tokens, which silently truncates conversation
# history once the system prompt + recalled memories + a few turns add up.
# Llama 3.1 supports 128k natively; 8192 is plenty for long chats and keeps
# VRAM reasonable on an 8B model.
NUM_CTX = 8192


def _options(temperature: float) -> dict[str, Any]:
    return {"temperature": temperature, "num_ctx": NUM_CTX}


async def chat(
    messages: list[dict],
    model: str = MODEL,
    temperature: float = 0.7,
) -> str:
    """Non-streaming chat. Returns the final assistant text."""
    async with httpx.AsyncClient(timeout=120.0) as client:
        r = await client.post(
            f"{OLLAMA_URL}/api/chat",
            json={
                "model": model,
                "messages": messages,
                "stream": False,
                "options": _options(temperature),
            },
        )
        r.raise_for_status()
        return r.json()["message"]["content"]


async def chat_with_tools(
    messages: list[dict],
    tools: list[dict] | None = None,
    model: str = MODEL,
    temperature: float = 0.7,
) -> dict[str, Any]:
    """Non-streaming chat that may return tool_calls instead of content.

    Returns the raw `message` object: `{role, content, tool_calls?}`.
    """
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": False,
        "options": _options(temperature),
    }
    if tools:
        payload["tools"] = tools

    async with httpx.AsyncClient(timeout=120.0) as client:
        r = await client.post(f"{OLLAMA_URL}/api/chat", json=payload)
        r.raise_for_status()
        return r.json()["message"]


async def chat_stream(
    messages: list[dict],
    model: str = MODEL,
    temperature: float = 0.7,
) -> AsyncIterator[str]:
    """Streaming chat. No tool calling — for plain conversational replies."""
    async with httpx.AsyncClient(timeout=120.0) as client:
        async with client.stream(
            "POST",
            f"{OLLAMA_URL}/api/chat",
            json={
                "model": model,
                "messages": messages,
                "stream": True,
                "options": _options(temperature),
            },
        ) as r:
            r.raise_for_status()
            async for line in r.aiter_lines():
                if not line:
                    continue
                import json
                data = json.loads(line)
                chunk = data.get("message", {}).get("content", "")
                if chunk:
                    yield chunk
                if data.get("done"):
                    return
