"""Arrival checks with the index loaded before, during or after a library poll."""
from pathlib import Path
import tempfile
import unittest

import httpx

from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import Service
from factrack.web.app import library_watch, look_for_named, look_in_folders


class LibraryArrivals(unittest.TestCase):
    def setup_source(self, kind):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name))
        self.addCleanup(self.store.flush_state)
        field = "libraries" if kind == "plex" else kind + "_libraries"
        self.store.update_settings(setup_complete=True, community_enabled=False,
                                   **{kind + "_url": "http://media.example", kind + "_token": "token", field: ["1"]})
        self.service = Service(self.store)
        self.service._upgrade_subtitles = lambda: None
        self.service.libraries = [{"key": "1", "source": kind}]
        self.service.index_loaded = True
        self.kind = kind
        self.remote, self.queued, self.last = {}, [], {}
        self.service.library_print = lambda: (kind, len(self.remote))
        self.service.scan = lambda: self.service._apply_scan([kind], self.service.libraries, dict(self.remote), {})
        self.service.unread_titles = lambda since: set()
        self.service.versions_changed = lambda since: False
        self.service.enqueue = lambda key, trigger: self.queued.append(key)

    def add(self, key):
        self.remote[key] = PlexItem(key, "Film", 2020, "movie", ["/media/Film/Film.mkv"],
                                    imdb="tt0000001", source=self.kind)

    def poll(self):
        return library_watch(self.store, self.service, self.last)

    def test_first_title_in_empty_plex_library(self):
        self.setup_source("plex")
        self.assertEqual(self.poll(), [])
        self.add("7")
        self.assertEqual(self.poll(), ["7"])
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.queued, ["7"])

    def test_manual_refresh_during_equal_count_replacement(self):
        for kind in ("jellyfin", "emby", "plex"):
            with self.subTest(kind=kind):
                self.setup_source(kind)
                self.add("1")
                self.service.scan()
                self.poll()
                self.remote.clear()
                self.add("2")
                self.service.scan()  # opened the library before the background check
                self.assertEqual(self.poll(), ["2"])
                self.assertEqual(self.poll(), [])
                self.assertEqual(self.queued, ["2"])

    def test_auto_new_media_disabled_during_scan(self):
        self.setup_source("jellyfin")
        self.add("1")
        self.service.scan()
        self.poll()
        self.add("2")
        scan = self.service.scan

        def disable():
            self.store.update_settings(auto_new_media=False)
            return scan()

        self.service.scan = disable
        self.assertEqual(self.poll(), [])
        self.assertFalse(self.queued)

    def test_old_connection_failure_cannot_mark_the_new_one_offline(self):
        self.setup_source("emby")

        def fail():
            self.service.change_media("emby", disconnect=True)
            raise httpx.ReadTimeout("old server")

        self.service.library_print = fail
        try:
            self.poll()
        except httpx.ReadTimeout:
            pass
        self.assertFalse(self.service.scan_errors)

    def test_a_second_event_for_the_same_path_survives_the_first_acknowledgement(self):
        self.setup_source("plex")
        self.add("1")
        self.service.scan()
        path = "film/film.mkv"
        self.service.arrivals.tell([path])

        def enqueue(key, trigger):
            self.service.arrivals.tell([path])

        self.service.enqueue = enqueue
        self.assertEqual(look_for_named(self.store, self.service), ["1"])
        self.assertEqual(self.service.arrivals.names(), {path})

    def episodes(self, kind):
        self.setup_source(kind)
        for i, show in enumerate(("Alpha", "Beta"), 1):
            self.remote[show] = PlexItem(show, "Pilot", 2020, "episode", [f"/tv/{show}/Season 01/S01E01.mkv"],
                                         source=kind, show_tvdb=i, season=1, episode=1)
        self.service.scan()

    def test_bazarr_wakes_only_the_named_episode(self):
        from factrack import arrivals
        for kind in ("plex", "jellyfin", "emby"):
            with self.subTest(kind=kind):
                self.episodes(kind)
                news = arrivals.read(rb"D:\TV\Beta\Season 01\S01E01.mkv")
                self.service.note_arrival(self.service.connection_revision, news.files)
                self.assertEqual(look_for_named(self.store, self.service), ["Beta"])
                self.assertFalse(self.service.arrivals.names())

    def test_sonarr_waits_for_the_right_series_then_acknowledges_it(self):
        from factrack import folders
        self.episodes("jellyfin")
        beta = self.service.items.pop("Beta")
        news = folders.told({"series": {"path": "/download/Beta", "tvdbId": 2},
                             "episodeFile": {"path": "/download/Beta/Season 01/S01E01.mkv"}})
        self.service.note_arrival(self.service.connection_revision, news)
        self.assertFalse(look_for_named(self.store, self.service))
        self.assertTrue(self.service.arrivals.names())
        self.service.items["Beta"] = beta
        self.assertEqual(look_for_named(self.store, self.service), ["Beta"])
        self.assertFalse(self.service.arrivals.names())

    def test_both_series_keep_separate_pending_events(self):
        from factrack import arrivals
        self.episodes("emby")
        beta = self.service.items.pop("Beta")
        for show in ("Alpha", "Beta"):
            news = arrivals.read(f"/media/{show}/Season 01/S01E01.mkv".encode())
            self.service.note_arrival(self.service.connection_revision, news.files)
        self.assertEqual(look_for_named(self.store, self.service), ["Alpha"])
        self.service.items["Beta"] = beta
        self.assertEqual(look_for_named(self.store, self.service), ["Beta"])
        self.assertFalse(self.service.arrivals.names())

    def test_named_folder_lookup_does_not_requeue_other_series(self):
        from factrack import arrivals
        self.episodes("plex")
        self.service.change_media("files", media_folders=["/tv"])
        self.service.items = self.remote
        self.service.scan = lambda: None
        news = arrivals.read(b"/media/Alpha/Season 01/S01E01.mkv")
        self.assertEqual(look_in_folders(self.store, self.service, news.files), ["Alpha"])

    def test_folder_event_does_not_queue_a_replacement_library(self):
        self.setup_source("plex")
        self.service.change_media("files", media_folders=["/first"])

        def switch():
            self.service.change_media("files", media_folders=["/second"])
            self.service.items = {"f": PlexItem("f", "New", 2020, "movie", ["/second/Film/Film.mkv"], source="files")}

        self.service.scan = switch
        self.assertEqual(look_in_folders(self.store, self.service, {"film/film.mkv"}), [])
        self.assertFalse(self.queued)


def test_coalesced_folder_events_keep_both_series(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    from factrack.web import app as web

    media = tmp_path / "TV"
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, media_folders=[str(media)], community_enabled=False, webhook_key="test")
    service = Service(store)
    service._queue_lookups = lambda todo: None
    service._upgrade_subtitles = lambda: None
    service.enqueue = lambda *args: None
    tasks = []
    webapp = web.create_app(store, service, background=False)
    monkeypatch.setattr(web, "FOLDER_QUIET_S", 0)
    monkeypatch.setattr(web, "threading", SimpleNamespace(
        Thread=lambda target, daemon: SimpleNamespace(start=lambda: tasks.append(target))))
    with TestClient(webapp) as client:
        for i, show in enumerate(("Alpha", "Beta"), 1):
            episode = media / show / "Season 01" / "S01E01.mkv"
            episode.parent.mkdir(parents=True)
            episode.write_bytes(b"video")
            payload = {"eventType": "Download", "series": {"title": show, "path": "/tv/" + show, "tvdbId": i},
                       "episodeFile": {"path": f"/tv/{show}/Season 01/S01E01.mkv"}}
            assert client.post("/api/v1/apps/webhook?key=test", json=payload).json()["ok"]
        worker, = tasks
        worker()
    assert {Path(p).parents[1].name: row["ids"]["tvdb"] for p, row in store.lookups().items()} == {"Alpha": 1, "Beta": 2}
