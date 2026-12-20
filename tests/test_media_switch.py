"""Different media servers can reuse the same section, title and stream IDs."""
import errno
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient

from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import Service
from factrack.web.app import create_app


def response(req):
    host = req.url.host
    mc = {"friendlyName": "Media", "machineIdentifier": host, "version": "1"}
    if req.url.path == "/library/sections":
        mc = {"Directory": [{"key": "1", "title": "Films", "type": "movie", "Location": [{"path": "/videos"}]}]}
    if req.url.path.endswith("/all"):
        mc = {"Metadata": [{"ratingKey": "10", "title": host + " title", "Media": []}]}
    return httpx.Response(200, json={"MediaContainer": mc})


@pytest.fixture
def media(tmp_path):
    store = Store(tmp_path / "config")
    store.update_settings(community_enabled=False)
    service = Service(store, plex_transport=httpx.MockTransport(response))
    service._upgrade_subtitles = lambda: None
    app = create_app(store, service, background=False)
    with TestClient(app) as client:
        yield store, service, client
    store.flush_state()


def connect(client, host, token="test"):
    return client.post("/api/ui/plex/connect", json={"url": "http://" + host, "token": token})


def select(client, path, **extra):
    return client.post("/api/ui/plex/libraries", json={
        "keys": ["1"], "paths": [{"plex": "/videos", "local": str(path)}], **extra})


def test_second_plex_starts_clean_even_if_all_ids_match(media, tmp_path):
    store, service, client = media
    assert connect(client, "old").is_success
    old = client.get("/api/ui/plex/libraries").json()[0]["connection"]
    assert select(client, tmp_path, connection=old).is_success
    assert service.items["10"].title == "old title"
    store.set_state("10", status="ready", notes=12)
    track = store.save_track("movies/tt1234567", {"notes": [{"text": "Keep this."}]})
    original = track.read_bytes()
    assert connect(client, "new").is_success
    assert not service.items and not service.libraries and not service.scan_errors
    assert not store.settings.libraries and not store.settings.path_mappings
    assert select(client, tmp_path, connection=old).status_code == 409
    assert not store.settings.path_mappings
    fresh = client.get("/api/ui/plex/libraries").json()[0]["connection"]
    assert select(client, tmp_path, connection=fresh).is_success
    assert service.items["10"].title == "new title"
    assert store.get_state("10") == {}
    store.set_states({"10": {"status": "ready", "notes": 7}})
    store.flush_state()
    assert Store(store.root).get_state("10")["notes"] == 7
    assert "media_profiles" not in client.get("/api/ui/settings").json()
    assert client.post("/api/ui/settings", json={"media_profiles": {}}).is_success
    for host, count in [("old", 12), ("new", 7)]:
        assert connect(client, host).is_success
        assert select(client, tmp_path).is_success
        assert store.get_state("10")["notes"] == count
    assert track.read_bytes() == original


def test_upgrade_and_token_rotation_preserve_a_working_selection(media, tmp_path):
    store, service, client = media
    paths = {"/videos": str(tmp_path)}
    store.update_settings(plex_url="http://old", plex_token="first", libraries=["1"], path_mappings=paths)
    service.scan()
    store.set_state("10", status="ready")
    assert connect(client, "old", "renewed").is_success
    assert store.settings.plex_token == "renewed"
    service.change_media("plex", server_id="old", plex_url="http://alias", plex_token="another")
    assert store.settings.libraries == ["1"] and store.settings.path_mappings == paths
    assert store.get_state("10")["status"] == "ready" and "10" in service.items
    # A replacement instance at a known address has a different machine ID.
    assert connect(client, "alias").is_success
    assert not service.items and not store.get_state("10")
    assert not store.settings.path_mappings and not store.settings.libraries


@pytest.mark.parametrize("kind", ["plex", "jellyfin", "emby"])
def test_status_follows_the_server_and_user_across_disconnects(media, kind):
    store, service, _ = media
    key = "10" if kind == "plex" else f"{kind}-10"

    def choose(server, address, user="user"):
        fields = {f"{kind}_url": "http://" + address, f"{kind}_token": "test"}
        if kind != "plex":
            fields[f"{kind}_user_id"] = user
        service.change_media(kind, server_id=server, **fields)

    choose("first", "one")
    store.set_state(key, status="ready", notes=12)
    store.set_state("file-10", status="empty")
    service.change_media(kind, disconnect=True)
    choose("second", "two")
    assert store.get_state(key) == {}
    store.set_state(key, status="missing")
    if kind != "plex":
        choose("second", "two", "other")
        assert store.get_state(key) == {}
    choose("first", "alias")
    assert store.get_state(key)["notes"] == 12
    choose("second", "two")
    assert store.get_state(key)["status"] == "missing"
    assert store.get_state("file-10")["status"] == "empty"


def test_resume_only_work_from_the_active_server(media):
    store, _, client = media
    assert connect(client, "old").is_success
    store.set_state("10", status="queued", before="ready")
    assert connect(client, "new").is_success
    store.set_state("20", status="working", before="empty")
    store.flush_state()
    restarted = Service(Store(store.root))
    assert restarted._resume == {"20"}
    assert restarted.store.get_state("10") == {}
    assert restarted.store.get_state("20")["status"] == "empty"
    restarted.store.flush_state()


def test_disk_full_keeps_the_previous_source_on_disk_and_in_memory(media, monkeypatch, tmp_path):
    store, service, client = media
    store.update_settings(media_folders=[str(tmp_path)])
    service.items = {"file-1": PlexItem("file-1", "Film", 2026, "movie", [], source="files")}
    save = store.save_settings

    def full():
        if store.settings.plex_url:
            raise OSError(errno.ENOSPC, "full")
        save()

    monkeypatch.setattr(store, "save_settings", full)
    assert connect(client, "new").status_code == 507
    for settings in (store.settings, Store(store.root).settings):
        assert settings.media_folders == [str(tmp_path)]
        assert settings.sources() == ["files"] and not settings.media_profiles
    assert "file-1" in service.items


def test_scan_cannot_restore_old_titles_after_switch(media, tmp_path, monkeypatch):
    store, service, client = media
    assert connect(client, "old").is_success and select(client, tmp_path).is_success
    scanned, attempted, release = threading.Event(), threading.Event(), threading.Event()
    original = service._scan_server

    def slow(*args, **kwargs):
        result = original(*args, **kwargs)
        scanned.set()
        assert release.wait(5)
        return result

    def switch():
        attempted.set()
        service.change_media("plex", server_id="new", plex_url="http://new", plex_token="test")

    monkeypatch.setattr(service, "_scan_server", slow)
    with ThreadPoolExecutor(2) as pool:
        scan = pool.submit(service.scan)
        try:
            assert scanned.wait(5)
            change = pool.submit(switch)
            assert attempted.wait(5)
            assert not change.done()
        finally:
            release.set()
        scan.result(timeout=5)
        change.result(timeout=5)
    assert store.settings.plex_url == "http://new" and not service.items


def test_busy_connection_can_be_retried(media):
    store, service, client = media
    assert connect(client, "old").is_success
    service._triggers["10"] = "manual"
    assert connect(client, "new").status_code == 409
    service._triggers.clear()
    service.current = "10"
    assert client.post("/api/ui/plex/disconnect").status_code == 409
    assert store.settings.plex_url == "http://old"
    service.current = None
    assert connect(client, "new").is_success


def test_identically_named_plex_servers_use_the_selected_sign_in(media, monkeypatch):
    store, _, client = media
    store.update_settings(plex_token="saved")
    servers = [{"name": "Media", "connections": ["http://one", "http://shared"], "token": "alpha"},
               {"name": "Media", "connections": ["http://two", "http://shared"], "token": "beta"}]
    monkeypatch.setattr("factrack.plex.list_servers", lambda *a, **kw: servers)
    listed = client.get("/api/ui/plex/servers").json()
    assert len(listed) == 2
    for choice, expected in zip(listed, servers):
        assert "token" not in choice
        result = client.post("/api/ui/plex/connect", json={"name": choice["name"], "urls": choice["connections"]})
        assert result.is_success and store.settings.plex_token == expected["token"]
    ambiguous = {"name": "Media", "urls": ["http://shared"]}
    assert client.post("/api/ui/plex/connect", json=ambiguous).status_code == 409
    assert store.settings.plex_url == "http://two"
    assert client.post("/api/ui/plex/connect", json={**ambiguous, "token": "manual"}).is_success
    assert store.settings.plex_token == "manual"


def test_generic_settings_cannot_reapply_an_old_selection(media, tmp_path):
    store, _, client = media
    assert connect(client, "new").is_success
    assert client.post("/api/ui/settings", json={"plex_url": ""}).is_success
    assert store.settings.plex_url == "http://new"
    for change in ({"libraries": ["1"]}, {"path_mappings": {"/videos": str(tmp_path)}}):
        assert client.post("/api/ui/settings", json=change).status_code == 400
    assert not store.settings.libraries and not store.settings.path_mappings


def test_subtitle_refresh_keeps_its_own_folder_mapping_until_finished(media, tmp_path, monkeypatch):
    store, service, client = media
    assert connect(client, "old").is_success and select(client, tmp_path).is_success

    def refresh(*args):
        assert connect(client, "new").status_code == 409
        assert store.settings.path_mappings == {"/videos": str(tmp_path)}
        raise OSError("interrupted")

    monkeypatch.setattr(service, "_rerender", refresh)
    with pytest.raises(OSError, match="interrupted"):
        service.rerender_all()
    assert connect(client, "new").is_success
