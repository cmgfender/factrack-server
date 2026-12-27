"""Votes and corrections that leave the number of facts as it was. Three weeks of the community's published facts, played
back day by day, left a server showing the choice of facts from before the votes, for good."""

import hashlib
import json
from datetime import datetime, timedelta

import pytest

from factrack.web import app as appmod
from test_leftovers import Home, _note


def _titles(repo, rev=True):
    """The index as the community's repository builds it."""
    return [{"path": p, "notes": len(b["notes"]), "official": len(b["official"]),
             **({"rev": hashlib.sha256(json.dumps(b, sort_keys=True).encode()).hexdigest()[:12]} if rev else {})}
            for p, b in repo.bundles.items()]


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = Home(tmp_path)
    facts = [_note(f"f{i}", f"Fact number {i}.") | {"start_ms": 1000 + i * 12_000, "anchor": {}} for i in range(8)]
    home.repo.bundles["movies/tt0000001"].update(notes=facts, official=[n["id"] for n in facts])
    monkeypatch.setattr(type(home.svc), "COMMUNITY_CACHE_S", 0)
    monkeypatch.setattr(type(home.svc), "BUNDLE_CACHE_S", 0)
    home.set(notes_level="light")
    home.day()
    return home


def _shown(home):
    text = home.film(1).with_name("Film 1.zxx.srt").read_text()
    return [i for i in range(8) if f"Fact number {i}." in text]


def test_votes_that_reorder_the_facts_reach_the_files(home):
    before = _shown(home)
    assert before and len(before) < 8
    home.repo.bundles["movies/tt0000001"]["official"].reverse()
    home.day()
    assert _shown(home) == sorted(7 - i for i in before)
    stamp = home.film(1).with_name("Film 1.zxx.srt").stat().st_mtime_ns
    home.day()  # nothing new: the files are left alone
    assert home.film(1).with_name("Film 1.zxx.srt").stat().st_mtime_ns == stamp


@pytest.mark.parametrize("change", ["order", "words"])
def test_an_index_that_says_a_title_changed_brings_it_within_minutes(home, monkeypatch, change):
    """The entry's counts are the same after a vote or a corrected fact; its `rev` isn't (SPEC 3.6)."""
    real = home.repo.handler

    def handler(request):
        answer = real(request)
        return type(answer)(200, json={"format": "factrack-index/0.2", "titles": _titles(home.repo)}) \
            if request.url.path.endswith("/index.json") else answer
    monkeypatch.setattr(home.repo, "handler", handler)
    home.boot()
    home.svc.scan()
    home.idle()
    monkeypatch.setattr(type(home.svc), "INDEX_CACHE_S", 0)
    seen = {}
    assert appmod.community_watch(home.store, home.svc, seen) == []
    before, title = _shown(home), home.repo.bundles["movies/tt0000001"]
    if change == "order":
        title["official"].reverse()
    else:
        title["notes"][before[0]]["text"] = f"Fact number {before[0]}. Corrected."
    assert len(appmod.community_watch(home.store, home.svc, seen)) == 1
    home.idle()
    text = home.film(1).with_name("Film 1.zxx.srt").read_text()
    assert _shown(home) == (sorted(7 - i for i in before) if change == "order" else before)
    assert ("Corrected" in text) == (change == "words")


# ---- a computer that is off at night ----
class _Stop(Exception):
    pass


def _run_scheduler(home, monkeypatch, naps=3):
    """The scheduler's thread, for a few of its naps. Returns how long it slept and how often it checked."""
    slept, checks = [], []
    monkeypatch.setattr(appmod, "CATCH_UP_S", 301)  # (its other naps are 300 seconds at most)
    monkeypatch.setattr(appmod, "run_scheduled", lambda *a: checks.append(1))

    def sleep(seconds):
        slept.append(seconds)
        if len(slept) >= naps:
            raise _Stop
    with pytest.raises(_Stop):
        appmod._scheduler(home.store, home.svc, sleep)
    return slept, len(checks)


@pytest.mark.parametrize("last, runs", [("2026-12-20T03:00:00", 1),  # off for days, always at 3 AM
                                        ("now", 0),  # just updated: nothing was missed
                                        (None, 0),  # a new install, or an update from before this was noted
                                        ("2999-01-01T00:00:00", 0), ("not a time", 0)])
def test_a_check_missed_while_off_runs_after_the_start(home, monkeypatch, last, runs):
    note = home.store.root / appmod.LAST_CHECK
    if last:
        note.write_text(datetime.now().isoformat() if last == "now" else last)
    slept, checks = _run_scheduler(home, monkeypatch)
    assert checks == runs and (slept[0] == appmod.CATCH_UP_S) == bool(runs)
    assert abs(datetime.now() - datetime.fromisoformat(note.read_text().strip())) < timedelta(minutes=1)
    assert _run_scheduler(home, monkeypatch)[1] == 0  # once
