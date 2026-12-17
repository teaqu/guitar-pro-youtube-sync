#!/usr/bin/env python3
"""Tests for utils.py"""

import json
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest
import requests

from utils import (
    resource_path,
    get_ffmpeg_dir,
    get_js_runtimes,
    load_config,
    save_config,
    SONGSTERR_HEADERS,
    raise_for_songsterr,
)


class TestSongsterrHeaders:
    """Songsterr's gate returns 429 for spoofed browser User-Agents."""

    def test_user_agent_is_a_generic_client(self):
        user_agent = SONGSTERR_HEADERS["User-Agent"]
        assert user_agent == "HTTP-Client/1.0"
        assert "Mozilla" not in user_agent
        assert "python-requests" not in user_agent.lower()

    def test_gate_challenge_explains_the_human_check(self):
        resp = requests.Response()
        resp.status_code = 429
        resp.url = "https://www.songsterr.com/api/meta/1"
        resp.headers["X-Gate"] = "challenge"
        resp._content = b'{"error":"challenge_required"}'

        with pytest.raises(requests.HTTPError, match="human check") as exc:
            raise_for_songsterr(resp)

        assert "Quick check" in str(exc.value)
        assert exc.value.response is resp

    def test_other_http_errors_still_raise(self):
        resp = requests.Response()
        resp.status_code = 500
        resp.url = "https://www.songsterr.com/api/meta/1"
        resp._content = b"nope"

        with pytest.raises(requests.HTTPError):
            raise_for_songsterr(resp)


class TestResourcePath:
    """Tests for resource_path()."""

    def test_returns_path_in_dev_mode(self):
        result = resource_path("assets/blank.gp")
        assert isinstance(result, Path)
        assert result.parts[-2:] == ("assets", "blank.gp")

    def test_returns_existing_file(self):
        result = resource_path("assets/blank.gp")
        assert result.exists()

    def test_frozen_mode_uses_meipass(self, tmp_path):
        meipass = tmp_path / "frozen bundle"
        with patch.object(sys, 'frozen', True, create=True), \
             patch.object(sys, '_MEIPASS', str(meipass), create=True):
            result = resource_path("assets/blank.gp")
            assert result == meipass / "assets" / "blank.gp"


class TestGetFfmpegDir:
    """Tests for get_ffmpeg_dir()."""

    def test_returns_empty_string_when_no_bundled_ffmpeg(self, tmp_path):
        with patch('utils.resource_path', return_value=tmp_path / "missing_ffmpeg_bin"):
            result = get_ffmpeg_dir()
        assert result == ""

    def test_returns_path_when_dir_exists(self, tmp_path):
        ffmpeg_dir = tmp_path / "ffmpeg_bin"
        ffmpeg_dir.mkdir()
        with patch('utils.resource_path', return_value=ffmpeg_dir):
            result = get_ffmpeg_dir()
            assert result == str(ffmpeg_dir)


class TestJsRuntimes:
    def test_falls_back_to_path(self, tmp_path):
        with patch('utils.resource_path', return_value=tmp_path):
            assert get_js_runtimes() == {"deno": {}}

    def test_frozen_bundle_path_with_spaces(self, tmp_path):
        bundle = tmp_path / "bundle with spaces"
        runtime = bundle / "deno_bin" / "deno"
        runtime.parent.mkdir(parents=True)
        runtime.touch()
        with patch.object(sys, 'frozen', True, create=True), \
             patch.object(sys, '_MEIPASS', str(bundle), create=True), \
             patch.object(sys, 'platform', 'darwin'):
            assert get_js_runtimes() == {"deno": {"path": str(runtime)}}

    def test_windows_executable(self, tmp_path):
        runtime = tmp_path / "deno.exe"
        runtime.touch()
        with patch('utils.resource_path', return_value=tmp_path), \
             patch.object(sys, 'platform', 'win32'):
            assert get_js_runtimes() == {"deno": {"path": str(runtime)}}


class TestConfig:
    """Tests for load_config() and save_config()."""

    def test_load_config_returns_empty_dict_when_no_file(self, tmp_path, monkeypatch):
        monkeypatch.setattr('utils.CONFIG_FILE', tmp_path / "nonexistent.json")
        result = load_config()
        assert result == {}

    def test_save_and_load_config_roundtrip(self, tmp_path, monkeypatch):
        config_file = tmp_path / "config.json"
        monkeypatch.setattr('utils.CONFIG_DIR', tmp_path)
        monkeypatch.setattr('utils.CONFIG_FILE', config_file)

        save_config({"cookie_browser": "firefox", "test_key": 42})
        result = load_config()
        assert result == {"cookie_browser": "firefox", "test_key": 42}

    def test_load_config_handles_corrupt_json(self, tmp_path, monkeypatch):
        config_file = tmp_path / "config.json"
        config_file.write_text("not valid json{{{")
        monkeypatch.setattr('utils.CONFIG_FILE', config_file)
        result = load_config()
        assert result == {}

    def test_save_config_creates_directory(self, tmp_path, monkeypatch):
        nested = tmp_path / "a" / "b"
        config_file = nested / "config.json"
        monkeypatch.setattr('utils.CONFIG_DIR', nested)
        monkeypatch.setattr('utils.CONFIG_FILE', config_file)

        save_config({"key": "value"})
        assert config_file.exists()
        assert json.loads(config_file.read_text()) == {"key": "value"}
