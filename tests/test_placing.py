"""Subtitle files that mislead the fit: another film's, one that stops half way, one of the second half only. No
network."""

import itertools
import random

import pytest

from factrack.config import Store
from factrack.client import sync
from factrack.service import Service
from factrack.srt import Cue

WORDS = ["".join(p) for p in itertools.product("bdfgklmnprst", "aeiou", "bdgklmnprst")]
MIN = 60_000


def line(rnd):
    return " ".join(rnd.choice(WORDS) for _ in range(7)).capitalize() + "."


@pytest.fixture
def film(tmp_path):
    rnd = random.Random(4)
    said = [(t * 6000, line(rnd)) for t in range(3, 1000)]  # 100 minutes, a line every six seconds
    notes = [{"id": f"n{i}", "text": f"Fact {i}", "lang": "en", "start_ms": at, "duration_ms": 6000, "origin": "human",
              "reviewed": True, "anchor": {"text": text, "cue_start_ms": at}}
             for i, (at, text) in enumerate(said[5::40])]
    track = {"format": "factrack/0.2", "ids": {"imdb": "tt1"}, "reference": {"runtime_ms": 101 * MIN}, "notes": notes}
    service = Service(Store(tmp_path / "config"))

    def fit(said):
        cues = [Cue(i, at, at + 2000, text) for i, (at, text) in enumerate(sorted(said), 1)]
        fitted, stats = service.fit_for_video(track, cues, None, None)
        assert stats["notes"] == len(fitted["notes"]) and len(stats["hidden"]) + stats["notes"] == len(notes)
        return {n["id"]: n["start_ms"] for n in fitted["notes"]}
    return said, notes, fit, random.Random(5)


def test_a_good_file_is_left_alone(film):
    said, notes, fit, _ = film
    assert fit(said) == {n["id"]: n["start_ms"] for n in notes}
    longer = [(at + (3 * MIN if at > 40 * MIN else 0) + (4 * MIN if at > 70 * MIN else 0), t) for at, t in said]
    assert len(fit(longer)) == len(notes)  # advertisements


def test_another_films_lines_move_nothing(film):
    said, notes, fit, rnd = film
    theirs = [(at, line(rnd)) for at, _ in said]
    for i, at in ((2, 50 * MIN), (11, 12 * MIN), (20, 90 * MIN)):  # three lines both films have, anywhere
        theirs.append((at + 3000, notes[i]["anchor"]["text"]))
    assert fit(theirs) == {n["id"]: n["start_ms"] for n in notes}
    assert fit(theirs[:-2]) == {n["id"]: n["start_ms"] for n in notes}  # and just one


def test_the_second_half_only(film):
    said, notes, fit, _ = film
    got = fit([(at - 50 * MIN, t) for at, t in said if at >= 50 * MIN])
    assert got and got == {n["id"]: n["start_ms"] - 50 * MIN for n in notes if n["start_ms"] >= 50 * MIN}


def test_a_file_that_stops_half_way(film):
    said, notes, fit, _ = film
    half = [(at, t) for at, t in said if at < 50 * MIN]
    half.append((20 * MIN + 3000, notes[22]["anchor"]["text"]))  # a late line that is also said early on
    got = fit(half)
    assert all(at == next(n["start_ms"] for n in notes if n["id"] == k) for k, at in got.items()) and len(got) >= 11


def test_a_copy_without_a_long_stretch_keeps_the_rest(film):
    """A cut that lacks 25 minutes in one go looked like a broken file, and lost the smaller of its two parts."""
    said, notes, fit, _ = film
    got = fit([(at - (25 * MIN if at > 55 * MIN else 0), t) for at, t in said if not 30 * MIN <= at < 55 * MIN])
    assert got == {n["id"]: n["start_ms"] - (25 * MIN if n["start_ms"] > 55 * MIN else 0) for n in notes
                   if not 30 * MIN <= n["start_ms"] < 55 * MIN}


def placed(moves):
    """Where facts go whose lines the copy says at other times: {reference time: time in the copy}."""
    said = {at: " ".join(WORDS[i * 7:i * 7 + 7]) for i, at in enumerate(moves)}
    track = {"notes": [{"id": str(at), "text": "A fact.", "start_ms": at, "duration_ms": 6000,
                        "anchor": {"text": said[at], "cue_start_ms": at}} for at in moves]}
    fitted, _ = sync(track, [{"start_ms": moves[at], "end_ms": moves[at] + 2000, "text": said[at]} for at in sorted(moves, key=moves.get)])
    return {int(n["id"]): n["start_ms"] for n in fitted["notes"]}


def test_a_trimmed_beginning_keeps_its_facts():
    assert placed({12000: 0, 60000: 48000, 90000: 78000}) == {12000: 0, 60000: 48000, 90000: 78000}


def test_neighbours_may_trade_places():
    moves = {60000: 65000, 64000: 63000, 90000: 90000}
    assert placed(moves) == moves


def test_a_short_track_is_not_called_another_films():
    moves = {60000: 60000, 600000: 900000, 900000: 1200000}
    assert placed(moves) == moves


def test_apps_get_the_same_facts_as_the_subtitle_files(film, tmp_path):
    """An app that posts its dialogue to /fit was still sent the facts the subtitle file left out, at the wrong time."""
    from fastapi.testclient import TestClient

    from factrack.srt import format_time
    from factrack.web.app import create_app

    said, notes, fit, _ = film
    store = Store(tmp_path / "server")
    store.update_settings(community_enabled=False, setup_complete=True)
    store.save_track("movies/tt0000001", {"format": "factrack-bundle/0.2", "ids": {"imdb": "tt0000001"}, "license": "CC-BY-SA-4.0", "official": [],
                                          "title": "A film", "reference": {"runtime_ms": 101 * MIN}, "notes": notes})
    service = Service(store)
    client = TestClient(create_app(store=store, service=service, background=False))
    late = [(at - 50 * MIN, t) for at, t in said if at >= 50 * MIN]  # the second half only
    srt = "\n".join(f"{i}\n{format_time(at)} --> {format_time(at + 2000)}\n{t}\n" for i, (at, t) in enumerate(late, 1))
    answer = client.post("/api/v1/tracks/movies/tt0000001/fit?source=server&level=heavy&set=all", content=srt).json()
    assert {n["id"]: n["start_ms"] for n in answer["track"]["notes"]} == fit(late)
    assert answer["stats"]["notes"] == len(answer["track"]["notes"])
