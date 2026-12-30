"""Server recovery checks with local files, simulated players and in-memory HTTP."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from factrack import notify, nowplaying, srt
from factrack.config import Store
from factrack.service import Service


class LocalStore(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name))
        self.store.STATE_WRITE_S = 0
        self.addCleanup(self.store.flush_state)


class StorageTests(LocalStore):
    key = "movies/tt123"

    def test_failed_match_never_resurfaces_on_the_next_save(self):
        store = self.store
        store.save_lookup("one", {"title": "One"})
        with patch.object(store, "_write_json", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                store.save_lookups({"one": {"title": "Oops"}, "two": {"title": "Two"}})
        self.assertEqual(store.lookups(), {"one": {"title": "One"}})
        store.save_lookup("three", {"title": "Three"})
        store.flush_lookups()  # 0.8 batches rapid single saves. Reopen after the worker's flush boundary.
        self.assertEqual(Store(store.root).lookups(), {"one": {"title": "One"}, "three": {"title": "Three"}})

    def test_undo_survives_clock_going_back(self):
        store = self.store
        store.KEEP_BACKUPS = 2
        for stamp, name in [(500, "A"), (501, "B"), (400, "C")]:
            with patch("time.time", return_value=stamp):
                store.save_track(self.key, {"title": name})
                store.backup_track(self.key)
        latest = store.backups(self.key)[0]["id"]
        store.restore_backup(self.key, latest)
        self.assertEqual(store.load_track(self.key)["title"], "C")

    def test_repeated_undo_respects_retention(self):
        store = self.store
        store.KEEP_BACKUPS = 2
        store.save_track(self.key, {"title": "A"})
        store.backup_track(self.key)
        store.save_track(self.key, {"title": "B"})
        for _ in range(5):
            store.restore_backup(self.key, store.backups(self.key)[0]["id"])
        self.assertEqual(store.load_track(self.key)["title"], "A")
        self.assertEqual(len(store.backups(self.key)), 2)

    def test_wide_dialogue_without_bom(self):
        text = "1\n00:00:01,000 --> 00:00:04,000\n" + "早安世界" * 16
        path = self.store.root / "dialogue.srt"
        for width in (16, 32):
            for order in ("le", "be"):
                with self.subTest(width=width, order=order):
                    path.write_bytes(text.encode(f"utf-{width}-{order}"))
                    self.assertEqual(srt.read_srt(path), srt.parse_srt(text))

    def test_damaged_backup_row_does_not_hide_history(self):
        p = self.store.save_track(self.key, {"title": "Film"})
        self.store.backup_track(self.key)
        p.with_suffix(".1.bak").write_text('{"notes": 7}')
        self.assertEqual(len(self.store.backups(self.key)), 2)

    def test_failed_backup_copy_never_appears_as_an_undo(self):
        self.store.save_track(self.key, {"title": "Film"})

        def short_write(src, dest):
            dest.write_bytes(b'{')
            raise OSError("disk full")

        with patch("shutil.copy2", side_effect=short_write):
            with self.assertRaises(OSError):
                self.store.backup_track(self.key)
        self.assertFalse(self.store.backups(self.key))
        self.assertEqual(self.store.load_track(self.key)["title"], "Film")

    def test_one_malformed_match_does_not_break_other_folders(self):
        good = {"ids": {"imdb": "tt123"}, "by": "name", "v": 2}
        entries = {"good": good, "broken": 7, "bad date": {"at": "x"}, "bad kind": {"ids": 4},
                   "version": dict(good, v="old")}
        (self.store.root / "lookups.json").write_text(json.dumps(entries))
        self.assertEqual(self.store.lookups(), {"good": good})
        self.assertEqual(json.loads((self.store.root / "lookups.json").read_text()), entries)

    def test_switched_library_ignores_pending_folder_matches(self):
        self.store.update_settings(media_folders=[str(self.store.root)])
        service = Service(self.store)
        asked = []

        def match(item, searched):
            asked.append(item["path"])
            if len(asked) == 1:
                service.change_media("plex", plex_url="http://plex.example", plex_token="dummy")
            return {"ids": {"imdb": "tt123"}, "title": "Old film", "by": "name", "cached": True}

        service.look_up = match
        service._lookup_todo = [{"path": str(self.store.root / f"Old {i}.mkv")} for i in range(2)]
        service._run_lookups()
        self.assertEqual(self.store.settings.sources(), ["plex"])
        self.assertFalse(service.items)
        self.assertFalse(self.store.lookups())
        self.assertEqual(len(asked), 1)

    def test_failed_save_does_not_strand_the_lookup_queue(self):
        service = Service(self.store)
        service.look_up = lambda item, searched: {"ids": {}, "cached": True}
        service._lookup_todo = [{"path": "one"}, {"path": "two"}]
        save = self.store.save_lookup

        def fail_once(path, found):
            if path == "one":
                raise OSError("read-only")
            save(path, found)

        with patch.object(self.store, "save_lookup", side_effect=fail_once):
            service._run_lookups()
        self.assertEqual(self.store.lookups(), {"two": {"ids": {}}})


class NotificationTests(LocalStore):
    def setUp(self):
        super().setUp()
        self.now, self.status, self.sent = 0, 204, []
        self.store.update_settings(notify_url="https://one.example/hook")
        self.n = notify.Notifier(self.store, lambda: True, httpx.MockTransport(self.receive), lambda: self.now)
        self.n._wake = lambda: None

    def receive(self, request):
        self.sent.append((request.url.host, json.loads(request.content)))
        return httpx.Response(self.status)

    def drain(self):
        self.now += 100
        self.n.tick()
        self.n.retry()

    def test_change_destination_drops_both_waiting_and_retry(self):
        self.status = 503
        self.n.title("Old", "new", "ready")
        self.drain()
        self.n.title("Pending", "new", "ready")
        self.store.update_settings(notify_url="https://two.example/hook")
        self.status = 204
        self.n.title("New", "new", "ready")
        self.drain()
        self.assertEqual([(h, b["titles"]) for h, b in self.sent], [("one.example", ["Old"]), ("two.example", ["New"])])

    def test_failed_source_recovers_as_another_goes_offline(self):
        self.status = 503
        for _ in range(2):
            self.n.sources({"plex": "Plex is offline"})
        self.n.sources({"emby": "Emby is offline"})
        self.status = 204
        self.drain()
        self.n.sources({"emby": "Emby is offline"})
        self.assertEqual([b["message"] for _, b in self.sent], ["Plex is offline", "Emby is offline"])

    def test_only_final_title_outcome_is_sent(self):
        self.n.title("Film", "new", "error", "Disk full")
        self.n.title("Film", "error", "review")
        self.n.title("Film", "review", "ready")
        self.drain()
        self.assertEqual([b["event"] for _, b in self.sent], ["facts"])

    def test_retry_rebuilds_batch_without_recovered_title(self):
        self.status = 503
        for name in ("A", "B"):
            self.n.title(name, "new", "error", name + " unavailable")
        self.drain()
        self.status = 204
        self.n.title("A", "error", "ready")
        self.drain()
        self.assertEqual(self.sent[-1][1]["titles"], ["B"])
        self.assertEqual(self.sent[-1][1]["message"], "B. B unavailable")

    def test_remove_then_reconnect_does_not_replay_history(self):
        self.n.title("Old", "new", "ready")
        self.store.update_settings(notify_url="")
        self.store.update_settings(notify_url="https://one.example/hook")
        self.drain()
        self.assertFalse(self.sent)

    def test_destination_changed_during_delivery_cannot_receive_retry(self):
        def change(request):
            self.store.update_settings(notify_url="https://two.example/hook")
            return httpx.Response(503)
        self.n.transport = httpx.MockTransport(change)
        self.n.title("Old", "new", "ready")
        self.drain()
        self.n.transport = httpx.MockTransport(self.receive)
        self.drain()
        self.assertFalse(self.sent)

    def test_problem_resolved_during_failed_send_is_not_retried(self):
        def recover(request):
            self.n.title("Film", "error", "ready")
            return httpx.Response(503)
        self.n.transport = httpx.MockTransport(recover)
        self.n.title("Film", "new", "error", "Drive offline")
        self.drain()
        self.n.transport = httpx.MockTransport(self.receive)
        self.drain()
        self.assertEqual([b["event"] for _, b in self.sent], ["facts"])


class PlaybackTests(unittest.TestCase):
    def setUp(self):
        self.now, self.sent = 0, []
        self.rows = [{"Id": "screen", "UserId": "me", "NowPlayingItem": {"Type": "Movie", "Id": "film"},
                      "PlayState": {"PositionTicks": 0}}]
        self.watcher = nowplaying.Watcher(lambda: nowplaying.server_sessions(self.rows, "me"), "jellyfin",
                                          clock=lambda: self.now)
        self.follow = nowplaying.Follow(lambda: self.watcher, self, self.notes, httpx.MockTransport(self.receive))
        self.addCleanup(self.follow.client.close)
        self.addCleanup(self.follow._pool.shutdown)

    def hooks(self):
        return [("https://push.example/hook", "mine")]

    def resolves_inside(self, host):
        return False

    def notes(self, item):
        return [{"start_ms": 1000, "duration_ms": 2000}]

    def receive(self, request):
        self.sent.append(json.loads(request.content))
        return httpx.Response(204)

    def tick(self):
        self.follow.tick()
        self.follow.flush()

    def test_stop_during_address_lookup_cancels_old_schedule(self):
        def stop(host):
            self.rows.clear()
            self.watcher.poll()
            return False
        self.resolves_inside = stop
        self.tick()
        self.resolves_inside = lambda host: False
        self.tick()
        self.assertEqual([body["sessions"] for body in self.sent], [[]])

    def test_delivery_clock_includes_address_lookup(self):
        def delay(host):
            self.now += 4
            return False
        self.resolves_inside = delay
        self.tick()
        self.assertEqual(self.sent[0]["sessions"][0]["position_ms"], 4000)
        self.assertEqual(self.sent[0]["upcoming"]["screen"], [])

    def test_invalid_speed_does_not_break_playback(self):
        for bad in (float("inf"), True, 10 ** 400):
            with self.subTest(speed=bad):
                self.rows[0]["PlayState"]["PlaybackRate"] = bad
                self.watcher.poll()
                self.now += 2
                self.assertEqual(self.watcher.answer()["sessions"][0]["rate"], 1.0)
