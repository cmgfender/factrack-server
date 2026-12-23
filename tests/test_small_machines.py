"""What keeps the server light on a small machine: few starts of ffprobe, few rewrites of the status file, memory given
back after a job. No network."""

import json
import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from factrack import client, media, service as service_mod
from factrack.config import Store
from factrack.plex import PlexItem


@pytest.fixture
def probed(monkeypatch):
    """ffprobe is asked, but only counted: what it says is `answer`."""
    ran = SimpleNamespace(files=[], answer={"streams": [{"index": 2, "codec_name": "subrip", "tags": {"language": "eng"}}],
                                            "format": {"duration": "5400.5", "start_time": "1.5"}}, code=0)

    def run(cmd, **_):
        ran.files.append(cmd[-1])
        return SimpleNamespace(returncode=ran.code, stdout=json.dumps(ran.answer) if not ran.code else "")

    monkeypatch.setattr(media.subprocess, "run", run)
    monkeypatch.setattr(media.shutil, "which", lambda name: name)
    monkeypatch.setattr(media, "_probes", {})
    return ran


def test_one_look_answers_every_question_about_a_video(tmp_path, probed):
    video = tmp_path / "Film.mkv"
    video.write_bytes(b"1")
    assert media.video_duration_ms(video) == 5_400_500
    assert [s["index"] for s in media.embedded_text_streams(video)] == [2]
    assert media.video_duration_ms(video) == 5_400_500
    assert len(probed.files) == 1


def test_a_replaced_video_is_looked_at_again(tmp_path, probed):
    video = tmp_path / "Film.mkv"
    video.write_bytes(b"1")
    media.video_duration_ms(video)
    probed.answer = {"streams": [], "format": {"duration": "60"}}
    video.write_bytes(b"another cut")
    assert media.video_duration_ms(video) == 60_000 and not media.embedded_text_streams(video)
    assert len(probed.files) == 2


def test_a_video_that_could_not_be_read_is_not_remembered_as_empty(tmp_path, probed):
    video = tmp_path / "Film.mkv"
    video.write_bytes(b"1")
    probed.code = 1  # a network share that hiccuped
    assert media.video_duration_ms(video) is None
    probed.code = 0
    assert media.video_duration_ms(video) == 5_400_500


def test_only_the_last_files_are_remembered(tmp_path, probed):
    for i in range(80):
        (tmp_path / f"{i}.mkv").write_bytes(b"1")
        media.video_duration_ms(tmp_path / f"{i}.mkv")
    assert len(media._probes) == 64


def _writes(store, monkeypatch, seconds):
    """How often state.json is written while a title changes every few ms for that long."""
    count = []
    real = store._write_text
    monkeypatch.setattr(store, "_write_text", lambda path, text: (count.append(path.name), real(path, text)))
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        store.set_state("1", progress=time.monotonic())
        time.sleep(0.005)
    return count.count("state.json")


def test_a_big_status_file_is_written_less_often(tmp_path, monkeypatch):
    monkeypatch.setattr(Store, "STATE_WRITE_S", 0.02)
    small = Store(tmp_path / "small")
    assert _writes(small, monkeypatch, 0.6) > 5
    big = Store(tmp_path / "big")
    monkeypatch.setattr(big, "STATE_BYTES_S", 100)
    big.set_state("1", message="x" * 500)
    big.flush_state()
    assert _writes(big, monkeypatch, 0.6) <= 1  # 5 seconds' worth: at most the one already on its way
    big.flush_state()
    assert json.loads((tmp_path / "big" / "state.json").read_text())  # and nothing is lost when it stops


def test_one_change_after_a_quiet_time_is_saved_at_once(tmp_path, monkeypatch):
    monkeypatch.setattr(Store, "STATE_WRITE_S", 0.02)
    store = Store(tmp_path)
    store._state_size, store._state_written = 10_000_000, time.monotonic() - 3600
    store.set_state("1", status="ready")
    for _ in range(100):
        if (tmp_path / "state.json").exists():
            break
        time.sleep(0.02)
    assert json.loads((tmp_path / "state.json").read_text())


def test_memory_is_given_back_when_the_queue_is_done(tmp_path, monkeypatch):
    store = Store(tmp_path)
    service = service_mod.Service(store)
    given = threading.Event()
    seen = []
    monkeypatch.setattr(service_mod, "_give_back_memory", lambda: (seen.append(service.queue.qsize()), given.set()))
    client._words("a line of dialogue")
    for key in ("1", "2", "3"):
        service.queue.put(key)  # not in the library: looked at and left
    service._ensure_worker()
    assert given.wait(5)
    time.sleep(0.05)
    assert seen == [0]  # once, at the end, not between titles


def test_giving_memory_back_works_on_any_system(monkeypatch):
    client._words("a line of dialogue")
    service_mod._give_back_memory()
    assert client._words.cache_info().currsize == 0
    monkeypatch.setattr(service_mod.ctypes, "CDLL", lambda name: (_ for _ in ()).throw(OSError("no such library")))
    service_mod._give_back_memory()  # not Linux with glibc: nothing to do


def test_the_schema_checker_is_loaded_only_when_a_track_is_checked():
    code = "import sys, factrack.web.app; sys.exit('jsonschema' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], env={**os.environ, "PYTHONPATH": os.getcwd()}).returncode == 0


def test_titles_with_nothing_are_one_line_in_the_log(tmp_path, monkeypatch, caplog):
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, community_url="https://example.org/facts", ai_provider="none")
    service = service_mod.Service(store, http_transport=httpx.MockTransport(lambda r: httpx.Response(200, json={
        "format": "factrack-index/0.2", "titles": [{"path": "movies/tt99"}]})))
    for i in range(5):
        (tmp_path / f"{i}.mkv").write_bytes(b"1")
    service.items = {str(i): PlexItem(str(i), f"Film {i}", 2020, "movie", [str(tmp_path / f"{i}.mkv")], imdb=f"tt{i}")
                     for i in range(5)}
    worker = service._ensure_worker
    monkeypatch.setattr(service, "_ensure_worker", lambda: None)  # all in the queue before it starts
    caplog.set_level("INFO", logger="factrack")
    done = threading.Event()
    monkeypatch.setattr(service_mod, "_give_back_memory", done.set)
    for key in ("0", "1", "2", "3"):
        service.enqueue(key, "bulk-community")
    service.enqueue("4", "manual")  # the one you asked for yourself keeps its lines
    worker()
    assert done.wait(5)
    lines = [r.getMessage() for r in caplog.records]
    assert {store.get_state(str(i))["status"] for i in range(5)} == {"missing"}
    assert "Titles looked at that have no facts yet: 4" in lines
    assert not [x for x in lines if x.startswith(("Film 0", "Film 1", "Film 2", "Film 3"))]
    assert [x for x in lines if x.startswith("Film 4") and "starting" in x]
