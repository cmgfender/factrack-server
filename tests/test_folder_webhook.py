"""Radarr and Sonarr tell Factrack about new files in plain media folders. No network."""

import pytest
from fastapi.testclient import TestClient

from factrack import folders
from factrack.config import Store
from factrack.service import Service
from factrack.web import app as web_module
from factrack.web.app import create_app, look_in_folders


@pytest.fixture
def world(tmp_path, monkeypatch):
    media = tmp_path / "media"
    store = Store(tmp_path / "config")

    def add(name, folder=None):
        p = media / (folder or name) / f"{name}.mkv"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(name.encode() * 100)
        return p
    add("Old Film (2001)")
    store.update_settings(setup_complete=True, community_enabled=False, media_folders=[str(media)], webhook_key="k")
    service = Service(store)
    queued = []
    monkeypatch.setattr(service, "enqueue", lambda key, trigger="manual": queued.append((service.items[key].title, trigger)))
    service._ensure_worker = lambda: None
    service.scan()
    queued.clear()
    monkeypatch.setattr(web_module, "FOLDER_QUIET_S", 0)
    return store, service, add, queued


def test_only_the_new_title_is_queued(world):
    store, service, add, queued = world
    p = add("New Film (2020)")
    look_in_folders(store, service, {folders.tail("D:\\\\Films\\New Film (2020)\\New Film (2020).mkv")})
    assert queued == [("New Film", "new")]
    queued.clear()
    key = next(k for k, i in service.items.items() if i.title == "New Film")
    store.set_state(key, status="ready", files=[str(p)], stamp="other", track_key=service.items[key].track_key)
    service.copy_changed = lambda k, item, names=None: True
    look_in_folders(store, service, {"new film (2020)/new film (2020).mkv"})
    assert queued == ([("New Film", "community")] if service.items[key].track_key else [])


def test_nothing_known_yet_queues_only_what_was_named(world):
    store, service, add, queued = world
    add("New Film (2020)")
    service.items = {}
    look_in_folders(store, service, {"new film (2020)/new film (2020).mkv"})
    assert [t for t, _ in queued] == ["New Film"]


def test_the_address_needs_its_key_and_ignores_other_events(world, monkeypatch):
    store, service, add, queued = world
    looks = []
    monkeypatch.setattr(web_module, "look_in_folders", lambda s, v, names: looks.append(names))
    # Run the real delayed worker without starting unrelated periodic watchers.
    web = TestClient(create_app(store, service, background=False))
    body = {"eventType": "Download", "instanceName": "Radarr", "movieFile": {"path": "/movies/New Film (2020)/New Film (2020).mkv"}}
    assert web.post("/api/v1/files/webhook?key=wrong", json=body).status_code == 403
    for event in ("Test", "Grab", "Health", None, ["x"]):
        assert web.post("/api/v1/files/webhook?key=k", json={"eventType": event}).json() == {"ok": True}
    for junk in ("[]", "nonsense", '{"eventType":"Download","episodeFiles":7,"movieFile":[1]}'):
        assert web.post("/api/v1/files/webhook?key=k", content=junk).status_code == 200
    for _ in range(100):
        if looks:
            break
        __import__("threading").Event().wait(0.02)
    looks.clear()
    assert web.post("/api/v1/files/webhook?key=k", json=body).json() == {"ok": True}
    for _ in range(100):
        if looks:
            break
        __import__("threading").Event().wait(0.02)
    # Keep the full path through the delay so identical episode names stay separate.
    path = body["movieFile"]["path"]
    assert looks == [{path: {"kind": "movie", "ids": {}, "year": None, "title": None, "path": path}}]
    assert {folders.tail(p) for p in looks[0]} == {"new film (2020)/new film (2020).mkv"}
