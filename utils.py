"""Shared utilities for Guitar Pro YouTube Sync."""

import json
import sys
from pathlib import Path

import requests


def resource_path(relative_path: str) -> Path:
    """Resolve bundled resource path (works in dev + PyInstaller)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / relative_path
    return Path(__file__).parent / relative_path


# Songsterr rejects Python's default ``python-requests`` User-Agent with HTTP 403.
# A spoofed browser User-Agent is also rejected: it returns HTTP 429 with
# ``X-Gate: challenge`` (a reCAPTCHA "Quick check") even when the same URL works
# in a real browser. A plain client identifier is accepted.
SONGSTERR_HEADERS = {
    "User-Agent": "HTTP-Client/1.0",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}


def _is_gate_challenge(resp) -> bool:
    """True when Songsterr answered with its human-check gate, not a rate limit."""
    headers = getattr(resp, "headers", None)
    gate = headers.get("X-Gate") if headers is not None else None
    if isinstance(gate, str) and gate.lower() == "challenge":
        return True
    try:
        body = resp.text or ""
    except Exception:
        return False
    return isinstance(body, str) and "challenge_required" in body[:1000]


def raise_for_songsterr(resp) -> None:
    """Raise for HTTP errors, explaining Songsterr's human-check gate."""
    status = getattr(resp, "status_code", None)
    if isinstance(status, int) and status == 429 and _is_gate_challenge(resp):
        url = getattr(resp, "url", "") or "the Songsterr API"
        raise requests.HTTPError(
            "429 Client Error: Songsterr asked for a human check before returning "
            f"data from {url}. Open the song on https://www.songsterr.com, complete "
            "the Quick check if it appears, and try again.",
            response=resp,
        )
    resp.raise_for_status()


def get_ffmpeg_dir() -> str:
    """Return directory containing bundled ffmpeg, or empty string for system PATH."""
    d = resource_path("ffmpeg_bin")
    return str(d) if d.exists() else ""


def get_js_runtimes() -> dict:
    """Use bundled Deno in releases, or discover Deno on PATH in development."""
    executable = "deno.exe" if sys.platform == "win32" else "deno"
    deno = resource_path("deno_bin") / executable
    return {"deno": {"path": str(deno)} if deno.is_file() else {}}


CONFIG_DIR = Path.home() / ".songstrr-sync"
CONFIG_FILE = CONFIG_DIR / "config.json"


def load_config() -> dict:
    """Load saved preferences (e.g. last used cookie browser)."""
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text())
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def save_config(config: dict) -> None:
    """Persist preferences to disk."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(config, indent=2))
