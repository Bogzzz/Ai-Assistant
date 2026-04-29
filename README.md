# Hori

A private, local AI assistant that lives on your PC.

## Stack

- **Brain**: Llama 3.1 8B via Ollama (running on GPU)
- **Backend**: Python 3.13 + FastAPI
- **Frontend**: Tauri + React + TypeScript (planned)
- **Memory**: ChromaDB (planned, Phase 2)
- **Voice**: Whisper + XTTSv2 (planned, Phase 3)
- **Tools**: pywinauto, pyautogui (planned, Phase 4)

## Project layout

```
Hori/
├── backend/          # Python FastAPI server
│   ├── .venv/        # virtualenv (gitignored)
│   ├── app/
│   │   ├── main.py           # FastAPI entry point
│   │   ├── ollama_client.py  # Ollama API wrapper
│   │   └── personality.py    # Hori's persona / system prompt
│   └── requirements.txt
└── frontend/         # Tauri + React (added in Phase 1.5)
```

## Run the backend

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
uvicorn app.main:app --reload --port 8765
```

Then open http://localhost:8765/docs for interactive API docs.

## Phases

1. ✅ Ollama + Llama 3.1 8B running on GPU
2. ✅ FastAPI backend + streaming chat
3. ✅ React chat UI + auto-listen (Silero VAD)
4. ✅ Persistent memory (ChromaDB) — Hori remembers across sessions
5. ✅ Voice in/out — Whisper STT + Piper TTS
6. ✅ Tool use — time, system info, web/weather, open apps/URLs, notes
7. ⏳ Wake word + Tauri native window + tray app

## API

### Chat
- `POST /chat` — full reply, persists exchange to memory
- `POST /chat/stream` — streamed reply, persists when done

### Memory
- `GET /memory/stats` — memory count
- `POST /memory/search` — `{query, k}` returns top-k relevant memories
- `DELETE /memory/all` — wipe everything (for testing)

### Voice
- `POST /voice/transcribe` — multipart form `audio`, returns `{text}`. Whisper-base on CPU.
- `POST /voice/speak` — `{text}` → audio/wav blob. Piper Amy en-US medium.

The frontend assigns each browser session a UUID (kept in `localStorage`).
Past memories from *other* sessions are recalled and injected as context;
current-session messages are excluded so the model isn't shown its own
in-flight messages twice.

## Voice setup

Piper voice model files (`.onnx`) are not committed to the repo because
they're too large for GitHub. Download them yourself:

1. Go to https://huggingface.co/rhasspy/piper-voices
2. Grab `en_US-amy-medium.onnx` (default) or any other voice
3. Place the `.onnx` file in `backend/voices/`
4. The matching `.json` config is already in the repo

Whisper auto-downloads the `base` model (~140MB) to
`~/.cache/huggingface/` on first transcribe call.
