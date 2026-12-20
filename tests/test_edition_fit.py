"""Each cut must start with the full set of notes, regardless of library order."""
import pytest
from fastapi.testclient import TestClient

from factrack.config import Store
from factrack.media import NoSubtitles
from factrack.plex import PlexItem
from factrack.service import Service
from factrack.srt import Cue
from factrack.web.app import create_app


LINES = ["We must leave before sunrise", "These paintings belong in a museum", "The train has just arrived"]
FACTS = ["The opening was filmed in winter.", "A local artist painted the portraits.",
         "The railway station was demolished in 1988."]


@pytest.fixture
def editions(tmp_path):
    store = Store(tmp_path / "config")
    store.update_settings(community_enabled=False, notes_source="both", notes_level="heavy", sub_combined=False)
    service = Service(store)
    notes = [{"id": str(i), "text": FACTS[i], "lang": "en", "start_ms": ms, "duration_ms": 6000,
              "sources": [{"name": "Example", "url": "https://example.org", "quote": "The production team describes work on set."}],
              "origin": "human", "reviewed": True,
              "anchor": {"text": LINES[i], "cue_start_ms": ms,
                         "near": [{"text": "Look at this unusual frame", "cue_start_ms": ms + 3000}]}}
             for i, ms in enumerate((10000, 80000, 180000))]
    bundle = {"format": "factrack-bundle/0.2", "title": "Example", "ids": {"imdb": "tt1234567"},
              "license": "CC-BY-SA-4.0", "reference": {"runtime_ms": 300000}, "official": ["0", "1", "2"], "notes": notes}
    service.community_bundles = lambda key: [bundle]
    service.refresh_in_app = lambda item: True
    for name in ("short", "extended", "silent"):
        video = tmp_path / f"{name}.mkv"
        video.touch()
        service.items[name] = PlexItem(name, "Example", 2026, "movie", [str(video)],
                                       imdb="tt1234567", source="files")

    def dialogue(video, *args):
        if video.stem == "silent":
            raise NoSubtitles("No dialogue")
        times = (20000, None, 190000) if video.stem == "short" else (40000, 110000, 210000)
        return [Cue(i + 1, ms, ms + 2000, LINES[i]) for i, ms in enumerate(times) if ms], "test"

    service.file_dialogue = dialogue
    with TestClient(create_app(store, service, background=False)) as client:
        yield service, client, tmp_path
    store.flush_state()


def times(notes):
    return {n["id"]: n["start_ms"] for n in notes}


@pytest.mark.parametrize("first", ["short", "extended", "silent"])
def test_player_is_independent_of_library_and_request_order(editions, first):
    service, client, _ = editions
    service.items = {first: service.items[first], **service.items}
    service.bundle_for("movies/tt1234567")  # warm the title list
    for key, expected in [("short", {"0": 20000, "2": 190000}),
                          ("extended", {"0": 40000, "1": 110000, "2": 210000}),
                          ("silent", {"0": 10000, "1": 80000, "2": 180000}),
                          ("short", {"0": 20000, "2": 190000})]:
        response = client.get(f"/api/v1/plex/{key}/notes?source=both&level=heavy")
        assert response.status_code == 200
        assert times(response.json()["notes"]) == expected
        assert response.json()["fitted_to_file"] == (key != "silent")


def test_fit_uses_posted_dialogue(editions):
    service, client, _ = editions
    service.file_dialogue = lambda *args: pytest.fail("must fit the posted dialogue only")
    srt = "".join(f"{i + 1}\n00:0{i}:10,000 --> 00:0{i}:12,000\n{line}\n\n" for i, line in enumerate(LINES))
    response = client.post("/api/v1/tracks/movies/tt1234567/fit?source=both&level=heavy", content=srt)
    assert response.status_code == 200
    assert times(response.json()["track"]["notes"]) == {"0": 10000, "1": 70000, "2": 130000}


@pytest.mark.parametrize("together", [False, True])
def test_publish_and_rerender_all_cuts(editions, together):
    service, _, root = editions
    if together:
        service.items["short"].files.extend(service.items.pop("extended").files)
    for key in service.items:
        service.publish(key)
    for render in range(2):
        if render:
            for key, item in service.items.items():
                assert service._rerender(key, item, vars(service.store.settings)) == 1
        assert FACTS[1] not in (root / "short.zxx.srt").read_text()
        assert FACTS[1] in (root / "extended.zxx.srt").read_text()
        assert "00:01:50,000" in (root / "extended.zxx.srt").read_text()
        assert "00:01:20,000" in (root / "silent.zxx.srt").read_text()


def test_silent_copy_never_borrows_other_subtitles(editions):
    _, client, _ = editions
    response = client.get("/api/v1/plex/silent/notes?source=both")
    assert response.status_code == 200
    assert not response.json()["fitted_to_file"]
    assert times(response.json()["notes"]) == {"0": 10000, "1": 80000, "2": 180000}


def test_editor_uses_requested_copy_and_round_trips_unchanged(editions):
    service, client, _ = editions
    response = client.get("/api/ui/items/extended")
    assert response.status_code == 200
    track = response.json()["track"]
    assert times(track["notes"]) == {"0": 40000, "1": 110000, "2": 210000}
    saved = client.put("/api/ui/items/extended/track", json=track)
    assert saved.status_code == 200, saved.text
    assert not service.store.load_track("movies/tt1234567")
    assert not service.store.load_layer("movies/tt1234567").get("hidden")


def test_no_track_does_not_open_subtitles(editions):
    service, client, _ = editions
    service.community_bundles = lambda key: []
    service.file_dialogue = lambda *args: pytest.fail("no track to fit")
    assert client.get("/api/v1/plex/extended/notes?source=both").status_code == 404


def test_replaced_dialogue_and_missing_file(editions):
    service, client, root = editions
    endpoint = "/api/v1/plex/short/notes?source=both"
    assert times(client.get(endpoint).json()["notes"]) == {"0": 20000, "2": 190000}
    original = service.file_dialogue
    service.file_dialogue = lambda *args: original(root / "extended.mkv")
    assert times(client.get(endpoint).json()["notes"]) == {"0": 40000, "1": 110000, "2": 210000}
    (root / "short.mkv").unlink()
    response = client.get(endpoint).json()
    assert not response["fitted_to_file"]
    assert times(response["notes"]) == {"0": 10000, "1": 80000, "2": 180000}


def test_source_and_hidden_notes_remain_in_effect(editions):
    service, client, _ = editions
    key = "movies/tt1234567"
    endpoint = "/api/v1/plex/extended/notes"
    service.store.save_layer(key, {"hidden": ["1"]})
    assert times(client.get(endpoint + "?source=both").json()["notes"]) == {"0": 40000, "2": 210000}
    assert times(client.get(endpoint + "?source=community").json()["notes"])["1"] == 110000
    assert client.get(endpoint + "?source=server").status_code == 404


def test_generation_status_counts_notes_on_this_copy(editions):
    service, client, _ = editions
    for key, expected in (("short", 2), ("extended", 3)):
        service.store.set_state(key, status="ready")
        status = client.get(f"/api/v1/plex/{key}/generate").json()
        assert status["state"] == "done"
        assert status["notes"] == expected


def test_one_unreadable_file_does_not_abort_other_updates(editions):
    service, _, root = editions
    for key in ("short", "extended"):
        service.store.set_state(key, status="ready")
    original = service.file_dialogue

    def dialogue(video, *args):
        if video.stem == "short":
            raise OSError("Read failure")
        return original(video, *args)

    service.file_dialogue = dialogue
    assert service.rerender_all() == 1
    assert service.store.get_state("short")["status"] == "error"
    assert service.store.get_state("extended")["status"] == "ready"
    assert FACTS[1] in (root / "extended.zxx.srt").read_text()


def test_file_stream_subtitles_and_notes_use_the_same_version(editions):
    service, client, root = editions
    service.store.update_settings(media_roots=[str(root)], media_folders=[str(root)])
    paths = []
    for name in ("short", "extended"):
        video = root / f"{name}.mkv"
        video.write_bytes(name.encode())
        video.with_suffix(".en.srt").write_text(f"1\n00:00:01,000 --> 00:00:02,000\n{name}\n\n")
        paths.append(str(video))
    service.items = {"file-test": PlexItem("file-test", "Example", 2026, "movie", paths,
                                         imdb="tt1234567", source="files")}
    lan = TestClient(client.app, client=("192.168.1.40", 50000))
    base = "/api/v1/media/files/test"
    for version, name, expected in [(None, "short", 20000), (1, "extended", 40000),
                                    (9, "extended", 40000), (-1, "short", 20000), (0, "short", 20000)]:
        params = {} if version is None else {"version": version}
        assert lan.get(base + "/stream", params=params).content == name.encode()
        subs = lan.get(base + "/subtitles", params=params).json()["subtitles"]
        assert len(subs) == 1 and name in lan.get(subs[0]["url"]).text
        response = lan.get(base + "/notes", params=params)
        assert response.status_code == 200
        fitted = times(response.json()["notes"])
        assert fitted["0"] == expected
        assert ("1" in fitted) == (name == "extended")


def test_repeated_fit_reuses_only_identical_inputs(editions, monkeypatch):
    import factrack.service as module
    service, _, _ = editions
    item = service.items["extended"]
    merge = module.merge_bundles
    calls = []

    def count(*args):
        calls.append(1)
        return merge(*args)

    monkeypatch.setattr(module, "merge_bundles", count)
    first, cues = service.bundle_for_item(item)
    first["notes"].clear()
    second, _ = service.bundle_for_item(item)
    assert times(second["notes"])["1"] == 110000
    assert len(calls) == 1
    service.store.save_layer(item.track_key, {"hidden": ["1"]})
    hidden, _ = service.bundle_for_item(item)
    assert "1" not in times(hidden["notes"])
    service.store.save_layer(item.track_key, {"hidden": []})
    different = list(cues)
    different[1] = Cue(2, 110000, 112000, "The library is closed on Mondays")
    changed, _ = service.bundle_for_item(item, cues=different)
    assert "1" not in times(changed["notes"])
    later = list(cues)
    later[1] = Cue(2, 113000, 115000, LINES[1])
    moved, _ = service.bundle_for_item(item, cues=later)
    assert times(moved["notes"])["1"] == 113000
    service.community_bundles(item.track_key)[0]["notes"][1]["text"] = "A correction from the curator."
    edited, _ = service.bundle_for_item(item)
    assert next(n for n in edited["notes"] if n["id"] == "1")["text"] == "A correction from the curator."
    assert len(calls) == 4


def test_repeated_fit_keeps_bounded_history(editions, monkeypatch):
    service, _, _ = editions
    item = service.items["short"]
    monkeypatch.setattr(service, "FIT_CACHE_ENTRIES", 2)
    for i in range(6):
        cues = [Cue(1, 10000 + i, 12000 + i, LINES[0])]
        service.bundle_for_item(item, cues=cues)
    assert len(service._fits) == 2
    monkeypatch.setattr(service, "FIT_CACHE_BYTES", 1)
    before = list(service._fits)
    service.bundle_for_item(service.items["extended"])
    assert list(service._fits) == before
