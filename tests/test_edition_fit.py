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


def test_fit_skips_unplayable_cues_before_merging_and_keeps_the_last_end(editions):
    _, client, _ = editions
    path = "/api/v1/tracks/movies/tt1234567/fit?level=heavy"

    def post(lines, source="both"):
        return client.post(path + "&source=" + source, content=lines, headers={"Content-Type": "text/plain"})

    good = (f"00:00:20,000 --> 00:00:22,000\n{LINES[0]}\n\n"
            f"00:03:10,000 --> 00:03:12,000\n{LINES[2]}\n\n")
    for source in ("community", "both"):
        expected = post(good, source).json()["track"]
        assert times(expected["notes"]) == {"0": 20000, "2": 190000}
        for end in ("00:02:00,000", "00:02:49,000"):
            bad = f"00:02:49,000 --> {end}\n{LINES[1]}\n\n"
            assert post(bad, source).status_code == 400
            assert post(good + bad, source).json()["track"] == expected
        overlap = "00:03:10,200 --> 00:03:10,900\nAnother voice\n\n"
        late = "00:00:01,000 --> 00:00:02,000\nMusic\n\n"
        got = post(good + overlap + late, source).json()["track"]
        assert got["reference"]["runtime_ms"] == 192000
        assert times(got["notes"]) == times(expected["notes"])


def test_fit_keeps_only_the_visible_part_of_webvtt_preroll(editions):
    _, client, _ = editions
    path = "/api/v1/tracks/movies/tt1234567/fit?level=heavy&source=community"
    header = "WEBVTT\nX-TIMESTAMP-MAP=LOCAL:00:00:30.000,MPEGTS:900000\n\n"
    before = f"00:00:01.000 --> 00:00:02.000\n{LINES[1]}\n\n"
    visible = f"00:00:29.000 --> 00:00:31.000\n{LINES[0]}\n\n"
    assert client.post(path, content=header + before).status_code == 400
    got = client.post(path, content=header + before + visible).json()["track"]
    assert times(got["notes"]) == {"0": 0}
    assert got["reference"]["runtime_ms"] == 1000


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
                # (nothing says where the silent copy's facts belong, so its file stays as it is)
                assert service._rerender(key, item, vars(service.store.settings)) == (key != "silent")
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


@pytest.mark.parametrize("route", ["/api/v1/media/plex/7/notes", "/api/v1/plex/7/notes"])
def test_plex_notes_use_the_explicit_media_version(editions, route, monkeypatch):
    from factrack.plex import PlexServer
    service, client, root = editions
    service.store.update_settings(plex_url="http://plex.test", plex_token="test")
    paths = [root / name for name in ("short.mkv", "extended.mkv", "silent.mkv")]
    media = [{"Part": [{"file": str(p)}]} for p in paths]
    data = {"ratingKey": "7", "title": "Example", "guid": "imdb://tt1234567", "Media": media}
    monkeypatch.setattr(PlexServer, "_get", lambda *a, **kw: {"Metadata": [data]})
    item = service.plex().movies("1")[0]
    service.items = {"7": item}

    def get(version=None):
        return client.get(route, params={} if version is None else {"version": version})

    for version, start in [(None, 20000), (1, 40000), (0, 20000), (1, 40000), (2, 10000)]:
        response = get(version)
        assert response.status_code == 200
        assert times(response.json()["notes"])["0"] == start
        assert response.json()["fitted_to_file"] == (version != 2)
    for version in (-1, 3):
        assert get(version).status_code == 404
    paths[0].unlink()
    assert get(0).status_code == 404
    assert times(get(1).json()["notes"])["0"] == 40000
    assert times(get().json()["notes"])["0"] == 40000  # default still uses the first available file


def test_plex_episode_version_slots_survive_unavailable_and_optimized_copies(editions, monkeypatch):
    from factrack.plex import PlexServer
    service, client, root = editions
    service.store.update_settings(plex_url="http://plex.test", plex_token="test")
    media = [{"Part": [{"file": str(root / "Plex Versions" / "small.mkv")}]}, None,
             {"Part": [{}]}, {"Part": [{"file": str(root / "short.mkv")}]},
             {"Part": [{"file": str(root / "extended.mkv")}]}]
    data = {"ratingKey": "7", "title": "Episode", "grandparentRatingKey": "9",
            "parentIndex": 1, "index": 2, "Media": media}
    show = {"ratingKey": "9", "title": "Show", "guid": "imdb://tt1234567"}
    monkeypatch.setattr(PlexServer, "_get", lambda *a, **kw: {"Metadata": [show if kw["type"] == 2 else data]})
    item = service.plex().episodes("1")[0]
    service.items = {"7": item}
    assert len(item.files) == 2
    route = "/api/v1/media/plex/7/notes?version="
    for slot in (0, 1, 2):
        assert client.get(route + str(slot)).status_code == 404
    assert times(client.get(route + "3").json()["notes"])["0"] == 20000
    assert times(client.get(route + "4").json()["notes"])["0"] == 40000


def test_plex_split_movie_uses_one_slot_and_requires_every_part(editions):
    from factrack.plex import _version_info
    service, client, root = editions
    parts = [root / f"Film - pt{i}.mkv" for i in (1, 2)]
    for path in parts:
        path.touch()
    later = root / "extended.mkv"
    meta = {"Media": [{"Part": [{"file": str(p)} for p in parts]}, {"Part": [{"file": str(later)}]}]}
    item = PlexItem("7", "Example", 2026, "movie", [str(p) for p in parts + [later]], imdb="tt1234567",
                    extra=_version_info(meta))
    service.items = {"7": item}
    assert service.plex_version(item, 0) == parts[0]
    assert service.plex_version(item, 1) == later
    parts[1].unlink()
    assert service.plex_version(item, 0) is None
    assert service.plex_version(item, 1) == later


def test_plex_version_on_single_file_and_older_cached_metadata(editions):
    service, client, root = editions
    item = PlexItem("7", "Example", 2026, "movie", [str(root / "short.mkv")], imdb="tt1234567")
    service.items = {"7": item}
    assert service.plex_version(item, 0) == root / "short.mkv"
    assert service.plex_version(item, 1) is None
    item.files.append(str(root / "extended.mkv"))
    # A flat list from an older scan doesn't say which files are parts and which are editions.
    assert service.plex_version(item, 1) is None
    assert service.local_video(item) == root / "short.mkv"


def test_live_plex_sessions_keep_each_cut_separate(editions, monkeypatch):
    import json
    import time
    import httpx
    from factrack.plex import PlexServer

    service, client, root = editions
    service.store.update_settings(plex_url="http://plex.test", plex_token="test")
    media = [{"id": i, "Part": [{"file": str(root / (name + ".mkv"))}]}
             for i, name in [(91, "short"), (73, "extended"), (42, "silent")]]
    data = {"ratingKey": "7", "type": "movie", "title": "Example", "guid": "imdb://tt1234567", "Media": media}
    rows = [dict(data, Player={"state": "playing"}, User={"id": "1"}, Session={"id": sid},
                 Media=[{"id": str(mid)}]) for sid, mid in [("a", 91), ("b", 73), ("c", 73), ("d", 42)]]
    monkeypatch.setattr(PlexServer, "_get", lambda _, path, *a, **kw:
                        {"Metadata": rows if path == "/status/sessions" else [data]})
    service.items = {"7": service.plex().movies("1")[0]}
    follow = client.app.state.follow
    monkeypatch.setattr(follow.devices, "hooks", lambda: [("https://push.example.com/la", None)])
    sent = []

    def push(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200)

    follow.client = httpx.Client(transport=httpx.MockTransport(push))
    follow.tick()
    follow.flush()
    assert len(sent) == 1
    body = sent[0]
    expected = {"a": 20000, "b": 40000, "c": 40000, "d": 10000}
    assert {sid: times(notes).get("0") for sid, notes in body["upcoming"].items()} == expected
    assert "short.mkv" not in json.dumps(body) and "Media" not in json.dumps(body)
    for s in body["sessions"]:
        slot = {"a": 0, "b": 1, "c": 1, "d": 2}[s["id"]]
        assert s["media_version"] == slot
        assert s["notes_url"] == f"/api/v1/media/plex/7/notes?version={slot}"
        assert times(client.get(s["notes_url"]).json()["notes"])["0"] == expected[s["id"]]

    watcher = follow.watcher_for()
    for _ in range(200):
        fits = {s["id"]: s["fitted"] for s in watcher.answer()["sessions"]}
        if None not in fits.values():
            break
        time.sleep(.01)
    assert fits == {"a": True, "b": True, "c": True, "d": False}
    # Same session, item, position and state. A change of cut must still send an update immediately.
    rows[0]["Media"] = [media[0], dict(media[1], selected=True)]
    follow.tick()
    follow.flush()
    assert len(sent) == 2 and times(sent[1]["upcoming"]["a"])["0"] == 40000
    rows[0]["Media"] = media  # no selection: keep the legacy unscoped URL
    follow.tick()
    follow.flush()
    restored = next(s for s in sent[2]["sessions"] if s["id"] == "a")
    assert "media_version" not in restored and restored["notes_url"] == "/api/v1/media/plex/7/notes"


def test_plex_session_version_requires_a_unique_selection_and_scanned_id():
    from factrack.plex import _version_info, session_version
    media = [{"id": "9", "Part": [{"file": "/Plex Versions/optimized.mkv"}]},
             {"id": 17, "Part": [{"file": "/movie.mkv"}]}]
    item = PlexItem("7", "Example", 2026, "movie", ["/movie.mkv"], extra=_version_info({"Media": media}))
    assert session_version(item, {"Media": [{"id": "17"}]}) == 1
    assert session_version(item, {"Media": [{"id": 9}]}) == 0
    assert session_version(item, {"Media": [dict(media[1], selected="1"), media[0]]}) == 1
    assert session_version(None, {"Media": media}) is None
    for entries in [None, [], media, [None], [{"id": True}], [{"id": 19}], [{"id": 17, "selected": 0}],
                    [dict(m, selected=True) for m in media]]:
        assert session_version(item, {"Media": entries}) is None
    item.extra["plex_media_ids"] = ["17", "17"]
    assert session_version(item, {"Media": [media[1]]}) is None
    item.extra = {}
    assert session_version(item, {"Media": [media[1]]}) is None


@pytest.mark.parametrize("outcome", ["same", "switch", "stop", "empty", "offline"])
def test_first_plex_session_waits_for_the_first_scan(editions, monkeypatch, outcome):
    import httpx
    import json
    import threading
    import time
    from factrack.plex import PlexServer

    service, client, root = editions
    service.store.update_settings(plex_url="http://plex.test", plex_token="test", setup_complete=True, libraries=["1"])
    media = [{"id": i, "Part": [{"file": str(root / (name + ".mkv"))}]} for i, name in [(91, "short"), (73, "extended")]]
    title = {"ratingKey": "7", "type": "movie", "title": "Example", "guid": "imdb://tt1234567", "Media": media}
    rows = []
    monkeypatch.setattr(PlexServer, "_get", lambda _, path, *a, **kw:
                        {"Metadata": list(rows) if path == "/status/sessions" else [title]})
    service.items = {}
    entered, resume, finished = threading.Event(), threading.Event(), threading.Event()
    calls, sent = [], []

    def scan():
        calls.append("scan")
        entered.set()
        try:
            assert resume.wait(5)
            if outcome == "offline":
                raise OSError("library offline")
            if outcome != "empty":
                service.items = {"7": service.plex().movies("1")[0]}
            return len(service.items)
        finally:
            finished.set()

    def push(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200)

    monkeypatch.setattr(service, "scan", scan)
    follow = client.app.state.follow
    monkeypatch.setattr(follow.devices, "hooks", lambda: [("https://push.example.com/la", None)])
    follow.client = httpx.Client(transport=httpx.MockTransport(push))
    watcher = follow.watcher_for()
    watcher.poll()
    assert watcher.answer() == {"sessions": []} and not calls
    rows.append(dict(title, Player={"state": "stopped"}, User={"id": "1"}, Session={"id": "a"}, Media=[media[1]]))
    watcher.poll()
    assert watcher.answer() == {"sessions": []} and not calls
    rows[0]["Player"]["state"] = "playing"
    try:
        follow.tick()
        assert entered.wait(2)
        for _ in range(3):
            follow.tick()
        follow.flush()
        assert not sent and watcher.answer() == {"sessions": [], "reading": True}
        assert client.get("/api/ui/now-playing").json().get("reading")
        if outcome == "stop":
            rows.clear()
        elif outcome == "switch":
            rows[0] = dict(rows[0], Media=[media[0]])
    finally:
        resume.set()
    assert finished.wait(2)
    for _ in range(100):
        follow.tick()
        follow.flush()
        if sent:
            break
        time.sleep(.01)
    assert calls == ["scan"] and len(sent) == 1
    if outcome == "stop":
        assert sent[0] == {"sessions": [], "upcoming": {}}
        return
    session = sent[0]["sessions"][0]
    if outcome in ("offline", "empty"):
        assert "media_version" not in session and sent[0]["upcoming"]["a"] == []
        return
    expected = 0 if outcome == "switch" else 1
    assert session["media_version"] == expected
    assert times(sent[0]["upcoming"]["a"])["0"] == [20000, 40000][expected]


@pytest.mark.parametrize("kind", ["jellyfin", "emby"])
def test_media_source_choice_reaches_notes_api_and_hooks(editions, monkeypatch, kind):
    import httpx
    import json
    from factrack.jellyfin import MediaServer

    service, client, root = editions
    service.store.update_settings(**{kind + "_url": "http://media.test", kind + "_token": "test",
                                     kind + "_user_id": "user"})
    sources = [{"Id": key, "Path": str(root / (name + ".mkv"))}
               for key, name in [("7", "short"), ("73", "extended")]]
    title = {"Id": "7", "Name": "Example", "Type": "Movie", "ProviderIds": {"Imdb": "tt1234567"},
             "MediaSources": sources}
    sessions = [{"Id": sid, "UserId": "user", "NowPlayingItem": {"Id": "7", "Type": "Movie", "Name": "Example"},
                 "PlayState": {"MediaSourceId": key, "PositionTicks": 0}} for sid, key in [("a", "7"), ("b", "73")]]

    def get(server, path, **params):
        if path == "/Sessions":
            return sessions
        return {"Items": [title] if params.get("IncludeItemTypes") == "Movie,Episode" else []}

    monkeypatch.setattr(MediaServer, "_get", get)
    server = service.media_server(kind)
    try:
        movie, = server.items({"key": "movies"})
    finally:
        server.client.close()
    service.items = {movie.rating_key: movie}
    follow = client.app.state.follow
    sent = []
    monkeypatch.setattr(follow.devices, "hooks", lambda: [("https://push.example/show", "mine")])
    monkeypatch.setattr(follow.devices, "resolves_inside", lambda host: False)

    def receive(request):
        sent.append(json.loads(request.content))
        return httpx.Response(204)

    with httpx.Client(transport=httpx.MockTransport(receive)) as transport:
        monkeypatch.setattr(follow, "client", transport)
        follow.tick()
        follow.flush()
        expected = {"a": 20000, "b": 40000}
        assert {k: times(rows)["0"] for k, rows in sent[0]["upcoming"].items()} == expected
        for s in sent[0]["sessions"]:
            assert s["notes_url"] == f"/api/v1/media/{kind}/7/notes?version={s['media_version']}"
            assert times(client.get(s["notes_url"]).json()["notes"])["0"] == expected[s["id"]]
        assert ".mkv" not in json.dumps(sent)
        sessions[0]["PlayState"]["MediaSourceId"] = "73"
        follow.tick()
        follow.flush()
        assert times(sent[1]["upcoming"]["a"])["0"] == 40000
        (root / "short.mkv").unlink()
        base = f"/api/v1/media/{kind}/7/notes"
        for version in [-1, 0, 2]:
            assert client.get(base, params={"version": version}).status_code == 404
        assert times(client.get(base).json()["notes"])["0"] == 40000
        assert times(client.get(base + "?version=1").json()["notes"])["0"] == 40000
