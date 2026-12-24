"""Hostile or careless input from the network: counted per visitor, kept inside the home network, and answered with
a sentence instead of a server error."""

import re

import pytest
from fastapi.testclient import TestClient

from factrack.config import Store
from factrack.importer import parse
from factrack.service import Service
from factrack.web import app as webapp
from factrack.web.app import create_app


@pytest.fixture
def made(tmp_path, monkeypatch):
    monkeypatch.setattr(webapp.time, "sleep", lambda s: None)
    store = Store(tmp_path / "config")
    media = tmp_path / "media" / "Heat (1995) {imdb-tt0113277}"
    media.mkdir(parents=True)
    (media / "Heat (1995).mkv").write_bytes(b"x" * 100)
    store.update_settings(media_roots=[str(tmp_path / "media")], media_folders=[str(tmp_path / "media")],
                          setup_complete=True)
    app = create_app(store, Service(store), background=False)
    return app, store


def client(app, peer="192.168.1.20"):
    return TestClient(app, base_url="http://192.168.1.5:8642", client=(peer, 4000), raise_server_exceptions=False)


# ---- sign-in lockout behind a reverse proxy ----

def test_a_stranger_guessing_through_the_proxy_does_not_lock_out_other_visitors(made):
    app, _ = made
    proxy = "172.17.0.5"
    assert client(app, proxy).post("/api/ui/password", json={"new": "correct horse"}).status_code == 200
    stranger = {"X-Forwarded-For": "203.0.113.9"}
    codes = [client(app, proxy).post("/api/ui/login", json={"password": f"guess {i}"}, headers=stranger).status_code
             for i in range(11)]
    assert codes == [401] * 10 + [429]
    owner = client(app, proxy).post("/api/ui/login", json={"password": "correct horse"},
                                    headers={"X-Forwarded-For": "198.51.100.7"})
    assert owner.status_code == 200
    # the stranger can't dodge the lock by claiming to be someone else in front of the proxy's own entry
    again = client(app, proxy).post("/api/ui/login", json={"password": "x"},
                                    headers={"X-Forwarded-For": "198.51.100.7, 203.0.113.9"})
    assert again.status_code == 429


def test_a_direct_visitor_cannot_pick_their_own_address(made):
    app, _ = made
    client(app).post("/api/ui/password", json={"new": "correct horse"})
    outside = "8.8.4.4"  # not a proxy on this network: its X-Forwarded-For is only its own claim
    codes = [client(app, outside).post("/api/ui/login", json={"password": "x"},
                                       headers={"X-Forwarded-For": f"10.0.0.{i}"}).status_code for i in range(11)]
    assert codes[-1] == 429


def test_pairing_requests_are_counted_per_visitor_behind_a_proxy(made):
    app, _ = made
    proxy = client(app, "172.17.0.5")
    for _ in range(2):
        assert proxy.post("/api/v1/pair", json={"name": "A"}, headers={"X-Forwarded-For": "203.0.113.9"}).status_code == 200
    assert proxy.post("/api/v1/pair", json={"name": "A"}, headers={"X-Forwarded-For": "203.0.113.9"}).status_code == 429
    assert proxy.post("/api/v1/pair", json={"name": "B"}, headers={"X-Forwarded-For": "198.51.100.7"}).status_code == 200


# ---- what you own stays on your network ----

def test_other_web_sites_cannot_ask_which_files_are_here(made):
    app, _ = made
    c = client(app)
    r = c.get("/api/v1/match", params={"name": "Heat (1995).mkv"}, headers={"Origin": "https://elsewhere.example"})
    assert r.status_code == 200 and r.json()["file"]
    assert "access-control-allow-origin" not in r.headers
    assert c.get("/api/v1/tracks", headers={"Origin": "https://elsewhere.example"}).headers["access-control-allow-origin"] == "*"


@pytest.mark.parametrize("headers", [{"X-Forwarded-For": "8.8.8.8"}, {"X-Real-IP": "8.8.8.8"},
                                     {"Forwarded": "for=8.8.8.8"}, {"Forwarded": "For=8.8.8.8;proto=https"},
                                     {"Forwarded": 'FOR="[2606:4700::1111]:4711"'}, {"Forwarded": "for=unknown"},
                                     {"Forwarded": "by=10.0.0.1;for=_hidden"}, {"Forwarded": "for=10.0.0.2, for=8.8.8.8"}])
def test_a_visitor_from_outside_gets_no_files_however_the_proxy_reports_them(made, headers):
    app, _ = made
    assert client(app).get("/api/v1/media/files", headers=headers).status_code == 403


@pytest.mark.parametrize("headers", [{}, {"X-Real-IP": "192.168.1.30"}, {"Forwarded": "For=192.168.1.30"},
                                     {"Forwarded": 'for="[fd00::5]:4711";by=10.0.0.1'}, {"X-Forwarded-For": "100.64.0.9"}])
def test_devices_at_home_still_get_their_files(made, headers):
    app, _ = made
    assert client(app).get("/api/v1/media/files", headers=headers).status_code == 200


# ---- settings that reach the subtitle files ----

@pytest.mark.parametrize("prefix", ["\n-->\n", "a\nb", "\x00", "\r", "-->", "{\\an8}", "<i>", "\u2028", "\x9b"])
def test_the_note_prefix_cannot_break_a_subtitle_file(made, prefix):
    app, store = made
    r = client(app).post("/api/ui/settings", json={"sub_prefix": prefix})
    assert r.status_code == 400 and "prefix" in r.json()["detail"]
    assert store.settings.sub_prefix == "ⓘ "


@pytest.mark.parametrize("prefix", ["", "ⓘ ", "* ", "[i] ", "💡 ", "- ", "Fact: "])
def test_ordinary_prefixes_are_still_fine(made, prefix):
    app, store = made
    assert client(app).post("/api/ui/settings", json={"sub_prefix": prefix}).status_code == 200
    assert store.settings.sub_prefix == prefix


@pytest.mark.parametrize("seconds,ok", [(0, False), (-1, False), (29, False), (10**12, False), (30, True), (60, True),
                                        (300, True), (3600, True)])
def test_the_fill_stretch_must_be_a_sensible_length(made, seconds, ok):
    app, store = made
    r = client(app).post("/api/ui/settings", json={"fill_every_s": seconds})
    assert r.status_code == (200 if ok else 400)
    assert store.settings.fill_every_s == (seconds if ok else 120)


# ---- a sentence, not a server error ----

def test_a_subtitle_time_with_thousands_of_digits_is_skipped_when_fitting(made):
    app, _ = made
    body = "1\n" + "9" * 100_000 + ":00:01,000 --> 00:00:02,000\nx\n"
    r = client(app).post("/api/v1/tracks/movies/tt0113277/fit", content=body.encode())
    assert r.status_code == 400 and "No subtitle lines" in r.json()["detail"]


def test_deeply_nested_json_is_not_a_list_of_notes():
    got = parse("[" * 50_000, [], [])
    assert got["notes"] == [] and "nested" in got["problems"][0]["why"]


@pytest.mark.parametrize("route", ["check", "signin", "quickconnect"])
@pytest.mark.parametrize("url", [5, ["http://x"], {"a": 1}, None, True])
def test_an_address_that_isnt_text_is_refused_plainly(made, route, url):
    app, _ = made
    r = client(app).post(f"/api/ui/jellyfin/{route}", json={"url": url, "username": "u", "password": "p"})
    assert r.status_code == 400 and "http://" in r.json()["detail"]


# ---- hooks leave this network ----

def test_a_hook_name_that_leads_into_the_home_network_is_refused(tmp_path):
    from factrack.nowplaying import Devices, _resolves_inside
    assert _resolves_inside("localhost") and _resolves_inside("127.0.0.1") and not _resolves_inside("no-such-name.invalid")
    d = Devices(tmp_path)
    device = {"hooks": []}
    d.resolves_inside = lambda host: host == "router.example.com"
    with pytest.raises(ValueError, match="on the internet"):
        d.add_hook(device, "https://router.example.com/hook")
    assert d.add_hook(device, "https://push.example.com/hook")["id"]


# ---- values of the wrong kind ----

@pytest.mark.parametrize("body", [b"NaN", b'{"title": Infinity}', b"\xff"])
def test_a_body_that_cant_be_quoted_back_is_still_answered(made, body):
    app, _ = made
    r = client(app).post("/api/ui/plex/connect", content=body, headers={"content-type": "application/json"})
    assert 400 <= r.status_code < 500


def test_an_origin_that_is_no_address_is_refused(made):
    app, _ = made
    r = client(app).post("/api/ui/scan", headers={"Origin": "http://["})
    assert r.status_code == 403


def test_a_title_that_isnt_text_never_reaches_the_library(made):
    app, store = made
    c = client(app)
    app.state.service.scan()
    key = next(iter(app.state.service.items))
    for title in (0.5, ["x"], {"a": 1}, True):
        assert c.post(f"/api/ui/items/{key}/match", json={"imdb": "tt0113277", "title": title}).status_code == 200
        app.state.service.scan()
        assert c.get("/api/ui/items").status_code == 200
        assert c.get("/api/v1/media/files").status_code == 200
        assert c.get(f"/api/ui/items/{key}/import-template").status_code < 500


# ---- lists of facts with something in them of the wrong kind ----

GOOD = {"format": "factrack-bundle/0.2", "title": "Heat", "ids": {"imdb": "tt0113277"}, "license": "CC-BY-SA-4.0",
        "reference": {"runtime_ms": 600_000}, "official": ["a"],
        "notes": [{"id": "a", "start_ms": 1000, "duration_ms": 5000, "text": "A fact.", "category": "production",
                   "lang": "en", "origin": "human", "reviewed": True, "spoiler": False, "sources": []}]}


@pytest.mark.parametrize("wrong", [
    {"format": ["factrack-bundle/0.2"]}, {"notes": 1}, {"notes": [None, 3]}, {"reference": [{}]}, {"official": [["a"]]},
    {"official": 5}, {"reference": {"runtime_ms": "long"}}, {"format": "factrack/0.1", "notes": 7},
    {"format": "factrack/0.1", "notes": [{"text": "no id"}, "x"]},
    {"notes": [dict(GOOD["notes"][0], translations=["de"], sources=4, duration_ms="5")]}])
def test_a_list_of_facts_of_the_wrong_kind_is_said_to_be_wrong(wrong):
    from factrack.validate import validate_track
    assert validate_track(dict(GOOD, **wrong))


@pytest.mark.parametrize("wrong", [{"official": [["a"], "a"]}, {"official": 5}, {"reference": [{}]}])
def test_saving_a_list_of_facts_of_the_wrong_kind(made, wrong):
    app, store = made
    app.state.service.scan()
    key = next(iter(app.state.service.items))
    r = client(app).put(f"/api/ui/items/{key}/track", json=dict(GOOD, **wrong))
    assert r.status_code < 500


# ---- a community that publishes something damaged ----

@pytest.mark.parametrize("escaped", [True, False])
def test_half_a_character_in_a_communitys_file(made, escaped):
    """An emoji cut in two is valid JSON, and one of them took down the list of every title for apps."""
    import json
    import httpx
    app, store = made
    fact = dict(GOOD["notes"][0], text="A fact \ud83d.", sources=[{"name": "x", "url": "http://[", "quote": "q"}])
    whole = dict(fact, id="b", text="Another 😀.")
    files = {"/index.json": {"format": "factrack-index/0.2", "titles": [{"path": "movies/tt0113277", "notes": 2}]},
             "/movies/tt0113277/bundle.json": dict(GOOD, title="Heat \udc00", notes=[fact, whole], official=["a", "b"])}

    def answer(request):
        body = files.get(request.url.path)
        return httpx.Response(200, content=json.dumps(body, ensure_ascii=escaped).encode("utf-8", "surrogatepass")
                              ) if body else httpx.Response(404)

    store.update_settings(community_enabled=True, community_url="https://facts.example")
    app.state.service.http_transport = httpx.MockTransport(answer)
    app.state.service.scan()
    key, c = next(iter(app.state.service.items)), client(app)
    for path in ("/api/v1/tracks", "/api/v1/tracks/movies/tt0113277", f"/api/ui/items/{key}",
                 "/api/v1/tracks/movies/tt0113277/quality"):
        assert c.get(path).status_code == 200, path
    texts = [n["text"] for n in app.state.service.community_bundle("movies/tt0113277")["notes"]]
    assert re.sub(r"\?+", "?", texts[0]) == "A fact ?." and texts[1] == "Another 😀."


def test_a_fact_no_subtitle_file_could_hold_is_left_out():
    from factrack.service import usable_bundle
    fact = GOOD["notes"][0]
    late, long = dict(fact, id="late", start_ms=2**70), dict(fact, id="long", text="x" * 30_000)
    assert [n["id"] for n in usable_bundle(dict(GOOD, notes=[late, fact, long]))["notes"]] == ["a"]


def test_a_proxy_that_passes_on_another_host_still_lets_you_change_things(made):
    """nginx with "proxy_set_header Host $host" leaves the port out, and without that line sends the container's own
    name: every page opened and every change was refused. Over https the browser says it's the same site."""
    c = client(made[0])
    ours = {"Host": "192.168.1.20", "Origin": "https://192.168.1.20:8443"}
    r = c.post("/api/ui/settings", json={"notes_level": "light"}, headers=ours)
    assert r.status_code == 403 and "proxy_set_header Host $http_host" in r.json()["detail"]
    assert c.post("/api/ui/settings", json={"notes_level": "light"},
                  headers=dict(ours, **{"Sec-Fetch-Site": "same-origin"})).status_code == 200
    for site in ("same-site", "cross-site", "none"):  # a page on another port or domain
        assert c.post("/api/ui/settings", json={"notes_level": "light"},
                      headers=dict(ours, **{"Sec-Fetch-Site": site})).status_code == 403
    assert c.post("/api/ui/settings", json={"notes_level": "light"}, headers={
        "Host": "rebound.example", "Origin": "http://rebound.example", "Sec-Fetch-Site": "same-origin"}).status_code == 403
