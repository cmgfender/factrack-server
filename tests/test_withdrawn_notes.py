"""The library must distinguish a confirmed catalog change from a failed refresh."""

import httpx

from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import Service
from factrack.web.app import run_scheduled


def library(tmp_path):
    store = Store(tmp_path / "cfg")
    store.update_settings(setup_complete=True, ai_when="ask", community_url="https://example.org/notes")
    video = tmp_path / "Film.mkv"
    video.touch()
    item = PlexItem("1", "Film", 2026, "movie", [str(video)], imdb="tt1", source="files")
    dialog = video.with_suffix(".en.srt")
    dialog.write_text("1\n00:00:01,000 --> 00:00:03,000\nHello there.\n")
    side = video.with_suffix(".zxx.srt")
    side.write_bytes(b"An earlier export edited by the owner")
    store.set_state("1", status="ready", notes=4, available=6, unchecked=2, origin="community", sidecar=str(side),
                    sync={"notes": 4}, community_ids=["old"], community_print="old")
    service = Service(store, http_transport=httpx.MockTransport(lambda req: httpx.Response(200, json={
        "format": "factrack-index/0.2", "titles": []})))
    service.items["1"] = item
    service.scan = lambda: 1
    service._ensure_worker = lambda: None
    service.dialogue = lambda *args: ([object()], "fixture")
    return store, service, side


def assert_missing(state):
    assert state["status"] == "missing"
    assert state["notes"] == state["available"] == state["unchecked"] == 0
    assert not state["origin"] and not state["sync"]
    assert not state["community_ids"] and not state["community_print"]
    assert state["progress"] == 1 and state["live"] is None
    assert "earlier" in state["message"].lower()


def test_withdrawal_clears_counts_and_preserves_existing_subtitles(tmp_path):
    store, svc, side = library(tmp_path)
    original = side.read_bytes()
    assert_missing(svc.check_community("1"))
    assert not run_scheduled(store, svc)
    assert_missing(store.get_state("1"))
    assert side.read_bytes() == original
    store.flush_state()
    assert_missing(Store(store.root).get_state("1"))


def test_schedule_corrects_old_missing_status_with_a_stale_count(tmp_path):
    store, svc, _ = library(tmp_path)
    store.set_state("1", status="missing")
    assert not run_scheduled(store, svc)
    assert_missing(store.get_state("1"))


def test_outage_keeps_previous_status_and_counts(tmp_path):
    store, svc, side = library(tmp_path)
    svc.community_answered = lambda key: False
    original = side.read_bytes()
    svc.enqueue("1", "community")
    state = svc.check_community("1")
    assert state["status"] == "ready" and state["notes"] == 4 and state["unchecked"] == 2
    assert side.read_bytes() == original


def test_an_outage_after_a_withdrawal_does_not_revive_old_subtitles(tmp_path):
    store, svc, _ = library(tmp_path)
    store.set_state("1", status="missing", notes=0)
    svc.community_answered = lambda key: False
    svc.enqueue("1", "community")
    assert svc.check_community("1")["status"] == "missing"


def test_new_catalog_miss_does_not_claim_a_previous_export(tmp_path):
    store, svc, _ = library(tmp_path)
    svc.items["2"] = PlexItem("2", "New", 2026, "movie", ["/media/New.mkv"], imdb="tt2")
    assert svc.scheduled_index_miss(svc.items["2"])
    assert "earlier" not in store.get_state("2")["message"].lower()


def test_opening_a_title_after_the_last_note_is_removed_is_a_community_check(tmp_path):
    from fastapi.testclient import TestClient
    from factrack.srt import read_srt
    from factrack.web.app import create_app

    store, svc, side = library(tmp_path)
    store.update_settings(ai_when="new", nightly_scan=False, community_updates=True)
    svc.dialogue = lambda video, *args: (read_srt(video.with_suffix(".en.srt")), "fixture")
    calls = []
    svc.llm_factory = lambda: calls.append("provider")
    client = TestClient(create_app(store, svc, background=False))
    original = side.read_bytes()
    assert client.get("/api/ui/items/1").status_code == 200
    assert svc._triggers == {"1": "community"}
    assert_missing(svc.check_community("1"))
    assert not calls and side.read_bytes() == original


def test_opening_a_title_with_community_updates_off_does_not_queue_work(tmp_path):
    from fastapi.testclient import TestClient
    from factrack.web.app import create_app

    store, svc, _ = library(tmp_path)
    store.update_settings(ai_when="new", community_updates=False)
    client = TestClient(create_app(store, svc, background=False))
    assert client.get("/api/ui/items/1").status_code == 200
    assert not svc._triggers and store.get_state("1")["notes"] == 4
