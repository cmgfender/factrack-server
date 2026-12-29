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


@pytest.mark.parametrize("repair", [True, False])
def test_nonempty_broken_extraction_is_repaired_or_skipped(tmp_path, monkeypatch, repair):
    from factrack.srt import read_srt
    video = tmp_path / "Film.mkv"
    video.touch()
    cache = tmp_path / "cache"
    calls = []
    monkeypatch.setattr(media, "embedded_text_streams", lambda v: [{"index": 1}, {"index": 2}])

    def extract(v, index, dest, progress):
        calls.append(index)
        dest.write_bytes(b"invalid" if not repair and len(calls) > 1 and index == 1 else subtitles(str(index)))

    monkeypatch.setattr(media, "extract_stream", extract)
    first, _ = media.find_subtitles(video, cache)
    first.write_bytes(b"1\n00:00:01,000 --> 00:00:02,000\n")
    recovered, _ = media.find_subtitles(video, cache)
    assert [c.text for c in read_srt(recovered)] == (["1"] if repair else ["2"])
    assert calls == ([1, 1] if repair else [1, 1, 2])
    if repair:
        assert media.find_subtitles(video, cache)[0] == first
        assert calls == [1, 1]


def test_invalid_cached_conversion_retries_from_the_source(tmp_path, monkeypatch):
    from pathlib import Path
    video = tmp_path / "Film.mkv"
    video.touch()
    sub = tmp_path / "Film.en.vtt"
    sub.write_bytes(b"WEBVTT\n")
    monkeypatch.setattr(media.shutil, "which", lambda tool: tool)
    convert = Mock(side_effect=lambda args, **kw: Path(args[-1]).write_bytes(subtitles("Converted")))
    monkeypatch.setattr(media.subprocess, "run", convert)
    monkeypatch.setattr(media, "reference_stream", lambda _: None)
    cache = tmp_path / "cache"
    first, _ = media.find_subtitles(video, cache)
    first.write_bytes(b"bad conversion")
    for _ in range(2):
        assert media.find_subtitles(video, cache)[0].read_bytes() == subtitles("Converted")
    assert convert.call_count == 2
    assert sub.read_bytes() == b"WEBVTT\n"


@pytest.fixture
def timed_copy(tmp_path, monkeypatch):
    import random
    from factrack.srt import format_time
    video = tmp_path / "Film.mkv"
    video.touch()
    sub = tmp_path / "Film.en.srt"
    rng = random.Random(405)
    starts = sorted(rng.sample(range(3000, 850000), 110))
    sub.write_text("".join(f"{i}\n{format_time(t)} --> {format_time(t + 500)}\nHello {i}\n\n"
                           for i, t in enumerate(starts, 1)))
    probe = Mock(return_value={"index": 3})
    read = Mock(return_value=[t + 9000 for t in starts])
    monkeypatch.setattr(media, "reference_stream", probe)
    monkeypatch.setattr(media, "stream_start_times", read)
    cache = tmp_path / "cache"
    first, where = media.find_subtitles(video, cache)
    assert "9.0 s later" in where
    return video, sub, cache, probe, read, first.read_bytes()


@pytest.mark.parametrize("broken", [
    {"fit": {"rate": 1}}, {"fit": {"rate": 1, "pieces": []}}, {"fit": "yes"}, {"against": "maybe"},
    {"fit": {"rate": 1, "pieces": [{"from": 0, "to": 9, "points": [[0, "late"]]}]}},
    {"fit": {"rate": float("nan"), "pieces": [{"from": 0, "to": 9, "points": [[0, 0]]}]}},
    {"fits": None}, {"fits": []}, {"video_ms": ["bad"]}, {"video_ms": True},
])
def test_damaged_timing_cache_cannot_break_a_title(timed_copy, broken):
    import json
    video, sub, cache, probe, read, expected = timed_copy
    timing = next(cache.glob("*.timing.json"))
    saved = json.loads(timing.read_text())
    if not {"fits", "video_ms"} & set(broken):
        broken = {"fits": {stamp: dict(known, **broken) for stamp, known in saved["fits"].items()}}
    timing.write_text(json.dumps(dict(saved, **broken)))
    path, where = media.find_subtitles(video, cache)
    assert path.read_bytes() == expected and "9.0 s later" in where
    assert json.loads(timing.read_text()) == saved
    assert read.call_count == (2 if "video_ms" in broken else 1)


def test_same_copy_reuses_timing_even_if_probe_goes_offline(timed_copy):
    video, sub, cache, probe, read, expected = timed_copy
    probe.return_value = None
    assert media.find_subtitles(video, cache)[0].read_bytes() == expected
    sub.write_bytes(sub.read_bytes().replace(b"Hello", b"World"))
    changed, where = media.find_subtitles(video, cache)
    assert "9.0 s later" in where and b"World" in changed.read_bytes()
    assert probe.call_count == read.call_count == 1
    video.write_bytes(b"a different edition")
    assert media.find_subtitles(video, cache)[0] == sub
    assert probe.call_count == 2


def test_zero_duration_and_reversed_cues_do_not_supply_dialogue(tmp_path, monkeypatch):
    from factrack.srt import read_srt
    video = tmp_path / "Film.mkv"
    video.touch()
    broken = tmp_path / "Film.en.srt"
    broken.write_bytes(b"1\n00:00:01,000 --> 00:00:01,000\nZero\n\n"
                       b"2\n00:00:03,000 --> 00:00:02,000\nBackwards\n\n")
    good = tmp_path / "Film.srt"
    good.write_bytes(broken.read_bytes() + subtitles("Real line"))
    monkeypatch.setattr(media, "reference_stream", lambda _: None)
    assert media.find_subtitles(video, tmp_path / "cache")[0] == good
    assert [(c.index, c.text) for c in read_srt(good)] == [(1, "Real line")]


def test_repeated_reads_use_validated_dialogue_without_reprobing(tmp_path, monkeypatch):
    from factrack import srt
    video = tmp_path / "Film.mkv"
    video.touch()
    svc = Service(Store(tmp_path / "config"))
    probe = Mock(return_value=[{"index": 2, "tags": {"language": "eng"}}])
    extract = Mock(side_effect=lambda v, i, path, progress: path.write_bytes(subtitles("Hello")))
    parse = Mock(wraps=srt.parse_srt)
    monkeypatch.setattr(srt, "parse_srt", parse)
    monkeypatch.setattr(media, "embedded_text_streams", probe)
    monkeypatch.setattr(media, "extract_stream", extract)
    first, desc = svc.file_dialogue(video)
    for _ in range(3):
        assert svc.file_dialogue(video) == (first, desc)
    assert probe.call_count == extract.call_count == 1
    assert parse.call_count == 4
    # An external file added later still takes precedence.
    monkeypatch.setattr(media, "reference_stream", lambda _: None)
    (tmp_path / "Film.en.srt").write_bytes(subtitles("New file"))
    assert svc.file_dialogue(video)[0][0].text == "New file"


def test_temporary_failure_does_not_lock_in_a_lower_priority_stream(tmp_path, monkeypatch):
    video = tmp_path / "Film.mkv"
    video.touch()
    svc = Service(Store(tmp_path / "config"))
    probe = Mock(return_value=[{"index": 2}, {"index": 3}])
    monkeypatch.setattr(media, "embedded_text_streams", probe)
    calls = []

    def extract(v, i, p, cb):
        calls.append(i)
        p.write_bytes(b"" if calls == [2] else subtitles(str(i)))

    monkeypatch.setattr(media, "extract_stream", extract)
    assert svc.file_dialogue(video)[0][0].text == "3"
    assert svc.file_dialogue(video)[0][0].text == "2"


@pytest.mark.parametrize("report", ["not JSON", "[]", '{"streams": [null]}', '{"streams": null}'])
def test_malformed_probe_report_falls_back_to_other_sources(tmp_path, monkeypatch, report):
    video = tmp_path / "Film.mkv"
    video.touch()
    monkeypatch.setattr(media.shutil, "which", lambda name: name)
    monkeypatch.setattr(media.subprocess, "run", Mock(return_value=Mock(stdout=report, returncode=0)))
    assert media.embedded_text_streams(video) == []
    assert media.reference_stream(video) is None


def test_failed_probe_not_cached_and_replacement_rechecked(tmp_path, monkeypatch):
    video = tmp_path / "Film.mkv"
    video.write_bytes(b"first")
    cache = tmp_path / "cache"
    probe = Mock(side_effect=[[], [{"index": 1}], [{"index": 9}]])
    monkeypatch.setattr(media, "embedded_text_streams", probe)
    monkeypatch.setattr(media, "extract_stream", lambda v, i, p, cb: p.write_bytes(subtitles(str(i))))
    with pytest.raises(media.NoSubtitles):
        media.find_subtitles(video, cache)
    assert media.find_subtitles(video, cache)[0].read_bytes() == subtitles("1")
    video.write_bytes(b"second edition")
    os.utime(video, (10, 10))
    assert media.find_subtitles(video, cache)[0].read_bytes() == subtitles("9")
    assert probe.call_count == 3


def test_bad_probe_timestamps_do_not_discard_good_ones(tmp_path, monkeypatch):
    report = "N/A,50\n1.200,100\nnan,100\ninf,100\n-Inf,100\n2.340,110\n"
    monkeypatch.setattr(media.subprocess, "run", Mock(return_value=Mock(stdout=report, returncode=0)))
    assert media.stream_start_times(tmp_path / "Film.mkv", 1) == [1200, 2340]
