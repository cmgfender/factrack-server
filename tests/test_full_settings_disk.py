"""The disk with the settings folder is full or read-only: titles still get their subtitles read."""
import errno
import subprocess

import pytest

from factrack import media
from factrack.config import ConfigNotWritable, Store
from factrack.media import find_dialogue

SRT = "".join(f"{i + 1}\n00:0{i}:01,000 --> 00:0{i}:03,000\nLine number {i}\n\n" for i in range(5))


def video_with_subtitles(folder, shift="0"):
    (folder / "in.srt").write_text(SRT)
    video = folder / "Film.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:s=16x16:r=1:d=300", "-itsoffset", shift, "-i",
                    str(folder / "in.srt"), "-map", "0", "-map", "1", "-c:v", "mpeg4", "-c:s", "srt",
                    "-metadata:s:s:0", "language=eng", str(video)], check=True)
    (folder / "in.srt").unlink()
    return video


@pytest.fixture(params=[errno.ENOSPC, errno.EROFS])
def no_room(request, monkeypatch):
    monkeypatch.setattr(media, "cannot_write", lambda folder: OSError(request.param, "no", str(folder)))


def test_subtitles_inside_the_video_are_read_without_a_cache(tmp_path, no_room):
    video, cache = video_with_subtitles(tmp_path), tmp_path / "cache"
    cache.mkdir()
    _, where, cues = find_dialogue(video, cache)
    assert "inside the video" in where and [c.text for c in cues] == [f"Line number {i}" for i in range(5)]
    assert not list(cache.iterdir())


def test_a_file_beside_the_video_is_still_moved_to_match(tmp_path, monkeypatch, no_room):
    video, cache = video_with_subtitles(tmp_path), tmp_path / "cache"
    cache.mkdir()
    (tmp_path / "Film.en.srt").write_text(SRT)
    fit = {"pieces": [{"points": [[0, 7000]]}]}
    monkeypatch.setattr(media.linetimes, "fit_times", lambda a, b: fit)
    monkeypatch.setattr(media.linetimes, "moved_by", lambda fit, t: 7000)
    _, where, cues = find_dialogue(video, cache)
    assert "moved 7.0 s later" in where and cues[0].start_ms == 8000
    assert not list(cache.iterdir())


def test_a_cache_folder_that_cannot_even_be_made(tmp_path):
    video = video_with_subtitles(tmp_path)
    (tmp_path / "file").write_text("")
    assert len(find_dialogue(video, tmp_path / "file" / "cache")[2]) == 5


def test_a_read_only_settings_folder_is_not_called_a_question_of_owner(tmp_path):
    said = str(ConfigNotWritable(tmp_path, OSError(errno.EROFS, "Read-only file system")))
    assert "read-only" in said and "chown" not in said


def test_a_write_that_runs_out_of_room_names_the_folder(tmp_path):
    """Otherwise the title says it goes on by itself, and isn't looked at again once there is room."""
    from factrack.track import write_replacing
    from factrack.writing import trouble_folder
    resource = pytest.importorskip("resource")
    before = resource.getrlimit(resource.RLIMIT_FSIZE)
    failed = []
    resource.setrlimit(resource.RLIMIT_FSIZE, (10, before[1]))  # the system stops the write itself, as a full disk does
    try:
        for write in (write_replacing, Store._write_text):
            with pytest.raises(OSError) as e:
                write(tmp_path / "Film.zxx.srt", "x" * 100)
            failed.append(e.value)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, before)
    for e in failed:
        assert trouble_folder(OSError(errno.ENOSPC, "No space left on device", e.filename)) == tmp_path
    assert not list(tmp_path.iterdir())
