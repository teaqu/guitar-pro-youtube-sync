"""Shared utilities for Guitar Pro YouTube Sync."""

import json
import sys
import time
from email.utils import parsedate_to_datetime
from math import ceil
from pathlib import Path

import requests

# Songsterr's nginx front end rejects requests that use Python's default
# ``python-requests`` User-Agent with HTTP 403. Sending the headers a normal
# browser sends keeps the public API reachable.
SONGSTERR_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}


def _retry_delay(value: str, fallback: int) -> int:
    """Retry-After can be seconds or an HTTP date."""
    try:
        if value.strip().isdecimal():
            return int(value)
        return max(0, ceil(parsedate_to_datetime(value).timestamp() - time.time()))
    except (ValueError, OverflowError, OSError):
        return fallback


def songsterr_api_json(url: str) -> dict | list:
    """Retry transient rate limits without waiting indefinitely in the CLI."""
    for attempt in range(3):
        response = requests.get(url, headers=SONGSTERR_HEADERS, timeout=30)
        if response.status_code in (403, 429):
            try:
                body = response.json()
            except ValueError:
                body = None
            if response.headers.get("X-Gate") == "challenge" or (
                isinstance(body, dict) and (
                    body.get("error") == "challenge_required"
                    or body.get("code") == "ERR_ACCESS_POLICY"
                )
            ):
                raise requests.HTTPError(
                    f"Songsterr declined automated access (HTTP {response.status_code}). "
                    "Open the song on Songsterr or use local mode in the interactive app "
                    "with a GP file and saved timing JSON.",
                    response=response,
                )
        if response.status_code != 429:
            response.raise_for_status()
            return response.json()

        delay = _retry_delay(response.headers.get("Retry-After", ""), 2 ** (attempt + 1))
        if attempt == 2 or delay > 30:
            raise requests.HTTPError(
                f"Songsterr rate limit reached (HTTP 429) for {url}. "
                f"Please try again in at least {delay} seconds.",
                response=response,
            )
        print(f"  Songsterr rate limit reached (HTTP 429). Retrying in {delay} seconds...")
        time.sleep(delay)


def resource_path(relative_path: str) -> Path:
    """Resolve bundled resource path (works in dev + PyInstaller)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / relative_path
    return Path(__file__).parent / relative_path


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
