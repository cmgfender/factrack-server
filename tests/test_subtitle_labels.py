"""Subtitle metadata sent to players, including language-qualified download names."""

import pytest

from factrack.media import sidecar_candidates, viewer_subtitles


@pytest.mark.parametrize("suffix, language, forced, sdh, dialogue", [
    ("en-forced", "en", True, False, False),
    ("en.US-forced", "en", True, False, False),
    ("en-US.forced", "en-us", True, False, False),
    ("English (Forced)", "en", True, False, False),
    ("en.custom-forced", "en", True, False, False),
    ("en-sdh", "en", False, True, True),
    ("en.hi", "en", False, True, True),
    ("en.custom-hi", "en", False, True, True),
    ("hi", "hi", False, False, False),
    ("hi.forced", "hi", True, False, False),
    ("hi.hi", "hi", False, True, False),
    ("hi-IN", "hi-in", False, False, False),
    ("fr.hi", "fr", False, True, False),
    ("en-GB", "en-gb", False, False, True),
    ("es-419", "es-419", False, False, False),
    ("sdh", None, False, True, True),
    ("cc", None, False, True, True),
])
def test_language_and_flags(tmp_path, suffix, language, forced, sdh, dialogue):
    video = tmp_path / "Film.mkv"
    video.touch()
    sub = video.with_suffix(f".{suffix}.srt")
    sub.touch()
    assert sidecar_candidates(video) == ([sub] if dialogue else [])
    entry, = viewer_subtitles(video)
    assert (entry["language"], entry["forced"], entry["sdh"]) == (language, forced, sdh)
