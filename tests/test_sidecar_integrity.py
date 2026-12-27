"""Run with Python from the factrack-server root using the server's dependencies."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from factrack.media import sidecar_candidates, viewer_subtitles
from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import Service
from factrack.srt import Cue
from factrack.nowplaying import Watcher
from factrack.client import Follower


class Sidecars(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = Store(self.root / "config")
        self.addCleanup(self.store.flush_state)
        self.store.update_settings(community_enabled=False, sub_combined=True)
        self.service = Service(self.store)
        self.video = self.root / "first.mkv"
        self.video.touch()
        self.item = PlexItem("r", "Sample", 2026, "movie", [str(self.video)],
                             imdb="tt1234567", source="files")
        self.service.items["r"] = self.item
        self.store.save_track(self.item.track_key, {
            "format": "factrack-bundle/0.2", "title": "Sample", "ids": {"imdb": "tt1234567"},
            "generated": True, "reference": {"runtime_ms": 7200000}, "official": ["first"],
            "notes": [{"id": "first", "text": "A production fact", "lang": "en",
                       "anchor": {"text": "Clouds are very high today", "cue_start_ms": 8000},
                       "start_ms": 8000, "duration_ms": 5000, "origin": "human", "reviewed": True}]
        })

    def test_refresh_preserves_an_unchanged_file_and_its_receipt(self):
        bundle = self.store.load_track(self.item.track_key)
        path, _ = self.service.write_sidecar(self.video, bundle, [])
        receipt = self.service._receipt(path)
        with mock.patch("factrack.service.write_replacing", side_effect=AssertionError("unchanged output")):
            self.service.write_sidecar(self.video, bundle, [])
        self.assertTrue(receipt.exists())
        self.assertTrue(self.service._owned(path))

    def test_refresh_without_community_cannot_drop_published_notes(self):
        bundle = self.store.load_track(self.item.track_key)
        previous = dict(bundle, notes=[dict(bundle["notes"][0], text="A community edit")])
        path, _ = self.service.write_sidecar(self.video, previous, [])
        original = path.read_bytes()
        self.store.set_state("r", status="ready", notes=1, community_ids=["first"], track_key=self.item.track_key)
        self.store.update_settings(community_enabled=True)
        with mock.patch.object(self.service, "community_answered", return_value=False), \
                mock.patch.object(self.service, "bundle_for_item", return_value=(bundle, [])):
            self.assertEqual(self.service.rerender_all(), 0)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.store.get_state("r")["status"], "ready")

    def test_another_multipart_edition_is_written_after_the_first_copy(self):
        parts = [self.root / f"Other-pt{i}.mkv" for i in (1, 2)]
        for part in parts:
            part.touch()
        self.service.file_dialogue = lambda *args: ([], "none")
        self.service.part_lengths = lambda *args: [5000, 20000]
        path, stats = self.service.write_sidecars([self.video, *parts], self.store.load_track(self.item.track_key),
                                                 None, None, cues=[], cue_video=self.video)
        self.assertEqual(path, self.root / "first.zxx.srt")
        self.assertEqual(stats["notes"], 1)
        text = (self.root / "Other-pt2.zxx.srt").read_text()
        self.assertIn("00:00:03,000", text)
        self.assertIn("A production fact", text)

    def test_failed_code_change_leaves_the_previous_file_intact(self):
        bundle = self.store.load_track(self.item.track_key)
        old = vars(self.store.settings).copy()
        path, _ = self.service.write_sidecar(self.video, bundle, [])
        original = path.read_bytes()
        self.store.update_settings(sub_lang="qaa")
        def fail(*args):
            raise OSError("full disk")
        self.service._write_receipt = fail
        with self.assertRaises(OSError):
            self.service.write_sidecar(self.video, bundle, [], previous=old)
        self.assertEqual(path.read_bytes(), original)
        self.assertTrue(self.service._owned(path))
        self.assertFalse((self.root / "first.qaa.srt").exists())

    def test_code_change_retries_conflicts_only_and_keeps_the_unknown_file(self):
        self.service.dialogue = lambda *args: ([Cue(1, 8000, 10000, "Clouds are very high today")], "test")
        self.store.set_state("r", status="ready")
        path = self.root / "first.zxx.srt"
        path.write_text("Keep this file")
        old = vars(self.store.settings).copy()
        self.assertEqual(self.service.rerender_all(old), 0)
        self.assertEqual(self.store.get_state("r")["status"], "error")
        self.assertEqual(self.service.rerender_all(old), 0)
        self.store.update_settings(sub_lang="qaa")
        self.assertEqual(self.service.rerender_all(old), 1)
        self.assertEqual(self.store.get_state("r")["status"], "ready")
        self.assertEqual(self.store.get_state("r")["sidecar"], str(self.root / "first.qaa.srt"))
        self.assertEqual(path.read_text(), "Keep this file")
        self.store.set_state("r", status="error", message="Provider unavailable")
        self.assertEqual(self.service.rerender_all(old), 0)

    def test_replacing_a_receipt_retires_the_previous_bytes_for_other_paths(self):
        bundle = self.store.load_track(self.item.track_key)
        path, _ = self.service.write_sidecar(self.video, bundle, [])
        copy = self.root / "archived.zxx.srt"
        copy.write_bytes(path.read_bytes())
        self.assertTrue(self.service._owned(copy))
        bundle["notes"][0]["text"] = "Edited note"
        self.service.write_sidecar(self.video, bundle, [])
        self.assertTrue(self.service._owned(path))
        with self.assertRaises(FileExistsError):
            self.service._refuse_to_replace(copy)
        self.assertFalse(Service(self.store)._owned(copy))

    def test_duplicate_receipts_only_prove_ownership_until_the_last_one_is_gone(self):
        bundle = self.store.load_track(self.item.track_key)
        path, _ = self.service.write_sidecar(self.video, bundle, [])
        copy = self.root / "another.zxx.srt"
        copy.write_bytes(path.read_bytes())
        self.assertTrue(self.service._owned(copy))
        other, _ = self.service.write_sidecar(self.root / "second.mkv", bundle, [])
        self.service._remove_own(path)
        self.assertTrue(self.service._owned(copy))
        self.service._remove_own(other)
        self.assertFalse(self.service._owned(copy))
        self.assertFalse(Service(self.store)._owned(copy))

    def test_unfinished_replacement_does_not_claim_an_unrelated_path(self):
        import hashlib
        bundle = self.store.load_track(self.item.track_key)
        path, _ = self.service.write_sidecar(self.video, bundle, [])
        unrelated = self.root / "untouched.srt"
        unrelated.write_text("Pending content")
        old, new = [hashlib.sha256(p.read_bytes()).hexdigest() for p in (path, unrelated)]
        self.service._write_receipt(path, f"{old}\n{new}")
        self.assertTrue(self.service._owned(path))
        self.assertFalse(self.service._owned(unrelated))
        self.assertFalse(Service(self.store)._owned(unrelated))
        path.write_bytes(unrelated.read_bytes())  # the data write finished before shutdown
        self.assertTrue(Service(self.store)._owned(path))

    def test_stale_receipt_removed_outside_server_no_longer_proves_a_move(self):
        path, _ = self.service.write_sidecar(self.video, self.store.load_track(self.item.track_key), [])
        copy = self.root / "old.zxx.srt"
        copy.write_bytes(path.read_bytes())
        self.assertTrue(self.service._owned(copy))
        self.service._receipt(path).unlink()
        self.assertFalse(self.service._owned(copy))

    def test_cleanup_keeps_a_copy_when_its_receipt_was_superseded(self):
        bundle = self.store.load_track(self.item.track_key)
        path, _ = self.service.write_sidecar(self.video, bundle, [])
        trailer = self.root / "first-trailer.mkv"
        trailer.touch()
        trailer_sub = trailer.with_suffix(".zxx.srt")
        old = path.read_bytes()
        trailer_sub.write_bytes(old)
        self.assertTrue(self.service._owned(trailer_sub))
        bundle["notes"][0]["text"] = "New release"
        self.service.write_sidecar(self.video, bundle, [])
        self.service._clear_extras([trailer])
        self.assertEqual(trailer_sub.read_bytes(), old)
        self.assertIn("New release", path.read_text())

    def test_abandoned_backups_and_receipt_links_cannot_prove_ownership(self):
        path, _ = self.service.write_sidecar(self.video, self.store.load_track(self.item.track_key), [])
        proof = self.service._receipt(path)
        saved = proof.with_suffix(".legacy")
        proof.rename(saved)
        proof.symlink_to(saved)
        self.assertFalse(self.service._owned(path))
        unrelated = self.root / "unrelated.srt"
        unrelated.write_bytes(path.read_bytes())
        self.assertFalse(Service(self.store)._owned(unrelated))

    def test_exact_legacy_upgrade_and_protected_dialogue(self):
        self.service.dialogue = lambda *args: ([Cue(1, 8000, 10000, "Clouds are very high today")], "test")
        self.store.set_state("r", status="ready")
        old = vars(self.store.settings).copy()
        path, _ = self.service.write_sidecar(self.video, self.store.load_track(self.item.track_key))
        original = path.read_bytes()
        receipt = self.service._receipt(path)
        receipt.unlink()
        self.store.update_settings(sub_prefix="NEW ")
        self.assertEqual(self.service.rerender_all(old), 1)
        self.assertIn("NEW A production fact", path.read_text())
        self.assertEqual(receipt.with_suffix(".legacy").read_bytes(), original)
        receipt.unlink()
        path.write_text("Personal dialogue")
        self.assertEqual(self.service.rerender_all(old), 0)
        self.assertEqual(path.read_text(), "Personal dialogue")
        self.assertEqual(self.store.get_state("r")["status"], "error")

    def test_a_new_track_code_takes_the_old_files_away(self):
        """Settings > Display: a new code for the trivia track left the file under the old code, a second trivia
        track in the player that was never updated again."""
        self.service.dialogue = lambda *args: ([Cue(1, 8000, 10000, "Clouds are very high today")], "test")
        self.store.update_settings(sub_combined=False)
        self.store.set_state("r", status="ready")
        self.service.write_sidecar(self.video, self.store.load_track(self.item.track_key))
        old = vars(self.store.settings).copy()
        self.store.update_settings(sub_lang="und")
        self.assertEqual(self.service.rerender_all(old), 1)
        self.assertEqual(sorted(p.name for p in self.root.glob("*.srt")), ["first.und.srt"])
        # a file under the old code that isn't ours stays
        theirs = self.root / "first.zxx.srt"
        theirs.write_text("1\n00:00:01,000 --> 00:00:02,000\nTheirs\n", encoding="utf-8")
        old = vars(self.store.settings).copy()
        self.store.update_settings(sub_lang="qaa")
        self.assertEqual(self.service.rerender_all(old), 1)
        self.assertEqual(sorted(p.name for p in self.root.glob("*.srt")), ["first.qaa.srt", "first.zxx.srt"])

    def test_the_media_app_is_told_when_a_rewrite_adds_or_removes_a_file(self):
        """A display change that adds or removes files (a new code, the dialogue + trivia track switched on) left the
        media app listing the old ones until its own next scan. One that only rewrites a file in place asks nothing."""
        self.service.dialogue = lambda *args: ([Cue(1, 8000, 10000, "Clouds are very high today")], "test")
        self.store.update_settings(sub_combined=False)
        self.store.set_state("r", status="ready")
        self.service.write_sidecar(self.video, self.store.load_track(self.item.track_key))
        asked = []
        self.service.refresh_in_app = lambda item: asked.append(item.rating_key) or True
        old = vars(self.store.settings).copy()
        self.store.update_settings(sub_prefix="NEW ")
        self.assertEqual(self.service.rerender_all(old), 1)
        self.assertEqual(asked, [])
        old = vars(self.store.settings).copy()
        self.store.update_settings(sub_lang="und")
        self.assertEqual(self.service.rerender_all(old), 1)
        self.assertEqual(asked, ["r"])

    def test_F1_preserve_original_dialogue(self):
        self.store.update_settings(sub_lang="en", sub_prefix="- ", sub_combined=False)
        existing = self.root / "first.en.srt"
        original = b"1\n00:00:01,000 --> 00:00:03,000\n- Hello.\n- Hi.\n"
        existing.write_bytes(original)
        self.service.process("r")
        self.assertEqual(existing.read_bytes(), original)

    def test_F3_do_not_copy_dialogue_between_editions(self):
        second = self.root / "second.mkv"
        second.touch()
        self.item.files.append(str(second))
        (self.root / "second.en.srt").write_text(
            "1\n00:00:22,000 --> 00:00:25,000\nClouds are very high today\n", encoding="utf-8")
        self.service.process("r")
        self.assertIn("Clouds are very high today", (self.root / "second.mis.srt").read_text())
        first_output = self.root / "first.mis.srt"
        if first_output.exists():
            self.assertNotIn("Clouds are very high today", first_output.read_text())


    def test_our_files_moved_with_their_video_are_still_ours(self):
        """A renamed or moved folder (Radarr or Sonarr moving a title, a new media path or folder mapping) takes the
        trivia files with it, but their receipts name the old place. Once the notes changed, the title showed "isn't a
        Factrack file we can verify" and kept its old notes for good."""
        bundle = self.store.load_track(self.item.track_key)
        path, _ = self.service.write_sidecar(self.video, bundle, [])
        moved = self.root / "Sample (2026)"
        moved.mkdir()
        video = moved / self.video.name
        self.video.rename(video)
        path.rename(moved / path.name)
        self.service = Service(self.store)  # after a restart too
        bundle["notes"][0]["text"] = "A production fact, corrected"
        out, _ = self.service.write_sidecar(video, bundle, [])
        self.assertIn("A production fact, corrected", out.read_text())
        # Someone's own file there is still left alone, and so is one of ours they edited.
        mine = moved / "first.mis.srt"
        mine.write_text("1\n00:00:01,000 --> 00:00:02,000\nMy own words.\n", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            self.service._refuse_to_replace(mine)
        out.write_text(out.read_text() + "\n", encoding="utf-8")
        self.assertFalse(self.service._owned(out))

    def test_receipts_survive_restart_and_protect_edits(self):
        track = self.store.load_track(self.item.track_key)
        self.store.update_settings(sub_prefix="!", sub_combined=False)
        out, _ = self.service.write_sidecar(self.video, track, [])
        other = Service(Store(self.store.root))
        other.write_sidecar(self.video, track, [])
        for text in ("", "ⓘ dialogue", "! not generated"):
            out.write_text(text)
            with self.assertRaises(FileExistsError):
                other.write_sidecar(self.video, track, [])
            self.assertEqual(out.read_text(), text)

    def test_combined_preflight_and_cleanup(self):
        (self.root / "first.en.srt").write_text(
            "1\n00:00:22,000 --> 00:00:25,000\nClouds are very high today\n")
        track = self.store.load_track(self.item.track_key)
        combined = self.root / "first.mis.srt"
        combined.write_text("ⓘ personal")
        with self.assertRaises(FileExistsError):
            self.service.write_sidecar(self.video, track)
        self.assertFalse((self.root / "first.zxx.srt").exists())
        self.store.update_settings(sub_combined=False)
        self.service.write_sidecar(self.video, track)
        self.assertEqual(combined.read_text(), "ⓘ personal")
        combined.unlink()
        self.store.update_settings(sub_combined=True)
        self.service.write_sidecar(self.video, track)
        self.assertTrue(combined.exists())
        self.store.update_settings(sub_combined=False)
        self.service.write_sidecar(self.video, track)
        self.assertFalse(combined.exists())

    def test_dotted_editions(self):
        extended = self.root / "first.Extended.mkv"
        extended.touch()
        sub = self.root / "first.Extended.en.sdh.srt"
        sub.touch()
        (self.root / "Subs").mkdir()
        (self.root / "Subs" / "English.srt").touch()
        for video, expected in [(self.video, []), (extended, [sub])]:
            self.assertEqual(sidecar_candidates(video), expected)
            self.assertEqual([f["path"] for f in viewer_subtitles(video)], expected)


class TimingContract(unittest.TestCase):
    def test_F2_server_position_is_already_current(self):
        # This is a passing server contract test. Simulate the two possible client timestamps.
        now = 0
        watch = Watcher(lambda: [dict(id="sid", mine=True, player={"id": "tv"}, item="x",
                                    title="Test", episode=None, state="playing",
                                    position_ms=100000, rate=1.0)], "plex", clock=lambda: now)
        watch.poll()
        now = 5
        s = watch.answer()["sessions"][0]
        self.assertEqual((s["position_ms"], s["age_ms"]), (105000, 5000))
        f = Follower([])
        f.report(5000, "x", "playing", s["position_ms"])
        self.assertEqual(f.at(5000)["position_ms"], 105000)

    def test_half_speed_late_report(self):
        f = Follower([])
        f.report(0, "x", "playing", 100000, 0.5)
        self.assertEqual(f.report(10000, "x", "playing", 103600, 0.5), "ease")
        self.assertEqual([f.at(t)["position_ms"] for t in range(10000, 14000, 1000)],
                         [105000, 105000, 105000, 105100])
