"""Regression checks for low-memory startup, title lists and dialogue matching."""
import random
import threading
from unittest.mock import patch

from fastapi.testclient import TestClient

from factrack import client, service as service_module
from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import Service
from factrack.web.app import create_app


def test_boot_restores_metadata_without_building_a_note_list(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.update_settings(setup_complete=True)
    service = Service(store)
    calls, jobs = [], {}
    monkeypatch.setattr(service, "scan", lambda: calls.append("scan"))
    monkeypatch.setattr(store, "all_tracks", lambda: calls.append("list") or {})
    monkeypatch.setattr(service, "community_sources", lambda: [])
    with patch.object(threading.Thread, "start", lambda job: jobs.update({job.name: job})):
        create_app(store, service, background=True)
    with patch("time.sleep"):
        jobs["startup-library"].run()
    assert calls == ["scan"] and not service._bundles


def test_title_lookup_reuses_scan_and_keeps_copy_order(tmp_path):
    service = Service(Store(tmp_path))
    calls = []

    class Title:
        def __init__(self, key):
            self.key = key

        @property
        def track_key(self):
            calls.append(1)
            return self.key

    service.items = {str(i): Title(str(i % 500)) for i in range(2000)}
    for i in range(500):
        assert service.title_groups()[str(i)] == [service.items[str(i + j)] for j in range(0, 2000, 500)]
    assert len(calls) == 2000
    service.items = {str(i): Title("other") for i in range(2000)}
    assert set(service.title_groups()) == {"other"}


def test_library_lists_use_only_summary_and_playback_gets_a_private_copy(tmp_path, monkeypatch):
    store = Store(tmp_path)
    service = Service(store)
    key = "movies/tt0000007"
    service.items = {"7": PlexItem("7", "Example", 2026, "movie", [], imdb="tt0000007")}
    store.update_settings(notes_source="both")
    monkeypatch.setattr(store, "all_tracks", lambda: {key: store.track_path(key)})
    monkeypatch.setattr(service, "community_sources", lambda: [])
    monkeypatch.setattr(service, "_bundle_for", lambda *args: {
        "title": "Example", "ids": {"imdb": "tt0000007"},
        "notes": [{"id": "one", "lang": "en", "text": "The original line."}], "official": ["one"]})
    b = service.bundle_for(key)
    b["notes"][0]["text"] = "Changed"
    b["ids"].clear()
    assert service.bundle_for(key)["notes"][0]["text"] == "The original line."
    with TestClient(create_app(store, service, background=False)) as c:
        with patch.object(service_module, "_unpack", side_effect=AssertionError("listing unpacked a bundle")):
            for _ in range(3):
                rows = c.get("/api/v1/tracks").json()["tracks"]
                assert len(rows) == 1 and rows[0]["notes"] == rows[0]["official"] == 1
                assert rows[0]["ids"] == {"imdb": "tt0000007"}


def test_dialogue_index_matches_full_search_even_for_ambiguous_and_split_lines():
    rng = random.Random(1701)
    vocab = "one two three four five six seven eight café İ 字 カ は 예 42".split()
    lines = ["", "a", "no no no", "what now", "What now?", "on an island",
             "across the sea", "élève déjà vu", "ÉLÈVE DÉJÀ VU", "看电影！", "no no no no no"]
    lines += [" ".join(rng.choices(vocab, k=rng.randrange(1, 12))) for _ in range(100)]
    cues = [{"start_ms": i // 2 * 32000, "end_ms": i // 2 * 32000 + 31900, "text": line}
            for i, line in enumerate(lines)]
    singles = [(c["start_ms"], c["text"]) for c in cues]
    pairs = [(a["start_ms"], a["text"] + " " + b["text"]) for a, b in zip(cues, cues[1:])]
    index = client._candidates(cues)

    def full_search(line, expected):
        for group in (singles, pairs):
            hits = {t for t, value in group if (expected is None or abs(expected - t) <= client.WINDOW_MS)
                    and client.similar(line, value)}
            if hits:
                return ("one", hits.pop()) if len(hits) == 1 else ("many", None)
        return "none", None

    for _, text in singles + pairs:
        for expected in (None, 0, client.WINDOW_MS, 1_900_000):
            assert client._match(text, expected, index) == full_search(text, expected)
