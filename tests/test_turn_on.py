"""Turn on facts: picks Factrack's own subtitle track in Plex, only when asked. No network."""

import httpx
import pytest
from fastapi.testclient import TestClient

from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import Service
from factrack.web.app import create_app


def stream(i, lang, key=True):
    return {"id": i, "streamType": 3, "codec": "srt", "languageCode": lang, **({"key": f"/library/streams/{i}"} if key else {})}


@pytest.fixture
def world(tmp_path):
    plex = {"streams": {}, "puts": [], "status": 200}

    def answer(request):
        path = request.url.path
        if request.method == "PUT":
            plex["puts"].append((path, request.url.params.get("subtitleStreamID")))
            return httpx.Response(plex["status"])
        key = path.rsplit("/", 1)[-1]
        return httpx.Response(200, json={"MediaContainer": {"Metadata": [
            {"ratingKey": key, "Media": [{"Part": [{"id": 10 * int(key), "file": "/m/a.mkv",
                                                    "Stream": plex["streams"].get(key, [])}]}]}]}})
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, community_enabled=False, plex_url="http://plex:32400", plex_token="t")
    service = Service(store, plex_transport=httpx.MockTransport(answer))
    service.items = {"1": PlexItem("1", "Film", 2020, "movie", ["/m/a.mkv"], imdb="tt1")}
    for n in (2, 3, 4):
        service.items[str(n)] = PlexItem(str(n), f"E{n}", 2020, "episode", ["/m/e.mkv"], show_title="Show", show_imdb="tt9",
                                         season=1, episode=n)
        store.set_state(str(n), status="ready" if n < 4 else "missing")
    service.scan = lambda: 0
    service._ensure_worker = lambda: None
    return store, plex, TestClient(create_app(store, service))


def test_picks_our_track_and_never_another(world):
    store, plex, web = world
    plex["streams"]["1"] = [stream(5, "eng", key=False), stream(6, "eng"), stream(7, "zxx"), stream(8, "mis")]
    assert web.post("/api/ui/items/1/turn-on").json() == {"done": 1, "waiting": 0}
    assert plex["puts"] == [("/library/parts/10", "7")]
    store.update_settings(sub_combined=True)
    web.post("/api/ui/items/1/turn-on?track=dialogue")
    web.post("/api/ui/items/1/turn-on?track=off")
    assert [p[1] for p in plex["puts"]] == ["7", "8", "0"]


def test_a_file_plex_has_not_seen_yet(world):
    _, plex, web = world
    plex["streams"]["1"] = [stream(6, "eng")]
    assert web.post("/api/ui/items/1/turn-on").json() == {"done": 0, "waiting": 1}
    assert plex["puts"] == [("/library/metadata/1/refresh", None)]


def test_whole_show_only_where_facts_are(world):
    _, plex, web = world
    plex["streams"] = {k: [stream(int(k) + 70, "zxx")] for k in "234"}
    assert web.post("/api/ui/items/2/turn-on?show=true").json()["done"] == 2
    assert [p[1] for p in plex["puts"]] == ["72", "73"]


def test_said_plainly_when_it_cannot(world):
    store, plex, web = world
    plex["streams"]["1"] = [stream(7, "zxx")]
    plex["status"] = 401
    r = web.post("/api/ui/items/1/turn-on")
    assert r.status_code == 502 and "Sign in to Plex again" in r.json()["detail"]
    store.update_settings(sub_combined=False)
    assert web.post("/api/ui/items/1/turn-on?track=dialogue").status_code == 400
    store.update_settings(sub_lang="eng")
    assert "marked as English" in web.post("/api/ui/items/1/turn-on").json()["detail"]
    assert web.post("/api/ui/items/99/turn-on").status_code == 404


def test_an_episode_that_left_plex_does_not_stop_the_show(world, monkeypatch):
    from factrack.plex import PlexServer
    _, plex, web = world
    plex["streams"] = {k: [stream(int(k) + 70, "zxx")] for k in "234"}
    real = PlexServer.item

    def item(self, key):
        if key == "2":
            r = httpx.Response(404, request=httpx.Request("GET", "http://plex"))
            r.raise_for_status()
        return real(self, key)
    monkeypatch.setattr(PlexServer, "item", item)
    assert web.post("/api/ui/items/3/turn-on?show=true").json() == {"done": 1, "waiting": 0}


def test_whole_show_from_an_episode_nobody_recognised(world):
    store, plex, web = world
    plex["streams"]["2"] = [stream(72, "zxx")]
    web.app.state.service.items["2"].show_imdb = None
    assert web.post("/api/ui/items/2/turn-on?show=true").json() == {"done": 1, "waiting": 0}
