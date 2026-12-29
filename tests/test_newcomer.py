"""What someone meets on their first day: a first title that works, no silent wait, and one rule per action."""
import httpx
import pytest
from fastapi.testclient import TestClient

from factrack import doctor
from factrack.config import Store
from factrack.media import NoSubtitles
from factrack.plex import PlexItem
from factrack.service import NOTHING_YET, Service
from factrack.srt import Cue
from factrack.web.app import create_app
from factrack.web.updates import HIGHLIGHTS

LINE = "We must leave before sunrise"


def bundle(**extra):
    return {"format": "factrack-bundle/0.2", "title": "Example", "ids": {"imdb": "tt1"}, "license": "CC-BY-SA-4.0",
            "reference": {"runtime_ms": 300000}, "official": ["a"], "notes": [
                {"id": "a", "text": "The opening was filmed in winter.", "lang": "en", "start_ms": 10000,
                 "duration_ms": 6000, "origin": "human", "reviewed": True, "anchor": {"text": LINE, "cue_start_ms": 10000},
                 "sources": [{"name": "Example", "url": "https://example.org", "quote": "They filmed the opening in winter."}]}],
            **extra}


def library(tmp_path, silent=("1",), track=None, **settings):
    """Titles 1 to 3 have community facts; those in `silent` have no subtitles. Title 4 has neither facts nor a match."""
    store = Store(tmp_path / "config")
    store.update_settings(media_folders=[str(tmp_path)], sub_combined=False, ai_provider="none", **settings)
    service = Service(store)
    for n in "1234":
        video = tmp_path / f"{n}.mkv"
        video.touch()
        if n not in silent:
            (tmp_path / f"{n}.en.srt").write_text(f"1\n00:00:20,000 --> 00:00:22,000\n{LINE}\n")
        service.items[n] = PlexItem(n, f"Movie {n}", 2000, "movie", [str(video)], imdb=f"tt{n}", source="files")
    keys = {f"movies/tt{n}": [{"source": 0}] for n in "123"}
    service.index_paths = lambda url: frozenset(keys)
    service.library_communities = lambda wanted: {"matches": keys, "sources": [{"name": "cmgfender/factrack", "state": "current"}]}
    service.community_bundles = lambda key: [track or bundle()] if key in keys else []
    service.community_bundle = lambda key, cues=None: (track or bundle()) if key in keys else None
    service.community_answered = lambda key: True
    service.refresh_in_app = lambda item: True

    def dialogue(video, *args):
        if video.stem in silent:
            raise NoSubtitles(f"No English text subtitles found for {video.name}.")
        return [Cue(1, 20000, 22000, LINE)], "test"
    service.file_dialogue = dialogue
    return store, service, TestClient(create_app(store, service, background=False), client=("192.168.1.2", 1234))


def test_first_suggestions_have_subtitles_and_the_community_has_a_name(tmp_path):
    _, _, c = library(tmp_path)
    r = c.get("/api/ui/community-matches?suggest=true").json()
    assert [it["rating_key"] for it in r["suggestions"]] == ["2", "3", "1"]
    assert r["waiting"] == 3 and r["sources"][0]["name"] == "Factrack community"


def test_finishing_setup_can_add_every_matching_title_without_the_ai(tmp_path):
    store, service, c = library(tmp_path)
    store.set_state("3", status="ready")
    service._ensure_worker = lambda: None  # look at the queue before anything is taken off it
    assert c.post("/api/ui/setup/finish?add_facts=true").json() == {"ok": True, "queued": 2}
    assert service._triggers == {"1": "community", "2": "community"}
    assert store.settings.setup_complete and store.settings.first_version == HIGHLIGHTS[0][0]


def test_finishing_setup_queues_nothing_unless_asked(tmp_path):
    _, service, c = library(tmp_path)
    assert c.post("/api/ui/setup/finish").json() == {"ok": True, "queued": 0}
    assert not service._triggers


def test_an_existing_server_never_gets_a_first_version(tmp_path):
    store, _, c = library(tmp_path, setup_complete=True)
    c.post("/api/ui/setup/finish")
    c.post("/api/ui/settings", json={"first_version": "9.9.9"})
    assert store.settings.first_version == "" and store.settings.notes_spoilers is True


def test_the_send_button_and_get_facts_refuse_the_same_title(tmp_path):
    store, service, c = library(tmp_path)
    sent = c.post("/api/ui/items/1/publish").json()
    assert sent["status"] == "no-subs" and ".srt file next to the video" in sent["message"]
    assert service.process("1")["status"] == "no-subs"
    assert service.check_community("1")["status"] == "no-subs"
    assert not list(tmp_path.glob("1.*.srt"))
    assert c.post("/api/ui/items/2/publish").json()["status"] == "ready"
    assert "00:00:20" in (tmp_path / "2.zxx.srt").read_text()


def test_any_version_with_subtitles_is_enough_to_send(tmp_path):
    _, service, c = library(tmp_path)
    service.items["1"].files.append(str(tmp_path / "2.mkv"))
    assert c.post("/api/ui/items/1/publish").json()["status"] == "ready"


def test_a_mapped_edition_needs_no_subtitles_from_either_button(tmp_path):
    editions = [{"edition": "Final Cut", "runtime_ms": 360000, "map": [[0, 300000, 60000]]}]
    from factrack.client import cuts
    track = bundle(editions=editions)
    if len(cuts(track)) == 1:  # the map's shape is the format's business: borrow it from its own vectors
        import json
        from pathlib import Path
        found = [e for p in (Path(__file__).parent / "vectors").rglob("*.json")
                 for e in _editions(json.loads(p.read_text()))]
        track = next(t for t in (bundle(editions=[dict(e, edition="Final Cut")]) for e in found) if len(cuts(t)) > 1)
    for button in ("get", "send"):
        root = tmp_path / button
        root.mkdir()
        _, service, c = library(root, track=track)
        service.items["1"].extra["edition"] = "Final Cut"
        st = service.process("1") if button == "get" else c.post("/api/ui/items/1/publish").json()
        assert st["status"] in ("ready", "empty"), st


def _editions(x):
    if isinstance(x, dict):
        yield from (e for e in x.get("editions") or [] if isinstance(e, dict)) if isinstance(x.get("editions"), list) else ()
        for v in x.values():
            yield from _editions(v)
    elif isinstance(x, list):
        for v in x:
            yield from _editions(v)


def test_a_title_nobody_covered_says_what_to_do(tmp_path):
    _, service, _ = library(tmp_path)
    for trigger in ("manual", "community", "nightly"):
        st = service.process("4", trigger=trigger)
        assert st["status"] == "missing" and st["message"] == NOTHING_YET


def test_the_api_page_needs_nothing_from_the_internet_and_names_nothing_to_strangers(tmp_path):
    store, _, c = library(tmp_path, setup_complete=True)
    text = c.get("/api/docs").text
    assert "/openapi.json" in text and "jsdelivr" not in text and "Media folders" in text
    import re
    assert all(src.startswith("/static/") for src in re.findall(r'<script src="([^"]+)"', text))
    assert c.post("/api/ui/password", json={"new": "correct horse"}).status_code == 200
    assert "Media folders" in c.get("/api/docs").text
    c.cookies.clear()
    r = c.get("/api/docs")
    assert r.status_code == 200 and "Media folders" not in r.text and 'aria-label="Pages"' not in r.text


def test_an_address_typed_wrong_gets_a_page_with_the_way_back(tmp_path):
    """/now-playing in a browser answered with one line of JSON. Apps still get the JSON."""
    from fastapi.testclient import TestClient

    from factrack.config import Store
    from factrack.web.app import create_app
    c = TestClient(create_app(store=Store(tmp_path), background=False), base_url="http://127.0.0.1:8642")
    r = c.get("/now-playing", headers={"accept": "text/html,application/xhtml+xml,*/*;q=0.8"})
    assert r.status_code == 404 and "There's no page here" in r.text and "Go to the Library" in r.text
    for path, accept in (("/now-playing", "*/*"), ("/api/v1/nothing", "text/html"), ("/static/gone.js", "text/html")):
        r = c.get(path, headers={"accept": accept})
        assert r.status_code == 404 and r.json() == {"detail": "Not Found"}, path


def test_a_media_server_that_is_still_starting_is_said_so(tmp_path):
    """Everything started at once, as after a reboot: Jellyfin, Emby and Plex answer 503 for a while. Setup said "it
    answered with an error, 503", and at a localhost address that the address was wrong, which it wasn't."""
    import httpx
    from fastapi.testclient import TestClient

    from factrack.config import Store
    from factrack.service import Service
    from factrack.web.app import create_app
    store, starting = Store(tmp_path), httpx.MockTransport(lambda r: httpx.Response(503))
    c = TestClient(create_app(store=store, service=Service(store, media_transport=starting, plex_transport=starting),
                              background=False), base_url="http://127.0.0.1:8642")
    for r in (c.post("/api/ui/jellyfin/check", json={"url": "http://localhost:8096"}),
              c.post("/api/ui/emby/signin", json={"url": "http://192.168.1.5:8096", "username": "a", "password": "b"}),
              c.post("/api/ui/plex/connect", json={"urls": ["http://127.0.0.1:32400"], "token": "x" * 20})):
        said = r.json()["detail"]
        assert r.status_code == 502 and "still starting" in said and "in a minute" in said, said
        assert "503" not in said and "own container" not in said, said


# ---- what a first look at a plain folder, a wrong token or an unmatched library says ----

def checked(service):
    return next(c for c in doctor.run(service) if c["name"] == "Libraries")


def test_a_library_nothing_can_be_told_apart_in_is_a_problem_not_a_tick(tmp_path):
    _, service, _ = library(tmp_path)
    service.scan = lambda: None
    assert checked(service)["status"] == "ok"
    for it in service.items.values():
        it.imdb = None
    check = checked(service)
    assert check["status"] == "fail" and "any of your 4 videos" in check["detail"] and "Fix match" in check["fix"]
    for it in service.items.values():
        it.source = "jellyfin"
    assert "metadata downloader" in checked(service)["fix"] and "Fix match" not in checked(service)["fix"]


def test_names_still_being_looked_up_are_counted_and_never_called_a_problem(tmp_path):
    _, service, c = library(tmp_path)
    service.scan = lambda: None
    for it in service.items.values():
        it.imdb = None
    service._lookup_todo = [{"path": it.files[0]} for it in list(service.items.values())[:3]]
    assert service.looking_up() == 3
    check = checked(service)
    assert check["status"] == "ok" and "3 still being looked up by name" in check["detail"]
    r = c.get("/api/ui/community-matches?suggest=true").json()
    assert (r["looking_up"], r["unmatched"], r["titles"]) == (3, 4, 4)
    service._lookup_todo = []
    assert service.looking_up() == 0


@pytest.mark.parametrize("code", [401, 403])
def test_plex_answering_with_a_wrong_token_is_not_called_unreachable(tmp_path, code):
    store = Store(tmp_path / "config")
    service = Service(store, plex_transport=httpx.MockTransport(lambda r: httpx.Response(code)))
    c = TestClient(create_app(store, service, background=False), client=("192.168.1.2", 1234))
    r = c.post("/api/ui/plex/connect", json={"url": "http://192.168.1.10:32400", "token": "half-of-it"})
    assert r.status_code == 502 and "Found Plex at http://192.168.1.10:32400" in r.json()["detail"]
    assert "didn't accept that token" in r.json()["detail"] and "half-of-it" not in r.text
    r = c.post("/api/ui/plex/connect", json={"url": "", "token": "x"})
    assert r.status_code == 400 and "Enter your Plex server's address" in r.json()["detail"]


@pytest.mark.parametrize("kind, asks", [("telegram", "BotFather"), ("pushover", "Pushover application"), ("slack", "address"), ("", "address")])
def test_notifications_with_nothing_filled_in_ask_for_what_that_service_needs(tmp_path, kind, asks):
    c = library(tmp_path)[2]
    r = c.post("/api/ui/notify", json={"url": " ", "kind": kind})
    assert r.status_code == 400 and asks in r.json()["detail"]
