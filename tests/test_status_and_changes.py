"""Counts for dashboards, and a Library page that is sent only what changed. No network."""

import json

import pytest
from fastapi.testclient import TestClient

from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import Service
from factrack.web.app import create_app

LIST = "/api/ui/items?include_quality=false&compact=true&since="


@pytest.fixture
def world(tmp_path):
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, community_enabled=False, plex_url="http://p:32400", plex_token="t", libraries=["1"],
                          auto_new_media=False)
    service = Service(store)
    service.items = {str(i): PlexItem(str(i), f"Secret film {i}", 2020, "movie", [f"/m/{i}.mkv"], imdb=f"tt{i}") for i in range(6)}
    service.scan = lambda: 6
    service.index_loaded = True
    service._ensure_worker = lambda: None
    for k, st in {"0": dict(status="ready", notes=12, unchecked=2), "1": dict(status="ready", notes=3, unchecked=0),
                  "2": dict(status="no-subs"), "3": dict(status="error"), "4": dict(status="queued")}.items():
        store.set_state(k, **st)
    return store, service, TestClient(create_app(store, service))


def test_status_has_counts_and_no_titles(world):
    store, service, web = world
    store.update_settings(ui_password_hash="x")  # readable with a password set: it says nothing private
    r = web.get("/api/v1/status")
    assert {k: r.json()[k] for k in ("titles", "with_facts", "facts", "unchecked", "need_subtitles", "failed", "in_progress", "ok")} == {
        "titles": 6, "with_facts": 2, "facts": 15, "unchecked": 2, "need_subtitles": 1, "failed": 1, "in_progress": 1, "ok": True}
    assert "Secret" not in r.text and "http" not in r.text
    service.scan_errors = {"plex": "Sign in to http://p:32400 again"}
    r = web.get("/api/v1/status")
    assert r.json()["ok"] is False and "32400" not in r.text


def test_only_changed_rows_are_sent(world):
    store, service, web = world
    first = web.get(LIST).json()
    assert len(first["items"]) == 6
    again = web.get(LIST + first["mark"]).json()
    assert again["changed"] == [] and "items" not in again
    store.set_state("2", status="ready", notes=4)
    one = web.get(LIST + again["mark"]).json()
    assert [r["rating_key"] for r in one["changed"]] == ["2"] and one["changed"][0]["state"]["notes"] == 4
    # another page still holding the older answer hears of it too
    assert [r["rating_key"] for r in web.get(LIST + first["mark"]).json()["changed"]] == ["2"]
    assert web.get(LIST + one["mark"]).json()["changed"] == []


@pytest.mark.parametrize("change", ["added", "removed", "renamed", "another start", "nonsense"])
def test_the_whole_list_when_rows_moved(world, change):
    store, service, web = world
    mark = web.get(LIST).json()["mark"]
    if change == "added":
        service.items["9"] = PlexItem("9", "New", 2021, "movie", [], imdb="tt9")
    elif change == "removed":
        del service.items["3"]
    elif change == "renamed":
        service.items["3"].title = "Aardvark"
    else:
        mark = "ffff-1" if change == "another start" else mark.split("-")[0] + "-²"
    r = web.get(LIST, params=None if change != "nonsense" else {"include_quality": False, "compact": True, "since": mark}) \
        if change == "nonsense" else web.get(LIST + mark)
    assert len(r.json()["items"]) == len(service.items), json.dumps(r.json())[:200]
    if change in ("added", "removed", "renamed"):
        assert web.get(LIST + r.json()["mark"]).json()["changed"] == []
