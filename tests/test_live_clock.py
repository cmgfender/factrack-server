"""Offline Live Activity tests. Use the real Follow loop with a simulated player and relay."""

import json
import unittest

import httpx

from factrack.nowplaying import Follow, Watcher, plex_sessions


class LiveClockTest(unittest.TestCase):
    def setUp(self):
        self.t = 1000
        self.row = {"id": "stream", "mine": True, "player": {"id": "screen", "name": "Den"},
                    "title": "Private", "user": {"id": "1", "name": "Viewer"}, "item": "movie",
                    "state": "playing", "position_ms": 12000, "rate": 1.0, "episode": None}
        self.rows = [self.row]
        self.devices = [{"id": "phone", "follow": "mine"}]
        self.requests = []
        self.status = 204
        self.w = Watcher(lambda: self.rows, "lib", clock=lambda: self.t)
        self.follow = Follow(lambda: self.w, self, lambda _: self.fail("must not fetch notes"),
                             transport=httpx.MockTransport(self.post))
        self.live = self.follow.live
        self.live.clock = lambda: self.t
        self.addCleanup(self.follow.stop)
        self.addCleanup(self.follow.client.close)
        self.body = dict(host="factrack-live.account.workers.dev", channel="a"*32, clockKey="b"*64,
                         session="stream", item="movie", library="lib")
        self.w.poll()
        self.register()

    def post(self, req):
        self.requests.append(req)
        return httpx.Response(self.status)

    def listing(self):
        return self.devices

    def hooks(self):
        return []

    def register(self, **change):
        self.live.register(self.devices[0], dict(self.body, **change), self.w.answer()["sessions"])

    def tick(self, seconds=2):
        self.t += seconds
        self.follow.tick()
        self.follow.flush()
        return json.loads(self.requests[-1].content) if self.requests else None

    def test_apple_tv_plex_pause_just_before_and_during_a_fact(self):
        def report(state, position, seconds):
            self.rows = plex_sessions({"Metadata": [{
                "type": "movie", "ratingKey": "movie", "title": "Example", "viewOffset": position,
                "Player": {"state": state, "title": "Living Room", "product": "Factrack",
                           "machineIdentifier": "screen"},
                "User": {"id": "1"}, "Session": {"id": "stream"}
            }]})
            return self.tick(seconds)

        self.assertEqual(report("playing", 0, 0), {"playing": True, "positionMs": 0, "rate": 1})
        self.assertEqual(report("paused", 9000, 9), {"playing": False, "positionMs": 9000, "rate": 1})
        self.assertFalse(report("paused", 9000, 50)["playing"])
        self.assertEqual(len(self.requests), 2)
        self.assertTrue(report("playing", 9000, 10)["playing"])
        self.assertFalse(report("paused", 13000, 4)["playing"])
        self.assertTrue(report("playing", 13000, 20)["playing"])
        self.assertEqual(len(self.requests), 5)
        for request in self.requests:
            self.assertEqual(set(json.loads(request.content)), {"playing", "positionMs", "rate"})

    def test_minimal_clock_coalesces_and_renews(self):
        self.assertEqual(self.tick(), {"playing": True, "positionMs": 14000, "rate": 1})
        req = self.requests[0]
        self.assertEqual(str(req.url), "https://factrack-live.account.workers.dev/v1/" + "a"*32 + "/clock")
        self.assertEqual(req.headers["authorization"], "Bearer " + "b"*64)
        self.row.update(position_ms=313000)
        self.tick(299)
        self.assertEqual(len(self.requests), 1)
        self.tick(1)
        self.assertEqual(len(self.requests), 2)

    def test_frozen_player_holds_at_the_phone_cutoff_and_recovers(self):
        self.tick()
        held = self.tick(31)
        self.assertEqual(held, {"playing": False, "positionMs": 42000, "rate": 1})
        self.tick(20)
        self.assertEqual(len(self.requests), 2)
        self.row.update(position_ms=58000)
        self.assertTrue(self.tick()["playing"])

    def test_state_rate_and_seek(self):
        self.tick()
        self.row.update(state="buffering", position_ms=15900)
        self.assertFalse(self.tick()["playing"])
        self.tick(300)
        self.assertEqual(len(self.requests), 3)
        self.row.update(state="playing", rate=1.25)
        self.assertEqual(self.tick()["rate"], 1.25)
        self.row.update(position_ms=1000)
        self.assertEqual(self.tick()["positionMs"], 1000)

    def test_disconnect_and_same_player_restart(self):
        self.tick()
        self.rows = []
        self.assertFalse(self.tick()["playing"])
        self.rows = [dict(self.row, id="restarted")]
        self.assertTrue(self.tick(4)["playing"])
        self.rows = [dict(self.row, player={"id": "different"})]
        self.assertFalse(self.tick()["playing"])
        self.assertEqual(self.tick(8), {"stopped": True})
        self.tick()
        self.assertFalse(self.live.watching())

    def test_revoke_even_when_server_loses_player(self):
        self.tick()
        self.devices.clear()
        self.assertEqual(self.tick(), {"stopped": True})
        self.tick()
        self.assertFalse(self.live.watching())

    def test_scope_is_rechecked(self):
        self.tick()
        self.devices[0]["follow"] = ["2"]
        self.row.update(position_ms=76543)
        held = self.tick()
        self.assertFalse(held["playing"])
        self.assertNotEqual(held["positionMs"], 76543)
        self.assertEqual(self.tick(9), {"stopped": True})

    def test_reject_unrelated_and_invalid_destinations(self):
        for host in ["localhost", "10.0.0.1", "a.b.workers.dev:443", "evil.dev/a.b.workers.dev",
                     "a.b.workers.dev.example.org", "x@y.b.workers.dev", None]:
            with self.assertRaises(ValueError):
                self.register(host=host)
        for k in ("clockKey", "session", "item", "library", "channel"):
            with self.assertRaises(ValueError):
                self.register(**{k: "wrong"})

    def test_old_stop_does_not_remove_new_channel(self):
        self.register(channel="f"*32)
        self.live.remove(self.devices[0], "a"*32)
        self.live.remove({"id": "other"}, "f"*32)
        self.assertTrue(self.live.watching())
        self.live.remove(self.devices[0], "f"*32)
        self.tick()
        self.assertFalse(self.requests)

    def test_retry_uses_current_state_and_invalid_channel_retires(self):
        self.status = 503
        self.tick()
        self.tick()
        self.assertEqual(len(self.requests), 1)
        self.row.update(state="paused")
        self.status = 404
        self.assertFalse(self.tick()["playing"])
        self.tick()
        self.assertFalse(self.live.watching())

    def test_expiry(self):
        self.assertEqual(self.tick(8*3600), {"stopped": True})
        self.tick()
        self.assertFalse(self.live.watching())
