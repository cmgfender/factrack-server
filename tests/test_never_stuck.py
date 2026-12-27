"""Titles that were passed by for good, or until the next night, get looked at again. No network."""

import pytest
from fastapi.testclient import TestClient

from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import DIDNT_LOOK, CommunityDown, Service
from factrack.web import app as web_module
from factrack.web.app import community_watch, create_app, library_watch, look_again, run_scheduled


@pytest.fixture
def make(tmp_path, monkeypatch):
    def build(**settings):
        store = Store(tmp_path / "config")
        store.update_settings(**{"setup_complete": True, **settings})
        service = Service(store)
        queued = []

        def enqueue(key, trigger="manual", from_ms=None):
            queued.append((key, trigger))
            store.set_state(key, queued_by=trigger)
        monkeypatch.setattr(service, "enqueue", enqueue)
        service._ensure_worker = lambda: None
        return store, service, queued
    return build


def movie(key, video=None):
    return PlexItem(key, f"Film {key}", 2020, "movie", [str(video or f"/media/{key}.mkv")], imdb=f"tt000000{key}")


# ---- the AI found nothing to read, then the community wrote facts ----

def no_sources(make, monkeypatch, listed):
    store, service, queued = make(community_enabled=True)
    service.items = {"1": movie("1"), "2": movie("2")}
    for key in service.items:
        store.set_state(key, status="no-sources", message="No Wikipedia article found")
    monkeypatch.setattr(service, "may_have_community_notes", lambda k: k in listed)
    monkeypatch.setattr(service, "scan", lambda: 2)
    return store, service, queued


def test_community_facts_reach_a_title_the_ai_found_nothing_for(make, monkeypatch):
    store, service, queued = no_sources(make, monkeypatch, {"movies/tt0000001"})
    prints = {}
    monkeypatch.setattr(service, "community_sources", lambda: [("c", "http://c")])
    monkeypatch.setattr(service, "index_paths", lambda url: set(prints))
    service._index_prints["http://c"] = prints
    seen = {}
    community_watch(store, service, seen)
    service._index_prints["http://c"] = {"movies/tt0000001": "x"}
    assert community_watch(store, service, seen) == ["1"] and queued == [("1", "community")]


def test_the_scheduled_check_and_get_facts_for_every_title_find_them_too(make, monkeypatch):
    store, service, queued = no_sources(make, monkeypatch, {"movies/tt0000001"})
    assert run_scheduled(store, service) == ["1"] and queued == [("1", "community")]  # the other isn't asked about nightly
    queued.clear()
    web = TestClient(create_app(store, service))
    assert web.post("/api/ui/run-missing").json()["queued"] == 1 and [k for k, _ in queued] == ["1"]


# ---- a new title someone else saw first ----

def test_a_new_title_the_library_page_read_first_is_still_new(make, monkeypatch):
    store, service, queued = make(plex_url="http://plex", plex_token="t", libraries=["1"])
    library, prints = {"1": movie("1")}, ["a"]
    monkeypatch.setattr(service, "library_print", lambda: tuple(prints))
    monkeypatch.setattr(service, "scan", lambda: service._apply_scan(["plex"], [], dict(library), {}))
    service.scan()
    last = {}
    library_watch(store, service, last)
    library |= {"2": movie("2"), "3": movie("3")}
    prints[0] = "b"
    service.scan()  # someone pressed Refresh, and a webhook brought one of them
    store.set_state("3", status="missing")
    assert library_watch(store, service, last) == ["2"]
    prints[0] = "c"
    assert library_watch(store, service, last) == []


def test_choosing_another_library_is_not_a_library_of_new_titles(make, monkeypatch):
    store, service, queued = make(plex_url="http://plex", plex_token="t", libraries=["1"])
    library, prints = {"1": movie("1")}, ["a"]
    monkeypatch.setattr(service, "library_print", lambda: tuple(prints))
    monkeypatch.setattr(service, "scan", lambda: service._apply_scan(["plex"], [], dict(library), {}))
    service.scan()
    last = {}
    library_watch(store, service, last)
    store.update_settings(libraries=["1", "2"])
    library["2"], prints[0] = movie("2"), "b"
    service.scan()
    assert library_watch(store, service, last) == [] and queued == []


# ---- files that come after the film ----

def test_subtitles_that_arrive_later_are_noticed_the_same_evening(make, tmp_path, monkeypatch):
    store, service, queued = make(media_folders=[str(tmp_path)])
    video = tmp_path / "Film" / "Film.mkv"
    video.parent.mkdir()
    video.write_bytes(b"x" * 100)
    item = PlexItem("file-1", "Film", 2020, "movie", [str(video)], imdb="tt0000001", source="files")
    service.items = {"file-1": item}
    monkeypatch.setattr(service, "index_paths", lambda url: {item.track_key})  # the community has facts for it
    clock = [1_000_000.0]
    store.set_state("file-1", status="no-subs", queued_by="new", started=clock[0], nosubs_stamp=service._no_subs_stamp(item))
    seen, looks = {}, []
    same = service.scheduled_no_subs_same
    monkeypatch.setattr(service, "scheduled_no_subs_same", lambda k, i: looks.append(clock[0]) or same(k, i))
    look = lambda: look_again(store, service, seen, now=lambda: clock[0])  # noqa: E731
    for _ in range(12 * 6):
        assert look() == []
        clock[0] += 600
    assert [round((t - 1_000_000) / 60) for t in looks] == [10, 30, 70, 150, 310, 630]  # further apart each time
    look()
    assert not seen  # and then the scheduled check's turn
    store.set_state("file-1", started=clock[0])
    video.with_suffix(".en.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n")
    clock[0] += 600
    assert look() == ["file-1"] and queued == [("file-1", "new")]


@pytest.mark.parametrize("by", ["bulk", "bulk-community", "nightly", "community"])
def test_a_whole_library_without_subtitles_is_left_to_the_scheduled_check(make, by):
    store, service, queued = make()
    service.items = {"1": movie("1")}
    store.set_state("1", status="no-subs", queued_by=by, started=1.0)
    seen = {}
    assert look_again(store, service, seen, now=lambda: 5000.0) == [] and not seen


def test_a_share_mounted_after_the_start_is_noticed(make, tmp_path):
    store, service, queued = make()
    video = tmp_path / "Film.mkv"
    service.items = {"1": movie("1", video)}
    service.process("1", trigger="bulk")
    store.set_state("1", queued_by="bulk")
    assert store.get_state("1")["status"] == "error"
    assert look_again(store, service, {}) == []
    video.write_bytes(b"x")
    assert look_again(store, service, {}) == ["1"] and queued == [("1", "bulk")]


def test_a_link_to_a_folder_that_is_not_there_yet(make, tmp_path):
    """The message sent people to the folder mappings, which were right."""
    store, service, queued = make()
    video, real = tmp_path / "library" / "Film.mkv", tmp_path / "remote" / "f.mkv"
    video.parent.mkdir()
    video.symlink_to("../remote/f.mkv")
    service.items = {"1": movie("1", video)}
    service.process("1", trigger="new")
    said = store.get_state("1")
    assert said["status"] == "error" and str(real) in said["message"] and "mapping" not in said["message"]
    assert look_again(store, service, {}) == []
    real.parent.mkdir()
    real.write_bytes(b"x")
    assert look_again(store, service, {}) == ["1"]


# ---- Fix match for a whole show ----

@pytest.fixture
def office(make, tmp_path):
    root = tmp_path / "media"
    for name in ("The Office/Season 01/The Office - S01E01.mkv", "The Office/Season 01/The Office - S01E02-E03.mkv",
                 "The Office/Season 02/The Office - S02E01.mkv", "The Office/Extras Show - S01E01.mkv",
                 "Other Show/Other Show - S01E01.mkv", "Loose Show - S01E01.mkv"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(name.encode() * 20)
    store, service, queued = make(media_folders=[str(root)], community_enabled=False)
    service._queue_lookups = lambda todo: None
    service.scan()
    return store, service, queued, root, TestClient(create_app(store, service))


def keys(service):
    return sorted(it.track_key for it in service.items.values() if it.track_key)


def key_of(service, part):
    return next(k for k, it in service.items.items() if part in it.files[0] and "-e" not in k[6:])


def test_fix_match_once_for_a_whole_show(office):
    store, service, queued, root, web = office
    key = key_of(service, "The Office - S01E01")
    assert web.get(f"/api/ui/items/{key}").json()["fix_show"] == {"folder": "The Office", "others": 2, "picked": False}
    got = web.post(f"/api/ui/items/{key}/match", json={"imdb": "tt0386676", "title": "The Office", "year": 2005, "show": True})
    assert got.status_code == 200 and got.json()["track_key"] == "tv/tt0386676/s01e01"
    whole = [f"tv/tt0386676/s{s:02}e{e:02}" for s, e in ((1, 1), (1, 2), (1, 3), (2, 1))]
    assert keys(service) == whole and sorted(service.items[k].track_key for k, _ in queued) == whole
    assert {t for _, t in queued} == {"new"}
    (root / "The Office/Season 02/The Office - S02E02.mkv").write_bytes(b"later")
    service.scan()
    assert keys(service) == whole + ["tv/tt0386676/s02e02"]
    (root / "The Office").rename(root / "The Office (US)")  # the pick goes with the folder
    service.scan()
    assert keys(service) == whole + ["tv/tt0386676/s02e02"]
    key = key_of(service, "S02E02")
    assert web.post(f"/api/ui/items/{key}/match", json={"clear": True, "show": True}).status_code == 200
    assert keys(service) == ["tv/tt0386676/s01e01"]  # the one picked by itself keeps its own pick


def test_fix_match_for_one_episode_leaves_the_others(office):
    store, service, queued, root, web = office
    key = key_of(service, "The Office - S02E01")
    web.post(f"/api/ui/items/{key}/match", json={"imdb": "tt0386676", "season": 2, "episode": 1})
    assert keys(service) == ["tv/tt0386676/s02e01"] and queued == [(key, "new")]
    loose = key_of(service, "Loose Show")
    assert web.get(f"/api/ui/items/{loose}").json()["fix_show"] is None  # its folder holds other shows too
    web.post(f"/api/ui/items/{loose}/match", json={"imdb": "tt0000009", "show": True})
    assert keys(service) == ["tv/tt0000009/s01e01", "tv/tt0386676/s02e01"]


def test_fix_match_for_a_show_takes_away_the_other_shows_facts(office):
    """Every episode's file held facts about the wrong show. They are gone at once, also when nobody has any for the right one."""
    store, service, queued, root, web = office
    key, other = key_of(service, "The Office - S01E01"), key_of(service, "The Office - S02E01")
    web.post(f"/api/ui/items/{key}/match", json={"imdb": "tt0000001", "show": True})
    video = root / "The Office/Season 02/The Office - S02E01.mkv"
    facts, _ = service.write_sidecar(video, {"format": "factrack/0.2", "notes": []}, [], rating_key=other)
    store.set_state(other, status="ready", notes=3)
    assert facts.is_file()
    web.post(f"/api/ui/items/{key}/match", json={"imdb": "tt0386676", "show": True})
    assert not facts.exists()
    assert store.get_state(other)["status"] == "new" and store.get_state(other)["notes"] == 0


def test_taking_back_a_match_the_show_never_had(office):
    store, service, queued, root, web = office
    key = key_of(service, "The Office - S02E01")
    web.post(f"/api/ui/items/{key}/match", json={"imdb": "tt0386676", "season": 2, "episode": 1})
    for _ in range(2):  # and once more, with nothing left to take back
        assert web.post(f"/api/ui/items/{key}/match", json={"clear": True, "show": True}).status_code == 200
        assert keys(service) == [] and store.settings.file_matches == {}


def test_fix_match_on_the_second_episode_of_a_file(office):
    store, service, queued, root, web = office
    first = key_of(service, "S01E02-E03")
    web.post(f"/api/ui/items/{first}-e3/match", json={"imdb": "tt0386676", "season": 1, "episode": 3})
    assert keys(service) == ["tv/tt0386676/s01e02", "tv/tt0386676/s01e03"]
    assert {k for k, _ in queued} == {first, f"{first}-e3"}


def test_the_checks_run_with_the_watcher(make, monkeypatch):
    store, service, queued = make()
    ran = []
    monkeypatch.setattr(web_module, "library_watch", lambda *a: ran.append("library"))
    monkeypatch.setattr(web_module, "look_again", lambda *a: ran.append("again"))

    class Stop(Exception):
        pass

    def sleep(_):
        raise Stop
    with pytest.raises(Stop):
        web_module._library_watcher(store, service, sleep=sleep)
    assert ran == ["library", "again"]


# ---- the internet, or the power, goes in the middle of a job ----

def test_titles_the_community_gave_no_answer_for_go_on_once_it_answers(make, monkeypatch):
    store, service, queued = make()
    service.items = {k: movie(k) for k in "123"}
    store.set_state("1", status="missing", unanswered=True, queued_by="bulk")
    store.set_state("2", status="ready", unanswered=True, queued_by="community")
    store.set_state("3", status="missing", queued_by="bulk")
    asked, up = [], [False]
    monkeypatch.setattr(service, "community_answered", lambda k: asked.append(k) or up[0])
    clock, outage = [0.0], {}
    for _ in range(60):  # an hour without internet: one title asked about, ever less often
        clock[0] += 60
        assert web_module.answered_again(store, service, outage, now=lambda: clock[0]) == []
    assert 5 <= len(asked) <= 9 and not queued
    up[0] = True
    clock[0] += 3600
    assert sorted(web_module.answered_again(store, service, outage, now=lambda: clock[0])) == ["1", "2"]
    assert sorted(queued) == [("1", "bulk"), ("2", "community")]
    assert web_module.answered_again(store, service, outage, now=lambda: clock[0]) == []


def test_both_ways_a_title_goes_unanswered_are_noted(make, monkeypatch, tmp_path):
    store, service, _ = make(community_enabled=True)
    video = tmp_path / "Film.mkv"
    video.touch()
    video.with_name("Film.en.srt").write_text("1\n00:00:05,000 --> 00:00:07,000\nHello there.\n")
    service.items = {"1": movie("1", video)}


    def down(track_key, url):
        raise CommunityDown("no internet")
    monkeypatch.setattr(service, "fetch_community", down)
    monkeypatch.setattr(service, "index_paths", lambda url: None)
    st = service.process("1", trigger="bulk")
    assert st.get("unanswered") is True, st
    store.set_state("1", unanswered=None)
    assert service.check_community("1")["unanswered"] is True


def test_stopped_dead_just_after_a_title_was_written(make, tmp_path):
    store, service, queued = make()
    video, other = tmp_path / "Film.mkv", tmp_path / "Other.mkv"
    service.items = {"1": movie("1", video), "2": movie("2", other)}
    assert service.finish_lost() == []
    note = service._receipt(video.with_name("Film.zxx.srt"))
    note.parent.mkdir(parents=True)
    note.write_text("0" * 64)
    assert service.finish_lost() == ["1"] and queued == [("1", "community")]
    store.set_state("1", status="ready")
    assert service.finish_lost() == []


def test_a_media_app_that_was_away_is_told_once_it_is_back(make):
    store, service, _ = make()
    service.items = {k: movie(k) for k in "123"}
    for k in "12":
        store.set_state(k, status="ready", tell_app=True, message="Showing 3 of 9 facts" + DIDNT_LOOK.format(app="Plex"))
    asked, up = [], [False]
    service.refresh_in_app = lambda item, now=False: asked.append(item.rating_key) or up[0]
    assert service.tell_apps() == 0 and asked == ["1"]
    up[0] = True
    assert service.tell_apps() == 2 and store.get_state("2")["message"] == "Showing 3 of 9 facts"
    assert service.tell_apps() == 0 and asked == ["1", "1", "2"]
