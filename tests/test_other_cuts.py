"""A subtitle file from another cut of the film, or from another film, next to a video that has subtitles of its own.
Those say when each line really appears, so no fact may come at a time they speak against."""

import json
import random
import shutil
from types import SimpleNamespace

import pytest

from factrack import linetimes, media
from factrack import service as service_module
from factrack.config import Store
from factrack.service import Service
from factrack.srt import format_time, read_srt
from test_leftovers import Home

MIN = 60_000


def film(seed, minutes=100, each=(1_500, 7_000)):
    rng, out, t = random.Random(seed), [], 40_000
    while t < minutes * MIN:
        out.append(t)
        t += rng.randint(*each) + (rng.randint(15_000, 60_000) if rng.random() < 0.03 else 0)
    return out


def loosely(times, seed):
    """As a disc's own track has them: not every line, and up to 0.3 s off."""
    rng = random.Random(seed)
    return sorted(t + rng.randint(-300, 300) for t in times if rng.random() > 0.25)


def srt(times, say="Line {}."):
    return "".join(f"{i}\n{format_time(t)} --> {format_time(t + 900)}\n{say.format(t)}\n\n" for i, t in enumerate(times, 1))


def wrong(fit, truth):
    """(lines placed over half a second off, lines of scenes the video has that got no place). truth: file time -> video
    time, None for a line the video lacks."""
    off = lost = 0
    for t, real in truth.items():
        moved = linetimes.moved_by(fit, t)
        if moved is None:
            lost += real is not None
        elif real is None or abs(t + moved - real) > 500:
            off += 1
    return off, lost


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize("cut", [40_000, 3 * MIN, 9 * MIN])
def test_a_scene_the_video_lacks_moves_only_what_comes_after_it(seed, cut):
    """All of one side came out wrong by the length of the scene, and the page said the file was moved to match."""
    lines = film(seed)
    at = 45 * MIN
    truth = {t: t if t < at else None if t < at + cut else t - cut for t in lines}
    fit = linetimes.fit_times(lines, loosely([v for v in truth.values() if v is not None], seed))
    assert linetimes.valid(json.loads(json.dumps(fit)))
    off, lost = wrong(fit, truth)
    assert off <= 6 and lost <= len(lines) * 0.03


@pytest.mark.parametrize("seed", range(4))
def test_a_scene_only_the_video_has_moves_only_what_comes_after_it(seed):
    lines = film(seed)
    truth = {t: t + 5_000 if t < 30 * MIN else t + 5_000 + 4 * MIN if t < 70 * MIN else t + 5_000 + 6 * MIN for t in lines}
    extra = [t + 5_000 for t in film(seed + 50) if 30 * MIN < t < 34 * MIN]
    fit = linetimes.fit_times(lines, loosely([*truth.values(), *extra], seed))
    assert linetimes.valid(json.loads(json.dumps(fit)))
    off, lost = wrong(fit, truth)
    assert off <= 6 and lost <= len(lines) * 0.03


@pytest.mark.parametrize("rate", [24000 / 25025, 25025 / 24000, 1.001, 0.9945])
def test_a_file_at_another_speed_is_followed_to_the_end(rate):
    """A PAL file's lines are four minutes off at the end of a film. No single difference fits more than seconds of it."""
    lines = film(3)
    truth = {t: round(t * rate) + 2_000 for t in lines}
    fit = linetimes.fit_times(lines, loosely(truth.values(), 3))
    assert fit and wrong(fit, truth) <= (3, len(lines) * 0.02)


def test_a_pal_file_of_another_cut():
    lines, rate = film(5), 25025 / 24000
    truth = {t: round(t * rate) if t < 50 * MIN else None if t < 55 * MIN else round(t * rate) - 5 * MIN for t in lines}
    fit = linetimes.fit_times(lines, loosely([v for v in truth.values() if v is not None], 5))
    off, lost = wrong(fit, truth)
    assert off <= 8 and lost <= len(lines) * 0.03


def test_another_films_lines_never_fit():
    for seed in range(12):
        a, b = film(seed), loosely(film(seed + 100, each=(1_200 + 100 * seed, 5_000)), seed)
        assert linetimes.fit_times(a, b) is None and linetimes.contradicts(a, b)


def test_a_track_with_only_some_of_the_lines_speaks_against_nothing():
    """Signs, the foreign parts, or a track that stops early can't say a whole file is wrong."""
    lines = film(1)
    assert not linetimes.contradicts(lines, film(2)[::40])
    assert not linetimes.contradicts(lines, film(2, minutes=20))
    assert not linetimes.contradicts(lines[:12], film(2))


def test_a_whole_films_file_beside_one_episode_is_told_by_the_episodes_length():
    lines, episode = film(1, minutes=130), film(2, minutes=22)
    assert not linetimes.contradicts(lines, episode)
    assert linetimes.contradicts(lines, episode, 23 * MIN)


# ---- which subtitles a video gets ----

@pytest.fixture
def video(tmp_path, monkeypatch):
    """A film whose own subtitles are pictures, at film(1)'s times."""
    path = tmp_path / "Film.mkv"
    path.write_bytes(b"video")
    monkeypatch.setattr(media, "reference_stream", lambda v: {"index": 2, "codec_name": "hdmv_pgs_subtitle"})
    monkeypatch.setattr(media, "stream_start_times", lambda v, *a: loosely(film(1), 1))
    monkeypatch.setattr(media, "embedded_text_streams", lambda v: [])
    monkeypatch.setattr(media, "video_duration_ms", lambda v: 101 * MIN)
    return path


def test_another_films_file_is_passed_over_for_the_right_one(video, tmp_path):
    bad, good = video.with_name("Film.en.srt"), video.with_name("Film.srt")
    bad.write_text(srt(film(9)), encoding="utf-8")
    with pytest.raises(media.OtherTimes, match="doesn't match this video"):
        media.find_subtitles(video, tmp_path / "cache")
    good.write_text(srt(film(1)), encoding="utf-8")
    for _ in range(2):  # (both answers are remembered)
        assert media.find_subtitles(video, tmp_path / "cache")[0] == good
    assert read_srt(bad)


def test_lines_of_a_scene_this_copy_lacks_are_left_out(video, tmp_path):
    longer = [t if t < 40 * MIN else t + 6 * MIN for t in film(1)] + [t for t in film(30) if 40 * MIN < t < 46 * MIN]
    side = video.with_name("Film.en.srt")
    side.write_text(srt(sorted(longer)), encoding="utf-8")
    before = side.read_bytes()
    path, where = media.find_subtitles(video, tmp_path / "cache")
    assert "to match the video, without" in where and "scenes this copy lacks" in where
    real = film(1)
    assert sum(min(abs(c.start_ms - t) for t in real) > 500 for c in read_srt(path)) <= 6
    assert side.read_bytes() == before


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_webvtt_file_is_checked_too(video, tmp_path):
    side = video.with_name("Film.en.vtt")

    def write(times):
        side.write_text("WEBVTT\n\n" + "".join(
            f"{format_time(t).replace(',', '.')} --> {format_time(t + 900).replace(',', '.')}\nLine.\n\n" for t in times))
    write([t + 9_000 for t in film(1)])
    path, where = media.find_subtitles(video, tmp_path / "cache")
    assert "Film.en.vtt, moved 9.0 s earlier" in where and abs(read_srt(path)[0].start_ms - film(1)[0]) < 200
    write(film(9))
    with pytest.raises(media.OtherTimes):
        media.find_subtitles(video, tmp_path / "cache")


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_clock_that_starts_late_is_taken_off_the_videos_lines(tmp_path, monkeypatch):
    """A disc's .m2ts starts minutes in, and players count from there: matched as they stood, its lines moved a right
    file wrong by that much."""
    report = "605.000,100\n610.500,100\n"
    monkeypatch.setattr(media, "_probe", lambda v: {"format": {"start_time": "600.000"}, "streams": []})
    monkeypatch.setattr(media.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=report, returncode=0))
    assert media.stream_start_times(tmp_path / "Film.m2ts", 1) == [5_000, 10_500]


def test_an_mkv_without_sound_starts_at_zero(tmp_path, monkeypatch):
    """ffprobe gives the first subtitle's time as its start."""
    monkeypatch.setattr(media, "_probe", lambda v: {"format": {"start_time": "3.000"}, "streams": [
        {"index": 0, "codec_type": "video"}, {"index": 1, "codec_type": "subtitle"}]})
    assert media.clock_start_ms(tmp_path / "Film.mkv") == 0
    assert media.clock_start_ms(tmp_path / "Film.ts") == 3_000


# ---- through the server ----

@pytest.fixture
def home(tmp_path, monkeypatch):
    home = Home(tmp_path)
    monkeypatch.setattr(media, "reference_stream", lambda v: {"index": 2, "codec_name": "hdmv_pgs_subtitle"})
    monkeypatch.setattr(media, "stream_start_times", lambda v, *a: film(1))
    return home


def beside(home, times):
    home.film(1).with_name("Film 1.en.srt").write_text(srt(times).replace(f"Line {times[0]}.", "Hello there."), encoding="utf-8")


def facts(home):
    return home.film(1).with_name("Film 1.zxx.srt")


def test_another_films_subtitles_never_time_the_facts(home):
    facts(home).unlink()
    beside(home, film(9))
    theirs = home.film(1).with_name("Film 1.en.srt").read_bytes()
    home.day()
    state = home.state(1)
    assert state["status"] == "no-subs" and "doesn't match this video" in state["message"], state
    assert not facts(home).exists()
    assert home.film(1).with_name("Film 1.en.srt").read_bytes() == theirs


@pytest.mark.parametrize("said, stays", [
    ("the subtitle file Film 1.en.srt. Its times don't match the video's own subtitles, so facts may come at the wrong "
     "moment. A subtitle file made for this release fixes that", False),
    ("the subtitle file Film 1.en.srt", True)])
def test_facts_an_older_version_timed_to_another_films_file_go(home, said, stays):
    """Files timed to subtitles that were right then stay."""
    beside(home, film(1))
    home.day()
    assert facts(home).is_file()
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
    home.svc.store.set_state(key, subtitles=said)
    beside(home, film(9))
    home.svc.send(key)
    state = home.state(1)
    assert facts(home).is_file() is stays and state["status"] == "no-subs"
    assert ("still show in your player" in state["message"]) is stays


@pytest.mark.parametrize("full", [False, True], ids=["room", "settings disk full"])
def test_subtitles_plex_downloaded_are_checked_against_the_videos_own(video, tmp_path, monkeypatch, full):
    svc = Service(Store(tmp_path / "config"))
    if full:
        monkeypatch.setattr(media, "cannot_write", lambda folder: OSError(28, "No space left on device", str(folder)))
    video = video.resolve()
    rows = [dict(title="English", lang="eng", id=str(n), key=f"/s/{n}", ext="srt") for n in (1, 2)]
    sent = {"/s/1": srt(film(9)), "/s/2": srt([t + 20_000 for t in film(1)])}
    px = SimpleNamespace(url="http://plex", item=lambda k: {}, download=lambda k: sent[k].encode(),
                         client=SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(svc, "plex", lambda: px)
    monkeypatch.setattr(service_module, "_files", lambda meta: [str(video)])
    monkeypatch.setattr(service_module, "plex_subtitle_streams", lambda meta, file=None: rows)
    cues, where = svc.file_dialogue(video, "7")
    assert "Plex downloaded" in where and "moved 20.0 s earlier" in where and abs(cues[0].start_ms - film(1)[0]) < 200
    del rows[1]
    with pytest.raises(media.OtherTimes, match="The subtitles Plex downloaded .* don't match"):
        svc.file_dialogue(video, "7")
    assert not full or not list((tmp_path / "config" / "cache").glob("*"))
