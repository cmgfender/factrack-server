"""A server whose clock is wrong: set back while it runs (many start with the wrong time and get the right one a minute
later), or not the same as the media server's."""

import time
from email.utils import formatdate

import httpx
import pytest

from factrack.config import Store
from factrack.jellyfin import MediaServer
from factrack.service import CommunityDown, Service

HOUR = 3600


@pytest.fixture
def clock(monkeypatch):
    now = [time.time()]
    monkeypatch.setattr(time, "time", lambda: now[0])
    return now


class Repo:
    def __init__(self):
        self.down, self.notes, self.asked = False, 1, 0

    def __call__(self, request):
        self.asked += 1
        if self.down:
            raise httpx.ConnectError("no internet yet")
        if request.url.path == "/index.json":
            return httpx.Response(200, json={"format": "factrack-index/0.2",
                                             "titles": [{"path": "movies/tt1", "notes": self.notes}]})
        if request.url.path == "/movies/tt1/bundle.json":
            notes = [{"id": f"n{i}", "start_ms": 1000 * i, "duration_ms": 900, "text": "A fact."} for i in range(self.notes)]
            return httpx.Response(200, json={"format": "factrack-bundle/0.2", "title": "T", "ids": {"imdb": "tt1"},
                                             "reference": {"runtime_ms": 100_000}, "official": [], "notes": notes})
        return httpx.Response(404)


@pytest.fixture
def made(tmp_path):
    store, repo = Store(tmp_path), Repo()
    store.update_settings(setup_complete=True, community_url="https://facts.example")
    return Service(store, http_transport=httpx.MockTransport(repo)), repo


def test_no_internet_and_the_wrong_time_at_the_start(made, clock):
    """Both at once is how a small server without a battery starts. The community was left alone until the old, wrong
    time came round again."""
    service, repo = made
    repo.down = True
    with pytest.raises(CommunityDown):
        service.fetch_community("movies/tt1", "https://facts.example")
    assert service._repo_resting("https://facts.example")
    repo.down = False
    clock[0] -= 2 * HOUR
    assert not service._repo_resting("https://facts.example")
    assert service.fetch_community("movies/tt1", "https://facts.example")["notes"]


def test_what_was_kept_before_the_clock_was_set_back_is_read_again(made, clock):
    service, repo = made
    assert service.index_paths("https://facts.example") and len(service.community_bundle("movies/tt1")["notes"]) == 1
    asked = repo.asked
    clock[0] += 60
    assert service.index_paths("https://facts.example") and repo.asked == asked  # a minute later: kept
    clock[0] -= 2 * HOUR
    repo.notes = 3
    service.index_paths("https://facts.example")
    assert len(service.community_bundle("movies/tt1")["notes"]) == 3


def test_a_media_server_whose_clock_is_behind(clock):
    """Jellyfin five minutes behind: a film it saved a minute ago is older than our last look, by its clock."""
    behind, asked = 300, []

    def answer(request):
        asked.append(request.url.params["MinDateLastSaved"])
        since = time.mktime(time.strptime(asked[-1], "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
        saved = clock[0] - behind - 60
        return httpx.Response(200, json={"Items": [{"Id": "new"}] if saved >= since else []},
                              headers={"date": formatdate(clock[0] - behind, usegmt=True)})
    server = MediaServer("jellyfin", "http://jf:8096", "t", "u", transport=httpx.MockTransport(answer))
    assert server.saved_since(clock[0] - 120) == {"new"} and len(asked) == 2
    behind = 0
    asked.clear()
    assert server.saved_since(clock[0] - 120) == {"new"} and len(asked) == 1  # the same clock: asked once


def test_a_title_waiting_for_its_files_when_the_clock_was_set_back(tmp_path, monkeypatch):
    from factrack.plex import PlexItem
    from factrack.web.app import look_again
    store = Store(tmp_path)
    store.update_settings(setup_complete=True)
    service = Service(store)
    service.items = {"1": PlexItem(rating_key="1", title="T", year=2000, kind="movie", files=["/media/a.mkv"], imdb="tt1")}
    asked = []
    monkeypatch.setattr(service, "scheduled_no_subs_same", lambda *a: False)
    monkeypatch.setattr(service, "enqueue_if_current", lambda item, by: asked.append(by) or True)
    store.set_state("1", status="no-subs", queued_by="new", started=1e9 + 2 * HOUR)
    assert look_again(store, service, {}, now=lambda: 1e9) == ["1"]
    store.set_state("1", started=1e9 - 13 * HOUR)
    assert look_again(store, service, {}, now=lambda: 1e9) == []  # half a day is long enough
