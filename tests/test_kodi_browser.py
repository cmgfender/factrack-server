"""Use the add-on's real catalog and navigation code, without installing Kodi."""
import importlib.util
import sys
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
        self.assertEqual(controls.findtext("defaultcontrol"), "90")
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

    def test_show_without_this_episode_is_not_playable(self):
        rpc = Mock(side_effect=[{"tvshows": [{"tvshowid": 12, "imdbnumber": "tt0903747"}]}, {}])
        self.assertEqual(self.c.library([self.episode], rpc), {})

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
