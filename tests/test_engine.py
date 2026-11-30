import json
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest

from factrack.media import NoSubtitles, find_subtitles, sidecar_candidates
from factrack.plex import PlexServer, map_path, parse_guids, suggest_mapping
from factrack.srt import Cue, read_srt
from factrack.sync import sync_track
from factrack.validate import validate_file, validate_track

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
    t["notes"][2]["start_ms"] = 191000  # overlaps n02
    t["notes"][0]["text"] = "see https://example.com"
    problems = " | ".join(validate_track(t))
    assert "sources" in problems and "overlap" in problems and "links in sources" in problems


def test_validation_checks_file_location(tmp_path):
    d = tmp_path / "tracks" / "movies"
    d.mkdir(parents=True)
    (d / "tt9999999.json").write_text(json.dumps(make_track()))
    assert any("tracks/movies/tt0111161.json" in p for p in validate_file(d / "tt9999999.json"))
    (d / "tt0111161.json").write_text(json.dumps(make_track()))
    assert validate_file(d / "tt0111161.json") == []


# ---------- media ----------

def test_sidecar_preference(tmp_path):
    v = tmp_path / "Movie (1994).mkv"
    v.touch()
    for name in ["Movie (1994).zxx.srt", "Movie (1994).en.forced.srt", "Movie (1994).srt", "Movie (1994).en.srt", "Movie (1994).fr.srt"]:
        (tmp_path / name).write_text("1\n00:00:01,000 --> 00:00:02,000\nhi\n")
    assert [p.name for p in sidecar_candidates(v)] == ["Movie (1994).en.srt", "Movie (1994).srt"]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_extracts_embedded_subtitles(tmp_path):
    v = tmp_path / "Lighthouse (1994).mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=64x36:r=1:d=310", "-i", str(SAMPLE),
                    "-map", "0", "-map", "1", "-c:s", "srt", "-metadata:s:s:0", "language=eng", str(v)], check=True)
    path, where = find_subtitles(v, tmp_path / "cache")
    assert "embedded" in where
    cues = read_srt(path)
    assert len(cues) == 4 and cues[2].text.startswith("Light the lamp")


def test_no_subtitles(tmp_path):
    v = tmp_path / "x.mkv"
    v.write_bytes(b"not a video")
    with pytest.raises(NoSubtitles):
        find_subtitles(v)


# ---------- plex ----------

def test_parse_guids():
    assert parse_guids({"Guid": [{"id": "imdb://tt0111161"}, {"id": "tmdb://278"}]}) == {"imdb": "tt0111161", "tmdb": "278"}
    assert parse_guids({"guid": "com.plexapp.agents.imdb://tt0111161?lang=en"}) == {"imdb": "tt0111161"}


def test_path_mapping(tmp_path):
    (tmp_path / "media" / "Movies").mkdir(parents=True)
    assert suggest_mapping("/data/Movies", [str(tmp_path / "media")]) == str(tmp_path / "media" / "Movies")
    assert suggest_mapping("/nope/elsewhere", [str(tmp_path / "media")]) is None
    m = {"/data/Movies": "/media/Movies"}
    assert map_path("/data/Movies/A (1994)/A.mkv", m) == Path("/media/Movies/A (1994)/A.mkv")
    assert map_path("/data/MoviesX/a.mkv", m) == Path("/data/MoviesX/a.mkv")


def test_plex_movies_and_episodes():
    def handler(req: httpx.Request):
        assert req.headers["X-Plex-Token"] == "tok"
        p, q = req.url.path, dict(req.url.params)
        if p == "/library/sections/1/all":
            return httpx.Response(200, json={"MediaContainer": {"Metadata": [{
                "ratingKey": "10", "title": "The Shawshank Redemption", "year": 1994,
                "Guid": [{"id": "imdb://tt0111161"}], "Media": [{"Part": [{"file": "/movies/S/S.mkv"}]}]}]}})
        if p == "/library/sections/2/all" and q.get("type") == "2":
            return httpx.Response(200, json={"MediaContainer": {"Metadata": [{"ratingKey": "50", "title": "Show", "Guid": [{"id": "imdb://tt0903747"}]}]}})
        if p == "/library/sections/2/all" and q.get("type") == "4":
            return httpx.Response(200, json={"MediaContainer": {"Metadata": [{"ratingKey": "51", "title": "Pilot", "grandparentRatingKey": 50,
                "parentIndex": 1, "index": 1, "Media": [{"Part": [{"file": "/tv/Show/S01E01.mkv"}]}]}]}})
        return httpx.Response(404)
    px = PlexServer("http://plex", "tok", "cid", transport=httpx.MockTransport(handler))
    m = px.items({"key": "1", "type": "movie"})[0]
    assert m.track_key == "movies/tt0111161" and m.label == "The Shawshank Redemption (1994)"
    e = px.items({"key": "2", "type": "show"})[0]
    assert e.track_key == "tv/tt0903747/s01e01" and e.label == "Show S01E01 · Pilot"
