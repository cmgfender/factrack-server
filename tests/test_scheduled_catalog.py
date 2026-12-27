"""Scheduled catalog lookups and interrupted retries. No video files or network required."""

import time

import httpx
import pytest

from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import Service
from factrack.web.app import run_scheduled


def setup_library(tmp_path, count=2):
    store = Store(tmp_path)
    store.update_settings(setup_complete=True, nightly_scan=True, ai_when="ask", ai_provider="anthropic",
                          community_url="https://example.org/notes")
    requests = []

    def respond(request):
        requests.append(request.url.path)
        return httpx.Response(200, json={"format": "factrack-index/0.2", "titles": [{"path": "movies/tt1"}]})

    service = Service(store, http_transport=httpx.MockTransport(respond))
    service.items = {str(i): PlexItem(str(i), "Film", 2020, "movie", ["/media/Film.mkv"], imdb=f"tt{i}")
                     for i in range(1, count + 1)}
    service.scan = lambda: len(service.items)
    service._ensure_worker = lambda: None
    return store, service, requests


@pytest.mark.parametrize("policy", ["ask", "play"])
def test_schedule_skips_extraction_for_catalog_misses(tmp_path, policy):
    store, service, requests = setup_library(tmp_path, 120)
    store.update_settings(ai_when=policy)
    store.set_state("2", status="missing")
    store.set_state("3", status="new", message="Stopped by a restart.")
    store.save_track("movies/tt4", {"notes": []})
    store.save_layer("movies/tt5", {"hidden": ["a"]})  # (a community fact hidden here, of a title it no longer lists)
    store.set_state("6", status="no-subs")
    store.set_state("7", status="error")
    assert run_scheduled(store, service) == ["1", "4", "6", "7"]
    assert requests == ["/notes/index.json"]
    assert service.queue.qsize() == 4
    for key in set(service.items) - set(service._triggers):
        state = store.get_state(key)
        assert state["status"] == "missing" and state["progress"] == 1
        assert "subtitles" in state["message"].lower()
        assert ("Get facts" in state["message"]) == (policy == "ask")
    assert not run_scheduled(store, service)
    service.enqueue("2", "manual")
    assert service._triggers["2"] == "manual"
    assert store.get_state("2")["status"] == "queued"


def test_schedule_does_not_rule_out_new_notes_or_other_repositories(tmp_path):
    store, service, _ = setup_library(tmp_path)
    assert run_scheduled(store, service) == ["1"]
    store.update_settings(community_extra=[{"url": "https://extra.example.org"}])
    service.index_paths = lambda url: {"movies/tt2"} if "extra" in url else set()
    assert run_scheduled(store, service) == ["2"]


def test_schedule_opens_no_video_when_only_this_servers_own_facts_show(tmp_path):
    store, service, requests = setup_library(tmp_path)
    store.update_settings(community_enabled=False)
    store.save_track("movies/tt2", {"notes": []})
    assert run_scheduled(store, service) == ["2"] and not requests
    assert store.get_state("1")["status"] == "missing"


@pytest.mark.parametrize("case", ["automatic", "offline", "unindexed", "unmatched", "local"])
def test_schedule_falls_back_to_the_worker(tmp_path, case):
    store, service, _ = setup_library(tmp_path)
    if case == "automatic":
        store.update_settings(ai_when="new")
    elif case == "offline":
        service.http_transport = httpx.MockTransport(lambda r: httpx.Response(503))
    elif case == "unindexed":
        store.update_settings(community_extra=[{"url": "https://extra.example.org"}])
        service.index_paths = lambda url: None if "extra" in url else set()
    elif case == "unmatched":
        service.items["2"].imdb = None
    else:
        store.save_track("movies/tt2", {"notes": []})
    assert run_scheduled(store, service) == ["1", "2"]


def test_schedule_does_not_overwrite_a_button_press_during_catalog_lookup(tmp_path):
    store, service, _ = setup_library(tmp_path)

    def index(url):
        service.enqueue("2", "manual")
        return set()

    service.index_paths = index
    assert run_scheduled(store, service) == []
    assert service._triggers == {"2": "manual"}
    assert store.get_state("2")["status"] == "queued"


@pytest.mark.parametrize("status", ["no-subs", "error"])
def test_restart_keeps_subtitle_and_error_retries_eligible(tmp_path, status):
    store, service, _ = setup_library(tmp_path)
    store.set_state("2", status=status)
    service.enqueue("2", "nightly")
    store.set_state("2", status="working", progress=.2, live={"step": 1})
    store.flush_state()
    again = Service(Store(tmp_path))
    state = again.store.get_state("2")
    assert state["status"] == status and state["live"] is None
    assert "2" not in again._resume
    again.items = service.items
    again._ensure_worker = lambda: None
    again.scan = lambda: 2
    again.index_paths = lambda url: set()
    assert run_scheduled(again.store, again) == ["2"]


def test_unavailable_refresh_cannot_rule_out_a_title(tmp_path):
    store, service, _ = setup_library(tmp_path)
    url = store.settings.community_url
    assert service.index_paths(url) == {"movies/tt1"}
    service._index[url] = (0, service._index[url][1])
    service.http_transport = httpx.MockTransport(lambda r: httpx.Response(404))
    assert run_scheduled(store, service) == ["1", "2"]


def test_scheduled_check_respects_cached_notes(tmp_path):
    store, service, _ = setup_library(tmp_path)
    service._community[(store.settings.community_url, "movies/tt2")] = (time.time(), {"notes": [1]}, "old")
    assert run_scheduled(store, service) == ["1", "2"]


def test_unlisted_title_is_checked_when_notes_arrive(tmp_path):
    store, service, _ = setup_library(tmp_path)
    assert run_scheduled(store, service) == ["1"]
    assert store.get_state("2")["status"] == "missing"
    service._index.clear()
    service.http_transport = httpx.MockTransport(lambda r: httpx.Response(200, json={
        "format": "factrack-index/0.2", "titles": [{"path": "movies/tt2"}]}))
    assert run_scheduled(store, service) == ["2"]


def test_a_library_switch_during_index_request_leaves_the_new_library_alone(tmp_path):
    store, service, _ = setup_library(tmp_path)

    def switch(url):
        service.change_media("plex", server_id="different", plex_url="http://other", plex_token="t")
        service.items = {"1": PlexItem("1", "Other", 2020, "movie", ["/other.mkv"], imdb="tt3")}
        return {"movies/tt1"}

    service.index_paths = switch
    assert run_scheduled(store, service) == []
    assert not service._triggers and not store.get_state("1")


def test_default_without_a_provider_explains_how_to_get_notes(tmp_path):
    store, service, _ = setup_library(tmp_path)
    store.update_settings(ai_provider="none")
    assert run_scheduled(store, service) == ["1"]
    assert "set up an AI" in store.get_state("2")["message"]


def test_previous_failure_reason_survives_an_interrupted_retry(tmp_path):
    store, service, _ = setup_library(tmp_path)
    store.set_state("2", status="no-subs", message="Add a full SRT.")
    service.enqueue("2", "nightly")
    store.flush_state()
    assert Service(Store(tmp_path)).store.get_state("2")["message"] == "Add a full SRT."


@pytest.mark.parametrize("status", ["ready", "empty", "no-subs", "error"])
def test_community_only_schedule_cannot_start_generation(tmp_path, status):
    store, service, _ = setup_library(tmp_path)
    store.update_settings(nightly_scan=False, community_updates=True, ai_when="new")
    store.set_state("2", status=status, community_ids=["removed"])
    service.copy_changed = lambda key, item, names=None: False
    assert run_scheduled(store, service) == ["2"]
    assert service._triggers == {"2": "community"}


def test_community_update_never_generates_when_the_last_note_is_removed(tmp_path):
    store, service, _ = setup_library(tmp_path)
    store.update_settings(ai_when="new")
    store.set_state("2", status="ready", community_ids=["removed"])
    service.copy_changed = lambda key, item, names=None: False
    assert run_scheduled(store, service) == ["1", "2"]
    assert service._triggers == {"1": "nightly", "2": "community"}


@pytest.mark.parametrize("status", ["error", "no-subs"])
def test_community_retry_during_an_outage_preserves_the_issue(tmp_path, status):
    store, service, _ = setup_library(tmp_path)
    store.update_settings(nightly_scan=False)
    store.set_state("2", status=status)
    assert run_scheduled(store, service) == ["2"]
    service.community_answered = lambda key: False
    result = service.check_community("2")
    assert result["status"] == status and "nothing was changed" in result["message"]


def test_community_check_does_not_initialize_a_provider(tmp_path):
    store, service, _ = setup_library(tmp_path)
    store.update_settings(community_updates=True, ai_when="new", nightly_scan=False)
    store.set_state("2", status="no-subs")
    service.local_videos = lambda item: [tmp_path / "film.mkv"]
    service.dialogue = lambda *args: ([object()], "fixture")
    service.community_bundle = lambda *args: None
    service.llm_factory = lambda: pytest.fail("The community check initialized a paid provider")
    assert run_scheduled(store, service) == ["2"]
    assert service._triggers["2"] == "community"
    assert service.check_community("2")["status"] == "missing"


def test_a_long_job_goes_on_after_a_restart_in_the_same_order(tmp_path):
    store, service, _ = setup_library(tmp_path)
    for key, trigger in (("2", "bulk"), ("1", "bulk")):
        service.enqueue(key, trigger)
    store.flush_state()

    def restart():
        again = Service(Store(tmp_path))
        again._ensure_worker = lambda: None
        assert {again.store.get_state(k)["status"] for k in "12"} == {"new"}  # nothing runs before the library is read
        with again._scan_lock:
            again._apply_scan(["plex"], [], dict(service.items), {})
        return again
    again = restart()
    assert [again.queue.get_nowait() for _ in range(2)] == ["2", "1"]
    assert again._triggers == {"1": "bulk", "2": "bulk"}
    again.store.set_state("2", status="working")  # what was being made when it went down waits for the next check
    again.store.flush_state()
    again = restart()
    assert again._triggers == {"1": "bulk"} and "next scheduled check" in again.store.get_state("2")["message"]
    service.enqueue("1", "app")  # a player that asked then isn't waiting any more
