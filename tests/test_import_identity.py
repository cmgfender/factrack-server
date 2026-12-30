"""Ordinary Sonarr paths can be identical below the series folder."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from factrack import folders
from factrack.config import Store
from factrack.service import Service


def series(show, number):
    return folders.told({"series": {"title": show, "path": "/tv/" + show, "tvdbId": number},
                         "episodes": [{"seasonNumber": 1, "episodeNumber": 1}],
                         "episodeFile": {"path": f"/tv/{show}/Season 01/S01E01.mkv"}})


class ImportIdentity(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = Store(self.root / "config")
        self.addCleanup(self.store.flush_state)
        self.store.update_settings(setup_complete=True, community_enabled=False,
                                   media_folders=[str(self.root / "TV")])
        self.svc = Service(self.store)
        self.svc._upgrade_subtitles = lambda: None
        self.svc._queue_lookups = lambda todo: None
        self.svc.enqueue = lambda *args: None

    def video(self, name):
        p = self.root / "TV" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"video")
        return str(p)

    def test_sonarr_only_teaches_the_matching_series(self):
        alpha = self.video("Alpha/Season 01/S01E01.mkv")
        self.video("Beta/Season 01/S01E01.mkv")
        self.svc._told.update(series("Alpha", 234))
        self.svc.scan()
        self.assertEqual(set(self.store.lookups()), {alpha})
        self.assertEqual(self.store.lookups()[alpha]["ids"], {"tvdb": 234})
        self.assertEqual(sum(i.track_key == "tv/tvdb-234/s01e01" for i in self.svc.items.values()), 1)

    def test_unmounted_series_does_not_match_somebody_elses_episode(self):
        self.video("Beta/Season 01/S01E01.mkv")
        self.svc._told.update(series("Alpha", 234))
        self.svc.scan()
        self.assertFalse(self.store.lookups())

    def test_indistinguishable_paths_do_not_get_a_guessed_movie_id(self):
        for category in ("Family", "Archive"):
            self.video(category + "/The Film/Movie.mkv")
        self.svc._told.update(folders.told({"movie": {"tmdbId": 123},
                                           "movieFile": {"path": "/other/The Film/Movie.mkv"}}))
        self.svc.scan()
        self.assertFalse(self.store.lookups())

    def test_more_specific_suffix_works_across_windows_and_container_paths(self):
        target = self.video("Family/The Film/Movie.mkv")
        self.video("Archive/The Film/Movie.mkv")
        self.svc._told.update(folders.told({"movie": {"tmdbId": 123},
                                           "movieFile": {"path": r"D:\family\THE FILM\Movie.mkv"}}))
        self.svc.scan()
        self.assertEqual(set(self.store.lookups()), {target})

    def test_previous_library_cannot_supply_a_match(self):
        self.svc._told.update(series("Alpha", 1))
        self.svc.change_media("files", media_folders=[str(self.root / "Next")])
        self.assertFalse(self.svc._told)

    def test_only_a_successful_restore_discards_the_pending_match(self):
        self.svc._told.update(series("Alpha", 1))
        with self.assertRaises(OSError):
            with self.svc.restoring():
                raise OSError("unavailable")
        self.assertTrue(self.svc._told)
        with self.svc.restoring():
            pass
        self.assertFalse(self.svc._told)

    def test_correction_during_scan_survives_for_the_next_read(self):
        path = self.video("Alpha/Season 01/S01E01.mkv")
        self.svc._told.update(series("Alpha", 1))
        original = folders.scan

        def read(*args, **kwargs):
            result = original(*args, **kwargs)
            self.svc._told.update(series("Alpha", 2))
            return result

        with patch.object(folders, "scan", read):
            self.svc.scan()
        self.svc.scan()
        self.assertEqual(self.store.lookups()[path]["ids"], {"tvdb": 2})
        self.assertFalse(self.svc._told)

    def test_failed_lookup_save_keeps_the_pending_id(self):
        path = self.video("Alpha/Season 01/S01E01.mkv")
        self.svc._told.update(series("Alpha", 1))
        with patch.object(self.store, "save_lookups", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                self.svc.scan()
        self.assertTrue(self.svc._told)
        self.svc.scan()
        self.assertEqual(self.store.lookups()[path]["ids"], {"tvdb": 1})

    def test_identical_episode_names_in_a_single_import_burst(self):
        paths = [self.video(f"Show {i}/Season 01/S01E01.mkv") for i in range(25)]
        revision = self.svc.connection_revision
        for i in range(len(paths)):
            self.assertTrue(self.svc.note_arrival(revision, series(f"Show {i}", 200 + i)))
        self.svc.scan()
        self.assertEqual([self.store.lookups()[p]["ids"]["tvdb"] for p in paths], list(range(200, 225)))
        self.assertFalse(self.svc._told)

    def test_delayed_body_cannot_cross_connections_or_disable(self):
        revision = self.svc.connection_revision
        self.store.update_settings(auto_new_media=False)
        self.assertFalse(self.svc.note_arrival(revision, series("Alpha", 1)))
        self.store.update_settings(auto_new_media=True)
        self.svc.change_media("files", media_folders=[str(self.root / "Next")])
        self.assertFalse(self.svc.note_arrival(revision, series("Alpha", 1)))
        self.assertFalse(self.svc._told)
