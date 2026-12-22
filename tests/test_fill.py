"""Maximalist: every note at Heavy spacing, plus AI notes for the stretches of dialogue that have none."""
import json

import pytest

from factrack.fill import MAXIMALIST, gaps, pick, slots
from factrack.srt import Cue


def cues(minutes=60):
    return [Cue(i, i * 60_000, i * 60_000 + 2000, f"line {i}") for i in range(minutes + 1)]


def test_maximalist_plays_every_note_at_heavy_spacing():
    assert pick("official", MAXIMALIST) == ("all", "heavy")
    assert pick("official", "light") == ("official", "light")


def test_gaps_are_stretches_of_dialogue_with_no_note():
    c = cues(60)
    # notes every 2 minutes from 0:10 to 0:30: the stretches before and after are empty
    starts = list(range(10 * 60_000, 30 * 60_000 + 1, 120_000))
    got = gaps(starts, c, 120_000)
    assert [(lo // 60_000, hi // 60_000) for lo, hi in sorted(got)] == [(1, 9), (31, 59)]  # the first and last minute stay clear
    assert got[0][1] - got[0][0] > got[1][1] - got[1][0]  # longest first
    assert gaps(list(range(0, 61 * 60_000, 60_000)), c, 120_000) == []  # full: nothing to fill
    silent = [x for x in c if not 31 <= x.index <= 59]  # no dialogue there (a battle, the credits): not filled
    assert [(lo // 60_000, hi // 60_000) for lo, hi in gaps(starts, silent, 120_000)] == [(1, 9)]
    assert slots([(0, 600_000)], 120_000) == 6
    assert gaps([], [], 120_000) == [] and gaps([0], c, 0) == []


def _setup(tmp_path, monkeypatch):
    import httpx
    from fastapi.testclient import TestClient
    import factrack.service as service_mod
    from factrack.config import Store
    from factrack.plex import PlexItem
    from factrack.service import Service
    from factrack.web.app import create_app
    video = tmp_path / "media" / "Film (1999).mkv"
    video.parent.mkdir()
    video.write_bytes(b"")
    (video.parent / "Film (1999).en.srt").write_text("".join(
        f"{i + 1}\n{i // 60:02d}:{i % 60:02d}:00,000 --> {i // 60:02d}:{i % 60:02d}:03,000\nLine number {i} here.\n\n"
        for i in range(1, 61)))
    store = Store(tmp_path / "config")
    store.update_settings(plex_url="http://plex:32400", plex_token="t", path_mappings={"/movies": str(video.parent)},
                          community_enabled=False, ai_provider="anthropic", notes_level=MAXIMALIST, fill_every_s=300)
    svc = Service(store, plex_transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    svc.items["7"] = PlexItem("7", "Film", 1999, "movie", ["/movies/Film (1999).mkv"], imdb="tt0000007")
    svc.llm_factory = lambda: type("L", (), {"model": "m", "complete": lambda self, s, u: "{}"})()
    monkeypatch.setattr(svc, "_ensure_worker", lambda: None)
    monkeypatch.setattr(service_mod, "fetch_wikipedia",
                        lambda *a, **k: type("W", (), {"name": "Wiki", "text": "x", "url": "https://x.org"})())
    monkeypatch.setattr(service_mod, "number_sources", lambda s: s)
    return store, svc, TestClient(create_app(store, svc, background=False)), service_mod


def _own(store, starts):
    note = lambda i, t: {"id": f"n{i:02}", "start_ms": t, "duration_ms": 6000, "lang": "en",  # noqa: E731
                         "anchor": {"text": f"Line number {t // 60_000} here.", "cue_start_ms": t},
                         "text": f"An earlier fact number {i}.", "category": "production", "origin": "ai",
                         "reviewed": False, "sources": [{"name": "Wiki", "url": "https://x.org",
                                                         "quote": "a quote that is long enough to count"}]}
    store.save_track("movies/tt0000007", {
        "format": "factrack-bundle/0.2", "title": "Film", "ids": {"imdb": "tt0000007"}, "license": "CC-BY-SA-4.0",
        "reference": {"runtime_ms": 3_603_000}, "official": [f"n{i:02}" for i in range(1, len(starts) + 1)],
        "generated": {"by": "factrack-server", "model": "m", "at": "2026-12-02T00:00:00Z"},
        "notes": [note(i, t) for i, t in enumerate(starts, 1)]})


@pytest.mark.parametrize("task", ["more", "fill", "regenerate", "live"])
def test_background_work_keeps_edits_made_while_waiting(tmp_path, monkeypatch, task):
    store, svc, _, service_mod = _setup(tmp_path, monkeypatch)
    key = "movies/tt0000007"
    if task != "live":
        _own(store, [120000])
    else:
        svc._from_ms["7"] = 0

    def edit_while_waiting(*a, **kw):
        if task == "live":
            _own(store, [120000])
        latest = store.load_track(key)
        latest["notes"][0]["text"] = "A person corrected the location while the request was running."
        store.save_track(key, latest)
        return [], []

    monkeypatch.setattr(service_mod, "generate_notes", edit_while_waiting)
    if task == "live":
        result = svc.process("7", trigger="app")
    elif task == "regenerate":
        result = svc.process("7", force_generate=True)
    else:
        result = getattr(svc, task)("7")
    assert store.load_track(key)["notes"][0]["text"].startswith("A person corrected")
    assert "changed" in result["message"]


def test_fill_writes_only_for_empty_stretches_and_keeps_every_note(tmp_path, monkeypatch):
    store, svc, c, service_mod = _setup(tmp_path, monkeypatch)
    _own(store, [m * 60_000 for m in range(2, 31, 2)])  # notes up to 0:30, nothing after
    from factrack.generate import Note
    asked = {}

    def fake_generate(model, label, cs, sources, max_notes=20, part="", first_id=1, placed_ms=None, covered=None,
                      **kw):
        asked.update(cues=[q.start_ms // 60_000 for q in cs], part=part, max_notes=max_notes, first_id=first_id,
                     covered=covered, placed=placed_ms)
        src = type("S", (), {"proof": lambda self, e: {"name": "Wiki", "url": "https://en.wikipedia.org/wiki/F",
                                                         "quote": "The storm scenes took three nights to film."}})()
        return [Note(id=f"n{first_id:02}", cue=cs[5], quote="", source=src, evidence="", category="production",
                     start_ms=cs[5].start_ms, text="The storm scenes took three nights to film.")], []
    monkeypatch.setattr(service_mod, "generate_notes", fake_generate)

    item = c.get("/api/ui/items/7").json()
    assert [(a // 60_000, b // 60_000) for a, b in item["gaps"]] == [(32, 59)] and item["fill_every_s"] == 300
    assert item["levels"][MAXIMALIST] and set(item["levels"]) == {"light", "medium", "heavy", MAXIMALIST}
    default = c.get("/api/v1/tracks").json()["default"]
    assert (default["set"], default["level"], default["amount"]) == ("all", "heavy", MAXIMALIST)  # a spec level

    r = c.post("/api/ui/items/7/run?fill=true").json()
    assert r["status"] == "queued"
    key = svc.queue.get()
    svc.fill(key, trigger=svc._triggers.pop(key))
    assert asked["cues"] == list(range(33, 60)) and "0:32 to 0:59" in asked["part"]
    assert asked["first_id"] == 16 and len(asked["placed"]) == 15 and len(asked["covered"]) == 15
    own = store.load_track("movies/tt0000007")
    assert len(own["notes"]) == 16 and own["official"][-1] == "n16"  # the old 15 stay, ranked first
    assert own["filled"]["every_s"] == 300
    assert store.get_state("7")["status"] == "ready" and "Added 1" in store.get_state("7")["message"]
    assert store.usage()["auto_today"] == 0  # pressed by hand: counted, but not against the automatic limits


def test_maximalist_fills_on_its_own_once_and_follows_the_ai_rules(tmp_path, monkeypatch):
    store, svc, c, service_mod = _setup(tmp_path, monkeypatch)
    _own(store, [m * 60_000 for m in range(2, 31, 2)])
    calls = []
    monkeypatch.setattr(service_mod, "generate_notes", lambda *a, **k: (calls.append(1), ([], []))[1])
    store.set_state("7", status="ready")
    svc._maybe_fill("7")
    assert svc._triggers.get("7") == "fill"
    svc.queue.get(); svc._triggers.pop("7")
    svc.fill("7", trigger="fill")
    assert calls == [1] and "nothing new" in store.get_state("7")["message"]
    assert store.usage()["auto_today"] == 1  # an automatic fill counts like an automatic title
    svc._maybe_fill("7")
    assert "7" not in svc._triggers  # filled once at this setting: not retried every night

    store.update_settings(fill_every_s=120)  # a new setting: tries again, unless the owner only allows asking
    store.update_settings(ai_when="ask")
    svc._maybe_fill("7")
    svc.queue.get(); svc._triggers.pop("7")
    svc.fill("7", trigger="fill")
    assert calls == [1] and "Fill the gaps" in store.get_state("7")["message"]
    assert store.get_state("7")["status"] == "ready"  # not left "waiting"

    store.update_settings(notes_level="heavy", ai_when="new")
    store.save_track("movies/tt0000007", json.loads(json.dumps(store.load_track("movies/tt0000007"))) | {"filled": {}})
    svc._maybe_fill("7")
    assert "7" not in svc._triggers  # only at Maximalist


def test_an_app_can_ask_to_fill_the_gaps(tmp_path, monkeypatch):
    store, svc, c, service_mod = _setup(tmp_path, monkeypatch)
    _own(store, [m * 60_000 for m in range(2, 61, 2)])  # full
    r = c.post("/api/v1/plex/7/generate?fill=true").json()
    assert not r["started"] and "No empty stretches" in r["reason"]
    _own(store, [m * 60_000 for m in range(2, 31, 2)])
    svc.bundle_for = svc._bundle_for  # no cache between the two calls above
    r = c.post("/api/v1/plex/7/generate?fill=true").json()
    assert r["started"] and svc._triggers["7"] == "app-fill"
    store.update_settings(app_generate=False)
    svc._triggers.clear()
    store.set_state("7", status="ready")
    r = c.post("/api/v1/plex/7/generate?fill=true").json()
    assert not r["started"] and "Let apps ask for notes" in r["reason"]
