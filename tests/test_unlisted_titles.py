"""Titles nobody has facts for: no video is read for them, and what the community has comes first. No network."""

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from factrack import service as service_module
from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import Service
from factrack.web.app import create_app, run_scheduled

NOTE = {"id": "n1", "start_ms": 5000, "duration_ms": 8000, "lang": "en", "text": "A fact.", "category": "production",
        "anchor": {"text": "Hello there, friend.", "cue_start_ms": 5000}, "origin": "human", "reviewed": True,
        "sources": [{"name": "S", "url": "https://example.org/a", "quote": "A fact."}]}


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Three films on disk; the community lists only the last."""
    media = tmp_path / "media"
    items = {}
    for i in ("1", "2", "3"):
        video = media / f"Film {i} (2020)" / f"Film {i} (2020).mkv"
        video.parent.mkdir(parents=True)
        video.write_bytes(b"0" * 2000)
        items[i] = PlexItem(i, f"Film {i}", 2020, "movie", [str(video)], imdb=f"tt{i}")
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, community_url="https://example.org/notes", media_roots=[str(media)])
    requests = []

    def web(request):
        requests.append(request.url.path)
        if request.url.path.endswith("/index.json"):
            return httpx.Response(200, json={"format": "factrack-index/0.2", "titles": [{"path": "movies/tt3"}]})
        if request.url.path.endswith("/movies/tt3/bundle.json"):
            return httpx.Response(200, json={"format": "factrack-bundle/0.2", "title": "Film 3", "ids": {"imdb": "tt3"},
                                             "official": ["n1"], "notes": [NOTE]})
        return httpx.Response(404)

    service = Service(store, http_transport=httpx.MockTransport(web))
    service.items = items
    service.scan = lambda: len(items)
    service._ensure_worker = lambda: None
    looked = []

    def find(video, *args, **kwargs):
        looked.append(Path(video).name)
        raise service_module.NoSubtitles("No English text subtitles found.")
    monkeypatch.setattr(service_module, "find_dialogue", find)
    return store, service, looked, requests


@pytest.mark.parametrize("trigger", ["manual", "new", "nightly", "community"])
def test_no_facts_and_no_ai_reads_no_video(world, trigger):
    store, service, looked, _ = world
    state = service.process("1", trigger=trigger)
    assert looked == []
    assert state["status"] == "missing"
    assert "Nobody has added this title" in state["message"] and "subtitles" not in state["message"]
    service.process("3", trigger=trigger)  # the community has this one: its subtitles are needed
    assert looked


def test_ai_that_may_not_write_now_reads_no_video(world):
    store, service, looked, _ = world
    store.update_settings(ai_provider="anthropic", ai_api_key="k", ai_when="ask")
    assert service.process("1", trigger="new")["status"] == "missing"
    assert looked == []
    service.process("1", trigger="manual")  # a pressed button: the AI may write, and needs the dialogue
    assert looked


@pytest.mark.parametrize("case", ["offline", "no index", "saved here"])
def test_looks_the_full_way_when_unsure(world, case):
    store, service, looked, _ = world
    if case == "saved here":
        store.save_track("movies/tt1", {"title": "Film 1", "notes": [NOTE]})
    else:
        service.http_transport = httpx.MockTransport(lambda r: httpx.Response(503 if case == "offline" else 404))
    service.process("1", trigger="community")
    assert looked


def test_first_scheduled_check_without_ai_queues_only_what_the_community_has(world):
    store, service, _, _ = world
    assert store.settings.ai_when == "new" and store.settings.ai_provider == "none"  # as a new install has them
    assert run_scheduled(store, service) == ["3"]
    assert store.get_state("1")["status"] == "missing"


def test_get_facts_for_every_title_starts_with_community_matches(world):
    store, service, _, _ = world
    client = TestClient(create_app(store, service), client=("192.168.1.50", 5000), base_url="http://192.168.1.10:8642")
    assert client.post("/api/ui/run-missing").json()["queued"] == 3
    assert list(service.queue.queue) == ["3", "1", "2"]


def test_repositories_are_read_over_one_kept_client(world):
    store, service, _, _ = world
    with service._repo_client() as first, service._repo_client() as again:
        assert first is again
    service.http_transport = httpx.MockTransport(lambda r: httpx.Response(404))
    with service._repo_client() as other:
        assert other is not first
