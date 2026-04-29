import { useEffect, useRef, useState } from "react";
import { MicVAD, utils as vadUtils } from "@ricky0123/vad-web";
import "./App.css";

type Role = "user" | "assistant";

interface Message {
  role: Role;
  content: string;
}

const BACKEND_URL = "http://127.0.0.1:8765";
const SESSION_KEY = "hori.session_id";
const VOICE_PREF_KEY = "hori.voice_enabled";
const AUTO_LISTEN_KEY = "hori.auto_listen";

function getOrCreateSessionId(): string {
  let id = localStorage.getItem(SESSION_KEY);
  if (!id) {
    id = crypto.randomUUID();
    localStorage.setItem(SESSION_KEY, id);
  }
  return id;
}

function App() {
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [isStreaming, setIsStreaming] = useState(false);
  const [isRecording, setIsRecording] = useState(false);
  const [isTranscribing, setIsTranscribing] = useState(false);
  const [voiceEnabled, setVoiceEnabled] = useState(
    () => localStorage.getItem(VOICE_PREF_KEY) === "true",
  );
  const [autoListen, setAutoListen] = useState(
    () => localStorage.getItem(AUTO_LISTEN_KEY) === "true",
  );
  const [autoListenStatus, setAutoListenStatus] = useState<"off" | "loading" | "listening" | "speaking" | "error">("off");
  const [sessionId, setSessionId] = useState(() => getOrCreateSessionId());
  const [memoryCount, setMemoryCount] = useState<number | null>(null);

  const scrollRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const audioChunksRef = useRef<Blob[]>([]);
  const audioElementRef = useRef<HTMLAudioElement | null>(null);
  // Bumped on every speak() call so a stale fetch can detect it lost the race.
  const speakGenRef = useRef(0);
  const vadRef = useRef<MicVAD | null>(null);
  // Refs used as synchronous gates so two callbacks can't both pass the
  // "is something already in flight?" check. State is just for UI rendering.
  const isStreamingRef = useRef(false);
  const isTranscribingRef = useRef(false);
  const horiSpeakingRef = useRef(false);
  // VAD callback captures send() once at startVAD time, so its closure freezes
  // `messages` at that snapshot (usually empty). Mirror state into refs so
  // send() reads the latest values regardless of which closure called it.
  const messagesRef = useRef<Message[]>([]);
  const sessionIdRef = useRef<string>(sessionId);

  useEffect(() => {
    messagesRef.current = messages;
  }, [messages]);

  useEffect(() => {
    sessionIdRef.current = sessionId;
  }, [sessionId]);

  useEffect(() => {
    scrollRef.current?.scrollTo({
      top: scrollRef.current.scrollHeight,
      behavior: "smooth",
    });
  }, [messages]);

  useEffect(() => {
    inputRef.current?.focus();
    refreshMemoryCount();
  }, []);

  useEffect(() => {
    localStorage.setItem(VOICE_PREF_KEY, String(voiceEnabled));
  }, [voiceEnabled]);

  useEffect(() => {
    localStorage.setItem(AUTO_LISTEN_KEY, String(autoListen));

    if (autoListen) {
      startVAD();
    } else {
      stopVAD();
    }

    return () => {
      stopVAD();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoListen]);

  async function refreshMemoryCount() {
    try {
      const r = await fetch(`${BACKEND_URL}/memory/stats`);
      if (r.ok) {
        const data = await r.json();
        setMemoryCount(data.total_memories);
      }
    } catch {
      // ignore
    }
  }

  async function startVAD() {
    if (vadRef.current) return;
    setAutoListenStatus("loading");
    try {
      // Dynamically import ORT only when we actually need it. Configure to
      // single-threaded mode so we don't need SharedArrayBuffer / COOP-COEP
      // headers from the dev server.
      const ort = await import("onnxruntime-web");
      ort.env.wasm.numThreads = 1;
      ort.env.wasm.wasmPaths = "/vad/";

      const vad = await MicVAD.new({
        baseAssetPath: "/vad/",
        onnxWASMBasePath: "/vad/",
        model: "v5",
        // Don't fire for the tiniest blip; require a real utterance.
        minSpeechFrames: 4,
        // Try to suppress feedback from Hori's own voice through the speakers.
        additionalAudioConstraints: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
        onSpeechStart: () => {
          // If Hori is talking or processing, ignore — likely her voice or echo.
          if (
            isStreamingRef.current ||
            isTranscribingRef.current ||
            horiSpeakingRef.current
          ) {
            return;
          }
          setAutoListenStatus("speaking");
        },
        onSpeechEnd: async (audio: Float32Array) => {
          if (
            isStreamingRef.current ||
            isTranscribingRef.current ||
            horiSpeakingRef.current
          ) {
            setAutoListenStatus("listening");
            return;
          }
          setAutoListenStatus("listening");
          // Encode 16kHz Float32 PCM → WAV blob.
          const wav = vadUtils.encodeWAV(audio);
          const blob = new Blob([wav], { type: "audio/wav" });
          await transcribeAndSend(blob);
        },
        onVADMisfire: () => {
          setAutoListenStatus("listening");
        },
      });
      vadRef.current = vad;
      vad.start();
      setAutoListenStatus("listening");
    } catch (err) {
      console.error("VAD init failed:", err);
      setAutoListenStatus("error");
      const msg = err instanceof Error ? err.message : String(err);
      alert(
        "Could not start auto-listen.\n\n" +
          `Error: ${msg}\n\n` +
          "Open DevTools Console (F12) for the full stack trace. " +
          "Hori will fall back to the manual mic button.",
      );
    }
  }

  function stopVAD() {
    if (vadRef.current) {
      try {
        vadRef.current.pause();
        vadRef.current.destroy();
      } catch {
        // ignore — best-effort cleanup
      }
      vadRef.current = null;
    }
    setAutoListenStatus("off");
  }

  function startFreshChat() {
    const newId = crypto.randomUUID();
    localStorage.setItem(SESSION_KEY, newId);
    setSessionId(newId);
    setMessages([]);
    inputRef.current?.focus();
  }

  async function speak(text: string) {
    // Claim this generation up front so a parallel speak() can detect that it
    // was superseded — without this, two fast fetches could finish back-to-back
    // and both call audio.play(), overlapping Hori with herself.
    const myGen = ++speakGenRef.current;
    try {
      if (audioElementRef.current) {
        audioElementRef.current.pause();
        audioElementRef.current = null;
      }
      const r = await fetch(`${BACKEND_URL}/voice/speak`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text }),
      });
      if (myGen !== speakGenRef.current) return;
      if (!r.ok) return;
      const blob = await r.blob();
      if (myGen !== speakGenRef.current) return;
      // Newer speak claimed the slot while we were decoding — bail.
      if (audioElementRef.current) {
        audioElementRef.current.pause();
      }
      const url = URL.createObjectURL(blob);
      const audio = new Audio(url);
      audioElementRef.current = audio;
      horiSpeakingRef.current = true;
      audio.onended = () => {
        URL.revokeObjectURL(url);
        if (audioElementRef.current === audio) {
          horiSpeakingRef.current = false;
        }
      };
      audio.onerror = () => {
        if (audioElementRef.current === audio) {
          horiSpeakingRef.current = false;
        }
      };
      await audio.play();
    } catch (err) {
      console.error("speak failed:", err);
      if (myGen === speakGenRef.current) {
        horiSpeakingRef.current = false;
      }
    }
  }

  async function send(textOverride?: string) {
    const text = (textOverride ?? input).trim();
    // Synchronous gate. setIsStreaming below is async — by the time it lands,
    // a second send() could have already passed an `isStreaming` state check.
    if (!text || isStreamingRef.current) return;
    isStreamingRef.current = true;

    // Read from refs, not closure: voice path goes through the VAD callback
    // whose closure froze `messages` and `sessionId` at startVAD time.
    const baseMessages = messagesRef.current;
    const next: Message[] = [...baseMessages, { role: "user", content: text }];
    setMessages([...next, { role: "assistant", content: "" }]);
    setInput("");
    setIsStreaming(true);

    try {
      const res = await fetch(`${BACKEND_URL}/chat/stream`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ messages: next, session_id: sessionIdRef.current }),
      });

      if (!res.body) throw new Error("no response body");
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        setMessages((prev) => {
          const copy = [...prev];
          copy[copy.length - 1] = { role: "assistant", content: buffer };
          return copy;
        });
      }

      if (voiceEnabled && buffer.trim()) {
        // Claim the "Hori is speaking" gate now, before the TTS fetch starts —
        // otherwise VAD has a window where both isStreaming and horiSpeaking
        // are false and a phantom utterance can launch a second send().
        horiSpeakingRef.current = true;
        speak(buffer);
      }
    } catch (err) {
      setMessages((prev) => {
        const copy = [...prev];
        copy[copy.length - 1] = {
          role: "assistant",
          content: `(error talking to backend: ${err instanceof Error ? err.message : String(err)})`,
        };
        return copy;
      });
    } finally {
      setIsStreaming(false);
      isStreamingRef.current = false;
      inputRef.current?.focus();
      refreshMemoryCount();
    }
  }

  async function startRecording() {
    if (isRecording || isStreaming || isTranscribing) return;

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const recorder = new MediaRecorder(stream);
      audioChunksRef.current = [];

      recorder.ondataavailable = (e) => {
        if (e.data.size > 0) audioChunksRef.current.push(e.data);
      };

      recorder.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        const blob = new Blob(audioChunksRef.current, { type: "audio/webm" });
        await transcribeAndSend(blob);
      };

      mediaRecorderRef.current = recorder;
      recorder.start();
      setIsRecording(true);
    } catch (err) {
      console.error("microphone access failed:", err);
      alert(
        "Could not access the microphone. " +
          "Make sure your browser has permission and a mic is plugged in.",
      );
    }
  }

  function stopRecording() {
    if (!isRecording || !mediaRecorderRef.current) return;
    mediaRecorderRef.current.stop();
    setIsRecording(false);
  }

  async function transcribeAndSend(blob: Blob) {
    if (isTranscribingRef.current || isStreamingRef.current) return;
    isTranscribingRef.current = true;
    setIsTranscribing(true);
    try {
      const form = new FormData();
      form.append("audio", blob, "recording.wav");
      const r = await fetch(`${BACKEND_URL}/voice/transcribe`, {
        method: "POST",
        body: form,
      });
      if (!r.ok) throw new Error(`transcribe ${r.status}`);
      const data = (await r.json()) as { text: string };
      const text = data.text.trim();
      if (text) {
        await send(text);
      }
    } catch (err) {
      console.error("transcribe failed:", err);
    } finally {
      setIsTranscribing(false);
      isTranscribingRef.current = false;
    }
  }

  function onKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  }

  const micBusy = isRecording || isTranscribing;
  const micLabel = isRecording ? "■" : isTranscribing ? "…" : "🎙";
  const micTitle = isRecording
    ? "Stop recording"
    : isTranscribing
    ? "Transcribing…"
    : "Click to record manually";

  const autoListenLabelMap = {
    off: "auto-listen off",
    loading: "starting…",
    listening: "listening",
    speaking: "hearing you",
    error: "error",
  };

  return (
    <div className="app">
      <header className="header">
        <div className="header-left">
          <div className="title">Hori</div>
          <div className="subtitle">
            {memoryCount !== null ? `${memoryCount} memories` : "loading…"} ·{" "}
            {autoListen ? autoListenLabelMap[autoListenStatus] : "manual mic"}
          </div>
        </div>
        <div className="header-actions">
          <button
            className={`ghost-btn ${autoListen ? "active" : ""}`}
            onClick={() => setAutoListen((v) => !v)}
            title={
              autoListen
                ? "Auto-listen on (click to disable)"
                : "Auto-listen off (click to enable hands-free)"
            }
          >
            {autoListen ? "👂" : "👂🏻"}
          </button>
          <button
            className={`ghost-btn ${voiceEnabled ? "active" : ""}`}
            onClick={() => setVoiceEnabled((v) => !v)}
            title={voiceEnabled ? "Voice on (click to mute)" : "Voice off (click to enable)"}
          >
            {voiceEnabled ? "🔊" : "🔇"}
          </button>
          <button
            className="ghost-btn"
            onClick={startFreshChat}
            title="Start a new conversation (memories are kept)"
          >
            New chat
          </button>
        </div>
      </header>

      <div className="messages" ref={scrollRef}>
        {messages.length === 0 && (
          <div className="empty">
            {autoListen ? "Hori is listening — just start talking." : "Say hi — Hori is listening."}
          </div>
        )}
        {messages.map((m, i) => (
          <div key={i} className={`bubble ${m.role}`}>
            {m.content || (isStreaming && i === messages.length - 1 ? "…" : "")}
          </div>
        ))}
      </div>

      <div className="composer">
        <button
          className={`mic-btn ${isRecording ? "recording" : ""}`}
          onClick={isRecording ? stopRecording : startRecording}
          disabled={isStreaming || isTranscribing}
          title={micTitle}
        >
          {micLabel}
        </button>
        <textarea
          ref={inputRef}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={onKeyDown}
          placeholder={micBusy ? "Listening…" : "Message Hori…"}
          rows={1}
          disabled={isStreaming || micBusy}
        />
        <button onClick={() => send()} disabled={!input.trim() || isStreaming || micBusy}>
          {isStreaming ? "…" : "Send"}
        </button>
      </div>
    </div>
  );
}

export default App;
