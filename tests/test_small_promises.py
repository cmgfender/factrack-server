"""Things this server does that no other test noticed when they were broken on purpose. No network."""

import errno
import io
import json
import os
import random
import time
import zipfile
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from factrack import backup, folders, media, mkvindex, notify, pictures, srt
from factrack.config import Store
from factrack.plex import find_mapping
from factrack.srt import read_srt
from factrack.web import app as appmod
from test_leftovers import Home
from test_pictures import LINES, MIN, NOTES, RUNTIME, TRACK


@pytest.fixture
def home(tmp_path):
    return Home(tmp_path)


def _key(home, n):
    return next(k for k, i in home.svc.items.items() if i.title == f"Film {n}")


def _receipts(home):
    return sorted(p.name for p in (home.root / "config" / "sidecars").iterdir())


def _ours(home):
    return sorted(home.svc._receipt(p).name for p in home.media.rglob("*.srt") if ".en." not in p.name)


# ---- what is remembered about the files written ----

def test_nothing_is_remembered_about_files_that_are_gone(home):
    """A record left behind vouches for whatever file gets that name later, also one Factrack never wrote."""
    assert _receipts(home) == _ours(home) and len(_ours(home)) == 4
    home.set(sub_lang="und")
    assert _receipts(home) == _ours(home) and len(_ours(home)) == 4
    home.set(sub_combined=False)
    assert _receipts(home) == _ours(home) and len(_ours(home)) == 2
    home.film(1).with_name("Film 1.en.srt").unlink()  # a title that lost its subtitles: its file moves to the new code
    home.day()
    home.set(sub_lang="fra")
    assert "Film 1.fra.srt" in home.srt() and _receipts(home) == _ours(home)


# ---- a video that is still being copied ----

@pytest.mark.parametrize("age, soon", [(5, True), (3600, False)])
def test_a_file_saved_this_minute_is_looked_at_again_soon(home, age, soon):
    for f in home.film(1).parent.iterdir():
        os.utime(f, (time.time() - age,) * 2)
    home.svc.enqueue(_key(home, 1), "community")
    home.idle()
    assert bool(home.state(1).get("changing")) is soon


# ---- one film kept twice ----

def test_a_copy_named_as_another_cut_needs_no_subtitles(home):
    """The title maps both cuts, and the file's name says which it is: that is enough to place its facts."""
    bundle = home.repo.bundles["movies/tt0000001"]
    bundle["reference"]["edition"] = "Theatrical Cut"
    bundle["editions"] = [{"edition": "Director's Cut", "runtime_ms": 130_000, "map": [[0, 100_000, 30_000]]}]
    film = home.film(1)
    film.with_name("Film 1.en.srt").unlink()
    for old in film.parent.glob("*.srt"):
        old.unlink()
    film.rename(film.with_name("Film 1 {edition-Director's Cut}.mkv"))
    home.svc.forget_community(None)
    home.day()
    state = home.state(1)
    assert state["status"] == "ready", state.get("message")
    [facts] = [p for p in film.parent.glob("*.srt")]
    assert [c.start_ms for c in read_srt(facts)] == [31_000]


# ---- lines before the picture starts ----

@pytest.mark.parametrize("early", ["00:00:-1,-224", "00:00:00,-224"])
def test_a_line_from_before_the_picture_starts_at_zero(tmp_path, early):
    srt = tmp_path / "a.srt"
    srt.write_text(f"1\n{early} --> 00:00:01,500\nThe minus-1 line.\n\n2\n00:00:05,000 --> 00:00:06,000\nHello.\n")
    media._from_zero(srt)
    assert srt.read_text().startswith("1\n00:00:00,000 --> 00:00:01,500\nThe minus-1 line.\n\n2\n00:00:05,000 -->")


# ---- asked for facts for every title before it was known which film one is ----

def test_a_title_skipped_in_get_facts_for_all_gets_them_once_it_is_known(home):
    """...also with both automatic checks off: the owner asked."""
    home.store.update_settings(auto_new_media=False, nightly_scan=False)
    key, item = _key(home, 1), home.svc.items[_key(home, 1)]
    home.store.set_state(key, status="skipped", queued_by="bulk")
    asked = []
    home.svc.enqueue = lambda k, trigger="manual", **_: asked.append((k, trigger))
    assert home.svc._known_at_last(key, item) and asked == [(key, "bulk")]


# ---- Radarr and Sonarr ----

def test_a_better_copy_from_radarr_is_fitted_again(home):
    film = home.film(1)
    film.write_bytes(b"a better copy of the same film")
    film.with_name("Film 1.en.srt").write_text("1\n00:00:09,000 --> 00:00:11,000\nHello there.\n\n"
                                               "2\n00:01:08,000 --> 00:01:10,000\nGoodbye.\n", encoding="utf-8")
    third = home.media / "Film 3 (2001) {imdb-tt0000003}" / "Film 3.mkv"
    third.parent.mkdir()
    third.write_bytes(b"video")
    queued = appmod.look_in_folders(home.store, home.svc, {f"{film.parent.name}/{film.name}".lower()})
    home.idle()
    assert sorted(home.svc.items[k].title for k in queued) == ["Film 1", "Film 3"]  # (the one it didn't name is new)
    assert [c.start_ms for c in read_srt(film.with_name("Film 1.zxx.srt"))] == [9_000]


def test_the_same_copy_imported_again_gets_its_facts_back(home):
    """Sonarr and Radarr delete the subtitle files with the video they replace. When the new video was the same file as
    before (same size and time), the title went on saying it shows facts, with no file, until the next nightly check."""
    film = home.film(1)
    named = {f"{film.parent.name}/{film.name}".lower()}
    assert appmod.look_in_folders(home.store, home.svc, named) == []
    for _ in range(2):
        film.with_name("Film 1.zxx.srt").unlink()
        assert appmod.look_in_folders(home.store, home.svc, named) == [_key(home, 1)]
        home.idle()
        assert film.with_name("Film 1.zxx.srt").exists()


# ---- a restored backup ----

def test_a_restored_backup_shows_in_the_subtitle_files(home):
    """The settings came back, and the files beside the videos kept the look they had before the restore."""
    home.set(sub_prefix="* ")
    saved = home.c.post("/api/ui/backup", json={}).content
    home.set(sub_prefix="", sub_lang="und")
    asked = []
    home.svc.scan, scan = lambda: (asked.append(1), scan())[1], home.svc.scan
    said = home.c.post("/api/ui/restore-backup", content=saved).json()
    assert said["message"] == "Restored." and said["connected"] is True
    end = time.time() + 10
    while time.time() < end and not (asked and home.srt() == ["Film 1.mis.srt", "Film 1.zxx.srt", "Film 2.mis.srt", "Film 2.zxx.srt"]):
        time.sleep(0.05)
    home.idle()
    assert home.srt() == ["Film 1.mis.srt", "Film 1.zxx.srt", "Film 2.mis.srt", "Film 2.zxx.srt"]
    assert "* A fact about film 1." in home.film(1).with_name("Film 1.zxx.srt").read_text(encoding="utf-8")


def test_a_backup_without_a_media_server_says_to_connect_one(home):
    saved = home.c.post("/api/ui/backup", json={}).content
    home.store.update_settings(media_roots=[], media_folders=[])
    said = home.c.post("/api/ui/restore-backup", content=saved).json()
    assert said["connected"] is bool(home.store.settings.sources())
    assert ("Connect your media server again" in said["message"]) is not said["connected"]


# ---- names looked up ----

@pytest.mark.parametrize("code, waits", [(400, False), (403, False), (429, True), (500, True), (503, True)])
def test_only_an_answer_that_may_change_is_waited_for(home, monkeypatch, code, waits):
    """Refused for good, or too busy just now: the first is left for the next scan, and the others go on."""
    request, asked = httpx.Request("GET", "https://www.wikidata.org/"), []

    def look_up(t, searched):
        asked.append(t["path"])
        if t["path"] == "a" and len(asked) == 1:
            raise httpx.HTTPStatusError("x", request=request, response=httpx.Response(code, request=request))
        return {"ids": {}, "at": 0, "v": 0}
    monkeypatch.setattr(home.svc, "look_up", look_up)
    monkeypatch.setattr(home.svc, "LOOKUP_PAUSES_S", (0, 0))
    home.svc._lookup_todo = [{"path": "a"}, {"path": "b"}]
    home.svc._run_lookups()
    assert asked == (["a", "a", "b"] if waits else ["a", "b"])


def test_a_restored_backup_brings_back_what_plays(home):
    """The files beside the videos are newer than the backup. They counted as edited by hand after it, for good, or went
    on showing (or hiding) what the pages no longer said."""
    saved = home.c.post("/api/ui/backup", json={}).content
    home.store.save_layer("movies/tt0000001", {"hidden": ["a"]})
    home.svc.enqueue(_key(home, 1), "community")
    home.idle()
    facts = home.film(1).with_name("Film 1.zxx.srt")
    assert home.state(1)["status"] == "empty" and not read_srt(facts)
    home.svc.scan, scan = lambda: (scan(), done.append(1))[0], home.svc.scan
    done = []
    assert home.c.post("/api/ui/restore-backup", content=saved).status_code == 200
    end = time.time() + 15
    while time.time() < end and not (done and read_srt(facts)):
        time.sleep(0.05)
    home.idle()
    assert "A fact about film 1." in facts.read_text(encoding="utf-8") and home.state(1)["status"] == "ready"
    assert all(home.svc._owned(p) for p in home.media.rglob("*.srt") if ".en." not in p.name)


def test_a_title_that_got_its_facts_after_the_backup_keeps_them(home):
    """Its page said nobody had looked at it yet, while its facts went on playing."""
    old = home.store.state
    home.store.load_state({})
    home.store.update_settings(nightly_scan=False, auto_new_media=False)
    saved = home.c.post("/api/ui/backup", json={}).content
    home.store.load_state(old)
    assert home.c.post("/api/ui/restore-backup", content=saved).status_code == 200
    end = time.time() + 15
    while time.time() < end and home.state(1).get("status") != "ready":
        time.sleep(0.05)
    home.idle()
    assert home.state(1)["status"] == home.state(2)["status"] == "ready"


# ---- the owner's own subtitles ----

@pytest.mark.parametrize("sign", ["\u24d8 ", "", "- "])
@pytest.mark.parametrize("name", ["Film 1.srt", "Film 1.en.srt", "Film 1.1.srt"])
def test_the_owners_subtitles_are_never_taken_for_ours(home, name, sign):
    """With no fact to show, the dialogue + facts track has the same bytes as clean subtitles. The owner's own file was
    then never read again ("no English subtitles"), and Film.srt was cleared away as a renamed one of ours."""
    home.set(sub_prefix=sign)
    own = home.film(1).with_name(name)
    home.film(1).with_name("Film 1.en.srt").rename(own)
    if name == "Film 1.1.srt":  # (no name for the film's dialogue: a second file next to it)
        own.with_name("Film 1.en.srt").write_bytes(own.read_bytes())
    said = own.read_bytes()
    home.day()
    assert home.state(1)["status"] == "ready"
    for hidden, status in ((["a"], "empty"), (["a"], "empty"), ([], "ready"), (["a"], "empty")):
        home.store.save_layer("movies/tt0000001", {"hidden": hidden})
        home.svc.enqueue(_key(home, 1), "community")
        home.idle()
        assert home.state(1)["status"] == status and own.read_bytes() == said
    assert own.with_name("Film 1.mis.srt").read_bytes() == said  # (what made it look like ours)


@pytest.mark.parametrize("sign", ["\u24d8 ", "", "- "])
def test_the_owners_subtitles_after_an_update(home, sign):
    """Earlier versions kept no word on whether a file of theirs shows facts."""
    own = home.film(1).with_name("Film 1.srt")
    home.film(1).with_name("Film 1.en.srt").rename(own)
    said = own.read_bytes()
    home.set(sub_prefix=sign)
    home.store.save_layer("movies/tt0000001", {"hidden": ["a"]})
    home.day()
    for receipt in (home.root / "config" / "sidecars").iterdir():
        receipt.write_text(receipt.read_text().split()[0])
    home.restart()
    for hidden, status in ((["a"], "empty"), ([], "ready")):
        home.store.save_layer("movies/tt0000001", {"hidden": hidden})
        home.svc.scan()
        home.svc.enqueue(_key(home, 1), "community")
        home.idle()
        assert home.state(1)["status"] == status and own.read_bytes() == said


@pytest.mark.parametrize("hide_first", [False, True])
@pytest.mark.parametrize("code", ["en", "fra"])
@pytest.mark.parametrize("which", ["sub_lang", "sub_combined_lang"])
def test_a_track_code_that_is_a_language_never_costs_the_owner_a_file(home, which, code, hide_first):
    """Some players only show a track of a language they know, so people choose en. A title without facts then had a
    dialogue + facts track that was, byte for byte, the owner's own Film.en.srt: Factrack took that for its file, and
    wrote facts into it or cleared it away."""
    own = home.film(1).with_name(f"Film 1.{code}.srt")
    said = home.film(1).with_name("Film 1.en.srt").read_bytes()
    own.write_bytes(said)

    def hide(ids):
        home.store.save_layer("movies/tt0000001", {"hidden": ids})
        home.svc.enqueue(_key(home, 1), "community")
        home.idle()
    steps = [lambda: home.set(**{which: code}), lambda: hide(["a"])]
    for step in [*(reversed(steps) if hide_first else steps), home.day, lambda: hide([]), home.day]:
        step()
        assert own.read_bytes() == said
    assert "already exists" in home.state(1)["message"]  # (says to choose another code)
    home.set(sub_lang="zxx", sub_combined_lang="mis")
    assert own.read_bytes() == said and home.state(1)["status"] == "ready"


@pytest.mark.parametrize("sign", ["\u24d8 ", "", "- "])
def test_a_file_of_ours_that_radarr_renamed_still_goes(home, sign):
    home.set(sub_prefix=sign)
    film = home.film(1)
    for name in ("Film 1.srt", "Film 1.1.srt"):
        film.with_name(name).write_bytes(film.with_name("Film 1.mis.srt").read_bytes())
    home.svc.enqueue(_key(home, 1), "community")
    home.idle()
    assert sorted(p.name for p in film.parent.glob("*.srt")) == ["Film 1.en.srt", "Film 1.mis.srt", "Film 1.zxx.srt"]


def test_a_title_without_facts_whose_folder_moved_is_still_ours(home):
    home.store.save_layer("movies/tt0000001", {"hidden": ["a"]})
    home.svc.enqueue(_key(home, 1), "community")
    home.idle()
    folder = home.film(1).parent
    folder.rename(folder.with_name("Film 1 (2001) remastered {imdb-tt0000001}"))
    home.store.save_layer("movies/tt0000001", {"hidden": []})
    home.day()
    assert home.state(1)["status"] == "ready" and len(home.srt()) == 4


# ---- picture subtitles ----

def test_facts_in_a_scene_that_was_replaced_are_left_out():
    """The same length and the same clock around it, and ten minutes of another scene in the middle."""
    other = random.Random(3)
    start, end = 25 * MIN, 35 * MIN
    lines = sorted([t for t in LINES if not start <= t < end] + other.sample(range(start, end, 700), 70))
    track, stats = pictures.fit(TRACK, NOTES, [lines], RUNTIME, RUNTIME)
    shown = {n["id"]: n["start_ms"] for n in track["notes"]}
    inside = {n["id"] for n in NOTES if start <= n["start_ms"] < end}
    assert len(inside) >= 3 and inside <= set(stats["hidden"])
    assert len(shown) >= len(NOTES) - len(inside) - 2  # the ones beside it may go with it, no others
    assert all(ms == n["start_ms"] for n in NOTES if (ms := shown.get(n["id"])) is not None)


def test_a_fact_with_no_line_of_its_own_needs_lines_on_both_sides():
    loose = [{**NOTES[0], "id": f"loose{at}", "start_ms": at * MIN, "anchor": None} for at in (0, 30, 59)]
    track, stats = pictures.fit(dict(TRACK, notes=[*NOTES, *loose]), [*NOTES, *loose], [LINES], RUNTIME, RUNTIME)
    assert set(stats["hidden"]) == {"loose0", "loose59"}  # before the first line and after the last nothing vouches for them
    assert next(n for n in track["notes"] if n["id"] == "loose30")["start_ms"] == 30 * MIN


def test_only_the_films_own_picture_tracks_are_read(monkeypatch, tmp_path):
    def track(index, codec="hdmv_pgs_subtitle", lang="eng", title="", **disposition):
        return {"index": index, "codec_name": codec, "tags": {"language": lang, "title": title}, "disposition": disposition}
    rows = [track(2, lang="und"), track(3, lang="fre"), track(4, title="Director's commentary", comment=1), track(5, codec="subrip"),
            track(6, forced=1), track(7), {"index": 8, "codec_name": "dvd_subtitle"}]
    monkeypatch.setattr(pictures, "_subtitle_streams", lambda v: rows)
    assert pictures.picture_streams(tmp_path / "Film.mkv") == [7, 2, 8]


@pytest.mark.parametrize("indexed", [True, False])
def test_picture_times_count_from_the_first_picture(monkeypatch, tmp_path, indexed):
    """A recording's clock may start at any time. Clearing the screen is no line, nor is what came before the picture."""
    rows = [(3_000, 500), (5_000, 500), (5_700, 40), (9_000, 500)]
    monkeypatch.setattr(pictures, "clock_start_ms", lambda v: 4_000)
    monkeypatch.setattr(pictures, "indexed_lines", lambda v, i: [mkvindex.Line(ms, None, n, None) for ms, n in rows] if indexed else None)
    packets = [{"stream_index": 2, "pts_time": str(ms / 1000), "size": str(n)} for ms, n in rows]
    packets += [{"stream_index": 3, "pts_time": "6.0", "size": "500"}, {"stream_index": 2, "size": "500"}, {"pts_time": "N/A"}]
    monkeypatch.setattr(pictures.subprocess, "run", lambda *a, **k: type("Out", (), {"stdout": json.dumps({"packets": packets})}))
    assert pictures.read_line_times(tmp_path / "Film.mkv", [2]) == [[1_000, 5_000]]


@pytest.mark.parametrize("kept", ["{", "{}", "[1]", '[["a"]]', "[[1.5]]", "null", ""])
def test_a_damaged_note_of_the_picture_times_is_read_again(monkeypatch, tmp_path, kept):
    video, folder = tmp_path / "Film.mkv", tmp_path / "times"
    video.write_bytes(b"x")
    folder.mkdir()
    monkeypatch.setattr(pictures.shutil, "which", lambda name: name)
    monkeypatch.setattr(pictures, "picture_streams", lambda v: [2])
    monkeypatch.setattr(pictures, "read_line_times", lambda v, i: [[1, 2]])
    assert pictures.line_times(video, folder, read=True) == [[1, 2]]
    note, = folder.iterdir()
    note.write_text(kept)
    assert pictures.line_times(video, folder) is None  # a page asking doesn't wait for it
    assert pictures.line_times(video, folder, read=True) == [[1, 2]] == json.loads(note.read_text())


# ---- the index inside an .mkv ----

def _el(kind, body):
    return bytes.fromhex(kind) + (0x10000000 | len(body)).to_bytes(4, "big") + body


@pytest.mark.parametrize("how, readable", [
    (b"", True), (_el("5034", b""), True), (_el("5034", _el("4254", b"\0")), True),
    (_el("5034", _el("4254", b"\3") + _el("4255", b"ab")), True),
    (_el("5034", _el("4254", b"\1")), False),                          # packed another way
    (_el("5033", b"\1") + _el("5034", b""), False),                    # encrypted
    (_el("5032", b"\3") + _el("5034", b""), False)])                   # more than the lines is packed
def test_a_track_packed_in_a_way_it_cant_read_is_left_to_ffmpeg(how, readable):
    lines = _el("d7", b"\1") + _el("83", b"\x11") + _el("86", b"S_TEXT/UTF8")
    track = _el("ae", lines + (_el("6d80", _el("6240", how)) if how else b""))
    (got,) = mkvindex._subtitle_tracks(track)
    assert (got is not None) is readable
    if readable:
        assert (got.packed, got.prefix) == (("zlib", b"") if how and b"ab" not in how else (None, b"ab" if how else b""))


def test_the_index_is_read_by_the_files_own_clock(tmp_path):
    """Nearly every .mkv counts in milliseconds. One that doesn't had better say so in every time read from it."""
    film = (Path(__file__).parent / "data" / "subtitles.mkv").read_bytes()
    scale = bytes.fromhex("2ad7b183")
    assert film.count(scale + (1_000_000).to_bytes(3, "big")) == 1
    slow = tmp_path / "slow.mkv"
    slow.write_bytes(film.replace(scale + (1_000_000).to_bytes(3, "big"), scale + (2_000_000).to_bytes(3, "big")))
    got = mkvindex.lines(slow, 0, 4, text=True)
    assert [(x.start_ms, x.end_ms) for x in got[:2]] == [(2_000, 5_000), (8_000, 11_000)]


def test_a_track_with_a_clock_of_its_own_is_left_to_ffmpeg():
    plain = _el("d7", b"\1") + _el("83", b"\x11") + _el("86", b"S_TEXT/UTF8")
    assert mkvindex._subtitle_tracks(_el("ae", plain + _el("23314f", b"\x3f\xf0\0\0\0\0\0\0"))) == [None]
    assert mkvindex._subtitle_tracks(_el("ae", plain.replace(b"\x11", b"\1"))) == []  # the picture


# ---- Radarr and Sonarr ----

def test_radarr_knows_a_film_whose_name_looks_like_an_episode(tmp_path):
    video = tmp_path / "Film S01E02 (2020)" / "Film S01E02.mkv"
    hit = {"kind": "movie", "ids": {"imdb": "tt1234567"}, "title": "Film", "year": 2020, "by": "arr"}
    assert folders._identify(video, str(tmp_path), {}, {str(video): hit})["key"] == "movies/tt1234567"
    assert folders._identify(video, str(tmp_path), {}, {str(video): {**hit, "by": "lookup"}})["key"] != "movies/tt1234567"


def test_your_pick_for_a_show_names_it_too(tmp_path):
    video = tmp_path / "Shw" / "Shw S02E03.mkv"
    pick = {"show": "tt7654321", "called": folders.called(str(video), str(tmp_path)), "title": "The Show", "year": 1999}
    got = folders._identify(video, str(tmp_path), {str(video.parent): pick})
    assert (got["key"], got["title"], got["year"]) == ("tv/tt7654321/s02e03", "The Show", 1999)


# ---- finding a library's folder ----

def test_hidden_folders_are_not_a_library(tmp_path):
    for folder in ("@eaDir", ".Trash", "#recycle", "tv"):
        (tmp_path / folder / "Show").mkdir(parents=True)
        (tmp_path / folder / "Show" / "a.mkv").write_bytes(b"x")
    assert find_mapping("/data/tvshows", ["/data/tvshows/Show/a.mkv"], [str(tmp_path)]) == str(tmp_path / "tv")


# ---- backups ----

def test_what_a_restore_replaced_can_be_put_back(home):
    """before-restore.zip is the way back when it was the wrong backup."""
    store = home.svc.store
    old = backup.make(store)
    store.update_settings(plex_token="LATER", notes_level="light")
    store.save_track("movies/tt0000099", {"title": "Later", "notes": []})
    track = store.load_track("movies/tt0000099")
    files = backup.read(old)
    backup.restore(store, files, backup.merged_settings(store.settings, json.loads(files["settings.json"]), False, lambda p: True))
    assert store.load_track("movies/tt0000099") is None and store.settings.notes_level != "light"
    files = backup.read((store.root / "before-restore.zip").read_bytes())
    backup.restore(store, files, backup.merged_settings(store.settings, json.loads(files["settings.json"]), True, lambda p: True))
    assert store.load_track("movies/tt0000099") == track
    assert (store.settings.notes_level, store.settings.plex_token) == ("light", "LATER")


@pytest.mark.parametrize("name", ["edited-files/../settings.json", "edited-files/./a.srt", "tracks/movies/../../a.json",
                                  "/etc/passwd", "sidecars/x", "settings.json/x", "tracks/movies/tt1.txt"])
def test_a_backup_writes_nowhere_else(name):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("factrack-backup.json", json.dumps({"format": backup.FORMAT}))
        z.writestr("settings.json", "{}")
        z.writestr(name, "{}")
    with pytest.raises(backup.BadBackup):
        backup.read(out.getvalue())


# ---- notifications ----

@pytest.mark.parametrize("url, kind", [
    ("https://discord.com/api/webhooks/1/x", "discord"), ("https://ptb.discord.com/api/webhooks/1/x", "discord"),
    ("https://discordapp.com/api/webhooks/1/x", "discord"), ("https://discord.com/channels/1", "json"),
    ("https://notdiscord.com/api/webhooks/1/x", "json"), ("https://discord.com.example/api/webhooks/1/x", "json"),
    ("https://ntfy.sh/films", "ntfy"), ("http://192.168.1.5/hook", "json"),
    ("https://hooks.slack.com/services/T/B/x", "slack"), ("http://nas:8080/message?token=x", "gotify"),
    ("http://nas:8080/message", "json"), ("http://nas:8000/notify/films", "apprise"), ("http://ha:8123/api/webhook/x", "json")])
def test_what_an_address_is_for(url, kind):
    assert notify.kind_of(url) == kind


@pytest.mark.parametrize("answer, again", [(429, True), (500, True), (400, False), (404, False), (302, False)])
def test_a_refused_message_is_sent_again_only_when_that_can_help(tmp_path, answer, again):
    store, sent = Store(tmp_path), []
    store.update_settings(notify_url="https://example.org/hook")
    n = notify.Notifier(store, lambda: True, httpx.MockTransport(lambda r: sent.append(r) or httpx.Response(answer)), clock=lambda: 0.0)
    n._wake = lambda: None
    n._send("facts", "Facts are ready", "Film", ["Film"])
    assert len(sent) == 1 and bool(n._unsent) is again


def test_the_queue_must_be_quiet_before_a_message_goes(tmp_path):
    store, sent, clock, idle = Store(tmp_path), [], [1000.0], [True]
    store.update_settings(notify_url="https://example.org/hook")
    n = notify.Notifier(store, lambda: idle[0], httpx.MockTransport(lambda r: sent.append(json.loads(r.content)) or httpx.Response(200)),
                        clock=lambda: clock[0])
    n._wake = lambda: None
    n.title("One", "new", "ready")
    n.tick()
    assert not sent  # another may finish in a moment
    clock[0] += notify.QUIET_S
    idle[0] = False
    n.tick()
    assert not sent  # still at work
    clock[0] = 1000 + notify.WAIT_S
    n.tick()
    assert [m["titles"] for m in sent] == [["One"]]  # not for ever


# ---- what runs by itself ----

def test_every_minute_looks_after_all_that_waits(home, monkeypatch):
    """One line lost here, and titles wait until the night without anything failing."""
    class Enough(BaseException):
        pass

    def pause(seconds):
        assert seconds <= 60
        raise Enough
    ran = []
    for name in ("owed_facts", "answered_again", "community_watch"):
        monkeypatch.setattr(appmod, name, lambda *a, name=name, **k: ran.append(name))
    for name in ("after_viewing", "tell_apps"):
        monkeypatch.setattr(home.svc, name, lambda *a, name=name: ran.append(name))
    monkeypatch.setattr(appmod.time, "sleep", pause)
    with pytest.raises(Enough):
        appmod._community_watcher(home.svc.store, home.svc)
    assert set(ran) == {"owed_facts", "answered_again", "community_watch", "after_viewing", "tell_apps"}


def test_a_closed_folder_anywhere_in_the_library_is_said_in_setup(home, monkeypatch):
    from factrack import service as servicemod
    assert home.svc.write_trouble() is None
    shut = home.svc.local_videos(home.svc.items[_key(home, 2)])[0].parent
    monkeypatch.setattr(servicemod, "cannot_write",
                        lambda folder, sure=False: OSError(errno.EROFS, "Read-only file system", str(folder)) if folder == shut else None)
    assert "ead-only" in home.svc.write_trouble()


def test_another_copy_with_only_pictures_has_them_read(home, monkeypatch):
    """A 4K rip beside the 1080p one: its own picture subtitles time its facts, once somebody has read them."""
    video = home.film(1)
    other = video.with_name(video.stem + " - 2160p.mkv")
    other.write_bytes(b"another video")
    read = []
    monkeypatch.setattr(home.svc, "read_pictures", lambda v, key, progress=None: read.append(v) or False)
    home.svc.scan()
    home.idle()
    key = next(k for k, i in home.svc.items.items() if str(video) in i.files)
    home.svc.process(key, trigger="community")
    assert set(read) == {other}


def test_a_start_goes_on_with_all_that_was_waiting(home, monkeypatch):
    ran = []
    for name in ("look_again", "owed_facts", "arrived_while_off"):
        # (a server another test left running looks around too)
        monkeypatch.setattr(appmod, name, lambda *a, name=name, **k: ran.append(name) if home.svc.store in a else None)
    monkeypatch.setattr(home.svc, "finish_lost", lambda: ran.append("finish_lost"))
    monkeypatch.setattr(appmod.time, "sleep", lambda s: None)
    started = []
    real = appmod.threading.Thread

    def thread(target=None, **k):  # (the server's own are only noted, not started)
        if getattr(target, "__module__", "") != appmod.__name__:
            return real(target=target, **k)
        started.append(target)
        return real(target=lambda: None)
    monkeypatch.setattr(appmod.threading, "Thread", thread)
    with TestClient(appmod.create_app(home.svc.store, home.svc)):
        pass
    library, = (t for t in started if t.__name__ == "startup_library")
    library()
    assert ran == ["look_again", "owed_facts", "finish_lost", "arrived_while_off"]


def test_only_a_backup_may_be_big(home):
    big = b" " * (appmod.MAX_BODY_BYTES + 1)
    assert home.c.post("/api/ui/settings", content=big).status_code == 413
    assert home.c.post("/api/ui/restore-backup", content=big).status_code == 400  # looked at, and no backup
    r = home.c.post("/api/v1/tracks/movies/tt0000001/fit", content=b" " * (appmod.MAX_DIALOGUE_BYTES + 1))
    assert r.status_code == 413 and f"{appmod.MAX_DIALOGUE_BYTES // 1_000_000} MB" in r.json()["detail"]


def test_a_setting_nobody_knows_changes_nothing(home):
    was = home.store.settings.sub_codes_past
    r = home.c.post("/api/ui/settings", json={"no_such_setting": True, "sub_codes_past": ["xx"], "sub_names_used": True,
                                              "notes_level": "light"})
    s = home.store.settings
    assert r.status_code == 200 and s.notes_level == "light"
    assert s.sub_codes_past == was and not s.sub_names_used and not hasattr(s, "no_such_setting")


def test_the_library_watch_tells_when_the_media_server_fails(home, monkeypatch):
    class Enough(BaseException):
        pass

    def pause(seconds):
        raise Enough
    told = []
    monkeypatch.setattr(home.svc.notifier, "sources", told.append)
    home.svc.scan_errors = {"plex": "Plex isn't answering."}
    with pytest.raises(Enough):
        appmod._library_watcher(home.svc.store, home.svc, sleep=pause)
    assert told == [{"plex": "Plex isn't answering."}]


def test_a_title_that_shows_facts_again_after_none_is_no_news(tmp_path):
    """Hiding all facts and showing them again is the owner's own doing. A title's first facts are news."""
    store = Store(tmp_path)
    store.update_settings(notify_url="https://ntfy.sh/films", notify_facts=True)
    n = notify.Notifier(store, lambda: False)
    n.title("Film 1", "empty", "ready")
    assert not any(n._waiting.values())
    n.title("Film 2", "missing", "ready")
    assert [label for label, _ in n._waiting["facts"]] == ["Film 2"]


def test_a_long_job_leaves_no_titles_to_look_at_every_ten_minutes(home):
    """After "Get facts for every title", the titles without subtitles can be the whole library."""
    key = _key(home, 1)
    home.film(1).with_name("Film 1.en.srt").unlink()
    home.svc.scan()
    later = lambda: time.time() + 3600
    for by, looked_at in (("bulk", False), ("nightly", False), ("new", True)):
        home.svc.store.set_state(key, status="no-subs", queued_by=by, started=time.time(), nosubs_stamp=None)
        assert (appmod.look_again(home.svc.store, home.svc, {}, now=later) == [key]) is looked_at, by
    home.idle()


def test_a_title_that_stopped_changing_is_left_alone(home):
    key = _key(home, 1)
    for f in home.film(1).parent.iterdir():
        os.utime(f, (1e9, 1e9))
    home.svc.enqueue(key, "community")
    home.idle()
    home.svc.store.set_state(key, changing=True)
    assert appmod.look_again(home.svc.store, home.svc, {}) == []
    assert not home.svc.store.get_state(key).get("changing")


def test_the_community_can_help_where_the_ai_found_nothing_to_read(home):
    key = _key(home, 1)
    home.svc.store.set_state(key, status="no-sources")
    assert key in appmod.run_scheduled(home.svc.store, home.svc)
    home.idle()
    assert home.state(1)["status"] == "ready"


def test_the_ai_writes_for_new_titles_only_when_told_to(home, monkeypatch):
    """The nightly check may settle an unlisted title without opening its video only when no AI would write for it."""
    monkeypatch.setattr(home.svc, "_nothing_known", lambda track: True)
    item = home.svc.items[_key(home, 1)]
    home.svc.store.set_state(item.rating_key, status="new")
    settings = home.svc.store.settings
    for provider, when, settled in (("ollama", "new", False), ("ollama", "ask", True), ("none", "new", True)):
        settings.ai_provider, settings.ai_when = provider, when
        assert home.svc.scheduled_index_miss(item) is settled, (provider, when)


def test_a_quiet_library_is_not_read_again(home, monkeypatch):
    """Every ten minutes, all day: with nothing new, one small question to the media server is all it takes."""
    monkeypatch.setattr(home.svc, "library_print", lambda: "same as before")
    monkeypatch.setattr(home.svc, "unread_titles", lambda since: set())
    scans = []
    monkeypatch.setattr(home.svc, "scan", lambda *a, **k: scans.append(1))
    home.svc.store.set_state(_key(home, 1), skipped_at=time.time())  # (had no match a minute ago, and has one now)
    last = {}
    for _ in range(3):
        assert appmod.library_watch(home.svc.store, home.svc, last) == []
    assert not scans


def test_a_disk_that_fails_is_not_a_film_without_subtitles(home, monkeypatch, tmp_path):
    """"No subtitles" is looked at again only once a file changes; "couldn't be read" is tried again."""
    film = home.film(1)
    monkeypatch.setattr(media, "_unprobed", set())
    monkeypatch.setattr(media, "_probe", lambda v: media._unprobed.add(str(v)) or {})
    media._embedded_for_copy.cache_clear()
    film.with_name("Film 1.en.srt").unlink()
    with pytest.raises(media.UnreadSubtitles):
        media.find_dialogue(film, tmp_path)
    # the subtitle file can't be read, and the video, which can, has none inside
    film.with_name("Film 1.en.srt").write_text("1\n00:00:01,000 --> 00:00:03,000\nHello there.\n")
    monkeypatch.setattr(media, "_probe", lambda v: {"streams": [], "format": {}})
    media._embedded_for_copy.cache_clear()
    media._unprobed.clear()
    real = srt.read_srt

    def read(path, *a, **k):
        if path.name == "Film 1.en.srt":
            raise OSError(errno.EIO, "Input/output error")
        return real(path, *a, **k)
    monkeypatch.setattr(srt, "read_srt", read)
    with pytest.raises(media.UnreadSubtitles, match="Film 1.en.srt"):
        media.find_dialogue(film, tmp_path)


@pytest.mark.parametrize("choice, why", [
    ({"notes_lang": "fr"}, "None of them are in the fact language in Settings (fr)"),
    ({"notes_spoilers": False}, "They all give something away, and Show spoilers is off"),
    ({"notes_categories": ["goofs"]}, "None of them are of the kinds chosen in Settings"),
])
def test_a_title_showing_none_of_its_facts_says_which_choice_leaves_them_out(home, choice, why):
    """"Showing 0 of 1 facts" alone left someone with French chosen looking for what was broken."""
    home.repo.bundles["movies/tt0000001"]["notes"][0].update(category="production", spoiler=True)
    home.svc.forget_community(None)
    home.set(notes_spoilers=True)
    home.day()
    assert home.state(1)["status"] == "ready" and "None" not in home.state(1)["message"]
    home.set(**choice)  # (the files are rewritten where they stand)
    assert home.state(1)["status"] == "empty" and why in home.state(1)["message"]
    key = next(k for k, it in home.svc.items.items() if it.title.startswith("Film 1"))
    assert why in home.svc.send(key)["message"]
    home.set(notes_lang="en", notes_spoilers=True, notes_categories=[])
    assert home.state(1)["message"].startswith("Showing 1 of 1") and "Settings" not in home.state(1)["message"]
