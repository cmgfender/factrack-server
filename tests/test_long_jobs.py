"""A long job (Get facts for every title of a big library) stays quick, and is still one title at a time."""
import threading
import time

import httpx
import pytest

from factrack.config import Store
from factrack.service import Service

SRT = "1\n00:00:01,000 --> 00:00:03,000\nHello there.\n\n2\n00:01:00,000 --> 00:01:02,000\nGoodbye.\n"


class SlowRepo:
    """A community that takes a moment to answer, and notes who asked for what at the same time."""

    def __init__(self, titles: int):
        self.asked, self.now, self.most, self.lock, self.down = [], 0, 0, threading.Lock(), False
        self.index = {"format": "factrack-index/0.2", "titles": [{"path": f"movies/tt{n:07}", "notes": 1} for n in range(titles)]}

    def __call__(self, request):
        path = request.url.path
        if path.endswith("/index.json"):
            return httpx.Response(200, json=self.index)
        if not path.endswith("/bundle.json"):
            return httpx.Response(404)
        key = path.split("/dist/")[1].removesuffix("/bundle.json")
        with self.lock:
            self.asked.append(key)
            self.now += 1
            self.most = max(self.most, self.now)
        time.sleep(0.05)
        with self.lock:
            self.now -= 1
        if self.down:
            raise httpx.ConnectError("down", request=request)
        return httpx.Response(200, json={
            "format": "factrack-bundle/0.2", "title": key, "ids": {"imdb": key.split("/")[1]}, "license": "CC-BY-SA-4.0",
            "reference": {"runtime_ms": 100_000}, "official": ["a"],
            "notes": [{"id": "a", "start_ms": 1000, "duration_ms": 5000, "anchor": {"text": "Hello there."}, "lang": "en",
                       "text": f"A fact about {key}.", "origin": "human", "reviewed": True,
                       "sources": [{"name": "x", "url": "https://example.org",
                                    "quote": "a quote that is long enough to count"}]}]})


@pytest.fixture
def library(tmp_path):
    def make(titles: int, known: int):
        for n in range(titles):
            folder = tmp_path / "media" / f"Film {n} (2001) {{imdb-tt{n:07}}}"
            folder.mkdir(parents=True)
            (folder / f"Film {n}.mkv").write_bytes(b"video")
            (folder / f"Film {n}.en.srt").write_text(SRT)
        repo = SlowRepo(known)
        svc = Service(Store(tmp_path / "config"), http_transport=httpx.MockTransport(repo))
        svc.store.update_settings(setup_complete=True, media_roots=[str(tmp_path / "media")],
                                  media_folders=[str(tmp_path / "media")], community_repo="http://repo.test/dist")
        svc.scan()
        return svc, repo
    return make


def _wait(svc, s=30):
    end = time.time() + s
    while (svc.queue.unfinished_tasks or svc.current) and time.time() < end:
        time.sleep(0.01)
    assert not svc.queue.unfinished_tasks


def test_the_next_titles_facts_are_read_while_one_is_worked_on(library):
    svc, repo = library(24, 20)
    order = []
    process = svc.process
    svc.process = lambda key, **k: (order.append(key), process(key, **k))[1]
    svc._recheck_indexes()
    svc.may_have_community_notes("movies/tt0000001")
    keys = list(svc.items)
    for key in keys:
        svc.enqueue(key, "bulk")
    _wait(svc)
    assert order == keys  # one at a time, in their order
    assert sorted(repo.asked) == [f"movies/tt{n:07}" for n in range(20)]  # each once, and only those that have facts
    assert 1 < repo.most <= svc.READ_AHEAD + 1
    assert [svc.store.get_state(k)["status"] for k in keys].count("ready") == 20, svc.store.get_state(keys[0])
    assert not [t for t in threading.enumerate() if t.name == "read-ahead"]


def test_a_community_that_goes_down_in_a_long_job_loses_nothing(library):
    svc, repo = library(12, 12)
    svc.may_have_community_notes("movies/tt0000001")
    repo.down = True
    for key in svc.items:
        svc.enqueue(key, "bulk")
    _wait(svc)
    assert len(repo.asked) <= svc.READ_AHEAD + 1  # then it is left alone for a minute
    assert not [k for k in svc.items if svc.store.get_state(k)["status"] == "ready"]
    repo.down = False
    svc.forget_community(None)
    for key in svc.items:
        svc.enqueue(key, "bulk")
    _wait(svc)
    assert {svc.store.get_state(k)["status"] for k in svc.items} == {"ready"}


def test_the_titles_that_share_a_file_follow_the_library(library, tmp_path):
    svc, _ = library(2, 0)
    show = tmp_path / "media" / "A Show {tvdb-1}"
    show.mkdir()
    video = show / "A Show - S01E01-E02.mkv"
    video.write_bytes(b"video")
    one = next(iter(svc.items.values()))
    assert [k for k, _ in svc.titles_with(one.files)] == [one.rating_key]
    assert svc.titles_with([str(video)]) == []
    svc.scan()
    assert [i.episode for _, i in svc.titles_with([str(video)])] == [1, 2]
    second = next(k for k, i in svc.items.items() if i.episode == 2)
    svc.match_file(second, "tv/tt0000009/s02e06")  # (rebuilds the file's titles in place)
    assert [i.track_key for _, i in svc.titles_with([str(video)])] == ["tv/tt0000009/s02e05", "tv/tt0000009/s02e06"]
