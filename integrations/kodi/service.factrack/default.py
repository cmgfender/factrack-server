"""The remote-friendly Factrack browser. Opening it never starts a second player service."""
import json
import re
import threading
from collections import Counter
from typing import NamedTuple

import xbmc
import xbmcaddon
import xbmcgui

from resources.lib import catalog, title


class Row(NamedTuple):
    name: str
    badge: str
    eyebrow: str
    detail: str
    foot: str
    action: str
    data: object = None

    def item(self):
        item = xbmcgui.ListItem(label=self.name, label2=self.badge)
        for key in ("eyebrow", "detail", "foot"):
            item.setProperty(key, getattr(self, key))
        return item


def rpc(method, **params):
    response = json.loads(xbmc.executeJSONRPC(json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})))
    if "result" not in response:
        raise RuntimeError("Kodi could not complete the request")
    return response["result"]


def count(n, noun="fact"):
    return str(n) + " " + noun + ("" if n == 1 else "s")


def movie_label(entry, local):
    # Community indexes may have no year. Only use a year from the viewer's
    # exact database match, and keep distinct IDs when dates are unavailable.
    dates = {m[0] for _, label in (local or {}).get(entry.key, [])
             if (m := re.search(r"\((?:18|19|20|21)[0-9]{2}\)$", label))}
    suffix = next(iter(dates)) if len(dates) == 1 else "· " + entry.provider_id
    return entry.name + " " + suffix


def entry_row(entry):
    kind = entry.code or "Movie"
    return Row(entry.name, kind if entry.code else count(entry.count), kind.upper(),
               entry.name, count(entry.count) + " in the catalog", "title", entry)


def launch(matches):
    index = 0
    if len(matches) > 1:
        index = xbmcgui.Dialog().select("Choose a Kodi copy",
                                      [f"{label}   ·   #{next(iter(item.values()))}" for item, label in matches])
        if index < 0:
            return False
    if xbmc.Player().isPlaying() and not xbmcgui.Dialog().yesno(
            "Start this title?", "This will replace what is playing now."):
        return False
    # The item is a local database ID. Never open a path supplied by a catalog.
    return rpc("Player.Open", item=matches[index][0]) == "OK"


class Browser(xbmcgui.WindowXML):
    def onInit(self):
        if not hasattr(self, "pages"):
            self.busy = False
            self.workers = []
            self.home()
        elif self.pages:
            self.render()

    def home(self, position=0, community=False, entries=None):
        settings = xbmcaddon.Addon()
        self.enabled = settings.getSetting("enabled") != "false"
        self.level = settings.getSetting("level") or "medium"
        self.spoilers = settings.getSetting("spoilers") == "true"
        self.unchecked = settings.getLocalizedString(32020)
        self.placement = "Bottom" if settings.getSetting("position") == "bottom" else "Top"
        try:
            self.address = title.server_address(settings.getSetting("server"))
        except ValueError:
            self.address = ""
            xbmcgui.Dialog().ok("Check the server address", "Open Settings to fix the address. Using Community for now.")
        self.server = "" if community else self.address
        self.source = "My server" if self.server else "Community"
        self.entries, self.local = entries, None
        self.pages = []
        self.push("Factrack", "DISCOVER", [
            Row("My Kodi library", "", "WATCH WITH FACTS",
                "See which movies and episodes you own have facts. Choose one to start watching or explore its timeline.",
                "Your library stays on this device", "library"),
            Row("Movies", "", "EXPLORE MOVIES",
                "Find a film and browse its facts by scene. Start it here if you have a matching copy in Kodi.",
                "Movies come from your own library", "movies"),
            Row("TV shows", "", "BROWSE EPISODES",
                "Choose a show, then a season and episode. Each episode has its own timeline.",
                "Only episodes with facts are listed", "shows"),
            Row("Search", "", "FIND A TITLE",
                "Search movies, shows and episode names. You can also enter an IMDb ID or an episode code like S01E03.",
                "Search runs on this device", "search"),
            Row("Fact sources", self.source, "BROWSE FROM",
                "Use free community facts or connect Factrack Server to include facts from your own setup.",
                "The server is optional", "source"),
            Row("Try a card", "Preview", "QUICK TOUR",
                "See a sample timeline and learn how cards follow playback. You can try it without connecting to a network.",
                "Three sample cards", "demo"),
            Row("Settings", "Cards " + ("on" if self.enabled else "off"), "PLAYBACK",
                "Choose how often facts appear, move the cards, change spoiler settings or connect your server.",
                self.placement + "    /    Marked spoilers " + ("included" if self.spoilers else "hidden"), "settings")
        ], position)

    def push(self, heading, section, rows, position=0):
        self.pages.append([heading, section, rows, position])
        self.render()

    def render(self):
        heading, section, rows, position = self.pages[-1]
        status = self.level.capitalize() + " cards" if self.enabled else "Cards off"
        self.getControl(101).setLabel(heading)
        self.getControl(102).setLabel(self.source + "    /    " + status)
        # A Kodi notification outlives this screen and can obscure Settings.
        if len(self.pages) == 1 and self.entries is not None:
            section = count(len(self.entries), "title").upper() + " IN CATALOG"
        self.getControl(103).setLabel(section)
        confirm = "Read in full" if rows[0].action == "read" else "Select"
        back = "Exit" if len(self.pages) == 1 else "Return"
        self.getControl(104).setLabel("OK   " + confirm + "          Back   " + back)
        # Bind the skin's actual list. A script window need not have an
        # active media view for WindowXML.addItems to target.
        # Keep the previous list visible while preparing a large catalog.
        items = [row.item() for row in rows]
        self.menu = self.getControl(90)
        self.menu.reset()
        self.menu.addItems(items)
        self.menu.selectItem(position)
        # reset() and addItems() post separate messages to the GUI. Focus
        # unconditionally after binding, even when the old page reports focus.
        for _ in range(10):
            if xbmc.getInfoLabel("Container(90).NumItems") == str(len(rows)):
                break
            xbmc.sleep(10)
        self.setFocusId(90)

    def onAction(self, action):
        if action.getId() in (10, 92, 110) and not self.busy and self.pages:
            self.pages.pop()
            if self.pages:
                self.render()
            else:
                self.close()

    def onClick(self, control_id):
        if control_id != 90 or self.busy or not self.pages:
            return
        index = self.menu.getSelectedPosition()
        if not 0 <= index < len(self.pages[-1][2]):
            return
        self.pages[-1][3] = index
        row = self.pages[-1][2][index]
        self.busy = True
        try:
            self.open_row(row)
        except Exception as exc:
            # No titles, search queries, file paths or server URLs in the log.
            xbmc.log("[Factrack] Browser " + row.action + " failed (" + type(exc).__name__ + ")", xbmc.LOGWARNING)
            if row.action == "play":
                xbmcgui.Dialog().ok("Could not play this copy", "Check the file in Kodi’s video library and try again.")
            else:
                # A failed switch must name the requested source, not the one
                # whose catalog we continue to display.
                target = row.name if row.action in ("server", "community") else self.source
                if target == "My server":
                    message = "Check the server address in Settings or choose Community in Fact sources."
                else:
                    message = "Check your internet connection and try again."
                xbmcgui.Dialog().ok("Could not load facts from " + target, message)
        finally:
            self.busy = False

    def load(self, label, fn):
        # Let a new request proceed while one cancelled read finishes. Each
        # worker owns only its result box. Late replies cannot redraw the UI.
        self.workers = [worker for worker in self.workers if worker.is_alive()]
        if len(self.workers) >= 2:
            xbmcgui.Dialog().notification("Factrack", "Finishing the previous request. Try again shortly.")
            return None
        result = []

        def run():
            try:
                result.append(fn())
            except Exception as exc:
                result.append(exc)

        worker = threading.Thread(target=run, daemon=True)
        self.workers.append(worker)
        worker.start()
        worker.join(.15)
        if worker.is_alive():
            monitor = xbmc.Monitor()
            progress = xbmcgui.DialogProgress()
            progress.create("Factrack", label)
            try:
                while worker.is_alive():
                    if progress.iscanceled() or monitor.waitForAbort(.08):
                        return None
            finally:
                progress.close()
        if isinstance(result[0], Exception):
            raise result[0]
        return result[0]

    def open_row(self, row):
        action, data = row.action, row.data
        if action == "settings":
            xbmcaddon.Addon().openSettings()
            self.home(6, community=not self.server and bool(self.address))
        elif action == "source":
            self.push("Fact sources", "CHOOSE A CATALOG", [
                Row("Community", "Free", "PUBLIC CATALOG",
                    "Browse every title in the Factrack community catalog. No account or server required.",
                    "Browse here until you close Factrack", "community"),
                Row("My server", "Configured" if self.address else "Set up", "FACTRACK SERVER",
                    "Browse your server’s titles with server and community facts combined. Add or change the address in Settings.",
                    "Playback uses your saved server when set", "server" if self.address else "settings"),
                Row("Refresh catalog", "", self.source.upper(),
                    "Check the selected source again and refresh any saved matches from this session.",
                    "Keeps your settings", "refresh")
            ], 1 if self.server else 0)
        elif action in ("community", "server", "refresh"):
            address = self.server if action == "refresh" else (self.address if action == "server" else "")
            entries = self.load("Checking the catalog…", lambda: catalog.load(address))
            if entries is not None:
                self.home(1, community=not address, entries=entries)
        elif action == "demo":
            self.show_notes("Try a card", [
                {"text": text, "start_ms": start * 1000, "origin": "human"} for start, text in [
                    (12, "Cards follow the scene. Pause the video to hide a card. Resume to see it again while it still belongs on screen."),
                    (84, "Rewind or skip ahead. Factrack checks Kodi’s clock and shows the fact for that moment."),
                    (192, "Keep dialogue subtitles on. If you choose Factrack subtitles instead, the overlay steps aside.")]], True)
        elif action in ("movies", "shows", "library", "search"):
            self.browse(action, row.name)
        elif action == "show":
            seasons = sorted({e.season for e in data})
            self.push(row.name, "SEASONS", [self.season(data, s) for s in seasons])
        elif action == "season":
            self.push(row.name, "EPISODES", [entry_row(e) for e in data])
        elif action == "title":
            self.details(data)
        elif action == "retry":
            self.details(data, replace=True)
        elif action == "play":
            if launch(data):
                # A held OK can queue another click before the window closes.
                self.pages.clear()
                self.close()
        elif action == "timeline":
            server, level, spoilers = self.server, self.level, self.spoilers
            notes = self.load("Loading facts…", lambda: catalog.timeline(data, server, level, spoilers))
            if notes:
                self.show_notes(data.name, notes)
            elif notes is not None:
                xbmcgui.Dialog().ok("No facts with these settings", "Try another title or change the fact frequency in Settings.")
        elif action == "read":
            xbmcgui.Dialog().textviewer(row.name, title.reader_text(data))

    def browse(self, action, heading):
        if action == "search":
            query = xbmcgui.Dialog().input("Search movies and TV shows").strip()
            if not query:
                return
            heading = "Search results"
        if self.entries is None:
            address = self.server
            self.entries = self.load("Loading " + self.source + "…", lambda: catalog.load(address))
        entries = self.entries
        if entries is None:
            return
        if action == "library":
            if self.local is None:
                try:
                    self.local = self.load("Matching your Kodi library…", lambda: catalog.library(entries, rpc))
                except (ValueError, RuntimeError):
                    xbmcgui.Dialog().ok("Kodi library unavailable",
                                        "Try again or open Movies and TV shows to read facts without playing a video.")
                    return
            if self.local is None:
                return
            entries = [e for e in entries if e.key in self.local]
        elif action == "movies":
            entries = [e for e in entries if not e.code]
        elif action == "search":
            entries = catalog.search(entries, query)
        if action == "shows":
            rows = [Row(name, count(len(items), "episode"), "TV SHOW", name,
                        count(len({i.season for i in items}), "season"), "show", items)
                    for name, items in catalog.shows(entries)]
        else:
            names = Counter(e.name.casefold() for e in self.entries if not e.code)
            labels = {e.key: movie_label(e, self.local) for e in self.entries
                      if not e.code and names[e.name.casefold()] > 1}
            used = Counter(name.casefold() for name in labels.values())
            rows = []
            for entry in entries:
                name = labels.get(entry.key)
                if name:
                    if used[name.casefold()] > 1:
                        name += " · " + entry.provider_id
                    entry = entry._replace(name=name)
                rows.append(entry_row(entry))
        if rows:
            self.push(heading, count(len(rows), "show" if action == "shows" else "title").upper(), rows)
        elif action == "library":
            xbmcgui.Dialog().ok("No library matches", "Scan your videos into Kodi. Open a title in Movies or TV shows "
                               "and choose How to watch to check the exact ID Kodi needs.")
        else:
            xbmcgui.Dialog().ok("No matching titles", "Try a shorter search or choose another catalog in Fact sources.")

    def season(self, entries, season):
        items = [e for e in entries if e.season == season]
        label = f"Season {season}" if season else "Specials"
        return Row(label, count(len(items), "episode"), label.upper(), items[0].name,
                   "Choose an episode", "season", items)

    def details(self, entry, replace=False):
        unavailable = False
        try:
            local = self.local
            if local is None:
                local = self.load("Looking for a Kodi copy…", lambda: catalog.library([entry], rpc))
        except (ValueError, RuntimeError):
            unavailable, local = True, {}
        if local is None:
            return
        rows = []
        if entry.key in local:
            rows.append(Row("Play in Kodi", "", "IN YOUR LIBRARY", entry.name,
                            "Cards enabled" if self.enabled else "Cards are off in Settings", "play", local[entry.key]))
        rows.append(Row("Browse timeline", "", "SCENE BY SCENE",
                        "Read facts in playback order. The number shown depends on your frequency and spoiler settings.",
                        "Marked spoilers " + ("included" if self.spoilers else "hidden"), "timeline", entry))
        if unavailable:
            rows.append(Row("Kodi library unavailable", "", "PLAYBACK",
                            "Kodi could not check your library. You can still browse the timeline.",
                            "Select to retry", "retry", entry))
        elif entry.key not in local:
            target = (f"show ID {entry.provider_id} and episode {entry.code}" if entry.code
                      else f"movie ID {entry.provider_id}")
            rows.append(Row("How to watch", "", "NO KODI MATCH",
                            "You can read this timeline without owning a copy. To play here, add the video to Kodi’s library.",
                            "Select for matching tips", "read",
                            f"Scan the video into Kodi and check for {target}. "
                            "Factrack supplies facts only. You can also play a recognized file from Kodi as usual."))
        if replace:
            self.pages.pop()
        self.push(entry.name, (entry.code or "MOVIE") + "    /    " + count(entry.count).upper() + " IN CATALOG", rows)

    def show_notes(self, heading, notes, demo=False):
        rows = []
        for i, note in enumerate(notes, 1):
            stamp = catalog.clock(note["start_ms"])
            if demo:
                name = ("Pause and resume", "Skip ahead", "Subtitles")[i - 1]
            else:
                name = catalog.category(note) or ("Fact " + str(i))
            text = title.words(note, self.unchecked)
            credit = title.credit(note)
            foot = ("Source   /   " + credit) if credit else ("Sample only" if demo else self.source)
            preview = " ".join(title.card_lines(text, width=32, limit=5))
            rows.append(Row(name, stamp, ("PREVIEW" if demo else "FACT " + str(i)) + "    /    " + stamp,
                            preview, foot, "read", title.full_note(note, text)))
        self.push(heading, "SAMPLE TIMELINE" if demo else "TIMELINE    /    SELECT TO READ IN FULL", rows)


if __name__ == "__main__":
    window = Browser("Factrack.xml", xbmcaddon.Addon().getAddonInfo("path"), "Default", "1080i")
    window.doModal()
    del window
