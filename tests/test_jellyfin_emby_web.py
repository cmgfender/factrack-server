"""Integration tests for server-side media scanning and playback changes."""
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from factrack.config import Store
from factrack.jellyfin import MediaServer
from factrack.plex import PlexItem
from factrack.service import Service
from factrack.web import app as web


@pytest.fixture(params=["jellyfin", "emby"])
def library(request, tmp_path):
    kind = request.param
    store = Store(tmp_path)
    store.update_settings(setup_complete=True, community_enabled=False, auto_new_media=True,
                          **{kind + "_url": "http://media.test", kind + "_token": "t",
                             kind + "_user_id": "user", kind + "_libraries": ["lib"]})
    service = Service(store, media_transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    service._ensure_worker = lambda: None
    service.libraries = [{"source": kind, "key": "lib", "type": "movie", "title": "Films"}]
    service.index_loaded = True
    yield kind, store, service
    store.flush_state()


def test_first_title_in_an_empty_selected_library_is_new(library):
    kind, store, service = library
    last, queued, remote = {}, [], {}
    service.library_print = lambda: (kind, len(remote))
    service.scan = lambda: service._apply_scan([kind], service.libraries, dict(remote), {})
    service.unread_titles = lambda since: set()
    service.enqueue = lambda key, trigger: queued.append(key)
    assert not web.library_watch(store, service, last)
    key = kind + "-1"
    remote[key] = PlexItem(key, "First", 2000, "movie", [], source=kind, imdb="tt1")
    assert web.library_watch(store, service, last) == [key]
    assert not web.library_watch(store, service, last)
    assert queued == [key]


def test_first_scan_is_not_replaced_by_an_empty_baseline(library):
    kind, store, service = library
    service.index_loaded = False
    last = {}
    service.library_print = lambda: (kind, 1)
    assert web.library_watch(store, service, last) == []
    assert "known" not in last
    key = kind + "-1"
    service.items = {key: PlexItem(key, "Existing", 2000, "movie", [], source=kind, imdb="tt1")}
    service.index_loaded = True
    service.unread_titles = lambda since: set()
    assert web.library_watch(store, service, last) == []
    assert service.queue.empty()


def test_temporary_scan_error_cannot_blacklist_a_replacement(library):
    kind, store, service = library
    old, new = kind + "-1", kind + "-2"
    service.items = {old: PlexItem(old, "Old", 2000, "movie", [], source=kind, imdb="tt1")}
    service.library_print = lambda: (kind, 1)
    service.unread_titles = lambda since: {new}
    last, attempts = {}, []

    def scan():
        attempts.append(1)
        if len(attempts) == 1:
            service.scan_errors = {kind: "Page missing"}
            return 1
        replacement = PlexItem(new, "New", 2000, "movie", [], source=kind, imdb="tt2")
        return service._apply_scan([kind], service.libraries, {new: replacement}, {})

    service.scan = scan
    assert not web.library_watch(store, service, last)
    assert not web.library_watch(store, service, last)
    assert web.library_watch(store, service, last) == [new]
    assert len(attempts) == 2


def test_pending_webhook_ignored_after_library_change(library, monkeypatch):
    kind, store, service = library
    entered, resume, finished = threading.Event(), threading.Event(), threading.Event()
    calls = []

    def wait(seconds):
        if entered.is_set():
            finished.set()
        entered.set()
        assert resume.wait(5)

    monkeypatch.setattr(web, "time", SimpleNamespace(sleep=wait, time=time.time, monotonic=time.monotonic))
    service.scan = lambda: calls.append(kind)
    service.items = {kind + "-1": PlexItem(kind + "-1", "Before", 2000, "movie", [], source=kind)}
    client = TestClient(web.create_app(store, service, background=False))
    path = f"/api/v1/media/webhook?kind={kind}&key={store.settings.webhook_key}"
    try:
        payload = {"NotificationType": "ItemAdded", "ItemId": "1"} if kind == "jellyfin" else {
            "Event": "library.new", "Item": {"Id": "1"}}
        assert client.post(path, json=payload).json()["ok"]
        assert entered.wait(2)
        service.change_media(kind, disconnect=True)
    finally:
        resume.set()
    assert finished.wait(2)
    assert not calls and service.queue.empty()


def test_bad_session_response_is_not_a_confirmed_stop(library, monkeypatch):
    kind, store, service = library
    rows = [{"Id": "tv", "UserId": "user", "NowPlayingItem": {"Id": "1", "Type": "Movie"}}]
    monkeypatch.setattr(MediaServer, "_get", lambda *args, **kwargs: rows)
    client = TestClient(web.create_app(store, service, background=False))
    watcher = client.app.state.follow.watcher_for()
    assert watcher.poll()
    rows = {"message": "Still starting"}
    assert not watcher.poll()
    assert watcher.hook_version() is None
    assert watcher.answer()["sessions"][0]["item"] == "1"
    rows = []
    assert watcher.poll()
    assert watcher.answer()["sessions"] == []


def test_settings_and_first_arrival_agree_on_saved_library_id(library):
    kind, store, service = library
    saved = "0123456789ab4def89abcdef01234567"
    returned = "01234567-89AB-4DEF-89AB-CDEF01234567"
    store.update_settings(**{kind + "_libraries": [saved]})
    service.libraries[0]["key"] = returned

    def respond(req):
        if req.url.path.endswith("/Views"):
            return httpx.Response(200, json={"Items": [{"Id": returned, "Name": "Movies"}]})
        return httpx.Response(200, json=[])

    service.media_transport = httpx.MockTransport(respond)
    client = TestClient(web.create_app(store, service, background=False))
    row, = client.get(f"/api/ui/{kind}/libraries").json()
    assert row["key"] == returned
    assert row["selected"] == (kind == "jellyfin")
    service.library_print = lambda: (kind, 0)
    last = {}
    assert web.library_watch(store, service, last) == []
    assert ("known" in last) == (kind == "jellyfin")
