"""Quality tiers (SPEC 3.8, 10): the server passes a repository's tiers on as published, grades only a repository
that grades nothing, and never gives its own notes a tier."""

import json

import httpx
from fastapi.testclient import TestClient

from factrack import client as fk
from factrack.config import Store
from factrack.service import Service
from factrack.web import app as appmod

LAN = ("192.168.1.20", 50000)
DEFAULT = "https://raw.githubusercontent.com/cmgfender/factrack/dist"
FRIEND = "https://example.org/friend"
KEY = "movies/tt0000001"


def bundle(reviewed=True, n=30, gap_min=4):
    notes = [{"id": f"n{i}", "start_ms": (i * gap_min + 1) * 60_000, "duration_ms": 8000,
              "anchor": {"text": "x", "cue_start_ms": (i * gap_min + 1) * 60_000}, "lang": "en",
              "text": f"Fact word{i}a word{i}b word{i}c word{i}d.", "origin": "ai", "reviewed": reviewed,
              "sources": [{"name": "W", "url": "https://en.wikipedia.org/w/index.php?oldid=1",
                           "quote": f"Fact word{i}a word{i}b word{i}c word{i}d, says the source."}]} for i in range(n)]
    return {"format": "factrack-bundle/0.2", "title": "T", "ids": {"imdb": "tt0000001"}, "license": "CC-BY-SA-4.0",
            "reference": {"runtime_ms": 7_200_000}, "official": [x["id"] for x in notes if reviewed], "notes": notes}


PUBLISHED = {"en": {"tier": "platinum", "next": []}}  # what the default repository says, votes and all


def transport(seen):
    def handle(req: httpx.Request):
        url = str(req.url)
        seen.append(url)
        if url == f"{DEFAULT}/index.json":
            return httpx.Response(200, json={"format": "factrack-index/0.2", "titles": [
                {"path": KEY, "title": "T", "quality": {"en": "platinum"}}]})
        if url == f"{DEFAULT}/{KEY}/quality.json":
            return httpx.Response(200, json=PUBLISHED)
        if url == f"{FRIEND}/index.json":  # an older repository: no tiers at all
            return httpx.Response(200, json={"format": "factrack-index/0.2", "titles": [{"path": KEY, "title": "T"}]})
        if url == f"{FRIEND}/{KEY}/bundle.json":
            return httpx.Response(200, json=bundle())
        if url.startswith(DEFAULT) and url.endswith("/bundle.json"):
            return httpx.Response(200, json=bundle())
        return httpx.Response(404)
    return httpx.MockTransport(handle)


def app(tmp_path, seen):
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, community_extra=[{"name": "Friend", "url": FRIEND, "enabled": True}])
    svc = Service(store, http_transport=transport(seen))
    return store, svc, TestClient(appmod.create_app(store, svc, background=False), client=LAN)


def test_published_tiers_pass_through_and_ungraded_repositories_are_graded(tmp_path):
    seen = []
    _, svc, c = app(tmp_path, seen)
    r = c.get(f"/api/v1/tracks/{KEY}/quality")
    assert r.status_code == 200
    repos = r.json()["repositories"]
    assert [x["url"] for x in repos] == [DEFAULT, FRIEND]
    # The default repository's own word, never re-graded here (it has votes this server can't see).
    assert repos[0]["quality"] == PUBLISHED
    assert f"{DEFAULT}/{KEY}/bundle.json" not in seen
    # The friend publishes no tiers: graded here with the library's rule, from its bundle.
    assert repos[1]["quality"] == {"en": fk.quality(bundle(), "en")}
    assert repos[1]["quality"]["en"]["tier"] == "gold"
    # Asked again: everything comes from the cache.
    n = len(seen)
    c.get(f"/api/v1/tracks/{KEY}/quality")
    assert len(seen) == n


def test_discovery_and_tracks_list_carry_tiers(tmp_path):
    store, svc, c = app(tmp_path, [])
    assert c.get("/.well-known/factrack").json()["quality"] is True
    store.save_track(KEY, bundle(reviewed=False))  # this server's own notes: they never get a tier of their own
    tracks = c.get("/api/v1/tracks?source=server").json()["tracks"]
    assert tracks[0]["id"] == KEY and tracks[0]["quality"] == {"en": "platinum"}  # the community's, by name


def test_a_title_no_repository_has(tmp_path):
    _, _, c = app(tmp_path, [])
    assert c.get("/api/v1/tracks/movies/tt9999999/quality").status_code == 404
    assert c.get("/api/v1/tracks/../../etc/quality").status_code in (400, 404)


def test_a_hostile_quality_file_is_tamed(tmp_path):
    seen = []
    global PUBLISHED
    old, PUBLISHED = PUBLISHED, {"en": {"tier": "<script>", "next": []}, "x": "not an object"}
    try:
        _, _, c = app(tmp_path, seen)
        repos = c.get(f"/api/v1/tracks/{KEY}/quality").json()["repositories"]
        assert all(x["url"] != DEFAULT for x in repos)  # nothing usable from it: not listed
    finally:
        PUBLISHED = old


def test_a_repository_outage_keeps_the_published_tier(tmp_path):
    """quality.json answering 503 (a GitHub outage) falls back to the index's tier, and the repository rests."""
    seen = []
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True)
    inner = transport(seen)

    def handle(req: httpx.Request):
        if str(req.url).endswith("/quality.json"):
            seen.append(str(req.url))
            return httpx.Response(503)
        return inner.handle_request(req)
    svc = Service(store, http_transport=httpx.MockTransport(handle))
    c = TestClient(appmod.create_app(store, svc, background=False), client=LAN)
    r = c.get(f"/api/v1/tracks/{KEY}/quality")
    assert r.status_code == 200, r.text
    mine = next(x for x in r.json()["repositories"] if x["url"] == DEFAULT)
    assert mine["quality"]["en"]["tier"] == "platinum"
    assert svc._repo_resting(DEFAULT)
