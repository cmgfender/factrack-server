"""Factrack for Kodi: shows a title's facts over the video while it plays."""
import json
import threading
import time

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from resources.lib import title as title_mod

ADDON = xbmcaddon.Addon()
VIDEO_WINDOW = 12005  # Kodi's fullscreen video window
BOX = xbmcvfs.translatePath("special://home/addons/service.factrack/resources/media/box.png")
PER_LINE, LINE = 50, 42  # letters that fit on a line of the card, and a line's height, in the default skin


def log(message, level=xbmc.LOGINFO):
    xbmc.log(f"[Factrack] {message}", level)


def read(path):
    try:
        f = xbmcvfs.File(path)
        try:
            data = f.readBytes(title_mod.MAX_SUBTITLES)
        finally:
            f.close()
        return bytes(data).decode("utf-8", "replace") if data else None
    except Exception:  # noqa: BLE001 - a share that went away: no file
        return None


def facts_in_subtitles():
    """Is the subtitle track that is on one a Factrack server wrote beside the video? Kodi turns that one on by itself,
    and then the facts are on screen already."""
    try:
        got = json.loads(xbmc.executeJSONRPC(json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "Player.GetProperties",
            "params": {"playerid": 1, "properties": ["currentsubtitle", "subtitleenabled"]}}))).get("result") or {}
    except ValueError:
        return False
    track = got.get("currentsubtitle") or {}
    return bool(got.get("subtitleenabled")) and (track.get("language") in ("zxx", "mis") or "factrack" in str(track.get("name")).lower())


class Card:
    """The fact on screen: a dark box with the words in it, added to the video window and taken away again."""

    def __init__(self):
        self.controls, self.note_id = [], None

    def show(self, note, text):
        if self.note_id == note.get("id"):
            return
        self.hide()
        top = ADDON.getSetting("position") != "bottom"
        try:
            window = xbmcgui.Window(VIDEO_WINDOW)
            # A skin lays its windows out on its own grid (the default skin: 1920 by 1080), whatever the screen.
            unit = (window.getHeight() or 1080) / 1080.0
            lines = max(1, min(7, -(-len(text) // PER_LINE)))
            width, height = int(960 * unit), int((40 + LINE * lines) * unit)
            x, y = int(90 * unit), int(70 * unit) if top else int((1080 - 170) * unit) - height
            box = xbmcgui.ControlImage(x, y, width, height, BOX)
            pad = int(24 * unit)
            words = xbmcgui.ControlTextBox(x + pad, y + int(16 * unit), width - 2 * pad, height - int(20 * unit),
                                           font="font13", textColor="FFFFFFFF")
            window.addControls([box, words])
            words.setText(text)
            self.controls, self.note_id = [(window, [box, words])], note.get("id")
        except Exception as e:  # noqa: BLE001 - a skin without that font, or the window just closed
            log(f"couldn't show a fact: {e}", xbmc.LOGWARNING)

    def hide(self):
        for window, controls in self.controls:
            try:
                window.removeControls(controls)
            except Exception:  # noqa: BLE001 - the window went with the video
                pass
        self.controls, self.note_id = [], None


class Player(xbmc.Player):
    def __init__(self):
        super().__init__()
        self.notes, self.playing, self.lock = [], None, threading.Lock()

    def onAVStarted(self):
        try:
            path = self.getPlayingFile()
        except RuntimeError:
            return
        if not self.isPlayingVideo() or ADDON.getSetting("enabled") == "false":
            return
        with self.lock:
            self.notes, self.playing = [], path
        threading.Thread(target=self.load, args=(path,), daemon=True).start()

    def onPlayBackStopped(self):
        with self.lock:
            self.notes, self.playing = [], None

    onPlayBackEnded = onPlayBackStopped

    def load(self, path):
        """Find out which title it is and fetch its facts, off Kodi's own thread."""
        try:
            tag = self.getVideoInfoTag()
            kind = tag.getMediaType()
            show_imdb = ""
            if kind == "episode" and tag.getTVShowTitle():
                show_imdb = xbmc.getInfoLabel("VideoPlayer.UniqueID(tvshow.imdb)") or ""
            folder, _, name = path.replace("\\", "/").rpartition("/")
            local = bool(folder) and "://" not in folder.split("/")[0] or path.startswith(("smb://", "nfs://"))
            nfo = read(f"{folder}/{name.rsplit('.', 1)[0]}.nfo") if local else None
            show_nfo = read(f"{folder.rsplit('/', 1)[0]}/tvshow.nfo") if local else None
            which = title_mod.which(path, kind, tag.getUniqueID("imdb") or tag.getIMDBNumber() or "", show_imdb,
                                    tag.getSeason(), tag.getEpisode(), nfo, show_nfo)
            if not which:
                log("can't tell which title this is (no IMDb ID in Kodi's library, the file's name or an .nfo)")
                return
            subtitles = None
            if local:
                _, files = xbmcvfs.listdir(folder + "/")
                found = title_mod.dialogue_file(name, files)
                subtitles = read(f"{folder}/{found}") if found else None
            try:
                length = int(self.getTotalTime() * 1000) or None
            except RuntimeError:
                length = None
            notes, fitted = title_mod.facts(which, ADDON.getSetting("level") or "medium",
                                            ADDON.getSetting("spoilers") == "true",
                                            (ADDON.getSetting("server") or "").strip(), subtitles, length)
            with self.lock:
                if self.playing == path:
                    self.notes = notes
            log(f"{which['imdb']}: {len(notes)} facts" + ("" if not notes else ", timed to this copy's subtitles" if fitted
                                                          else ", at the times of the copy they were written on"))
        except Exception as e:  # noqa: BLE001 - no internet, or the server is off: the film plays on without facts
            log(f"no facts this time: {e}", xbmc.LOGWARNING)


def main():
    monitor, player, card = xbmc.Monitor(), Player(), Card()
    log("started")
    in_subtitles, asked = False, 0.0
    while not monitor.abortRequested():
        note = None
        with player.lock:
            notes = player.notes
        if notes and player.isPlayingVideo():
            try:
                note = title_mod.showing(notes, int(player.getTime() * 1000))
            except RuntimeError:  # stopped just now
                note = None
        # (only over the video itself: not on top of the menus, the seek bar's own dialogs keep theirs)
        if note and time.monotonic() - asked > 2:  # (asked while a fact is due, not all through the film)
            in_subtitles, asked = facts_in_subtitles(), time.monotonic()
        if note and not in_subtitles and xbmcgui.getCurrentWindowId() == VIDEO_WINDOW and not xbmc.getCondVisibility("Player.Paused"):
            card.show(note, title_mod.words(note, ADDON.getLocalizedString(32020)))
        else:
            card.hide()
        if monitor.waitForAbort(0.25):
            break
    card.hide()


if __name__ == "__main__":
    main()
