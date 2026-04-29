"""Persistent memory for Hori — vector store of past conversation snippets.

Each "memory" is one user message OR one assistant reply, with metadata.
On a new message, we semantic-search the store for the top-k most relevant
past memories and inject them into the system prompt as recalled context.
"""

from __future__ import annotations

import time
import uuid
from pathlib import Path

import chromadb
from chromadb.config import Settings

# Persisted to disk so memories survive restarts.
_DB_PATH = Path(__file__).resolve().parent.parent / "memory" / "chroma_db"
_DB_PATH.mkdir(parents=True, exist_ok=True)

_client = chromadb.PersistentClient(
    path=str(_DB_PATH),
    settings=Settings(anonymized_telemetry=False),
)

# ChromaDB's default embedding function is all-MiniLM-L6-v2 via ONNX.
# Runs locally, no network calls. Fast (~10ms per embed on CPU).
_collection = _client.get_or_create_collection(name="hori_memories")

# Distances above this are treated as "not really related" and dropped from
# recall. ChromaDB's default L2 on normalized embeddings puts strong matches
# near 0.5-0.9 and noise near 1.0+. Tune if recall feels too dry or too noisy.
MAX_DISTANCE = 1.0


def remember(role: str, content: str, session_id: str | None = None) -> None:
    """Persist a single message into long-term memory.

    Skips trivially short messages — a one-word "hi" isn't worth recalling later.
    """
    text = content.strip()
    if len(text) < 12:
        return

    _collection.add(
        ids=[str(uuid.uuid4())],
        documents=[text],
        metadatas=[
            {
                "role": role,
                "timestamp": time.time(),
                "session_id": session_id or "",
            }
        ],
    )


def recall(query: str, k: int = 5, exclude_session: str | None = None) -> list[dict]:
    """Return the top-k most relevant past memories for a given query.

    If `exclude_session` is set, results from that session are filtered out so
    the model doesn't get its own current-conversation messages handed back.
    """
    text = query.strip()
    if not text:
        return []

    # Over-fetch a bit so we still have results after filtering.
    n_results = min(k * 3 if exclude_session else k, _collection.count() or 1)
    if n_results == 0:
        return []

    res = _collection.query(query_texts=[text], n_results=n_results)

    out: list[dict] = []
    for doc, meta, dist in zip(
        res["documents"][0],
        res["metadatas"][0],
        res["distances"][0],
        strict=True,
    ):
        meta = meta or {}
        if exclude_session and meta.get("session_id") == exclude_session:
            continue
        if dist > MAX_DISTANCE:
            continue
        out.append({"content": doc, "role": meta.get("role"), "distance": dist, **meta})
        if len(out) >= k:
            break
    return out


def format_recalled(memories: list[dict]) -> str:
    """Render recalled memories as a block to drop into the system prompt."""
    if not memories:
        return ""

    lines = ["", "# What you remember from past conversations with Sasha", ""]
    for m in memories:
        speaker = "Sasha" if m["role"] == "user" else "you (Hori)"
        lines.append(f"- {speaker} once said: \"{m['content']}\"")
    lines.append("")
    lines.append(
        "Use these naturally if they're relevant. Don't list them back at him; just let "
        "them inform what you say. If something contradicts what he says now, trust the present."
    )
    return "\n".join(lines)


def stats() -> dict:
    """Quick health check / debug info."""
    return {"total_memories": _collection.count()}


def clear_all() -> int:
    """Wipe everything. Returns count of items deleted. Use with care."""
    global _collection
    count = _collection.count()
    _client.delete_collection(name="hori_memories")
    _collection = _client.get_or_create_collection(name="hori_memories")
    return count
