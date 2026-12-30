"""Now playing (SPEC 10.1): phones and web pages follow what any player streams from the media server.

Fakes stand in for Plex's /status/sessions and Jellyfin's /Sessions, in the shapes those servers send."""

import json
import time

import httpx
import pytest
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
                       "position_ms": 3_252_000, "rate": 1.0, "user": {"id": "1", "name": "charles"}}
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


def test_browser_waits_for_a_fresh_position_after_joining_plex_mid_playback():
    clock = Clock()
    row = plex_row(offset=100000)
    w = npm.Watcher(lambda: npm.plex_sessions({"Metadata": [row]}), "plex", clock=clock)

    def browser():
        w.poll()
        return w.answer(for_browser=True)["sessions"][0]

    # The position may already be five seconds old when the watcher starts.
    assert browser()["waiting_for_position"]
    assert "waiting_for_position" not in w.answer()["sessions"][0]
    clock.t += 4
    estimate = browser()
    assert estimate["waiting_for_position"] and estimate["position_ms"] == 104000
    clock.t += 1
    row["viewOffset"] = 110000
    fresh = browser()
    assert "waiting_for_position" not in fresh and fresh["position_ms"] == 110000
    clock.t += 2
    assert "waiting_for_position" not in browser()

    # The same screen can still be playing when someone opens the page after an idle gap.
    clock.t += 120
    row["viewOffset"] = 230000
    assert browser()["waiting_for_position"]
    clock.t += 2
    row["Player"]["state"] = "paused"
    paused = browser()
    assert "waiting_for_position" not in paused and paused["position_ms"] == 230000
    row["Player"]["state"] = "playing"
    assert "waiting_for_position" not in browser()
    row["Player"]["machineIdentifier"] = "another-screen"
    assert browser()["waiting_for_position"]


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
    for bad in ("http://example.com/x", "ftp://example.com", "https://user:pw@example.com/", "", "https:///x",
                # the server's own network: a router, the cloud metadata address, another box's admin page
                "https://192.168.1.1/x", "https://localhost/x", "https://[::1]/x", "https://169.254.169.254/x",
                "https://router/x", "https://nas.local/x", "https://10.0.0.5:8443/x",
                # addresses nothing can be sent to
                "https://push.example.com:99999/x", "https://push.exa mple.com/x", "https://push.example.com/a\x00b"):
        try:
            d.add_hook(dev, bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    h = d.add_hook(dev, "https://push.example.com/la/abc")
    assert d.hooks() == [("https://push.example.com/la/abc", "mine")]
    assert d.delete_hook(dev, h["id"]) and d.hooks() == [] and not d.delete_hook(dev, h["id"])


def full_disk(*_):
    raise OSError(28, "No space left on device")


def test_a_full_settings_disk_never_turns_a_paired_phone_away(tmp_path, monkeypatch):
    d = npm.Devices(tmp_path, clock=(clock := Clock()))
    token = d.redeem(d.invite()["invite"], "Phone")
    monkeypatch.setattr(d, "_save", full_disk)
    assert d.check(f"Bearer {token}") is d.devices[0]
    clock.t += 3600
    assert d.check(f"Bearer {token}") is d.devices[0]
    assert d.devices[0]["last_seen"] == int(clock.t)


def test_a_phone_that_follows_for_an_hour_is_noted_a_few_times_not_every_minute(tmp_path, monkeypatch):
    d = npm.Devices(tmp_path, clock=(clock := Clock()))
    token = d.redeem(d.invite()["invite"], "Phone")
    saves, save = [], d._save
    monkeypatch.setattr(d, "_save", lambda: (saves.append(1), save()))
    for _ in range(360):
        clock.t += 10
        assert d.check(f"Bearer {token}")
    assert len(saves) <= 6
    assert int(clock.t) - d.devices[0]["last_seen"] <= 60


def test_a_change_that_cant_be_saved_did_not_happen(tmp_path, monkeypatch):
    d = npm.Devices(tmp_path)
    d.redeem(d.invite()["invite"], "Phone")
    dev = d.devices[0]
    hook = d.add_hook(dev, "https://push.example.com/a")
    was = json.loads(json.dumps(d.devices))
    request, invite = d.start("Second")["request"], d.invite()["invite"]
    with monkeypatch.context() as m:
        m.setattr(d, "_save", full_disk)
        for change in (lambda: d.decide(request, True), lambda: d.redeem(invite, "Third"), lambda: d.remove(dev["id"]),
                       lambda: d.set_follow(dev["id"], "everyone"), lambda: d.delete_hook(dev, hook["id"]),
                       lambda: d.add_hook(dev, "https://push.example.com/b")):
            with pytest.raises(OSError):
                change()
            assert d.devices == was and d.devices[0] is dev  # (an open event stream holds on to its device)
    # Once there is room again, the same request and the same QR code still work.
    assert d.decide(request, True) and d.redeem(invite, "Third") and len(d.devices) == 3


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


def pair(c, name="Charles's iPhone") -> str:
    p = c.post("/api/v1/pair", json={"name": name}).json()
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
    screen = c.get("/api/ui/now-playing").json()["sessions"][0]
    assert screen["title"] == "Home Alone" and screen["waiting_for_position"]
    assert "waiting_for_position" not in s[0]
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
    follow.flush()
    assert len(sent) == 1 and sent[0]["sessions"][0]["item"] == "42764"
    assert [n["id"] for n in sent[0]["upcoming"]["s1"]] == ["n1"]
    follow.tick()
    follow.flush()
    assert len(sent) == 1  # nothing changed: not sent again until the next change or 5 minutes
    rows[0] = plex_row(offset=100_000, state="paused")
    follow.tick()
    follow.flush()
    assert len(sent) == 2 and sent[1]["sessions"][0]["state"] == "paused" and sent[1]["upcoming"] == {}
    assert c.delete(f"/api/v1/now-playing/hooks/{h['id']}", headers=auth).json() == {"ok": True}
    rows[0] = plex_row(offset=900_000)
    follow.tick()
    follow.flush()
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


def test_a_slow_hook_never_holds_up_following():
    """Hooks are sent alongside: a hook that hangs doesn't stop the watcher reading what's playing."""
    import threading
    import time as _time
    gate = threading.Event()

    class W:
        version, library = 1, "plex"
        def hook_version(self): return self.version
        def busy(self): return True
        def poll(self): return False
        def answer(self, follow=None): return {"sessions": [{"id": "s1", "item": "1", "state": "paused", "position_ms": 0}]}

    class D:
        def hooks(self): return [("https://slow.example/hook", "mine")]

    def slow(request):
        gate.wait(5)
        return httpx.Response(200)
    watcher = W()
    f = npm.Follow(lambda: watcher, D(), lambda item: [], transport=httpx.MockTransport(slow))
    t0 = _time.monotonic()
    f.tick()
    W.version = 2
    f.tick()  # the first is still being sent: skipped, not queued behind it
    assert _time.monotonic() - t0 < 1
    gate.set()
    f.flush()


def test_a_household_member_follows_their_own_profile(tmp_path):
    """Plex counts only the server owner's playback (user 1) as "mine". A phone can follow one person's profile
    (a Plex Home member, a friend) or everyone's, chosen per device on the Settings page."""
    rows = [plex_row(), plex_row("77", 5000, user="7", session="s2", machine="den")]
    rows[1]["User"]["title"] = "sam"
    _, _, c = plex_app(tmp_path, rows)
    auth = {"Authorization": "Bearer " + pair(c)}
    assert [s["item"] for s in c.get("/api/v1/now-playing", headers=auth).json()["sessions"]] == ["42764"]
    listing = c.get("/api/ui/devices").json()
    dev = listing["devices"][0]
    assert dev["follow"] == "mine"
    assert {"id": "7", "name": "sam"} in listing["people"]  # seen playing, so offered
    assert c.post(f"/api/ui/devices/{dev['id']}/follow", json={"follow": ["7"]}).json() == {"ok": True}
    s = c.get("/api/v1/now-playing", headers=auth).json()["sessions"]
    assert [x["item"] for x in s] == ["77"] and s[0]["mine"] is True
    assert c.post(f"/api/ui/devices/{dev['id']}/follow", json={"follow": "everyone"}).json() == {"ok": True}
    assert len(c.get("/api/v1/now-playing", headers=auth).json()["sessions"]) == 2
    assert c.post(f"/api/ui/devices/{dev['id']}/follow", json={"follow": "nobody"}).status_code == 400
    assert c.post("/api/ui/devices/nope/follow", json={"follow": "mine"}).status_code == 404
    assert c.get("/api/ui/devices").json()["devices"][0]["follow"] == "everyone"  # kept with the device


def test_a_push_from_plex_reads_the_sessions_at_once():
    """Plex's own notifications (a play, pause, stop or seek) make the next read happen now, not a poll later."""
    w = npm.Watcher(lambda: [], "plex", clock=lambda: 100.0)
    w.wanted()
    w._last_poll = 99.5
    stream = ('event: playing\ndata: {"NotificationContainer":{"type":"playing","size":1,'
              '"PlaySessionStateNotification":[{"sessionKey":"1","state":"paused","viewOffset":5000}]}}\n\n')
    client = httpx.Client(base_url="http://plex.local", transport=httpx.MockTransport(
        lambda r: httpx.Response(200, text=stream) if r.url.path == "/:/eventsource/notifications" else httpx.Response(404)))
    runs = iter([True] * 3)  # the loop, then each line of the stream
    npm.plex_pushes(client, w, alive=lambda: next(runs, False), sleep=lambda s: None)
    assert w.kicked.is_set() and w._last_poll == float("-inf")


def test_a_plex_without_notifications_is_left_to_polling():
    w = npm.Watcher(lambda: [], "plex", clock=lambda: 100.0)
    w.wanted()
    slept = []
    client = httpx.Client(base_url="http://plex.local", transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    runs = iter([True, False])
    npm.plex_pushes(client, w, alive=lambda: next(runs, False), sleep=slept.append)
    assert slept == [npm.PUSH_MISSING_S] and not w.kicked.is_set()


def test_scanning_the_settings_qr_pairs_a_phone_once(tmp_path):
    """The owner's Settings page shows a QR code; the phone that scans it is paired at once, no code to compare.
    One use, ten minutes, and a page opened as localhost warns instead (a phone can't reach that)."""
    _, _, c = plex_app(tmp_path, [plex_row()])
    r = c.post("/api/ui/devices/invite", json={}, headers={"Host": "192.168.1.10:8642"}).json()
    assert r["warning"] is None and r["svg"].startswith("<svg") and r["link"].startswith("factrack://pair?")
    from urllib.parse import parse_qs, urlsplit
    q = parse_qs(urlsplit(r["link"]).query)
    assert q["server"] == ["http://192.168.1.10:8642"]
    got = c.post("/api/v1/pair/invite", json={"invite": q["invite"][0], "name": "Sam's iPhone"})
    assert got.status_code == 200 and got.json()["state"] == "approved"
    auth = {"Authorization": "Bearer " + got.json()["token"]}
    assert c.get("/api/v1/now-playing", headers=auth).status_code == 200
    assert c.get("/api/ui/devices").json()["devices"][0]["name"] == "Sam's iPhone"
    # Used once: a second phone with the same picture gets nothing.
    assert c.post("/api/v1/pair/invite", json={"invite": q["invite"][0], "name": "x"}).status_code == 404
    assert c.post("/api/v1/pair/invite", json={"invite": "guess", "name": "x"}).status_code == 404
    assert c.post("/api/ui/devices/invite", json={}, headers={"Host": "localhost:8642"}).json()["warning"]


def test_an_invite_runs_out(tmp_path):
    d = npm.Devices(tmp_path, clock=lambda: clock[0])
    clock = [1000.0]
    code = d.invite()["invite"]
    clock[0] += d.INVITE_TTL_S + 1
    assert d.redeem(code, "x") is None and d.devices == []


def test_removing_a_phone_ends_its_open_event_stream(tmp_path):
    """Removing a phone in Settings must stop its open now-playing stream too, not only its next request."""
    import socket
    import threading as th
    import uvicorn
    store, svc, c = plex_app(tmp_path, [plex_row()])
    app = c.app
    auth = {"Authorization": "Bearer " + pair(c)}
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    t = th.Thread(target=server.run, daemon=True)
    t.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        got, ended = [], th.Event()

        def read():
            with httpx.stream("GET", f"http://127.0.0.1:{port}/api/v1/now-playing/events", headers=auth,
                              timeout=httpx.Timeout(5, read=30)) as r:
                assert r.status_code == 200
                for line in r.iter_lines():
                    if line.startswith("data:"):
                        got.append(line)
            ended.set()

        reader = th.Thread(target=read, daemon=True)
        reader.start()
        for _ in range(100):
            if got:
                break
            time.sleep(0.05)
        assert got, "the stream sent nothing"
        dev = c.get("/api/ui/devices").json()["devices"][0]
        assert c.delete(f"/api/ui/devices/{dev['id']}").json() == {"ok": True}
        assert ended.wait(5), "the removed phone's stream is still open"
    finally:
        server.should_exit = True
        t.join(5)


def test_a_hook_hears_whose_playback_its_own_device_follows(tmp_path):
    """SPEC 10.1: a hook is sent what its device's event stream sends. A phone set to follow one household member
    must not be sent the owner's playback through its hook, nor miss the member's."""
    rows = [plex_row(), plex_row("77", 5000, user="7", session="s2", machine="den")]
    _, _, c = plex_app(tmp_path, rows)
    mine = {"Authorization": "Bearer " + pair(c)}
    sams = {"Authorization": "Bearer " + pair(c, "Sam's iPhone")}
    sam_id = next(d["id"] for d in c.get("/api/ui/devices").json()["devices"] if d["name"] == "Sam's iPhone")
    assert c.post(f"/api/ui/devices/{sam_id}/follow", json={"follow": ["7"]}).json() == {"ok": True}
    c.post("/api/v1/now-playing/hooks", json={"url": "https://push.example.com/owner"}, headers=mine)
    c.post("/api/v1/now-playing/hooks", json={"url": "https://push.example.com/sam"}, headers=sams)
    sent = {}

    def push(request):
        sent[request.url.path] = json.loads(request.content)
        return httpx.Response(200)
    follow = c.app.state.follow
    follow.client = httpx.Client(transport=httpx.MockTransport(push))
    follow.notes_for = lambda item: [{"id": "n" + item, "start_ms": 0, "duration_ms": 10_000_000, "text": "A fact."}]
    follow.tick()
    follow.flush()
    assert [s["item"] for s in sent["/owner"]["sessions"]] == ["42764"]
    assert [s["item"] for s in sent["/sam"]["sessions"]] == ["77"]
    assert list(sent["/sam"]["upcoming"]) == ["s2"] and sent["/sam"]["upcoming"]["s2"][0]["id"] == "n77"
    # The same as that device's own stream says
    assert [s["item"] for s in c.get("/api/v1/now-playing", headers=sams).json()["sessions"]] == ["77"]


def test_a_media_server_that_is_off_is_asked_once_a_poll_not_every_half_second():
    calls, clock = [], Clock()

    def down():
        calls.append(1)
        raise httpx.ConnectError("refused")
    w = npm.Watcher(down, "plex", clock=clock)
    assert not w.poll() and w.error
    assert clock() - w._last_poll < npm.POLL_S  # the event stream's loop waits a poll before asking again


def test_a_notification_stream_that_closes_at_once_is_not_reopened_in_a_loop():
    w = npm.Watcher(lambda: [], "plex", clock=lambda: 100.0)
    w.wanted()
    slept, opened = [], []

    def plex(request):
        opened.append(1)
        return httpx.Response(200, text="")
    client = httpx.Client(base_url="http://plex.local", transport=httpx.MockTransport(plex))
    runs = iter([True, True, False])
    npm.plex_pushes(client, w, alive=lambda: next(runs, False), sleep=slept.append)
    assert slept == [npm.PUSH_RETRY_S] and len(opened) == 1


def test_one_address_cant_fill_every_pairing_place(tmp_path):
    """Anyone may ask to pair; one address filling every place would stop the owner's phone pairing."""
    d = npm.Devices(tmp_path)
    for i in range(npm.MAX_PENDING_EACH):
        d.start(f"Spam {i}", origin="203.0.113.9")
    try:
        d.start("Spam again", origin="203.0.113.9")
        raise AssertionError("no limit per address")
    except PermissionError:
        pass
    assert d.start("Charles's iPhone", origin="192.168.1.30")["code"]


def test_rate_change_reanchors_the_clock_and_notifies_followers():
    clock = Clock()
    row = npm.plex_sessions({"Metadata": [plex_row(offset=100_000)]})[0]
    watcher = npm.Watcher(lambda: [row], "plex", clock=clock)
    assert watcher.poll()
    clock.t += 5
    row["rate"] = 2.0
    assert watcher.poll()
    clock.t += 1
    assert watcher.answer()["sessions"][0]["position_ms"] == 102_000


def test_busy_hook_gets_latest_stop_and_new_hook_gets_current_state():
    import threading
    rows = [plex_row()]
    watcher = npm.Watcher(lambda: npm.plex_sessions({"Metadata": rows}), "plex")
    gate, started = threading.Event(), threading.Event()
    received = []

    class Devices:
        def hooks(self):
            return list(hooks)

    def send(request):
        received.append((request.url.path, len(json.loads(request.content)["sessions"])))
        started.set()
        gate.wait(5)
        return httpx.Response(200)

    hooks = [("https://push.example/one", "mine")]
    follow = npm.Follow(lambda: watcher, Devices(), lambda item: [], transport=httpx.MockTransport(send))
    try:
        follow.tick()
        assert started.wait(3)  # This request is already in flight when playback stops.
        rows.clear()
        follow.tick()
    finally:
        gate.set()
        follow.flush()
    follow.tick()
    follow.flush()
    hooks.append(("https://push.example/two", "mine"))
    follow.tick()
    follow.flush()
    assert received == [("/one", 1), ("/one", 0), ("/two", 0)]


def test_failed_stop_retries_after_backoff_and_new_play_supersedes_failure(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(npm.time, "monotonic", clock)
    rows = [plex_row()]
    watcher = npm.Watcher(lambda: npm.plex_sessions({"Metadata": rows}), "plex", clock=clock)
    deliveries = []

    class Devices:
        def hooks(self):
            return [("https://push.example/a", "mine")]

    def post(request):
        deliveries.append(len(json.loads(request.content)["sessions"]))
        return httpx.Response(503 if len(deliveries) in (2, 4) else 204)

    follow = npm.Follow(lambda: watcher, Devices(), lambda item: [], transport=httpx.MockTransport(post))

    def tick():
        follow.tick()
        follow.flush()

    tick()
    rows.clear()
    tick()
    tick()
    assert deliveries == [1, 0]
    clock.t += 3
    tick()
    tick()
    assert deliveries == [1, 0, 0]
    rows.append(plex_row())
    tick()
    rows.clear()
    tick()
    clock.t += 65
    tick()
    assert deliveries == [1, 0, 0, 1, 0]


def test_head_on_the_live_feed_answers_at_once_on_a_real_server(tmp_path):
    """HEAD answers like GET without the body; on the endless now-playing feed it must not wait forever."""
    import socket
    import threading as th
    import uvicorn
    store, svc, c = plex_app(tmp_path, [plex_row()])
    auth = {"Authorization": "Bearer " + pair(c)}
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(c.app, host="127.0.0.1", port=port, log_level="error"))
    t = th.Thread(target=server.run, daemon=True)
    t.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        t0 = time.time()
        r = httpx.head(f"http://127.0.0.1:{port}/api/v1/now-playing/events", headers=auth, timeout=5)
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream") and time.time() - t0 < 3
        assert httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=5).status_code == 200  # the server carries on
    finally:
        server.should_exit = True
        t.join(5)


def test_late_player_report_never_undoes_newer_playback():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    first = npm.plex_sessions({"Metadata": [plex_row()]})
    for newer in ([], [plex_row(offset=30_000)], [plex_row(rating_key="99")],
                  [plex_row(state="paused")], [plex_row(state="buffering")]):
        for fail in (False, True):
            entered, release = Event(), Event()

            def fetch():
                if entered.is_set():
                    return npm.plex_sessions({"Metadata": newer})
                entered.set()
                assert release.wait(6)
                if fail:
                    raise httpx.ReadTimeout("late timeout")
                return first

            # Two reads can start on the same clock tick. Order them independently of time.
            watcher = npm.Watcher(fetch, "plex", clock=Clock())
            with ThreadPoolExecutor(max_workers=1) as pool:
                slow = pool.submit(watcher.poll)
                try:
                    assert entered.wait(4)
                    watcher.poll()
                    expected, revision = watcher.answer(), watcher.version
                    assert len(expected["sessions"]) == len(newer)
                finally:
                    release.set()
                assert not slow.result(timeout=4)
            assert watcher.answer() == expected
            assert watcher.version == revision and watcher.error is None


class HookProbe:
    """Drive the real delivery loop one poll at a time with a fake player and receiver."""

    def __init__(self, monkeypatch):
        self.clock = Clock()
        monkeypatch.setattr(npm.time, "monotonic", self.clock)
        self.rows = [plex_row(offset=10_000)]
        self.sent, self.reads = [], []
        self.watcher = npm.Watcher(self.fetch, "plex", clock=self.clock)
        self.follow = npm.Follow(lambda: self.watcher, self, self.notes, transport=httpx.MockTransport(self.send))

    def fetch(self):
        if self.rows == "offline":
            raise httpx.ConnectError("offline")
        return None if self.rows is None else npm.plex_sessions({"Metadata": self.rows})

    def hooks(self):
        return [("https://push.example/a", "mine")]

    def send(self, request):
        self.sent.append(json.loads(request.content))
        return httpx.Response(204)

    def notes(self, item):
        self.reads.append(item)
        return [{"id": "later", "start_ms": 900_000, "duration_ms": 7100}]

    def tick(self, seconds=2):
        self.clock.t += seconds
        self.follow.tick()
        self.follow.flush()

    def close(self):
        self.follow._pool.shutdown()
        self.follow.client.close()


def test_hooks_wait_for_playback_to_be_confirmed_after_an_outage(monkeypatch):
    for recovered in ([], [plex_row(state="paused")], [plex_row(offset=30_000)]):
        p = HookProbe(monkeypatch)
        try:
            p.tick()
            assert p.sent[0]["upcoming"]["s1"] == []
            p.rows = "offline"
            p.tick(npm.HOOK_EVERY_S + 1)
            assert p.watcher.error and len(p.sent) == len(p.reads) == 1
            p.rows = recovered
            p.tick()
            p.tick()
            assert not p.watcher.error and len(p.sent) == 2
            assert [(s["state"], s["position_ms"]) for s in p.sent[1]["sessions"]] == [
                (row["Player"]["state"], row["viewOffset"]) for row in recovered]
        finally:
            p.close()


def test_hook_discards_notes_superseded_while_they_were_being_fitted(monkeypatch):
    for change in ([], "offline", None, [plex_row(offset=0)]):
        p = HookProbe(monkeypatch)

        def notes(item):
            p.rows = change
            p.watcher.poll()  # another reader got a newer report during subtitle fitting
            return []

        try:
            p.follow.notes_for = notes
            p.tick()
            assert not p.sent
            p.rows = []
            p.tick()
            assert len(p.sent) == 1 and p.sent[0]["sessions"] == []
        finally:
            p.close()


def test_unmoving_player_gets_no_future_notes_and_fresh_playback_resumes_promptly(monkeypatch):
    p = HookProbe(monkeypatch)
    p.rows.append(plex_row("77", offset=10_000, session="s2"))
    try:
        p.tick()
        p.reads.clear()
        p.rows[1]["viewOffset"] = 311_000
        p.tick(npm.HOOK_EVERY_S + 1)
        assert len(p.sent[1]["sessions"]) == 2 and p.reads == ["77"]
        assert not p.sent[1]["upcoming"]["s1"] and p.sent[1]["upcoming"]["s2"][0]["id"] == "later"
        p.rows[0]["viewOffset"] = 313_000  # fresh, no seek
        p.tick()
        assert len(p.sent) == 3 and p.sent[2]["upcoming"]["s1"][0]["id"] == "later"
    finally:
        p.close()


def test_frozen_player_clears_an_existing_schedule_once_without_waiting_five_minutes(monkeypatch):
    p = HookProbe(monkeypatch)
    p.follow.notes_for = lambda item: [{"id": "future", "start_ms": 70_000, "duration_ms": 7000}]
    try:
        p.tick()
        assert p.sent[0]["upcoming"]["s1"]
        p.tick(npm.STALE_MS / 1000)
        assert len(p.sent) == 1
        p.tick()
        assert len(p.sent) == 2 and p.sent[-1]["upcoming"] == {"s1": []}
        assert p.sent[-1]["sessions"][0]["age_ms"] == npm.STALE_MS + 2000
        p.tick()
        assert len(p.sent) == 2
        p.rows[0]["viewOffset"] = 46_000
        p.tick()
        assert len(p.sent) == 3 and p.sent[-1]["upcoming"]["s1"]
        p.rows[0]["Player"]["state"] = "paused"
        p.tick()
        assert len(p.sent) == 4 and p.sent[-1]["upcoming"] == {}
        p.tick(35)
        assert len(p.sent) == 4
    finally:
        p.close()


def test_waiting_hook_does_not_send_a_schedule_after_stop():
    from threading import Event

    sessions = [plex_row()]
    watcher = npm.Watcher(lambda: npm.plex_sessions({"Metadata": sessions}), "plex")
    urls = [f"https://push.example/{i}" for i in range(5)]
    waiting, release = [Event() for _ in range(4)], Event()
    received = []

    class Devices:
        def hooks(self):
            return [(url, "mine") for url in urls]

    def send(request):
        i = int(request.url.path[1:])
        active = bool(json.loads(request.content)["sessions"])
        received.append((i, active))
        if i < 4 and active:
            waiting[i].set()
            assert release.wait(5)
        return httpx.Response(200)

    follow = npm.Follow(lambda: watcher, Devices(), lambda item: [], transport=httpx.MockTransport(send))
    try:
        follow.tick()
        assert all(event.wait(3) for event in waiting)
        sessions.clear()
        follow.tick()
        release.set()
        follow.flush()
        follow.tick()
        follow.flush()
        assert (4, True) not in received
        assert sorted(i for i, active in received if not active) == list(range(5))
    finally:
        release.set()
        follow._pool.shutdown()
        follow.client.close()


@pytest.mark.parametrize("elapsed", [8, 32])
def test_hook_uses_delivery_time_after_slow_fitting(monkeypatch, elapsed):
    p = HookProbe(monkeypatch)

    def slow_notes(item):
        p.clock.t += elapsed
        return [{"id": "expired", "start_ms": 11000, "duration_ms": 4000},
                {"id": "next", "start_ms": 616000, "duration_ms": 5000}]

    p.follow.notes_for = slow_notes
    try:
        p.tick()
        body, = p.sent
        session, = body["sessions"]
        assert session["age_ms"] == elapsed * 1000
        assert session["position_ms"] == 10000 + elapsed * 1000
        assert [n["id"] for n in body["upcoming"]["s1"]] == (["next"] if elapsed == 8 else [])
    finally:
        p.close()


@pytest.mark.parametrize("change", ["removed", "profile"])
def test_hook_rechecks_receiver_after_slow_fitting(monkeypatch, change):
    p = HookProbe(monkeypatch)
    hooks = p.hooks()
    p.hooks = lambda: hooks

    def slow_notes(item):
        hooks[:] = [] if change == "removed" else [(hooks[0][0], ["7"])]
        return []

    p.follow.notes_for = slow_notes
    try:
        p.tick()
        assert not p.sent
        p.tick()
        assert [body["sessions"] for body in p.sent] == ([] if change == "removed" else [[]])
    finally:
        p.close()


@pytest.mark.parametrize("speed,refresh", [(0.5, 300), (1, 300), (1.5, 200), (2, 150), (2.5, 120), (3, 100)])
def test_playback_speed_cannot_outrun_the_notification_schedule(monkeypatch, speed, refresh):
    p = HookProbe(monkeypatch)
    p.watcher.fetch = lambda: [dict(p.fetch()[0], rate=speed)]
    p.follow.notes_for = lambda item: [{"id": "next", "start_ms": 611000, "duration_ms": 6000}]
    try:
        p.tick()
        assert not p.sent[0]["upcoming"]["s1"]
        for elapsed in range(2, refresh + 1, 2):
            p.rows[0]["viewOffset"] = 10000 + int(elapsed * 1000 * speed)
            p.tick()
            assert len(p.sent) == (2 if elapsed == refresh else 1)
        assert [n["id"] for n in p.sent[-1]["upcoming"]["s1"]] == ["next"]
    finally:
        p.close()


def test_player_handoff_with_the_same_session_and_title_starts_a_new_clock():
    clock = Clock()
    row = plex_row(offset=45_000)
    watcher = npm.Watcher(lambda: npm.plex_sessions({"Metadata": [row]}), "plex", clock=clock)
    assert watcher.poll()
    clock.t += 12
    assert not watcher.poll()
    assert watcher.answer()["sessions"][0]["position_ms"] == 57_000
    row["Player"].update(machineIdentifier="atv-2", title="Den")
    assert watcher.poll()
    session = watcher.answer()["sessions"][0]
    assert session["player"]["id"] == "atv-2"
    assert (session["position_ms"], session["age_ms"]) == (45_000, 0)
    clock.t += 1
    row["Player"]["title"] = "The Den"
    assert not watcher.poll()
    assert watcher.answer()["sessions"][0]["position_ms"] == 46_000


def test_time_spent_resolving_the_copy_is_included_in_the_answer():
    clock = Clock()
    rows = [plex_row(offset=10_000), plex_row("902", machine="tv-2", session="s2", offset=15_000, state="paused")]

    def lookup(item):
        clock.t += 2
        return True

    watcher = npm.Watcher(lambda: npm.plex_sessions({"Metadata": rows}), "plex", fitted_for=lookup, clock=clock)
    watcher.poll()
    playing, paused = watcher.answer()["sessions"]
    assert [playing["position_ms"], paused["position_ms"]] == [14_000, 15_000]
    assert playing["age_ms"] == paused["age_ms"] == 4_000


def test_seek_or_stop_while_reading_timing_cannot_return_an_obsolete_screen():
    clock = Clock()
    rows = [plex_row(offset=10_000)]
    updates = [[plex_row(offset=93_000)], []]

    def lookup(item):
        if updates:
            rows[:] = updates.pop(0)
            watcher.poll()
        return True

    watcher = npm.Watcher(lambda: npm.plex_sessions({"Metadata": rows}), "plex", fitted_for=lookup, clock=clock)
    watcher.poll()
    assert watcher.answer()["sessions"][0]["position_ms"] == 93_000
    assert watcher.answer()["sessions"] == []


@pytest.mark.parametrize("change", ["profile", "reading", "copy"])
def test_answer_rechecks_visibility_and_edition_after_lookup(change):
    rows = [plex_row()]
    pending = False

    def fetch():
        if pending:
            return None
        return npm.plex_sessions({"Metadata": rows}, lambda item, row: row.get("version", 0))

    def lookup(item, slot):
        nonlocal pending
        if change == "profile":
            rows[0]["User"]["id"] = "7"
        elif change == "reading":
            pending = True
        else:
            rows[0]["version"] = 1
        watcher.poll()
        return slot == 0

    watcher = npm.Watcher(fetch, "plex", fitted_for=lookup, clock=Clock())
    watcher.poll()
    answer = watcher.answer()
    if change == "copy":
        session = answer["sessions"][0]
        assert session["notes_url"].endswith("?version=1") and session["fitted"] is None
        assert watcher.answer()["sessions"][0]["fitted"] is False
    else:
        assert answer == ({"sessions": [], "reading": True} if change == "reading" else {"sessions": []})


def test_a_hook_saved_with_an_unusable_address_is_retried_later_like_any_other(monkeypatch):
    p = HookProbe(monkeypatch)
    try:
        p.hooks = lambda: [("https://push.example.com/a\x00b", "mine")]  # saved by an earlier version, which let it in
        p.tick()
        p.tick()  # reads how the first one went
        (_, _, again, failures), = p.follow._retry.values()
        assert failures == 1 and again > p.clock.t - 2 and p.sent == []
    finally:
        p.close()
