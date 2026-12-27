"""Show actions must be limited to the visible series and library."""
from fastapi.testclient import TestClient

from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import Service
from factrack.web.app import create_app


def test_show_scope_and_confirmation(tmp_path):
    store = Store(tmp_path)
    store.update_settings(setup_complete=True, community_enabled=False)
    service = Service(store)
    service._ensure_worker = lambda: None  # Inspect the queue before a worker consumes it.
    for key, library, imdb in [("a", "TV", "tt1234567"), ("b", "4K", "tt1234567"),
                               ("c", "TV", "tt4567890"), ("d", "TV", None)]:
        service.items[key] = PlexItem(key, "Pilot", 2020, "episode", [], show_title="The Crossing", season=1,
                                      episode=1, show_imdb=imdb, extra={"library": library})
    client = TestClient(create_app(store, service, background=False))
    url = "/api/ui/run-missing"
    scope = {"library": "TV", "show": "The Crossing", "series": "tt1234567"}
    preview = client.post(url, params=dict(scope, preview=True)).json()
    assert preview["titles"] == 1
    assert client.post(url, params=dict(scope, series="", preview=True)).json()["titles"] == 1
    confirmed = dict(scope, confirmation=preview["confirmation"])
    for changed in [dict(confirmed, library="4K"), dict(confirmed, series="tt4567890")]:
        assert client.post(url, params=changed).status_code == 409
    assert service.queue.qsize() == 0
    assert client.post(url, params=confirmed).json()["queued"] == 1
    assert store.get_state("a")["status"] == "queued"
    assert all(store.get_state(k).get("status") != "queued" for k in "bcd")

def test_generic_jellyfin_template_queues_one_item(tmp_path, monkeypatch):
    from threading import Event
    from types import SimpleNamespace
    from factrack.web import app as web

    store = Store(tmp_path)
    store.update_settings(setup_complete=True, community_enabled=False)
    service = Service(store)
    canonical = "aabbccdd1234abcd1234123456789abc"
    key = "jellyfin-" + canonical
    service.items[key] = PlexItem(key, "Example", 2026, "movie", [], source="jellyfin")
    service.scan = lambda: 1
    queued = []
    done = Event()

    def record(item, trigger):
        queued.append((item, trigger))
        done.set()

    service.enqueue = record
    client = TestClient(create_app(store, service, background=False))
    # Advance only the webhook batching delay. Do not change time.sleep globally.
    import time
    monkeypatch.setattr(web, "time", SimpleNamespace(sleep=lambda seconds: None, monotonic=time.monotonic, time=time.time))
    hook = "/api/v1/media/webhook?kind=jellyfin&key=" + store.settings.webhook_key
    body = '{"NotificationType":"ItemAdded","ItemId":"aabbccdd-1234-abcd-1234-123456789abc"}'
    assert client.post(hook, content=body, headers={"content-type": "text/plain"}).json()["ok"]
    assert done.wait(2)
    assert queued == [(key, "new")]
