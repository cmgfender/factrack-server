"""A failed library change must leave both the saved and displayed libraries alone."""
import errno
import threading

import httpx
import pytest
from fastapi.testclient import TestClient

from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import Service
from factrack.web.app import create_app


class LibraryServer:
    def __init__(self, kind):
        self.kind = kind
        self.reads = []
        self.failure = None
        self.client = self

    def close(self):
        pass

    def libraries(self):
        return [dict(key=k, title=k, type="movie", locations=[]) for k in ("old", "new", "empty")]

    def items(self, lib):
        key = lib["key"]
        self.reads.append(key)
        if self.failure and key == "new":
            self.failure()
        if key == "empty":
            return []
        return [PlexItem(key, "Film", 2026, "movie", [], imdb="tt1234567", source=self.kind)]


def offline():
    raise httpx.ReadTimeout("Timed out")


@pytest.fixture(params=["plex", "jellyfin", "emby"])
def selection(request, tmp_path):
    kind = request.param
    field = "libraries" if kind == "plex" else kind + "_libraries"
    store = Store(tmp_path / "config")
    store.update_settings(community_enabled=False, **{kind + "_url": "http://media.test", kind + "_token": "test"})
    service = Service(store)
    remote = LibraryServer(kind)
    service.plex = service.media_server = lambda *args: remote
    service._upgrade_subtitles = lambda: None
    with TestClient(create_app(store, service, background=False)) as client:
        yield store, service, remote, client, f"/api/ui/{kind}/libraries", field
    store.flush_state()


def test_setup_requires_a_successful_read_and_retries_an_empty_library(selection):
    store, service, remote, client, url, field = selection
    remote.failure = offline
    failed = client.post(url, json={"keys": ["new"]})
    assert failed.status_code == 502 and "wasn't saved" in failed.json()["detail"]
    assert "go on without" in failed.json()["detail"]
    assert not getattr(store.settings, field) and not service.items
    assert client.post("/api/ui/setup/finish").status_code == 400
    remote.failure = None
    assert client.post(url, json={"keys": ["empty"]}).json() == {"items": 0}
    assert client.post("/api/ui/setup/finish").status_code == 200
    assert getattr(Store(store.root).settings, field) == ["empty"]


def test_selection_and_mappings_survive_partial_failure_and_restart(selection, tmp_path):
    store, service, remote, client, url, field = selection
    before = tmp_path / "old"
    before.mkdir()
    assert client.post(url, json={"keys": ["old"], "paths": [{"plex": "/movies", "local": str(before)}]}).is_success
    previous = (store.root / "settings.json").read_bytes()
    remote.failure = offline
    proposed = {"keys": ["old", "new", "new"], "paths": [{"plex": "/movies", "local": str(tmp_path)}]}
    assert client.post(url, json=proposed).status_code == 502
    assert list(service.items) == ["old"]
    assert (store.root / "settings.json").read_bytes() == previous
    saved = Store(store.root).settings
    assert getattr(saved, field) == ["old"] and saved.path_mappings == {"/movies": str(before)}
    assert client.post(url, json={"keys": ["old", "removed"]}).status_code == 409
    assert list(service.items) == ["old"]
    remote.failure = None
    remote.reads.clear()
    assert client.post(url, json=proposed).json() == {"items": 2}
    assert remote.reads == ["old", "new"]
    assert list(service.items) == ["old", "new"]
    assert getattr(store.settings, field) == ["old", "new"]
    assert store.settings.path_mappings == {"/movies": str(tmp_path)}


def test_invalid_selection_never_clears_a_library(selection, tmp_path):
    store, service, remote, client, url, field = selection
    assert client.post(url, json={"keys": ["old"]}).is_success
    remote.reads.clear()
    bad = [{}, {"keys": []}, {"keys": [" "]}, {"keys": "new"}, {"keys": [1]}]
    bad += [{"keys": ["new"], "paths": value} for value in (
        None, "x", ["x"], [{"local": str(tmp_path)}], [{"plex": "/movies", "local": 42}],
        [{"plex": "/movies", "local": str(tmp_path / "missing")}],
        [{"plex": "/movies", "local": str(store.root)}, {"plex": "/movies", "local": str(tmp_path)}])]
    for body in bad:
        assert client.post(url, json=body).status_code == 400
        assert list(service.items) == ["old"] and getattr(store.settings, field) == ["old"]
    assert not remote.reads


def test_disk_full_does_not_publish_the_proposed_index(selection, monkeypatch):
    store, service, _, client, url, field = selection
    assert client.post(url, json={"keys": ["old"]}).is_success

    def full():
        raise OSError(errno.ENOSPC, "No space left")

    monkeypatch.setattr(store, "save_settings", full)
    assert client.post(url, json={"keys": ["new"]}).status_code == 507
    assert list(service.items) == ["old"] and getattr(store.settings, field) == ["old"]
    assert getattr(Store(store.root).settings, field) == ["old"]


def test_scan_from_previous_connection_cannot_commit(selection):
    store, service, remote, client, url, field = selection
    remote.failure = lambda: store.update_settings(**{remote.kind + "_url": "http://other.test"})
    assert client.post(url, json={"keys": ["new"]}).status_code == 409
    assert not service.items and not getattr(store.settings, field)


def test_plex_wrong_address_and_invalid_scans_preserve_the_previous_choice(tmp_path):
    store = Store(tmp_path / "config")
    store.update_settings(community_enabled=False, media_folders=[str(tmp_path)])
    response = {"MediaContainer": {"Metadata": [{"ratingKey": "1", "title": "Film"}]}}

    def answer(request):
        if request.url.path == "/":
            return httpx.Response(200, json={} if request.url.host == "other" else {"MediaContainer": {"friendlyName": "TV"}})
        if request.url.path == "/library/sections":
            return httpx.Response(200, json={"MediaContainer": {"Directory": [{"key": "1", "type": "movie"}]}})
        return httpx.Response(200, json=response)

    service = Service(store, plex_transport=httpx.MockTransport(answer))
    service._upgrade_subtitles = lambda: None
    with TestClient(create_app(store, service, background=False)) as client:
        connect = "/api/ui/plex/connect"
        assert client.post(connect, json={"url": "http://other", "token": "test"}).status_code == 502
        assert store.settings.sources() == ["files"]
        assert client.post(connect, json={"urls": ["http://other", "http://plex"], "token": "test"}).is_success
        assert store.settings.plex_url == "http://plex"
        url = "/api/ui/plex/libraries"
        assert client.post(url, json={"keys": ["1"]}).json() == {"items": 1}
        for response in ({}, {"MediaContainer": {"Metadata": "wrong"}}, {"MediaContainer": {"size": 1}}):
            assert client.post(url, json={"keys": ["1"]}).status_code == 502
            assert list(service.items) == ["1"]
            assert service.scan() == 1 and "plex" in service.scan_errors
        response = {"MediaContainer": {"size": 0}}
        assert client.post(url, json={"keys": ["1"]}).json() == {"items": 0}
        assert not service.scan_errors


def test_plex_sign_in_only_switches_a_working_token_after_connect(tmp_path, monkeypatch):
    import factrack.plex as plex
    store = Store(tmp_path / "config")
    store.update_settings(plex_url="http://ready", plex_token="working", libraries=["1"])
    monkeypatch.setattr(plex, "check_pin", lambda *args, **kwargs: "pending")

    def servers(*args, **kwargs):
        if result is None:
            raise httpx.ReadTimeout("Timed out")
        return result

    monkeypatch.setattr(plex, "list_servers", servers)
    def answer(request):
        assert request.headers["X-Plex-Token"] == "chosen"
        return httpx.Response(200, json={"MediaContainer": {"friendlyName": "TV"}})
    service = Service(store, plex_transport=httpx.MockTransport(answer))
    with TestClient(create_app(store, service, background=False)) as client:
        for result in (None, [], [{"name": "TV", "connections": ["http://ready"], "token": "chosen"}]):
            response = client.get("/api/ui/plex/pin/1")
            assert response.status_code == (502 if result is None else 200)
            assert Store(store.root).settings.plex_token == "working"
        assert client.post("/api/ui/plex/connect", json={"name": "TV", "url": "http://ready"}).is_success
        assert Store(store.root).settings.plex_token == "chosen"


@pytest.mark.parametrize("library", ["old", "empty", "offline"])
def test_settings_distinguishes_startup_from_empty_and_offline(selection, monkeypatch, library):
    store, service, remote, client, _, field = selection
    store.update_settings(setup_complete=True, **{field: ["new" if library == "offline" else library]})
    if library == "offline":
        remote.failure = offline
    started, release, done = threading.Event(), threading.Event(), threading.Event()
    scan = service.scan

    def slow():
        started.set()
        try:
            assert release.wait(5)
            return scan()
        finally:
            done.set()

    monkeypatch.setattr(service, "scan", slow)

    def source():
        return client.get("/api/ui/media").json()["sources"][0]

    try:
        first = source()
        assert started.wait(5)
        assert first["reading"] and source()["reading"]
    finally:
        release.set()
    assert done.wait(5)
    final = source()
    assert not final["reading"] and final["connection"] == first["connection"]
    assert final["titles"] == (1 if library == "old" else 0)
    assert bool(final["error"]) == (library == "offline")
    assert len(remote.reads) == 1


def test_settings_does_not_start_a_scan_before_library_selection(selection):
    store, _, remote, client, _, _ = selection
    store.update_settings(setup_complete=True)
    assert not client.get("/api/ui/media").json()["sources"][0]["reading"]
    assert not remote.reads
