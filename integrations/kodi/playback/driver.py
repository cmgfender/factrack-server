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
    step("home")
    press("Down")
    press("Select")
    step("movies")
    press("Select")
    step("details")
    press("Select")
    step("timeline")
    press("Down")
    step("nextfact")
    press("Back")
    press("Back")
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
    for _ in range(5):
        press("Back")
    press("Down")
    press("Select")
    wait_for(lambda: xbmcgui.getCurrentWindowDialogId() > 0, "search keyboard")
    xbmc.executeJSONRPC(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "Input.SendText",
                                    "params": {"text": "cOuRtYaRd", "done": True}}))
    monitor.waitForAbort(1)
    step("search")
    press("Back")
    press("Down")
    press("Select")
    step("sources")
    press("Back")
    press("Down")
    press("Select")
    step("demo")
    press("Back")
    press("Down")
    press("Select")
    wait_for(lambda: xbmcgui.getCurrentWindowDialogId() > 0, "settings dialog")
    step("preferences")
    press("Back")
    press("Back")
    wait_for(lambda: xbmcgui.getCurrentWindowId() == origin, "return to Kodi from browser")


def run():
    # Kodi asks about the side-loaded service on first boot. Clear that prompt
    # in this fresh test profile before enabling it through Kodi's own API.
    monitor.waitForAbort(2)
    dialog = xbmcgui.getCurrentWindowDialogId()
    xbmc.log("Kodi test startup dialog " + str(dialog), xbmc.LOGINFO)
    if dialog == 10100 or xbmc.getCondVisibility("Window.IsActive(yesnodialog)"):
        xbmc.executebuiltin("Action(Back)")
        wait_for(lambda: xbmcgui.getCurrentWindowDialogId() != 10100, "dismiss first-run prompt")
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
    step("episode")
    player.stop()
    wait_for(lambda: not player.isPlayingVideo(), "stop episode")
    (HOME / "stage").write_text("done")


if not (HOME / "started").exists():
    (HOME / "started").touch()
    try:
        run()
    except Exception:
        (HOME / "problem").write_text(traceback.format_exc())
