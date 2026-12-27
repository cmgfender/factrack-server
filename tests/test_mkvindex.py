"""Subtitles inside an .mkv come from its index, the same as reading it all, and only when the index is sure to be whole.

data/subtitles.mkv is made by mkvmerge: a black picture for two minutes and four subtitle tracks (SubRip, SubRip packed
with zlib, ASS, Blu-ray pictures), 40 lines each."""

import random
import shutil
import subprocess
from pathlib import Path

import pytest

from factrack import media, mkvindex, pictures
from factrack.srt import read_srt

FILM = Path(__file__).parent / "data" / "subtitles.mkv"
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def cues(path):
    return [(c.start_ms, c.end_ms, c.text, c.styled) for c in read_srt(path)]


def read_all(video, index, dest):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-map", f"0:{index}", "-f", "srt", str(dest)], check=True)
    return cues(dest)


def test_every_line_with_its_time_and_words():
    for nth in (0, 1):
        got = mkvindex.lines(FILM, nth, 4, text=True)
        assert [(x.start_ms, x.end_ms) for x in got] == [(1000 + 3000 * i, 2500 + 3000 * i) for i in range(40)]
        assert got[0].text == "<i>Où est-il?</i> 0" and got[1].text.splitlines() == ["Two", "lines 1"]
    ass = [x.text for x in mkvindex.lines(FILM, 2, 4, text=True)]
    assert ass[2] == "<i>Up</i> here 2" and ass[4] == ""  # a drawing has no words
    shown = [x.start_ms for x in mkvindex.lines(FILM, 3, 4) if x.size > pictures.CLEAR_BYTES]
    assert shown == [2000 + 3000 * i for i in range(40)]


@needs_ffmpeg
@pytest.mark.parametrize("index", [1, 2, 3])
def test_the_same_as_reading_the_whole_file(tmp_path, monkeypatch, index):
    whole = read_all(FILM, index, tmp_path / "all.srt")
    start = subprocess.Popen
    monkeypatch.setattr(media.subprocess, "Popen", lambda cmd, *a, **k: pytest.fail("read the whole file")
                        if cmd[0] == "ffmpeg" else start(cmd, *a, **k))
    ours = cues(media.extract_stream(FILM, index, tmp_path / "x.srt"))
    if index == 3:  # in ASS, ffmpeg leaves a \\h as it is and takes a drawing for words
        assert "\\h" in whole[2][2] and "m 0 0" in whole[4][2]
        del whole[4], whole[2], ours[2]
    assert ours == whole


@needs_ffmpeg
def test_picture_times_are_the_same_too(monkeypatch):
    quick = pictures.read_line_times(FILM, [4]), media.stream_start_times(FILM, 4)
    for m in (media, pictures):
        monkeypatch.setattr(m, "indexed_lines", lambda *a, **k: None)
    assert quick == (pictures.read_line_times(FILM, [4]), media.stream_start_times(FILM, 4))


@needs_ffmpeg
def test_an_index_that_may_be_partial_is_not_used(tmp_path):
    srt = tmp_path / "a.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nOne\n\n2\n00:00:03,000 --> 00:00:04,000\nTwo\n")
    for said, used in (("2", True), ("3", False), (None, False)):
        video = tmp_path / f"{said}.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(srt), "-c", "copy",
                        *(["-metadata:s:s:0", f"NUMBER_OF_FRAMES={said}"] if said else []), str(video)], check=True)
        assert (mkvindex.lines(video, 0, 1, text=True) is not None) is used, said
        assert [c[2] for c in cues(media.extract_stream(video, 0, tmp_path / "o.srt"))] == ["One", "Two"]


def test_damaged_files_are_left_to_ffmpeg(tmp_path):
    good, rnd = FILM.read_bytes(), random.Random(7)
    want = {n: mkvindex.lines(FILM, n, 4, text=n < 3) for n in range(4)}
    video = tmp_path / "bad.mkv"
    for i in range(400):
        b = bytearray(good)
        if i % 4 == 0:
            b = b[:rnd.randrange(len(b))]
        else:
            for _ in range(rnd.choice((1, 3, 30))):
                b[rnd.randrange(len(b))] = rnd.randrange(256)
        video.write_bytes(b)
        for n in range(4):
            got = mkvindex.lines(video, n, 4, text=n < 3)  # never raises, never hangs
            assert got is None or len(got) == len(want[n])
    assert mkvindex.lines(FILM, 0, 3) is None and mkvindex.lines(FILM, 4, 4) is None and mkvindex.lines(FILM, 3, 4, text=True) is None
    assert mkvindex.lines(tmp_path / "gone.mkv", 0, 1) is None


def early(tmp_path):
    """A film whose first two lines come before its picture, which starts 5 s in."""
    srt, film = tmp_path / "s.srt", tmp_path / "film.mkv"
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nGone\n\n2\n00:00:04,000 --> 00:00:06,000\nHalf\n\n"
                   "3\n00:00:07,000 --> 00:00:08,000\nUtter --> nonsense\n")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-itsoffset", "5", "-f", "lavfi", "-i", "color=black:s=32x32:r=5:d=9",
                    "-i", str(srt), "-map", "0", "-map", "1", "-c:s", "srt", str(film)], check=True)
    return film


@needs_ffmpeg
def test_lines_before_the_picture_starts_do_not_move_the_rest(tmp_path, monkeypatch):
    film = early(tmp_path)
    monkeypatch.setattr(media, "indexed_lines", lambda *a, **k: None)
    got = [(a, b) for a, b, _, _ in cues(media.extract_stream(film, 1, tmp_path / "x.srt"))]
    assert got == [(0, 1000), (2000, 3000)]


def test_room_left_empty_twice_is_no_reason_to_read_it_all(tmp_path):
    whole = FILM.read_bytes()
    void = b"\xec\x82\x00\x00"
    f = open(FILM, "rb")
    with f:
        _, start, size = mkvindex._head(f, 0)
        _, base, _ = mkvindex._head(f, start + size)
    # Before anything else, so every place the file names has moved: only the walk over its start is looked at
    film = tmp_path / "film.mkv"
    film.write_bytes(whole[:base] + void * 2 + whole[base:])
    with open(film, "rb") as f, pytest.raises(mkvindex._Odd) as odd:
        mkvindex._parts(f)
    assert odd.traceback[-1].name == "_part"
