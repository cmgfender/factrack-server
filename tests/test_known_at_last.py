"""Titles read before anyone knew which film or episode they are get their facts once it's known. No network."""

import json
import threading

import httpx
import pytest

from factrack import folders, logs
from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import LOOK_UP_LATER, LOOKING_UP, Service
from factrack.web.app import library_watch, look_in_folders, run_scheduled


@pytest.fixture
def make(tmp_path, monkeypatch):
    def build(transport=None, **settings):
        store = Store(tmp_path / "config")
        store.update_settings(**{"setup_complete": True, "community_enabled": False, **settings})
        service = Service(store, http_transport=transport)
        queued = []
        monkeypatch.setattr(service, "enqueue", lambda key, trigger="manual": queued.append((key, trigger)))
        service._ensure_worker = lambda: None
        return store, service, queued
    return build


def video(root, name):
    p = root / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(name.encode() * 50)
    return p


def movie(key="7", imdb=None):
    return PlexItem(key, "New Film", 2020, "movie", ["/media/New Film.mkv"], imdb=imdb)


@pytest.mark.parametrize("settings, trigger", [({}, "new"), ({"auto_new_media": False, "nightly_scan": True}, "nightly"),
                                               ({"auto_new_media": False, "nightly_scan": False}, None)])
def test_skipped_title_is_queued_once_the_media_server_matched_it(make, settings, trigger):
    store, service, queued = make(plex_url="http://plex", plex_token="t", libraries=["1"], **settings)
    service._apply_scan(["plex"], [], {"7": movie()}, {})
    service.process("7", trigger="new")
    assert store.get_state("7")["status"] == "skipped"
    service._apply_scan(["plex"], [], {"7": movie()}, {})  # still nobody knows
    assert queued == [] and store.get_state("7")["status"] == "skipped"
    service._apply_scan(["plex"], [], {"7": movie(imdb="tt1234567")}, {})
    assert queued == ([("7", trigger)] if trigger else [])
    assert store.get_state("7")["status"] == "new"  # and Get facts for every title counts it again


def test_new_title_without_a_match_is_looked_at_again(make, monkeypatch):
    store, service, queued = make(plex_url="http://plex", plex_token="t", libraries=["1"])
    library, scans = {"6": movie("6", "tt0000006")}, []

    def scan():
        scans.append(1)
        return service._apply_scan(["plex"], [], dict(library), {})
    monkeypatch.setattr(service, "scan", scan)
    prints = ["a"]
    monkeypatch.setattr(service, "library_print", lambda: tuple(prints))
    scan()
    last = {}
    library_watch(store, service, last)
    library["7"], prints[0] = movie(), "b"
    assert library_watch(store, service, last) == ["7"]
    service.process("7", trigger="new")
    queued.clear()
    library["7"] = movie(imdb="tt1234567")  # matched, and the server's count of titles is still the same
    library_watch(store, service, last)
    assert queued == [("7", "new")]
    before = len(scans)
    library_watch(store, service, last)  # nothing left to wait for: the library isn't read again
    assert len(scans) == before


def wikidata(answers):
    """Answers the first requests with the given codes, then knows Skyfall."""
    asked = []

    def handle(request):
        asked.append(request.url.params.get("search") or "ids")
        if answers:
            code = answers.pop(0)
            return httpx.Response(code, headers={"retry-after": "90"} if code == 429 else {})
        if request.url.params["action"] == "wbsearchentities":
            return httpx.Response(200, json={"search": [{"id": "Q1", "label": "Skyfall"}]})
        claim = lambda v: [{"mainsnak": {"datavalue": {"value": v}}}]  # noqa: E731
        return httpx.Response(200, json={"entities": {"Q1": {
            "labels": {"en": {"value": "Skyfall"}}, "descriptions": {"en": {"value": "2012 film by Sam Mendes"}},
            "claims": {"P345": claim("tt1074638"), "P577": claim({"time": "+2012-10-23T00:00:00Z"})}}}})
    return httpx.MockTransport(handle), asked


def test_busy_wikidata_is_waited_for_and_the_title_then_gets_its_facts(make, tmp_path):
    transport, asked = wikidata([429, 503])
    store, service, queued = make(transport, media_folders=[str(tmp_path / "media")])
    video(tmp_path / "media", "Skyfall (2012)/Skyfall (2012).mkv")
    pauses, go = [], threading.Event()
    service._lookup_wait = lambda s: (pauses.append(s), go.wait(10))
    service.scan()
    key = next(iter(service.items))
    service.process(key, trigger="new")
    assert store.get_state(key)["status"] == "skipped" and store.get_state(key)["message"] == LOOKING_UP
    go.set()
    service._lookup_thread.join(10)
    assert pauses == [90, 120]  # what it asked for, then ours
    assert service.items[key].track_key == "movies/tt1074638" and queued == [(key, "new")]


def test_wikidata_never_answering_is_said_and_left_for_the_next_check(make, tmp_path):
    transport, asked = wikidata([503] * 50)
    store, service, queued = make(transport, media_folders=[str(tmp_path / "media")])
    for n in range(4):
        video(tmp_path / "media", f"Film {n} (2012)/Film {n} (2012).mkv")
    go = threading.Event()
    service._lookup_wait = lambda s: go.wait(10)
    service.scan()
    key = next(iter(service.items))
    service.process(key, trigger="new")
    go.set()
    service._lookup_thread.join(10)
    assert len(asked) == len(service.LOOKUP_PAUSES_S) + 1  # not once for every title
    assert store.get_state(key)["message"] == LOOK_UP_LATER and not service._lookup_todo


RADARR = {"eventType": "Download", "movie": {"title": "Skyfall", "year": 2012, "tmdbId": 37724, "imdbId": "tt1074638",
                                             "folderPath": "/movies/Skyfall (2012)"},
          "movieFile": {"path": "/movies/Skyfall (2012)/Skyfall.2012.1080p.mkv"}}


def test_radarr_says_which_film_it_is(make, tmp_path):
    transport, asked = wikidata([])
    store, service, queued = make(transport, media_folders=[str(tmp_path / "media")])
    p = video(tmp_path / "media", "Skyfall (2012)/Skyfall.2012.1080p.mkv")
    service._told.update(folders.told(RADARR))
    look_in_folders(store, service, set(folders.told(RADARR)))
    (key, item), = service.items.items()
    assert item.track_key == "movies/tt1074638" and item.extra["by"] == "arr" and queued == [(key, "new")]
    assert asked == [] and store.lookups()[str(p)]["ids"] == {"imdb": "tt1074638", "tmdb": 37724}
    assert not service._told
    service.scan()  # known for good, also after a restart
    assert Service(store, http_transport=transport).scan() == 1 and asked == []
    new = video(tmp_path / "media", "Skyfall (2012)/Skyfall (2012) Bluray-1080p.mkv")
    p.unlink()
    rename = {**RADARR, "eventType": "Rename", "renamedMovieFiles": [{"path": str(new), "previousPath": str(p)}]}
    del rename["movieFile"]
    assert set(folders.told(rename)) == {folders.tail(str(new))}


def test_sonarr_knows_the_show_and_an_anime_s_season(make, tmp_path):
    transport, asked = wikidata([])
    store, service, queued = make(transport, media_folders=[str(tmp_path / "media")])
    root = tmp_path / "media" / "TV" / "Some Anime"
    video(root, "Season 1/Some Anime - S01E01.mkv")
    numbered = video(root, "[Grp] Some Anime - 113.mkv")
    other = video(tmp_path / "media", "TV/Other Show/Other Show - S01E01.mkv")
    service._told.update(folders.told({"series": {"title": "Some Anime", "path": "/tv/Some Anime", "tvdbId": 7, "imdbId": "tt7654321"},
                                       "episodes": [{"seasonNumber": 5, "episodeNumber": 3}],
                                       "episodeFile": {"path": f"/tv/Some Anime/{numbered.name}"}}))
    service._queue_lookups = lambda todo: asked.extend(t["path"] for t in todo)
    service.scan()
    assert sorted(it.track_key or "" for it in service.items.values()) == [
        "", "tv/tt7654321/s01e01", "tv/tt7654321/s05e03"]  # every episode of the show, and nothing else
    assert asked == [str(other)]


def test_an_id_in_the_name_or_your_own_pick_wins_over_radarr(make, tmp_path):
    store, service, queued = make(media_folders=[str(tmp_path / "media")])
    video(tmp_path / "media", "Skyfall (2012) {imdb-tt0000001}/Skyfall.2012.1080p.mkv")
    service._told.update(folders.told({**RADARR, "movieFile": {
        "path": "/movies/Skyfall (2012) {imdb-tt0000001}/Skyfall.2012.1080p.mkv"}}))
    service.scan()
    assert [it.track_key for it in service.items.values()] == ["movies/tt0000001"]


@pytest.mark.parametrize("payload", [
    {}, {"movie": 3, "movieFile": {"path": "/a/b.mkv"}}, {"movieFile": [None, 4, {"path": 5}]}, {"series": [], "episodeFiles": {}},
    {"movie": {"imdbId": "5678", "tmdbId": "1", "title": 4, "year": True}, "movieFile": {"path": "b.mkv"}},
    {"series": {"path": None, "tvdbId": -1}, "episodes": "x", "episodeFile": {"path": "/a/b.mkv"}},
    {"series": {"tvdbId": 3}, "episodes": [{"seasonNumber": [], "episodeNumber": {}}], "episodeFile": {"path": "/a/b.mkv"}}])
def test_odd_webhooks_say_nothing(payload):
    json.dumps(payload)
    assert all("season" not in hit and not {"imdb", "tmdb"} & set(hit["ids"]) for hit in folders.told(payload).values())


def test_a_mistyped_key_stays_out_of_the_log():
    import logging
    f = logs._Redact(lambda: ["the-real-key"])
    r = logging.LogRecord("uvicorn.access", 20, "", 0, '%s - "%s %s HTTP/%s" %d',
                          ("1.2.3.4", "POST", "/api/v1/files/webhook?key=the-real-ke&x=1", "1.1", 403), None)
    assert f.filter(r) and r.args[2] == "/api/v1/files/webhook?key=[hidden]&x=1"


def test_a_folder_name_as_title_says_the_year_once():
    assert PlexItem("1", "Skyfall (2012)", 2012, "movie", []).label == "Skyfall (2012)"
    assert PlexItem("1", "Skyfall", 2012, "movie", []).label == "Skyfall (2012)"
