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
