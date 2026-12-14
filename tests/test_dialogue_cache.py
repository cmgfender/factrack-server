"""Cache hits must belong to the selected subtitle and video copy."""
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock

import pytest

from factrack import media
from factrack.config import Store
from factrack.service import Service


def subtitles(line):
    return f"1\n00:00:01,000 --> 00:00:02,000\n{line}\n\n".encode()


def test_new_preferred_sidecar_can_be_older(tmp_path, monkeypatch):
    video = tmp_path / "Film.mkv"
    video.touch()
    cache = tmp_path / "cache"
    monkeypatch.setattr(media.shutil, "which", lambda tool: tool)
    def convert(args, **kw):
        from pathlib import Path
        Path(args[-1]).write_bytes(Path(args[args.index("-i") + 1]).read_bytes())
    monkeypatch.setattr(media.subprocess, "run", convert)
    for name in ("Film.vtt", "Film.en.vtt"):
        source = tmp_path / name
        source.write_bytes(subtitles(name))
        os.utime(source, (100, 100))
        dest, where = media.find_subtitles(video, cache)
        assert name in where
        assert dest.read_bytes() == subtitles(name)


def test_concurrent_extraction_publishes_complete_file(tmp_path, monkeypatch):
    video = tmp_path / "Film.mkv"
    video.touch()
    barrier = Barrier(2, timeout=5)
    monkeypatch.setattr(media, "embedded_text_streams", lambda video: [{"index": 1}])
    def extract(video, index, dest, progress):
        dest.write_bytes(subtitles("Both readers"))
        barrier.wait()
    monkeypatch.setattr(media, "extract_stream", extract)
    with ThreadPoolExecutor(max_workers=2) as pool:
        paths = list(pool.map(lambda _: media.find_subtitles(video, tmp_path / "cache")[0], range(2)))
    assert paths[0] == paths[1]
    assert paths[0].read_bytes() == subtitles("Both readers")


def test_plex_rejects_missing_copy_and_reused_stream_ids(tmp_path):
    svc = Service(Store(tmp_path / "config"))
    plex = Mock()
    svc.plex = lambda: plex
    video = tmp_path / "Film.mkv"
    video.touch()
    stream = {"streamType": 3, "codec": "srt", "languageCode": "eng", "id": 1, "key": "/a"}
    part = {"file": str(video), "Stream": [stream]}
    plex.item.return_value = {"Media": [{"Part": [part]}]}
    plex.download.side_effect = subtitles
    assert svc.plex_dialogue(video, "7")[0][0].text == "/a"
    stream["key"] = "/b"
    assert svc.plex_dialogue(video, "7")[0][0].text == "/b"
    with pytest.raises(media.NoSubtitles):
        svc.plex_dialogue(tmp_path / "Different.mkv", "7")


def test_bad_download_does_not_poison_the_cache(tmp_path):
    svc = Service(Store(tmp_path / "config"))
    plex = Mock()
    svc.plex = lambda: plex
    video = tmp_path / "Film.mkv"
    stream = {"streamType": 3, "codec": "srt", "languageCode": "eng", "id": 1, "key": "/a"}
    plex.item.return_value = {"Media": [{"Part": [{"file": str(video), "Stream": [stream]}]}]}
    plex.download.side_effect = [b"temporarily unavailable", subtitles("Recovered")]
    with pytest.raises(media.NoSubtitles):
        svc.plex_dialogue(video, "7")
    assert svc.plex_dialogue(video, "7")[0][0].text == "Recovered"


def test_unreadable_first_choice_does_not_hide_valid_subtitles(tmp_path, monkeypatch):
    video = tmp_path / "Film.mkv"
    video.touch()
    (tmp_path / "Film.en.srt").write_text("not subtitles")
    valid = tmp_path / "Film.srt"
    valid.write_bytes(subtitles("Available"))
    monkeypatch.setattr(media, "reference_stream", lambda _: None)
    assert media.find_subtitles(video, tmp_path / "cache")[0] == valid


def test_replaced_video_and_empty_first_stream(tmp_path, monkeypatch):
    video = tmp_path / "Film.mkv"
    monkeypatch.setattr(media, "embedded_text_streams", lambda video: [{"index": 1}, {"index": 2}])
    def extract(video, index, dest, progress):
        dest.write_bytes(b"" if index == 1 else subtitles(video.read_text()))
    monkeypatch.setattr(media, "extract_stream", extract)
    for version in ("Original", "Different edition"):
        video.write_text(version)
        os.utime(video, (200, 200))
        path, _ = media.find_subtitles(video, tmp_path / "cache")
        assert path.read_bytes() == subtitles(version)
