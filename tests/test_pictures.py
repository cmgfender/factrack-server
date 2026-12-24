"""Facts timed by a rip's picture subtitles (Blu-ray PGS): when the lines appear, never what they say. No network."""

import random
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from factrack import pictures
from factrack import service as service_module
from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import Service

MIN = 60_000
rng = random.Random(7)
LINES = sorted(rng.sample(range(2 * MIN, 58 * MIN, 900), 400))  # a film's 400 lines of dialogue
RUNTIME = 60 * MIN


def note(i, line, **kw):
    return {"id": f"n{i:02}", "start_ms": line + 500, "duration_ms": 8000, "lang": "en", "text": f"Fact {i}.",
            "category": "production", "origin": "human", "reviewed": True,
            "anchor": {"text": f"Line number {i} of the film.", "cue_start_ms": line},
            "sources": [{"name": "S", "url": "https://example.org/a", "quote": f"Fact {i}."}], **kw}


NOTES = [note(i, LINES[i * 19]) for i in range(20)]
TRACK = {"format": "factrack/0.2", "title": "Film", "ids": {"imdb": "tt1"}, "official": [n["id"] for n in NOTES],
         "notes": NOTES, "reference": {"runtime_ms": RUNTIME}}


def fit(starts, length=RUNTIME + 3 * MIN, notes=NOTES, runtime=RUNTIME):
    return pictures.fit(dict(TRACK, notes=notes), NOTES, [starts], length, runtime)


def test_same_cut_with_another_opening():
    track, stats = fit([t + 12_000 for t in LINES], RUNTIME + 12_000)
    assert [n["start_ms"] for n in track["notes"]] == [n["start_ms"] + 12_000 for n in NOTES]
    assert stats["timing_matches"] == 20 and stats["pictures"] and not stats["hidden"]


def test_few_shown_facts_are_placed_by_all_of_them():
    track, _ = fit([t + 5_000 for t in LINES], notes=NOTES[3:5])
    assert [n["start_ms"] for n in track["notes"]] == [n["start_ms"] + 5_000 for n in NOTES[3:5]]


@pytest.mark.parametrize("case", ["other film", "other length", "unknown length", "scene cut", "few lines"])
def test_refused_when_not_clearly_this_cut(case):
    other = random.Random(1)
    starts, length = LINES, RUNTIME
    if case == "other film":
        starts = sorted(other.sample(range(2 * MIN, 58 * MIN, 900), 400))
    elif case == "other length":
        length = 2 * RUNTIME
    elif case == "unknown length":
        length = None
    elif case == "scene cut":
        starts = [t if t < 30 * MIN else t - 4 * MIN for t in LINES if not 30 * MIN <= t < 34 * MIN]
    else:
        starts = LINES[:6]
    assert fit(starts, length) is None


def test_changed_ending_hides_only_its_facts():
    late = NOTES[18]["anchor"]["cue_start_ms"] - 1000
    track, stats = fit([t if t < late else t + 90_000 for t in LINES], RUNTIME + 90_000)
    assert {n["id"] for n in NOTES[18:]} <= set(stats["hidden"])
    assert all(n["start_ms"] == NOTES[int(n["id"][1:])]["start_ms"] for n in track["notes"])


# ---- a real file with a real picture track

def _pgs(starts):
    def seg(ms, kind, body):
        return b"PG" + struct.pack(">IIBH", ms * 90, 0, kind, len(body)) + body
    out = b""
    for i, ms in enumerate(starts):
        w, h = 64, 8
        row = b"\x01\x02" * (w // 2) + b"\x00\x00"
        data = struct.pack(">HH", w, h) + row * h
        size = struct.pack(">HHB", 1920, 1080, 0x10)
        window = struct.pack(">BBHHHH", 1, 0, 100, 900, w, h)
        out += seg(ms, 0x16, size + struct.pack(">HBBBB", 2 * i % 65536, 0x80, 0, 0, 1) + struct.pack(">HBBHH", 0, 0, 0, 100, 900))
        out += seg(ms, 0x17, window)
        out += seg(ms, 0x14, b"\x00\x00" + bytes([1, 235, 128, 128, 255, 2, 16, 128, 128, 255]))
        out += seg(ms, 0x15, struct.pack(">HBB", 0, 0, 0xC0) + len(data).to_bytes(3, "big") + data)
        out += seg(ms, 0x80, b"")
        end = ms + 700
        out += seg(end, 0x16, size + struct.pack(">HBBBB", (2 * i + 1) % 65536, 0, 0, 0, 0)) + seg(end, 0x17, window) + seg(end, 0x80, b"")
    return out


def make_video(path: Path, starts, lang="eng", length_s=RUNTIME // 1000):
    path.parent.mkdir(parents=True, exist_ok=True)
    sup = path.with_suffix(".sup")
    sup.write_bytes(_pgs(starts))
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-copyts", "-f", "lavfi", "-i", f"color=black:s=16x16:r=1:d={length_s}",
                    "-i", str(sup), "-map", "0:v", "-map", "1:s", "-c:v", "mpeg4", "-c:s", "copy",
                    "-metadata:s:s:0", f"language={lang}", str(path)], check=True, timeout=120)
    sup.unlink()


needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg missing")


@pytest.fixture
def server(tmp_path):
    media = tmp_path / "media"
    video = media / "Film (2020)" / "Film (2020).mkv"
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, community_enabled=False, media_roots=[str(media)])
    service = Service(store)
    service.items = {"1": PlexItem("1", "Film", 2020, "movie", [str(video)], imdb="tt1")}
    service._ensure_worker = lambda: None
    service.refresh_in_app = lambda item: True
    store.save_track("movies/tt1", TRACK)
    return store, service, video


@needs_ffmpeg
def test_a_real_picture_track_places_the_facts(server, monkeypatch):
    store, service, video = server
    make_video(video, [t + 7_000 for t in LINES])
    # a page or an app asking first never waits for the whole film to be read
    monkeypatch.setattr(pictures, "read_line_times", lambda *a: pytest.fail("read for a page"))
    service.fit_for_video(TRACK, [], video, "1")
    monkeypatch.undo()
    state = service.process("1")
    assert state["status"] == "ready", state["message"]
    assert "picture subtitles" in state["subtitles"] and state["sync"]["pictures"]
    text = video.with_name("Film (2020).zxx.srt").read_text()
    first = NOTES[0]["start_ms"] + 7_000
    assert f"00:{first // MIN:02}:{first // 1000 % 60:02},{first % 1000:03} -->" in text
    assert not video.with_name("Film (2020).mis.srt").exists()  # no words, so no dialogue + facts track

    # renamed, then written again after a setting changed: not read a second time
    monkeypatch.setattr(pictures, "read_line_times", lambda *a: pytest.fail("read twice"))
    moved = video.with_name("Film (2020) Remux.mkv")
    video.rename(moved)
    service.items["1"].files[:] = [str(moved)]
    assert service.process("1")["status"] == "ready"


@needs_ffmpeg
def test_a_picture_track_that_does_not_match_is_said_plainly(server):
    store, service, video = server
    make_video(video, sorted(random.Random(3).sample(range(2 * MIN, 58 * MIN, 900), 400)))
    state = service.process("1")
    assert state["status"] == "no-subs" and "are pictures" in state["message"]
    assert not list(video.parent.glob("*.srt"))


@needs_ffmpeg
def test_other_languages_are_not_read(server, monkeypatch):
    _, service, video = server
    make_video(video, LINES[:20], lang="ger", length_s=60)
    monkeypatch.setattr(pictures, "read_line_times", lambda *a: pytest.fail("read a German track"))
    assert service.process("1")["status"] == "no-subs"


@needs_ffmpeg
def test_check_setup_counts_picture_subtitles(server):
    """It said "None for: Film (2020)", with how to add subtitles, for a copy whose facts were already on screen."""
    from factrack import doctor
    store, service, video = server
    make_video(video, LINES)
    store.update_settings(media_folders=[str(video.parent.parent)])
    item = next(iter(service.items.values()))
    assert service.subtitle_source(item) == "pictures inside the video"
    checks = {c["name"]: c for c in doctor.run(service)}
    subs = checks["Dialogue subtitles"]
    assert subs["status"] == "ok" and not subs["fix"] and "None for" not in subs["detail"]
    assert "(1 pictures inside the video). Pictures (Blu-ray, DVD) can time community facts" in subs["detail"]


@needs_ffmpeg
def test_an_update_looks_again_at_titles_without_subtitles(server, monkeypatch):
    """After updating to the version that can time facts from picture subtitles, such titles still said "can't be read
    yet" until the next nightly check."""
    store, service, video = server
    make_video(video, LINES)
    other = PlexItem("2", "Unknown film", 2021, "movie", [str(video)], imdb="tt2")
    service.items["2"] = other
    for key in ("1", "2"):
        store.set_state(key, status="no-subs", nosubs_stamp="0.6.1 " + service.copy_stamp(service.items[key]))
    monkeypatch.setattr(service, "may_have_community_notes", lambda key: key == "movies/tt1")
    service._upgrade_subtitles()
    service._upgrade_thread.join(10)
    assert store.get_state("1")["status"] == "queued" and store.get_state("2")["status"] == "no-subs"  # no facts for it
    assert service.process("1")["status"] == "ready"

    # Once: this version's own answer isn't asked for again at the next start.
    store.set_state("1", status="no-subs", nosubs_stamp=service._no_subs_stamp(service.items["1"]))
    (store.root / "subtitle-format").unlink()
    again = Service(store)
    again.items, again._ensure_worker, again.may_have_community_notes = service.items, lambda: None, lambda key: True
    store.set_state("2", status="no-subs", nosubs_stamp=again._no_subs_stamp(other))
    again._upgrade_subtitles()
    again._upgrade_thread.join(10)
    assert store.get_state("1")["status"] == store.get_state("2")["status"] == "no-subs"
