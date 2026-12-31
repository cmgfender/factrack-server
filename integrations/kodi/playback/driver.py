"""Runs inside Kodi in the disposable playback test profile."""
import json
import os
import traceback
from pathlib import Path

import xbmc
import xbmcaddon
import xbmcgui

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


def run():
    # Kodi asks about the side-loaded service on first boot. Clear that prompt
    # in this fresh test profile before enabling it through Kodi's own API.
    monitor.waitForAbort(2)
    dialog = xbmcgui.getCurrentWindowDialogId()
    xbmc.log("Kodi test startup dialog " + str(dialog), xbmc.LOGINFO)
    if dialog == 10100 or xbmc.getCondVisibility("Window.IsActive(yesnodialog)"):
        xbmc.executebuiltin("Action(Back)")
        wait_for(lambda: xbmcgui.getCurrentWindowDialogId() != 10100, "dismiss first-run prompt")
    enabled = json.loads(xbmc.executeJSONRPC(json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "Addons.SetAddonEnabled",
        "params": {"addonid": "service.factrack", "enabled": True}})))
    xbmc.log("Kodi test enable " + str(enabled), xbmc.LOGINFO)
    addon = xbmcaddon.Addon("service.factrack")
    addon.setSetting("server", (HOME / "address").read_text())
    monitor.waitForAbort(3)
    player = xbmc.Player()
    player.play(str(HOME / "Sample [imdbid-tt0133093].mkv"))
    wait_for(player.isPlayingVideo, "start playback")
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
    player.stop()
    wait_for(lambda: not player.isPlayingVideo(), "stop")
    (HOME / "stage").write_text("done")


if not (HOME / "started").exists():
    (HOME / "started").touch()
    try:
        run()
    except Exception:
        (HOME / "problem").write_text(traceback.format_exc())
