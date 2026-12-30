"""Follow the same server clock through small seeks, drift and split episodes."""
import json
import unittest

import httpx

from factrack import jellyfin, nowplaying as np
from factrack.plex import PlexItem


class FollowClocks(unittest.TestCase):
    def setUp(self):
        self.now, self.sent = 0, []
        self.state = {"PositionTicks": 0}
        self.row = {"Id": "screen", "UserId": "me", "NowPlayingItem": {"Id": "film", "Type": "Movie"},
                    "PlayState": self.state}
        self.w = np.Watcher(lambda: np.server_sessions([self.row], "me"), "jellyfin", clock=lambda: self.now)
        self.follow = np.Follow(lambda: self.w, self, self.notes, httpx.MockTransport(self.receive))
        self.addCleanup(self.follow.client.close)
        self.addCleanup(self.follow._pool.shutdown)

    def hooks(self):
        return [("https://push.example/hook", "mine")]

    def resolves_inside(self, host):
        return False

    def notes(self, item):
        return [{"id": "at-start", "start_ms": 0, "duration_ms": 1000},
                {"id": "later", "start_ms": 14_000, "duration_ms": 2000}]

    def receive(self, request):
        self.sent.append(json.loads(request.content))
        return httpx.Response(204)

    def report(self, seconds, position):
        self.now = seconds
        self.state["PositionTicks"] = position * 10_000
        self.follow.tick()
        self.follow.flush()

    def positions(self):
        return [body["sessions"][0]["position_ms"] for body in self.sent]

    def test_short_paused_seek_reaches_receiver_then_resumes_once(self):
        self.state["IsPaused"] = True
        self.report(0, 10_000)
        self.report(2, 12_000)
        self.report(4, 12_000)
        self.assertEqual(self.positions(), [10_000, 12_000])
        self.assertEqual(self.sent[-1]["upcoming"], {})
        self.state["IsPaused"] = False
        self.report(6, 12_000)
        self.report(8, 14_000)
        self.assertEqual(self.positions(), [10_000, 12_000, 12_000])
        self.assertEqual([n["id"] for n in self.sent[-1]["upcoming"]["screen"]], ["later"])

    def test_paused_corrections_accumulate_but_small_jitter_does_not_repeat(self):
        self.state["IsPaused"] = True
        for t, offset in enumerate([10_000, 10_001, 10_000, 11_000, 12_000, 12_001]):
            self.report(t * 2, offset)
        self.assertEqual(self.positions(), [10_000, 12_000])

    def test_buffering_seek_reaches_plex_followers(self):
        player = {"type": "movie", "ratingKey": "7", "sessionKey": "s",
                  "Player": {"state": "buffering"}, "viewOffset": 30_000}
        w = np.Watcher(lambda: np.plex_sessions({"Metadata": [player]}), "plex", clock=lambda: self.now)
        self.assertTrue(w.poll())
        self.now = 2
        player["viewOffset"] = 28_000
        self.assertTrue(w.poll())
        self.assertFalse(w.poll())
        self.assertEqual(w.answer(mine_only=False)["sessions"][0]["position_ms"], 28_000)

    def test_slow_player_replaces_stale_schedule_before_periodic_refresh(self):
        for step in range(9):
            self.report(2 * step, 1500 * step)
        self.assertEqual(self.positions(), [0, 12_000])
        self.assertEqual([n["id"] for n in self.sent[-1]["upcoming"]["screen"]], ["later"])
        self.report(18, 14_000)
        self.assertEqual(self.positions(), [0, 12_000])

    def test_drift_survives_repeated_reports_and_resets_after_correction(self):
        self.state["PlaybackRate"] = 2.0
        self.report(0, 0)
        for step in range(1, 5):
            self.report(step * 4 - 2, (step - 1) * 9000)
            self.report(step * 4, step * 9000)
        self.report(18, 40_000)
        self.assertEqual(self.positions(), [0, 36_000])

    def test_normal_jitter_and_double_speed_do_not_flood_receivers(self):
        self.state["PlaybackRate"] = 2.0
        self.report(0, 0)
        for step in range(1, 41):
            self.report(step * 2, step * 4000 + (500 if step % 2 else -500))
        self.assertEqual(self.positions(), [0])
        self.assertEqual(self.w.answer()["sessions"][0]["position_ms"], 159_500)

    def test_stop_and_reuse_of_session_id_forget_old_clock(self):
        self.report(0, 0)
        self.report(2, 5000)
        self.row.pop("NowPlayingItem")
        self.report(4, 0)
        self.assertEqual(self.sent[-1]["sessions"], [])
        self.row["NowPlayingItem"] = {"Id": "film", "Type": "Movie"}
        self.report(6, 90_000)
        self.report(8, 92_000)
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(self.sent[-1]["sessions"][0]["position_ms"], 90_000)

    def test_episode_metadata_and_clock_follow_the_second_part(self):
        for kind in jellyfin.KINDS:
            with self.subTest(kind=kind):
                item = PlexItem(kind + "-7", "Pilot", 2024, "episode", ["a", "b", "c"], source=kind,
                                show_title="Series", season=0, episode=1,
                                extra={"id": "7", "source_ids": ["7", "8"], "part_ids": {"c": "9"},
                                       "lengths": {"b": 60_000}, "server_versions": [["a"], ["b", "c"]]})
                items, copies = {item.rating_key: item}, jellyfin.SessionCopies(kind)

                def alias(value):
                    found = copies.alias(items, value)
                    return (item, found[2]) if found else None

                self.row["NowPlayingItem"] = {"Id": "9", "Type": "Video", "Name": "part 2"}
                self.state.update(PositionTicks=20_000_000, MediaSourceId="9")
                session, = np.server_sessions([self.row], "me", lambda it, ps: copies.resolve(items, it, ps), alias)
                self.assertEqual((session["item"], session["media_version"], session["position_ms"]), ("7", 1, 62_000))
                self.assertEqual(session["title"], "Pilot")
                self.assertEqual(session["episode"], {"show": "Series", "season": 0, "number": 1})
