"""Closing the web app must save pending work before another server opens the folder."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from factrack.config import Store
from factrack.web.app import create_app


class ShutdownWrites(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name))
        self.addCleanup(self.store.flush_lookups)
        self.addCleanup(self.store.flush_state)
        self.store.STATE_WRITE_S = 60
        self.store.STATE_BYTES_S = 1  # force consecutive lookups into a batch
        self.app = create_app(self.store, background=False)

    def queue_changes(self):
        self.store.set_state("7", status="ready")
        self.store.save_lookup("a", {"title": "First"})
        self.store.save_lookup("b", {"title": "Last"})

    def test_immediate_restart_reads_status_and_last_match(self):
        with TestClient(self.app):
            self.queue_changes()
            self.assertTrue(self.store._state_dirty and self.store._lookups_dirty)
        reopened = Store(self.store.root)
        self.assertEqual(reopened.get_state("7").get("status"), "ready")
        self.assertEqual(reopened.lookup("b"), {"title": "Last"})

    def test_bad_state_write_still_flushes_matches_and_can_be_retried(self):
        original = self.store._write_text

        def fail_state(path, *args, **kwargs):
            if path.name == "state.json":
                raise OSError("state unavailable")
            return original(path, *args, **kwargs)

        with patch.object(self.store, "_write_text", side_effect=fail_state):
            with TestClient(self.app):
                self.queue_changes()
        self.assertTrue(self.store._state_dirty)
        self.assertEqual(Store(self.store.root).lookup("b"), {"title": "Last"})
        self.store.flush_state()
        self.assertEqual(Store(self.store.root).get_state("7").get("status"), "ready")

    def test_bad_match_write_leaves_status_saved_and_match_retryable(self):
        with patch.object(self.store, "_write_json", wraps=self.store._write_json) as write:
            with TestClient(self.app):
                self.queue_changes()
                write.side_effect = OSError("matches unavailable")
        self.assertTrue(self.store._lookups_dirty)
        self.assertEqual(Store(self.store.root).get_state("7").get("status"), "ready")
        self.store.flush_lookups()
        self.assertEqual(Store(self.store.root).lookup("b"), {"title": "Last"})

    def test_shutdown_without_changes_does_not_rewrite_the_library(self):
        with TestClient(self.app):
            pass
        self.assertFalse((self.store.root / "state.json").exists())
        self.assertFalse((self.store.root / "lookups.json").exists())
