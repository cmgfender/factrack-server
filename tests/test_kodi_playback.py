"""Drive the real Kodi service with deterministic player, share and HTTP events."""
import importlib.util
import json
import sys
import threading
import types
import unittest
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import Mock, patch

from factrack import client

ROOT = Path(__file__).resolve().parents[1] / "integrations/kodi/service.factrack"
MOVIE = {"imdb": "tt0133093", "season": None, "episode": None}
NOTE = {"id": "a", "text": "First fact", "origin": "human", "start_ms": 1000, "duration_ms": 3000}
INFO = ("movie", MOVIE["imdb"], "", -1, -1)


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Playback(unittest.TestCase):
    def setUp(self):
        self.kodi, self.ui, self.vfs, self.settings = Mock(), Mock(), Mock(), Mock()
        self.kodi.Player = self.kodi.Monitor = object
        self.ui.getCurrentWindowId.return_value = 12005
        self.kodi.getCondVisibility.return_value = False
        self.kodi.executeJSONRPC.return_value = "{}"
        self.vfs.listdir.return_value = ([], [])
        self.settings.getSetting.side_effect = lambda k: {"level": "medium", "position": "top"}.get(k, "")
        self.settings.getLocalizedString.return_value = "Unchecked"
        lib = types.ModuleType("resources.lib")
        lib.factrack_client = client
        with patch.dict(sys.modules, {"xbmc": self.kodi, "xbmcgui": self.ui, "xbmcvfs": self.vfs,
                                     "xbmcaddon": types.SimpleNamespace(Addon=lambda: self.settings),
                                     "resources": types.ModuleType("resources"), "resources.lib": lib}):
            lib.title = self.title = module("resources.lib.title", "resources/lib/title.py")
            self.s = module("kodi_service", "service.py")
        # Keep thread substitutions local to this player. Other server tests can
        # still have real workers running while these tests run.
        self.s.threading = types.SimpleNamespace(Thread=threading.Thread, Lock=threading.Lock)
        self.player = self.s.Player()
        self.player.isPlayingVideo = lambda: True
        self.player.getPlayingFile = lambda: "plugin://sample/play/123"
        self.player.getTotalTime = lambda: 120
        self.player.getTime = lambda: 1.5
        self.tag = types.SimpleNamespace(getMediaType=lambda: "movie", getIMDBNumber=lambda: MOVIE["imdb"])
        self.player.getVideoInfoTag = lambda: self.tag

    def test_streams_never_browse_directories(self):
        self.vfs.listdir.side_effect = OSError("unavailable")
        for url in ("plugin://sample/play/item", "https://movies.invalid/a/movie.mp4", "rtsp://host/video",
                    "stack://a , b", "HTTP://example.invalid/a"):
            with self.subTest(url=url):
                self.assertEqual(self.s.identify(url, INFO), (MOVIE, None))
                self.assertEqual(self.s.identify(url, ("", MOVIE["imdb"], "", -1, -1)), (MOVIE, None))
        self.vfs.File.assert_not_called()
        self.vfs.listdir.assert_not_called()

    def test_no_inferred_movie_from_stream_query_or_episode_id(self):
        self.assertIsNone(self.title.which("https://site.invalid/foo.mkv?title=[imdbid-tt0133093]"))
        self.assertIsNone(self.title.which("plugin://player/view", "episode", "tt0133093", "", 1, 1))
        self.assertIsNone(self.title.which("/library/[imdbid-tt0133093]/title.mkv", "episode", "tt0133093"))

    def test_episode_numbers_from_kodi_win_over_a_stale_filename(self):
        path = "/Shows/Series [imdbid-tt0903747]/Season 01/S01E03.mkv"
        self.assertEqual(self.title.which(path, "episode", "tt9999999", "", 2, 5),
                         {"imdb": "tt0903747", "season": 2, "episode": 5})
        self.assertIsNone(self.title.which(path, "movie"))
        self.assertEqual(self.title.which(path, "episode", "tt9999999", "tt1234567"),
                         {"imdb": "tt1234567", "season": 1, "episode": 3})

    def test_episode_tag_and_show_nfo_complement_each_other(self):
        path = "/Shows/Series/Named episode [imdbid-tt9999999].mkv"
        episode = "<episodedetails><uniqueid type='imdb'>tt9999999</uniqueid></episodedetails>"
        show = "<tvshow><uniqueid type='imdb'>tt0903747</uniqueid></tvshow>"
        for nfo in (None, episode):
            with self.subTest(nfo=nfo):
                self.assertIsNone(self.title.which(path, "episode", "tt9999999", "", 0, 4, nfo))
                self.assertEqual(self.title.which(path, "episode", "tt9999999", "", 0, 4, nfo, show),
                                 {"imdb": "tt0903747", "season": 0, "episode": 4})

    def test_episode_zero_is_a_valid_explicit_kodi_library_item(self):
        self.assertEqual(self.title.which("plugin://show/intro", "episode", "tt9999999", "tt0903747", 1, 0),
                         {"imdb": "tt0903747", "season": 1, "episode": 0})

    def test_trailer_or_extra_does_not_inherit_the_feature_id(self):
        folder = "/Movies/The Matrix (1999) [imdbid-tt0133093]/"
        for filename in ("trailer.mkv", "The Matrix (1999)-trailer2.mp4", "Film-featurette.mkv",
                         "Film-deleted2.mkv", "Film-interview.mkv", "Film.sample.avi", "Film-trailer.MOV"):
            with self.subTest(filename=filename):
                self.assertIsNone(self.title.which(folder + filename))
        self.assertEqual(self.title.which(folder + "The Matrix (1999).mkv"), MOVIE)
        self.assertEqual(self.title.which(folder + "Trailer Park.mkv"), MOVIE)
        self.assertEqual(self.title.which("plugin://video/trailer.mkv", *INFO), MOVIE)
        self.assertEqual(self.title.which(folder + "Sample.mkv", *INFO), MOVIE)

    def test_read_dialogue_subtitle_encodings_and_line_endings(self):
        line = "We’re meeting in the café."
        for encoding in ("utf-8", "utf-8-sig", "utf-16", "utf-16-be", "utf-16-le",
                         "utf-32", "utf-32-be", "utf-32-le", "cp1252"):
            for end in ("\n", "\r", "\r\n"):
                with self.subTest(encoding=encoding, end=end):
                    text = end.join(("1", "00:00:01,000 --> 00:00:02,000", line, ""))
                    self.vfs.File.return_value.readBytes.return_value = bytearray(text.encode(encoding))
                    cues = client.parse_srt(self.s.read("Film.en.srt"))
                    self.assertEqual([(c["start_ms"], c["text"]) for c in cues], [(1000, line)])

    def test_utf16_show_metadata_preserves_series_id_and_closes_file(self):
        data = "<tvshow><uniqueid type='imdb'>tt0903747</uniqueid></tvshow>"
        handle = self.vfs.File.return_value
        handle.readBytes.return_value = data.encode("utf-16")
        nfo = self.s.read("tvshow.nfo")
        handle.close.assert_called_once()
        self.assertEqual(self.title.which("/Series/S01E02.mkv", show_nfo=nfo),
                         {"imdb": "tt0903747", "season": 1, "episode": 2})

    def test_inaccessible_share_uses_runtime(self):
        self.vfs.listdir.side_effect = OSError()
        for path in ("smb://host/path/title.mkv", "nfs://host/path/title.mkv", r"D:\movies\movie.mkv"):
            self.assertEqual(self.s.identify(path, INFO), (MOVIE, None))
        self.assertEqual(self.vfs.listdir.call_count, 3)

    def test_same_folder_show_nfo(self):
        def read(path):
            if path == "/shows/X/tvshow.nfo":
                return "<tvshow><uniqueid type='imdb'>tt0903747</uniqueid></tvshow>"
        with patch.object(self.s, "read", side_effect=read):
            which, _ = self.s.identify("/shows/X/S02E04.mkv", ("episode", "", "", 2, 4))
            self.assertEqual(which, {"imdb": "tt0903747", "season": 2, "episode": 4})

    def test_episode_resolves_series_library_id_on_kodi(self):
        self.tag.getMediaType = lambda: "episode"
        self.tag.getSeason, self.tag.getEpisode = lambda: 0, lambda: 5
        self.tag.getDbId = lambda: 7
        self.kodi.executeJSONRPC.side_effect = [
            json.dumps({"result": {"episodedetails": {"tvshowid": 12}}}),
            json.dumps({"result": {"tvshowdetails": {"uniqueid": {"imdb": "tt0903747"}}}})]
        info, _ = self.s.metadata(self.player)
        self.assertEqual(self.title.which("plugin://episode/7", *info),
                         {"imdb": "tt0903747", "season": 0, "episode": 5})
        self.assertEqual(json.loads(self.kodi.executeJSONRPC.call_args.args[0])["params"]["tvshowid"], 12)

    def test_streamed_episode_can_supply_series_id_separately(self):
        self.tag.getMediaType = lambda: "episode"
        self.tag.getSeason, self.tag.getEpisode = lambda: 4, lambda: 2
        self.tag.getUniqueID = lambda key: {"imdb": "tt0133093", "tvshow.imdb": "tt0903747"}[key]
        info, _ = self.s.metadata(self.player)
        self.assertEqual(self.title.which("plugin://episode/42", *info),
                         {"imdb": "tt0903747", "season": 4, "episode": 2})

    def test_server_only_movie_uses_explicit_tmdb_and_does_not_query_community(self):
        self.tag.getIMDBNumber = lambda: "4242"
        self.tag.getUniqueID = lambda name: "4242" if name == "tmdb" else ""
        info, _ = self.s.metadata(self.player)
        with patch.object(client, "_get_json", side_effect=[{"notes": [NOTE]}, None]) as fetch:
            for server, expected_calls, notes in (("", 0, []), ("http://local", 1, [NOTE]), ("http://local", 2, [])):
                self.player.load(0, "plugin://example", info, 90000, "medium", False, server)
                self.assertEqual(fetch.call_count, expected_calls)
                self.assertEqual(self.player.notes, notes)
        self.assertEqual(fetch.call_count, 2)
        for request in fetch.call_args_list:
            self.assertTrue(request.args[0].startswith("http://local/api/v1/tracks/movies/tmdb-4242?"))

    def test_server_episode_requires_parent_provider_and_episode_numbers(self):
        self.tag.getMediaType = lambda: "episode"
        self.tag.getSeason, self.tag.getEpisode = lambda: 1, lambda: 4
        self.tag.getUniqueID = lambda key: "9981" if key in ("tmdb", "tvdb") else ""
        self.tag.getDbId = lambda: 6
        self.kodi.getInfoLabel.return_value = ""
        for namespace in ("tmdb", "tvdb"):
            self.kodi.executeJSONRPC.side_effect = [
                json.dumps({"result": {"episodedetails": {"tvshowid": 1}}}),
                json.dumps({"result": {"tvshowdetails": {"uniqueid": {namespace: "4242"}}}})]
            info, _ = self.s.metadata(self.player)
            with patch.object(client, "_get_json", return_value={"notes": [NOTE]}) as fetch:
                self.player.load(0, "plugin://show", info, 90000, "medium", False, "http://local")
                self.assertEqual(fetch.call_count, 1)
                self.assertIn("/tracks/tv/" + namespace + "-4242/s01e04?", fetch.call_args.args[0])
                self.player.load(0, "plugin://show", (*info[:4], -1), 90000, "medium", False, "http://local")
                self.assertEqual(fetch.call_count, 1)

    def test_alternate_provider_stays_secondary_to_the_existing_imdb_match(self):
        info = ("movie", "tmdb-4242", "", -1, -1)
        path = "/library/Film [imdbid-tt0133093].mkv"
        self.assertEqual(self.s.identify(path, info, server=True), (MOVIE, None))
        with patch.object(self.s, "read", return_value="<movie><imdbid>tt0133093</imdbid></movie>"):
            self.assertEqual(self.s.identify("/library/Film.mkv", info, server=True), (MOVIE, None))
        for value in (0, False, -4, 0.2, "4242?x", "4242/5", " 42", "tt0133093", "1234567890123"):
            self.assertFalse(self.title.provider_id({"tmdb": value}))
        self.assertFalse(self.title.provider_id({"tvdb": 42}))
        self.assertFalse(self.title.provider_id({}, "42", series=True))

    def test_old_video_tag_api_does_not_abort_loading(self):
        info, duration = self.s.metadata(self.player)
        self.assertEqual((info, duration), (INFO, 120000))

    def test_filter_out_special_tracks_and_other_copies(self):
        files = ["Film.en.forced.srt", "Film.en.commentary.srt", "Film.mis.vtt", "Film.Factrack.en.srt",
                 "Film.en.signs.srt", "Film 2.eng.srt"]
        self.assertIsNone(self.title.dialogue_file("Film.mkv", files))
        self.assertEqual(self.title.dialogue_file("Film.mkv", files + ["Film.fr.vtt"]), "Film.fr.vtt")

    def test_dotted_sequel_or_other_cut_keeps_its_own_dialogue(self):
        for video, other, sidecar in (
                ("Alien.mkv", "Alien.3.mkv", "Alien.3.en.srt"),
                ("It.mkv", "It.Chapter.Two.mkv", "It.Chapter.Two.en.srt"),
                ("Film.mkv", "Film.Extended.MP4", "FILM.extended.eng.sdh.vtt")):
            with self.subTest(video=video):
                folder = [video, other, sidecar]
                self.assertIsNone(self.title.dialogue_file(video, folder))
                self.assertEqual(self.title.dialogue_file(other, folder), sidecar)
                own = video.rsplit(".", 1)[0] + ".fr.srt"
                self.assertEqual(self.title.dialogue_file(video, folder + [own]), own)

    def test_dialogue_matching_keeps_original_unicode_name_and_language_suffix(self):
        subs = "Le\u0301on.en.srt"
        self.assertEqual(self.title.dialogue_file("Léon.mkv", ["Léon.fr.srt", subs]), subs)
        self.assertEqual(self.title.dialogue_file("Straße.mkv", ["Straße.en.srt", "Straße.fr.srt"]),
                         "Straße.en.srt")
        self.assertIsNone(self.title.dialogue_file("Movie.mkv", ["Movie.Factrack_en.srt", "Movie.zxx_forced.srt"]))

    def test_only_full_dialogue_can_time_the_card(self):
        for suffix in ("en.songs", "lyrics", "en_karaoke", "trivia", "en-foreign", "English (Commentaries)",
                       "zxx-EN", "mis (English)", "en.Signs & Songs", "en (forced)"):
            with self.subTest(suffix=suffix):
                self.assertIsNone(self.title.dialogue_file("Film.mkv", ["Film." + suffix + ".srt"]))
        for name in ("Signs.en.srt", "Songs.en.vtt", "Film.en.Full (with Signs & Songs).srt"):
            self.assertEqual(self.title.dialogue_file(name.split(".")[0] + ".mkv", [name]), name)

    def test_broken_or_renamed_fact_track_does_not_mask_good_dialogue(self):
        line = "Someone took the last train home."
        track = {"notes": [dict(NOTE, start_ms=11000, anchor={"text": line, "cue_start_ms": 10000})]}
        good = "WEBVTT\n\n00:22.000 --> 00:24.000\n" + line + "\n"
        other = "1\n00:00:02,000 --> 00:00:03,000\n" + line + "\n"
        own = client.to_srt(track, position_top=True)
        combined = client.to_combined_srt(track, client.parse_srt(other))
        for bad in (None, "", "unfinished", "1\n00:00:05,000 --> 00:00:05,000\nText\n", own, combined):
            files = {"Film.en.srt": bad, "Film.en.full.sdh.vtt": good,
                     "Film.en.lyrics.srt": other, "Film.fr.srt": other}
            self.vfs.listdir.return_value = ([], list(files))
            with self.subTest(prefix=str(bad)[:25]), patch.object(
                    self.s, "read", side_effect=lambda path: files[Path(path).name]) as read, patch.object(
                        client, "_get_json", return_value=track) as request:
                self.player.load(0, "smb://share/Film.mkv", INFO, None, "medium", False, "http://local")
                self.assertEqual([n["start_ms"] for n in self.player.notes], [23000])
                self.assertEqual([c.args[0] for c in read.call_args_list],
                                 ["smb://share/Film.en.srt", "smb://share/Film.en.full.sdh.vtt"])
                self.assertEqual(request.call_count, 1)

    @staticmethod
    def shared_dialogue():
        lines = ["The last train leaves at midnight.", "The garden gate is painted blue.",
                 "Sam keeps two cats on the boat.", "Bring me the new telephone directory."]
        track = {"notes": [dict(NOTE, id=str(i), start_ms=i * 60000 + 1000,
                                anchor={"text": line, "cue_start_ms": i * 60000, "near": [
                                    {"text": "Another line in the same scene.", "cue_start_ms": i * 60000 + 3000}]})
                           for i, line in enumerate(lines, 1)]}

        def subtitles(count, delta):
            return "\n".join(f"{i}\n00:{i:02}:{delta:02},000 --> 00:{i:02}:{delta + 2:02},000\n{line}\n"
                             for i, line in enumerate(lines[:count], 1))
        return track, subtitles

    def test_shared_line_does_not_block_stronger_dialogue(self):
        track, subtitles = self.shared_dialogue()
        self.vfs.listdir.return_value = ([], ["Film.en.srt", "Film.en.sdh.srt", "Film.fr.srt"])
        for source in ("", "http://local"):
            for count in (1, 2):
                with self.subTest(source=source, count=count), patch.object(
                        self.s, "read", side_effect=[subtitles(count, 2), subtitles(4, 12)]) as read, patch.object(
                        client, "_get_json", return_value=track) as request:
                    self.player.load(0, "/films/Film.mkv", INFO, None, "medium", True, source)
                    self.assertEqual([n["start_ms"] for n in self.player.notes], [73000, 133000, 193000, 253000])
                    self.assertEqual(read.call_count, 2)
                    self.assertEqual(request.call_count, 1)

    def test_possible_shorter_cut_keeps_its_matches_unless_corroborated(self):
        track, subtitles = self.shared_dialogue()
        self.vfs.listdir.return_value = ([], ["Film.en.srt", "Film.en.sdh.srt", "Film.fr.srt"])
        with patch.object(self.s, "read", side_effect=[subtitles(2, 2), subtitles(1, 12),
                          "1\n00:00:02,000 --> 00:00:04,000\nSomething else.\n"]) as read, patch.object(
                client, "_get_json", return_value=track):
            self.player.load(0, "/films/Film.mkv", INFO, None, "medium", True, "")
            self.assertEqual([n["start_ms"] for n in self.player.notes], [63000, 123000])
            self.assertEqual(read.call_count, 3)

    def test_strong_first_match_keeps_cut_and_skips_other_files(self):
        track, subtitles = self.shared_dialogue()
        self.vfs.listdir.return_value = ([], ["Film.en.srt", "Film.en.sdh.srt"])
        with patch.object(self.s, "read", return_value=subtitles(3, 2)) as read, patch.object(
                client, "_get_json", return_value=track):
            self.player.load(0, "/films/Film.mkv", INFO, None, "medium", True, "")
            self.assertEqual([n["start_ms"] for n in self.player.notes], [63000, 123000, 183000])
            self.assertEqual(read.call_count, 1)

    def test_unrelated_subtitle_does_not_hide_a_verified_match(self):
        line = "Someone took the last train home."
        track = {"notes": [dict(NOTE, start_ms=11000, anchor={"text": line, "cue_start_ms": 10000})]}
        other = "1\n00:00:01,000 --> 00:00:05,000\nPresents a feature film.\n"
        good = "WEBVTT\n\n00:22.000 --> 00:24.000\n" + line + "\n"
        files = ["Film.en.srt", "Film.en.sdh.vtt", "Film.fr.srt"]
        self.vfs.listdir.return_value = ([], files)
        for server in ("", "http://local"):
            for skip in range(3):
                with self.subTest(server=server, skip=skip), patch.object(
                        self.s, "read", side_effect=[other] * skip + [good]) as read, patch.object(
                            client, "_get_json", return_value=track) as request:
                    self.player.load(0, "/films/Film.mkv", INFO, None, "medium", True, server)
                    self.assertEqual([n["start_ms"] for n in self.player.notes], [23000])
                    self.assertEqual([Path(c.args[0]).name for c in read.call_args_list], files[:skip + 1])
                    self.assertEqual(request.call_count, 1)
                    self.assertIn("with subtitle timing", self.kodi.log.call_args.args[0])

    def test_unrelated_subtitles_keep_runtime_and_stop_after_three_files(self):
        track = {"notes": [dict(NOTE, start_ms=431000, anchor={"text": "Someone took the last train home."})],
                 "reference": {"edition": "Extended", "runtime_ms": 1500000},
                 "editions": [{"edition": "Short", "runtime_ms": 1200000,
                               "map": [[300000, 1500000, -300000]]}]}
        self.vfs.listdir.return_value = ([], [f"Film.en.{i}.srt" for i in range(5)])
        other = "1\n00:00:12,000 --> 00:00:13,000\nUnrelated dialogue here.\n"
        with patch.object(self.s, "read", return_value=other) as read, patch.object(
                client, "_get_json", return_value=track) as request:
            self.player.load(0, "/films/Film.mkv", INFO, 1200000, "medium", True, "")
            self.assertEqual([n["start_ms"] for n in self.player.notes], [131000])
            self.assertEqual(read.call_count, 3)
            self.assertEqual(request.call_count, 1)
            self.assertNotIn("subtitle timing", self.kodi.log.call_args.args[0])

    def test_stop_while_waiting_for_track_prevents_further_sidecar_reads(self):
        self.vfs.listdir.return_value = ([], ["Film.en.srt", "Film.en.sdh.srt"])
        other = "1\n00:00:12,000 --> 00:00:13,000\nUnrelated dialogue here.\n"

        def reply(*args, **kwargs):
            self.player.onPlayBackStopped()
            return {"notes": [dict(NOTE, anchor={"text": "Someone took the last train home."})]}

        with patch.object(self.s, "read", return_value=other) as read, patch.object(
                client, "_get_json", side_effect=reply):
            self.player.load(0, "/films/Film.mkv", INFO, None, "medium", False, "http://local")
            read.assert_called_once_with("/films/Film.en.srt")
            self.assertEqual(self.player.notes, [])

    def test_corroborated_subtitle_timing_needs_no_more_reads(self):
        # Regular one-minute intervals also fit the next minute's dialogue.
        # Unevenly spaced cues give a single unambiguous shift.
        starts = [i * 60000 + i * i * 1000 for i in range(1, 13)]
        track = {"notes": [dict(NOTE, id=str(ms), start_ms=ms + 1000,
                                anchor={"text": "A line of dialogue.", "cue_start_ms": ms})
                           for ms in starts]}
        translated = "\n".join(f"{i}\n{client.fmt(ms + 4000)} --> {client.fmt(ms + 6000)}\nUn texte différent.\n"
                               for i, ms in enumerate(starts, 1))
        self.vfs.listdir.return_value = ([], ["Film.en.srt", "Film.fr.srt"])
        with patch.object(self.s, "read", return_value=translated) as read, patch.object(
                client, "_get_json", return_value=track):
            self.player.load(0, "/films/Film.mkv", INFO, None, "medium", True, "http://local")
            self.assertEqual([n["start_ms"] for n in self.player.notes], [ms + 5000 for ms in starts])
            read.assert_called_once_with("/films/Film.en.srt")
            self.assertIn("with subtitle timing", self.kodi.log.call_args.args[0])

    def test_ambiguous_subtitle_clock_yields_to_verifiable_dialogue(self):
        # Repeated one-minute gaps could be a shift of +4 or -56 seconds.
        minutes = range(1, 13)
        track = {"notes": [dict(NOTE, id=str(i), start_ms=i * 60000 + 1000,
                                anchor={"text": f"Train number {i} arrives.", "cue_start_ms": i * 60000})
                           for i in minutes]}
        unrelated = "\n".join(f"{i}\n00:{i:02}:04,000 --> 00:{i:02}:06,000\nUn texte différent.\n"
                              for i in minutes)
        good = "\n".join(f"{i}\n00:{i:02}:12,000 --> 00:{i:02}:14,000\nTrain number {i} arrives.\n"
                         for i in minutes)
        self.vfs.listdir.return_value = ([], ["Film.en.srt", "Film.en.sdh.srt"])
        with patch.object(self.s, "read", side_effect=[unrelated, good]) as read, patch.object(
                client, "_get_json", return_value=track) as request:
            self.player.load(0, "/films/Film.mkv", INFO, None, "medium", True, "http://local")
            self.assertEqual([n["start_ms"] for n in self.player.notes], [i * 60000 + 13000 for i in minutes])
            self.assertEqual(read.call_count, 2)
            self.assertEqual(request.call_count, 1)

    def test_stop_during_a_failed_subtitle_read_cancels_further_attempts(self):
        self.vfs.listdir.return_value = ([], ["Film.en.srt", "Film.en.sdh.srt", "Film.fr.srt"])

        def stop(path):
            self.player.onPlayBackStopped()
            return None

        with patch.object(self.s, "read", side_effect=stop) as read, patch.object(self.title, "facts") as fetch:
            self.player.load(0, "smb://share/Film.mkv", INFO, None, "medium", False, "http://local")
            read.assert_called_once_with("smb://share/Film.en.srt")
            fetch.assert_not_called()
            self.assertEqual(self.player.notes, [])

    def test_subtitle_retries_are_bounded_and_stop_at_first_dialogue(self):
        self.vfs.listdir.return_value = ([], [f"Film.en.{i}.srt" for i in range(50)])
        with patch.object(self.s, "read", return_value=None) as read:
            which, options = self.s.identify("/films/Film.mkv", INFO)
            self.assertEqual(which, MOVIE)
            self.assertIsNone(next(options, None))
            self.assertEqual(read.call_count, 3)
        with patch.object(self.s, "read", return_value="1\n00:00:01,000 --> 00:00:02,000\nHello\n") as read:
            self.assertTrue(next(self.s.identify("/films/Film.mkv", INFO)[1]))
            self.assertEqual(read.call_count, 1)

    def test_late_server_response_cannot_start_community_or_sync_after_stop(self):
        for result in (None, {}, OSError("offline"), IncompleteRead(b"{", 8), {"notes": [NOTE]}):
            def late(*args, **kwargs):
                self.player.onPlayBackStopped()
                if isinstance(result, Exception):
                    raise result
                return result

            self.vfs.listdir.return_value = ([], ["Film.en.srt"])
            with self.subTest(reply=type(result).__name__), patch.object(
                    self.s, "read", return_value="1\n00:00:12,000 --> 00:00:13,000\nHello\n"), patch.object(
                        client, "_get_json", side_effect=late) as fetch, patch.object(client, "sync") as sync:
                self.player.load(self.player.session, "/films/Film.mkv", INFO, None, "medium", False, "http://local")
                self.assertEqual(fetch.call_count, 1)
                self.assertTrue(fetch.call_args.args[0].startswith("http://local/"))
                sync.assert_not_called()
                self.assertEqual(self.player.notes, [])

    def test_no_more_share_requests_after_stop_during_metadata_read(self):
        for count in (1, 2, 3):
            calls = []

            def delayed(path):
                calls.append(path)
                if len(calls) == count:
                    self.player.onPlayBackEnded()

            with self.subTest(read=count), patch.object(self.s, "read", side_effect=delayed), patch.object(
                    self.title, "facts") as fetch:
                self.player.load(self.player.session, "smb://host/Show/Season 1/S01E01.mkv",
                                 ("episode", "", "", 1, 1), None, "medium", False, "")
                self.assertEqual(len(calls), count)
                fetch.assert_not_called()
        self.vfs.listdir.assert_not_called()

    def test_stop_during_successful_metadata_lookup_skips_directory_listing(self):
        def delayed(path):
            self.player.onPlayBackStopped()
            return "<movie><uniqueid type='imdb'>tt0133093</uniqueid></movie>"

        with patch.object(self.s, "read", side_effect=delayed), patch.object(self.title, "facts") as fetch:
            self.player.load(0, "/films/Film.mkv", ("movie", "", "", -1, -1), None, "medium", False, "")
            self.vfs.listdir.assert_not_called()
            fetch.assert_not_called()

    def test_unavailable_server_falls_back_to_community(self):
        for failure in (OSError("offline"), IncompleteRead(b"{", 17)):
            with self.subTest(failure=type(failure).__name__), patch.object(
                    client, "_get_json", side_effect=[failure, {"notes": [NOTE]}]) as get:
                notes, _ = self.title.facts(MOVIE, spoilers=True, server="http://localhost:8642")
                self.assertEqual(notes, [NOTE])
                self.assertIn("source=both", get.call_args_list[0].args[0])
                self.assertTrue(get.call_args_list[1].args[0].startswith(client.DIST))

    def test_playback_filters_server_spoilers_and_sends_the_actual_switch(self):
        safe = dict(NOTE, id="safe")
        spoiler = dict(NOTE, id="spoiler", spoiler=True)
        for allowed in (False, True):
            with self.subTest(allowed=allowed), patch.object(
                    client, "_get_json", return_value={"notes": [spoiler, safe]}) as get:
                notes, _ = self.title.facts(MOVIE, server="http://localhost:8642", spoilers=allowed)
                self.assertEqual(notes, [spoiler, safe] if allowed else [safe])
                self.assertIn("spoilers=" + str(allowed).lower(), get.call_args.args[0])
                self.assertEqual(get.call_count, 1)

    def test_server_timing_prefers_dialogue_then_falls_back_to_runtime(self):
        track = {"notes": [NOTE]}
        with patch.object(client, "_get_json", return_value=track), \
                patch.object(client, "sync", return_value=(track, {})) as align, \
                patch.object(client, "to_cut", return_value=(track, {})) as cut:
            self.title.facts(MOVIE, server="http://localhost:8642", duration_ms=60000)
            cut.assert_called_once_with(track, None, 60000)
            align.assert_not_called()
            self.title.facts(MOVIE, server="http://localhost:8642", duration_ms=60000,
                             subtitles="1\n00:00:01,000 --> 00:00:02,000\nOne line\n")
            self.assertEqual(align.call_count, 1)
            self.assertEqual(cut.call_count, 1)

    def test_unmatched_subtitles_keep_the_runtime_cut_for_each_source(self):
        track = {"notes": [dict(NOTE, id="removed", start_ms=60000),
                           dict(NOTE, id="kept", start_ms=431000)],
                 "reference": {"edition": "Extended", "runtime_ms": 1500000},
                 "editions": [{"edition": "Short", "runtime_ms": 1200000,
                               "map": [[300000, 1500000, -300000]]}]}
        for server in ("", "http://localhost:8642"):
            for subs in (None, "1\n00:00:01,000 --> 00:00:02,000\nUnrelated dialogue here.\n"):
                with self.subTest(server=server, subtitles=bool(subs)), patch.object(
                        client, "_get_json", return_value=track):
                    notes, _ = self.title.facts(MOVIE, server=server, duration_ms=1200000, subtitles=subs)
                    self.assertEqual([(n["id"], n["start_ms"]) for n in notes], [("kept", 131000)])

    def test_matched_dialogue_wins_over_runtime_cut(self):
        line = "Someone took the last train home."
        note = dict(NOTE, start_ms=431000, anchor={"text": line, "cue_start_ms": 430000})
        track = {"notes": [note], "reference": {"edition": "Extended", "runtime_ms": 1500000},
                 "editions": [{"edition": "Short", "runtime_ms": 1200000,
                               "map": [[300000, 1500000, -300000]]}]}
        subtitles = "1\n00:07:15,000 --> 00:07:17,000\n" + line + "\n"
        for server in ("", "http://localhost:8642"):
            with self.subTest(server=server), patch.object(client, "_get_json", return_value=track):
                notes, _ = self.title.facts(MOVIE, server=server, duration_ms=1200000, subtitles=subtitles)
                self.assertEqual([n["start_ms"] for n in notes], [436000])

    def test_one_note_nearby_line_works_without_a_primary_anchor(self):
        line = "Someone took the last train home."
        note = dict(NOTE, start_ms=11000, anchor={"text": "", "near": [
            {"text": line, "cue_start_ms": 10000}]})
        with patch.object(client, "_get_json", return_value={"notes": [note]}):
            notes, _ = self.title.facts(MOVIE, subtitles="1\n00:00:12,000 --> 00:00:13,000\n" + line + "\n")
        self.assertEqual([n["start_ms"] for n in notes], [13000])

    def test_bare_host_and_port_and_invalid_settings(self):
        self.assertEqual(self.title.server_address(" localhost:8642/ "), "http://localhost:8642")
        self.assertEqual(self.title.server_address("https://host.test/facts/"), "https://host.test/facts")
        for value in ("http://host:bad", "http://", "http://user:pass@host", "server with spaces", "ftp://x"):
            with self.assertRaises(ValueError):
                self.title.server_address(value)

    def test_sort_filter_and_time_by_external_vtt(self):
        raw = [dict(NOTE, id="b", start_ms=2100), {}, None, NOTE, dict(NOTE, text=" ")]
        with patch.object(client, "fetch_track", return_value={"notes": raw}) as fetch:
            notes, fitted = self.title.facts(MOVIE, subtitles="WEBVTT\n\n00:01.000 --> 00:03.000\nHello\n")
        self.assertEqual([n["id"] for n in notes], ["a", "b"])
        self.assertFalse(fitted)  # Parsed text alone is not evidence of a timing match.
        self.assertFalse(fetch.call_args.kwargs["spoilers"])
        self.assertIsNone(fetch.call_args.kwargs["duration_ms"])
        self.assertEqual(fetch.call_args.kwargs["source"], "community")

    def test_restart_same_path_ignores_old_result(self):
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        def query(*args, **kwargs):
            if not started.is_set():
                started.set()
                release.wait(3)
                return [NOTE], False
            return [dict(NOTE, id="new")], False
        p = self.player
        original = p.load
        def load(*args):
            original(*args)
            if args[0] == 2:
                finished.set()
        p.load = load
        with patch.object(self.title, "facts", side_effect=query):
            threads = []
            factory = threading.Thread
            def launch(**kw):
                threads.append(factory(**kw))
                return threads[-1]
            with patch.object(self.s.threading, "Thread", side_effect=launch):
                try:
                    p.onAVStarted()
                    self.assertTrue(started.wait(2))
                    p.onAVStarted()
                    self.assertTrue(finished.wait(2))
                finally:
                    release.set()
                    for thread in threads:
                        thread.join(3)
        self.assertEqual([n["id"] for n in p.notes], ["new"])
        self.assertEqual(p.workers, 0)

    def test_rapid_changes_only_load_newest_waiting_session(self):
        p = self.player
        with patch.object(self.s.threading, "Thread") as worker, patch.object(
                self.title, "facts", return_value=([NOTE], False)) as fetch:
            for i in range(50):
                p.onAVStarted()
            self.assertEqual(worker.call_count, 2)
            self.assertEqual(p.pending[0], 50)
            p.work()
            p.work()
            fetch.assert_called_once()
        self.assertEqual(p.notes, [NOTE])

    def test_end_error_or_disable_discards_pending_io(self):
        p = self.player
        for stop in (p.onPlayBackEnded, p.onPlayBackStopped, p.onPlayBackError):
            p.notes = [NOTE]
            with patch.object(self.s.threading, "Thread"):
                p.onAVStarted()
                stop()
                self.assertIsNone(p.pending)
                self.assertFalse(p.notes)
                p.work()
        self.settings.getSetting.side_effect = lambda k: "false" if k == "enabled" else ""
        p.notes = [NOTE]
        p.onAVStarted()
        self.assertFalse(p.notes)
        self.assertEqual(p.workers, 0)

    def test_pause_seek_menu_resume_and_duplicate_subtitles(self):
        p, card = self.player, Mock()
        p.notes = [NOTE]
        self.s.update(p, card)
        card.show.assert_called_once_with(0, NOTE)
        self.kodi.getCondVisibility.return_value = True
        self.s.update(p, card)
        self.kodi.getCondVisibility.return_value = False
        for track in ({"language": "zxx"}, {"name": "Factrack · English"}):
            self.kodi.executeJSONRPC.return_value = json.dumps(
                {"result": {"subtitleenabled": True, "currentsubtitle": track}})
            self.s.update(p, card)
        self.kodi.executeJSONRPC.return_value = '{"result":{"subtitleenabled":false}}'
        self.ui.getCurrentWindowId.return_value = 10000
        self.s.update(p, card)
        self.ui.getCurrentWindowId.return_value = 12005
        p.getTime = lambda: 4.
        self.s.update(p, card)
        self.assertEqual(card.hide.call_count, 5)
        self.assertEqual(card.show.call_count, 1)
        p.getTime = lambda: 2.
        self.s.update(p, card)
        self.assertEqual(card.show.call_count, 2)

    def test_playback_controls_and_trick_play_hide_the_card_until_normal_play_resumes(self):
        p, card = self.player, Mock()
        p.notes = [NOTE]
        for condition in ("Player.Paused", "Player.Seeking", "Player.Forwarding", "Player.Rewinding",
                          "Window.IsActive(videoosd)", "System.HasActiveModalDialog"):
            with self.subTest(condition=condition):
                self.kodi.getCondVisibility.side_effect = lambda query: condition in query.split(" | ")
                self.s.update(p, card)
                self.assertEqual(card.method_calls[-1][0], "hide")
                self.kodi.getCondVisibility.side_effect = None
                self.s.update(p, card)
                self.assertEqual(card.method_calls[-1][0], "show")
        p.getTime = lambda: 7
        self.s.update(p, card)
        self.assertEqual(card.method_calls[-1][0], "hide")

    def test_two_titles_can_share_a_note_id(self):
        card = self.s.Card()
        window = self.ui.Window.return_value
        window.getWidth.return_value, window.getHeight.return_value = 1280, 720
        card.show(1, NOTE)
        card.show(1, NOTE)
        card.show(2, dict(NOTE, text="Different movie"))
        self.assertEqual(window.addControls.call_count, 2)
        self.assertEqual(window.removeControls.call_count, 1)
        self.ui.ControlTextBox.return_value.setText.assert_called_with("Different movie")

    def test_new_settings_handle_takes_effect_without_restarting_kodi(self):
        window = self.ui.Window.return_value
        window.getWidth.return_value, window.getHeight.return_value = 1920, 1080
        card = self.s.Card()
        card.show(1, NOTE)
        self.assertLess(self.ui.ControlImage.call_args.args[1], 180)
        changed = Mock()
        changed.getSetting.return_value = "bottom"
        self.s.xbmcaddon.Addon = lambda: changed
        card.show(2, NOTE)
        self.assertGreater(self.ui.ControlImage.call_args.args[1], 540)

    def test_broken_skin_cleans_up_controls(self):
        card = self.s.Card()
        window = self.ui.Window.return_value
        window.getWidth.return_value, window.getHeight.return_value = 1920, 1080
        self.ui.ControlTextBox.return_value.setText.side_effect = RuntimeError()
        card.show(1, NOTE)
        window.removeControls.assert_called_once()
        self.assertFalse(card.controls)

    def test_plain_wording_and_wrapping(self):
        note = dict(NOTE, text="Hello [B]there[/B]\nworld", sources=[{"name": "The Credits"}])
        self.assertNotIn("[B]", self.title.words(note, "Unchecked"))
        self.assertEqual(self.title.credit(note), "The Credits")
        self.assertEqual(self.title.credit({"sources": 3}), "")
        raw = {"text": "Test " * 200, "reviewed": False, "origin": "unknown"}
        self.assertIn("Unchecked", self.title.card_lines(self.title.words(raw, "Unchecked"))[0])
        for text in ("word " * 250, "大" * 400, "a" * 1024):
            lines = self.title.card_lines(text)
            self.assertLessEqual(len(lines), 7)
            self.assertTrue(lines[-1].endswith("…"))
            self.assertTrue(all(client.columns(line) <= 51 for line in lines))


if __name__ == "__main__":
    unittest.main()
