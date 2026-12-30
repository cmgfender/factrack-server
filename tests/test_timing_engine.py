"""Copies whose notes used to land minutes off, or vanish: the server's side of tests/vectors/shared/fit.json."""
import json
import random
from pathlib import Path

import pytest

from factrack import client
from factrack.config import Store
from factrack.media import NoSubtitles
from factrack.plex import PlexItem
from factrack.service import Service
from factrack.srt import Cue

FIT = json.loads((Path(__file__).parent / "vectors" / "shared" / "fit.json").read_text(encoding="utf-8"))
CASES = {c["name"]: c for c in FIT["sync"]}


def fit(name):
    c = CASES[name]
    track, stats = client.sync(c["track"], c["cues"], c.get("edition"), c.get("duration_ms"))
    was = {n["id"]: n["start_ms"] for n in c["track"]["notes"]}
    return {n["id"]: n["start_ms"] - was[n["id"]] for n in track["notes"]}, stats


@pytest.mark.parametrize("name,shift", [("every-cue-twice", 5000), ("line-over-two-cues", 5000),
                                        ("translated-12s-later", 12_000), ("translated-one-line-disagrees", 12_000),
                                        ("foreign-lines-left-untranslated", 5000)])
def test_every_note_moves_with_the_copy(name, shift):
    moved, _ = fit(name)
    assert moved == {f"t{k:02}": shift for k in range(12)}


@pytest.mark.parametrize("name", ["another-film-shares-one-line", "forced-subtitles", "translated-90s-later-is-too-far"])
def test_dialogue_that_proves_nothing_hides_and_moves_nothing(name):
    moved, stats = fit(name)
    assert moved == {f"t{k:02}": 0 for k in range(12)} and not stats["hidden"] and not stats["anchored"]


def test_translated_pal_copy_with_another_logo():
    moved, stats = fit("translated-pal-6s-later")
    assert stats["speed"] == 0.959 and len(moved) == 12
    c = CASES["translated-pal-6s-later"]
    for n in c["track"]["notes"]:
        assert abs(n["start_ms"] + moved[n["id"]] - (n["start_ms"] * 24000 / 25025 + 6000)) < 5


def test_a_late_note_waits_for_its_own_scene_while_dialogue_streams_in():
    c = CASES["late-line-heard-early-in-a-stream"]
    session = client.Session(c["track"])
    session.add_cues(c["cues"])
    assert {n["id"]: n["start_ms"] for n in session.track["notes"]} == {
        n["id"]: n["start_ms"] + 5000 for n in c["track"]["notes"] if n["start_ms"] < 2_900_000}


@pytest.fixture
def film(tmp_path):
    """A film with two cuts, whose theatrical copy only has subtitles in another language."""
    store = Store(tmp_path / "config")
    store.update_settings(community_enabled=False, notes_source="both", notes_level="heavy", sub_combined=False)
    service = Service(store)
    c = CASES["translated-cut-by-name"]
    notes = [dict(n, text=f"Fact number {i} about this film.", lang="en", origin="human", reviewed=True,
                  sources=[{"name": "Example", "url": "https://example.org", "quote": "A quote."}])
             for i, n in enumerate(c["track"]["notes"])]
    bundle = {"format": "factrack-bundle/0.2", "title": "Example", "ids": {"imdb": "tt1234567"}, "license": "CC-BY-SA-4.0",
              "reference": c["track"]["reference"], "editions": c["track"]["editions"],
              "official": [n["id"] for n in notes], "notes": notes}
    service.community_bundles = lambda key: [bundle]
    names = {"theatrical": "Film {edition-Theatrical Cut}.mkv", "plain": "Film.mkv", "silent": "Silent {edition-Theatrical Cut}.mkv"}
    for key, name in names.items():
        (tmp_path / name).touch()
        service.items[key] = PlexItem(key, "Example", 2026, "movie", [str(tmp_path / name)], imdb="tt1234567", source="files")
    foreign = [Cue(i + 1, x["start_ms"], x["end_ms"], x["text"]) for i, x in enumerate(c["cues"])]

    def dialogue(video, *args):
        if video.name.startswith("Silent"):
            raise NoSubtitles("No dialogue")
        return foreign, "test"
    service.file_dialogue = dialogue
    yield service, c, tmp_path
    store.flush_state()


@pytest.mark.parametrize("source", ["both", "community"])
def test_foreign_subtitles_dont_make_a_named_cut_worse_than_no_subtitles(film, source):
    service, c, _ = film
    expected = {n["id"]: n["start_ms"] for n in c["expected"]["track"]["notes"]}

    def shown(key):
        item = service.items[key]
        bundle, cues = service.bundle_for_item(item, source)
        fitted, stats = service.fit_for_video(service.playable(bundle), cues, service.local_video(item), key)
        return {n["id"]: n["start_ms"] for n in fitted["notes"]}
    assert shown("theatrical") == shown("silent") == expected
    assert shown("plain") == {n["id"]: n["start_ms"] for n in c["track"]["notes"]}


def test_running_time_places_a_cut_whose_subtitles_say_nothing(film):
    service, c, _ = film
    service._file_length = lambda video: 4_700_000
    item = service.items["plain"]
    bundle, cues = service.bundle_for_item(item, "both")
    fitted, stats = service.fit_for_video(service.playable(bundle), cues, service.local_video(item), "plain")
    assert stats["edition"] == "Theatrical Cut"
    assert [n["start_ms"] for n in fitted["notes"]] == [n["start_ms"] for n in c["expected"]["track"]["notes"]]


def test_notes_the_dialogue_already_moved_are_never_moved_again_by_a_cut_map(film):
    service, c, _ = film
    moved = CASES["dialogue-beats-the-cut-name"]
    service.file_dialogue = lambda video, *a: ([Cue(i + 1, x["start_ms"], x["end_ms"], x["text"])
                                                for i, x in enumerate(moved["cues"])], "test")
    bundle, _ = service.bundle_for_item(service.items["theatrical"], "both")
    assert "editions" not in bundle
    assert [n["start_ms"] for n in bundle["notes"]] == [n["start_ms"] + 5000 for n in c["track"]["notes"]]


def test_a_long_film_in_another_language_fits_quickly():
    import time
    rng = random.Random(4)
    c = CASES["translated-90s-later-is-too-far"]  # looks for a clock near and far, and finds none
    notes = [dict(n, id=f"{n['id']}-{k}", start_ms=n["start_ms"] + k * 1000) for n in c["track"]["notes"] for k in range(10)]
    cues = c["cues"] + [{"start_ms": (s := rng.randrange(6_000_000)), "end_ms": s + 1500, "text": f"wort {s}"} for _ in range(1500)]
    started = time.monotonic()
    client.sync(dict(c["track"], notes=notes), cues)
    assert time.monotonic() - started < 3


def test_searching_part_of_a_film_finds_what_searching_all_of_it_would():
    """Only the lines near where a fact is expected are looked at, and none that could match is skipped."""
    rng = random.Random(81)
    words = "no you go stop never ship".split()
    lines = sorted((rng.randrange(0, 600_000), " ".join(rng.choices(words, k=rng.randint(1, 9)))) for _ in range(400))
    lines += [(600_000, lines[0][1])] * 3  # the same line, and several at one time
    found = 0
    for few in (lines, lines[:20]):
        group = client._Lines(few)
        for _ in range(300):
            text = " ".join(rng.choices(words, k=rng.randint(1, 9))) if rng.random() < .5 else rng.choice(few)[1]
            low = rng.choice(few)[0]
            high = low + rng.choice([0, 30_000, 200_000])
            want = sorted(x for x in few if low <= x[0] <= high and client.similar(text, x[1]))
            assert sorted(x for x in group.candidates(text, low, high) if client.similar(text, x[1])) == want
            assert (sorted(x for x in group.candidates(text) if client.similar(text, x[1]))
                    == sorted(x for x in few if client.similar(text, x[1])))
            found += len(want)
    assert found > 300
