"""Facts are only ever written at times something vouches for. A title whose subtitles are gone, or can't be read just
now, keeps the files it has, and is looked at again."""

import re

import pytest

from factrack import media
from factrack.srt import read_srt
from factrack.web import app as appmod
from test_leftovers import Home


@pytest.fixture
def home(tmp_path):
    """Two films whose copies run 12 seconds behind the community's times."""
    home = Home(tmp_path)
    for n in (1, 2):
        _subtitles(home, n)
    home.day()
    assert _starts(home, 1) == [13_000]
    return home


def _subtitles(home, n, later_s=12):
    home.film(n).with_name(f"Film {n}.en.srt").write_text(
        f"1\n00:00:{1 + later_s:02d},000 --> 00:00:{3 + later_s:02d},000\nHello there.\n\n"
        f"2\n00:01:{later_s:02d},000 --> 00:01:{2 + later_s:02d},000\nGoodbye.\n", encoding="utf-8")


def _starts(home, n, code="zxx"):
    return [c.start_ms for c in read_srt(home.film(n).with_name(f"Film {n}.{code}.srt"))]


def _lose(home, n):
    home.film(n).with_name(f"Film {n}.en.srt").unlink()


def test_a_display_change_never_moves_facts_to_times_nothing_vouches_for(home):
    """Its subtitles were deleted, then How many facts was changed: the facts were written again at the community's own
    times, 12 seconds early on this copy, and the title still said it was ready."""
    _lose(home, 1)
    home.set(sub_prefix="* ")
    assert _starts(home, 1) == [13_000]
    assert "* A fact" in home.film(2).with_name("Film 2.zxx.srt").read_text(encoding="utf-8")
    state = home.state(1)
    assert state["status"] == "no-subs" and "still show in your player" in state["message"]
    _subtitles(home, 1, 20)  # they are back, and timed better
    home.day()
    assert home.state(1)["status"] == "ready" and _starts(home, 1) == [21_000]
    assert "* A fact" in home.film(1).with_name("Film 1.zxx.srt").read_text(encoding="utf-8")


def test_a_video_replaced_without_subtitles_is_noticed_after_a_display_change(home):
    """The change noted the new video as the one its facts were fitted to, so no check looked at it again."""
    _lose(home, 1)
    home.film(1).write_bytes(b"another copy of the video")
    home.set(notes_level="heavy")
    home.day()
    assert home.state(1)["status"] == "no-subs"


def test_saving_a_fact_keeps_the_times_of_a_title_that_lost_its_subtitles(home):
    _lose(home, 1)
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
    state = home.svc.send(key)
    assert state["status"] == "no-subs" and "still show in your player" in state["message"]
    assert _starts(home, 1) == [13_000]


def test_an_update_keeps_the_times_of_a_title_that_lost_its_subtitles(home):
    _lose(home, 1)
    home.store.flush_state()
    (home.store.root / "subtitle-format").write_text("older\n")
    home.boot()
    home.svc.scan()
    home.idle()
    assert _starts(home, 1) == [13_000]


def test_subtitles_that_could_not_be_read_just_now_are_tried_again(home, monkeypatch):
    """The disk they are on didn't answer for a moment. That read as "no subtitles", and in media folders nothing
    looked again until the video itself changed."""
    _lose(home, 1)
    asked = []
    monkeypatch.setattr(media.shutil, "which", lambda name: name)
    monkeypatch.setattr(media, "_subtitle_streams", lambda video: [
        {"index": 2, "codec_name": "subrip", "tags": {"language": "eng"}}])

    def extract(video, stream, dest, progress=None):
        asked.append(video.name)
        if len(asked) == 1:
            raise OSError(5, "Input/output error")
        dest.write_text("1\n00:00:05,000 --> 00:00:07,000\nHello there.\n\n2\n00:01:04,000 --> 00:01:06,000\nGoodbye.\n")
    monkeypatch.setattr(media, "extract_stream", extract)
    home.day()
    state = home.state(1)
    assert _starts(home, 1) == [13_000] and "couldn't be read" in state["message"], state
    home.day()
    assert home.state(1)["status"] == "ready" and _starts(home, 1) == [5_000]


def test_a_video_that_can_never_be_read_is_not_tried_for_ever(home):
    """(The stand-in videos are damaged ones to FFmpeg.)"""
    _lose(home, 1)
    home.day()
    message = home.state(1)["message"]
    assert "tries again by itself" in message and "Put an English .srt file next to the video" in message
    home.day()
    home.day()
    assert "tries again" not in home.state(1)["message"]
    home.svc.scan()
    assert appmod.run_scheduled(home.store, home.svc) == []
    _subtitles(home, 1)
    home.day()
    assert home.state(1)["status"] == "ready" and not home.state(1).get("unread")
