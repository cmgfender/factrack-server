"""Now playing (SPEC 10.1): phones and web pages follow what any player streams from the media server.

Fakes stand in for Plex's /status/sessions and Jellyfin's /Sessions, in the shapes those servers send."""

import json

import httpx
from fastapi.testclient import TestClient

from factrack import nowplaying as npm
from factrack.config import Store
from factrack.service import Service
from factrack.web import app as appmod


def plex_row(rating_key="42764", offset=3_252_000, state="playing", user="1", player="Living Room",
             product="Infuse", machine="atv-1", session="s1", kind="movie", **extra):
    return {"type": kind, "ratingKey": rating_key, "title": "Home Alone", "viewOffset": offset,
            "Player": {"state": state, "title": player, "product": product, "machineIdentifier": machine},
            "User": {"id": user, "title": "charles"}, "Session": {"id": session}, **extra}


def test_plex_sessions_read_movies_and_episodes_and_whose_they_are():
    rows = npm.plex_sessions({"Metadata": [
        plex_row(),
        plex_row("901", 60_000, "paused", user="7", machine="den", session="s2", kind="episode",
                 grandparentTitle="Twin Peaks", parentIndex=1, index=3),
        {"type": "track", "ratingKey": "5", "Player": {"state": "playing"}},  # music isn't followed
        plex_row(state="stopped", session="s3"),
    ]})
    assert [r["id"] for r in rows] == ["s1", "s2"]
    assert rows[0] == {"id": "s1", "mine": True, "player": {"id": "atv-1", "name": "Living Room", "product": "Infuse"},
                       "item": "42764", "title": "Home Alone", "episode": None, "state": "playing",
                       "position_ms": 3_252_000, "rate": 1.0}
    assert rows[1]["mine"] is False and rows[1]["episode"] == {"show": "Twin Peaks", "season": 1, "number": 3}
    assert npm.plex_sessions({}) == [] and npm.plex_sessions({"Metadata": [None, "x"]}) == []


def test_jellyfin_sessions_read_position_pause_and_speed():
    rows = npm.server_sessions([
        {"Id": "j1", "UserId": "ABCD-1234", "DeviceId": "d1", "DeviceName": "Bedroom TV", "Client": "Infuse",
         "NowPlayingItem": {"Id": "m1", "Type": "Movie", "Name": "Heat"},
         "PlayState": {"PositionTicks": 123_450_000, "IsPaused": True, "PlaybackRate": 1.5}},
        {"Id": "j2", "UserId": "other", "NowPlayingItem": {"Id": "e1", "Type": "Episode", "Name": "Pilot",
                                                             "SeriesName": "Twin Peaks", "ParentIndexNumber": 1,
                                                             "IndexNumber": 1}, "PlayState": {}},
        {"Id": "j3", "UserId": "abcd1234"},  # signed in, nothing playing
    ], "abcd1234")
    assert [r["id"] for r in rows] == ["j1", "j2"]
    assert rows[0]["mine"] and rows[0]["state"] == "paused" and rows[0]["position_ms"] == 12_345 and rows[0]["rate"] == 1.5
    assert not rows[1]["mine"] and rows[1]["episode"]["show"] == "Twin Peaks" and rows[1]["state"] == "playing"
    assert npm.server_sessions({"not": "a list"}, "x") == []


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_the_position_runs_on_between_reports_and_a_seek_is_news():
    clock, now = Clock(), {"rows": [plex_row(offset=100_000)]}
    w = npm.Watcher(lambda: npm.plex_sessions({"Metadata": now["rows"]}), "plex", key_for=lambda i: "movies/tt0099785",
                    fitted_for=lambda i: True, clock=clock)
    assert w.poll() and w.version == 1
    clock.t += 4  # Plex still says 100 s: the player hasn't reported since
    assert not w.poll()
    s = w.answer()["sessions"][0]
    assert s["position_ms"] == 104_000 and s["age_ms"] == 4000 and s["key"] == "movies/tt0099785" and s["fitted"]
    assert s["notes_url"] == "/api/v1/media/plex/42764/notes" and s["library"] == "plex"
    clock.t += 6
    now["rows"] = [plex_row(offset=110_200)]  # an ordinary report: no news, the clock carries on from it
    assert not w.poll() and w.answer()["sessions"][0]["position_ms"] == 110_200
    now["rows"] = [plex_row(offset=110_200, state="paused")]
    assert w.poll() and w.version == 2
    clock.t += 30
    assert w.answer()["sessions"][0]["position_ms"] == 110_200  # paused: held
    now["rows"] = [plex_row(offset=2_000_000, state="paused")]
    assert w.poll() and w.version == 3  # a seek
    now["rows"] = [plex_row(offset=0, user="7", session="s9")]  # someone else on the server
    assert w.poll() and w.answer()["sessions"] == []  # only the paired account's own playback
    assert len(w.answer(mine_only=False)["sessions"]) == 1


def test_a_media_server_that_is_down_is_said_once_not_thrown():
    def down():
        raise httpx.ConnectError("refused")
    w = npm.Watcher(down, "plex")
    assert not w.poll() and w.error and w.answer() == {"sessions": []}


def test_pairing_gives_a_token_once_and_removing_the_device_ends_it(tmp_path):
    t = [1000.0]
    d = npm.Devices(tmp_path, clock=lambda: t[0])
    p = d.start("Charles's iPhone")
    assert len(p["code"]) == 6 and p["expires_in"] == npm.PAIR_TTL_S
    assert d.status(p["request"]) == {"state": "waiting"}
    assert d.waiting()[0]["name"] == "Charles's iPhone" and d.waiting()[0]["code"] == p["code"]
    assert d.decide(p["request"], True)
    got = d.status(p["request"])
    token = got.pop("token")
    assert got == {"state": "approved"} and d.status(p["request"]) == {"state": "approved"}  # given out once
    assert token not in (tmp_path / "devices.json").read_text()  # only a hash is kept
    dev = d.check("Bearer " + token)
    assert dev and dev["name"] == "Charles's iPhone" and d.check("Bearer nope") is None and d.check(None) is None
    assert npm.Devices(tmp_path).check("Bearer " + token)  # survives a restart
    assert d.remove(dev["id"]) and d.check("Bearer " + token) is None

    late = d.start("Old iPad")
    t[0] += npm.PAIR_TTL_S + 1
    assert d.status(late["request"]) == {"state": "expired"} and not d.decide(late["request"], True)
    refused = d.start("Stranger")
    assert d.decide(refused["request"], False) and d.status(refused["request"]) == {"state": "refused"}


def test_pairing_refuses_nameless_devices_and_floods(tmp_path):
    d = npm.Devices(tmp_path)
    try:
        d.start("   ")
        raise AssertionError("a nameless device was let in")
    except ValueError:
        pass
    for i in range(npm.MAX_PENDING):
        d.start(f"Phone {i}")
    try:
        d.start("One too many")
        raise AssertionError("no limit")
    except PermissionError:
        pass


def test_hooks_only_go_to_https(tmp_path):
    d = npm.Devices(tmp_path)
    d.decide(d.start("Phone")["request"], True)
    dev = d.devices[0]
    for bad in ("http://example.com/x", "ftp://example.com", "https://user:pw@example.com/", "", "https:///x"):
        try:
            d.add_hook(dev, bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    h = d.add_hook(dev, "https://push.example.com/la/abc")
    assert d.hooks() == ["https://push.example.com/la/abc"]
    assert d.delete_hook(dev, h["id"]) and d.hooks() == [] and not d.delete_hook(dev, h["id"])


def test_upcoming_notes_are_the_one_on_screen_and_the_next_ten_minutes():
    notes = [{"id": i, "start_ms": s, "duration_ms": 10_000} for i, s in (("a", 0), ("b", 95_000), ("c", 300_000),
                                                                           ("d", 701_000))]
    assert [n["id"] for n in npm.upcoming(notes, 100_000)] == ["b", "c"]


def plex_app(tmp_path, rows):
    def handler(request):
        if request.url.path == "/status/sessions":
            return httpx.Response(200, json={"MediaContainer": {"size": len(rows), "Metadata": rows}})
        return httpx.Response(404)
    store = Store(tmp_path / "config")
    store.update_settings(plex_url="http://tower:32400", plex_token="plex-tok", plex_name="Tower",
                          setup_complete=True, community_enabled=False)
    svc = Service(store, plex_transport=httpx.MockTransport(handler))
    return store, svc, TestClient(appmod.create_app(store, svc, background=False))


def pair(c) -> str:
    p = c.post("/api/v1/pair", json={"name": "Charles's iPhone"}).json()
    waiting = c.get("/api/ui/devices").json()["waiting"]
    assert [w["code"] for w in waiting] == [p["code"]]
    assert c.post(f"/api/ui/devices/pair/{p['request']}", json={"approve": True}).json() == {"ok": True}
    return c.get(f"/api/v1/pair/{p['request']}").json()["token"]


def test_a_paired_phone_sees_what_any_player_is_playing(tmp_path):
    rows = [plex_row(), plex_row("77", 5000, user="7", session="s2", machine="den")]
    _, _, c = plex_app(tmp_path, rows)
    assert c.get("/.well-known/factrack").json()["now_playing"] is True
    assert c.get("/api/v1/now-playing").status_code == 401  # private: only paired devices
    assert c.get("/api/v1/now-playing", headers={"Authorization": "Bearer guess"}).status_code == 401
    token = pair(c)
    auth = {"Authorization": "Bearer " + token}
    r = c.get("/api/v1/now-playing", headers=auth)
    assert r.status_code == 200
    s = r.json()["sessions"]
    assert len(s) == 1 and s[0]["player"]["product"] == "Infuse" and s[0]["position_ms"] >= 3_252_000
    assert s[0]["key"] is None and s[0]["notes_url"] == "/api/v1/media/plex/42764/notes"
    # Never readable from another web site, unlike the notes themselves.
    r = c.get("/api/v1/now-playing", headers=dict(auth, Origin="https://evil.example"))
    assert "access-control-allow-origin" not in {k.lower() for k in r.headers}
    assert "access-control-allow-origin" in {k.lower() for k in c.get("/api/v1/tracks", headers={"Origin": "https://x.example"}).headers}
    # The owner's own page sees it too, without pairing.
    assert c.get("/api/ui/now-playing").json()["sessions"][0]["title"] == "Home Alone"
    assert c.get("/now").status_code == 200
    # Removing the phone ends its access.
    dev = c.get("/api/ui/devices").json()["devices"][0]
    assert c.delete(f"/api/ui/devices/{dev['id']}").json() == {"ok": True}
    assert c.get("/api/v1/now-playing", headers=auth).status_code == 401


def test_pairing_from_another_web_site_is_refused(tmp_path):
    _, _, c = plex_app(tmp_path, [])
    r = c.post("/api/v1/pair", json={"name": "x"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert c.post("/api/v1/pair", json={"name": ""}).status_code == 400
    assert c.get("/api/v1/pair/nope").status_code == 404
    assert c.post("/api/ui/devices/pair/nope", json={"approve": True}).status_code == 404


def test_hooks_hear_what_is_playing_and_the_notes_coming_up(tmp_path):
    rows = [plex_row(offset=100_000)]
    _, _, c = plex_app(tmp_path, rows)
    token = pair(c)
    auth = {"Authorization": "Bearer " + token}
    assert c.post("/api/v1/now-playing/hooks", json={"url": "http://insecure.example/x"}, headers=auth).status_code == 400
    h = c.post("/api/v1/now-playing/hooks", json={"url": "https://push.example.com/la/1"}, headers=auth).json()
    sent = []

    def push(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200)
    follow = c.app.state.follow
    follow.client = httpx.Client(transport=httpx.MockTransport(push))
    follow.notes_for = lambda item: [{"id": "n1", "start_ms": 101_000, "duration_ms": 8000, "text": "A fact."},
                                     {"id": "n2", "start_ms": 5_000_000, "duration_ms": 8000, "text": "Much later."}]
    follow.tick()
    assert len(sent) == 1 and sent[0]["sessions"][0]["item"] == "42764"
    assert [n["id"] for n in sent[0]["upcoming"]["s1"]] == ["n1"]
    follow.tick()
    assert len(sent) == 1  # nothing changed: not sent again until the next change or 5 minutes
    rows[0] = plex_row(offset=100_000, state="paused")
    follow.tick()
    assert len(sent) == 2 and sent[1]["sessions"][0]["state"] == "paused" and sent[1]["upcoming"] == {}
    assert c.delete(f"/api/v1/now-playing/hooks/{h['id']}", headers=auth).json() == {"ok": True}
    rows[0] = plex_row(offset=900_000)
    follow.tick()
    assert len(sent) == 2


def test_plain_folders_have_no_players_to_follow(tmp_path):
    store = Store(tmp_path / "config")
    media = tmp_path / "media"
    media.mkdir()
    store.update_settings(media_roots=[str(media)], media_folders=[str(media)], setup_complete=True,
                          community_enabled=False)
    c = TestClient(appmod.create_app(store, Service(store), background=False))
    assert c.get("/.well-known/factrack").json()["now_playing"] is False
    assert "plain folders" in c.get("/api/ui/now-playing").json()["unavailable"]
    assert c.get("/api/ui/devices").json()["available"] is False
