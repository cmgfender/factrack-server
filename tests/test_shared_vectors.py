"""The server fits notes with the same rules as every player: the Factrack spec's shared vectors (copied from
cmgfender/factrack tests/vectors) must come out exactly, and so must the fit endpoint for players."""
import json
from pathlib import Path

import pytest

from factrack import client as fk

SHARED = Path(__file__).parent / "vectors" / "shared"


@pytest.mark.parametrize("vec", sorted((SHARED / "sync").glob("*.json")), ids=lambda p: p.stem)
def test_sync_vectors(vec):
    v = json.loads(vec.read_text(encoding="utf-8"))
    track, stats = fk.sync(v["track"], fk.parse_srt(v["dialogue_srt"]))
    assert track == v["expected"]["track"] and stats == v["expected"]["stats"]


@pytest.mark.parametrize("vec", sorted((SHARED / "session").glob("*.json")), ids=lambda p: p.stem)
def test_session_vectors(vec):
    v = json.loads(vec.read_text(encoding="utf-8"))
    s = fk.Session(v["track"], v["ts_zero"], edition=v.get("edition"), duration_ms=v.get("duration_ms"))
    states = [{"track": s.track, "fitted": s.fitted, "stats": s.stats}]
    for feed in v["feeds"]:
        s.add_subtitles(feed)
        states.append({"track": s.track, "fitted": s.fitted, "stats": s.stats})
    assert states == v["expected"]


def test_cut_vectors():
    for c in json.loads((SHARED / "cut.json").read_text(encoding="utf-8")):
        track, stats = fk.to_cut(c["track"], c["edition"], c["duration_ms"])
        assert {"track": track, "stats": stats} == c["expected"], c["name"]


def test_timestamp_map_vectors():
    for c in json.loads((SHARED / "parse-timestamp-map.json").read_text(encoding="utf-8")):
        assert fk.parse_srt(c["text"], c["ts_zero"]) == c["expected"]


def test_players_can_post_their_subtitles_and_get_fitted_notes(tmp_path):
    from fastapi.testclient import TestClient
    from factrack.config import Store
    from factrack.service import Service
    import factrack.web.app as appmod

    v = json.loads((SHARED / "sync" / "01-logo-shift-split-and-reworded.json").read_text(encoding="utf-8"))
    t = v["track"]
    bundle = {"format": "factrack-bundle/0.2", "title": t["title"], "ids": t["ids"], "license": t["license"],
              "reference": t["reference"], "official": [n["id"] for n in t["notes"]],
              "notes": [dict(n, lang="en") for n in t["notes"]]}
    store = Store(tmp_path)
    store.save_track("movies/tt0000001", bundle)
    svc = Service(store)
    client = TestClient(appmod.create_app(store, svc, background=False))
    url = "/api/v1/tracks/movies/tt0000001/fit?source=server&set=all&level=heavy"
    r = client.post(url, content=v["dialogue_srt"], headers={"content-type": "text/plain"})
    assert r.status_code == 200, r.text
    got = r.json()
    plain = client.get("/api/v1/tracks/movies/tt0000001?source=server&set=all&level=heavy").json()
    assert (got["track"], got["stats"]) == tuple(fk.sync(plain, fk.parse_srt(v["dialogue_srt"])))
    assert got["stats"]["anchored"] == 6 and all(n["sync"]["method"] for n in got["track"]["notes"])
    assert client.post(url, content="not subtitles").status_code == 400
    assert client.post("/api/v1/tracks/movies/tt9/fit?source=server", content=v["dialogue_srt"]).status_code == 404


# The Reader, Merger and Renderer vectors too: a Server is all three (SPEC 1), so its vendored client.py must keep
# passing them. Refresh tests/vectors/shared from cmgfender/factrack tests/vectors whenever they change there.

@pytest.mark.parametrize("vec", sorted((SHARED / "compile").glob("*.json")), ids=lambda p: p.stem)
def test_compile_vectors(vec):
    v = json.loads(vec.read_text(encoding="utf-8"))
    for key, want in v["expected"].items():
        (which, level), lang = key.split(".")[0].split("-"), key.split(".")[1]
        assert fk.compile_track(v["bundle"], which, level, lang) == want, key


def test_compile_option_vectors():
    for c in json.loads((SHARED / "compile-options.json").read_text(encoding="utf-8")):
        assert fk.compile_track(c["bundle"], **c["args"]) == c["expected"], c["args"]


def test_merge_vectors():
    m = json.loads((SHARED / "merge.json").read_text(encoding="utf-8"))
    for c in m["merge_all"]:
        assert fk.merge_all(c["bundles"], fk.parse_srt(c["srt"]) if c["srt"] else None) == c["expected"], c["name"]
    for c in m["merge_bundles"]:
        assert fk.merge_bundles(c["own"], c["community"], fk.parse_srt(c["srt"]) if c["srt"] else None) == c["expected"], c["name"]


@pytest.mark.parametrize("vec", sorted((SHARED / "render").glob("*.json")), ids=lambda p: p.stem)
def test_render_vectors(vec):
    track = json.loads(vec.read_text(encoding="utf-8"))
    assert fk.to_srt(track) == vec.with_suffix(".srt").read_text(encoding="utf-8")
    assert fk.to_vtt(track) == vec.with_suffix(".vtt").read_text(encoding="utf-8")


@pytest.mark.parametrize("vec", sorted((SHARED / "render-combined").glob("*.json")), ids=lambda p: p.stem)
def test_render_combined_vectors(vec):
    v = json.loads(vec.read_text(encoding="utf-8"))
    cues = fk.parse_srt(v["dialogue_srt"])
    assert fk.to_combined_srt(v["track"], cues) == v["expected_srt"]
    assert fk.to_combined_srt(v["track"], cues, italic=False) == v["expected_srt_no_italic"]


def test_contribute_vectors():
    for c in json.loads((SHARED / "contribute.json").read_text(encoding="utf-8")):
        assert [list(p) for p in fk.contribute_params(c["note"], c["title"])] == c["params"]
        assert fk.contribute_url(c["note"], c["title"]) == c["url"]


def test_notes_window_holds_only_notes_on_screen_in_it(tmp_path):
    """SPEC 10: /notes?from_ms=&to_ms= gives the notes on screen at some moment of the window. A note's last moment
    is start + duration - 1 (SPEC 5), so one that ends exactly at from_ms isn't in it."""
    from fastapi.testclient import TestClient
    from factrack.config import Store
    from factrack.service import Service
    import factrack.web.app as appmod

    v = json.loads((SHARED / "sync" / "01-logo-shift-split-and-reworded.json").read_text(encoding="utf-8"))
    t = v["track"]
    bundle = {"format": "factrack-bundle/0.2", "title": t["title"], "ids": t["ids"], "license": t["license"],
              "reference": t["reference"], "official": [n["id"] for n in t["notes"]],
              "notes": [dict(n, lang="en") for n in t["notes"]]}
    store = Store(tmp_path)
    store.save_track("movies/tt0000001", bundle)
    c = TestClient(appmod.create_app(store, Service(store), background=False))
    first = sorted(t["notes"], key=lambda n: n["start_ms"])[0]
    end = first["start_ms"] + first["duration_ms"]
    url = "/api/v1/tracks/movies/tt0000001/notes?source=server&set=all&level=heavy"
    got = lambda a, b: [n["id"] for n in c.get(f"{url}&from_ms={a}&to_ms={b}").json()["notes"]]  # noqa: E731
    assert first["id"] in got(end - 1, end - 1)
    assert first["id"] not in got(end, end)
    assert got(first["start_ms"], first["start_ms"])[:1] == [first["id"]]


def test_identify_vectors():
    """SPEC Appendix D: the same answer as every library for a plain file's path and .nfo files."""
    for case in json.loads((SHARED / "identify.json").read_text(encoding="utf-8")):
        assert fk.identify(case["path"], case.get("nfo"), case.get("show_nfo")) == case["expected"], case["path"]


def test_hash_vectors():
    for case in json.loads((SHARED / "hash.json").read_text(encoding="utf-8")):
        data = bytes((i * 31 + 7) & 255 for i in range(case["size"]))
        n = min(fk.HASH_CHUNK, case["size"])
        assert fk.hash_parts(case["size"], data[:n], data[case["size"] - n:]) == case["expected"]


def test_apps_without_dialogue_can_ask_for_their_cut(tmp_path):
    """SPEC 10, 6.7: ?edition= and ?duration_ms= move the notes to that cut, on the track and its /notes, .srt
    and .vtt."""
    from fastapi.testclient import TestClient
    from factrack.config import Store
    from factrack.service import Service
    import factrack.web.app as appmod

    c = next(c for c in json.loads((SHARED / "cut.json").read_text(encoding="utf-8")) if c["name"] == "01-by-name")
    t = c["track"]
    bundle = {"format": "factrack-bundle/0.2", "title": t["title"], "ids": t["ids"], "license": t["license"],
              "reference": t["reference"], "editions": t["editions"], "official": [n["id"] for n in t["notes"]],
              "notes": [dict(n, lang="en") for n in t["notes"]]}
    store = Store(tmp_path)
    store.save_track("movies/tt0000001", bundle)
    client = TestClient(appmod.create_app(store, Service(store), background=False))
    base = "/api/v1/tracks/movies/tt0000001"
    q = "?source=server&set=all&level=heavy"
    plain = client.get(base + q).json()
    assert plain["editions"] == t["editions"]
    want = fk.to_cut(plain, "Theatrical Cut")[0]
    assert client.get(base + q + "&edition=Theatrical%20Cut").json() == want
    assert client.get(base + q + f"&duration_ms={t['editions'][0]['runtime_ms'] + 300000}").json() == want
    notes = client.get(base + "/notes" + q + "&edition=theatrical").json()["notes"]
    assert [n["id"] for n in notes] == [n["id"] for n in want["notes"]]
    assert client.get(base + ".srt" + q + "&edition=theatrical").text != client.get(base + ".srt" + q).text
    assert client.get(base + q + "&duration_ms=0").status_code == 400


# fit.json: the fitting cases with the dialogue given as cues. The Python, JavaScript and Dart SDKs pass the same file,
# so an app and this server place every note on the same millisecond.
FIT = json.loads((SHARED / "fit.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("c", FIT["sync"], ids=lambda c: c["name"])
def test_fit_sync_vectors(c):
    track, stats = fk.sync(c["track"], c["cues"], c.get("edition"), c.get("duration_ms"))
    assert stats == c["expected"]["stats"] and track == c["expected"]["track"]


def test_fit_merge_cue_combined_and_session_vectors():
    for c in FIT["merge_bundles"]:
        assert fk.merge_bundles(c["own"], c["community"], c["cues"]) == c["expected"], c["name"]
    for c in FIT["merge_all"]:
        assert fk.merge_all(c["bundles"], c["cues"]) == c["expected"], c["name"]
    for c in FIT["fitting_cues"]:
        assert fk.fitting_cues(c["cues"]) == c["expected"], c["name"]
    for c in FIT["combined"]:
        assert fk.to_combined_srt(c["track"], c["cues"]) == c["expected_srt"], c["name"]
    for c in FIT["session"]:
        s = fk.Session(c["track"])
        states = [{"track": s.track, "fitted": s.fitted, "stats": s.stats}]
        for feed in c["feeds"]:
            s.add_cues(feed)
            states.append({"track": s.track, "fitted": s.fitted, "stats": s.stats})
        assert states == c["expected"], c["name"]
