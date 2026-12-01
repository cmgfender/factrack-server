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
    s = fk.Session(v["track"], v["ts_zero"])
    states = [{"track": s.track, "fitted": s.fitted, "stats": s.stats}]
    for feed in v["feeds"]:
        s.add_subtitles(feed)
        states.append({"track": s.track, "fitted": s.fitted, "stats": s.stats})
    assert states == v["expected"]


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
