#!/usr/bin/env python3
"""
Songsterr → Fully Synced GP File Generator

Takes a Songsterr song ID, downloads video points and YouTube audio,
then retimes a Guitar Pro file to match the real YouTube audio timing.

Usage:
    python sync.py --song 23063
    python sync.py --song 23063 --gp-file original.gp
    python sync.py --song 23063 --list-videos
"""

import argparse
import hashlib
import json
import re
import subprocess
import sys
import uuid
import zipfile
from pathlib import Path
from urllib.parse import quote
from xml.etree import ElementTree as ET

import requests
import yt_dlp

import gen_gp
from utils import SONGSTERR_HEADERS, get_ffmpeg_dir, get_js_runtimes, raise_for_songsterr


def fetch_video_points(song_id: int, revision_id: int, meta: dict | None = None) -> list[dict]:
    """Use the timing token issued with this revision's song metadata."""
    url = f"https://www.songsterr.com/api/video-points/{song_id}/{revision_id}/list"
    print(f"Fetching video points from: {url}")
    for attempt in range(2):
        if meta is None:
            meta = fetch_song_meta(song_id)
        if meta.get("songId") != song_id or meta.get("revisionId") != revision_id:
            raise ValueError("Song metadata does not match the requested revision. Reload the song.")

        headers = SONGSTERR_HEADERS.copy()
        token = meta.get("dataToken")
        if token:
            headers["X-Sr-Token"] = token
        resp = requests.get(url, headers=headers, timeout=30, allow_redirects=False)
        if not token or resp.headers.get("X-Sr-Dt") != "expired":
            break
        if attempt:
            raise ValueError("Songsterr video timing token expired again. Reload the song.")
        meta = None

    raise_for_songsterr(resp)
    if resp.is_redirect:
        raise ValueError("Songsterr redirected the video timing request.")
    data = resp.json()
    if not isinstance(data, list) or not data:
        raise ValueError(f"No video timing data for song {song_id}, revision {revision_id}.")
    print(f"  Found {len(data)} video entries")
    return data


def fetch_song_meta(song_id: int) -> dict:
    """Fetch song metadata from Songsterr API."""
    url = f"https://www.songsterr.com/api/meta/{song_id}"
    print(f"Fetching song metadata from: {url}")
    resp = requests.get(url, headers=SONGSTERR_HEADERS, timeout=30)
    raise_for_songsterr(resp)
    return resp.json()


def get_video_options(entries: list[dict], tracks_meta: list[dict] | None = None) -> dict:
    """Group video entries by feature type, dynamically discovering categories.

    Returns a dict like:
        {"full_mix": entry, "categories": {"backing": [...], "solo": [...], "playthrough": [...]}}
    where each category list contains {"entry": ..., "label": ...} items.
    """
    # Full Mix: feature=None (default), with alternatives as fallback
    full_mix = None
    defaults = [e for e in entries if e.get("feature") is None]
    if defaults:
        full_mix = defaults[0]
    else:
        alternatives = [e for e in entries if e.get("feature") == "alternative" and e.get("status") == "done"]
        universal = [e for e in alternatives if e.get("countries") == ["All"]]
        if universal:
            full_mix = universal[0]
        elif alternatives:
            full_mix = alternatives[0]

    def _track_label(track_indices):
        if track_indices is None or track_indices == "All":
            return "All instruments"
        if not tracks_meta:
            return f"Tracks {track_indices}"
        names = []
        for idx in track_indices:
            if idx < len(tracks_meta):
                name = tracks_meta[idx].get("name", f"Track {idx}")
                # Use short name: take the part after the last " - " if present
                short = name.rsplit(" - ", 1)[-1] if " - " in name else name
                names.append(short)
            else:
                names.append(f"Track {idx}")
        return ", ".join(names)

    # Discover all non-null, non-alternative feature types dynamically
    skip_features = {None, "alternative"}
    feature_types = []
    seen_features = set()
    for e in entries:
        f = e.get("feature")
        if f not in skip_features and f not in seen_features:
            seen_features.add(f)
            feature_types.append(f)

    categories = {}
    for feature in feature_types:
        seen_videos = set()
        items = []
        for e in entries:
            if e.get("feature") == feature and e.get("status") == "done":
                vid = e["videoId"]
                if vid not in seen_videos:
                    seen_videos.add(vid)
                    items.append({"entry": e, "label": _track_label(e.get("tracks"))})
        if items:
            categories[feature] = items

    return {
        "full_mix": full_mix,
        "categories": categories,
    }


def entry_instruments(meta: dict, entry: dict) -> list[str]:
    """Instrument families (drums, bass, guitar, vocals, other) of an entry's tracks, falling back to its trackHashes."""
    meta_tracks = meta.get("tracks") or []
    tracks = entry.get("tracks")
    hashes = []
    if isinstance(tracks, list):
        hashes = [meta_tracks[i].get("hash") for i in tracks if isinstance(i, int) and 0 <= i < len(meta_tracks)]
    if not any(hashes):
        hashes = entry.get("trackHashes") or []
    families: list[str] = []
    for h in hashes:
        family = h.split("_")[0] if h else None
        if family and family not in families:
            families.append(family)
    return families


def build_raw_sync_data(meta: dict, entries: list[dict], video_id: str, points: list[float]) -> dict:
    """Data saved by --raw: song info, the chosen video's bar times, and every finished video grouped by feature."""
    categories: dict[str, list[dict]] = {}
    for e in entries:
        feature = e.get("feature")
        if feature is None or e.get("status") != "done" or not e.get("points"):
            continue
        items = categories.setdefault(feature, [])
        if all(i["videoId"] != e["videoId"] for i in items):
            item = {"videoId": e["videoId"], "tracks": e.get("tracks")}
            if feature == "backing":
                item["without"] = entry_instruments(meta, e)
            elif feature == "solo":
                item["only"] = entry_instruments(meta, e)
            item["points"] = e["points"]
            items.append(item)
    return {
        "videoId": video_id,
        "revisionId": meta["revisionId"],
        "artist": meta["artist"],
        "title": meta["title"],
        "defaultTrack": meta.get("defaultTrack"),
        "popularTrackGuitar": meta.get("popularTrackGuitar"),
        "points": points,
        "categories": categories,
    }


def select_video_entry(entries: list[dict], video_index: int | None = None) -> dict:
    """Select which video entry to use for timing (auto-select for CLI).

    Priority: manual index > default (feature=None) > universal alternative > alternative > backing > first.
    The default entry (feature=None) is the original video shown on the Songsterr website.
    """
    if video_index is not None:
        if video_index < len(entries):
            entry = entries[video_index]
            print(f"  Using entry {video_index}: https://youtu.be/{entry['videoId']}, feature={entry.get('feature')}, points={len(entry['points'])}")
            return entry
        else:
            print(f"  WARNING: video_index {video_index} out of range, falling back to auto-select")

    # Prefer the default Songsterr video (feature is None)
    defaults = [e for e in entries if e.get("feature") is None]
    if defaults:
        entry = defaults[0]
        print(f"  Auto-selected default video: https://youtu.be/{entry['videoId']}, points={len(entry['points'])}")
        return entry

    alternatives = [e for e in entries if e.get("feature") == "alternative" and e.get("status") == "done"]
    universal = [e for e in alternatives if e.get("countries") == ["All"]]
    if universal:
        entry = universal[0]
        print(f"  Auto-selected universal alternative: https://youtu.be/{entry['videoId']}, points={len(entry['points'])}")
        return entry

    if alternatives:
        entry = alternatives[0]
        print(f"  Auto-selected alternative: https://youtu.be/{entry['videoId']}, points={len(entry['points'])}")
        return entry

    backings = [e for e in entries if e.get("feature") == "backing" and e.get("status") == "done"]
    if backings:
        entry = backings[0]
        print(f"  Auto-selected backing: https://youtu.be/{entry['videoId']}, points={len(entry['points'])}")
        return entry

    entry = entries[0]
    print(f"  Fallback to first entry: https://youtu.be/{entry['videoId']}, points={len(entry['points'])}")
    return entry


def _ffmpeg_bin() -> str:
    """Return path to ffmpeg binary, preferring bundled version."""
    ffmpeg_dir = get_ffmpeg_dir()
    if ffmpeg_dir:
        import platform
        name = "ffmpeg.exe" if platform.system() == "Windows" else "ffmpeg"
        return str(Path(ffmpeg_dir) / name)
    return "ffmpeg"


def download_youtube_audio(video_id: str, output_path: Path, trim_start: float = 0.0, cookies_browser: str | None = None) -> Path:
    """Download YouTube video and extract MP3 audio.

    Args:
        trim_start: Trim audio to start at this timestamp (seconds).
                    Used to skip the video intro before measure 1.
        cookies_browser: Browser to extract cookies from (chrome, firefox, safari, edge, etc.).
    """
    url = f"https://www.youtube.com/watch?v={video_id}"
    print(f"  Downloading YouTube audio: {url}")
    return _download_audio(url, output_path, trim_start, cookies_browser)


def _download_audio(url: str, output_path: Path, trim_start: float = 0.0,
                    cookies_browser: str | None = None) -> Path:
    """Shared download/conversion path, also exercised against a local test server."""
    if output_path.exists():
        print(f"  Audio already exists: {output_path}")
        return output_path

    # Use yt-dlp Python API instead of subprocess
    temp_template = str(output_path.parent / ".dl_audio.%(ext)s")
    ffmpeg_dir = get_ffmpeg_dir()

    ydl_opts: dict = {
        "format": "bestaudio/best",
        "outtmpl": temp_template,
        "postprocessors": [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "0",
        }],
        "quiet": True,
        "no_warnings": False,
        "js_runtimes": get_js_runtimes(),
    }

    if ffmpeg_dir:
        ydl_opts["ffmpeg_location"] = ffmpeg_dir

    if cookies_browser:
        ydl_opts["cookiesfrombrowser"] = (cookies_browser,)
        # Upstream workaround for authenticated "page needs to be reloaded" errors.
        ydl_opts["extractor_args"] = {
            "youtube": {"player_client": ["default", "web_embedded"]},
        }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([url])

    # Find the downloaded file and rename to desired output
    for f in output_path.parent.glob(".dl_audio.*"):
        if f.suffix == ".part":
            continue
        f.replace(output_path)
        break

    # Trim audio to start at measure 1 (skip video intro)
    if trim_start > 0 and output_path.exists():
        trimmed = output_path.parent / ".tmp_trimmed.mp3"
        print(f"  Trimming audio: skipping first {trim_start:.2f}s of video intro")
        trim_result = subprocess.run(
            [_ffmpeg_bin(), "-y", "-ss", str(trim_start), "-i", str(output_path),
             "-c", "copy", str(trimmed)],
            capture_output=True, timeout=120,
        )
        if trim_result.returncode == 0 and trimmed.exists():
            trimmed.replace(output_path)
        elif trimmed.exists():
            trimmed.unlink()

    print(f"  Audio saved: {output_path}")
    return output_path


def find_gp_file(search_dir: Path) -> Path | None:
    """Look for an existing GP file in a directory."""
    for ext in (".gp", ".gp8", ".gpx"):
        for f in search_dir.glob(f"*{ext}"):
            if "synced" not in f.stem:
                return f
    return None


def parse_time_signature(time_str: str) -> tuple[int, int]:
    """Parse time signature string like '6/8' into (numerator, denominator)."""
    parts = time_str.split("/")
    return int(parts[0]), int(parts[1])


def measure_length_in_quarter_notes(time_str: str) -> float:
    """Calculate measure length in quarter notes from time signature string."""
    num, denom = parse_time_signature(time_str)
    return num * (4.0 / denom)


def compute_bpms(
    time_signatures: list[str],
    points: list[float],
) -> list[float]:
    """Compute BPM per measure using time signature strings and video points."""
    num_measures = len(time_signatures)
    num_points = len(points)

    if num_points < num_measures:
        print(f"  WARNING: {num_points} points < {num_measures} measures. Will extrapolate last measures.")
    elif num_points > num_measures:
        print(f"  INFO: {num_points} points > {num_measures} measures. Extra points will be ignored.")

    bpms = []

    for i in range(num_measures):
        quarter_notes = measure_length_in_quarter_notes(time_signatures[i])

        if i < num_points - 1:
            duration_seconds = points[i + 1] - points[i]
        elif i < num_points:
            bpms.append(bpms[-1] if bpms else 120.0)
            continue
        else:
            bpms.append(bpms[-1] if bpms else 120.0)
            continue

        if duration_seconds <= 0:
            bpms.append(bpms[-1] if bpms else 120.0)
            continue

        bpm = quarter_notes * 60.0 / duration_seconds
        bpm = max(10.0, min(999.0, bpm))
        bpms.append(round(bpm, 2))

    return bpms


def generate_asset_sha1(mp3_data: bytes) -> str:
    """Generate a SHA1-based UUID string for the MP3 asset (matching GP8 format)."""
    sha1 = hashlib.sha1(mp3_data).hexdigest()
    return str(uuid.UUID(sha1[:32]))



# GP8 internally normalises all audio to 44100 Hz for SyncPoint frame calculations,
# regardless of the MP3's actual sample rate.
GP8_INTERNAL_SAMPLE_RATE = 44100


def get_original_tempo(root: ET.Element) -> float:
    """Extract the original tempo from the GP file's existing Tempo automation."""
    master_track = root.find("MasterTrack")
    automations = master_track.find("Automations")
    if automations is not None:
        for auto in automations:
            type_elem = auto.find("Type")
            if type_elem is not None and type_elem.text == "Tempo":
                value = auto.find("Value")
                if value is not None and value.text:
                    return float(value.text.split()[0])
    return 120.0


def playback_order(master_bars: ET.Element) -> list[int]:
    """Visit written bars in performance order, including multi-bar endings."""
    order = []
    stack = []  # (opening bar, pass number) for each active repeat
    starts = set()
    unclosed = []
    implicit_start = 0
    for index, bar in enumerate(master_bars):
        repeat = bar.find("Repeat")
        if repeat is None:
            continue
        if repeat.get("start") == "true":
            starts.add(index)
            unclosed.append(index)
        if repeat.get("end") == "true":
            if unclosed:
                unclosed.pop()
            else:
                starts.add(implicit_start)
            implicit_start = index + 1
    index = 0
    endings = set()
    completed_pass = 1
    steps = 0
    while index < len(master_bars):
        steps += 1
        if steps > max(100000, 128 * len(master_bars)):
            raise ValueError("Repeat expansion exceeds the supported playback length")
        bar = master_bars[index]
        repeat = bar.find("Repeat")
        if index in starts:
            if not stack or stack[-1][0] != index:
                stack.append((index, 1))
            endings = set()
        ending_text = bar.findtext("AlternateEndings")
        if ending_text:
            endings = {int(n) for n in ending_text.split()}
        elif not stack:
            endings = set()
        current_pass = stack[-1][1] if stack else completed_pass
        if not endings or current_pass in endings:
            order.append(index)
        if repeat is not None and repeat.get("end") == "true":
            start, current_pass = stack.pop()
            if current_pass < int(repeat.get("count", "2")):
                stack.append((start, current_pass + 1))
                endings = set()
                index = start
                continue
            completed_pass = current_pass
            endings = set()
        index += 1
    return order


def _build_automations_xml(original_tempo: float, bpms: list[float], points: list[float], embed_audio: bool,
                           order: list[int] | None = None) -> str:
    """Build the Automations XML block as a string."""
    lines = ["<Automations>"]

    # Single Tempo automation
    lines.append(f"""<Automation>
<Type>Tempo</Type>
<Linear>false</Linear>
<Bar>0</Bar>
<Position>0</Position>
<Visible>true</Visible>
<Value>{round(original_tempo)} 2</Value>
</Automation>""")

    # SyncPoint automations (only when embedding audio)
    if embed_audio and points:
        bar0_time = points[0]
        prev_modified = None
        occurrences = {}
        for i in range(min(len(bpms), len(points))):
            bar = order[i] if order is not None else i
            occurrence = occurrences.get(bar, 0)
            occurrences[bar] = occurrence + 1
            modified_tempo = round(bpms[i], 5)
            if order is None and prev_modified is not None and abs(modified_tempo - prev_modified) < 0.5:
                continue
            prev_modified = modified_tempo
            # Guitar Pro indexes the outer Bar on the unfolded playback timeline.
            # The inner BarIndex and BarOccurrence identify the printed measure.
            frame_offset = round((points[i] - bar0_time) * GP8_INTERNAL_SAMPLE_RATE)
            lines.append(f"""<Automation>
<Type>SyncPoint</Type>
<Linear>false</Linear>
<Bar>{i}</Bar>
<Position>0</Position>
<Visible>true</Visible>
<Value>
<BarIndex>{bar}</BarIndex>
<BarOccurrence>{occurrence}</BarOccurrence>
<ModifiedTempo>{modified_tempo}</ModifiedTempo>
<OriginalTempo>{round(original_tempo)}</OriginalTempo>
<FrameOffset>{frame_offset}</FrameOffset>
</Value>
</Automation>""")

    lines.append("</Automations>")
    return "\n".join(lines)


def _build_backing_track_xml(frame_padding: int) -> str:
    """Build the BackingTrack XML block as a string."""
    return f"""<BackingTrack>
<IconId>21</IconId>
<Color>0 0 0</Color>
<Name></Name>
<ShortName></ShortName>
<PlaybackState>Default</PlaybackState>
<ChannelStrip>
<Parameters>0.500000 0.500000 0.500000 0.500000 0.500000 0.500000 0.500000 0.500000 0.500000 0.000000 0.500000 0.500000 0.800000 0.500000 0.500000 0.500000</Parameters>
</ChannelStrip>
<Enabled>true</Enabled>
<Source>Local</Source>
<AssetId>0</AssetId>
<YouTubeVideoUrl></YouTubeVideoUrl>
<Filter>6</Filter>
<FramesPerPixel>100</FramesPerPixel>
<FramePadding>{frame_padding}</FramePadding>
<Semitones>0</Semitones>
<Cents>0</Cents>
</BackingTrack>"""


def _build_assets_xml(mp3_path: Path, asset_id: str, embedded_path: str) -> str:
    """Build the Assets XML block as a string."""
    original_path = str(mp3_path.parent / "audio.mp3")
    return f"""<Assets>
<Asset id="0">
<OriginalFilePath><![CDATA[{original_path}]]></OriginalFilePath>
<OriginalFileSha1>{asset_id}</OriginalFileSha1>
<EmbeddedFilePath><![CDATA[{embedded_path}]]></EmbeddedFilePath>
</Asset>
</Assets>"""


def sync_gp_file(gp_file: Path, points: list[float], output_path: Path, mp3_path: Path | None = None) -> list[float]:
    """
    Sync a GP7/8 file by embedding audio and adding SyncPoint automations.
    Uses string-based XML manipulation to preserve the original formatting.
    Returns the computed BPM list.
    """
    if not zipfile.is_zipfile(str(gp_file)):
        print(f"  ERROR: {gp_file} is not a valid GP7/8 file (not a ZIP archive)")
        sys.exit(1)

    # Read the raw XML as a string (preserving CDATA, formatting, etc.)
    with zipfile.ZipFile(str(gp_file), "r") as zf:
        xml_raw = zf.read("Content/score.gpif").decode("utf-8")

    # Also parse with ET for extracting time signatures and original tempo
    root = ET.fromstring(xml_raw)

    original_tempo = get_original_tempo(root)
    print(f"  Original tempo: {original_tempo} BPM")

    # Extract time signatures per measure
    master_bars = root.find("MasterBars")
    time_signatures = []
    for bar in master_bars:
        ts_elem = bar.find("Time")
        time_signatures.append(ts_elem.text if ts_elem is not None else "4/4")

    num_measures = len(time_signatures)
    print(f"  Measures: {num_measures}")
    print(f"  Time signatures: {', '.join(sorted(set(time_signatures)))}")

    order = playback_order(master_bars)
    bpms = compute_bpms([time_signatures[i] for i in order], points)

    # --- String-based XML modifications ---
    xml = xml_raw

    # 1. Replace <Automations>...</Automations> in MasterTrack
    has_audio = mp3_path and mp3_path.exists()
    mp3_data = None
    embedded_path = None
    asset_id = None

    if has_audio:
        mp3_data = mp3_path.read_bytes()
        asset_id = generate_asset_sha1(mp3_data)
        embedded_path = f"Content/Assets/{asset_id}.mp3"
        print(f"  Embedding audio: {mp3_path.name} ({len(mp3_data) / 1024 / 1024:.1f} MB)")

    repeat_order = order if order != list(range(num_measures)) else None
    new_automations = _build_automations_xml(original_tempo, bpms, points, bool(has_audio), repeat_order)
    xml = re.sub(
        r'<Automations>.*?</Automations>',
        new_automations,
        xml,
        count=1,
        flags=re.DOTALL,
    )

    if has_audio and mp3_data:
        # Frame padding is 0 because we trim the audio to start at measure 1
        frame_padding = 0
        print(f"  Frame padding: {frame_padding} (audio trimmed to start at measure 1)")

        # 2. Remove existing BackingTrack and Assets if present
        xml = re.sub(r'<BackingTrack>.*?</BackingTrack>\s*', '', xml, flags=re.DOTALL)
        xml = re.sub(r'<Assets>.*?</Assets>\s*', '', xml, flags=re.DOTALL)

        # 3. Insert BackingTrack after </MasterTrack>
        backing_xml = _build_backing_track_xml(frame_padding)
        xml = xml.replace('</MasterTrack>', '</MasterTrack>\n' + backing_xml)

        # 4. Insert Assets before </GPIF> (end of file)
        assets_xml = _build_assets_xml(mp3_path, asset_id, embedded_path)
        xml = xml.replace('</GPIF>', assets_xml + '\n</GPIF>')

    xml_bytes = xml.encode("utf-8")

    # Write the output ZIP
    with zipfile.ZipFile(str(output_path), "w", zipfile.ZIP_DEFLATED) as zf_out:
        # Add directory entries that GP8 expects
        for dirname in ["Content/", "Content/Assets/", "Content/ScoreViews/", "Content/Stylesheets/"]:
            zf_out.mkdir(dirname)

        with zipfile.ZipFile(str(gp_file), "r") as zf_in:
            for item in zf_in.infolist():
                if item.filename.endswith("/"):
                    continue
                if item.filename == "Content/score.gpif":
                    zf_out.writestr(item.filename, xml_bytes)
                elif item.filename == "meta.json" and mp3_data:
                    zf_out.writestr(item.filename, b'{\n    "hasAudio": true,\n    "version": "1.0.0"\n}\n')
                elif item.filename == "Content/Preferences.json" and mp3_data:
                    prefs = json.loads(zf_in.read(item.filename))
                    if "view" in prefs and isinstance(prefs["view"], dict):
                        prefs["view"]["backingTrackVisible"] = True
                    zf_out.writestr(item.filename, json.dumps(prefs, separators=(",", ":")).encode("utf-8"))
                else:
                    zf_out.writestr(item.filename, zf_in.read(item.filename))

        # Add the MP3 file into the ZIP
        if mp3_data and embedded_path:
            zf_out.writestr(embedded_path, mp3_data)
            print(f"  Embedded audio at: {embedded_path}")

    return bpms


def print_summary(bpms: list[float], points: list[float]) -> None:
    """Print a summary of the sync results."""
    print("\n=== Sync Summary ===")
    print(f"  Measures: {len(bpms)}")
    print(f"  Video points: {len(points)}")

    if bpms:
        print(f"  BPM range: {min(bpms):.1f} - {max(bpms):.1f}")
        print(f"  Average BPM: {sum(bpms) / len(bpms):.1f}")
        print(f"  Initial BPM: {bpms[0]:.1f}")

    show_n = min(5, len(bpms))
    print(f"\n  First {show_n} measures:")
    for i in range(show_n):
        pt = points[i] if i < len(points) else "N/A"
        print(f"    Measure {i + 1}: {bpms[i]:.1f} BPM @ {pt}s")

    if len(bpms) > 10:
        print(f"\n  Last {show_n} measures:")
        for i in range(len(bpms) - show_n, len(bpms)):
            pt = points[i] if i < len(points) else "N/A"
            print(f"    Measure {i + 1}: {bpms[i]:.1f} BPM @ {pt}s")


def list_video_entries(entries: list[dict]) -> None:
    """Print all available video entries for user selection."""
    print("\nAvailable video entries:")
    print(f"{'Idx':>4} {'Feature':>12} {'Points':>7} {'Tracks':>10} {'Countries':>15}  {'URL'}")
    print("-" * 93)
    for i, e in enumerate(entries):
        countries = e.get("countries")
        country_str = "All" if countries == ["All"] else (f"{len(countries)} countries" if countries else "N/A")
        tracks = e.get("tracks") or "All"
        feature = e.get("feature") or "N/A"
        url = f"https://youtu.be/{e['videoId']}"
        print(f"{i:>4} {feature:>12} {len(e['points']):>7} {str(tracks):>10} {country_str:>15}  {url}")


def main():
    parser = argparse.ArgumentParser(
        description="Songsterr → Synced GP File Generator",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python sync.py --song 23063
  python sync.py --song 23063 --gp-file my_tab.gp
  python sync.py --song https://www.songsterr.com/a/wsa/gary-moore-parisienne-walkways-tab-s23063
  python sync.py --song 23063 --list-videos
  python sync.py --song 23063 --cookies chrome
  python sync.py --song 23063 --raw
        """,
    )
    parser.add_argument("--song", type=str, required=True,
                        help="Songsterr song ID or URL (e.g. 23063 or https://www.songsterr.com/a/wsa/...-tab-s23063)")
    parser.add_argument("--video-index", type=int, default=None,
                        help="Index of the video entry to use (see --list-videos)")
    parser.add_argument("--gp-file", type=str, default=None,
                        help="Path to GP7/8 file")
    parser.add_argument("--cookies", type=str, default=None,
                        help="Browser to extract cookies from (chrome, firefox, safari, edge, etc.)")
    parser.add_argument("--list-videos", action="store_true",
                        help="List available video entries and exit")
    parser.add_argument("--raw", action="store_true",
                        help="Also save the untrimmed audio and a sync JSON next to the GP file")

    args = parser.parse_args()

    # Parse song ID from URL or raw number
    song_id_str = args.song.strip()
    m = re.search(r'-s(\d+)', song_id_str)
    if m:
        song_id = int(m.group(1))
    elif song_id_str.isdigit():
        song_id = int(song_id_str)
    else:
        print(f"  ERROR: Could not parse song ID from: {song_id_str}")
        print("  Provide a numeric ID or a Songsterr URL (e.g. https://www.songsterr.com/a/wsa/...-tab-s23063)")
        sys.exit(1)

    # Step 1: Get latest revision
    print("\n[1/5] Fetching song metadata...")
    meta = fetch_song_meta(song_id)
    revision_id = meta["revisionId"]
    print(f"  Song: {meta['artist']} - {meta['title']}")
    print(f"  Latest revision: {revision_id}")

    # Step 2: Fetch video points
    print("\n[2/5] Fetching video points...")
    try:
        entries = fetch_video_points(song_id, revision_id, meta)
    except (ValueError, requests.RequestException) as exc:
        sys.exit(f"Error fetching video timing: {exc}")

    if args.list_videos:
        list_video_entries(entries)
        return

    # Step 3: Select video entry
    print("\n[3/5] Selecting video entry...")
    entry = select_video_entry(entries, args.video_index)
    points = entry["points"]
    video_id = entry["videoId"]

    # Resolve GP file
    if args.gp_file:
        gp_file = Path(args.gp_file).resolve()
        if not gp_file.exists():
            print(f"\n  ERROR: GP file not found: {gp_file}")
            sys.exit(1)
    else:
        # Auto-generate GP file from Songsterr data
        print("\n  Generating GP file from Songsterr...")
        gp_meta, tracks = gen_gp.fetch_all_tracks(song_id, meta=meta)
        safe = "".join(c if c.isalnum() or c in " -_" else "" for c in
                       f"{meta['artist']} - {meta['title']}").strip()
        gp_file = Path(f"{safe or 'output'}.gp").resolve()
        gen_gp.generate_gp(tracks, gp_file, gp_meta)

    # Output goes next to the original GP file
    gp_dir = gp_file.parent

    # Step 4: Download YouTube audio (trimmed to start at measure 1)
    print("\n[4/5] Downloading YouTube audio...")
    audio_path = gp_dir / ".tmp_audio.mp3"
    trim_start = points[0] if points else 0.0
    raw_stem = f"{gp_file.stem}_{quote(video_id, safe='')}" if args.raw else None
    raw_audio = gp_dir / f"{raw_stem}_raw.mp3" if args.raw else None
    try:
        if raw_audio:
            download_youtube_audio(video_id, raw_audio, cookies_browser=args.cookies)
            subprocess.run([_ffmpeg_bin(), "-y", "-ss", str(trim_start), "-i", str(raw_audio),
                            "-c", "copy", str(audio_path)], check=True, capture_output=True)
        else:
            download_youtube_audio(video_id, audio_path, trim_start=trim_start, cookies_browser=args.cookies)
    except Exception as e:
        print(f"  WARNING: Audio download failed: {e}")
        print("  Continuing without audio...")

    if args.raw:
        (gp_dir / f"{raw_stem}_sync.json").write_text(json.dumps(
            build_raw_sync_data(meta, entries, video_id, points), indent=2))

    # Step 5: Sync GP file
    print("\n[5/5] Syncing GP file...")
    print(f"  Loading: {gp_file}")

    synced_path = gp_dir / f"{gp_file.stem}_synced{gp_file.suffix}"
    bpms = sync_gp_file(gp_file, points, synced_path, mp3_path=audio_path)

    # Clean up temp MP3 (it's now embedded in the GP file)
    if audio_path.exists():
        audio_path.unlink()
        print("  Cleaned up temporary audio file")

    print_summary(bpms, points)

    print(f"\nSaved: {synced_path}")
    print("Done!")


if __name__ == "__main__":
    main()
