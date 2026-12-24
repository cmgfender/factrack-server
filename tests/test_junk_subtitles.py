"""A subtitle file with one enormous junk line kept the reader, and with it the whole server, busy for minutes."""

import time

import pytest

from factrack import srt
from factrack.srt import read_srt

GOOD = "1\n00:00:01,000 --> 00:00:02,000\nHello there.\n\n"


@pytest.mark.parametrize("junk", ["<", "{\\", "<a ", "[", "-->", "0:00:00,000 --> "])
def test_a_junk_line_is_skipped_at_once(tmp_path, junk):
    f = tmp_path / "a.srt"
    f.write_text(GOOD + f"2\n00:00:03,000 --> 00:00:04,000\n{junk * 300_000}\nStill read.\n")
    started = time.monotonic()
    assert [c.text for c in read_srt(f)][0] == "Hello there."
    assert time.monotonic() - started < 2


def test_a_huge_file_that_is_no_subtitle_file(tmp_path, monkeypatch):
    monkeypatch.setattr(srt, "FILE_MAX", 1000)
    f = tmp_path / "a.srt"
    f.write_text(GOOD * 100)
    assert read_srt(f) == []
    f.write_text(GOOD * 10)
    assert len(read_srt(f)) == 10
