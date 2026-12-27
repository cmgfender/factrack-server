"""Stop the AI, in the Library: a long job started by mistake goes on without spending anything more."""

import threading

import httpx
import pytest

from test_leftovers import Home


@pytest.fixture
def home(tmp_path):
    """Two films the community has, and three it doesn't, in the queue behind one the AI is writing about."""
    h = Home(tmp_path)
    for n in (3, 4, 5):
        folder = h.media / f"Film {n} (2003) {{imdb-tt000000{n}}}"
        folder.mkdir()
        (folder / f"Film {n}.mkv").write_bytes(b"video")
        (folder / f"Film {n}.en.srt").write_bytes(h.film(1).with_name("Film 1.en.srt").read_bytes())
    h.svc.scan()
    h.store.update_settings(ai_provider="gemini", ai_api_key="k", ai_when="new")
    h.asked, h.writing, h.go_on = [], threading.Event(), threading.Event()

    def llm():
        h.asked.append(h.svc.items[h.svc.current].title)
        h.writing.set()
        assert h.go_on.wait(20)
        raise httpx.ConnectError("no AI here")

    h.svc.llm_factory = llm
    yield h
    h.go_on.set()


def _key(home, n):
    return next(k for k, i in home.svc.items.items() if i.title == f"Film {n}")


def test_the_rest_of_a_long_job_goes_on_without_the_ai(home):
    assert home.c.get("/api/ui/items").json()["ai_waiting"] == 0
    assert home.c.post("/api/ui/run-missing").json()["queued"] == 3
    assert home.writing.wait(10)
    home.svc.enqueue(_key(home, 1), "regenerate")
    answer = home.c.get("/api/ui/items?compact=true&include_quality=false&since=").json()
    assert answer["ai_waiting"] == 3
    assert home.c.post("/api/ui/stop-ai").json() == {"stopped": 3, "by_itself": True}
    answer = home.c.get(f"/api/ui/items?compact=true&include_quality=false&since={answer['mark']}").json()
    assert answer["ai_waiting"] == 0 and answer["queue"] == 3  # (they still get what the community has)
    home.go_on.set()
    home.idle()
    assert len(home.asked) == 1
    assert home.state(1)["status"] == "ready" and "Film 1.zxx.srt" in home.srt()
    left = [home.state(n) for n in (3, 4, 5)]
    assert sorted(s["status"] for s in left) == ["error", "missing", "missing"]
    assert sum("Press Get facts" in s["message"] for s in left) == 2
    home.svc.enqueue(_key(home, 4), "manual")  # pressed again, on purpose
    home.idle()
    assert len(home.asked) == 2


def test_a_restart_doesnt_start_the_ai_again(home):
    home.c.post("/api/ui/run-missing")
    assert home.writing.wait(10)
    home.c.post("/api/ui/stop-ai")
    waiting = [home.store.get_state(k)["queued_by"] for k in home.svc.queue.next(9)]
    assert waiting == ["bulk-community"] * 2


def test_an_app_waiting_for_facts_still_gets_them(home):
    home.store.update_settings(app_generate=True)
    home.svc.enqueue(_key(home, 3), "bulk")
    assert home.writing.wait(10)
    home.svc.enqueue(_key(home, 4), "app", from_ms=0)
    home.svc.enqueue(_key(home, 5), "bulk")
    assert home.svc.ai_waiting() == 1 == home.svc.stop_ai()
    home.go_on.set()
    home.idle()
    assert home.asked == ["Film 3", "Film 4"]


def test_a_title_the_worker_takes_is_never_left_marked_as_waiting(home):
    """Asked for again at the very moment its turn came, it counted as waiting without being in the queue: it never got
    its turn, and the media server couldn't be changed, until a restart."""
    key = _key(home, 1)
    with home.svc._media_lock:  # (what asking for a title holds)
        home.svc._triggers[key] = "community"
        home.svc.queue.put(key)
        home.svc._ensure_worker()
        threading.Event().wait(0.3)
        assert home.svc._triggers == {key: "community"}
    home.idle()
    assert home.svc._triggers == {}


def test_changing_the_media_server_says_how_to_get_there_sooner(home):
    home.c.post("/api/ui/run-missing")
    assert home.writing.wait(10)
    other = home.root / "other"
    other.mkdir()
    home.store.update_settings(media_roots=[str(home.root)])
    r = home.c.post("/api/ui/folders", json={"folders": [str(other)]})
    assert r.status_code == 409 and "Stop the AI" in r.text
    home.c.post("/api/ui/stop-ai")
    assert "Stop the AI" not in home.c.post("/api/ui/folders", json={"folders": [str(other)]}).text
