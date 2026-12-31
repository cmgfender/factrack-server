"""Show a timed card while Kodi is playing a video."""
import json
import threading

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from resources.lib import title as title_mod

VIDEO_WINDOW = 12005
# Kodi can leave the video window active beneath the remote controls or a dialog.
HIDE_CARDS = ("Player.Paused | Player.Seeking | Player.Forwarding | Player.Rewinding | "
              "Window.IsActive(videoosd) | System.HasActiveModalDialog")
BOX = xbmcvfs.translatePath("special://home/addons/service.factrack/resources/media/box.png")


def log(message, level=xbmc.LOGINFO):
    xbmc.log(f"[Factrack] {message}", level)


def read(path):
    try:
        f = xbmcvfs.File(path)
        try:
            data = f.readBytes(title_mod.MAX_SUBTITLES)
        finally:
            f.close()
        if not data:
            return None
        text = title_mod.decode_sidecar(bytes(data))
        return text.replace("\r\n", "\n").replace("\r", "\n")
    except Exception:  # A share may disappear during playback.
        return None


def rpc(method, **params):
    try:
        response = json.loads(xbmc.executeJSONRPC(json.dumps(
            {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})))
        result = response.get("result")
        return result if isinstance(result, dict) else {}
    except (RuntimeError, TypeError, ValueError, AttributeError):
        return {}


def facts_in_subtitles():
    result = rpc("Player.GetProperties", playerid=1, properties=["currentsubtitle", "subtitleenabled"])
    track = result.get("currentsubtitle")
    if not result.get("subtitleenabled") or not isinstance(track, dict):
        return False
    return (str(track.get("language")).lower() in ("zxx", "mis")
            or "factrack" in str(track.get("name")).casefold())


def field(tag, method, default="", *args):
    # The video tag API differs between Kodi versions and playback providers.
    try:
        value = getattr(tag, method)(*args)
        return value if isinstance(value, type(default)) else default
    except (AttributeError, RuntimeError, TypeError):
        return default


def series_id(tag):
    # A Kodi episode has its own IMDb ID. The community uses the parent show's ID.
    details = {}
    dbid = field(tag, "getDbId", -1)
    if dbid > 0:
        item = rpc("VideoLibrary.GetEpisodeDetails", episodeid=dbid,
                   properties=["tvshowid"]).get("episodedetails") or {}
        show = item.get("tvshowid") if isinstance(item, dict) else None
        if type(show) is int and show > 0:
            details = rpc("VideoLibrary.GetTVShowDetails", tvshowid=show,
                          properties=["uniqueid", "imdbnumber"]).get("tvshowdetails") or {}
    if not isinstance(details, dict):
        details = {}
    provider = title_mod.provider_id(details.get("uniqueid"), details.get("imdbnumber"), series=True)
    return (title_mod.imdb_id(provider)
            or title_mod.imdb_id(field(tag, "getUniqueID", "", "tvshow.imdb"))
            or title_mod.imdb_id(xbmc.getInfoLabel("VideoPlayer.UniqueID(tvshow.imdb)"))
            or provider)


def metadata(player):
    try:
        tag = player.getVideoInfoTag()
    except RuntimeError:
        tag = None
    kind = field(tag, "getMediaType")
    season, episode = field(tag, "getSeason", -1), field(tag, "getEpisode", -1)
    if not kind and episode > 0 and season >= 0:
        kind = "episode"
    imdb = title_mod.imdb_id(field(tag, "getUniqueID", "", "imdb")) or field(tag, "getIMDBNumber")
    if kind == "movie" and not title_mod.imdb_id(imdb):
        imdb = title_mod.provider_id({"tmdb": field(tag, "getUniqueID", "", "tmdb")})
    try:
        duration = int(player.getTotalTime() * 1000) or None
    except (RuntimeError, TypeError, ValueError, OverflowError):
        duration = None
    return (kind, imdb, series_id(tag) if kind == "episode" else "", season, episode), duration


def dialogue_options(folder, names, current):
    """Open the next sidecar only if the previous one could not time the facts."""
    for selected in names:
        if not current():
            break
        text = read(f"{folder}/{selected}")
        if not current():
            break
        try:
            cues = title_mod.dialogue_cues(text)
        except (ValueError, OverflowError):
            continue
        if cues:
            yield cues


def identify(path, info, server=False, current=lambda: True):
    which = title_mod.which(path, *info)
    fallback = title_mod.server_title(info) if server and not which else None
    if not title_mod.local_file(path):
        return which or fallback, None
    folder, _, name = path.replace("\\", "/").rpartition("/")
    if not name or (not folder and not path.startswith("/")):
        return which or fallback, None
    # A share can be slow. After a stop or title change never begin the next
    # file or directory request on behalf of the old playback.
    if not current():
        return None, None
    if not which:
        nfo = read(f"{folder}/{name.rsplit('.', 1)[0]}.nfo")
        which = title_mod.which(path, *info, nfo=nfo)
        if not which:
            # Shows can use one folder, or a separate folder for each season.
            for parent in (folder, folder.rpartition("/")[0]):
                if not parent or parent.endswith(":/") or ("://" in parent and "/" not in parent.split("://", 1)[1]):
                    break
                if not current():
                    return None, None
                show = read(f"{parent}/tvshow.nfo")
                if show:
                    which = title_mod.which(path, *info, nfo=nfo, show_nfo=show)
                    break
    which = which or fallback
    if not which or not current():
        return None, None
    try:
        _, names = xbmcvfs.listdir(folder + "/")
        selected = title_mod.dialogue_files(name, names)[:3]
        return which, dialogue_options(folder, selected, current) if selected else None
    except Exception:
        # Timing by runtime is still possible if a share denies directory listings.
        return which, None


class Card:
    def __init__(self):
        self.window, self.controls, self.key = None, [], None

    def show(self, session, note):
        key = (session, note["id"], note["start_ms"])
        if key == self.key:
            return
        self.hide()
        try:
            # The service can outlive the settings window. An old Addon handle
            # can keep the previous values even after another script saves them.
            settings = xbmcaddon.Addon()
            text = title_mod.words(note, settings.getLocalizedString(32020))
            lines = title_mod.card_lines(text)
            if not lines:
                return
            source = title_mod.credit(note)
            caption = "FACTRACK" + ("   ·   " + source if source else "")
            top = settings.getSetting("position") != "bottom"
            window = xbmcgui.Window(VIDEO_WINDOW)
            unit = min((window.getHeight() or 1080) / 1080., (window.getWidth() or 1920) / 1920.)
            width, height = int(980 * unit), int((86 + 43 * len(lines)) * unit)
            x, pad = int(90 * unit), int(26 * unit)
            y = int(85 * unit) if top else int(908 * unit) - height
            box = xbmcgui.ControlImage(x, y, width, height, BOX)
            label = xbmcgui.ControlLabel(x + pad, y + int(11 * unit), width - 2 * pad,
                                         int(39 * unit), caption, font="font12", textColor="FFFFB28D")
            words = xbmcgui.ControlTextBox(x + pad, y + int(55 * unit), width - 2 * pad,
                                            height - int(64 * unit), font="font13", textColor="FFFFFFFF")
            self.window = window
            self.controls = [box, label, words]
            window.addControls(self.controls)
            words.setText("\n".join(lines))
            self.key = key
        except Exception as exc:
            self.hide()
            self.key = key  # Don't repeatedly create controls for a broken skin.
            log("Could not display a card (" + type(exc).__name__ + ")", xbmc.LOGWARNING)

    def hide(self):
        if self.controls:
            try:
                self.window.removeControls(self.controls)
            except Exception:
                # A partially added group can leave a dark box over the movie.
                for control in self.controls:
                    try:
                        self.window.removeControl(control)
                    except Exception:
                        pass
        self.window, self.controls, self.key = None, [], None


class Player(xbmc.Player):
    """At most two in-flight lookups. Keep only the newest waiting play."""

    def __init__(self):
        super().__init__()
        self.lock = threading.Lock()
        self.session = 0
        self.notes = []
        self.pending = None
        self.workers = 0

    def reset(self):
        with self.lock:
            self.session += 1
            self.notes, self.pending = [], None
            return self.session

    def onPlayBackStopped(self):
        self.reset()

    onPlayBackEnded = onPlayBackStopped
    onPlayBackError = onPlayBackStopped

    def onAVStarted(self):
        session = self.reset()
        try:
            settings = xbmcaddon.Addon()
            if settings.getSetting("enabled") == "false" or not self.isPlayingVideo():
                return
            path = self.getPlayingFile()
            info, duration = metadata(self)
            raw_address = settings.getSetting("server")
            try:
                address = title_mod.server_address(raw_address)
            except ValueError:
                log("Check the server address in Settings. Using community facts.", xbmc.LOGWARNING)
                address = ""
            job = (session, path, info, duration, settings.getSetting("level") or "medium",
                   settings.getSetting("spoilers") == "true", address)
        except RuntimeError:
            return  # Playback stopped while collecting metadata.
        with self.lock:
            if session != self.session:
                return
            self.pending = job
            if self.workers >= 2:
                return
            self.workers += 1
        threading.Thread(target=self.work, daemon=True).start()

    def work(self):
        while True:
            with self.lock:
                job, self.pending = self.pending, None
                if job is None:
                    self.workers -= 1
                    return
            try:
                self.load(*job)
            except Exception as exc:
                # SDK exceptions can include the server URL or a private media path.
                log("Facts unavailable (" + type(exc).__name__ + ")", xbmc.LOGWARNING)

    def load(self, session, path, info, duration, level, spoilers, address):
        def current():
            return self.snapshot()[0] == session

        which, options = identify(path, info, server=bool(address), current=current)
        if not current():
            return
        if not which:
            log("No reliable movie or series ID")
            return
        subtitles = next(options, None) if options else None
        if not current():
            return
        notes, fitted = title_mod.facts(which, level, spoilers, address, subtitles, duration,
                                       alternatives=options or (), current=current)
        with self.lock:
            if session != self.session:
                return
            self.notes = notes
        log(f"Loaded {len(notes)} facts" + (" with subtitle timing" if fitted else ""))

    def snapshot(self):
        with self.lock:
            return self.session, self.notes


class Monitor(xbmc.Monitor):
    def __init__(self):
        super().__init__()
        self.changed = False

    def onSettingsChanged(self):
        self.changed = True


def update(player, card):
    session, notes = player.snapshot()
    if (notes and player.isPlayingVideo() and xbmcgui.getCurrentWindowId() == VIDEO_WINDOW
            and not xbmc.getCondVisibility(HIDE_CARDS)):
        note = title_mod.showing(notes, int(player.getTime() * 1000))
        if note and not facts_in_subtitles() and player.snapshot()[0] == session:
            card.show(session, note)
            return
    card.hide()


def main():
    monitor, player, card = Monitor(), Player(), Card()
    log("started")
    try:
        # An add-on can be enabled or reloaded while a movie is already running.
        if player.isPlayingVideo():
            player.onAVStarted()
        while not monitor.abortRequested():
            if monitor.changed:
                monitor.changed = False
                player.onAVStarted()
            try:
                update(player, card)
            except RuntimeError:  # Kodi closed the video window between reads.
                card.hide()
            if monitor.waitForAbort(.25):
                break
    finally:
        player.reset()
        card.hide()


if __name__ == "__main__":
    main()
