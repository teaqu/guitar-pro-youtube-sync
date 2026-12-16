#!/usr/bin/env python3
"""Tests for main.py"""

import pytest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from main import prompt_yes_no, prompt_browser_choice, prompt_video_type, prompt_existing_gp_file, _format_feature_name, BROWSERS


class TestPromptYesNo:
    """Tests for yes/no prompt helper."""

    def test_yes_answers(self, monkeypatch):
        for answer in ["y", "Y", "yes", "YES", "Yes"]:
            monkeypatch.setattr("builtins.input", lambda _a, ans=answer: ans)
            assert prompt_yes_no("Test?") is True

    def test_no_answers(self, monkeypatch):
        for answer in ["n", "N", "no", "NO", "No"]:
            monkeypatch.setattr("builtins.input", lambda _a, ans=answer: ans)
            assert prompt_yes_no("Test?") is False

    def test_default_yes(self, monkeypatch):
        monkeypatch.setattr("builtins.input", lambda _: "")
        assert prompt_yes_no("Test?", default=True) is True

    def test_default_no(self, monkeypatch):
        monkeypatch.setattr("builtins.input", lambda _: "")
        assert prompt_yes_no("Test?", default=False) is False


class TestPromptBrowserChoice:
    """Tests for browser selection prompt."""

    def test_valid_browser_selection(self, monkeypatch):
        monkeypatch.setattr("builtins.input", lambda _: "1")
        result = prompt_browser_choice()
        assert result == BROWSERS[0]

    def test_skip_selection(self, monkeypatch):
        skip_num = str(len(BROWSERS) + 1)
        monkeypatch.setattr("builtins.input", lambda _: skip_num)
        result = prompt_browser_choice()
        assert result is None

    def test_empty_input_skips(self, monkeypatch):
        monkeypatch.setattr("builtins.input", lambda _: "")
        result = prompt_browser_choice()
        assert result is None

    def test_all_browsers_selectable(self, monkeypatch):
        for i, browser in enumerate(BROWSERS, 1):
            monkeypatch.setattr("builtins.input", lambda _, idx=str(i): idx)
            result = prompt_browser_choice()
            assert result == browser


class TestFormatFeatureName:
    """Tests for _format_feature_name display label conversion."""

    def test_known_features(self):
        assert _format_feature_name("backing") == "Backing Track"
        assert _format_feature_name("solo") == "Solo"
        assert _format_feature_name("playthrough") == "Playthrough"

    def test_unknown_feature_titlecased(self):
        assert _format_feature_name("lesson") == "Lesson"
        assert _format_feature_name("cover") == "Cover"

    def test_unknown_feature_with_underscores(self):
        assert _format_feature_name("drum_cover") == "Drum Cover"
        assert _format_feature_name("bass_only") == "Bass Only"


class TestPromptVideoType:
    """Tests for interactive video type selection."""

    TRACKS_META = [
        {"name": "Lead Vocals", "instrument": "voice"},
        {"name": "Lead Guitar", "instrument": "guitar"},
        {"name": "Bass", "instrument": "bass"},
        {"name": "Drums", "instrument": "drums"},
    ]

    def _entry(self, video_id, feature=None, status="done", tracks=None, countries=None):
        return {
            "videoId": video_id,
            "feature": feature,
            "status": status,
            "tracks": tracks,
            "countries": countries,
            "points": [0, 1, 2],
        }

    def test_auto_selects_when_only_full_mix(self, monkeypatch):
        """No menu shown when only full mix available."""
        entries = [
            self._entry("default1", feature=None),
            self._entry("alt1", feature="alternative", countries=["All"]),
        ]
        result = prompt_video_type(entries, self.TRACKS_META)
        assert result["videoId"] == "default1"

    def test_select_full_mix_default(self, monkeypatch):
        """Pressing enter selects Full Mix (first option)."""
        entries = [
            self._entry("default1", feature=None),
            self._entry("back1", feature="backing", tracks=None),
        ]
        monkeypatch.setattr("builtins.input", lambda _: "")
        result = prompt_video_type(entries, self.TRACKS_META)
        assert result["videoId"] == "default1"

    def test_select_backing_single(self, monkeypatch):
        """Selecting backing with one option skips sub-menu."""
        entries = [
            self._entry("default1", feature=None),
            self._entry("back1", feature="backing", tracks=None),
        ]
        monkeypatch.setattr("builtins.input", lambda _: "2")
        result = prompt_video_type(entries, self.TRACKS_META)
        assert result["videoId"] == "back1"

    def test_select_backing_submenu(self, monkeypatch):
        """Selecting backing with multiple options shows sub-menu."""
        entries = [
            self._entry("default1", feature=None),
            self._entry("back1", feature="backing", tracks=None),
            self._entry("back2", feature="backing", tracks=[2]),
        ]
        inputs = iter(["2", "2"])
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))
        result = prompt_video_type(entries, self.TRACKS_META)
        assert result["videoId"] == "back2"

    def test_select_solo(self, monkeypatch):
        entries = [
            self._entry("default1", feature=None),
            self._entry("back1", feature="backing", tracks=None),
            self._entry("solo1", feature="solo", tracks=[1]),
        ]
        monkeypatch.setattr("builtins.input", lambda _: "3")
        result = prompt_video_type(entries, self.TRACKS_META)
        assert result["videoId"] == "solo1"

    def test_select_dynamic_feature(self, monkeypatch):
        """Dynamically discovered features like playthrough are selectable."""
        entries = [
            self._entry("default1", feature=None),
            self._entry("pt1", feature="playthrough", tracks=[1]),
        ]
        monkeypatch.setattr("builtins.input", lambda _: "2")
        result = prompt_video_type(entries, self.TRACKS_META)
        assert result["videoId"] == "pt1"

    def test_youtube_urls_in_output(self, monkeypatch, capsys):
        """YouTube URLs appear in the menu output."""
        entries = [
            self._entry("default1", feature=None),
            self._entry("solo1", feature="solo", tracks=[1]),
        ]
        monkeypatch.setattr("builtins.input", lambda _: "")
        prompt_video_type(entries, self.TRACKS_META)
        output = capsys.readouterr().out
        assert "https://youtu.be/default1" in output
        assert "https://youtu.be/solo1" in output

    def test_youtube_urls_in_submenu(self, monkeypatch, capsys):
        """YouTube URLs appear in backing track sub-menu."""
        entries = [
            self._entry("default1", feature=None),
            self._entry("back1", feature="backing", tracks=None),
            self._entry("back2", feature="backing", tracks=[2]),
        ]
        inputs = iter(["2", "1"])
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))
        prompt_video_type(entries, self.TRACKS_META)
        output = capsys.readouterr().out
        assert "https://youtu.be/back1" in output
        assert "https://youtu.be/back2" in output


class TestPromptExistingGpFile:
    """Tests for prompt_existing_gp_file."""

    def test_default_returns_none(self, monkeypatch):
        """Pressing enter generates a new file."""
        monkeypatch.setattr("builtins.input", lambda _: "")
        assert prompt_existing_gp_file() is None

    def test_option_1_returns_none(self, monkeypatch):
        monkeypatch.setattr("builtins.input", lambda _: "1")
        assert prompt_existing_gp_file() is None

    def test_valid_gp_file(self, monkeypatch, tmp_path):
        gp_file = tmp_path / "test.gp"
        gp_file.write_bytes(b"fake gp data")
        inputs = iter(["2", str(gp_file)])
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))
        result = prompt_existing_gp_file()
        assert result == gp_file.resolve()

    def test_valid_gpx_file(self, monkeypatch, tmp_path):
        gp_file = tmp_path / "test.gpx"
        gp_file.write_bytes(b"fake gpx data")
        inputs = iter(["2", str(gp_file)])
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))
        result = prompt_existing_gp_file()
        assert result is not None
        assert result.suffix == ".gpx"

    def test_valid_gp5_file(self, monkeypatch, tmp_path):
        gp_file = tmp_path / "test.gp5"
        gp_file.write_bytes(b"fake gp5 data")
        inputs = iter(["2", str(gp_file)])
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))
        result = prompt_existing_gp_file()
        assert result is not None

    def test_nonexistent_file_reprompts(self, monkeypatch, tmp_path):
        """Non-existent path reprompts, then accepts valid path."""
        gp_file = tmp_path / "real.gp"
        gp_file.write_bytes(b"data")
        inputs = iter(["2", "/nonexistent/file.gp", str(gp_file)])
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))
        result = prompt_existing_gp_file()
        assert result == gp_file.resolve()

    def test_wrong_extension_reprompts(self, monkeypatch, tmp_path):
        """Non-GP file reprompts, then accepts valid path."""
        txt_file = tmp_path / "notes.txt"
        txt_file.write_text("hello")
        gp_file = tmp_path / "real.gp"
        gp_file.write_bytes(b"data")
        inputs = iter(["2", str(txt_file), str(gp_file)])
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))
        result = prompt_existing_gp_file()
        assert result == gp_file.resolve()

    def test_strips_single_quotes(self, monkeypatch, tmp_path):
        """Pasted paths wrapped in single quotes are handled."""
        gp_file = tmp_path / "test.gp"
        gp_file.write_bytes(b"data")
        quoted = f"'{gp_file}'"
        inputs = iter(["2", quoted])
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))
        result = prompt_existing_gp_file()
        assert result == gp_file.resolve()

    def test_strips_double_quotes(self, monkeypatch, tmp_path):
        """Pasted paths wrapped in double quotes are handled."""
        gp_file = tmp_path / "test.gp"
        gp_file.write_bytes(b"data")
        quoted = f'"{gp_file}"'
        inputs = iter(["2", quoted])
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))
        result = prompt_existing_gp_file()
        assert result == gp_file.resolve()


def test_local_sync_without_network(tmp_path, monkeypatch):
    import zipfile
    import main
    from utils import resource_path

    gp = tmp_path / "example.gp"
    gp.write_bytes(resource_path("assets/blank.gp").read_bytes())
    timing = tmp_path / "timing.json"
    timing.write_text('{"points":[1,3]}')
    audio = tmp_path / "test.wav"
    audio.write_bytes(b"test")
    def convert(command, check):
        assert command[command.index("-ss") + 1] == "1"
        Path(command[-1]).write_bytes(b"test audio")
    monkeypatch.setattr("sync.subprocess.run", convert)
    answers = iter(["local", str(gp), str(timing), str(audio)])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(main, "fetch_song_meta", lambda _: pytest.fail("Network lookup"))
    main.process_song({})
    with zipfile.ZipFile(tmp_path / "example_synced.gp") as archive:
        assert b"SyncPoint" in archive.read("Content/score.gpif")
    with pytest.raises(FileExistsError):
        main.sync_local(gp, timing, audio)
    timing.write_text('{"points":[1,1]}')
    with pytest.raises(ValueError, match="increasing"):
        main.sync_local(gp, timing, audio)
