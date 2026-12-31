"""Use the add-on's real catalog and navigation code, without installing Kodi."""
import importlib.util
import sys
import threading
import types
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import Mock, patch

from factrack import client

ROOT = Path(__file__).resolve().parents[1] / "integrations/kodi/service.factrack"
MOVIE = {"path": "movies/tt0133093", "title": "The Café", "notes": 12}
EP = {"path": "tv/tt0903747/s01e02", "title": "A Show: The Second Day", "notes": 4}
NOTE = {"id": "n", "start_ms": 123000, "duration_ms": 5000, "text": "The set was built in May.", "origin": "human"}


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class BrowserTests(unittest.TestCase):
    def setUp(self):
        self.gui, self.kodi, self.settings = Mock(), Mock(), Mock()
        self.gui.WindowXML = object
        self.preferences = {"level": "medium", "server": "", "enabled": "true"}
        self.settings.getSetting.side_effect = lambda key: self.preferences.get(key, "")
        lib = types.ModuleType("resources.lib")
        lib.factrack_client = client
        with patch.dict(sys.modules, {"resources": types.ModuleType("resources"), "resources.lib": lib,
                                     "xbmc": self.kodi, "xbmcgui": self.gui,
                                     "xbmcaddon": types.SimpleNamespace(Addon=lambda: self.settings)}):
            lib.title = module("resources.lib.title", "resources/lib/title.py")
            lib.catalog = self.c = module("resources.lib.catalog", "resources/lib/catalog.py")
            self.app = module("kodi_default", "default.py")
        self.window = self.app.Browser()
        for name in ("getControl", "setFocusId", "close"):
            setattr(self.window, name, Mock())
        self.window.onInit()
        self.episode, self.movie = self.c.parse({"titles": [MOVIE, EP]})

    def choose(self, label):
        names = [row.name for row in self.window.pages[-1][2]]
        self.assertIn(label, names)
        self.window.menu.getSelectedPosition.return_value = names.index(label)
        self.window.onClick(90)

    def back(self):
        self.window.onAction(types.SimpleNamespace(getId=lambda: 92))

    def test_installed_addon_exposes_both_entry_points_and_skin(self):
        manifest = ET.parse(ROOT / "addon.xml")
        script = manifest.find("extension[@point='xbmc.python.script']")
        self.assertIn("video", script.findtext("provides").split())
        self.assertEqual(script.get("library"), "default.py")
        self.assertEqual(manifest.find("extension[@point='xbmc.service']").get("library"), "service.py")
        skin = ROOT / "resources/skins/Default"
        controls = ET.parse(skin / "1080i/Factrack.xml")
        self.assertEqual(controls.findtext("defaultcontrol"), "0")
        self.assertTrue({"90", "101", "102", "103", "104"} <= {c.get("id") for c in controls.iter("control")})
        for texture in controls.iter("texture"):
            self.assertTrue((skin / "media" / texture.text).exists() or texture.text.startswith("special://"))

    def test_invalid_rows_never_become_paths(self):
        rows = [None, {}, dict(MOVIE, notes=True), dict(MOVIE, notes=0), dict(MOVIE, title=None)]
        rows += [dict(MOVIE, path=p) for p in ["../movie", "tv/tt0100020/s01", "movies/../file",
                                              "movies/tt1234567?query", "movies/tt1234567#fragment", "http://host"]]
        self.assertEqual(self.c.parse({"titles": rows + [MOVIE, MOVIE]}), [self.movie])
        with self.assertRaises(ValueError):
            self.c.parse({"titles": rows})

    def test_catalog_formats_and_unambiguous_search(self):
        server = self.c.parse({"tracks": [dict(EP, id=EP["path"])]}, True)
        self.assertEqual(server, [self.episode])
        self.assertEqual(self.c.search(server, "S01E02"), server)
        self.assertEqual(self.c.search(server, "second day"), server)
        self.assertEqual(self.c.search(server, "tt0903747"), server)
        self.assertEqual(self.c.search([self.movie], "CAFE"), [self.movie])
        self.assertEqual(self.c.search([self.movie], "   "), [])
        self.assertEqual(self.c.search([self.movie], "xyz"), [])

    def test_series_id_separates_names_and_orders_specials(self):
        titles = [EP, dict(EP, path="tv/tt0903747/s00e01"), dict(EP, path="tv/tt0903747/s01e100"),
                  dict(EP, path="tv/tt1234567/s01e03")]
        shows = self.c.shows(self.c.parse({"titles": titles}))
        self.assertEqual(len(shows), 2)
        self.assertEqual([x.code for x in shows[0][1]], ["S00E01", "S01E02", "S01E100"])

    def test_episode_text_is_not_part_of_show_name_when_chapter_numbers_share_prefix(self):
        entries = self.c.parse({"titles": [
            dict(EP, path="tv/tt8111088/s01e01", title="The Mandalorian: Chapter 1: The Mandalorian"),
            dict(EP, path="tv/tt8111088/s02e04", title="The Mandalorian: Chapter 12 – The Siege")]})
        for prefix in ("", "Series: "):
            items = [e._replace(name=prefix + e.name) for e in entries]
            self.assertEqual(self.c.shows(items)[0][0], prefix + "The Mandalorian")

    def test_local_movie_and_episode_must_match_actual_kodi_rows(self):
        rpc = Mock(side_effect=[
            {"movies": [{"movieid": 7, "label": "Wrong copy", "imdbnumber": "tt0000001"},
                        {"movieid": 9, "uniqueid": {"imdb": "tt0133093"}, "label": "Correct"}]},
            {"tvshows": [{"tvshowid": 8, "imdbnumber": "tt0903747"}]},
            {"episodes": [{"episodeid": 21, "tvshowid": 8, "season": 1, "episode": 1},
                          {"episodeid": 22, "tvshowid": 8, "season": 1, "episode": 2, "label": "Day"},
                          {"episodeid": 23, "tvshowid": 9, "season": 1, "episode": 2}]}])
        result = self.c.library([self.movie, self.episode], rpc)
        self.assertEqual(result, {MOVIE["path"]: [({"movieid": 9}, "Correct")],
                                  EP["path"]: [({"episodeid": 22}, "Day")]})
        self.assertEqual(rpc.call_args.kwargs["tvshowid"], 8)

    def test_server_provider_ids_do_not_cross_match_or_override_imdb(self):
        ids = ["movies/tmdb-4242", "tv/tmdb-4242/s01e04", "tv/tvdb-4242/s01e04", "movies/tt0133093"]
        entries = self.c.parse({"tracks": [dict(MOVIE, id=k) for k in ids]}, True)
        library = {
            "movies": [{"movieid": 4, "uniqueid": {"tmdb": "4242"}},
                       {"movieid": 5, "uniqueid": {"tmdb": "4242"}, "imdbnumber": "tt0133093"},
                       {"movieid": 6, "uniqueid": {"tvdb": "4242"}}, {"movieid": 7, "imdbnumber": "4242"}],
            "tvshows": [{"tvshowid": 1, "uniqueid": {"tmdb": 4242}}, {"tvshowid": 2, "uniqueid": {"tvdb": "4242"}}],
            "episodes": [{"episodeid": 100 + n, "tvshowid": n, "season": 1, "episode": 4} for n in (1, 2, 3)]}

        def rpc(name, **params):
            key = name.split(".Get")[1].lower()
            return {key: library[key]}

        matched = self.c.library(entries, rpc)
        self.assertEqual({k: [item for item, _ in rows] for k, rows in matched.items()}, {
            ids[0]: [{"movieid": 4}], ids[1]: [{"episodeid": 101}], ids[2]: [{"episodeid": 102}],
            ids[3]: [{"movieid": 5}]})

    def test_matching_tips_give_the_catalog_id_and_exact_episode(self):
        self.window.local = {}
        for entry in (self.movie, self.episode, self.episode._replace(provider_id="tvdb-12345")):
            with self.subTest(key=entry.provider_id):
                self.window.details(entry)
                self.choose("How to watch")
                text = self.gui.Dialog().textviewer.call_args.args[1]
                self.assertIn(entry.provider_id, text)
                if entry.code:
                    self.assertIn(entry.code, text)
                self.back()

    def test_show_without_this_episode_is_not_playable(self):
        rpc = Mock(side_effect=[{"tvshows": [{"tvshowid": 12, "imdbnumber": "tt0903747"}]}, {}])
        self.assertEqual(self.c.library([self.episode], rpc), {})

    def test_same_named_movies_open_the_correct_year_without_catalog_guessing(self):
        movies = [dict(MOVIE, path="movies/" + imdb, title="Scrooge", notes=1)
                  for imdb in ("tt0044008", "tt0066344")]
        self.window.entries = self.c.parse({"titles": movies})
        self.choose("Movies")
        rows = self.window.pages[-1][2]
        self.assertEqual([row.name for row in rows], ["Scrooge · tt0044008", "Scrooge · tt0066344"])
        self.back()
        self.kodi.Player().isPlaying.return_value = False
        self.app.rpc = Mock(side_effect=[{"movies": [
            {"movieid": 5, "imdbnumber": "tt0066344", "label": "Scrooge", "year": 1970},
            {"movieid": 9, "imdbnumber": "tt0044008", "label": "Scrooge", "year": 1951}]}, "OK"])
        self.choose("My Kodi library")
        self.assertEqual([row.name for row in self.window.pages[-1][2]], ["Scrooge (1951)", "Scrooge (1970)"])
        self.choose("Scrooge (1951)")
        self.choose("Play in Kodi")
        self.app.rpc.assert_called_with("Player.Open", item={"movieid": 9})

    def test_duplicate_years_still_show_distinct_movie_ids(self):
        rows = [dict(MOVIE, path="movies/" + imdb, title="Scrooge", notes=1)
                for imdb in ("tt0044008", "tt0066344")]
        self.window.entries = self.c.parse({"titles": rows})
        self.window.local = {entry.key: [({"movieid": i}, "Scrooge (1951)")]
                             for i, entry in enumerate(self.window.entries, start=1)}
        self.choose("My Kodi library")
        names = [row.name for row in self.window.pages[-1][2]]
        self.assertEqual(len(set(names)), 2)
        self.assertTrue(all("tt" in name for name in names))

    def test_only_open_selected_copy_and_protect_active_video(self):
        self.app.rpc = Mock(return_value="OK")
        copies = [({"movieid": 71}, "Copy A"), ({"movieid": 72}, "Copy B")]
        self.gui.Dialog().select.side_effect = [-1, 0, 1]
        self.kodi.Player().isPlaying.return_value = True
        self.gui.Dialog().yesno.side_effect = [False, True]
        self.assertFalse(self.app.launch(copies))
        self.assertFalse(self.app.launch(copies))
        self.app.rpc.assert_not_called()
        self.assertTrue(self.app.launch(copies))
        self.app.rpc.assert_called_once_with("Player.Open", item={"movieid": 72})

    def test_server_selection_stays_on_server_and_hides_spoilers(self):
        base = "http://localhost:8642"
        notes = [dict(NOTE, spoiler=True), None, dict(NOTE, start_ms=-1), NOTE]
        with patch.object(client, "_get_json", return_value={"notes": notes}) as fetch:
            self.assertEqual(self.c.timeline(self.episode, base, "light", False), [NOTE])
            url = fetch.call_args.args[0]
            self.assertTrue(url.startswith(base + "/api/v1/tracks/" + EP["path"] + "?"))
            self.assertIn("source=both", url)
            self.assertIn("spoilers=false", url)
            self.assertIn("level=light", url)
            fetch.side_effect = OSError("offline")
            with self.assertRaises(OSError):
                self.c.timeline(self.episode, base, "light", False)
            self.assertEqual(fetch.call_count, 2)

    def test_timeline_uses_the_category_and_keeps_the_full_note(self):
        words = "A long scene description. " * 14
        self.window.show_notes("One", [dict(NOTE, text=words, category="production")])
        row = self.window.pages[-1][2][0]
        self.assertEqual(row.name, "Behind the scenes")
        self.assertTrue(row.detail.endswith("…"))
        self.assertEqual(row.data, words.strip())
        self.assertIsNone(self.c.category({"category": ["invalid"]}))

    def test_browser_titles_and_sources_cannot_add_formatting(self):
        entry = self.c.parse({"titles": [dict(MOVIE, title="[B]Hello[/B]")]})[0]
        self.assertNotIn("[", entry.name)
        self.window.show_notes("One", [dict(NOTE, sources=[{"name": "[B]Studio"}])])
        self.assertNotIn("[", self.window.pages[-1][2][0].foot)
        self.assertEqual(self.c.clock(3723000), "1:02:03")

    def test_read_in_full_keeps_all_sources_but_the_card_stays_short(self):
        long_name = "Studio archive and oral history of the original production"
        link = "https://example.org/archive?story=2&volume=1"
        sources = [None, {"name": long_name, "url": link}, {"name": "[B]Interview[/B]"},
                   {"url": "https://example.org/other"}, {"name": 42}, {"url": "file:///path"}]
        self.window.show_notes("One", [dict(NOTE, sources=sources, origin="ai")])
        row = self.window.pages[-1][2][0]
        self.assertTrue(row.foot.endswith("…"))
        self.choose(row.name)
        full = self.gui.Dialog().textviewer.call_args.args[1]
        for part in (NOTE["text"], long_name, link, "Interview", "https://example.org/other", client.UNCHECKED_WARNING):
            self.assertIn(part, full)
        self.assertNotIn("[B]", full)
        self.assertNotIn("file:", full)

    def test_reader_does_not_repeat_one_reference_for_multiple_quotes(self):
        ref = {"name": "Film archive", "url": "https://example.org/one"}
        other = dict(ref, url="https://example.org/two")
        self.window.show_notes("One", [dict(NOTE, sources=[dict(ref, quote="A"), other, dict(ref, quote="B")])])
        row = self.window.pages[-1][2][0]
        self.assertEqual(row.data.count("Film archive"), 2)
        self.assertEqual(row.data.count(ref["url"]), 1)
        self.assertLess(row.data.index(ref["url"]), row.data.index(other["url"]))

    def test_kodi_reader_wraps_long_addresses_without_losing_characters(self):
        first = "https://example.org/articles/" + "filming-" * 9 + "on-set?time=12&edition=1"
        second = "https://example.org/" + "a" * 35 + "%20" + "b" * 120
        for url in (first, second):
            with self.subTest(url=url):
                self.window.show_notes("One", [dict(NOTE, sources=[{"name": "Archive", "url": url}])])
                self.choose("Fact 1")
                text = self.gui.Dialog().textviewer.call_args.args[1]
                lines = text.split("Archive\n", 1)[1].splitlines()
                self.assertEqual("".join(lines), url)
                self.assertLessEqual(max(map(len, lines)), 56)
                if "%20" in url:
                    self.assertIn("%20", text)
                self.back()

    def test_focus_returns_after_rows_bind_even_if_old_view_had_focus(self):
        self.kodi.getCondVisibility.return_value = True
        self.kodi.getInfoLabel.side_effect = ["0", "3", "0", "7"]
        self.window.setFocusId.reset_mock()
        self.choose("Try a card")
        self.back()
        self.assertEqual(self.window.setFocusId.call_count, 2)
        self.window.setFocusId.assert_called_with(90)

    def test_home_and_preview_work_offline_and_restore_focus(self):
        with patch.object(client, "_get_json") as fetch:
            self.choose("Try a card")
            self.choose("Skip ahead")
            self.gui.Dialog().textviewer.assert_called_once()
            self.back()
            self.window.menu.selectItem.assert_called_with(5)
            self.back()
            self.window.close.assert_called_once()
            fetch.assert_not_called()

    def test_offline_retry_and_back_use_the_same_catalog(self):
        self.app.rpc = Mock(return_value={})
        with patch.object(client, "_get_json", side_effect=[OSError("offline"), {"titles": [MOVIE, EP]}]) as fetch:
            self.choose("Movies")
            self.gui.Dialog().ok.assert_called_once()
            self.assertEqual(len(self.window.pages), 1)
            self.choose("Movies")
            self.choose("The Café")
            self.assertEqual(self.window.pages[-1][2][0].action, "timeline")
            self.back()
            self.back()
            self.choose("TV shows")
            self.choose("A Show")
            self.choose("Season 1")
            self.assertEqual(self.window.pages[-1][2][0].badge, "S01E02")
            self.assertEqual(fetch.call_count, 2)

    def test_change_source_preserves_playback_preferences(self):
        self.preferences["server"] = "localhost:8642"
        self.window.home()
        with patch.object(client, "_get_json", return_value={"titles": [EP]}) as fetch:
            self.choose("Fact sources")
            self.choose("Community")
            fetch.assert_called_once_with(client.DIST + "/index.json", timeout=8)
            self.assertEqual(self.window.source, "Community")
            self.settings.setSetting.assert_not_called()
            self.choose("Settings")
            self.settings.openSettings.assert_called_once()

    def test_cancel_search_never_opens_a_connection(self):
        self.gui.Dialog().input.return_value = " "
        with patch.object(client, "_get_json") as fetch:
            self.choose("Search")
            fetch.assert_not_called()
            self.assertEqual(len(self.window.pages), 1)

    def test_search_series_plus_episode_and_short_codes_are_exact(self):
        entries = self.c.parse({"titles": [EP, MOVIE, dict(EP, path="tv/tt0903747/s01e20"),
                                            dict(EP, path="tv/tt0903747/s02e02")]})
        for query in ("A Show S01E02", "a show s1e2", "A Show 1x02", "S1 E2", "tt0903747 s01e02"):
            with self.subTest(query=query):
                self.assertEqual(self.c.search(entries, query), [self.episode])
        self.assertEqual(self.c.search(entries, "The Café s01e02"), [])
        self.assertEqual(self.c.search(entries, "S01E2"), [self.episode])
        self.assertEqual(self.c.search(entries, "second day"), [e for e in entries if e.code])

    def test_search_splits_specials_from_the_first_season(self):
        special = self.episode._replace(key="tv/tt0903747/s00e02", season=0)
        self.assertEqual(self.c.search([special, self.episode], "A show S0E2"), [special])

    def test_broken_kodi_rows_leave_the_rest_playable(self):
        rpc = Mock(side_effect=[
            {"movies": [None, {"uniqueid": "bad", "imdbnumber": "tt0133093", "movieid": 44}]},
            {"tvshows": [1, {"tvshowid": 2, "uniqueid": {"imdb": "tt0903747"}}]},
            {"episodes": [None, {"tvshowid": 2, "season": True, "episode": 2, "episodeid": 9},
                          {"tvshowid": [], "season": 1, "episode": 2, "episodeid": 17},
                          {"tvshowid": 2, "season": 1, "episode": 2, "episodeid": 18}]}])
        matches = self.c.library([self.movie, self.episode], rpc)
        self.assertEqual([item for item, _ in matches[self.movie.key]], [{"movieid": 44}])
        self.assertEqual([item for item, _ in matches[self.episode.key]], [{"episodeid": 18}])

    def test_failed_source_change_names_target_and_keeps_old_catalog(self):
        self.preferences["server"] = "localhost:8642"
        for was_public, target in ((False, "Community"), (True, "My server")):
            with self.subTest(target=target):
                self.window.home(community=was_public)
                self.window.entries = [self.movie]
                self.window.local = {"example": []}
                previous = self.window.source
                with patch.object(client, "_get_json", side_effect=OSError("private-address")):
                    self.choose("Fact sources")
                    self.choose(target)
                heading, message = self.gui.Dialog().ok.call_args.args
                self.assertIn(target, heading)
                self.assertNotIn("private-address", heading + message)
                self.assertEqual(self.window.source, previous)
                self.assertEqual(self.window.entries, [self.movie])
                self.assertEqual(self.window.local, {"example": []})
                self.back()
                self.choose("Movies")
                self.assertEqual(self.window.pages[-1][2][0].data, self.movie)

    def test_catalog_total_stays_on_home_and_never_covers_settings(self):
        heading = Mock()
        menu = self.window.menu
        other = Mock()
        self.window.getControl.side_effect = lambda n: {103: heading, 90: menu}.get(n, other)
        self.preferences["server"] = "localhost:8642"
        self.window.home()
        heading.setLabel.assert_called_with("DISCOVER")
        for choice, entries, expected in (("Community", [self.movie], "1 TITLE IN CATALOG"),
                                          ("My server", [self.movie, self.episode], "2 TITLES IN CATALOG"),
                                          ("Refresh catalog", [], "0 TITLES IN CATALOG")):
            self.choose("Fact sources")
            with patch.object(self.c, "load", return_value=entries):
                self.choose(choice)
            heading.setLabel.assert_called_with(expected)
            self.choose("Try a card")
            heading.setLabel.assert_called_with("SAMPLE TIMELINE")
            self.back()
            heading.setLabel.assert_called_with(expected)
        self.choose("Settings")
        heading.setLabel.assert_called_with("DISCOVER")
        self.gui.Dialog().notification.assert_not_called()

    def test_successful_refresh_replaces_cache_and_invalidates_matches(self):
        self.window.entries, self.window.local = [self.movie], {"old": []}
        self.choose("Fact sources")
        with patch.object(client, "_get_json", return_value={"titles": [EP]}):
            self.choose("Refresh catalog")
        self.assertEqual(self.window.entries, [self.episode])
        self.assertIsNone(self.window.local)
        self.assertEqual(len(self.window.pages), 1)

    def test_exit_ignores_queued_back_and_selection(self):
        self.back()
        self.back()
        self.window.menu.getSelectedPosition.return_value = 0
        self.window.onClick(90)
        self.window.close.assert_called_once()
        self.app.xbmc.log.assert_not_called()

    def test_queued_select_does_not_launch_a_copy_twice(self):
        self.window.local = {self.movie.key: [({"movieid": 4}, "Only copy")]}
        self.window.details(self.movie)
        self.app.rpc = Mock(return_value="OK")
        self.kodi.Player().isPlaying.return_value = False
        self.choose("Play in Kodi")
        self.window.onClick(90)
        self.back()
        self.app.rpc.assert_called_once_with("Player.Open", item={"movieid": 4})
        self.window.close.assert_called_once()

    def test_cancel_slow_load_then_switch_without_waiting_for_its_result(self):
        self.preferences["server"] = "localhost:8642"
        self.window.home()
        self.choose("Fact sources")
        release = threading.Event()
        finished = threading.Event()

        def load(address):
            if address:
                release.wait(4)
                finished.set()
                return [self.movie]
            return [self.episode]

        self.gui.DialogProgress().iscanceled.return_value = True
        with patch.object(self.c, "load", side_effect=load):
            try:
                self.choose("My server")
                self.gui.DialogProgress().close.assert_called_once()
                self.assertIsNone(self.window.entries)
                self.choose("Community")
                self.assertEqual(self.window.source, "Community")
                self.assertEqual(self.window.entries, [self.episode])
            finally:
                release.set()
                self.assertTrue(finished.wait(2))
        self.assertEqual(self.window.entries, [self.episode])

    def test_bad_library_read_keeps_the_timeline_available(self):
        self.app.rpc = Mock(side_effect=RuntimeError("unavailable"))
        self.window.entries = [self.movie]
        self.choose("My Kodi library")
        self.assertIn("Kodi library", self.gui.Dialog().ok.call_args.args[0])
        self.choose("Movies")
        self.choose(self.movie.name)
        rows = self.window.pages[-1][2]
        self.assertEqual(rows[0].action, "timeline")
        self.assertIn("unavailable", rows[1].name.lower())
