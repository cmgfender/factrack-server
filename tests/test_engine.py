import json
from pathlib import Path


from factrack.srt import Cue, read_srt
from factrack.sync import sync_track
from factrack.validate import validate_track

SAMPLE = Path(__file__).parent.parent / "examples" / "sample.en.srt"
SRC = [{"name": "W", "url": "https://en.wikipedia.org/w/index.php?oldid=1", "quote": "A passage long enough to prove the note."}]


def make_track(**over):
    t = {
        "format": "factrack/0.1", "title": "T", "ids": {"imdb": "tt0111161"}, "license": "CC-BY-SA-4.0",
        "reference_runtime_ms": 304000,
        "notes": [
            {"id": "n01", "start_ms": 5000, "duration_ms": 8000, "anchor": {"text": "Welcome to the lighthouse, keeper.", "cue_start_ms": 5000},
             "text": "A", "sources": SRC, "origin": "ai", "reviewed": False},
            {"id": "n02", "start_ms": 190000, "duration_ms": 8000, "anchor": {"text": "Light the lamp before the ship arrives!", "cue_start_ms": 190000},
             "text": "B", "sources": SRC, "origin": "ai", "reviewed": False},
            {"id": "n03", "start_ms": 240000, "duration_ms": 8000, "anchor": {"text": "A line that isn't in this copy at all", "cue_start_ms": 240000},
             "text": "C", "sources": SRC, "origin": "human", "reviewed": True},
        ],
    }
    t.update(over)
    return t


# ---------- sync ----------

def shifted(cues, ms):
    return [Cue(c.index, c.start_ms + ms, c.end_ms + ms, c.text) for c in cues]


def test_sync_handles_a_longer_intro():
    cues = shifted(read_srt(SAMPLE), 12_000)  # this copy has 12 extra seconds of logos
    out, stats = sync_track(make_track(), cues)
    starts = {n["id"]: n["start_ms"] for n in out["notes"]}
    assert starts["n01"] == 17_000 and starts["n02"] == 202_000
    assert starts["n03"] == 252_000  # unmatched note borrows its neighbour's offset
    assert stats["anchored"] == 2


def test_sync_handles_an_inserted_scene():
    cues = read_srt(SAMPLE)
    cues = cues[:2] + shifted(cues[2:], 45_000)  # extended cut adds 45 s after cue 2
    out, _ = sync_track(make_track(), cues)
    starts = {n["id"]: n["start_ms"] for n in out["notes"]}
    assert starts["n01"] == 5_000 and starts["n02"] == 235_000


def test_sync_hides_notes_where_the_cut_differs():
    cues = read_srt(SAMPLE)
    cues = cues[:3] + shifted(cues[3:], 45_000)  # 45 s scene added between the lamp line and the map line
    t = make_track()
    t["notes"].append({**t["notes"][0], "id": "n04", "start_ms": 300000,
                       "anchor": {"text": "I always knew the old map was a fake.", "cue_start_ms": 300000}})
    out, stats = sync_track(t, cues)
    starts = {n["id"]: n["start_ms"] for n in out["notes"]}
    assert starts == {"n01": 5000, "n02": 190000, "n04": 345000}
    assert stats["hidden"] == ["n03"]  # unmatched, and its neighbours disagree (0 s vs +45 s)


def test_sync_does_not_modify_input():
    t = make_track()
    sync_track(t, shifted(read_srt(SAMPLE), 5000))
    assert t["notes"][0]["start_ms"] == 5000


# ---------- validate ----------

def test_valid_track_passes():
    assert validate_track(make_track()) == []


def test_validation_messages_are_readable():
    t = make_track()
    t["notes"][1]["sources"] = []
    t["notes"][0]["text"] = "see https://example.com"
    problems = " | ".join(validate_track(t))
    assert "sources" in problems and "links in sources" in problems


def test_bundles_with_other_cuts_and_quality_checks_are_valid():
    """The community's own tracks carry `editions` and `checks`: an editor save or an import of one was refused."""
    shared = Path(__file__).parent / "vectors" / "shared"
    cuts = json.loads((shared / "compile" / "04-editions.json").read_text())["bundle"]
    assert validate_track(cuts) == []
    checked = next(c["bundle"] for c in json.loads((shared / "quality.json").read_text()) if "checks" in c["bundle"])
    assert not [p for p in validate_track(checked) if not p.startswith("note ")]  # the schema takes it


def test_reading_speed_counts_wide_characters_twice():
    """SPEC 3.4: 50 ms per column, and a Chinese, Japanese or Korean character takes two."""
    from factrack.validate import note_problems
    note = {"id": "k1", "duration_ms": 1500, "lang": "ja", "text": "この映画は一九七九年に撮影された作品です。"}  # 21 wide
    assert any("too fast" in p for p in note_problems(note))
    assert not note_problems({**note, "duration_ms": 2200})


def test_control_characters_in_note_text_are_refused():
    t = make_track()
    t["notes"][0]["text"] = "A stray\x00 NUL turns a whole subtitle file into another encoding."
    assert any("text" in p for p in validate_track(t))


def test_overlap_is_fine_in_a_bundle_but_not_in_a_playable_track():
    from factrack.track import as_bundle
    t = as_bundle(make_track())
    t["notes"][2]["start_ms"] = t["notes"][1]["start_ms"] + 1000  # two contributors picked the same moment
    assert validate_track(t) == []
    playable = {**{k: v for k, v in t.items() if k in ("title", "ids", "license")},
                "format": "factrack/0.2", "language": "en", "notes": t["notes"]}
    assert any("overlap" in p for p in validate_track(playable))


def test_levels_pick_from_the_ranked_master():
    from factrack.compile import compile_track
    from factrack.track import as_bundle
    b = as_bundle(make_track())
    starts = {n["id"]: n["start_ms"] for n in b["notes"]}
    b["official"] = list(reversed(b["official"]))  # rank the last note first
    heavy = [n["id"] for n in compile_track(b, "official", "heavy")["notes"]]
    assert heavy == sorted(starts, key=starts.get)
    light = [n["id"] for n in compile_track(b, "official", "light")["notes"]]
    assert light[0] == b["official"][0] and len(light) <= len(heavy)
