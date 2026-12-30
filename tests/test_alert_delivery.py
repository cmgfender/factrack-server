"""A first HTTP request can block while a later notification becomes obsolete."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import httpx

from factrack.config import Store
from factrack.notify import Notifier


class AlertDelivery(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name))
        self.store.update_settings(notify_url="https://receiver.example/changes")
        self.now, self.code, self.sent, self.during = 0, 204, [], None
        self.n = Notifier(self.store, lambda: True, httpx.MockTransport(self.post), lambda: self.now)
        self.n._wake = lambda: None

    def post(self, request):
        self.sent.append(json.loads(request.content))
        callback, self.during = self.during, None
        if callback:
            callback()
        return httpx.Response(self.code)

    def prepare(self):
        self.n.title("First", "new", "ready", key="1")
        self.n.title("Fixed", "new", "error", "Old problem", key="2")
        self.n.title("Still missing", "new", "error", "Drive offline", key="3")
        self.now += 100

    def test_recovery_during_an_earlier_post_prunes_the_following_batch(self):
        self.prepare()
        self.during = lambda: self.n.title("Fixed", "error", "ready", key="2")
        self.n.tick()
        self.assertEqual(self.sent[-1]["message"], "Still missing. Drive offline")
        self.assertEqual(self.sent[-1]["count"], 1)
        self.now += 100
        self.n.tick()
        self.assertEqual(self.sent[-1]["titles"], ["Fixed"])
        self.assertFalse(self.n._sending)

    def test_recovery_during_the_first_retry_cancels_a_later_one(self):
        self.prepare()
        self.code = 503
        self.n.tick()
        self.code = 204
        self.now += 100
        self.sent.clear()

        def recover():
            self.n.forget("Fixed", "2")
            self.n.forget("Still missing", "3")

        self.during = recover
        self.n.retry()
        self.assertEqual([m["titles"] for m in self.sent], [["First"]])
        self.assertFalse(self.n._sending)

    def test_a_title_correction_does_not_leave_the_old_problem_pending(self):
        self.n.title("Unknown", "new", "error", "Bad match", "17")
        self.n.title("Unknown", "new", "error", "Other copy", "18")
        self.n.title("Right title", "error", "ready", key="17")
        self.now += 100
        self.n.tick()
        self.assertEqual([m["message"] for m in self.sent], ["Right title", "Unknown. Other copy"])

    def test_renamed_title_can_be_cleared_from_a_retry_by_key(self):
        self.code = 503
        self.n.title("Unknown", "new", "error", "Bad match", "17")
        self.now += 100
        self.n.tick()
        self.n.forget("Corrected", "17")
        self.now += 100
        self.n.retry()
        self.assertEqual(len(self.sent), 1)

    def test_source_error_changes_while_the_initial_request_is_failing(self):
        self.code = 503
        self.n.sources({"jellyfin": "Restarting"})
        self.during = lambda: self.n.sources({"jellyfin": "Sign in again"})
        self.n.sources({"jellyfin": "Restarting"})
        self.code = 204
        self.now += 100
        self.n.retry()
        self.assertEqual(len(self.sent), 1)
        self.n.sources({"jellyfin": "Sign in again"})
        self.assertEqual(self.sent[-1]["message"], "Sign in again")

    def test_changed_problem_gets_a_fresh_confirmation(self):
        for reason in ("Starting", "Starting", "Sign in", "Sign in", "Sign in"):
            self.n.sources({"emby": reason})
        self.assertEqual([m["message"] for m in self.sent], ["Starting", "Sign in"])

    def test_reset_during_delivery_releases_every_batch(self):
        self.prepare()
        self.during = self.n.reset
        self.n.tick()
        self.assertEqual([m["event"] for m in self.sent], ["facts"])
        self.assertFalse(self.n._sending)
        self.assertFalse(self.n._unsent)
