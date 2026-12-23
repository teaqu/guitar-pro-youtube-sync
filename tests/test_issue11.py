"""Issue #11. Minimal effect fields from public tracks on otherwise identical beats."""

from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from gen_gp import generate_gp


def export(tmp_path, beats):
    track = {
        "name": "Guitar", "instrument": "Electric Guitar", "instrumentId": 27,
        "strings": 6, "tuning": [64, 59, 55, 50, 45, 40],
        "measures": [{"voices": [{"beats": beats}]}],
    }
    path = tmp_path / "score.gp"
    generate_gp([track], path)
    with ZipFile(path) as archive:
        score = ET.fromstring(archive.read("Content/score.gpif"))
    by_id = {b.get("id"): b for b in score.findall("Beats/Beat")}
    notes = {n.get("id"): n for n in score.findall("Notes/Note")}
    ordered = [by_id[i] for i in score.findtext("Voices/Voice/Beats").split()]
    return ordered, [[notes[i] for i in b.findtext("Notes").split()] for b in ordered]


def prop(name, child):
    return f"Properties/Property[@name='{name}']/{child}"


@pytest.mark.parametrize("beat, note, path, expected", [
    pytest.param({"tapping": True}, {}, prop("Tapped", "Enable"), "", id="mean-street-tap"),
    pytest.param({"slapping": True}, {}, prop("Slapped", "Enable"), "", id="mean-street-slap"),
    pytest.param({}, {"trill": {"auxiliaryFret": 9, "speed": 75}}, "Trill", "59", id="trooper"),
    pytest.param({}, {"leftHandVibrato": "slight"}, "Vibrato", "Slight", id="seek-slight"),
    pytest.param({}, {"leftHandVibrato": "wide"}, "Vibrato", "Wide", id="psychosocial-wide"),
    pytest.param({"vibratoWithTremoloBar": "slight"}, {}, prop("VibratoWTremBar", "Strength"),
                 "Slight", id="vai-slight"),
    pytest.param({"vibratoWithTremoloBar": "wide"}, {}, prop("VibratoWTremBar", "Strength"),
                 "Wide", id="vai-wide"),
    pytest.param({"palmMute": True}, {}, prop("PalmMuted", "Enable"), "", id="psychosocial-pm"),
    pytest.param({"wahwah": "open"}, {}, "Wah", "Open", id="voodoo-open"),
    pytest.param({"wahwah": "closed"}, {}, "Wah", "Closed", id="voodoo-closed"),
    pytest.param({}, {"pickScrape": "down"}, prop("Slide", "Flags"), "64", id="holy-diver"),
    pytest.param({}, {"pickScrape": "up"}, prop("Slide", "Flags"), "128", id="scrape-up"),
    pytest.param({"rasgueado": "amiAnapaest"}, {}, prop("Rasgueado", "Rasgueado"),
                 "ami_2", id="flamenco-mood"),
    pytest.param({"golpe": "finger"}, {}, "Golpe", "Finger", id="pink"),
    pytest.param({"popping": True}, {}, prop("Popped", "Enable"), "", id="hair"),
])
def test_effect(tmp_path, beat, note, path, expected):
    chord = [{"string": 3, "fret": 7}, {"string": 4, "fret": 5}]
    plain = {"type": 4, "notes": chord}
    effect = {**plain, **beat, "notes": [{**chord[0], **note}, chord[1]]}
    beats, notes = export(tmp_path, [plain, effect, plain, effect])
    if note or "tapping" in beat or "palmMute" in beat:
        elements = [n[0] for n in notes]
        assert notes[1][1].findtext(path) == (None if note else expected)
    else:
        elements = beats
    assert [e.findtext(path) for e in elements] == [None, expected, None, expected]


@pytest.mark.parametrize("kind,fret,hf", [
    pytest.param("natural", 12, 12, id="sanitarium"),
    pytest.param("pinch", 3, 3.2, id="psychosocial"),
])
def test_harmonic(tmp_path, kind, fret, hf):
    note = {"string": 0, "fret": fret}
    _, notes = export(tmp_path, [{"type": 4, "notes": [dict(note, **effect)]}
                                for effect in [{}, {"harmonic": kind, "harmonicFret": hf}]])
    assert [n[0].findtext(prop("HarmonicType", "HType")) for n in notes] == [None, kind.title()]
    assert notes[1][0].findtext(prop("HarmonicFret", "HFret")) == str(hf)


@pytest.mark.parametrize("key,path,duration", [
    pytest.param("pickStroke", prop("PickStroke", "Direction"), None, id="pick-dedup"),
    pytest.param("brushStroke", prop("Brush", "Direction"), 30, id="nirvana"),
    # Current Aranjuez r6948772 has down only. Up also occurs in Vai, bar 23.
    pytest.param("arpeggio", "Arpeggio", 120, id="aranjuez"),
])
def test_directions(tmp_path, key, path, duration):
    data = []
    for direction in [None, "down", "up", "down"]:
        beat = {"type": 4, "notes": [{"fret": 7, "string": 0}]}
        if direction:
            beat[key] = direction if duration is None else {
                "direction": direction, "duration": duration, "shift": 100}
        data.append(beat)
    beats, _ = export(tmp_path, data)
    assert [b.findtext(path) for b in beats] == [None, "Down", "Up", "Down"]
    if duration:
        assert beats[1].findtext("XProperties/XProperty[@id='687935489']/Int") == str(duration)


def test_little_guitars_grace_slide(tmp_path):
    # r6665166, measure 5. Both fret 3s are present in the source.
    beats, notes = export(tmp_path, [
        {"type": 16, "notes": [{"string": 4, "fret": 2, "slide": "shift"}]},
        {"type": 16, "notes": [{"string": 4, "fret": 3}]},
        {"type": 32, "graceNote": "beforeBeat", "pickStroke": "down",
         "notes": [{"string": 4, "fret": 3, "slide": "legato"}]},
        {"type": 16, "notes": [{"string": 4, "fret": 5}]},
    ])
    assert [b.findtext("GraceNotes") for b in beats] == [None, None, "BeforeBeat", None]
    assert [n[0].findtext(prop("Fret", "Fret")) for n in notes] == ["2", "3", "3", "5"]
    assert [n[0].findtext(prop("Slide", "Flags")) for n in notes] == ["1", None, "2", None]
    assert all(n[0].find("Tie") is None for n in notes)
    assert beats[1].get("id") != beats[2].get("id")


def test_dense_grace_slide_layout(tmp_path):
    # Little Guitars r6665166 bar 5. GP 8 overlaps the normal and grace
    # fret 3 with both staves visible and three dense measures on one line.
    def beat(fret, **kwargs):
        return {"type": 16, "notes": [{"string": 4, "fret": fret}], **kwargs}

    dense = [beat(0)] * 8 + [beat(3), beat(2), beat(3), {
        "type": 32, "graceNote": "beforeBeat", "pickStroke": "down",
        "notes": [{"string": 4, "fret": 3, "slide": "legato"}],
    }, beat(5), beat(5), beat(2), beat(0)]
    dense[4] = beat(3, type=8)
    plain = [beat(0)] * 16

    def track(bars):
        return {"strings": 6, "tuning": [64, 59, 55, 50, 45, 40],
                "measures": [{"voices": [{"beats": b}]} for b in bars]}

    file = tmp_path / "dense.gp"
    generate_gp([track([plain] * 4 + [dense, plain, plain, plain]), track([plain] * 8)], file)
    with ZipFile(file) as archive:
        score = ET.fromstring(archive.read("Content/score.gpif"))
    guitar, other = score.findall("Tracks/Track")
    assert other.findtext("SystemsLayout") == "2"  # template automatic layout
    layout = list(map(int, guitar.findtext("SystemsLayout").split()))
    assert sum(layout) == 8
    assert layout == [3, 2, 3]


def test_pink_golpe_dead_strings_take_priority_over_let_ring(tmp_path):
    # Pink r3312317 bar 4 has dead strings and beat-wide letRing.
    # GP 8 disables Dead Note when importing LetRing on the same string.
    dead = [{"string": i, "fret": 0, "dead": True} for i in range(6)]
    beats, notes = export(tmp_path, [
        {"type": 8, "notes": dead, "letRing": True, "golpe": "finger",
         "brushStroke": {"direction": direction, "duration": 30, "shift": 100}}
        for direction in ("down", "up")
    ] + [{"type": 4, "notes": [dead[0], {"string": 1, "fret": 0}], "letRing": True}])
    for beat, chord in zip(beats[:2], notes[:2]):
        assert beat.findtext("Golpe") == "Finger"
        assert all(n.find(prop("Muted", "Enable")) is not None for n in chord)
        assert all(n.find("LetRing") is None for n in chord)
    assert notes[2][0].find("LetRing") is None
    assert notes[2][1].find("LetRing") is not None
