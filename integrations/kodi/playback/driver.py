"""Runs inside Kodi in the disposable playback test profile."""
import json
import os
import traceback
from pathlib import Path
from urllib.parse import quote

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

HOME = Path(os.environ["HOME"])
monitor = xbmc.Monitor()


def wait_for(predicate, description, seconds=12):
    for _ in range(seconds * 5):
        if predicate():
            return
        if monitor.waitForAbort(0.2):
            raise RuntimeError("Kodi exited")
    raise AssertionError(description)


def step(name):
    (HOME / "stage").write_text(name)
    wait_for(lambda: (HOME / ("seen-" + name)).exists(), "capture " + name)


def press(key):
    xbmc.executebuiltin("Action(" + key + ")")
    monitor.waitForAbort(.6)


def browser():
    origin = xbmcgui.getCurrentWindowId()
    xbmc.executebuiltin("RunAddon(service.factrack)")
    wait_for(lambda: xbmcgui.getCurrentWindowId() != origin, "open the installed Factrack add-on")
    monitor.waitForAbort(1)
    idle = xbmcgui.getCurrentWindowDialogId()
    step("home")
    press("Down")
    press("Select")
    wait_for(lambda: xbmcgui.getCurrentWindowDialogId() not in (0, 9999, idle), "server outage message")
    step("outage")
    press("Select")
    wait_for(lambda: xbmcgui.getCurrentWindowDialogId() in (0, 9999, idle), "close server outage message")
    press("Select")
    wait_for(lambda: xbmc.getInfoLabel("Container(90).NumItems").replace(",", "") == "1003", "load 1,003 movies after retry")
    step("movies")
    press("Select")
    step("details")
    press("Select")
    step("timeline")
    press("Down")
    step("nextfact")
    press("Back")
    press("Back")
    press("PageDown")
    press("PageDown")
    label = "Container(90).ListItem.Label"
    selected = xbmc.getInfoLabel(label)
    assert selected.startswith("Festival film"), selected
    step("scroll")
    press("Select")
    press("Back")
    wait_for(lambda: xbmc.getInfoLabel(label) == selected, "restore exact title after scrolling")
    step("restored")
    press("Back")
    press("Down")
    press("Select")
    step("shows")
    press("Select")
    press("Select")
    step("episodes")
    press("Select")
    press("Select")
    step("tvfacts")
    press("Select")
    step("credits")
    press("Back")
    wait_for(lambda: xbmc.getInfoLabel(label) == "Behind the scenes", "return from full note")
    for _ in range(5):
        press("Back")
    press("Down")
    press("Select")
    wait_for(lambda: xbmcgui.getCurrentWindowDialogId() not in (0, 9999, idle), "search keyboard")
    xbmc.executeJSONRPC(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "Input.SendText",
                                    "params": {"text": "cOuRtYaRd", "done": True}}))
    monitor.waitForAbort(1)
    step("search")
    press("Back")
    press("Select")
    wait_for(lambda: xbmcgui.getCurrentWindowDialogId() not in (0, 9999, idle), "episode code keyboard")
    xbmc.executeJSONRPC(json.dumps({"jsonrpc": "2.0", "id": 3, "method": "Input.SendText",
                                    "params": {"text": "Studio Stories S1E1", "done": True}}))
    monitor.waitForAbort(1)
    step("code")
    press("Back")
    press("Down")
    press("Select")
    step("sources")
    press("Down")
    press("Select")
    wait_for(lambda: xbmc.getInfoLabel("Container(90).ListItem.Label") == "Movies", "source refresh")
    step("refreshed")
    for _ in range(4):
        press("Down")
    press("Select")
    step("demo")
    press("Back")
    press("Down")
    press("Select")
    wait_for(lambda: xbmcgui.getCurrentWindowDialogId() not in (0, 9999, idle), "settings dialog")
    step("preferences")
    press("Back")
    press("Back")
    wait_for(lambda: xbmcgui.getCurrentWindowId() == origin, "return to Kodi from browser")


def samples(player):
    step("samples")
    origin = xbmcgui.getCurrentWindowId()
    xbmc.executebuiltin("RunAddon(service.factrack)")
    wait_for(lambda: xbmcgui.getCurrentWindowId() != origin, "open sample library")
    monitor.waitForAbort(1)
    press("Select")
    label = "Container(90).ListItem.Label"
    wait_for(lambda: xbmc.getInfoLabel(label) == "Alien", "find local samples")
    for _ in range(5):
        press("Down")
    assert xbmc.getInfoLabel(label) == "The Matrix", xbmc.getInfoLabel(label)
    step("sample-library")
    press("Select")
    step("sample-list")
    press("Down")
    press("Select")
    press("Down")
    wait_for(lambda: xbmc.getInfoLabel(label) == "Cast and casting", "Trinity timeline entry")
    step("sample-matrix")
    for _ in range(4):
        press("Back")
    xbmcaddon.Addon("service.factrack").setSetting("level", "heavy")
    monitor.waitForAbort(2)
    player.play(str(HOME / "Plan 9 [imdbid-tt0052077].mkv"))
    wait_for(player.isPlayingVideo, "play silent sample")
    xbmc.executebuiltin("ActivateWindow(fullscreenvideo)")
    wait_for(lambda: player.getTime() > 1, "sample playback clock")
    player.seekTime(288)
    wait_for(lambda: player.getTime() >= 294, "boom shadow fact")
    step("sample-card")
    player.stop()


def install_from_picker(version):
    target = "service.factrack-" + version
    xbmc.executebuiltin("InstallFromZip")
    wait_for(lambda: xbmcgui.getCurrentWindowDialogId() not in (0, 9999), "open Kodi's ZIP browser")
    monitor.waitForAbort(1)

    def select(expected):
        for _ in range(12):
            labels = [xbmc.getInfoLabel(info) for info in
                      ("Container(450).ListItem.Label", "ListItem.Label", "Control.GetLabel(450)", "System.CurrentControl")]
            xbmc.log("Kodi test ZIP selection " + repr(labels), xbmc.LOGINFO)
            if any(value.strip("[] ") in (expected, expected + ".zip") for value in labels):
                press("Select")
                return
            press("Down")
        raise AssertionError("Missing ZIP browser row " + expected)

    select("00 Factrack packages")
    select(target)

    def installed():
        result = json.loads(xbmc.executeJSONRPC(json.dumps({
            "jsonrpc": "2.0", "id": 3, "method": "Addons.GetAddonDetails",
            "params": {"addonid": "service.factrack", "properties": ["version", "enabled"]}})))
        addon = result.get("result", {}).get("addon", {})
        return addon.get("enabled") and addon.get("version") == version

    wait_for(installed, "install " + target, 25)
    monitor.waitForAbort(2)
    xbmc.log("Kodi test ZIP installed " + version, xbmc.LOGINFO)


def upgrade(phase):
    xbmc.log("Kodi test display " + xbmc.getInfoLabel("System.ScreenMode"), xbmc.LOGINFO)
    if phase == "driver-only":
        xbmc.log("Kodi test driver without Factrack", xbmc.LOGINFO)
        (HOME / phase).touch()
        return
    prefs = {"enabled": "false", "position": "bottom", "level": "heavy",
             "spoilers": "true", "server": "http://127.0.0.1:8642"}
    first = phase == "before-upgrade"
    if phase == "zip-picker":
        install_from_picker("0.1.1")
        for key, value in prefs.items():
            xbmcaddon.Addon("service.factrack").setSetting(key, value)
        monitor.waitForAbort(1)
        install_from_picker("0.2.0")
    if first:
        xbmc.executeJSONRPC(json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "Addons.SetAddonEnabled",
            "params": {"addonid": "service.factrack", "enabled": True}}))
    addon = xbmcaddon.Addon("service.factrack")
    version = addon.getAddonInfo("version")
    xbmc.log("Kodi test " + phase + " " + version, xbmc.LOGINFO)
    if first:
        assert version == "0.1.1", version
        for key, value in prefs.items():
            addon.setSetting(key, value)
    else:
        assert version == "0.2.0", version
        details = json.loads(xbmc.executeJSONRPC(json.dumps({
            "jsonrpc": "2.0", "id": 2, "method": "Addons.GetAddonDetails",
            "params": {"addonid": "service.factrack", "properties": ["enabled"]}})))
        assert details["result"]["addon"]["enabled"], "Add-on disabled on upgrade"
    monitor.waitForAbort(2)
    for key, value in prefs.items():
        assert xbmcaddon.Addon("service.factrack").getSetting(key) == value, key
    if not first:
        origin = xbmcgui.getCurrentWindowId()
        xbmc.executebuiltin("RunAddon(service.factrack)")
        wait_for(lambda: xbmcgui.getCurrentWindowId() != origin, "open browser after upgrade")
        wait_for(lambda: xbmc.getCondVisibility("Control.HasFocus(90)"), "focus after upgrade")
        press("Back")
        wait_for(lambda: xbmcgui.getCurrentWindowId() == origin, "exit upgraded browser")
    if phase == "zip-picker":
        # Preferences have been checked. Re-enable cards in the upgraded
        # service and point it at the temporary server without restarting Kodi.
        addon = xbmcaddon.Addon("service.factrack")
        addon.setSetting("server", (HOME / "address").read_text())
        addon.setSetting("enabled", "true")
        monitor.waitForAbort(2)
        player = xbmc.Player()
        player.play(str(HOME / "Sample [imdbid-tt0133093].mkv"))
        wait_for(player.isPlayingVideo, "play a movie after ZIP update")
        xbmc.executebuiltin("ActivateWindow(fullscreenvideo)")
        wait_for(lambda: xbmcgui.getCurrentWindowId() == 12005 and player.getTime() > 6, "upgraded playback")
        step("upgrade-card")
        player.stop()
        wait_for(lambda: not player.isPlayingVideo(), "stop upgraded playback")
    (HOME / phase).touch()


def run():
    # Kodi asks about the side-loaded service on first boot. Clear that prompt
    # in this fresh test profile before enabling it through Kodi's own API.
    monitor.waitForAbort(2)
    dialog = xbmcgui.getCurrentWindowDialogId()
    xbmc.log("Kodi test startup dialog " + str(dialog), xbmc.LOGINFO)
    if dialog == 10100 or xbmc.getCondVisibility("Window.IsActive(yesnodialog)"):
        xbmc.executebuiltin("Action(Back)")
        wait_for(lambda: xbmcgui.getCurrentWindowDialogId() != 10100, "dismiss first-run prompt")
    if (HOME / "phase").exists():
        return upgrade((HOME / "phase").read_text())
    # Verify Kodi itself can open the ZIP as a single add-on directory.
    package, = HOME.glob("service.factrack-*.zip")
    root = "zip://" + quote(str(package), safe="") + "/"
    directories, files = xbmcvfs.listdir(root)
    if directories != ["service.factrack"] or files or not xbmcvfs.exists(root + "service.factrack/addon.xml"):
        raise AssertionError("Kodi cannot read the installer " + str((directories, files)))
    xbmc.log("Kodi test installer structure passed", xbmc.LOGINFO)
    enabled = json.loads(xbmc.executeJSONRPC(json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "Addons.SetAddonEnabled",
        "params": {"addonid": "service.factrack", "enabled": True}})))
    xbmc.log("Kodi test enable " + str(enabled), xbmc.LOGINFO)
    addon = xbmcaddon.Addon("service.factrack")
    if os.environ.get("KODI_SCREEN_SAMPLES"):
        assert not addon.getSetting("server"), "Expected default community settings"
        monitor.waitForAbort(3)
        addon.setSetting("position", "bottom")
        step("seed")
        samples(xbmc.Player())
        (HOME / "stage").write_text("done")
        return
    addon.setSetting("server", (HOME / "address").read_text())
    monitor.waitForAbort(3)
    browser()
    player = xbmc.Player()
    step("seed")
    origin = xbmcgui.getCurrentWindowId()
    xbmc.executebuiltin("RunAddon(service.factrack)")
    wait_for(lambda: xbmcgui.getCurrentWindowId() != origin, "reopen the installed add-on")
    monitor.waitForAbort(1)
    press("Select")
    step("local")
    press("Select")
    step("play")
    press("Select")
    wait_for(player.isPlayingVideo, "start Kodi library playback")
    if not player.getPlayingFile().endswith("Sample [imdbid-tt0133093].mkv"):
        raise AssertionError("Wrong library item")
    xbmc.executebuiltin("ActivateWindow(fullscreenvideo)")
    wait_for(lambda: xbmcgui.getCurrentWindowId() == 12005 and player.getTime() > 6, "full screen")
    step("first")
    press("OSD")
    wait_for(lambda: xbmc.getCondVisibility("Window.IsActive(videoosd)"), "open video controls")
    step("controls")
    if xbmc.getCondVisibility("Window.IsActive(videoosd)"):
        press("Back")
    wait_for(lambda: not xbmc.getCondVisibility("Window.IsActive(videoosd)"), "close video controls")
    monitor.waitForAbort(.75)
    step("controls-closed")
    for speed, stage in ((2, "fast-forward"), (1, "normal-speed")):
        result = json.loads(xbmc.executeJSONRPC(json.dumps({
            "jsonrpc": "2.0", "id": 42, "method": "Player.SetSpeed",
            "params": {"playerid": 1, "speed": speed}})))
        assert "error" not in result, result
        wait_for(lambda: xbmc.getCondVisibility("Player.Forwarding") == (speed > 1), stage)
        monitor.waitForAbort(.75)
        assert player.getTime() < 27, "First fact expired during transport checks"
        step(stage)
    player.seekTime(34)
    wait_for(lambda: player.getTime() >= 32, "seek outside the first card")
    monitor.waitForAbort(1)
    step("gap")
    player.seekTime(52)
    wait_for(lambda: player.getTime() >= 50, "seek to next fact")
    monitor.waitForAbort(1)
    step("second")
    player.pause()
    wait_for(lambda: xbmc.getCondVisibility("Player.Paused"), "pause")
    monitor.waitForAbort(1)
    step("paused")
    player.pause()
    wait_for(lambda: not xbmc.getCondVisibility("Player.Paused"), "resume")
    monitor.waitForAbort(1)
    step("resumed")
    # A real Factrack subtitle must take over from the overlay and give it back.
    player.setSubtitles(str(HOME / "Sample.Factrack.zxx.srt"))
    player.showSubtitles(True)
    monitor.waitForAbort(2)
    step("subtitles")
    player.showSubtitles(False)
    monitor.waitForAbort(1)
    step("cards")
    # A normal dialogue subtitle should leave the card on screen.
    player.setSubtitles(str(HOME / "Dialogue.en.srt"))
    player.showSubtitles(True)
    monitor.waitForAbort(2)
    step("dialogue")
    player.seekTime(8)
    wait_for(lambda: 6 <= player.getTime() < 20, "rewind into first card")
    monitor.waitForAbort(1)
    step("rewound")
    xbmcaddon.Addon("service.factrack").setSetting("enabled", "false")
    monitor.waitForAbort(2)
    step("disabled")
    xbmcaddon.Addon("service.factrack").setSetting("enabled", "true")
    monitor.waitForAbort(2)
    step("enabled")
    player.stop()
    wait_for(lambda: not player.isPlayingVideo(), "stop")
    monitor.waitForAbort(1)

    # Exercise a URL with a real Kodi movie tag and no accessible media folder.
    url = (HOME / "address").read_text() + "/stream.mkv"
    item = xbmcgui.ListItem(label="Stream", path=url)
    item.getVideoInfoTag().setMediaType("movie")
    item.setUniqueIDs({"imdb": "tt0111161"}, "imdb")
    player.play(url, item)
    wait_for(player.isPlayingVideo, "start HTTP playback")
    wait_for(lambda: player.getTime() > 5, "HTTP playback clock")
    step("stream")
    player.stop()
    wait_for(lambda: not player.isPlayingVideo(), "stop stream")
    monitor.waitForAbort(1)
    addon = xbmcaddon.Addon("service.factrack")
    addon.setSetting("position", "bottom")
    wait_for(lambda: xbmcaddon.Addon("service.factrack").getSetting("position") == "bottom",
             "Kodi did not save the bottom position")
    monitor.waitForAbort(1)
    player.play(str(HOME / "Series [imdbid-tt0903747]/Season 01/S01E01.mkv"))
    wait_for(player.isPlayingVideo, "start episode")
    wait_for(lambda: player.getTime() > 5, "episode playback clock")
    # The actual matching dialogue starts twelve seconds later on this copy.
    # At five seconds only a reader using the wrong clock would show the card.
    step("episode-early")
    assert player.getTime() < 13, "Missed the interval before the shifted card"
    wait_for(lambda: player.getTime() > 15.5, "shifted episode playback clock", seconds=16)
    step("episode")
    player.stop()
    wait_for(lambda: not player.isPlayingVideo(), "stop episode")
    # Match both an IMDb series and a movie with only an explicit TMDB ID.
    for moves, name, filename, stage in (
            (1, "Studio Stories: First Day", "First Day.mkv", "library-episode"),
            (2, "Winter Workshop", "Workshop.mkv", "provider-movie")):
        monitor.waitForAbort(1)
        xbmc.executebuiltin("ActivateWindow(home)")
        wait_for(lambda: xbmcgui.getCurrentWindowId() == 10000, "return home after playback")
        xbmc.executebuiltin("RunAddon(service.factrack)")
        label = "Container(90).ListItem.Label"
        wait_for(lambda: xbmc.getInfoLabel(label) == "My Kodi library", "reopen library")
        press("Select")
        wait_for(lambda: xbmc.getInfoLabel(label) == "City Lights", "first movie")
        for _ in range(moves):
            press("Down")
        wait_for(lambda: xbmc.getInfoLabel(label) == name, "matched " + name)
        press("Select")
        wait_for(lambda: xbmc.getInfoLabel(label) == "Play in Kodi", "play action for " + name)
        press("Select")
        wait_for(player.isPlayingVideo, "start " + name)
        assert player.getPlayingFile().endswith(filename), "Wrong library item"
        xbmc.executebuiltin("ActivateWindow(fullscreenvideo)")
        wait_for(lambda: player.getTime() > 5, "playback clock for " + name)
        step(stage)
        player.stop()
        wait_for(lambda: not player.isPlayingVideo(), "stop " + name)
    (HOME / "stage").write_text("done")


if not (HOME / "started").exists():
    (HOME / "started").touch()
    try:
        run()
    except Exception:
        (HOME / "problem").write_text(traceback.format_exc())
