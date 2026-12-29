"""Exercise failed full-server restores entirely in a disposable configuration folder."""
from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from factrack import backup
from factrack.config import Store


class RestoreRecovery(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = store = Store(self.root)
        store.STATE_WRITE_S = 0
        self.addCleanup(store.flush_state)
        store.update_settings(notes_level="light")
        for i in (1, 2, 3):
            store.save_track(f"movies/tt{i}", {"title": "Restored", "notes": []})
        store.set_state("1", status="working", before="ready")
        store.save_lookup("film", {"title": "Restored"})
        self.settings = asdict(store.settings)
        self.files = backup.read(backup.make(store))
        store.update_settings(notes_level="heavy")
        store.set_state("1", status="missing")
        store.save_lookup("film", {"title": "Original"})
        store.track_path("movies/tt3").unlink()
        for i in (1, 2, 4):
            store.save_track(f"movies/tt{i}", {"title": "Original", "notes": []})
        self.previous = self.snapshot()

    def snapshot(self):
        return {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*")
                if p.is_file() and p.name != "before-restore.zip"}

    def restore(self):
        backup.restore(self.store, self.files, self.settings)

    def assert_original(self):
        self.assertEqual(self.snapshot(), self.previous)
        self.assertEqual(self.store.lookups()["film"]["title"], "Original")
        self.assertEqual(self.store.settings.notes_level, "heavy")
        self.assertEqual(self.store.get_state("1")["status"], "missing")
        self.assertEqual(Store(self.root).get_state("1")["status"], "missing")

    def cut(self, renames):
        """Restore in a process of its own that dies, as in a power cut, just before that many files have been moved."""
        done = os.fork()
        if not done:
            left, replace = [renames], Path.replace

            def dying(path, dest):
                if ".restore" in str(path) or ".restore" in str(dest):
                    if not left[0]:
                        os._exit(9)
                    left[0] -= 1
                return replace(path, dest)
            try:
                with patch.object(Path, "replace", dying):
                    self.restore()
                os._exit(0)
            except BaseException:
                os._exit(1)
        return os.waitstatus_to_exitcode(os.waitpid(done, 0)[1])

    @unittest.skipUnless(hasattr(os, "fork"), "needs fork")
    def test_power_cut_at_any_moment_leaves_the_old_or_the_restored_server(self):
        self.store.flush_state()
        old = {k: v for k, v in self.previous.items()}
        cuts = 0
        for n in range(40):
            code = self.cut(n)
            again = Store(self.root)
            now = self.snapshot()
            self.assertEqual([p.name for p in self.root.glob(".restore*")], [], n)
            if code == 0:
                break
            self.assertEqual(code, 9)
            cuts += 1
            self.assertEqual(now, old, f"cut before rename {n}")
            self.assertEqual(again.settings.notes_level, "heavy")
        self.assertGreater(cuts, 8)
        self.assertEqual(again.settings.notes_level, "light")
        self.assertEqual(again.load_track("movies/tt1")["title"], "Restored")
        self.assertIsNone(again.load_track("movies/tt4"))

    @unittest.skipUnless(hasattr(os, "fork"), "needs fork")
    def test_a_command_beside_the_server_leaves_a_running_restore_alone(self):
        replace, seen = Path.replace, []

        def look(path, dest):
            if dest == self.root / "settings.json" and not seen:
                code = ("import sys; from factrack.config import Store; "
                        "print(len(list(Store(sys.argv[1]).root.glob('.restore-*'))))")
                seen.append(subprocess.run([sys.executable, "-c", code, str(self.root)], capture_output=True, text=True).stdout)
            return replace(path, dest)
        with patch.object(Path, "replace", look):
            self.restore()
        self.assertEqual(seen, ["1\n"])
        self.assertEqual(Store(self.root).settings.notes_level, "light")

    def test_disk_full_does_not_change_live_files_or_poison_retry(self):
        write = backup._write

        def fail_second(path, data):
            if path.name == "tt2.json":
                raise OSError("disk full")
            write(path, data)

        with patch.object(backup, "_write", fail_second):
            with self.assertRaises(OSError):
                self.restore()
        self.assert_original()
        self.restore()
        previous = backup.read((self.root / "before-restore.zip").read_bytes())
        self.assertEqual(json.loads(previous["tracks/movies/tt1.json"])["title"], "Original")
        self.assertNotIn("tracks/movies/tt3.json", previous)
        self.assertIn("tracks/movies/tt4.json", previous)

    def test_late_rename_failure_rolls_back_new_changed_and_removed_files(self):
        replace = Path.replace
        failed = []

        def fail_once(path, dest):
            if dest == self.root / "settings.json" and not failed:
                failed.append(path)
                raise OSError("rename failed")
            return replace(path, dest)

        with patch.object(Path, "replace", fail_once):
            with self.assertRaises(OSError):
                self.restore()
        self.assertTrue(failed)
        self.assert_original()

    def test_restore_preserves_unrelated_files(self):
        personal = self.root / "tracks" / "readme.txt"
        personal.write_text("Personal notes")
        self.restore()
        self.assertEqual(personal.read_text(), "Personal notes")
        self.assertIsNone(self.store.load_track("movies/tt4"))

    def test_successful_restore_is_durable_before_return(self):
        # Simulate a large library whose normal status writer would be deferred.
        self.store.STATE_WRITE_S = 60
        with patch.object(self.store, "_state_changed"):
            self.restore()
        reopened = Store(self.root)
        self.assertEqual(reopened.get_state("1")["status"], "ready")
        self.assertEqual(reopened.settings.notes_level, "light")
        self.assertEqual(reopened.lookups()["film"]["title"], "Restored")
        self.assertEqual(reopened.load_track("movies/tt3")["title"], "Restored")
        self.assertIsNone(reopened.load_track("movies/tt4"))
        self.assertEqual((self.root / "before-restore.zip").stat().st_mode & 0o777, 0o600)

    def test_second_failure_preserves_both_recovery_paths(self):
        replace = Path.replace

        def fail_on_install_and_undo(path, dest):
            if dest == self.root / "settings.json":
                raise OSError("drive offline")
            return replace(path, dest)

        with self.assertLogs("factrack", level="ERROR"), patch.object(Path, "replace", fail_on_install_and_undo):
            with self.assertRaises(backup.IncompleteRestore):
                self.restore()
        saved, = self.root.glob(".restore-*/previous/settings.json")
        self.assertEqual(json.loads(saved.read_bytes())["notes_level"], "heavy")
        archive = backup.read((self.root / "before-restore.zip").read_bytes())
        self.assertEqual(json.loads(archive["settings.json"])["notes_level"], "heavy")
        self.assertEqual(self.store.load_track("movies/tt1")["title"], "Original")

    def test_only_successful_restore_invalidates_pending_library_work(self):
        from factrack.service import LibrarySelectionError, Service
        service = Service(self.store)
        revision = service.connection_revision
        pending = [{"path": "old.mkv"}]
        service._lookup_todo = list(pending)
        service.queue.put("7")
        with self.assertRaises(LibrarySelectionError):
            with service.restoring():
                self.fail("restore started with a queued title")
        service.queue.get_nowait()
        service.queue.task_done()
        with self.assertRaises(OSError):
            with service.restoring():
                raise OSError("disk full")
        self.assertEqual(service._lookup_todo, pending)
        self.assertEqual(service.connection_revision, revision)
        with service.restoring():
            self.restore()
        self.assertFalse(service._lookup_todo)
        self.assertNotEqual(service.connection_revision, revision)

    def test_undo_returns_to_empty_history_and_an_empty_pairing_list(self):
        with TemporaryDirectory() as empty:
            destination = Store(Path(empty))
            destination.STATE_WRITE_S = 0
            incoming = dict(self.files)
            incoming["usage.json"] = b'[{"time":1,"calls":4}]'
            incoming["devices.json"] = b'{"devices":[{"id":"screen"}]}'
            incoming["factrack-backup.json"] = json.dumps({"format": backup.FORMAT, "sign_ins": True}).encode()
            backup.restore(destination, incoming, asdict(destination.settings))
            self.assertTrue(destination.lookups())
            undo = backup.read((destination.root / "before-restore.zip").read_bytes())
            backup.restore(destination, undo, asdict(destination.settings))
            reopened = Store(destination.root)
            self.assertEqual(reopened.lookups(), {})
            self.assertEqual(reopened.usage()["recent"], [])
            self.assertEqual(json.loads((destination.root / "devices.json").read_bytes())["devices"], [])

    def test_default_backup_leaves_devices_on_the_destination_alone(self):
        paired = self.root / "devices.json"
        original = b'{"devices":[{"id":"living-room"}]}'
        paired.write_bytes(original)
        self.assertNotIn("devices.json", self.files)
        self.restore()
        self.assertEqual(paired.read_bytes(), original)
