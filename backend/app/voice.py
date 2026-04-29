"""Speech in / out for Hori.

- Whisper (faster-whisper) for speech-to-text
- Piper for text-to-speech

Both models are lazy-loaded on first use so the server boots fast.
"""

from __future__ import annotations

import io
import wave
from pathlib import Path

# Module-level caches — first call to each function triggers load.
_whisper_model = None
_piper_voice = None

_VOICES_DIR = Path(__file__).resolve().parent.parent / "voices"
_PIPER_MODEL_PATH = _VOICES_DIR / "en_US-libritts_r-medium.onnx"


def _get_whisper():
    """Lazy-load Whisper. ~140 MB model, runs on CPU."""
    global _whisper_model
    if _whisper_model is None:
        from faster_whisper import WhisperModel

        _whisper_model = WhisperModel(
            "base",
            device="cpu",
            compute_type="int8",  # int8 keeps it fast and small
        )
    return _whisper_model


def _get_piper():
    """Lazy-load Piper voice (Amy, en_US, medium quality)."""
    global _piper_voice
    if _piper_voice is None:
        from piper import PiperVoice

        if not _PIPER_MODEL_PATH.exists():
            raise FileNotFoundError(
                f"Piper voice not found at {_PIPER_MODEL_PATH}. "
                "Download from https://huggingface.co/rhasspy/piper-voices"
            )
        _piper_voice = PiperVoice.load(str(_PIPER_MODEL_PATH))
    return _piper_voice


def transcribe(audio_bytes: bytes) -> str:
    """Convert recorded audio (any format Whisper accepts) to text.

    Browsers typically send WebM/Opus from MediaRecorder. faster-whisper handles
    most formats via FFmpeg-style decoding internally.
    """
    model = _get_whisper()

    # faster-whisper accepts a file path or numpy array. To support raw bytes
    # without a temp file, we hand it a BytesIO — it'll detect the format.
    buf = io.BytesIO(audio_bytes)

    segments, _info = model.transcribe(buf, beam_size=1, vad_filter=True)
    return " ".join(s.text for s in segments).strip()


def synthesize(text: str) -> bytes:
    """Convert text to a WAV audio blob (16-bit PCM)."""
    voice = _get_piper()

    # Piper writes to a wave.Wave_write object — we feed it an in-memory buffer.
    out = io.BytesIO()
    with wave.open(out, "wb") as wf:
        voice.synthesize_wav(text, wf)
    out.seek(0)
    return out.read()
