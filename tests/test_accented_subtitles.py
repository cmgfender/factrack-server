"""Media apps and subtitle downloaders may spell the same accented title differently."""

import unicodedata

import pytest

from factrack.config import Store
from factrack.media import sidecar_candidates, viewer_subtitles
from factrack.plex import PlexItem, map_path
from factrack.service import Service


@pytest.mark.parametrize("folder_form, file_form, sent_form", [
    ("NFC", "NFC", "NFD"),
    ("NFD", "NFD", "NFC"),
    ("NFD", "NFC", "NFD"),
    ("NFC", "NFD", "NFC"),
])
def test_a_subtitle_arriving_after_an_accented_movie(tmp_path, folder_form, file_form, sent_form):
    name = "Amélie (2001)"
    folder = tmp_path / unicodedata.normalize(folder_form, name)
    folder.mkdir()
    movie = folder / (unicodedata.normalize(file_form, name) + ".mkv")
    movie.touch()
    sent = unicodedata.normalize(sent_form, f"/movies/{name}/{name}.mkv")
    store = Store(tmp_path / "config")
    store.settings.path_mappings = {"/movies": str(tmp_path)}
    service = Service(store)
    item = PlexItem("1", name, 2001, "movie", [sent])
    before = service.copy_stamp(item)
    assert before and service.local_videos(item)[0].samefile(movie)

    sub = movie.with_suffix(".en.srt")
    sub.write_text("1\n00:00:01,000 --> 00:00:04,000\nHello there.\n", encoding="utf-8")
    video = service.local_videos(item)[0]
    assert sidecar_candidates(video) == [sub]
    assert [s["path"] for s in viewer_subtitles(video)] == [sub]
    assert service.copy_stamp(item) != before


@pytest.mark.parametrize("hardlink", [False, True])
def test_distinct_files_keep_their_own_subtitles(tmp_path, hardlink):
    a = tmp_path / "Amélie.mkv"
    b = tmp_path / unicodedata.normalize("NFD", a.name)
    a.touch()
    if b.exists():
        pytest.skip("the file system treats the two spellings as one file")
    if hardlink:
        b.hardlink_to(a)
    else:
        b.touch()
    for video in (a, b):
        video.with_suffix(".en.srt").touch()
    for video in (a, b):
        mapped = map_path(str(video), {})
        assert mapped == video
        assert sidecar_candidates(mapped) == [video.with_suffix(".en.srt")]
