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


def test_slow_catalog_does_not_hold_up_local_browsing(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    c, service, _, _ = library(tmp_path)
    started, release = Event(), Event()

    def slow(request):
        started.set()
        assert release.wait(10)
        return httpx.Response(200, json={"format": "factrack-index/0.2", "titles": []})

    service.http_transport = httpx.MockTransport(slow)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(c.get, "/api/ui/community-matches")
        assert started.wait(5)
        try:
            local = pool.submit(c.get, "/api/ui/items?include_quality=false")
            assert local.result(timeout=5).json()["matching"] == 12
            assert not pending.done()
        finally:
            release.set()
        assert pending.result(timeout=5).json()["matches"] == {}


def test_community_action_when_listing_disappears_never_calls_provider_or_fill(tmp_path):
    from threading import Event
    from factrack.srt import Cue

    c, s, entries, _ = library(tmp_path)
    entries["one"] = [{"path": "movies/tt1", "notes": 14}]
    assert c.get("/api/ui/community-matches").json()["matches"]["movies/tt1"]
    entries["one"].clear()
    s.INDEX_CACHE_S = 0
    s.store.update_settings(ai_when="new", ai_provider="anthropic")
    s.local_videos = lambda item: [tmp_path / "film.mkv"]
    s.dialogue = lambda *a: ([Cue(1, 1000, 3000, "Dialogue", ["Dialogue"])], "sidecar")
    calls, finished = [], Event()
    s.llm_factory = lambda *a, **kw: calls.append("provider")
    s._maybe_fill = lambda key: calls.append("fill")
    complete = s.queue.task_done

    def done():
        complete()
        finished.set()

    s.queue.task_done = done
    assert c.post("/api/ui/items/1/run?community=true").status_code == 200
    assert finished.wait(6)
    assert not calls and s.store.get_state("1")["status"] == "missing"


def test_library_html_does_not_wait_for_initial_scan(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    c, service, _, _ = library(tmp_path)
    contents, service.items = service.items, {}
    started, release = Event(), Event()

    def scan():
        started.set()
        assert release.wait(8)
        service.items = contents

    monkeypatch.setattr(service, "scan", scan)
    with ThreadPoolExecutor(2) as pool:
        try:
            first = pool.submit(c.get, "/api/ui/items?include_quality=false&compact=true")
            assert started.wait(4)
            html = pool.submit(c.get, "/").result(timeout=3)
            assert html.status_code == 200 and 'id="groups"' in html.text and not first.done()
        finally:
            release.set()
        assert len(first.result(timeout=4).json()["items"]) == len(contents)


def test_library_summary_preserves_row_actions_without_paths_or_player_details(tmp_path):
    c, service, _, requests = library(tmp_path)
    it = service.items["1"]
    it.files = ["/media/PrivateMovie.mkv"]
    it.extra.update(library="Films", versions=[{"path": it.files[0]}])
    service.store.set_state("1", status="ready", notes=7, unchecked=0, files=it.files, message="Ready")
    plain = c.get("/api/ui/items?include_quality=false")
    compact = c.get("/api/ui/items?include_quality=false&compact=true")
    assert plain.status_code == compact.status_code == 200
    assert "PrivateMovie" in plain.text and "PrivateMovie" not in compact.text and not requests
    original, summary = plain.json(), compact.json()
    full, slim = original.pop("items"), summary.pop("items")
    assert original == summary and len(full) == len(slim) == 12
    for row, short in zip(full, slim):
        for key in ("rating_key", "title", "label", "track_key", "kind", "year", "show_title", "season", "episode",
                    "source", "app", "lookup"):
            assert short.get(key) == row.get(key)
        assert short["extra"].get("library") == row["extra"].get("library")
        assert short["state"] == {k: v for k, v in row["state"].items()
                                  if k in ("status", "notes", "message", "unchecked")}
    assert c.get("/api/ui/items?compact=true&include_quality=false&limit=1&q=movie").json()["items"] == [
        next(r for r in slim if r["kind"] == "movie" and "Movie" in r["title"])]
