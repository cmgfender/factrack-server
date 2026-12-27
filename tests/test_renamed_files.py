"""Radarr and Sonarr rename the subtitle files beside a video along with it, and leave out codes they don't know:
Film.zxx.srt becomes Film.1.srt. Seen on real Radarr 7.1.2. No network."""

import pytest

from factrack.config import Store
from factrack.srt import Cue
from factrack.plex import PlexItem
from factrack.service import Service

BUNDLE = {
    "format": "factrack-bundle/0.2", "title": "Sample", "ids": {"imdb": "tt1234567"}, "generated": True,
    "reference": {"runtime_ms": 7200000}, "official": ["first"],
    "notes": [{"id": "first", "text": "A production fact", "lang": "en", "start_ms": 8000, "duration_ms": 5000,
               "anchor": {"text": "Clouds are very high today", "cue_start_ms": 8000}, "origin": "human",
               "reviewed": True}]}
CUES = [Cue(1, 8000, 10000, "Clouds are very high today")]


@pytest.fixture(params=["files", "jellyfin"])
def home(tmp_path, request):
    store = Store(tmp_path / "config")
    store.update_settings(community_enabled=False, sub_combined=True)
    service = Service(store)
    folder = tmp_path / "Sample (2026)"
    folder.mkdir()
    old, new = folder / "sample.2026.mkv", folder / "Sample (2026).mkv"
    old.touch()
    service.items["r"] = item = PlexItem("r", "Sample", 2026, "movie", [str(old)], imdb="tt1234567",
                                         source=request.param)
    facts, both = service._track_codes(item)

    def write(video, **changes):
        service.items["r"].files = [str(video)]
        service.write_sidecar(video, dict(BUNDLE, **changes), CUES, "r")
        return sorted(p.name for p in folder.glob("*.srt"))
    names = write(old)
    assert names == sorted([f"sample.2026.{facts}.srt", f"sample.2026.{both}.srt"])

    def rename(to_facts, to_both):
        old.rename(new)
        (folder / f"sample.2026.{facts}.srt").rename(folder / to_facts)
        (folder / f"sample.2026.{both}.srt").rename(folder / to_both)
    return folder, new, service, write, rename, sorted([f"Sample (2026).{facts}.srt", f"Sample (2026).{both}.srt"])


@pytest.mark.parametrize("to", [("Sample (2026).3.srt", "Sample (2026).1.srt"),
                                ("Sample (2026).srt", "Sample (2026).2.srt"),
                                ("Sample (2026).Factrack.srt", "Sample (2026).Subtitles + Factrack.srt"),
                                ("Sample (2026).Factrack.1.srt", "Sample (2026).Subtitles + Factrack.2.srt")])
def test_the_renamed_files_go_when_the_new_ones_are_written(home, to):
    folder, new, service, write, rename, right = home
    rename(*to)
    assert write(new) == right


def test_also_when_the_facts_have_changed_since(home):
    folder, new, service, write, rename, right = home
    rename("Sample (2026).3.srt", "Sample (2026).1.srt")
    assert write(new, notes=[dict(BUNDLE["notes"][0], text="A better fact")]) == right


def test_anyone_elses_files_and_a_copy_made_on_purpose_stay(home):
    folder, new, service, write, rename, right = home
    rename("Sample (2026).en.srt", "Sample (2026).1.srt")  # a copy under a name a person chose
    (folder / "Sample (2026).2.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n")
    (folder / "Sample (2026).3.srt").write_bytes((folder / "Sample (2026).1.srt").read_bytes() + b"\nedited")
    (folder / "Sample (2026) 2.srt").write_bytes((folder / "Sample (2026).1.srt").read_bytes())  # another video's
    assert write(new) == sorted([*right, "Sample (2026).en.srt", "Sample (2026).2.srt", "Sample (2026).3.srt",
                                 "Sample (2026) 2.srt"])
