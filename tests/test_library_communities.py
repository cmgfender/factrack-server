"""Coverage is a catalog lookup, independent of the job queue and local subtitle processing."""
import httpx
from fastapi.testclient import TestClient

from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import Service
from factrack.web.app import create_app


def library(tmp_path):
    requests, entries = [], {"one": [], "two": []}

    def serve(request):
        requests.append(request.url.path)
        assert request.url.path.endswith("/index.json")
        data = entries[request.url.path.split("/")[1]]
        if data is None:
            return httpx.Response(503)
        return httpx.Response(200, json={"format": "factrack-index/0.2", "titles": data})

    store = Store(tmp_path)
    store.update_settings(setup_complete=True, community_repo="First", community_url="https://library.example/one",
                          community_extra=[{"name": "Second", "url": "https://library.example/two"},
                                           {"name": "Off", "url": "https://library.example/off", "enabled": False}])
    service = Service(store, http_transport=httpx.MockTransport(serve))
    service.items = {str(i): PlexItem(str(i), f"Movie {i}", 1994, "movie", [], imdb=f"tt{i}") for i in range(10)}
    service.items["10"] = PlexItem("10", "Episode", 2000, "episode", [], show_imdb="tt99", season=2, episode=3)
    service.items["11"] = PlexItem("11", "No match", None, "movie", [])
    client = TestClient(create_app(store, service, background=False), client=("192.168.1.2", 1234))
    return client, service, entries, requests


def test_can_browse_before_catalogs_and_match_without_a_grade_or_local_track(tmp_path):
    c, s, entries, requests = library(tmp_path)
    entries["one"] = [{"path": "movies/tt1", "notes": 22}, {"path": "movies/tt3", "notes": 0},
                      {"path": "movies/tt100", "notes": 40}]
    entries["two"] = [{"path": "movies/tt1", "notes": 17, "quality": {"en": "silver"}},
                      {"path": "tv/tt99/s02e03"}]
    s.store.set_state("1", status="no-subs")
    s.store.set_state("2", status="ready", notes=5)
    before = s.store.state.copy()
    assert len(c.get("/api/ui/items?include_quality=false").json()["items"]) == 12
    assert not requests
    data = c.get("/api/ui/community-matches?suggest=true").json()
    assert data["sources"] == [{"name": "First", "state": "current"}, {"name": "Second", "state": "current"}]
    assert data["matches"] == {"movies/tt1": [{"source": 0, "notes": 22}, {"source": 1, "notes": 17, "tier": "silver"}],
                               "tv/tt99/s02e03": [{"source": 1}]}
    assert [it["rating_key"] for it in data["suggestions"]] == ["10", "1"]
    assert c.get("/api/ui/community-matches").json()["matches"] == data["matches"]
    assert requests == ["/one/index.json", "/two/index.json"]
    assert before == s.store.state and s.queue.empty()


def test_suggestions_are_limited_ready_first_and_never_duplicate_a_title(tmp_path):
    c, s, entries, requests = library(tmp_path)
    entries["one"] = [{"path": f"movies/tt{i}", "notes": 8} for i in range(10)]
    s.items["12"] = PlexItem("12", "Different cut", 1994, "movie", [], imdb="tt9")
    s.store.set_state("9", status="ready", notes=8)
    data = c.get("/api/ui/community-matches?suggest=true").json()
    assert len(data["matches"]) == 10
    choices = data["suggestions"]
    assert len(choices) == len({item["track_key"] for item in choices}) == 6
    assert choices[0]["rating_key"] == "9"


def test_unavailable_saved_disabled_and_removed_communities(tmp_path):
    c, s, entries, requests = library(tmp_path)
    entries["one"] = [{"path": "movies/tt4", "notes": 30}]
    entries["two"] = None
    path = "/api/ui/community-matches"
    first = c.get(path).json()
    assert [x["state"] for x in first["sources"]] == ["current", "unavailable"]
    assert first["matches"]["movies/tt4"] == [{"source": 0, "notes": 30}]
    entries["one"] = None
    s.INDEX_CACHE_S = 0
    cached = c.get(path).json()
    assert cached["sources"][0]["state"] == "cached" and cached["matches"] == first["matches"]
    s._repo_down_until.clear()
    entries["one"] = []
    assert c.get(path).json()["matches"] == {}
    s.store.update_settings(community_enabled=False, community_extra=[])
    assert c.get(path).json() == {"sources": [], "matches": {}}


def test_no_url_fallback_or_double_counting_and_no_fake_note_counts(tmp_path):
    c, s, entries, requests = library(tmp_path)
    url = "https://library.example/two"
    s.store.update_settings(community_enabled=False, community_extra=[{"name": url, "url": url}, {"url": url + "/"}])
    entries["two"] = [{"path": "movies/tt1", "notes": True}, {"path": "movies/tt2", "notes": "9"}]
    r = c.get("/api/ui/community-matches")
    assert url not in r.text and len(r.json()["sources"]) == 1
    assert r.json()["matches"] == {"movies/tt1": [{"source": 0}], "movies/tt2": [{"source": 0}]}
    assert requests == ["/two/index.json"]
