"""Radarr, Sonarr, Seerr, Tautulli and Bazarr all use one address, whatever the media server. No network."""

import json

import pytest
from fastapi.testclient import TestClient

from factrack import arrivals
from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import Service
from factrack.web.app import _library_watcher, create_app, look_for_named

FILM = "/movies/Film (2020)/Film (2020).mkv"
RADARR = {"eventType": "Download", "instanceName": "Radarr", "movie": {"title": "Film", "year": 2020, "imdbId": "tt1234567"},
          "movieFile": {"path": FILM}}


@pytest.mark.parametrize("body, app, look, playing", [
    (json.dumps(RADARR), "Radarr", True, ""),
    ('{"eventType": "Test", "instanceName": "Sonarr"}', "Sonarr", False, ""),
    ('{"notification_type": "MEDIA_AVAILABLE", "media": {"tmdbId": "1"}}', "Seerr", True, ""),
    ('{"notification_type": "MEDIA_PENDING"}', "Seerr", False, ""), ('{"notification_type": "TEST_NOTIFICATION"}', "Seerr", False, ""),
    ('{"action": "play", "rating_key": "123"}', "Tautulli", False, "123"), ('{"action": "play", "rating_key": 123}', "Tautulli", False, "123"),
    ('{"action": "created", "rating_key": "123"}', "Tautulli", True, ""), ('{"action": "play", "rating_key": "../x"}', "Tautulli", False, ""),
    (FILM, "Bazarr", True, ""), ("D:\\Films\\Film (2020)\\Film (2020).mkv\n", "Bazarr", True, ""),
    ("", "", False, ""), ("[]", "", False, ""), ("7", "", False, ""), ("{}", "", False, ""), ("hello", "", False, ""),
    ('{"eventType": ["x"]}', "Radarr/Sonarr", False, ""), ("[" * 100_000, "", False, ""), ("/x\n/y", "", False, ""), ("/" * 5000, "", False, "")])
def test_who_says_what(body, app, look, playing):
    news = arrivals.read(body.encode())
    assert (news.app, news.look, news.playing) == (app, look, playing)
    if app == "Bazarr" or "Download" in body:
        assert set(news.files) == {"film (2020)/film (2020).mkv"}


def test_what_settings_gives_for_tautulli_is_understood():
    sent = arrivals.TAUTULLI.replace("{action}", "play").replace("{rating_key}", "55")
    assert arrivals.read(sent.encode()).playing == "55"
    assert arrivals.read(b"\xff\xfe\x00").app == ""


def test_when_the_library_is_looked_at():
    now = [0.0]
    soon = arrivals.Soon(clock=lambda: now[0])
    soon._turn.wait = lambda s: now.__setitem__(0, now[0] + s)
    assert soon.wait(600) is False and now[0] == 600
    soon.tell({"a/a.mkv"})
    now[0] += 15
    soon.tell({"b/b.mkv"})  # a season pack: the first look isn't put off
    woken = []
    while soon.wait(600):
        woken.append(now[0] - 600)
    assert woken == [20, 105, 315, 915]
    assert soon.names() == {"a/a.mkv", "b/b.mkv"}
    soon.found({"a/a.mkv"})
    now[0] = 600 + 15 + arrivals.NAMES_KEPT_S + 1
    assert soon.names() == set()
    soon.tell({f"{i}/x.mkv" for i in range(arrivals.MAX_NAMES + 9)})
    assert len(soon.names()) == arrivals.MAX_NAMES


@pytest.fixture
def world(tmp_path, monkeypatch):
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, community_enabled=False, plex_url="http://plex", plex_token="t", webhook_key="k",
                          libraries=["1"], ai_when="play")
    service = Service(store)
    service.items = {"5": PlexItem("5", "Film", 2020, "movie", ["/data" + FILM], imdb="tt1234567")}
    queued = []
    monkeypatch.setattr(service, "enqueue", lambda key, trigger="manual": queued.append((key, trigger)))
    monkeypatch.setattr(service, "enqueue_if_current", lambda item, trigger: queued.append((item.rating_key, trigger)) or True)
    web = TestClient(create_app(store, service, background=False))
    return store, service, web, queued


def test_one_address_for_all_and_the_old_one_still_works(world):
    store, service, web, queued = world
    for path in ("apps", "files"):
        assert web.post(f"/api/v1/{path}/webhook?key=nope", json=RADARR).status_code == 403
        assert web.post(f"/api/v1/{path}/webhook?key=k", json=RADARR).json() == {"ok": True}
    assert service.arrivals.names() == {"film (2020)/film (2020).mkv"}
    assert web.post("/api/v1/apps/webhook?key=k", content="hello").json() == {"ok": False}
    web.post("/api/v1/apps/webhook?key=k", json={"action": "play", "rating_key": "5"})
    assert queued == [("5", "play")]  # the first time someone plays it, without a Plex Pass
    web.post("/api/v1/apps/webhook?key=k", json={"action": "play", "rating_key": "6"})
    assert len(queued) == 1
    store.update_settings(auto_new_media=False)
    service.arrivals.found(service.arrivals.names())
    web.post("/api/v1/apps/webhook?key=k", json=RADARR)
    assert not service.arrivals.names()


def test_an_upgraded_film_in_plex_is_fitted_again_once(world, monkeypatch):
    store, service, web, queued = world
    store.set_state("5", status="ready")
    changed = [False]
    monkeypatch.setattr(service, "copy_changed", lambda k, i: changed[0])
    monkeypatch.setattr(service, "file_deleted", lambda k, i: False)
    look_for_named(store, service)
    web.post("/api/v1/apps/webhook?key=k", json=RADARR)
    look_for_named(store, service)
    assert queued == []  # Plex hasn't read the new file yet: looked for again next time
    changed[0] = True
    look_for_named(store, service)
    look_for_named(store, service)
    assert queued == [("5", "community")]


def test_subtitles_from_bazarr_reach_a_film_that_waited_for_them(world, monkeypatch):
    store, service, web, queued = world
    store.set_state("5", status="no-subs")
    same = [True]
    monkeypatch.setattr(service, "scheduled_no_subs_same", lambda k, i: same[0])
    web.post("/api/v1/apps/webhook?key=k", content=FILM)
    look_for_named(store, service)
    assert queued == []
    same[0] = False
    look_for_named(store, service)
    assert queued == [("5", "new")]


def test_extra_looks_send_no_message_about_a_restart(world, monkeypatch):
    store, service, web, _ = world
    from factrack.web import app as web_module
    monkeypatch.setattr(web_module, "library_watch", lambda *a: None)
    told, naps = [], iter([True, True, False])

    def sleep(_):
        try:
            return next(naps)
        except StopIteration:
            raise KeyboardInterrupt
    service.notifier.sources = lambda errors: told.append(1)
    with pytest.raises(KeyboardInterrupt):
        _library_watcher(store, service, sleep=sleep)
    assert len(told) == 2  # the first look and the regular one, not the two in between


def test_settings_shows_the_data_for_tautulli(world):
    page = world[2].get("/settings").text
    assert json.dumps(arrivals.TAUTULLI)[1:-1].replace('\\"', "\\u0022") in page or "rating_key" in page
    assert "/api/v1/apps/webhook" in world[2].get("/openapi.json").text


def test_another_library_forgets_what_was_said_about_the_old_one(world):
    store, service = world[0], world[1]
    service.arrivals.tell({"film (2020)/film (2020).mkv"})
    with service.restoring():
        pass
    assert service.arrivals.names() == set() and not service.arrivals._due
    service.arrivals.tell({"film (2020)/film (2020).mkv"})
    service.change_media("plex", disconnect=True)
    assert service.arrivals.names() == set() and not service.arrivals._due
