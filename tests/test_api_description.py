"""openapi.json says what each call answers, the answers match it, and an unchanged one costs nothing. No network."""

import pytest
from fastapi.testclient import TestClient

from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import Service
from factrack.web.app import create_app

NOTE = {"id": "n1", "start_ms": 5000, "duration_ms": 8000, "lang": "en", "text": "A fact.", "category": "production",
        "anchor": {"text": "Hello there, friend.", "cue_start_ms": 5000, "near": [{"text": "Hi.", "cue_start_ms": 9000}]},
        "origin": "ai", "reviewed": False, "translations": {"fr": {"text": "Un fait."}},
        "sources": [{"name": "S", "url": "https://example.org/a", "quote": "A fact."}]}
KINDS = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool, "number": (int, float), "null": type(None)}


def check(value, schema, parts, where="answer"):
    if "$ref" in schema:
        schema = parts[schema["$ref"].rsplit("/", 1)[1]]
    kinds = schema.get("type")
    if kinds is None:
        return
    kinds = kinds if isinstance(kinds, list) else [kinds]
    assert any(isinstance(value, KINDS[k]) and not (isinstance(value, bool) and k in ("integer", "number")) for k in kinds), \
        f"{where} is {value!r}, not {kinds}"
    if "enum" in schema:
        assert value in schema["enum"], where
    if isinstance(value, dict):
        props = schema.get("properties", {})
        assert set(schema.get("required", [])) <= set(value), f"{where} lacks {set(schema.get('required', [])) - set(value)}"
        if props and "additionalProperties" not in schema:
            assert set(value) <= set(props), f"{where} has undescribed {set(value) - set(props)}"
        for k, v in value.items():
            check(v, props.get(k) or schema.get("additionalProperties") or {}, parts, f"{where}.{k}")
    if isinstance(value, list):
        for v in value:
            check(v, schema.get("items", {}), parts, where + "[]")


@pytest.fixture
def world(tmp_path):
    video = tmp_path / "media" / "Heat (1995)" / "Heat (1995).mkv"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"0" * 2000)
    video.with_name("Heat (1995).en.srt").write_text("1\n00:00:05,000 --> 00:00:07,000\nHello there, friend.\n")
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, community_enabled=False, media_folders=[str(tmp_path / "media")])
    service = Service(store)
    service._ensure_worker = lambda: None
    item = PlexItem("file-abc", "Heat", 1995, "movie", [str(video)], imdb="tt0113277", source="files")
    service.items, service.index_loaded = {"file-abc": item}, True
    service.scan = lambda: 1
    store.save_track("movies/tt0113277", {"format": "factrack-bundle/0.2", "title": "Heat", "ids": {"imdb": "tt0113277"},
                                          "official": ["n1"], "notes": [NOTE]})
    return store, service, TestClient(create_app(store, service), client=("192.168.1.9", 5000))


CALLS = {"/.well-known/factrack": "", "/api/v1/highlights": "", "/api/v1/tracks": "", "/api/v1/tracks/{track_id}": "",
         "/api/v1/tracks/{track_id}/bundle": "", "/api/v1/tracks/{track_id}/notes": "?from_ms=0&to_ms=60000",
         "/api/v1/tracks/{track_id}/more": "", "/api/v1/media": "",
         "/api/v1/media/{library}/{item}/notes": "", "/api/v1/media/{library}/{item}/generate": "", "/api/v1/media/files": "",
         "/api/v1/media/files/{item}/subtitles": "", "/api/v1/match": "?name=Heat (1995).mkv", "/api/v1/status": "", "/healthz": ""}


def test_answers_are_as_described(world):
    _, _, web = world
    spec = web.get("/openapi.json").json()
    parts = spec["components"]["schemas"]
    for path, query in CALLS.items():
        url = path.format(track_id="movies/tt0113277", library="files", item="abc") + query
        r = web.get(url)
        assert r.status_code == 200, (url, r.text)
        check(r.json(), spec["paths"][path]["get"]["responses"]["200"]["content"]["application/json"]["schema"], parts, path)
    r = web.post("/api/v1/tracks/movies/tt0113277/fit", content="1\n00:00:08,000 --> 00:00:09,000\nHello there, friend.\n")
    check(r.json(), spec["paths"]["/api/v1/tracks/{track_id}/fit"]["post"]["responses"]["200"]["content"]["application/json"]["schema"], parts)
    started = web.post("/api/v1/pair", json={"name": "Phone"}).json()
    of = lambda p, m: spec["paths"][p][m]["responses"]["200"]["content"]["application/json"]["schema"]  # noqa: E731
    check(started, of("/api/v1/pair", "post"), parts)
    check(web.get("/api/v1/pair/" + started["request"]).json(), of("/api/v1/pair/{request_id}", "get"), parts)
    check(web.get("/api/v1/match?name=zzz").json(), parts["Error"], parts)


def test_every_call_says_what_it_answers(world):
    spec = world[2].get("/openapi.json").json()
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            content = op["responses"]["200"]["content"]
            assert all(c["schema"] for c in content.values()), (method, path)


def test_an_unchanged_answer_is_empty(world):
    store, service, web = world
    url = "/api/v1/tracks/movies/tt0113277"
    first = web.get(url, headers={"Origin": "https://player.example"})
    tag = first.headers["etag"]
    assert "etag" in first.headers["access-control-expose-headers"].lower()
    for sent in (tag, tag.removeprefix("W/"), f'"x", {tag}', "*"):
        same = web.get(url, headers={"If-None-Match": sent})
        assert (same.status_code, same.content, same.headers["etag"]) == (304, b"", tag)
    store.save_track("movies/tt0113277", {**store.load_track("movies/tt0113277"), "notes": [{**NOTE, "text": "Corrected."}]})
    service.forget_community(None)
    now = web.get(url, headers={"If-None-Match": tag})
    assert now.status_code == 200 and "Corrected." in now.text and now.headers["etag"] != tag
    assert "etag" not in web.get("/api/v1/media/files/abc/generate").headers
    assert "etag" not in web.get("/api/v1/tracks/movies/tt9999999").headers
    video = web.get("/api/v1/media/files/abc/stream", headers={"Range": "bytes=0-9"})
    assert video.status_code == 206 and len(video.content) == 10


def answered(web, spec, method, path, code=200, **how):
    """The answer to a call, held against what openapi.json says about that code."""
    route = how.pop("route", path.split("?")[0])
    r = web.request(method, path, **how)
    assert r.status_code == code, (path, r.status_code, r.text)
    said = spec["paths"][route][method.lower()]["responses"]
    said = said.get(str(code)) or said[f"{code // 100}XX"]
    kind = r.headers["content-type"].split(";")[0]
    [(as_kind, how_said)] = said["content"].items()
    assert kind == as_kind or as_kind.endswith("/*") and kind.startswith(as_kind[:-1]), (path, kind, as_kind)
    if kind == "application/json":
        check(r.json(), how_said["schema"], spec["components"]["schemas"], path)
    return r


def test_asking_for_only_some_facts_answers_as_described(world):
    _, _, web = world
    spec = web.get("/openapi.json").json()
    for path in ("/api/v1/tracks/{track_id}", "/api/v1/media/{library}/{item}/notes"):
        url = path.format(track_id="movies/tt0113277", library="files", item="abc")
        picked = answered(web, spec, "GET", url + "?set=all&categories=production&spoilers=false&lang=fr", route=path).json()
        assert picked["selection"]["spoilers"] is False and picked["selection"]["categories"] == ["production"]
        assert picked["notes"][0]["text"] == "Un fait."


def test_a_title_without_ids_still_answers_as_described(world):
    """`ids` was null in answers that promise an object, for a title whose file has none: a strict app stopped reading
    the whole list."""
    store, _, web = world
    spec = web.get("/openapi.json").json()
    store.save_track("movies/tt0113277", {"format": "factrack-bundle/0.2", "title": "Heat", "episode": None,
                                          "generated": {"by": "some-model"}, "reference": {"edition": None},
                                          "official": ["n1"], "notes": [{**NOTE, "format": "factrack-note/0.2"}]})
    for path in ("/api/v1/tracks", "/api/v1/tracks/{track_id}", "/api/v1/tracks/{track_id}/bundle", "/api/v1/media/{library}/{item}/notes"):
        answered(web, spec, "GET", path.format(track_id="movies/tt0113277", library="files", item="abc"), route=path)


def test_a_copy_of_another_cut_answers_as_described(world):
    store, service, web = world
    spec = web.get("/openapi.json").json()
    service.items["file-abc"].extra["edition"] = "Director's Cut"
    store.save_track("movies/tt0113277", {
        "format": "factrack-bundle/0.2", "title": "Heat", "ids": {"imdb": "tt0113277"}, "official": ["n1"], "notes": [NOTE],
        "reference": {"runtime_ms": 600000, "edition": "Theatrical Cut"},
        "editions": [{"edition": "Director's Cut", "runtime_ms": 660000, "map": [[0, 600000, 60000]]}]})
    path = "/api/v1/media/{library}/{item}/notes"
    got = answered(web, spec, "GET", path.format(library="files", item="abc"), route=path).json()
    assert got["notes"]


def test_asking_for_facts_and_for_a_part_of_a_video_answer_as_described(world):
    _, _, web = world
    spec = web.get("/openapi.json").json()
    make, video = "/api/v1/media/{library}/{item}/generate", "/api/v1/media/files/{item}/stream"
    assert "started" in answered(web, spec, "POST", "/api/v1/media/files/abc/generate", route=make).json()
    assert "started" in answered(web, spec, "POST", "/api/v1/tracks/movies/tt0113277/more", route="/api/v1/tracks/{track_id}/more").json()
    for code, part in ((200, {}), (206, {"range": "bytes=0-9"}), (416, {"range": "bytes=99999-"})):
        answered(web, spec, "GET", "/api/v1/media/files/abc/stream", code, route=video, headers=part)
    for kind in ("srt", "vtt"):
        answered(web, spec, "GET", "/api/v1/tracks/movies/tt0113277." + kind, route="/api/v1/tracks/{track_id}." + kind)
    answered(web, spec, "GET", "/api/v1/media/files/zzz/notes", 404, route="/api/v1/media/{library}/{item}/notes")
