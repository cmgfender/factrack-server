"""New community facts reach every viewer soon, and nothing the server does in the background stops for good."""

import json
import time

import httpx
from fastapi.testclient import TestClient

from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import Service


def _note(i, text="A fact."):
    return {"format": "factrack-note/0.2", "id": i, "start_ms": 1000, "duration_ms": 5000,
            "anchor": {"text": "Hello there."}, "lang": "en", "text": text,
            "sources": [{"name": "x", "url": "https://example.org", "quote": "a quote long enough"}],
            "origin": "human", "reviewed": True}


class Repo:
    """A note repository: an index and bundles, which a test changes, and that can stop answering."""

    def __init__(self):
        self.down = False
        self.bundles = {"movies/tt1": {"format": "factrack-bundle/0.2", "title": "T", "ids": {"imdb": "tt1"},
                                       "reference": {"runtime_ms": 100_000}, "official": ["a"], "notes": [_note("a")]}}

    def index(self):
        return {"format": "factrack-index/0.2", "titles": [
            {"path": p, "notes": len(b["notes"]), "official": len(b["official"])} for p, b in self.bundles.items()]}

    def handler(self, request):
        if self.down:
            raise httpx.ConnectTimeout("no answer")
        path = request.url.path
        if path.endswith("/index.json"):
            return httpx.Response(200, json=self.index())
        for key, b in self.bundles.items():
            if path.endswith(f"/{key}/bundle.json"):
                return httpx.Response(200, json=b)
        return httpx.Response(404)


def _setup(tmp_path):
    from factrack.web.app import create_app
    store = Store(tmp_path)
    store.update_settings(setup_complete=True, notes_source="community")
    repo = Repo()
    svc = Service(store, http_transport=httpx.MockTransport(repo.handler))
    return store, svc, repo, TestClient(create_app(store, svc, background=False))


def _age(svc, seconds):
    """Make everything the service read from the repository look `seconds` older."""
    svc._index = {u: (t - seconds, p) for u, (t, p) in svc._index.items()}
    svc._community = {k: (v[0] - seconds,) + tuple(v[1:]) for k, v in svc._community.items()}
    svc._bundles = {k: (v[0], v[1] - seconds, v[2]) for k, v in svc._bundles.items()}


def test_a_changed_community_note_is_served_once_the_index_says_so(tmp_path):
    store, svc, repo, c = _setup(tmp_path)
    assert [n["text"] for n in c.get("/api/v1/tracks/movies/tt1/bundle").json()["notes"]] == ["A fact."]
    repo.bundles["movies/tt1"]["notes"].append(_note("b", "A new fact."))
    # The index is read again after its 5 minutes; the kept notes (kept 10) must not outlast it.
    _age(svc, svc.INDEX_CACHE_S + 1)
    assert [n["id"] for n in c.get("/api/v1/tracks/movies/tt1/bundle").json()["notes"]] == ["a", "b"]


def test_community_changes_reach_the_media_app_between_scheduled_checks(tmp_path):
    from factrack.web.app import community_watch
    store, svc, repo, c = _setup(tmp_path)
    svc.items = {"1": PlexItem("1", "T", 2000, "movie", ["/x/T.mkv"], imdb="tt1"),
                 "2": PlexItem("2", "U", 2001, "movie", ["/x/U.mkv"], imdb="tt2")}
    store.set_state("1", status="ready", notes=1)
    store.set_state("2", status="missing")
    queued = []
    svc.enqueue = lambda key, trigger="manual", from_ms=None: queued.append((key, trigger))
    seen = {}
    assert community_watch(store, svc, seen) == []  # the first look only notes what's there
    _age(svc, svc.INDEX_CACHE_S + 1)
    assert community_watch(store, svc, seen) == []  # nothing changed
    repo.bundles["movies/tt1"]["notes"].append(_note("b", "A new fact."))
    repo.bundles["movies/tt2"] = dict(repo.bundles["movies/tt1"], ids={"imdb": "tt2"})
    _age(svc, svc.INDEX_CACHE_S + 1)
    community_watch(store, svc, seen)
    # Both go through "community", which never asks the AI.
    assert sorted(queued) == [("1", "community"), ("2", "community")]
    store.update_settings(community_updates=False)
    queued.clear()
    repo.bundles["movies/tt1"]["notes"].pop()
    _age(svc, svc.INDEX_CACHE_S + 1)
    assert community_watch(store, svc, seen) == [] and not queued


def test_checking_the_community_while_it_is_down_changes_nothing(tmp_path):
    store, svc, repo, c = _setup(tmp_path)
    svc.items = {"1": PlexItem("1", "T", 2000, "movie", ["/x/T.mkv"], imdb="tt1")}
    store.set_state("1", status="queued", notes=7, sidecar="/x/T.zxx.srt", message="Waiting")
    published = []
    svc.publish = lambda *a, **k: published.append(a) or {}
    repo.down = True
    st = svc.check_community("1")
    assert not published and st["status"] == "ready" and "Couldn't reach" in st["message"]


def test_one_failed_scan_doesnt_stop_later_webhooks(tmp_path, monkeypatch):
    import factrack.web.app as appmod
    store = Store(tmp_path)
    store.update_settings(setup_complete=True, auto_new_media=True)
    svc = Service(store)
    scans = []

    def scan():
        scans.append(1)
        raise KeyError("Plex sent a library without a key")
    svc.scan = scan
    real_sleep = time.sleep
    monkeypatch.setattr(appmod.time, "sleep", lambda s: real_sleep(0.01))
    c = TestClient(appmod.create_app(store, svc, background=False))
    hook = f"/api/v1/plex/webhook?key={store.settings.webhook_key}"
    for n in (1, 2):
        c.post(hook, data={"payload": json.dumps({"event": "library.new", "Metadata": {"ratingKey": str(n)}})})
        for _ in range(200):
            if len(scans) >= n:
                break
            real_sleep(0.01)
    assert len(scans) == 2


def test_the_list_of_your_video_files_is_not_readable_by_other_sites(tmp_path):
    store, svc, repo, c = _setup(tmp_path)
    r = c.get("/api/v1/media/files", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in r.headers
    r = c.get("/api/v1/tracks", headers={"Origin": "https://player.example"})
    assert r.headers.get("access-control-allow-origin") == "*"  # the notes stay open to web players (SPEC 10)


def test_the_first_publish_after_a_start_reaches_the_media_app(tmp_path):
    """The first look is taken at once, even before the library has been read: the first publish after a restart
    used to be that first look, so it was never sent (until the nightly check)."""
    from factrack.web import app as appmod
    store, svc, repo, c = _setup(tmp_path)
    queued = []
    svc.enqueue = lambda key, trigger="manual", from_ms=None: queued.append((key, trigger))
    seen = {}
    svc.items = {}
    assert appmod.community_watch(store, svc, seen) == [] and seen  # noted, though nothing is in the library yet
    svc.items = {"1": PlexItem("1", "T", 2000, "movie", ["/x/T.mkv"], imdb="tt1")}
    store.set_state("1", status="ready", notes=1)
    repo.bundles["movies/tt1"]["notes"].append(_note("b", "A new fact."))
    _age(svc, svc.INDEX_CACHE_S + 1)
    assert appmod.community_watch(store, svc, seen) == ["1"] and queued == [("1", "community")]


def test_the_watcher_looks_once_at_start(tmp_path, monkeypatch):
    from factrack.web import app as appmod
    store, svc, repo, c = _setup(tmp_path)
    looks = []

    class Stop(Exception):
        pass

    def sleep(_):
        raise Stop
    monkeypatch.setattr(appmod, "community_watch", lambda *a: looks.append(1) or [])
    monkeypatch.setattr(appmod.time, "sleep", sleep)
    try:
        appmod._community_watcher(store, svc)
    except Stop:
        pass
    assert looks == [1]


def test_community_changes_wait_for_the_library_and_for_a_title_being_worked_on(tmp_path):
    """A change seen before the library has been read (just after a start), or while its title is being worked on
    (perhaps from the notes as they were), is acted on at a later look, not dropped until the nightly check."""
    from factrack.web.app import community_watch
    store, svc, repo, c = _setup(tmp_path)
    queued = []
    svc.enqueue = lambda key, trigger="manual", from_ms=None: queued.append((key, trigger))
    seen = {}
    assert community_watch(store, svc, seen) == []  # the first look, the library not read yet
    repo.bundles["movies/tt1"]["notes"].append(_note("b", "A new fact."))
    _age(svc, svc.INDEX_CACHE_S + 1)
    assert community_watch(store, svc, seen) == []  # still no library: kept for later
    svc.items = {"1": PlexItem("1", "T", 2000, "movie", ["/x/T.mkv"], imdb="tt1")}
    store.set_state("1", status="working")
    assert community_watch(store, svc, seen) == [] and not queued  # being worked on: kept for later
    store.set_state("1", status="ready", notes=1)
    assert community_watch(store, svc, seen) == ["1"] and queued == [("1", "community")]
    assert community_watch(store, svc, seen) == []  # and only once


def test_a_restart_puts_titles_that_had_notes_back_and_looks_again(tmp_path):
    """The queue doesn't survive a restart. A title queued only to be looked at again keeps its notes and status
    (not "new"), and is looked at again with the community's notes, never the AI, once the library is read."""
    store = Store(tmp_path)
    store.update_settings(setup_complete=True)
    svc = Service(store)
    svc._ensure_worker = lambda: None
    store.set_state("1", status="ready", notes=12)
    store.set_state("2", status="new")
    svc.enqueue("1", "community")
    svc.enqueue("2", "nightly")
    assert store.get_state("1")["status"] == "queued"
    store.set_state("1", status="working")
    store.flush_state()  # as at exit
    again = Service(Store(tmp_path))
    st1, st2 = again.store.get_state("1"), again.store.get_state("2")
    assert st1["status"] == "ready" and st1["notes"] == 12 and st2["status"] == "new"
    queued = []
    again.enqueue = lambda key, trigger="manual", from_ms=None: queued.append((key, trigger))
    item = PlexItem("1", "T", 2000, "movie", ["/x/T.mkv"], imdb="tt1")
    again.store.update_settings(plex_url="http://plex", plex_token="t")
    again._scan_server = lambda source: ([], {"1": item})
    again.scan()
    assert queued == [("1", "community")]
    again.scan()
    assert queued == [("1", "community")]  # once


def test_a_long_library_reading_after_a_start_doesnt_hold_requests(tmp_path, monkeypatch):
    """A big library can take minutes to read after a start. A request that needs it waits a little, then hears
    "try again" (503), instead of holding a request thread and hearing "not in your libraries"."""
    import threading
    import factrack.web.app as appmod
    monkeypatch.setattr(appmod, "SCAN_PATIENCE_S", 0.2)
    store = Store(tmp_path)
    store.update_settings(setup_complete=True)
    svc = Service(store)
    gate, started = threading.Event(), threading.Event()

    def slow_scan():
        started.set()
        gate.wait(5)
        svc.items = {"1": PlexItem("1", "T", 2000, "movie", ["/x/T.mkv"], imdb="tt1")}
        return 1
    svc.scan = slow_scan
    c = TestClient(appmod.create_app(store, svc, background=False))
    reader = threading.Thread(target=lambda: c.get("/api/v1/plex/1/generate"))
    reader.start()
    assert started.wait(5)
    t0 = time.monotonic()
    r = c.get("/api/v1/plex/1/generate")
    assert r.status_code == 503 and r.headers["retry-after"] == "10" and time.monotonic() - t0 < 2
    gate.set()
    reader.join(5)
    assert c.get("/api/v1/plex/1/generate").status_code == 200


def test_a_refresh_wins_over_a_late_download_or_fit(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    for stage in ("download", "fit", "index", "change settings", "new listing"):
        store, svc, repo, _ = _setup(tmp_path / stage)
        key = "movies/tt1"
        url = store.settings.community_url
        entered, release = threading.Event(), threading.Event()
        caller = threading.get_ident()

        def hold():
            if threading.get_ident() != caller and not entered.is_set():
                entered.set()
                assert release.wait(8)

        def request(req):
            response = repo.handler(req)
            if req.url.path.endswith("/index.json" if stage == "index" else "/bundle.json") and stage != "fit":
                hold()
            return response

        merge = svc._merge_layers

        def timing(*args, **kw):
            hold()
            return merge(*args, **kw)

        svc.http_transport = httpx.MockTransport(request)
        if stage == "fit":
            monkeypatch.setattr(svc, "_merge_layers", timing)
        if stage == "index":
            saved = repo.bundles.pop(key)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(svc.bundle_for, key, "both")
            try:
                assert entered.wait(5), stage
                if stage == "index":
                    repo.bundles[key] = saved
                repo.bundles[key]["notes"].append(_note("b", "New note."))
                if stage == "new listing":
                    _age(svc, svc.INDEX_CACHE_S + 1)
                    assert key in svc.index_paths(url)
                else:
                    svc.forget_community(None if stage == "change settings" else key)
                assert len(svc.bundle_for(key, "both")["notes"]) == 2, stage
            finally:
                release.set()
            pending.result(timeout=5)
        assert not svc._reads
        assert key in svc.index_paths(url)
        assert len(svc.community_bundles(key)[0]["notes"]) == 2, stage
        assert len(svc.bundle_for(key, "both")["notes"]) == 2, stage


def test_get_notes_leaves_an_unrelated_title_alone(tmp_path):
    _, svc, repo, _ = _setup(tmp_path)
    key = "movies/tt1"
    assert svc.bundle_for(key)["notes"]
    kept = svc._bundles[(key, "community")]
    svc.forget_community("movies/tt2")
    repo.down = True
    assert svc.bundle_for(key)["notes"]
    assert svc._bundles[(key, "community")] is kept
    assert not svc._reads
