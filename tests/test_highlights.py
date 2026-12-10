"""Highlights (factrack SPEC 9.4) for this server's own notes: kinds per language and the first spoiler-free notes
of the ranked master."""

from fastapi.testclient import TestClient

from factrack.config import Store
from factrack.highlights import highlights
from factrack.service import Service
from factrack.web import app as appmod

LAN = ("192.168.1.20", 50000)
KEY = "movies/tt0000001"


def note(i, category="production", spoiler=False, **kw):
    n = {"id": f"n{i}", "start_ms": (i + 1) * 60_000, "duration_ms": 8000,
         "anchor": {"text": "x", "cue_start_ms": (i + 1) * 60_000}, "lang": "en", "text": f"Fact {i}.",
         "category": category, "origin": "ai", "reviewed": False, "spoiler": spoiler,
         "sources": [{"name": "Wikipedia", "url": "https://en.wikipedia.org/w/index.php?oldid=1", "quote": "q"}]}
    return n | kw


def bundle():
    notes = [note(0, spoiler=True), note(1, "cast"), note(2), note(3, "music"), note(4),
             note(5, "cast", translations={"es": {"text": "Dato 5.", "origin": "ai", "reviewed": False}})]
    return {"format": "factrack-bundle/0.2", "title": "T", "ids": {"imdb": "tt0000001"}, "license": "CC-BY-SA-4.0",
            "reference": {"runtime_ms": 7_200_000}, "official": ["n0", "n5", "n1", "n2", "n3"], "notes": notes}


def test_rule():
    h = highlights(bundle())
    assert h["en"]["kinds"] == {"cast": 2, "music": 1, "production": 2}  # n4 isn't in the master
    assert [t["id"] for t in h["en"]["top"]] == ["n5", "n1", "n2"]  # rank order, the spoiler left out
    assert h["en"]["top"][0] == {"id": "n5", "text": "Fact 5.", "category": "cast", "start_ms": 360_000,
                                 "source": "Wikipedia"}
    assert h["es"] == {"kinds": {"cast": 1}, "top": [{"id": "n5", "text": "Dato 5.", "category": "cast",
                                                       "start_ms": 360_000, "source": "Wikipedia"}]}
    assert highlights({"official": ["x"], "notes": []}) == {}
    assert highlights({"official": ["n1"], "notes": [note(1, 7)]})["en"]["kinds"] == {"other": 1}  # not a string
    # A title nobody has ranked: all its notes, in the order the official set then plays them (SPEC 5)
    unranked = highlights(dict(bundle(), official=[]))
    assert sum(unranked["en"]["kinds"].values()) == 6 and [t["id"] for t in unranked["en"]["top"]] == ["n1", "n2", "n3"]


def test_endpoint_serves_this_servers_notes(tmp_path):
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True)
    svc = Service(store)
    c = TestClient(appmod.create_app(store, svc, background=False), client=LAN)
    assert c.get("/api/v1/highlights").json() == {"format": "factrack-highlights/0.2", "titles": {}}
    store.save_track(KEY, bundle())
    got = c.get("/api/v1/highlights").json()["titles"]
    assert list(got) == [KEY] and [t["id"] for t in got[KEY]["en"]["top"]] == ["n5", "n1", "n2"]


def test_discovery_says_so(tmp_path):
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True)
    c = TestClient(appmod.create_app(store, Service(store), background=False), client=LAN)
    assert c.get("/.well-known/factrack").json()["highlights"] is True
