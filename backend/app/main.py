"""Hori backend — FastAPI server that orchestrates the local AI."""

import re
from collections.abc import AsyncIterator

from fastapi import FastAPI, File, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from app import memory, tools, voice
from app.ollama_client import chat_stream, chat_with_tools
from app.personality import SYSTEM_PROMPT

app = FastAPI(title="Hori", version="0.4.0")

# Allow the Tauri frontend (and local browser dev) to call us.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Cap the tool loop so a misbehaving model can't loop forever.
MAX_TOOL_ITERATIONS = 6


class Message(BaseModel):
    role: str  # "user" | "assistant"
    content: str


class ChatRequest(BaseModel):
    messages: list[Message]
    temperature: float = 0.7
    session_id: str | None = None


def _build_messages(req: ChatRequest) -> list[dict]:
    """Compose the full message list sent to the model."""
    latest_user = next(
        (m.content for m in reversed(req.messages) if m.role == "user"),
        "",
    )

    recalled = memory.recall(latest_user, k=5, exclude_session=req.session_id)
    system = SYSTEM_PROMPT + memory.format_recalled(recalled) + _tool_use_hint()

    return [
        {"role": "system", "content": system},
        *[{"role": m.role, "content": m.content} for m in req.messages],
    ]


def _tool_use_hint() -> str:
    """Single-line tool nudge. Kept minimal — listing tools by name or warning
    against JSON leakage primes the model to think about tools constantly,
    which trashes the chat register. The regex sanitizer handles any leakage."""
    return (
        "\n\nTools are available via the API. Call one only when a real fact is "
        "needed that you can't already answer. For greetings, chat, or feelings, "
        "just respond like a person — no tools.\n"
    )


# Patterns that look like Llama is leaking tool-call JSON into its prose.
# We strip these defensively from final replies (the model sometimes
# "thinks aloud" about a tool call instead of using the structured API).
_TOOL_LEAK_PATTERNS = [
    # {"name": "...", "parameters": {...}}  or  {"name": "...", "arguments": {...}}
    re.compile(
        r'\{\s*"name"\s*:\s*"[^"]+"\s*,\s*"(?:parameters|arguments)"\s*:\s*\{[^{}]*\}\s*\}',
        re.DOTALL,
    ),
    # Apologetic preamble that usually surrounds a leaked call
    re.compile(
        r"(?i)\b(?:it looks like|sorry,?|let me try)[^.]*?(?:web search|tool call|search_web)[^.]*?(?:\.|$)\s*",
    ),
]


def _strip_tool_leaks(text: str) -> str:
    """Remove tool-call JSON and surrounding apologies that Llama 3.1 8B
    sometimes leaks into its prose."""
    if not text:
        return text
    cleaned = text
    for pattern in _TOOL_LEAK_PATTERNS:
        cleaned = pattern.sub("", cleaned)
    # Collapse whitespace runs left behind after removal
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    cleaned = re.sub(r" {2,}", " ", cleaned)
    return cleaned.strip()


def _persist_exchange(req: ChatRequest, assistant_reply: str) -> None:
    """Save user's latest message + Hori's final reply to long-term memory."""
    latest_user = next(
        (m for m in reversed(req.messages) if m.role == "user"),
        None,
    )
    if latest_user is not None:
        memory.remember("user", latest_user.content, req.session_id)
    if assistant_reply:
        memory.remember("assistant", assistant_reply, req.session_id)


_CLOSE_INTENT_RE = re.compile(
    r"\b(close|quit|exit|kill|shut\s*down|stop|terminate)\b",
    re.IGNORECASE,
)

# Words that suggest the user actually wants Hori to do something tool-shaped
# (open/close apps, search, time, weather, system info, notes). If none of
# these hit, we don't expose tool schemas at all — Llama 3.1 8B will eagerly
# call tools just because they exist, and that's what makes Hori feel robotic
# during plain chat.
_TOOL_INTENT_RE = re.compile(
    r"\b("
    # action verbs
    r"open|launch|start|run|"
    r"close|quit|exit|kill|shut|terminate|"
    r"search|google|find|look\s*up|lookup|"
    r"save|note|remember|jot|"
    # query words
    r"time|clock|date|day|week|today|"
    r"weather|temperature|forecast|rain|snow|hot|cold|"
    r"cpu|ram|memory|disk|system|"
    # app names (whitelist members)
    r"chrome|edge|firefox|browser|vscode|spotify|discord|steam|obs|"
    r"calculator|calc|notepad|explorer|files"
    r")\b",
    re.IGNORECASE,
)


def _needs_tools(user_text: str) -> bool:
    """Heuristic gate. The model can't call what it doesn't see — withholding
    schemas for plain chat keeps Hori from suggesting a system_info check
    when Sasha just says hi."""
    return bool(_TOOL_INTENT_RE.search(user_text))


def _latest_user_text(messages: list[dict]) -> str:
    for m in reversed(messages):
        if m.get("role") == "user":
            return str(m.get("content", ""))
    return ""


def _correct_app_intent(name: str, user_text: str) -> str:
    """Llama 3.1 8B sometimes picks open_app when the user clearly said 'close'.
    Flip to close_app (and vice versa) based on the user's actual words."""
    if not user_text:
        return name
    wants_close = bool(_CLOSE_INTENT_RE.search(user_text))
    if name == "open_app" and wants_close:
        return "close_app"
    if name == "close_app" and not wants_close:
        # Only flip back if there's a clear open-intent word, to avoid false swaps.
        if re.search(r"\b(open|launch|start|run)\b", user_text, re.IGNORECASE):
            return "open_app"
    return name


async def _run_with_tools(messages: list[dict], temperature: float) -> tuple[str, list[dict]]:
    """Run the tool-call loop until the model produces a final text reply.

    Returns (final_text, tool_invocations) where tool_invocations is a list of
    {name, args, result} dicts useful for debugging or showing in the UI.
    """
    invocations: list[dict] = []
    working = list(messages)
    user_text = _latest_user_text(messages)
    tool_schemas = tools.TOOL_SCHEMAS if _needs_tools(user_text) else None

    for _ in range(MAX_TOOL_ITERATIONS):
        msg = await chat_with_tools(
            working,
            tools=tool_schemas,
            temperature=temperature,
        )

        tool_calls = msg.get("tool_calls") or []
        if not tool_calls:
            return _strip_tool_leaks(msg.get("content", "").strip()), invocations

        # Record the assistant's tool-calling turn so the model can reference it.
        working.append(msg)

        for call in tool_calls:
            fn = call.get("function", {})
            name = fn.get("name", "")
            args = fn.get("arguments") or {}
            name = _correct_app_intent(name, user_text)
            result = tools.dispatch(name, args)
            invocations.append({"name": name, "args": args, "result": result})
            working.append(
                {
                    "role": "tool",
                    "name": name,
                    "content": result,
                }
            )

    # Bailed out of loop — make a final non-tool call to summarize.
    final = await chat_with_tools(working, tools=None, temperature=temperature)
    return final.get("content", "").strip(), invocations


@app.get("/")
async def root():
    return {
        "name": "Hori",
        "version": "0.4.0",
        "status": "alive",
        "memories": memory.stats()["total_memories"],
        "voice": True,
        "tools": [t["function"]["name"] for t in tools.TOOL_SCHEMAS],
    }


@app.post("/chat")
async def chat_endpoint(req: ChatRequest):
    """Send a message, get the full reply when done. Tool calls handled."""
    messages = _build_messages(req)
    reply, invocations = await _run_with_tools(messages, req.temperature)
    _persist_exchange(req, reply)
    return {"reply": reply, "tool_calls": invocations}


@app.post("/chat/stream")
async def chat_stream_endpoint(req: ChatRequest):
    """Stream the reply token-by-token.

    If the model needs to call tools first, those run non-streamed (you'll see
    a brief pause). The final reply is then streamed in the usual way.
    """
    messages = _build_messages(req)

    async def gen() -> AsyncIterator[bytes]:
        # First, resolve any tool calls. This is non-streamed because tool_calls
        # only appear in the final aggregated message, not in chunks.
        working = list(messages)
        invocations: list[dict] = []
        user_text = _latest_user_text(messages)
        tool_schemas = tools.TOOL_SCHEMAS if _needs_tools(user_text) else None

        for _ in range(MAX_TOOL_ITERATIONS):
            msg = await chat_with_tools(
                working,
                tools=tool_schemas,
                temperature=req.temperature,
            )
            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                # If the model already produced a final reply, stream it as one chunk
                # and we're done. (Most "no tool needed" turns land here.)
                content = _strip_tool_leaks(msg.get("content", "").strip())
                if not content:
                    # Llama sometimes emits no text — retry once without tools so
                    # we don't silently freeze the UI.
                    retry = await chat_with_tools(working, tools=None, temperature=req.temperature)
                    content = _strip_tool_leaks(retry.get("content", "").strip())
                if not content:
                    content = "(I lost my words for a second — say that again?)"
                yield content.encode("utf-8")
                _persist_exchange(req, content)
                return

            working.append(msg)
            for call in tool_calls:
                fn = call.get("function", {})
                name = fn.get("name", "")
                args = fn.get("arguments") or {}
                name = _correct_app_intent(name, user_text)
                result = tools.dispatch(name, args)
                invocations.append({"name": name, "args": args, "result": result})
                working.append(
                    {
                        "role": "tool",
                        "name": name,
                        "content": result,
                    }
                )

        # If we've exhausted iterations, do one final non-streamed call without tools.
        final_msg = await chat_with_tools(working, tools=None, temperature=req.temperature)
        text = _strip_tool_leaks(final_msg.get("content", "").strip())
        if not text:
            text = "(I got tangled up in my own thoughts — try asking again?)"
        yield text.encode("utf-8")
        _persist_exchange(req, text)

    return StreamingResponse(gen(), media_type="text/plain")


# ---------- Memory management endpoints ----------


@app.get("/memory/stats")
async def memory_stats():
    return memory.stats()


class RecallQuery(BaseModel):
    query: str
    k: int = 5


@app.post("/memory/search")
async def memory_search(q: RecallQuery):
    return {"results": memory.recall(q.query, k=q.k)}


@app.delete("/memory/all")
async def memory_clear():
    deleted = memory.clear_all()
    return {"deleted": deleted}


# ---------- Voice endpoints ----------


@app.post("/voice/transcribe")
async def voice_transcribe(audio: UploadFile = File(...)):
    audio_bytes = await audio.read()
    text = voice.transcribe(audio_bytes)
    return {"text": text}


class SpeakRequest(BaseModel):
    text: str


@app.post("/voice/speak")
async def voice_speak(req: SpeakRequest):
    wav_bytes = voice.synthesize(req.text)
    return Response(content=wav_bytes, media_type="audio/wav")
