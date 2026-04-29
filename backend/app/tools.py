"""Tools Hori can call.

Each tool is:
- A Python function that does the work and returns a string (what the model sees)
- An entry in TOOL_SCHEMAS describing the call signature for Ollama

Tools should be safe by default. Anything destructive belongs behind explicit
confirmation, not auto-callable.
"""

from __future__ import annotations

import datetime as dt
import os
import platform
import shutil
import subprocess
import webbrowser
from pathlib import Path

import psutil
import requests

# All notes live here so the model can't write anywhere on disk.
NOTES_DIR = Path.home() / "Hori-notes"
NOTES_DIR.mkdir(exist_ok=True)
NOTES_FILE = NOTES_DIR / "notes.md"

# Whitelist of apps Hori can launch by short name. Maps to actual exe / command.
APP_WHITELIST: dict[str, str | list[str]] = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "explorer": "explorer.exe",
    "files": "explorer.exe",
    "browser": ["cmd", "/c", "start", ""],  # opens default browser
    "edge": "msedge.exe",
    "chrome": "chrome.exe",
    "spotify": "spotify.exe",
    "vscode": "code",
    "code": "code",
    "discord": "discord.exe",
    "obs": "obs64.exe",
    "steam": "steam.exe",
}


# ---------- Tool implementations ----------


def get_current_time() -> str:
    now = dt.datetime.now()
    return now.strftime("%A, %B %d, %Y at %I:%M %p")


def get_system_info() -> str:
    cpu = psutil.cpu_percent(interval=0.3)
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage("C:\\")
    return (
        f"OS: {platform.system()} {platform.release()}\n"
        f"CPU usage: {cpu:.0f}%\n"
        f"Memory: {mem.percent:.0f}% used "
        f"({mem.used / 1e9:.1f} / {mem.total / 1e9:.1f} GB)\n"
        f"Disk C: {disk.percent:.0f}% used "
        f"({disk.used / 1e9:.0f} / {disk.total / 1e9:.0f} GB)"
    )


def open_url(url: str) -> str:
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    webbrowser.open(url)
    return f"Opened {url} in your default browser."


def open_app(name: str) -> str:
    key = name.strip().lower()
    cmd = APP_WHITELIST.get(key)
    if cmd is None:
        return (
            f"I don't have '{name}' in my safe-launch list. "
            f"Apps I can open: {', '.join(sorted(set(APP_WHITELIST.keys())))}."
        )
    try:
        if isinstance(cmd, list):
            subprocess.Popen(cmd, shell=False)
        elif shutil.which(cmd):
            subprocess.Popen([cmd], shell=False)
        else:
            subprocess.Popen(["cmd", "/c", "start", "", cmd], shell=False)
        return f"Launched {name}."
    except FileNotFoundError:
        return f"Couldn't find {name} on this system."
    except Exception as e:
        return f"Failed to launch {name}: {e}"


# Apps where the running process name differs from the launcher exe.
# UWP Calculator launches via calc.exe but actually runs as CalculatorApp.exe.
_CLOSE_OVERRIDES: dict[str, str] = {
    "calc.exe": "CalculatorApp.exe",
}


def close_app(name: str) -> str:
    """Close a running desktop app by short name (Windows: taskkill /F /IM)."""
    key = name.strip().lower()
    cmd = APP_WHITELIST.get(key)
    if cmd is None:
        return (
            f"I don't have '{name}' in my safe-launch list. "
            f"Apps I can close: {', '.join(sorted(set(APP_WHITELIST.keys())))}."
        )

    # Figure out the actual process image name to kill.
    if isinstance(cmd, list) or not isinstance(cmd, str) or not cmd.lower().endswith(".exe"):
        return f"I don't know how to close '{name}' — no process name to target."

    image = _CLOSE_OVERRIDES.get(cmd, cmd)
    try:
        result = subprocess.run(
            ["taskkill", "/F", "/IM", image],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            return f"Closed {name}."
        # 128 = process not found
        stderr = (result.stderr or result.stdout or "").strip()
        if "not found" in stderr.lower() or result.returncode == 128:
            return f"{name} doesn't seem to be running."
        return f"Couldn't close {name}: {stderr}"
    except Exception as e:
        return f"Failed to close {name}: {e}"


def search_web(query: str, max_results: int = 5) -> str:
    try:
        from duckduckgo_search import DDGS

        with DDGS() as ddgs:
            results = list(ddgs.text(query, max_results=max_results))
        if not results:
            return f"No results for '{query}'."
        lines = [f"Top results for '{query}':"]
        for i, r in enumerate(results, 1):
            title = r.get("title", "").strip()
            body = r.get("body", "").strip()
            href = r.get("href", "").strip()
            lines.append(f"{i}. {title}\n   {body}\n   {href}")
        return "\n".join(lines)
    except Exception as e:
        return f"Web search failed: {e}"


def get_weather(city: str) -> str:
    """Free weather via open-meteo. Geocodes the city, then fetches current weather."""
    try:
        geo = requests.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": city, "count": 1, "language": "en"},
            timeout=8,
        ).json()
        if not geo.get("results"):
            return f"Couldn't find a place called '{city}'."
        loc = geo["results"][0]
        lat, lon = loc["latitude"], loc["longitude"]
        place = f"{loc['name']}, {loc.get('country', '')}".strip(", ")

        wx = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m",
                "temperature_unit": "celsius",
                "wind_speed_unit": "kmh",
            },
            timeout=8,
        ).json()
        c = wx["current"]
        code_desc = _weather_code(c["weather_code"])
        return (
            f"{place}: {c['temperature_2m']}°C, {code_desc}. "
            f"Humidity {c['relative_humidity_2m']}%, wind {c['wind_speed_10m']} km/h."
        )
    except Exception as e:
        return f"Weather lookup failed: {e}"


def write_note(content: str) -> str:
    """Append a timestamped note to the user's notes file."""
    timestamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    entry = f"\n## {timestamp}\n{content.strip()}\n"
    with NOTES_FILE.open("a", encoding="utf-8") as f:
        f.write(entry)
    return f"Saved to {NOTES_FILE}."


def read_notes(last_n: int = 5) -> str:
    """Return the most recent N note entries."""
    if not NOTES_FILE.exists() or NOTES_FILE.stat().st_size == 0:
        return "No notes yet."
    text = NOTES_FILE.read_text(encoding="utf-8")
    entries = [e for e in text.split("\n## ") if e.strip()]
    recent = entries[-last_n:]
    formatted = "\n## ".join(recent)
    if not formatted.startswith("## "):
        formatted = "## " + formatted
    return formatted


def _weather_code(code: int) -> str:
    """Translate WMO weather code to plain English."""
    table = {
        0: "clear sky",
        1: "mostly clear",
        2: "partly cloudy",
        3: "overcast",
        45: "foggy",
        48: "depositing rime fog",
        51: "light drizzle",
        53: "moderate drizzle",
        55: "dense drizzle",
        61: "light rain",
        63: "moderate rain",
        65: "heavy rain",
        71: "light snow",
        73: "moderate snow",
        75: "heavy snow",
        80: "rain showers",
        81: "moderate rain showers",
        82: "violent rain showers",
        95: "thunderstorm",
        96: "thunderstorm with hail",
        99: "thunderstorm with heavy hail",
    }
    return table.get(code, f"weather code {code}")


# ---------- Schemas + dispatch ----------


# OpenAI / Ollama compatible JSON schemas. The model uses these to decide
# when and how to call each tool.
TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "get_current_time",
            "description": "Get the current local date and time on Sasha's PC.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_system_info",
            "description": "Get current CPU usage, memory usage, and disk usage of Sasha's PC.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_url",
            "description": "Open a URL in Sasha's default web browser.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "The URL to open."}
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_app",
            "description": (
                "Launch a desktop application by short name. "
                "Use ONLY when Sasha wants to open/start/launch an app. "
                "Do NOT use to close an app — use close_app for that. "
                "Allowed: notepad, calculator, explorer, edge, chrome, spotify, "
                "vscode, discord, obs, steam."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "App short name."}
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "close_app",
            "description": (
                "Close/quit/exit a running desktop application by short name. "
                "Use when Sasha wants to close, quit, exit, kill, or shut down an app. "
                "Allowed: notepad, calculator, explorer, edge, chrome, spotify, "
                "vscode, discord, obs, steam."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "App short name."}
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_web",
            "description": "Search the web via DuckDuckGo and return the top results.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query."},
                    "max_results": {
                        "type": "integer",
                        "description": "How many results to return (default 5).",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Get current weather for a city.",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "City name, e.g. 'Calgary'."}
                },
                "required": ["city"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_note",
            "description": "Append a timestamped note to Sasha's notes file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "content": {"type": "string", "description": "The note text."}
                },
                "required": ["content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_notes",
            "description": "Read the most recent N notes from Sasha's notes file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "last_n": {
                        "type": "integer",
                        "description": "How many recent entries to return (default 5).",
                    }
                },
                "required": [],
            },
        },
    },
]

# Map tool name → handler function.
TOOL_HANDLERS = {
    "get_current_time": get_current_time,
    "get_system_info": get_system_info,
    "open_url": open_url,
    "open_app": open_app,
    "close_app": close_app,
    "search_web": search_web,
    "get_weather": get_weather,
    "write_note": write_note,
    "read_notes": read_notes,
}


def dispatch(name: str, args: dict) -> str:
    """Run a tool by name with the given arguments. Returns a string for the model."""
    handler = TOOL_HANDLERS.get(name)
    if handler is None:
        return f"Unknown tool: {name}"
    try:
        return handler(**args)
    except TypeError as e:
        return f"Bad arguments for {name}: {e}"
    except Exception as e:
        return f"{name} failed: {e}"
