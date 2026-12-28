"""Jellyfin and Emby adapter checks. All HTTP requests end in in-memory fixtures."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from factrack import jellyfin as jf
from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import Service


GUID = "AABBCCDD-1234-ABCD-1234-123456789ABC"
COMPACT = GUID.replace("-", "").lower()


class MediaTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root / "config")
        self.store.STATE_WRITE_S = 0
        self.addCleanup(self.store.flush_state)

    def client(self, kind, get):
        server = jf.MediaServer(kind, "http://media.example", "example", "viewer",
                                transport=httpx.MockTransport(get))
        self.addCleanup(server.client.close)
        return server

    def scan(self, kind, rows, series=None):
        def get(req):
            if "Ids" in req.url.params:
                return httpx.Response(200, json={"Items": []})
            result = series or [] if req.url.params.get("IncludeItemTypes") == "Series" else rows
            return httpx.Response(200, json={"Items": result, "TotalRecordCount": len(result)})
        return self.client(kind, get).items({"key": "all"})

    def test_no_total_does_not_silently_cut_off_a_full_page(self):
        rows = [{"Id": str(i)} for i in range(5)]
        def get(req):
            start = int(req.url.params["StartIndex"])
            return httpx.Response(200, json={"Items": rows[start:start + 2]})
        with patch.object(jf, "PAGE", 2):
            for kind in jf.KINDS:
                with self.subTest(kind=kind):
                    self.assertEqual(self.client(kind, get)._all(), rows)

    def test_incomplete_and_repeated_pages_are_not_successful_scans(self):
        for kind in jf.KINDS:
            for repeat in (True, False):
                with self.subTest(kind=kind, repeat=repeat):
                    def get(req):
                        start = int(req.url.params["StartIndex"])
                        rows = [{"Id": "one"}] if repeat or not start else []
                        return httpx.Response(200, json={"Items": rows, "TotalRecordCount": 3})
                    with self.assertRaises(jf.MediaServerError):
                        self.client(kind, get)._all()

    def test_interrupted_scan_keeps_previous_index(self):
        for kind in jf.KINDS:
            with self.subTest(kind=kind):
                def get(req):
                    if req.url.path.endswith("/Views"):
                        return httpx.Response(200, json={"Items": [{"Id": "lib", "CollectionType": "movies"}]})
                    if req.url.path == "/Library/VirtualFolders":
                        return httpx.Response(200, json=[])
                    if req.url.params["IncludeItemTypes"] == "Series":
                        return httpx.Response(200, json={"Items": []})
                    rows = [{"Id": "half", "Type": "Movie"}] if req.url.params["StartIndex"] == "0" else []
                    return httpx.Response(200, json={"Items": rows, "TotalRecordCount": 4})
                service = Service(self.store, media_transport=httpx.MockTransport(get))
                service.change_media(kind, **{kind + "_url": "http://media.example", kind + "_token": "test",
                                              kind + "_user_id": "viewer"})
                self.store.update_settings(**{kind + "_libraries": ["lib"]})
                key = kind + "-previous"
                service.items = {key: PlexItem(key, "Original", 2020, "movie", [], source=kind)}
                service.scan()
                self.assertEqual(list(service.items), [key])
                self.assertIn(kind, service.scan_errors)

    def test_series_and_episode_can_use_different_guid_spellings(self):
        shows = [{"Id": GUID, "Name": "A show", "ProviderIds": {"Tvdb": "451"}}]
        rows = [{"Id": GUID, "Type": "Episode", "Name": "Part one", "SeriesId": COMPACT,
                 "ParentIndexNumber": 0, "IndexNumber": 1, "IndexNumberEnd": 2}]
        a, b = self.scan("jellyfin", rows, shows)
        self.assertEqual([a.track_key, b.track_key], ["tv/tvdb-451/s00e01", "tv/tvdb-451/s00e02"])
        self.assertEqual(a.rating_key, jf.item_key("jellyfin", COMPACT))
        self.assertEqual(b.rating_key, jf.item_key("jellyfin", COMPACT) + "-e2")
        self.assertNotEqual(jf.item_key("emby", GUID), jf.item_key("emby", COMPACT))

    def test_malformed_provider_does_not_mask_a_good_secondary_id(self):
        for kind in jf.KINDS:
            with self.subTest(kind=kind):
                movie, = self.scan(kind, [{"Id": "movie", "Type": "Movie",
                                          "ProviderIds": {"Imdb": "tt" + "7" * 14, "Tmdb": "452"}}])
                self.assertEqual(movie.track_key, "movies/tmdb-452")

    def test_external_dialogue_checks_all_labels_and_avoids_its_own_track(self):
        for kind in jf.KINDS:
            with self.subTest(kind=kind):
                good = {"Index": 2, "Codec": "subrip", "IsExternal": True, "Language": "eng",
                        "Title": "English", "Type": "Subtitle"}
                rows = [dict(good, Index=3, DisplayTitle="English - Commentary"),
                        dict(good, Index=4, Path="/Movies/Movie.en.forced.srt"),
                        dict(good, Index=5, DisplayTitle="Subtitles + Factrack"),
                        dict(good, Index=6, Path="/Movies/Movie.Factrack.eng.srt"),
                        dict(good, Index=-1), dict(good, Index=True), good]
                meta = {"Id": "1", "MediaSources": [{"Path": "/Movies/Movie.mkv", "Id": "v", "MediaStreams": rows}]}
                tracks = self.client(kind, lambda req: None).subtitle_streams(meta)
                self.assertEqual([s["id"] for s in tracks], ["v-2"])

    def test_disappearing_first_subtitle_falls_back_to_second_on_same_copy(self):
        video = self.root / "Movie.mkv"
        video.touch()
        streams = [{"Type": "Subtitle", "Codec": "srt", "IsExternal": True, "Index": i, "Language": "en"}
                   for i in (3, 4)]
        for kind in jf.KINDS:
            with self.subTest(kind=kind):
                def get(req):
                    if req.url.path.endswith("Items/m"):
                        return httpx.Response(200, json={"Id": "m", "MediaSources": [
                            {"Id": "v", "Path": str(video), "MediaStreams": streams}]})
                    if req.url.path.endswith("/4/Stream.srt"):
                        return httpx.Response(200, text="1\n00:00:01,000 --> 00:00:03,000\nRight copy.\n")
                    return httpx.Response(404)
                media = self.client(kind, get)
                service = Service(self.store)
                service.media_server = lambda src: media
                item = PlexItem(kind + "-m", "Movie", 2000, "movie", [str(video)], source=kind)
                cues, _ = service.server_dialogue(video, item)
                self.assertEqual(cues[0].text, "Right copy.")
                self.assertTrue(media.client.is_closed)

    def test_watching_another_cut_protects_active_jellyfin_subtitles(self):
        movie, = self.scan("jellyfin", [{"Id": "movie", "Type": "Movie", "MediaSources": [
            {"Id": "movie", "Path": "short.mkv"}, {"Id": COMPACT, "Path": "extended.mkv"}]}])
        session = {"Id": "tv", "NowPlayingItem": {"Id": GUID, "Type": "Movie"},
                   "PlayState": {"MediaSourceId": GUID, "IsPaused": True}}
        service = Service(self.store)
        service.media_server = lambda _: self.client("jellyfin", lambda req: httpx.Response(200, json=[session]))
        self.assertTrue(service.being_watched(movie))

    def test_cut_change_updates_the_schedule_even_at_the_same_position(self):
        from factrack import nowplaying as np
        import json

        for kind in jf.KINDS:
            with self.subTest(kind=kind):
                for name in ("short", "long"):
                    (self.root / f"{name}.mkv").touch()
                sources = [{"Id": name, "Path": str(self.root / f"{name}.mkv")} for name in ("short", "long")]
                item, = self.scan(kind, [{"Id": "main", "Type": "Movie", "MediaSources": sources}])
                service = Service(self.store)
                service.items = {item.rating_key: item}
                sessions = [{"Id": name, "UserId": "me", "NowPlayingItem": {"Id": "main", "Type": "Movie"},
                             "PlayState": {"MediaSourceId": name, "PositionTicks": 0}} for name in ("short", "long")]
                copies = jf.SessionCopies(kind)
                def fetch():
                    return np.server_sessions(sessions, "me", lambda it, ps: copies.resolve(service.items, it, ps))
                watcher = np.Watcher(fetch, kind)
                sent = []
                class Devices:
                    def hooks(self):
                        return [("https://push.example/hook", "mine")]

                    def resolves_inside(self, host):
                        return False

                def notes(key, version=None):
                    path = service.media_version(item, version)
                    return [{"start_ms": 40000 if path.stem == "long" else 20000, "duration_ms": 5000}]
                def receive(req):
                    sent.append(json.loads(req.content))
                    return httpx.Response(204)
                follow = np.Follow(lambda: watcher, Devices(), notes, httpx.MockTransport(receive))
                self.addCleanup(follow.client.close)
                self.addCleanup(follow._pool.shutdown)
                follow.tick()
                follow.flush()
                self.assertEqual({k: v[0]["start_ms"] for k, v in sent[0]["upcoming"].items()},
                                 {"short": 20000, "long": 40000})
                sessions[0]["PlayState"]["MediaSourceId"] = "long"
                follow.tick()
                follow.flush()
                self.assertEqual(sent[1]["upcoming"]["short"][0]["start_ms"], 40000)
                self.assertNotIn(".mkv", json.dumps(sent))

    def test_missing_copy_does_not_renumber_another_cut(self):
        for kind in jf.KINDS:
            with self.subTest(kind=kind):
                path = self.root / "extended.mkv"
                path.touch()
                sources = [{"Id": "one"}, {"Id": "other", "Path": str(path)}]
                movie, = self.scan(kind, [{"Id": "one", "Type": "Movie", "MediaSources": sources}])
                service = Service(self.store)
                service.items = {movie.rating_key: movie}
                resolve = jf.SessionCopies(kind).resolve
                self.assertEqual(resolve(service.items, {"Id": "one"}, {"MediaSourceId": "other"}), ("one", 1))
                self.assertEqual(resolve(service.items, {"Id": "other"}, {}), ("one", 1))
                self.assertIsNone(service.media_version(movie, 0))
                self.assertEqual(service.media_version(movie, 1), path)
                self.assertIsNone(service.media_version(movie, 2))
                self.assertIsNone(service.media_version(movie, -1))
                self.assertEqual(resolve({}, {"Id": "other"}, {}), ("other", None))

    def test_same_title_two_editions_only_uses_the_selected_copy_for_subtitles(self):
        for kind in jf.KINDS:
            with self.subTest(kind=kind):
                streams = [{"Type": "Subtitle", "IsExternal": True, "Index": 1, "Language": "eng", "Codec": "srt"}]
                meta = {"Id": "one", "MediaSources": [{"Id": name, "Path": name + ".mkv", "MediaStreams": streams}
                                                       for name in ("one", "two")]}
                media = self.client(kind, lambda req: None)
                self.assertEqual([s["id"] for s in media.subtitle_streams(meta, "two.mkv")], ["two-1"])
                self.assertEqual(media.subtitle_streams(meta, "other.mkv"), [])

    def test_split_version_has_one_slot_and_requires_every_part(self):
        for kind in jf.KINDS:
            with self.subTest(kind=kind):
                paths = [self.root / name for name in ("Film cd1.mkv", "Film cd2.mkv", "Film 4K.mkv")]
                for p in paths:
                    p.touch()
                sources = [{"Id": "main", "Path": str(paths[0])}, {"Id": "alt", "Path": str(paths[2])}]
                def get(req):
                    if req.url.path.endswith("/AdditionalParts"):
                        rows = [{"Id": "part", "Path": str(paths[1])}]
                    elif req.url.params.get("IncludeItemTypes") == "Movie,Episode":
                        rows = [{"Id": "main", "Type": "Movie", "MediaSources": sources}]
                    else:
                        rows = []
                    return httpx.Response(200, json={"Items": rows})
                movie, = self.client(kind, get).items({"key": "all"})
                service = Service(self.store)
                service.items = {movie.rating_key: movie}
                self.assertEqual(service.media_version(movie, 0), paths[0])
                self.assertEqual(service.media_version(movie, 1), paths[2])
                paths[1].unlink()
                self.assertIsNone(service.media_version(movie, 0))
                self.assertEqual(service.media_version(movie, 1), paths[2])

    def test_matching_saved_library_keeps_server_spelling_for_requests(self):
        def get(req):
            if req.url.path.endswith("/Views"):
                return httpx.Response(200, json={"Items": [{"Id": GUID, "CollectionType": "movies"}]})
            if req.url.path == "/Library/VirtualFolders":
                return httpx.Response(200, json=[{"ItemId": COMPACT, "Locations": ["/media"]}])
            self.assertEqual(req.url.params["ParentId"], GUID)
            rows = [] if req.url.params["IncludeItemTypes"] == "Series" else [{"Id": "1", "Type": "Movie"}]
            return httpx.Response(200, json={"Items": rows})

        service = Service(self.store, media_transport=httpx.MockTransport(get))
        self.store.update_settings(jellyfin_url="http://media.example", jellyfin_user_id="viewer",
                                   jellyfin_token="test", jellyfin_libraries=[COMPACT])
        self.assertEqual(service.scan(), 1)
        self.assertEqual(list(service.items), ["jellyfin-1"])
        self.assertEqual(service.libraries[0]["locations"], ["/media"])
        self.assertEqual(service.select_libraries("jellyfin", [COMPACT], {}), 1)

    def test_bad_entry_in_an_otherwise_valid_page_never_shortens_a_scan(self):
        for kind in jf.KINDS:
            for broken in (None, {}, {"Id": "   "}, {"Id": ["bad"]}, {"Id": "1"}):
                with self.subTest(kind=kind, broken=broken):
                    rows = [{"Id": "1"}, broken]
                    page = {"Items": rows, "TotalRecordCount": 2}
                    media = self.client(kind, lambda req: httpx.Response(200, json=page))
                    with self.assertRaises(jf.MediaServerError):
                        media._all()
