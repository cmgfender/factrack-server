"""Facts are only ever written at times something vouches for. A title whose subtitles are gone, or can't be read just
now, keeps the files it has, and is looked at again."""

import os
import re
import time

import pytest

from factrack import media
from factrack import service as service_module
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


def test_one_of_two_copies_that_lost_its_subtitles_keeps_its_times(home):
    """A film kept as 1080p and 4K, each with its own subtitles, and the first copy's are deleted."""
    folder = home.film(1).parent
    for name, later in (("1080p", 12), ("2160p", 20)):
        (folder / f"Film 1 - {name}.mkv").write_bytes(name.encode())
        _subtitles(home, 1, later)
        (folder / "Film 1.en.srt").rename(folder / f"Film 1 - {name}.en.srt")
    (folder / "Film 1.mkv").unlink()
    home.day()
    starts = lambda name: [c.start_ms for c in read_srt(folder / f"Film 1 - {name}.zxx.srt")]
    assert (starts("1080p"), starts("2160p")) == ([13_000], [21_000])
    (folder / "Film 1 - 1080p.en.srt").unlink()
    home.set(sub_prefix="* ")
    assert (starts("1080p"), starts("2160p")) == ([13_000], [21_000])
    assert "* A fact" in (folder / "Film 1 - 2160p.zxx.srt").read_text(encoding="utf-8")
    home.day()  # and the scheduled check, which sees the subtitles went
    assert (starts("1080p"), starts("2160p")) == ([13_000], [21_000])
    assert home.state(1)["status"] == "ready"


# ---- a title kept in several copies, one of them without subtitles ----

@pytest.fixture
def lengths(monkeypatch):
    """How long each video runs, by its name."""
    known = {}
    monkeypatch.setattr(service_module, "video_duration_ms", lambda video: known.get(video.name))
    return known


def _second_copy(home, name="Film 1 - 4K.mkv", data=b"in 4K"):
    video = home.film(1).with_name(name)
    video.write_bytes(data)
    return video.with_name(f"{video.stem}.zxx.srt")


@pytest.mark.parametrize("length, borrows", [(100_000, True), (101_200, True), (112_000, False), (None, False)])
def test_a_copy_without_subtitles_gets_the_times_of_one_as_long_or_no_facts(home, lengths, length, borrows):
    """It got the community's own times, 12 seconds early here, and nothing said so."""
    lengths |= {"Film 1.mkv": 100_000, "Film 1 - 4K.mkv": length}
    track = _second_copy(home)
    home.day()
    state = home.state(1)
    assert state["status"] == "ready" and _starts(home, 1) == [13_000]
    if borrows:
        assert [c.start_ms for c in read_srt(track)] == [13_000] and "shows none" not in state["message"]
    else:
        assert not track.exists()
        assert "Film 1 - 4K.mkv shows none: it has no English subtitles to time them to" in state["message"]
    home.set(sub_prefix="* ")
    assert track.exists() == borrows and ("shows none" in home.state(1)["message"]) != borrows
    assert appmod.run_scheduled(home.store, home.svc) == []
    (track.parent / "Film 1 - 4K.en.srt").write_bytes(home.film(1).with_name("Film 1.en.srt").read_bytes())
    home.day()
    assert [c.start_ms for c in read_srt(track)] == [13_000] and "shows none" not in home.state(1)["message"]


def test_a_copy_in_parts_without_subtitles_follows_the_same_rule(home, lengths):
    lengths |= {"Film 1.mkv": 100_000, "Film 1 - cd1.mkv": 10_000, "Film 1 - cd2.mkv": 90_000}
    tracks = [_second_copy(home, f"Film 1 - cd{n}.mkv") for n in (1, 2)]
    home.day()
    assert _starts(home, 1) == [13_000]
    assert [c.start_ms for c in read_srt(tracks[1])] == [3_000]
    lengths["Film 1 - cd2.mkv"] = 70_000  # another cut
    tracks[1].with_name("Film 1 - cd2.mkv").write_bytes(b"another one")
    home.day()
    assert not any(t.exists() for t in tracks) and "Film 1 - cd1.mkv shows none" in home.state(1)["message"]


def test_the_times_a_copy_was_given_before_the_update_go(home, lengths):
    lengths |= {"Film 1.mkv": 100_000, "Film 1 - 4K.mkv": 112_000}
    track = _second_copy(home)
    home.day()
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
    home.svc.write_sidecar(track.with_name("Film 1 - 4K.mkv"), home.repo.bundles["movies/tt0000001"], [], rating_key=key)
    assert [c.start_ms for c in read_srt(track)] == [1_000]  # as 0.6.1 did
    home.store.state[key].pop("copies")
    home.day()
    assert not track.exists() and _starts(home, 1) == [13_000]
    assert appmod.run_scheduled(home.store, home.svc) == []


def test_a_copy_that_was_replaced_does_not_keep_the_times_of_the_one_before(home, lengths):
    lengths |= {"Film 1.mkv": 100_000, "Film 1 - 4K.mkv": 105_000}
    track = _second_copy(home)
    dialogue = track.with_name("Film 1 - 4K.en.srt")
    _subtitles(home, 1, 17)
    home.film(1).with_name("Film 1.en.srt").rename(dialogue)
    _subtitles(home, 1)
    home.day()
    starts = lambda: [c.start_ms for c in read_srt(track)] if track.exists() else None
    assert starts() == [18_000]
    dialogue.unlink()
    home.day()
    assert starts() == [18_000]  # its own, from when it had subtitles
    lengths["Film 1 - 4K.mkv"] = 140_000
    _second_copy(home, data=b"another copy altogether")
    home.day()
    assert starts() is None and _starts(home, 1) == [13_000]


# ---- files that change while they are read: finding the subtitles inside a big video takes minutes ----

def _while_reading(monkeypatch, home, n, change):
    """`change()` happens once, while Factrack looks for this film's dialogue."""
    real, left = home.svc.dialogue, [change]

    def dialogue(video, *args, **kwargs):
        try:
            return real(video, *args, **kwargs)
        finally:
            if left and video.name == f"Film {n}.mkv":
                left.pop()()
    monkeypatch.setattr(home.svc, "dialogue", dialogue)


def test_subtitles_that_arrive_while_the_video_is_read_are_noticed(home, monkeypatch):
    """Bazarr saved them in those minutes. The title was noted as looked at with them there, so no later check ever
    looked at them."""
    _lose(home, 1)
    monkeypatch.setattr(media, "_probe", lambda video: {"streams": [], "format": {}})  # (a sound video without any)
    monkeypatch.setattr(media, "_unprobed", set())
    _while_reading(monkeypatch, home, 1, lambda: _subtitles(home, 1, 20))
    home.day()
    assert home.state(1)["status"] == "no-subs"
    home.day()
    assert home.state(1)["status"] == "ready" and _starts(home, 1) == [21_000]


def test_a_video_still_being_copied_is_read_again_once_it_is_whole(home, monkeypatch):
    film = home.film(1)

    def more():
        with open(film, "ab") as f:
            f.write(b"the rest")
        _subtitles(home, 1, 20)
    _subtitles(home, 1, 15)  # (what makes the check look at it)
    _while_reading(monkeypatch, home, 1, more)
    home.day()
    key = next(k for k, i in home.svc.items.items() if i.title == "Film 1")
    assert _starts(home, 1) == [16_000] and home.state(1)["changing"]
    assert appmod.look_again(home.store, home.svc, {}) == [key]  # within minutes, not at 3 AM
    home.idle()
    assert _starts(home, 1) == [21_000]
    for f in film.parent.iterdir():
        os.utime(f, (1e9, 1e9))
    home.day()
    assert not home.state(1).get("changing") and appmod.look_again(home.store, home.svc, {}) == []


@pytest.mark.parametrize("known, copy, stays", [
    (None, (b"x" * 5000, 101_000), False),       # another encode, whose length was never read before
    (None, (b"video.", 100_000), None),          # one byte more of five: too much to tell for a file this small
    (100_000, (b"x" * 5000, 100_400), True),     # the same length: the same cut, saved again
    (100_000, (b"x" * 5000, 112_000), False),    # twelve seconds of logos more
    (100_000, (b"x" * 5000, None), True),        # can't be read, or is still being copied: no telling
])
def test_facts_timed_to_another_copy_go_when_nothing_times_them_to_this_one(home, monkeypatch, known, copy, stays):
    """Radarr saved a better copy under the same name, without English subtitles: the player went on showing the
    facts at the old copy's times, seconds or whole scenes off."""
    monkeypatch.setattr(service_module, "known_duration_ms", lambda video: known)
    home.set(sub_prefix="* ")  # written again, with this copy noted
    data, length = copy
    _lose(home, 1)
    home.film(1).write_bytes(data)
    monkeypatch.setattr(service_module, "video_duration_ms", lambda video: length)
    home.day()
    state = home.state(1)
    assert state["status"] == "no-subs"
    if stays is not None:
        assert home.film(1).with_name("Film 1.zxx.srt").exists() == stays
        assert ("still show in your player" in state["message"]) == stays
    assert _starts(home, 2) == [13_000]
    _subtitles(home, 1, 20)
    home.day()
    assert home.state(1)["status"] == "ready" and _starts(home, 1) == [21_000]


def _written_before_copies_were_noted(home):
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
    home.store.state[key].pop("copies")
    return key


@pytest.mark.parametrize("later, stays", [(7200, False), (600, True), (-86400, True)])
def test_a_copy_replaced_before_the_update_is_told_by_its_time(home, later, stays):
    """0.6.1 left the old copy's facts beside a film replaced by one without subtitles, and noted no copy. A video
    saved hours after its facts were written isn't the one they were timed to; a library copied to a new drive has
    both saved within minutes."""
    track = home.film(1).with_name("Film 1.zxx.srt")
    _written_before_copies_were_noted(home)
    _lose(home, 1)
    home.film(1).write_bytes(b"another copy")
    then = time.time() - 100_000
    for file in (track, home.film(1).with_name("Film 1.mis.srt")):
        os.utime(file, (then, then))
    os.utime(home.film(1), (then + later, then + later))
    home.day()
    assert home.state(1)["status"] == "no-subs" and track.exists() == stays


@pytest.mark.parametrize("back", [False, True])
def test_facts_061_wrote_again_without_subtitles_are_put_right_after_the_update(home, back):
    """0.6.1 wrote a title that had lost its subtitles again at the community's own times when Settings changed, and
    called it ready. Its files are as that left them, so nothing looked at it again."""
    key = _written_before_copies_were_noted(home)
    if not back:
        _lose(home, 1)
    fit = {"notes": 1, "anchored": 0, "hidden": [], "speed": 1, "unchecked": 0}
    home.store.set_state(key, sync=fit, stamp=home.svc.copy_stamp(home.svc.items[key]))
    home.day()
    if back:
        assert home.state(1)["status"] == "ready" and _starts(home, 1) == [13_000]
        assert appmod.run_scheduled(home.store, home.svc) == []
    else:
        assert home.state(1)["status"] == "no-subs" and "still show" not in home.state(1)["message"]
        assert not list(home.film(1).parent.glob("*.zxx.srt")) and not list(home.film(1).parent.glob("*.mis.srt"))
    assert _starts(home, 2) == [13_000]


def test_the_copy_of_a_title_written_before_the_update_is_noted_at_the_next_check(home):
    key = _written_before_copies_were_noted(home)
    assert appmod.run_scheduled(home.store, home.svc) == []
    assert [size for size, _, _ in home.store.get_state(key)["copies"].values()] == [home.film(1).stat().st_size]


def test_a_copy_replaced_after_moving_to_another_media_server_is_still_noticed(home, monkeypatch):
    """What each file was written for is known by its place, whichever server listed it then."""
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
    home.store.state["@jellyfin:jellyfin-1"] = {"copies": dict(home.state(1)["copies"])}
    home.store.set_state(key, copies=None)
    _lose(home, 1)
    home.film(1).write_bytes(b"x" * 5000)
    monkeypatch.setattr(service_module, "video_duration_ms", lambda video: 100_000)
    home.day()
    assert not home.film(1).with_name("Film 1.zxx.srt").exists()
