"""Things this server does that no other test noticed when they were broken on purpose. No network."""

import os
import time

import httpx
import pytest

from factrack import media
from factrack.srt import read_srt
from factrack.web import app as appmod
from test_leftovers import Home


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

@pytest.mark.parametrize("sign", ["\u24d8 ", ""])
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


@pytest.mark.parametrize("sign", ["\u24d8 ", ""])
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
