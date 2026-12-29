"""Walk the whole product in a real browser against the fake world and save screenshots.

    python tests/e2e/run_e2e.py /tmp/factrack-e2e  [screenshots go to <dir>/shots]
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import uvicorn
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from factrack import logs  # noqa: E402
from factrack.compile import compile_track  # noqa: E402
from factrack.config import Store  # noqa: E402
from factrack.render import to_srt  # noqa: E402
from factrack.service import Service  # noqa: E402
from factrack.srt import read_srt  # noqa: E402
from factrack.validate import validate_track  # noqa: E402
from factrack.web.app import create_app  # noqa: E402
from world import FakeAI, World, make_media  # noqa: E402

PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"


def until(page, js: str, arg=None, timeout_s: float = 30) -> None:
    """page.wait_for_function, without the eval() the pages' own rules (Content-Security-Policy) refuse."""
    end = time.monotonic() + timeout_s
    while not page.evaluate(js, arg):
        assert time.monotonic() < end, f"never true: {js}"
        page.wait_for_timeout(50)


def find_subtitles_check(video: Path) -> bool:
    from factrack.media import find_subtitles
    _, where = find_subtitles(video)
    return "inside the video" in where


def wait_until(ok, what, seconds=10):
    end = time.time() + seconds
    while not ok():
        if time.time() > end:
            raise AssertionError(what() if callable(what) else what)
        time.sleep(0.1)


def open_facts(page):
    """Facts are a list to read; the editor for one opens on request (or by itself when it needs checking)."""
    expect(page.locator("#expand")).to_be_visible()
    if page.locator("#expand").inner_text() == "Open all":
        page.locator("#expand").click()
    expect(page.locator("#expand")).to_have_text("Close all")


def check_posters(browser):
    """A title shows its poster; one without artwork keeps the plain tile, and neither is asked for again on a redraw."""
    page = browser.new_page(viewport={"width": 390, "height": 844})
    asked = []
    page.on("request", lambda r: asked.append(r.url) if "/poster" in r.url else None)
    page.goto(BASE + "/")
    art = page.locator("tr.art", has_text="The Lighthouse Keeper")
    bare = page.locator("tr.art", has_text="Fogbound")
    expect(art.locator(".poster img.in")).to_have_count(1)
    bare.scroll_into_view_if_needed()
    expect(bare.locator(".poster")).to_be_visible()
    expect(bare.locator(".poster img")).to_have_count(0)
    page.wait_for_load_state("networkidle")
    before = len(asked)
    page.evaluate("render()")
    expect(art.locator(".poster img.in")).to_have_count(1)
    expect(bare.locator(".poster img")).to_have_count(0)
    page.wait_for_timeout(300)
    assert before == len(set(asked)) == len(asked), asked
    art.locator(".toposter").click()
    expect(page.locator("#art .poster img.in")).to_have_count(1)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.close()


def check_library_place(browser):
    """A show opens from the keyboard; coming back from a title keeps the search, the open show and the place; and a
    search that finds nothing in one tab offers the rest of the library."""
    page = browser.new_page(viewport={"width": 390, "height": 700})
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    episodes = [{"rating_key": f"e{i}", "track_key": f"tv/tt1/s01e{i:02}", "kind": "episode", "show_title": "Harbour Watch",
                 "season": 1, "episode": i, "title": f"Night {i}", "label": f"Harbour Watch S01E{i:02} · Night {i}",
                 "state": {"status": "no-subs", "message": f"No English text subtitles found for {i}.mkv. Add one."},
                 "extra": {"library": "TV"}, "poster": None} for i in range(1, 31)]
    film = {"rating_key": "101", "track_key": "movies/tt9000001", "kind": "movie", "title": "Fogbound", "label": "Fogbound (2001)",
            "year": 2001, "state": {}, "extra": {"library": "Films"}, "poster": None}
    page.route("**/api/ui/items?*", lambda r: r.fulfill(json={"items": episodes + [film], "queue": 0, "current": None, "media_errors": []}))
    page.goto(BASE + "/")
    toggle = page.locator(".showtoggle")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    toggle.focus()
    page.keyboard.press("Enter")
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(page.locator(".eps tbody tr")).to_have_count(30)
    expect(page.locator(".eps")).not_to_contain_text("No English text")  # the pill and the button say it
    page.locator(".eps .t a", has_text="Night 20").scroll_into_view_if_needed()
    y = page.evaluate("scrollY")
    assert y > 500
    page.locator(".eps .t a", has_text="Night 20").click()
    page.wait_for_url("**/title/e20")
    page.go_back()
    expect(page.locator(".eps tbody tr")).to_have_count(30)
    until(page, "y => Math.abs(scrollY - y) < 40", arg=y)
    tv = page.locator("#libtabs").get_by_role("button", name="TV")
    tv.focus()
    tv.press("Enter")
    expect(tv).to_have_attribute("aria-pressed", "true")
    expect(tv).to_be_focused()
    page.locator("#q").fill("fogbound")
    page.get_by_role("button", name="Show 1 in the whole library").click()
    expect(page.locator("#groups")).to_contain_text("Fogbound (2001)")
    page.locator("#q").fill("nowhere")
    page.get_by_role("button", name="Clear search").click()
    expect(page.locator("#q")).to_have_value("")
    page.goto(BASE + "/api/docs")
    expect(page.locator(".api-call").first).to_be_visible()
    page.locator(".api-call", has_text="/healthz").locator("> summary").click()
    page.locator(".api-call", has_text="/healthz").get_by_role("button", name="Try it").click()
    expect(page.locator(".api-out").filter(has_text="200")).to_be_visible()
    assert not errors, errors
    page.close()


def check_fact_list(browser):
    """A checked fact reads as one line and opens to its editor; one that waits for a check is open already."""
    page = browser.new_page(viewport={"width": 390, "height": 844})
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    notes = [{"id": f"f{i}", "text": f"Fact number {i}.", "start_ms": i * 60000, "duration_ms": 8000, "origin": "human",
              "reviewed": i != 3, "sources": [{"name": "Wikipedia: Harbour", "url": "https://example.com", "quote": "q"}]}
             for i in range(1, 4)]
    data = {"label": "Harbour", "app": "Plex", "send_label": "Send to Plex", "state": {}, "track_key": "movies/tt9000001",
            "track_rev": "r", "levels": {"medium": ["f1", "f3"]}, "choice": {"source": "both", "level": "medium"},
            "from": {"f1": "community", "f2": "community", "f3": "yours"}, "track": {"notes": notes, "rejected": []}}
    page.route("**/api/ui/items/101", lambda r: r.fulfill(json=data))
    page.route("**/api/ui/items/101/subtitles", lambda r: r.fulfill(json=[]))
    page.goto(BASE + "/title/101")
    expect(page).to_have_title("Harbour · Factrack")
    # The note names the button that is on the page.
    expect(page.locator("#get")).to_be_visible()
    expect(page.locator("#watch-note")).to_contain_text("until you press Get facts")
    expect(page.locator(".note.brief")).to_have_count(2)
    expect(page.locator("#note-1")).to_contain_text("Skipped at Medium")
    expect(page.locator("#note-1")).to_contain_text("Proof: Wikipedia: Harbour")
    expect(page.locator("[data-text]")).to_have_count(1)
    expect(page.locator("[data-text='2']")).to_be_visible()
    page.get_by_role("button", name="Open the fact at 1:00").click()
    expect(page.locator("[data-text='0']")).to_have_value("Fact number 1.")
    expect(page.get_by_role("button", name="Close the fact at 1:00")).to_be_focused()
    page.locator("[data-text='0']").fill("Changed here.")
    page.get_by_role("button", name="Close the fact at 1:00").click()
    expect(page.locator("#note-0")).to_contain_text("Changed here.")  # closing keeps the edit
    expect(page.locator("#savebar")).to_be_visible()
    open_facts(page)
    expect(page.locator("[data-text]")).to_have_count(3)
    page.locator("#expand").click()
    expect(page.locator(".note.brief")).to_have_count(3)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    assert not errors, errors
    page.close()


def check_setup_choices(page):
    # The folder fixture has one title. Hold the community list while the user
    # tabs into the list, then check focus and the exact request it will send.
    held, jobs = [], []
    page.route("**/api/ui/community-matches?*", lambda route: held.append(route), times=1)
    page.locator("#next-3").click()
    expect(page.locator("#try-results")).to_contain_text("Heat")
    button = page.locator("[data-try]").first
    button.focus()
    expect(button).to_be_focused()
    assert held
    held[0].fulfill(json={"matches": {"movies/tt0113277": [{"source": 0, "notes": 61}]},
                          "sources": [{"name": "Film club", "state": "current"}], "suggestions": []})
    expect(page.locator("[data-community]")).to_be_focused()
    expect(button).to_contain_text("Free")
    expect(page.locator("#try-results")).to_contain_text("Film club · 61 facts")
    expect(page.locator("#step-count")).to_have_text("Step 5 of 5")

    def record(route):
        jobs.append(route.request.url)
        route.fulfill(status=503, json={"detail": "Try later"})

    page.route("**/api/ui/items/*/run*", record)
    button.evaluate("(el) => { el.click(); el.click(); }")
    expect(page.locator("#try-msg")).to_have_text("Try later")
    assert len(jobs) == 1 and jobs[0].endswith("/run?community=true")
    page.locator("#try-q").fill("no results")
    expect(page.locator("#try-results")).to_contain_text("No titles match")
    page.route("**/api/ui/items?*", lambda r: r.fulfill(json={"items": [
        {"label": "Heat", "rating_key": "1", "track_key": "movies/tt0113277", "state": {"status": "ready"},
         "extra": {"library": "VeryLongName" * 8}},
        {"label": "Unknown", "rating_key": "2", "source": "files", "track_key": None, "state": {}, "extra": {}}
    ]}), times=1)
    page.route("**/api/ui/items/1", lambda r: r.fulfill(json={
        "state": {"status": "ready"}, "track": {"notes": [{"start_ms": 12000, "text": "A saved fact"}]}}))
    page.locator("#try-q").fill("")
    expect(page.locator("#try-results")).to_contain_text("Fix match")
    expect(page.locator("[data-try]")).to_have_count(1)
    page.get_by_role("button", name="Preview facts").click()
    expect(page.locator("#try-notes")).to_contain_text("1 fact")
    expect(page.locator("#try-notes")).to_contain_text("A saved fact")
    assert len(jobs) == 1
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")


def check_folder_restart(browser, root: Path):
    """A saved folder survives a restart before Finish. The in-memory catalog starts empty."""
    with tempfile.TemporaryDirectory(dir=root) as tmp, socket.socket() as sock:
        config, media = Path(tmp) / "config", Path(tmp) / "media"
        movie = media / "Heat (1995) {imdb-tt0113277}" / "Heat.mkv"
        movie.parent.mkdir(parents=True)
        movie.write_bytes(b"fixture")
        Store(config).update_settings(media_roots=[str(media)], media_folders=[str(media)],
                                      community_enabled=False, ai_provider="none")
        store = Store(config)
        service = Service(store, http_transport=httpx.MockTransport(World().web))
        assert not service.items and not store.settings.setup_complete
        app = create_app(store, service, background=False)
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        page = browser.new_page(viewport={"width": 320, "height": 780})
        try:
            wait_until(lambda: server.started, "folder fixture did not start")
            url = f"http://127.0.0.1:{sock.getsockname()[1]}"
            page.goto(url + "/")
            page.locator("#next-0").click()
            expect(page.locator("#libs")).to_contain_text("1 title in")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            assert page.locator("#next-1").evaluate("e => e.getBoundingClientRect().right <= innerWidth")
            page.locator("section[data-s='1'] [data-back]").click()
            page.route("**/api/ui/settings", lambda r: r.fulfill(status=503, json={"detail": "Busy"}), times=1)
            page.get_by_role("button", name="Change folders").click()
            expect(page.locator("[data-x=save]")).to_be_disabled()
            page.locator("[data-x=retry]").click()
            expect(page.locator("[data-x=picked]")).to_contain_text(str(media))
            page.locator("[data-x=save]").click()
            page.locator("#next-1").click()
            page.get_by_text("Gemini (Google)").click()
            page.locator("#ai-key").fill("discard-this-example")
            page.get_by_text("Community facts only").click()
            page.locator("#next-2").click()
            check_setup_choices(page)
            assert store.settings.ai_provider == "none" and not store.settings.ai_api_key
            expect(page.locator("#try-results")).to_contain_text("Heat")
            assert not store.settings.setup_complete
            page.locator("#pw-new").fill("example-password")
            page.route("**/api/ui/setup/finish", lambda r: r.fulfill(status=503, json={"detail": "Busy"}), times=1)
            page.locator("#finish").click()
            expect(page.locator("#finish-msg")).to_contain_text("Busy")
            assert store.settings.ui_password_hash and not store.settings.setup_complete
            page.locator("#finish").click()
            page.wait_for_url(url + "/#check")
            assert store.settings.setup_complete and store.settings.notes_spoilers is False
            # An owner may have configured the two discovery schedules independently in Settings.
            store.update_settings(nightly_scan=False, auto_new_media=True, notes_level="maximalist")
            page.goto(url + "/setup")
            for n in range(3):
                page.locator(f"#next-{n}").click()
            expect(page.locator(".step.on h1")).to_be_focused()
            expect(page.get_by_label("How many facts")).to_have_value("maximalist")
            expect(page.locator("#set")).to_be_disabled()
            page.locator("#next-3").click()
            expect(page.locator("#finish")).to_be_visible()
            assert store.settings.notes_level == "maximalist"
            assert not store.settings.nightly_scan and store.settings.auto_new_media
        finally:
            page.close()
            server.should_exit = True
            thread.join(10)
            assert not thread.is_alive()


def check_first_day(browser, root: Path):
    """Someone's first day with plain folders: names still being looked up, a password they can read, Enter in every box."""
    known = threading.Event()

    def web(request):
        if "wikidata" not in request.url.host:
            return httpx.Response(404)
        known.wait(30)
        if request.url.params["action"] == "wbsearchentities":
            return httpx.Response(200, json={"search": [{"id": "Q1", "label": "Skyfall"}]})
        claim = lambda v: [{"mainsnak": {"datavalue": {"value": v}}}]  # noqa: E731
        return httpx.Response(200, json={"entities": {"Q1": {
            "labels": {"en": {"value": "Skyfall"}}, "descriptions": {"en": {"value": "2012 film by Sam Mendes"}},
            "claims": {"P345": claim("tt1074638"), "P577": claim({"time": "+2012-10-23T00:00:00Z"})}}}})

    with tempfile.TemporaryDirectory(dir=root) as tmp, socket.socket() as sock:
        media = Path(tmp) / "media"
        movie = media / "Skyfall (2012)" / "Skyfall (2012).mkv"
        movie.parent.mkdir(parents=True)
        movie.write_bytes(b"fixture")
        store = Store(Path(tmp) / "config")
        store.update_settings(media_roots=[str(media)], media_folders=[str(media)], ai_provider="none")
        service = Service(store, http_transport=httpx.MockTransport(web))
        service.library_communities = lambda wanted: {
            "matches": {k: [{"source": 0, "notes": 12}] for k in wanted if k == "movies/tt1074638"},
            "sources": [{"name": "cmgfender/factrack", "state": "current"}]}
        app = create_app(store, service, background=False)
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        errors, finished = [], []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("request", lambda r: finished.append(r.url) if "/setup/finish" in r.url else None)
        try:
            wait_until(lambda: server.started, "first day fixture did not start")
            url = f"http://127.0.0.1:{sock.getsockname()[1]}"
            page.goto(url + "/")
            other = browser.new_page()
            other.goto(url + "/setup")
            other.get_by_role("button", name="Change folders").or_(other.locator("input[value=jellyfin]")).first.wait_for()
            if not other.locator("input[value=jellyfin]").is_visible():
                other.get_by_role("button", name="Change folders").click()
            other.locator("input[value=jellyfin]").check()
            other.locator("[data-x=url]").fill("http://127.0.0.1:9")
            other.locator("[data-x=url]").press("Enter")
            expect(other.locator("[data-x=msg]")).to_be_visible()
            other.close()
            page.locator("#next-0").click()
            expect(page.locator("#libs")).to_contain_text("1 title in")
            for n in (1, 2, 3):
                page.locator(f"#next-{n}").click()
            # While the name is looked up: say so, and still offer to add its facts.
            expect(page.locator("#try-community")).to_contain_text("Looking up 1 title by name")
            expect(page.locator("#try-results")).to_contain_text("Looking up this title")
            expect(page.locator("#add-all-row")).to_contain_text("as it's found")
            expect(page.locator("#add-all")).to_be_checked()
            # The Library says the same, and offers no fix for what isn't broken.
            library = browser.new_page(viewport={"width": 390, "height": 844})
            library.goto(url + "/")
            store.update_settings(setup_complete=True)
            library.goto(url + "/")
            expect(library.locator("#groups .pill")).to_have_text("Looking up")
            expect(library.locator("#groups")).not_to_contain_text("Fix match")
            store.update_settings(setup_complete=False)
            known.set()
            expect(page.locator("#try-results [data-community]")).to_be_visible(timeout=15000)  # without searching again
            expect(page.locator("#add-all-row")).to_contain_text("Add facts to 1 matching title")
            expect(library.locator("#groups .pill")).to_have_text("Available to add", timeout=15000)
            library.close()
            box = page.locator("#pw-new")
            box.fill("example-password")
            expect(box).to_have_attribute("type", "password")
            page.get_by_role("button", name="Show password").click()
            expect(box).to_have_attribute("type", "text")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            page.get_by_role("button", name="Hide password").click()
            expect(box).to_have_attribute("type", "password")
            box.press("Enter")
            page.wait_for_url(url + "/#check")
            assert store.settings.ui_password_hash and len(finished) == 1 and finished[0].endswith("add_facts=true")
            # Settings: Enter sets the password there too, and a short one says why not.
            page.goto(url + "/settings")
            expect(page.locator("#pw-save")).to_have_text("Change password")
            page.locator("#pw-new").fill("short")
            page.locator("#pw-new").press("Enter")
            expect(page.locator("#pw-msg")).to_contain_text("at least 8 characters")
            # The same file, not recognised: Enter in Fix match searches.
            key = next(iter(service.items))
            # The address for Radarr and the others is too long to select on a phone; Telegram has no address to ask for.
            page.locator("#other-apps > summary").click()
            copy = page.get_by_role("button", name="Copy Address for other apps")
            copy.click()
            expect(copy).to_have_text("Copied")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            page.evaluate("location.hash = 'notify'")  # opens Advanced settings, where it is
            page.locator("#notify-kind").select_option("telegram")
            page.locator("#notify-token").press("Enter")
            expect(page.locator("#notify-msg")).to_contain_text("BotFather")
            page.goto(f"{url}/title/{key}")
            for scheme in ("light", "dark"):  # the buttons that turn facts on in Plex, wherever they are shown
                page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
                for name in ("facts", "dialogue"):
                    assert readable(page.locator(f"#turn-on [data-track={name}]")) >= 4.5, (scheme, name)
            with page.expect_request("**/api/ui/lookup?*"):
                page.locator("#fix-q").press("Enter")
            # Nothing in the library: no count to choose. A show nobody could match has nothing to get.
            page.route("**/api/ui/items?*", lambda r: r.fulfill(json={"items": [], "queue": 0}))
            page.goto(url + "/")
            expect(page.locator("#catalog-info")).to_contain_text("No titles to match yet")
            page.unroute("**/api/ui/items?*")
            episodes = [{"rating_key": str(n), "kind": "episode", "title": f"Part {n}", "label": f"Lost Tapes {n}", "source": "files",
                         "show_title": "Lost Tapes", "season": 1, "episode": n, "track_key": None, "lookup": "not-found",
                         "state": {}, "extra": {}} for n in (1, 2)]
            page.route("**/api/ui/items?*", lambda r: r.fulfill(json={"items": episodes, "queue": 0}))
            page.goto(url + "/")
            expect(page.locator(".showhead")).to_contain_text("Lost Tapes")
            expect(page.locator("[data-show-run]")).to_have_count(0)
            assert not errors, errors
        finally:
            known.set()
            page.close()
            server.should_exit = True
            thread.join(10)


def check_library_filters(browser, shots):
    """First visit without any saved filters. Browsing should never run a job."""
    page = browser.new_page(viewport={"width": 1140, "height": 820}, color_scheme="dark")
    page.set_default_timeout(6000)
    jobs, errors = [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("request", lambda r: jobs.append(r.url) if r.method == "POST" else None)

    def item(key, title, status, show=None):
        state = {"status": status}
        if status == "ready":
            state["notes"] = 16
        return {"rating_key": str(key), "kind": "episode" if show else "movie", "track_key": f"key{key}",
                "label": title, "title": title, "extra": {}, "state": state, "show_title": show,
                "season": 1, "episode": key, "app": "Plex"}

    movies = [item(1, "Between the Stars", "new"), item(2, "Home in June", "ready"),
              item(3, "Distant Lights", "no-subs"), item(4, "Northern Shores", "missing"),
              item(5, "Only on our server", "ready"), item(6, "Pilot", "new", "The Crossing"),
              item(7, "The Long Walk", "new", "The Crossing")]
    sources = [{"name": "Cinema Club", "state": "current"}, {"name": "Film Society", "state": "current"}]
    a, b = {"source": 0, "notes": 42, "tier": "gold"}, {"source": 1, "notes": 20}
    catalog = {"sources": sources, "matches": {"key1": [a, b], "key2": [a], "key3": [a],
                                             "key4": [b], "key6": [b]}}
    page.route("**/api/ui/items?*", lambda r: r.fulfill(json={"items": movies}))
    page.route("**/api/ui/community-matches", lambda r: r.fulfill(json=catalog))
    page.goto(BASE + "/")
    expect(page.locator("#counts strong")).to_have_text(["7", "5", "3", "2"])
    expect(page.locator("#groups")).to_contain_text("No community match")
    expect(page.locator("#groups")).to_contain_text("1 community match")
    expect(page.locator("#groups")).to_contain_text("Cinema Club · 42 facts")
    expect(page.locator("#groups")).to_contain_text("Film Society · 20 facts")
    expect(page.locator("#catalog-info")).to_contain_text("1 of 5 community matches ready")
    page.screenshot(path=str(shots / "07-first-communities.png"), full_page=True)
    page.locator("#counts [data-f=available]").click()
    expect(page.locator("#groups tbody tr")).to_have_count(3)
    expect(page.locator("#groups button[data-community]")).to_have_count(3)
    page.locator("#community").select_option("1")
    page.locator("#q").fill("Crossing")
    expect(page.locator("#groups tbody tr")).to_have_count(1)
    expect(page.locator("#groups")).to_contain_text("Pilot")
    expect(page.locator("#groups")).not_to_contain_text("The Long Walk")
    page.locator("#clear-filters").click()
    page.locator("#community").select_option("0")
    expect(page.locator("#counts strong")).to_have_text(["3", "3", "1", "1"])
    page.locator("#subtitle-gaps").click()
    expect(page.locator("#groups tbody tr")).to_have_count(1)
    expect(page.locator("#groups")).to_contain_text("Distant Lights")
    page.locator("#clear-filters").click()
    page.set_viewport_size({"width": 360, "height": 800})
    page.locator("#counts [data-f=available]").click()
    page.screenshot(path=str(shots / "07-community-phone.png"), full_page=True)
    expect(page.locator("#groups button[data-community]").first).to_be_in_viewport()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.locator("#filter-toggle").click()
    expect(page.locator("#community")).to_be_visible()
    page.locator("#filter-toggle").click()
    expect(page.locator("#community")).to_be_hidden()
    assert not jobs

    def community_only(route):
        assert route.request.url.endswith("/api/ui/items/1/run?community=true")
        movies[0]["state"] = {"status": "ready", "notes": 13}
        route.fulfill(json=movies[0]["state"])

    page.route("**/api/ui/items/*/run?community=true", community_only)
    page.locator('#groups [data-run="1"]').click()
    expect(page.locator("#last-request")).to_contain_text("Between the Stars")
    expect(page.locator("#last-request")).to_contain_text("ready")
    expect(page.locator('#groups [data-run="1"]')).to_have_count(0)
    page.locator("#last-request button").click()
    expect(page.locator("#last-request")).to_be_hidden()
    assert len(jobs) == 1 and jobs.pop().endswith("?community=true")
    page.locator("#clear-filters").click()
    # A subtitle request inside Community matches must never include unrelated titles.
    movies.append(item(8, "Unlisted Movie", "no-subs"))
    page.reload()
    expect(page.locator("#subtitle-gaps")).to_have_text("2 need subtitles")
    page.locator("#counts [data-f=community]").click()
    expect(page.locator("#subtitle-gaps")).to_have_text("1 match needs subtitles")
    page.locator("#subtitle-gaps").click()
    expect(page.locator("#groups tbody tr")).to_have_count(1)
    expect(page.locator("#groups")).to_contain_text("Distant Lights")
    expect(page.locator("#groups")).not_to_contain_text("Unlisted Movie")
    expect(page.locator("#groups a", has_text="Subtitle help")).to_have_count(1)
    page.screenshot(path=str(shots / "07-matched-subtitles.png"), full_page=True)
    page.reload()
    expect(page.locator("#more-status")).to_have_value("community-subs")
    expect(page.locator("#groups tbody tr")).to_have_count(1)
    page.locator("#subtitle-gaps").click()
    expect(page.locator("#counts [data-f=community]")).to_have_attribute("aria-pressed", "true")
    page.locator("#counts [data-f=ready]").click()
    expect(page.locator("#subtitle-gaps")).to_be_hidden()
    page.locator("#clear-filters").click()
    page.locator("#subtitle-gaps").click()
    expect(page.locator("#groups tbody tr")).to_have_count(2)
    expect(page.locator("#groups")).to_contain_text("Unlisted Movie")
    page.locator("#clear-filters").click()
    movies.pop()
    sources[0]["state"] = "cached"
    sources[1]["state"] = "unavailable"
    catalog["matches"] = {"key1": [a]}
    page.reload()
    expect(page.locator("#catalog-info")).to_contain_text("saved listings")
    expect(page.locator("#catalog-info")).to_contain_text("Couldn’t check Film Society")
    expect(page.locator("#groups")).not_to_contain_text("No community match")
    sources.clear()
    catalog["matches"] = {}
    page.reload()
    expect(page.locator("#catalog-info")).to_contain_text("No communities enabled")
    expect(page.locator("#counts [data-f=community]")).to_be_disabled()
    expect(page.locator("#groups")).to_contain_text("Only on our server")
    movies.clear()
    page.reload()
    expect(page.locator("#groups")).to_contain_text("No titles yet")
    assert not jobs and not errors, (jobs, errors)
    page.close()


def readable(button) -> float:
    """The contrast between a button's words and its own colour, as WCAG counts it."""
    return button.evaluate("""b => {
      const light = c => { const [r, g, b] = c.match(/[0-9.]+/g).map(v => v / 255)
        .map(v => v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4); return .2126 * r + .7152 * g + .0722 * b; };
      const s = getComputedStyle(b), [x, y] = [light(s.color), light(s.backgroundColor)].sort((p, q) => q - p);
      return (x + .05) / (y + .05); }""")


def check_library_jobs(browser, shots):
    """A preview never starts work. Keep failed, uncertain and successful outcomes distinct."""
    from urllib.parse import parse_qs, urlsplit

    page = browser.new_page(viewport={"width": 360, "height": 800})
    page.set_default_timeout(6000)
    errors, previews, commits, held = [], [], [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    items = []
    page.route("**/api/ui/items?*", lambda r: r.fulfill(json={"items": items}))
    page.route("**/api/ui/community-matches", lambda r: r.fulfill(json={"sources": [], "matches": {}}))
    result = {"titles": 1, "confirmation": "scope1", "ai_on": False, "provider": "none",
              "ai_most": 0, "ai_left": 10, "community_on": True}

    def run(route):
        params = parse_qs(urlsplit(route.request.url).query)
        if "preview" in params:
            previews.append(params)
            if len(previews) == 1:
                return route.abort()
            if len(previews) == 2:
                held.append(route)
                return
            return route.fulfill(json=result)
        commits.append(params)
        if len(commits) == 1:
            return route.fulfill(status=409, json={"detail": "Changed"})
        if len(commits) == 2:
            return route.fulfill(body="interrupted", content_type="application/json")
        route.fulfill(json={"queued": 1, "ai_left": 10})

    page.route("**/api/ui/run-missing*", run)
    page.route("**/api/ui/scan", lambda r: r.fulfill(json={"items": 1, "partial": True}))
    page.route("**/api/ui/scan", lambda r: r.abort(), times=1)
    page.goto(BASE + "/")
    message = page.locator("#job-status")
    scan = page.locator("#empty-scan")
    scan.click()
    expect(message).to_contain_text("Couldn’t finish")
    expect(scan).to_be_enabled()
    name = "Rock & Roll + Encore"
    items.append({"rating_key": "101", "track_key": "x", "kind": "episode", "show_title": name,
                  "season": 1, "episode": 1, "title": "Pilot", "label": "Pilot", "state": {}, "extra": {}})
    scan.click()
    expect(message).to_contain_text("out of date")
    show = page.locator("[data-show-run]")
    show.click()
    expect(message).to_contain_text("Nothing was queued")
    with page.expect_request("**/api/ui/run-missing*"):
        show.evaluate("b => { b.click(); b.click(); }")
    expect(show).to_be_disabled()
    for _ in range(60):
        if held:
            break
        page.wait_for_timeout(50)
    assert len(previews) == 2 and not commits and held
    held[0].fulfill(json=result)
    dialog = page.locator("#costwarn")
    expect(dialog).to_contain_text(name)
    expect(dialog).to_contain_text("This is free")
    page.keyboard.press("Escape")
    expect(show).to_be_enabled()
    assert not commits
    for outcome in ("Review the request again", "Check In progress", "Free"):
        show.click()
        page.locator("#cw-go").click()
        expect(message).to_contain_text(outcome)
        expect(show).to_be_enabled()
    assert commits == [{"show": [name], "library": ["TV shows"], "confirmation": ["scope1"]}] * 3
    result.update(ai_on=True, provider="ollama", ai_left=0)
    page.locator("#lib-actions summary").click()
    page.locator("#run-missing").click()
    expect(dialog).to_contain_text("reached a usage limit")
    expect(page.locator("#cw-go")).to_have_text("Get community facts")
    page.screenshot(path=str(shots / "16-limit-reached.png"))
    page.keyboard.press("Escape")
    result.update(ai_left=None, ai_most=1)
    page.locator("#lib-actions summary").click()
    page.locator("#run-missing").click()
    expect(dialog).to_contain_text("no daily or monthly limit")
    expect(dialog).to_contain_text("may charge")
    expect(dialog.locator("[value=cancel]")).to_be_focused()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    for scheme in ("light", "dark"):  # (the red button had red words on it: it looked empty)
        page.emulate_media(color_scheme=scheme)
        page.wait_for_timeout(250)
        assert readable(page.locator("#cw-go")) >= 4.5, scheme
    page.screenshot(path=str(shots / "16-no-limits.png"))
    page.keyboard.press("Enter")
    expect(dialog).to_be_hidden()
    stop = page.locator("#stop-ai")
    expect(stop).to_be_hidden()
    waiting = [2]
    page.route("**/api/ui/items?*", lambda r: r.fulfill(json={"items": items, "queue": 3, "ai_waiting": waiting[0]}))
    page.route("**/api/ui/stop-ai", lambda r: waiting.clear() or waiting.append(0) or r.fulfill(
        json={"stopped": 2, "by_itself": True}))
    page.route("**/api/ui/stop-ai", lambda r: r.abort(), times=1)
    page.reload()
    stop.click()
    expect(message).to_contain_text("Couldn’t stop the AI")
    stop.click()
    expect(message).to_contain_text("The AI stops after the title it’s on")
    expect(message.locator("a")).to_have_attribute("href", "/settings#ai")
    expect(stop).to_be_hidden()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    assert len(commits) == 3 and not errors, (commits, errors)
    page.close()


def check_keeping_the_place(browser):
    """The Library is drawn again every few seconds while a job runs, and links into Settings stop below the top bar."""
    from urllib.parse import parse_qs, urlsplit

    page = browser.new_page(viewport={"width": 1100, "height": 800})
    page.set_default_timeout(5_000)
    page.goto(BASE + "/settings")
    for width in (320, 390, 1100):
        page.set_viewport_size({"width": width, "height": 800})
        for name in ("doctor", "amount", "ai", "community", "advanced", "notify"):
            page.goto(BASE + "/watch")
            page.goto(BASE + "/settings#" + name)
            page.wait_for_timeout(250)
            top, bar = page.evaluate("""id => [document.getElementById(id).getBoundingClientRect().top,
                document.querySelector(".top").getBoundingClientRect().bottom]""", name)
            assert bar <= top < 800, f"#{name} is behind the top bar at {width} px: {top} < {bar}"
        # (measured, as the bar can wrap; large text makes it higher still)
        page.add_style_tag(content=".top { padding-bottom: 60px !important }")
        until(page, """() => getComputedStyle(document.documentElement).scrollPaddingTop
            === document.querySelector(".top").offsetHeight + 14 + 'px'""")

    def episode(key, library, n, series="tt1"):
        return {"rating_key": key, "track_key": f"tv/{series}/s01e{n:02}", "kind": "episode", "show_title": "The Crossing", "season": 1,
                "episode": n, "title": f"Part {n}", "label": f"Part {n}", "state": {}, "extra": {"library": library}}
    items = [episode("1", "TV", 1), episode("2", "TV", 2), episode("3", "TV 4K", 1), episode("4", "TV", 1, "tt9")]
    page.route("**/api/ui/community-matches", lambda r: r.fulfill(json={"sources": [], "matches": {}}))
    page.route("**/api/ui/items?*", lambda r: r.fulfill(json={"items": items, "queue": 0}))
    asked = []
    page.route("**/api/ui/run-missing*", lambda r: asked.append(parse_qs(urlsplit(r.request.url).query)) or r.abort())
    page.route("**/api/ui/items/*/run*", lambda r: asked.append(r.request.url) or r.fulfill(json={"status": "queued"}))
    page.goto(BASE + "/")
    # The same show in two libraries, and a remake with the same name: each keeps its own episodes, and gets facts by itself.
    expect(page.locator(".show")).to_have_count(3)
    page.locator(".showtoggle").first.click()
    expect(page.locator(".show .eps tr td.t")).to_have_count(2)
    expect(page.locator(".show.open")).to_have_count(1)
    for library, series in (("TV 4K", "tt1"), ("TV", "tt9")):
        page.locator(f"[data-show-run][data-library='{library}'][data-series='{series}']").click()
        expect(page.locator("#job-status")).to_contain_text("Nothing was queued")
        assert asked.pop() == {"preview": ["true"], "show": ["The Crossing"], "library": [library], "series": [series]}
        assert not asked
    # The keyboard stays on the control it was on.
    for control in ("[data-tab='TV']", "[data-run='2']", ".show:nth-of-type(1) .showtoggle", "[data-f='ready']"):
        page.locator(control).first.focus()
        page.evaluate("render()")
        expect(page.locator(control).first).to_be_focused()
    # A click counts when the list is drawn again between the press and the release.
    asked.clear()
    page.on("dialog", lambda d: d.accept())  # (the AI is asked about first)
    page.locator("[data-run='2']").hover()
    page.mouse.down()
    page.evaluate("void load()")
    page.wait_for_timeout(300)
    page.mouse.up()
    expect(page.locator("#last-request")).to_be_visible()
    assert len(asked) == 1 and "/items/2/run" in asked[0], asked
    page.locator("#q").fill("nothing like it")
    expect(page.locator("#groups .empty")).to_be_visible()
    # The server is still reading the library after a start: said so, not called a failure.
    page.route("**/api/ui/items?*", lambda r: r.fulfill(status=503, json={"detail": "Still reading your libraries."}))
    page.reload()
    expect(page.locator("#mediaerr")).to_contain_text("Still reading your libraries.")
    expect(page.locator("#mediaerr")).not_to_contain_text("Couldn’t")
    page.route("**/api/ui/items?*", lambda r: r.abort())
    page.reload()
    expect(page.locator("#mediaerr")).to_contain_text("Couldn’t load the library")
    expect(page.locator("#summary")).to_have_text("")
    page.unroute("**/api/ui/items?*")
    page.route("**/api/ui/items?*", lambda r: r.fulfill(json={"items": items, "queue": 0}))
    page.get_by_role("button", name="Try again").click()
    expect(page.locator(".show")).to_have_count(3)
    expect(page.locator("#mediaerr")).to_be_hidden()
    page.close()


def check_first_open(browser, root, shots):
    """Exercise first paint with a pending scan, then browse a large library without opening any files."""
    from factrack.plex import PlexItem
    with tempfile.TemporaryDirectory(dir=root) as tmp, socket.socket() as sock:
        store = Store(tmp)
        store.update_settings(setup_complete=True, community_enabled=False)
        service = Service(store)
        rows = {}
        for i in range(15065):
            movie = i < 1500
            rows[str(i)] = PlexItem(str(i), f"Title {i}", 2001, "movie" if movie else "episode",
                                    [f"/media/unused/{i}.mkv"], imdb=f"tt{i:07}" if movie else None,
                                    show_title=None if movie else f"Series {i // 45}",
                                    show_imdb=None if movie else f"tt{i // 45:07}",
                                    season=None if movie else 1, episode=None if movie else 1 + i % 45)

        release = threading.Event()

        def scan():
            assert release.wait(20)
            service.items = rows

        service.scan = scan
        app = create_app(store, service, background=False)
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        errors = []
        page = browser.new_page(viewport={"width": 390, "height": 844}, locale="en-US")
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        try:
            wait_until(lambda: server.started, "large library fixture did not start")
            address = f"http://127.0.0.1:{sock.getsockname()[1]}/"
            with page.expect_request("**/api/ui/items?*compact=true*"):
                page.goto(address, wait_until="domcontentloaded", timeout=8000)
            expect(page.get_by_role("heading", name="Library", exact=True)).to_be_visible()
            expect(page.locator("#groups")).to_contain_text("Reading your library")
            assert not service.items
            page.locator("#q").fill("Title 15064")
            release.set()
            expect(page.locator("#groups tbody tr")).to_have_count(1, timeout=12000)
            expect(page.locator("#groups")).to_contain_text("Title 15064")
            page.locator("#clear-filters").click()
            expect(page.locator("#counts strong").first).to_have_text("15,065")
            expect(page.locator("#groups tbody tr")).to_have_count(200)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            page.screenshot(path=str(shots / "13-large-library.png"))
            for width in (390, 1280):
                page.set_viewport_size({"width": width, "height": 844})
                page.reload(wait_until="domcontentloaded")
                expect(page.locator("#counts strong").first).to_have_text("15,065", timeout=12000)
                expect(page.locator("#groups tbody tr")).to_have_count(200)
                print("Library with 15,065 entries, width", width, "ms to rows", page.evaluate("Math.round(performance.now())"))
            # A dropped response can have good headers but an incomplete body.
            page.route("**/api/ui/items?*compact=true*", lambda route: route.fulfill(
                status=200, content_type="application/json", body='{"items":['), times=1)
            page.reload(wait_until="domcontentloaded")
            expect(page.locator("#mediaerr")).to_contain_text("Trying again")
            page.locator("#q").fill("Title 15064")
            expect(page.locator("#groups tbody tr")).to_have_count(1, timeout=20000)
            expect(page.locator("#groups")).to_contain_text("Title 15064")
            expect(page.locator("#mediaerr")).to_be_hidden()
            assert not errors and service.queue.empty(), errors
        finally:
            release.set()
            page.close()
            server.should_exit = True
            thread.join(5)


def check_settings_saves(browser, shots):
    """No writes to the test library. Exercise timeouts, invalid inputs and a delayed confirmation."""
    page = browser.new_page(viewport={"width": 360, "height": 800})
    errors, writes, held, passwords, dialogs = [], [], [], [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("dialog", lambda dialog: (dialogs.append(dialog.message), dialog.dismiss()))
    values = httpx.get(BASE + "/api/ui/settings").json()
    values.update(notes_level="maximalist", notes_spoilers=False, notes_categories=[],
                  ai_daily_limit=10, ai_monthly_limit=100, ai_when="ask", ui_password_set=True,
                  community_extra=[{"repo": "sample/notes", "enabled": True}])

    def settings(route):
        if route.request.method == "GET":
            return route.fulfill(json=values)
        body = route.request.post_data_json
        writes.append(body)
        if "schedule_hour" in body:
            held.append(route)
            return
        if "ai_monthly_limit" in body:
            values.update(body)  # The response is interrupted after the server commits.
            return route.fulfill(body="broken", content_type="application/json")
        if "ai_daily_limit" in body:
            values.update(body)
            return route.fulfill(json=values)
        route.fulfill(status=503, json={"detail": "Storage busy"})

    def password(route):
        passwords.append(route.request.post_data_json)
        route.fulfill(json={"ui_password_set": True})

    page.route("**/api/ui/settings", settings)
    page.route("**/api/ui/password", password)
    try:
        page.goto(BASE + "/settings")
        expect(page.locator("#settings-status")).to_have_text("Changes save as you go.")
        assert page.locator("[data-k]").evaluate_all("els => els.every(el => el.labels.length)")
        daily = page.get_by_label("Most titles the AI writes per day")
        for value in ("", "-1", "0.5"):
            daily.fill(value)
            daily.press("Tab")
            expect(daily).to_have_value("10")
            expect(page.locator("[data-save-for=ai_daily_limit]")).to_contain_text("Limit unchanged")
        assert not writes
        daily.fill("0")
        daily.press("Tab")
        expect(page.locator("[data-save-for=ai_daily_limit]")).to_have_text("Saved.")
        assert writes == [{"ai_daily_limit": 0}]

        amount = page.locator("[data-k=notes_level]")
        amount.select_option("medium")
        expect(amount).to_have_value("maximalist")
        expect(page.locator("#fill-row")).to_be_visible()
        expect(page.locator("[data-k=notes_set]")).to_be_disabled()
        for control, key in (("input[name=ai_when][value=new]", "ai_when"),
                             ("#cats input[value=goofs]", "notes_categories"),
                             ("[data-k=notes_spoilers]", "notes_spoilers")):
            page.locator(control).click()
            notice = page.locator(f"[data-save-for={key}]")
            expect(notice).to_contain_text("Storage busy")
            if key == "notes_categories":
                expect(page.locator(control)).to_be_checked()
            else:
                expect(page.locator(control)).not_to_be_checked()
        expect(page.locator("input[name=ai_when][value=ask]")).to_be_checked()
        page.locator("[data-save-for=notes_spoilers]").scroll_into_view_if_needed()
        page.screenshot(path=str(shots / "15-settings-save.png"))
        monthly = page.locator("[data-k=ai_monthly_limit]")
        monthly.fill("25")
        monthly.press("Tab")
        expect(page.locator("[data-save-for=ai_monthly_limit]")).to_contain_text("Save interrupted")
        expect(monthly).to_have_value("25")
        expect(page.locator("[data-save-for=notes_spoilers]")).to_be_visible()
        page.locator("#pw-cur").fill("current-example")
        page.locator("#pw-save").click()
        expect(page.locator("#pw-new")).to_be_focused()
        expect(page.locator("#pw-msg")).to_contain_text("Nothing changed")
        page.locator("#pw-remove").click()
        assert len(dialogs) == 1 and not passwords
        page.locator("#pw-new").fill("new-example")
        page.locator("#pw-save").click()
        expect(page.locator("#pw-msg")).to_contain_text("Password saved")
        assert len(passwords) == 1 and passwords[0]["new"] == "new-example"
        page.locator("#advanced > summary").click()
        page.locator("[data-x-del]").click()
        expect(page.locator("[data-save-for=community_extra]")).to_contain_text("Storage busy")
        expect(page.locator("[data-x-repo]")).to_have_value("sample/notes")
        with page.expect_request("**/api/ui/settings"):
            page.locator("#sched-hour").select_option("17")
        daily.fill("7")
        daily.press("Tab")
        expect(daily).to_be_disabled()
        assert writes[-1] == {"schedule_hour": 17} and len(held) == 1
        values.update(writes[-1])
        held[0].fulfill(json=values)
        expect(daily).to_be_enabled()
        assert writes[-1] == {"ai_daily_limit": 7}
        expect(page.locator("#sched-hour")).to_have_value("17")
        assert not errors, errors
    finally:
        page.close()


def check_settings_updates(browser, shots):
    """An older dismissal must not hide a new release or a failed settings read."""
    from factrack.web.updates import HIGHLIGHTS
    latest = HIGHLIGHTS[0][0]
    errors = []
    page = browser.new_page(viewport={"width": 390, "height": 844})
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    try:
        page.goto(BASE + "/settings")
        card = page.locator("#whatsnew")
        expect(page.locator("#settings-status")).to_have_text("Changes save as you go.")
        expect(card).to_be_hidden()  # this server was set up with the latest release: nothing older to catch up on
        page.evaluate("localStorage.setItem('factrack-wn', '0.4.0')")
        page.reload()
        expect(card).to_be_visible()
        expect(card.locator("h2")).to_contain_text(latest)
        expect(page.locator("#settings-status")).to_have_text("Changes save as you go.")
        for width in (320, 390):
            page.set_viewport_size({"width": width, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1")
        page.screenshot(path=str(shots / "14-settings-updates.png"))
        page.evaluate("localStorage.setItem('factrack-wn', '0.4.0')")
        page.route("**/api/ui/settings", lambda r: r.fulfill(status=503, json={"detail": "Busy"}), times=1)
        page.reload()
        expect(page.locator("#retry-settings")).to_be_visible()
        assert page.locator("#settings-form").evaluate("el => el.inert")
        card.get_by_role("button", name="Got it").click()
        expect(card).to_be_hidden()
        assert page.evaluate("localStorage.getItem('factrack-wn')") == latest
        for api_path in ("media", "usage"):
            page.route("**/api/ui/" + api_path, lambda r: r.fulfill(status=503, json={"detail": "Busy"}), times=1)
        page.locator("#retry-settings").click()
        expect(page.locator("#settings-status")).to_have_text("Changes save as you go.")
        expect(card).to_be_hidden()
        assert not page.locator("#settings-form").evaluate("el => el.inert")
        for button in ("#retry-media", "#retry-usage"):
            page.locator(button).click()
            expect(page.locator(button)).to_be_hidden()
        expect(page.locator("#add-media")).to_be_visible()
        if len(HIGHLIGHTS) > 1:
            page.evaluate("v => localStorage.setItem('factrack-wn', v)", HIGHLIGHTS[1][0])
            page.reload()
            expect(card).to_be_visible()
            expect(card.locator("[data-release]:visible")).to_have_count(1)
        page.add_init_script("""Object.defineProperty(window, "localStorage", {
            get() { throw new DOMException("Storage blocked", "SecurityError"); }
        });""")

        def older_install(route):  # one set up before first_version was recorded
            response = route.fetch()
            route.fulfill(response=response, body=response.text().replace(f'seen ||= "{latest}"', 'seen ||= ""'))

        page.route(BASE + "/settings", older_install)
        page.reload()
        expect(card).to_be_visible()
        card.get_by_role("button", name="Got it").click()
        expect(card).to_be_hidden()
        expect(page.locator("#settings-status")).to_have_text("Changes save as you go.")
        assert not errors, errors
    finally:
        page.close()


def check_note_sharing(browser):
    """Exercise the real editor in a narrow viewport. No note leaves the test server."""
    from urllib.parse import parse_qs, urlencode, urlparse
    page = browser.new_page(viewport={"width": 360, "height": 740})
    failures = []
    page.on("pageerror", lambda e: failures.append(str(e)))
    try:
        page.goto(BASE + "/title/101")
        card = page.locator("#share-card")
        expect(card).to_be_visible()
        expect(card).to_contain_text("GitHub")
        expect(card).to_contain_text("public")
        share = page.locator("#share-all")
        panel = page.locator("#share-links")
        open_facts(page)
        expect(page.locator("[data-share-one]").first).to_be_visible()
        page.route("**/api/ui/items/101/share?*", lambda route: route.fulfill(
            status=409, json={"detail": "These notes have changed. Reload before sharing."}), times=1)
        share.click()
        expect(panel).to_contain_text("No facts were submitted")
        expect(share).to_be_enabled()
        share.click()
        links = panel.locator("a")
        expect(links.first).to_be_visible()
        items = []
        for href in links.evaluate_all("links => links.map(a => a.href)"):
            parts = urlparse(href)
            params = parse_qs(parts.query)
            assert parts.netloc == "github.com" and parts.path.endswith("/issues/new")
            assert params["template"] == ["notes.yml"] and params["imdb"] == ["tt9000001"]
            assert "labels" not in params and len(href) <= 4000
            items.extend(json.loads(params["notes"][0]))
        assert len(items) == page.locator("[data-share-one]").count() and len(items) > 0
        assert len({n["text"] for n in items}) == len(items)

        oversized = json.dumps([{"text": "long note " * 520}])
        url = "https://github.com/cmgfender/factrack/issues/new?" + urlencode(
            {"template": "notes.yml", "notes": oversized, "imdb": "tt9000001"})
        page.route("**/api/ui/items/101/share?*", lambda r: r.fulfill(json={
            "links": [url, href], "notes": 2,
            "similar": [{"first_part": 1, "part": 2, "first": "0:00:08.125", "second": "0:02:02.500"}]
        }), times=1)
        share.click()
        expect(panel.locator("textarea")).to_have_value(oversized)
        expect(panel).to_contain_text("0:00:08.125 in part 1")
        expect(panel).to_contain_text("0:02:02.500 in part 2")
        expect(panel).to_contain_text("duplicate")
        assert "notes=" not in panel.locator("a").first.get_attribute("href")
        assert card.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        page.locator("[data-text='0']").fill("This unsaved note must never reach a stale draft.")
        expect(share).to_be_disabled()
        expect(links).to_have_count(0)
        expect(page.locator("a[data-share-one][href]")).to_have_count(0)
        expect(card).to_contain_text("Save your changes")
        page.locator("#undo").click()
        expect(share).to_be_enabled()
        expect(page.locator("a[data-share-one][href]").first).to_be_visible()
        assert not failures, failures
    finally:
        page.close()


def check_editor_recovery(browser):
    """Hold the save open and fail it. All writes and backups stay in the fixture."""
    page = browser.new_page(viewport={"width": 360, "height": 740})
    errors, dialogs, puts = [], [], []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def confirm_after_first(dialog):
        dialogs.append(dialog.message)
        if len(dialogs) > 1:
            dialog.accept()
        else:
            dialog.dismiss()

    page.on("dialog", confirm_after_first)
    item = "**/api/ui/items/101"
    samples = [{"id": "one", "text": "The harbour was a set.", "start_ms": 8125, "duration_ms": 10800},
               {"id": "two", "text": "A different scene.", "start_ms": 32000, "duration_ms": 13800}]
    data = {"label": "Harbour", "app": "Plex", "send_label": "Send to Plex", "state": {"status": "ready"},
            "track_key": "movies/tt9000001", "track_rev": "original",
            "levels": {"light": [], "medium": [], "heavy": [], "maximalist": ["two"]},
            "choice": {"source": "community", "level": "maximalist"}, "from": {"one": "yours", "two": "community"},
            "track": {"notes": samples, "rejected": [{"text": "The lamp was borrowed.", "reason": "missing proof"}]}}
    subs = [{"text": "Welcome to the harbour.", "start_ms": 8125, "end_ms": 9000}]
    page.route(item, lambda r: r.fulfill(json=data))
    page.route(item + "/subtitles", lambda r: r.fulfill(json=subs))
    page.route(item + "/backups", lambda r: r.fulfill(json=[{"id": "1766000000", "time": 1766000000, "notes": 1}]))
    page.route(item + "/track?*", lambda r: puts.append(r))
    try:
        page.goto(BASE + "/title/101")
        open_facts(page)
        field = page.locator("[data-text='0']")
        expect(field).to_have_value(samples[0]["text"])
        expect(page.locator("#levels-hint")).to_contain_text("1 fact selected from the community")
        expect(page.locator("#note-0 .badges")).to_contain_text("Local copy only")
        expect(page.locator("#note-1 .badges")).to_contain_text("Selected for playback")
        expect(page.locator("#note-1 .src")).to_contain_text("Selected at Maximalist")
        expect(page.locator("#dl")).to_have_attribute("href", "/api/v1/tracks/movies/tt9000001/bundle?source=both")
        page.locator(".more summary").click()
        page.locator("#bak-open").click()
        page.locator("#bak-list button").click()
        assert len(dialogs) == 1 and "backup" in dialogs[0]
        page.locator("#rej button").click()
        expect(page.locator("#notes .note")).to_have_count(3)
        expect(page.locator("#rej-card")).to_be_hidden()
        page.locator("#notes [data-del='0']").click()
        expect(page.locator("#rej-card")).to_be_visible()
        timing = page.locator("[data-time='0']")
        expect(timing).to_have_value("0:08.125")
        timing.fill("0:08.375")
        timing.press("Tab")
        expect(timing).to_have_value("0:08.375")
        expect(page.locator("#levels-hint")).to_be_hidden()
        expect(page.locator("[data-playback]:visible")).to_have_count(0)
        timing.fill("0::")
        timing.press("Tab")
        expect(page.locator("#msg")).to_contain_text("original time is unchanged")
        expect(timing).to_have_value("0:08.375")
        edit = "An edited harbour note."
        field.fill(edit)
        expect(page.locator("#publish")).to_be_disabled()
        expect(page.locator("#imp-open")).to_be_disabled()
        save = page.locator("#save")
        with page.expect_request(item + "/track?*"):
            save.click()
        expect(page.locator("#editor[inert]")).to_have_count(1)
        expect(page.locator("#undo")).to_be_disabled()
        expect(save).to_be_disabled()
        save.evaluate("el => el.click()")
        assert len(puts) == 1 and puts[0].request.url.endswith("?rev=original")
        posted = puts[0].request.post_data_json
        assert posted["notes"][0]["text"] == edit and posted["notes"][0]["start_ms"] == 8375
        assert posted["notes"][1] == samples[1]
        assert posted["rejected"] == data["track"]["rejected"]
        puts[0].fulfill(status=409, json={"detail": "A different tab saved."})
        expect(page.locator("#msg")).to_contain_text("A different tab")
        expect(field).to_have_value(edit)
        expect(save).to_be_enabled()
        page.route(item, lambda r: r.fulfill(status=503, json={"detail": "Busy"}), times=1)
        page.locator("#undo").click()
        expect(page.locator("#msg")).to_contain_text("edits are still here")
        expect(field).to_have_value(edit)
        subs.clear()
        page.locator("#undo").click()
        expect(field).to_have_value(samples[0]["text"])
        expect(page.locator("#publish")).to_be_enabled()
        page.locator("#rej button").click()
        expect(page.locator("#msg")).to_contain_text("Dialogue is unavailable")
        expect(page.locator("#rej button")).to_be_visible()
        expect(page.locator("#notes .note")).to_have_count(2)
        assert len(dialogs) == 1 and not errors, errors
        page.route(item + "/restore?*", lambda r: r.fulfill(status=409, json={"detail": "Backup conflict"}))
        with page.expect_request(item + "/restore?*") as request:
            page.locator("#bak-list button").click()
        expect(page.locator("#msg")).to_contain_text("Backup conflict")
        assert "rev=original" in request.value.url
        imports = []

        def preview(route):
            body = route.request.post_data_json
            imports.append(body)
            replacing = body["mode"] == "replace"
            route.fulfill(json={"notes": samples if replacing else samples[:1], "updates": [], "total": 2,
                                "local_count": 4, "unchanged": [] if replacing else [{}], "duplicates": [],
                                "problems": [], "applied": body["apply"]})

        page.route(item + "/import", preview)
        page.route(item + "/import-template", lambda r: r.fulfill(body="Template for this title"))
        page.evaluate("Object.defineProperty(navigator, 'clipboard', {value: undefined, configurable: true})")
        page.locator("#imp-open").click()
        expect(page.locator("#imp-check")).to_be_disabled()
        pasted = json.dumps({"notes": samples})
        page.locator("#imp-text").fill(pasted)
        page.locator("#imp-check").click()
        expect(page.locator("#imp-add")).to_have_text("Add 1 fact")
        assert imports[-1]["rev"] == "original" and not imports[-1]["apply"]
        expect(page.locator("#imp-replace")).to_be_hidden()
        page.locator("#imp-tools summary").click()
        page.locator("#imp-copy").click()
        expect(page.locator("#imp-manual")).to_have_value("Template for this title")
        expect(page.locator("#imp-text")).to_have_value(pasted)
        page.locator("#imp-advanced summary").click()
        page.locator("#imp-replace").click()
        expect(page.locator("#change-question")).to_contain_text("with 2 facts")
        expect(page.locator("#change-detail")).to_contain_text("4 local facts")
        expect(page.locator("#change-confirm [value=cancel]")).to_be_focused()
        page.keyboard.press("Enter")
        expect(page.locator("#change-confirm")).to_be_hidden()
        expect(page.locator("#imp-text")).to_have_value(pasted)
        assert imports[-1]["mode"] == "replace" and not any(i["apply"] for i in imports)
        field.fill("An edit while an import is open.")
        data["track_rev"] = "newer"
        data["choice"] = {"source": "both", "level": "heavy"}
        data["levels"]["heavy"] = ["one", "two"]
        page.locator("#undo").click()
        expect(page.locator("#levels-hint")).to_contain_text("2 of 2 facts selected for playback")
        expect(page.locator("#note-0 .src")).to_contain_text("Selected at Heavy")
        expect(page.locator("#imp-out")).to_contain_text("Check your paste again")
        expect(page.locator("#imp-text")).to_have_value(pasted)
        expect(page.locator("#imp-add")).to_be_disabled()
        expect(page.locator("#imp-replace")).to_be_disabled()
        assert len(dialogs) == 2 and not errors, errors

        # Only explicit acceptance can send a replacement, and only once.
        page.locator("#imp-check").click()
        page.locator("#imp-advanced summary").click()
        page.locator("#imp-replace").click()
        page.locator("#change-accept").click()
        expect(page.locator("#imp-out")).to_contain_text("Local facts replaced")
        expect(page.locator("#imp-text")).to_have_value("")
        assert [i for i in imports if i["apply"]] == [
            {"text": pasted, "mode": "replace", "apply": True, "rev": "newer"}]

        # The new backup is created when the queued work finishes, after the first read.
        page.route(item + "/run?*", lambda r: r.fulfill(json={"status": "queued"}))
        backups = [{"id": "1766000000", "time": 1766000000, "notes": 1}]
        page.route(item + "/backups", lambda r: r.fulfill(json=backups))

        def completed(route):
            backups.insert(0, {"id": "1766000123", "time": 1766000123, "notes": 2})
            route.fulfill(json=dict(data, track_rev="regenerated"))

        page.route(item, completed, times=1)
        page.route(item, lambda r: r.fulfill(json=dict(data, state={"status": "queued"})), times=1)
        page.locator(".more summary").click()
        menu = page.locator("#title-actions .menu")
        assert menu.evaluate("el => el.getBoundingClientRect().left >= 0 && el.getBoundingClientRect().right <= innerWidth")
        expect(page.locator("#more")).to_contain_text("Keep every fact")
        page.locator("#regen").click()
        expect(page.locator("#change-detail")).to_contain_text("Older unchecked edits")
        page.keyboard.press("Escape")
        expect(page.locator("#change-confirm")).to_be_hidden()
        page.locator(".more summary").click()
        page.locator("#regen").click()
        page.locator("#change-accept").click()
        expect(page.locator("#msg")).to_contain_text("Updating this title")
        expect(page.locator("#publish")).to_be_disabled()
        expect(page.locator("#bak-list button")).to_have_count(2, timeout=9000)
        expect(page.locator("#bak-open")).to_have_text("Backups (2)")
        expect(page.locator("#publish")).to_be_enabled()
        assert len(dialogs) == 2 and not errors, errors
    finally:
        page.close()


def check_title_page_goes_on(browser):
    """The server restarts, or a phone changes networks, while a title's facts are being made: the page goes on."""
    page = browser.new_page(viewport={"width": 390, "height": 844})
    title = {"label": "Harbour", "app": "Plex", "send_label": "Send to Plex", "state": {"status": "working", "message": "Reading"},
             "track_key": "movies/tt9000001", "track_rev": "a", "track": None, "files": [], "from": {}, "levels": {}, "choice": {}}
    answers = [lambda r: r.fulfill(json=title), lambda r: r.abort(), lambda r: r.fulfill(status=502, body="<html>Bad gateway</html>"),
               lambda r: r.fulfill(json=dict(title, state={"status": "missing", "message": "Nobody has facts yet"}))]
    page.route("**/api/ui/items/101", lambda r: answers.pop(0)(r) if len(answers) > 1 else answers[0](r))
    page.goto(BASE + "/title/101")
    expect(page.locator("#msg")).to_contain_text("Updating this title")
    expect(page.locator("#msg")).to_contain_text("Trying again shortly", timeout=8000)
    expect(page.locator("#get")).to_be_enabled(timeout=15000)
    expect(page.locator("#msg")).not_to_contain_text("Trying again")
    page.close()


def check_editor_language(browser):
    """What is typed here is saved in the language facts are shown in: as English it never showed for anyone else."""
    page = browser.new_page(viewport={"width": 1200, "height": 900})
    source = [{"name": "S", "url": "https://example.org", "quote": "A quote."}]
    note = {"id": "one", "text": "The harbour was a set.", "lang": "en", "start_ms": 8125, "duration_ms": 10800, "sources": source,
            "translations": {"fr": {"text": "Le port était un décor.", "origin": "human", "reviewed": True}}}
    data = {"label": "Harbour", "app": "Plex", "send_label": "Send to Plex", "state": {"status": "ready"},
            "track_key": "movies/tt9000001", "track_rev": "a", "levels": {}, "choice": {"source": "both", "level": "heavy", "lang": "fr"},
            "from": {"one": "community", "two": "community"}, "track": {"official": [], "notes": [note, dict(note, id="two", start_ms=60000)]}}
    puts = []

    def in_french(route):
        answer = route.fetch()
        assert '"notes_lang": "en"' in answer.text()
        route.fulfill(response=answer, body=answer.text().replace('"notes_lang": "en"', '"notes_lang": "fr"'))
    page.route("**/title/101", in_french)
    page.route("**/api/ui/items/101", lambda r: r.fulfill(json=data))
    page.route("**/api/ui/items/101/subtitles", lambda r: r.fulfill(json=[{"text": "Hello.", "start_ms": t, "end_ms": t + 900}
                                                                           for t in range(1000, 400000, 5000)]))
    page.route("**/api/ui/items/101/backups", lambda r: r.fulfill(json=[]))
    page.route("**/api/ui/items/101/track?*", lambda r: (puts.append(r.request.post_data_json), r.fulfill(json={"ok": True})))
    page.goto(BASE + "/title/101")
    open_facts(page)
    page.locator("[data-text='0']").fill("Le port a été construit en studio.")
    page.locator("#add").click()
    page.locator("#save").click()
    expect(page.locator("#savebar.done")).to_be_visible()
    first, second, added = puts[0]["notes"]
    assert first["lang"] == "fr" and "translations" not in first and second == data["track"]["notes"][1]
    assert added["lang"] == "fr"
    page.close()


def check_rewind_history(browser):
    page = browser.new_page()
    current = {"id": "one", "item": "101", "title": "Example", "mine": True, "player": {"id": "tv"},
               "state": "paused", "position_ms": 52000, "notes_url": "/history-notes", "fitted": True}
    answer = {"sessions": [current]}
    note = {"id": "a", "text": "The opening shot.", "start_ms": 8125, "duration_ms": 10800}
    page.route("**/api/ui/now-playing", lambda r: r.fulfill(json=answer))
    page.route("**/history-notes", lambda r: r.fulfill(json={"notes": [note]}))
    page.route("**/missing-notes", lambda r: r.fulfill(status=404, json={"detail": "No notes"}))

    def refresh():
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")

    try:
        page.goto(BASE + "/now")
        skipped = page.locator("#np-body details .np-card")
        history = page.locator("#np-body > .np-card")
        expect(skipped).to_have_count(1)
        current["position_ms"] = 9500
        refresh()
        expect(page.locator(".np-now p")).to_have_text(note["text"])
        expect(skipped).to_have_count(0)
        current["position_ms"] = 20000
        refresh()
        expect(page.locator(".np-sync")).to_contain_text("Paused · 0:20")
        expect(page.locator(".np-now")).to_have_count(0)
        expect(history).to_have_count(1)
        answer.update(sessions=[], error="Offline")
        refresh()
        expect(page.locator(".np-empty h1")).to_contain_text("Reconnecting")
        expect(page.locator(".np-card")).to_have_count(0)
        answer.clear()
        answer["sessions"] = [current]
        refresh()
        expect(history).to_have_count(1)
        expect(skipped).to_have_count(0)
        current["id"] = "two"
        refresh()
        expect(skipped).to_have_count(1)
        expect(history).to_have_count(0)
        current.update(state="playing", notes_url="/missing-notes")
        refresh()
        expect(page.locator(".np-empty")).to_contain_text("No facts")
        expect(page.locator(".np-sync")).to_contain_text("Playing")
    finally:
        page.close()


def check_screen_selection(browser):
    for device_id in ("", "shared"):
        page = browser.new_page(viewport={"width": 320, "height": 720})
        one = {"id": "a", "item": "101", "mine": True, "state": "playing", "title": "Example",
               "player": {"id": device_id, "name": "Den"}, "position_ms": 10000, "fitted": False,
               "notes_url": "/screen-notes"}
        two = dict(one, id="b", player={"id": device_id, "name": "Living room"}, position_ms=55000)
        sessions = [one, two]
        page.route("**/api/ui/now-playing", lambda r: r.fulfill(json={"sessions": sessions}))
        notes = [{"id": "a", "text": "Opening", "start_ms": 9000, "duration_ms": 18000},
                 {"id": "b", "text": "Dinner", "start_ms": 54000, "duration_ms": 18000}]
        page.route("**/screen-notes", lambda r: r.fulfill(json={"notes": notes, "fitted_to_file": True}))
        page.goto(BASE + "/now")
        choice = page.locator(".np-pick button").filter(has_text="Living room")
        choice.focus()
        sessions.reverse()
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(page.locator(".np-pick button").first).to_contain_text("Living room")
        expect(choice).to_be_focused()
        page.keyboard.press("Enter")
        expect(page.locator(".np-now p")).to_have_text("Dinner")
        expect(page.locator(".np-warn")).to_have_count(0)
        expect(page.locator("#np-status")).to_contain_text("Dinner")
        expect(page.locator("[aria-live] .np-sync")).to_have_count(0)
        summary = page.locator("#np-body details summary")
        summary.focus()
        page.keyboard.press("Enter")
        expect(page.locator("#np-body details")).to_have_attribute("open", "")
        sessions.reverse()
        two["state"] = "paused"
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(page.locator(".np-sync")).to_contain_text("Paused")
        expect(summary).to_be_focused()
        expect(page.locator("#np-body details")).to_have_attribute("open", "")
        expect(page.locator(".np-where")).to_contain_text("Living room")
        # A different screen showing the same copy has its own history.
        one.update(position_ms=88000, state="paused", fitted=True)
        sessions[:] = [one]
        page.route("**/screen-notes", lambda r: r.fulfill(json={"notes": notes, "fitted_to_file": False}), times=1)
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(page.locator(".np-sync")).to_contain_text("Paused")
        expect(page.locator(".np-warn")).to_contain_text("verify the timing")
        expect(page.locator("details summary")).to_contain_text("2 facts")
        expect(page.locator("#np-body details[open]")).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        page.close()


def check_notification_clock(browser):
    """A transient failure must not look like an empty track for the next five minutes."""
    import re
    page = browser.new_page()
    current = {"id": "screen", "item": "1", "title": "Example", "player": {"id": "tv"},
               "mine": True, "position_ms": 1000, "state": "paused", "notes_url": "/clock-test", "rate": 2}
    page.add_init_script("""Object.defineProperty(window, "localStorage", {
        get() { throw new DOMException("Storage blocked", "SecurityError"); }
    });""")
    answer = {"sessions": [current]}
    page.route("**/api/ui/now-playing", lambda route: route.fulfill(json=answer))
    page.route("**/clock-test", lambda route: route.fulfill(json={"notes": [
        {"id": "later", "text": "Future fact", "start_ms": 61000, "duration_ms": 7200}]}))
    page.route("**/clock-test", lambda route: route.fulfill(status=503, json={"detail": "Busy"}), times=1)
    page.goto(BASE + "/now")
    expect(page.locator(".np-warn")).to_contain_text("Retrying")
    expect(page.locator(".np-next")).to_have_text("Next fact at 1:01", timeout=12000)
    current.update(state="playing", waiting_for_position=True)
    expect(page.locator(".np-sync")).to_contain_text("Syncing…", timeout=6000)
    expect(page.locator(".np-next")).to_have_text("Next fact at 1:01")
    current.pop("waiting_for_position")
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(page.locator(".np-sync")).to_contain_text("In sync", timeout=6000)
    expect(page.locator(".np-next")).to_have_text(re.compile(r"Next fact in 0:(30|29|28)"), timeout=6000)
    answer["error"] = "Offline"
    expect(page.locator(".np-sync")).to_contain_text("Reconnecting", timeout=6000)
    answer["sessions"] = []
    expect(page.locator(".np-empty h1")).to_contain_text("Reconnecting", timeout=6000)
    answer.clear()
    answer["sessions"] = [current]
    expect(page.locator(".np-sync")).to_contain_text("In sync", timeout=6000)
    page.close()


def main(root: Path) -> None:
    if (root / "config").exists():
        shutil.rmtree(root / "config")
    for p in [*root.glob("media/Movies/*/*.zxx.srt"), *root.glob("media/Movies/*/*.mis.srt")]:
        p.unlink()
    shots = root / "shots"
    shots.mkdir(parents=True, exist_ok=True)
    make_media(root)

    world, ai = World(), FakeAI()
    store = Store(root / "config")
    store.update_settings(media_roots=[str(root / "media")])
    service = Service(store, plex_transport=httpx.MockTransport(world.plex),
                      http_transport=httpx.MockTransport(world.web),
                      llm_factory=lambda: None if store.settings.ai_provider == "none" else ai)
    app = create_app(store, service, background=False)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(50):
        try:
            httpx.get(BASE + "/healthz")
            break
        except httpx.HTTPError:
            time.sleep(0.1)

    checks: list[str] = []

    def ok(msg):
        checks.append(msg)
        print("  ✓", msg)

    with sync_playwright() as pw:
        exe = os.environ.get("CHROMIUM_PATH")
        browser = pw.chromium.launch(executable_path=exe) if exe else pw.chromium.launch()
        check_folder_restart(browser, root)
        logs.setup(store)  # The temporary app replaced the process-wide log destination.
        ok("saved folders after a restart, password retry and independent discovery schedules")
        check_first_day(browser, root)
        logs.setup(store)
        ok("a first day with plain folders: names still being looked up, a readable password, and Enter in every box")
        ctx = browser.new_context(viewport={"width": 1280, "height": 860}, device_scale_factor=2)
        ctx.route("https://app.plex.tv/**", lambda r: r.fulfill(status=200, body="<h1>Plex sign-in (simulated)</h1>",
                                                               content_type="text/html"))
        page = ctx.new_page()
        shot = lambda name, full=False: page.screenshot(path=str(shots / f"{name}.png"), full_page=full)

        # 1. First visit goes to setup, even if the first settings read fails.
        page.route("**/api/ui/settings",
                   lambda r: r.fulfill(status=503, json={"detail": "Starting up"}), times=1)
        page.goto(BASE + "/")
        expect(page.locator("#start-msg")).to_contain_text("Starting up")
        expect(page.locator("#retry-start")).to_be_visible()
        page.locator("#retry-start").click()
        expect(page.get_by_role("heading", name="Welcome to Factrack")).to_be_visible()
        assert page.url.endswith("/setup")
        shot("01-welcome")
        ok("first visit opens the setup wizard")

        # 2. Where is your media? Plex (recommended; the others say Experimental). Sign in (PIN flow), pick a server
        expect(page.get_by_role("heading", name="Where is your media?")).to_be_visible()
        card = lambda k: page.locator("label.choice").filter(has=page.locator(f"input[value={k}]"))  # noqa: E731
        assert all(card(k).get_by_text("Experimental").count() == 1 for k in ("jellyfin", "emby", "files"))
        assert card("plex").get_by_text("Experimental").count() == 0
        card("plex").click()
        with ctx.expect_page() as popup:
            page.get_by_role("button", name="Sign in with Plex").click()
        popup.value.wait_for_load_state()
        expect(page.get_by_text("Pick your server")).to_be_visible(timeout=15000)
        assert page.get_by_text("Living room TV").count() == 0
        shot("02-pick-server")
        # Hold the first response across Back, then retry an empty library and a connection failure.
        libraries = "**/api/ui/plex/libraries"
        # Keep the promise pending in the page. Playwright owns and completes intercepted routes.
        page.evaluate("""() => {
            const original = window.fetch;
            window.fetch = function (url, options) {
                if (!String(url).endsWith('/api/ui/plex/libraries')) return original.call(window, url, options);
                window.fetch = original;
                return new Promise(resolve => {
                    window.releaseLibraries = () => resolve(new Response('[]', {status: 200}));
                });
            };
        }""")
        page.get_by_role("button", name="Use this server").click()
        until(page, "typeof window.releaseLibraries === 'function'")
        expect(page.locator("#next-1")).to_be_visible()
        expect(page.locator("#next-1")).to_be_disabled()
        page.locator("section[data-s='1'] [data-back]").click()
        page.get_by_role("button", name="Change server").click()
        expect(page.get_by_role("button", name="Sign in with Plex")).to_be_visible()
        page.get_by_role("button", name="Cancel").click()
        page.route(libraries, lambda route: route.fulfill(json=[]), times=1)
        page.locator("#next-0").click()
        expect(page.locator("#libs")).to_contain_text("No movie or TV libraries")
        expect(page.locator("#next-1")).to_be_disabled()
        page.route(libraries, lambda route: route.fulfill(status=503, json={"detail": "Server offline"}), times=1)
        page.locator("#retry-libs").click()
        expect(page.locator("#libs")).to_contain_text("Server offline")
        expect(page.locator("#next-1")).to_be_disabled()
        page.locator("#retry-libs").click()
        expect(page.locator("#next-1")).to_be_enabled()
        page.evaluate("() => window.releaseLibraries()")
        ok("library selection waits for a usable list and can recover without reconnecting")
        expect(page.get_by_role("heading", name="Pick libraries")).to_be_visible(timeout=15000)
        assert store.settings.plex_url == "http://192.168.1.10:32400", store.settings.plex_url
        ok("signed in with Plex, skipped the unreachable address, connected over the LAN")

        # 3. Libraries + folder mapping
        expect(page.locator(".status-dot.ok")).to_have_count(1, timeout=10000)
        mapped = page.locator("[data-path='0-0']").input_value()
        assert mapped == str(root / "media" / "Movies"), mapped
        assert page.get_by_text("Music").count() == 0
        shot("03-libraries")
        ok(f"found Plex's /movies at {mapped} automatically; Music library hidden")
        world.fail_library_once = True
        page.locator("#next-1").click()
        expect(page.locator("#lib-msg")).to_contain_text("wasn't saved")
        expect(page.locator("#next-1")).to_be_enabled()
        expect(page.locator("#retry-libs")).to_be_visible()
        assert not store.settings.libraries and not store.settings.path_mappings
        page.locator("#retry-libs").click()
        expect(page.locator("#next-1")).to_be_enabled()
        service.connection_revision = "as after a restart of the container"
        page.locator("#next-1").click()
        expect(page.locator("#lib-msg")).to_contain_text("read again")
        expect(page.locator("#next-1")).to_be_enabled()
        page.locator("#next-1").click()
        expect(page.get_by_role("heading", name="Where facts come from")).to_be_visible()
        assert store.settings.libraries == ["1"] and store.settings.path_mappings["/movies"] == mapped
        ok("a timed-out library save stays on the selection step and succeeds on retry, and a list read before a restart is read again")

        # 4. AI provider
        expect(page.get_by_role("heading", name="Where facts come from")).to_be_visible()
        page.get_by_text("Claude (Anthropic)").click()
        page.locator("#ai-key").fill("unsaved-example")
        page.locator("#ai-model").fill("test-only-model")
        page.get_by_text("Gemini (Google)").click()
        expect(page.locator("#ai-key")).to_have_value("")
        expect(page.locator("#ai-model")).not_to_have_value("test-only-model")
        page.get_by_text("Claude (Anthropic)").click()
        page.locator("#ai-key").fill("sk-ant-test")
        page.get_by_role("button", name="Test connection").click()
        expect(page.locator("#ai-msg")).to_contain_text("Connected", timeout=10000)
        shot("04-source")
        expect(page.locator("#ai-key")).to_have_value("")
        page.get_by_text("Gemini (Google)").click()
        expect(page.locator("#ai-key")).to_have_attribute("placeholder", "Paste your key")
        expect(page.locator("#ai-msg")).to_be_hidden()
        page.get_by_text("Claude (Anthropic)").click()
        expect(page.locator("#ai-key")).to_have_attribute("placeholder", "Saved. Leave blank to keep it.")
        ok("changing providers clears unsaved credentials and restores only that provider's saved model and key hint")
        assert store.settings.ai_api_key == "sk-ant-test" and store.settings.ai_model == "claude-opus-5-5"
        ok("AI provider saved and connection test passed")
        page.locator("section[data-s='2']").get_by_role("button", name="Continue").click()

        # 5. Display
        expect(page.get_by_role("heading", name="How it shows up")).to_be_visible()
        expect(page.locator("#trackhelp ol")).to_contain_text("Play the title in Plex")
        expect(page.locator("#trackhelp .trackmenu")).to_contain_text("No linguistic content (SRT External)")
        page.locator("#track-names > summary").click()
        page.locator("#sub-lang").select_option("mis")
        page.locator("#combined-lang").fill("mis")
        page.locator("#next-3").click()
        expect(page.locator("#display-msg")).to_contain_text("different codes")
        expect(page.locator("#next-3")).to_be_enabled()
        page.locator("#sub-lang").select_option("zxx")
        page.locator("#level").select_option("heavy")
        ok("a conflicting subtitle code is explained in place and can be corrected")
        expect(page.locator("#spoilers")).not_to_be_checked()
        shot("05-display")
        page.route("**/api/ui/items?*", lambda r: r.fulfill(status=503, json={"detail": "Index busy"}), times=1)
        page.locator("section[data-s='3']").get_by_role("button", name="Continue").click()

        # 6. Try one title
        expect(page.get_by_role("heading", name="Try one title")).to_be_visible()
        expect(page.locator("#try-results")).to_contain_text("Index busy")
        page.locator("#retry-search").click()
        expect(page.locator("[data-try]").first).to_be_visible()
        expect(page.locator("#try-results .choice").first).to_contain_text("Harbor Lights")
        expect(page.locator("#try-community")).to_contain_text("1 of your titles has facts from the community, free")
        shot("06a-community-suggestion")
        ok("a first community match is suggested without starting a job")
        page.locator("#try-q").fill("lighthouse")
        expect(page.locator("[data-try]")).to_have_count(1)
        prompts = []

        def cancel_request(dialog):
            prompts.append(dialog.message)
            dialog.dismiss()

        page.once("dialog", cancel_request)
        page.get_by_role("button", name="Get facts").first.click()
        assert "paid credits" in prompts[0] and "Lighthouse" in prompts[0]
        expect(page.locator("#try-msg")).to_be_hidden()
        page.once("dialog", lambda dialog: dialog.accept())
        page.get_by_role("button", name="Get facts").first.click()
        expect(page.locator("#try-notes")).to_contain_text("5 facts", timeout=30000)
        expect(page.get_by_role("button", name="Preview facts")).to_be_visible()
        expect(page.locator("#try-watch")).to_contain_text("play The Lighthouse Keeper in Plex")
        shot("06-try-one", full=True)
        ok("made a track for one title from inside the wizard")
        page.route("**/api/ui/items/*/run?community=true",
                   lambda r: r.fulfill(status=503, json={"detail": "Queue full"}), times=1)
        page.locator("#try-q").fill("harbor")
        expect(page.locator("#try-results")).to_contain_text("Harbor Lights")
        expect(page.locator("#try-results .community-line")).to_contain_text("Factrack community")
        expect(page.locator("#try-notes")).to_be_empty()
        page.get_by_role("button", name="Get facts").first.click()
        expect(page.locator("#try-msg")).to_contain_text("Queue full")
        expect(page.locator("#try-notes")).to_be_empty()
        ok("an unavailable note request cannot show the previous movie's notes")

        expect(page.locator("#add-all-row")).to_contain_text("Add facts to 1 matching title when I finish")
        expect(page.locator("#add-all")).to_be_checked()
        page.locator("#add-all").uncheck()  # the Library steps below start from titles with nothing yet
        page.get_by_role("button", name="Finish setup").click()
        page.wait_for_url(BASE + "/#check")
        assert store.settings.setup_complete and store.settings.notes_spoilers is False
        expect(page.locator("#firstcheck")).to_contain_text("Ready", timeout=20000)
        shot("06b-first-check")
        ok("finishing setup checks everything at once and says plainly what, if anything, needs fixing")

        # 7. Library: make the rest
        expect(page.get_by_role("heading", name="Library")).to_be_visible()
        expect(page.locator("#counts [data-f=community] strong")).to_have_text("1")
        page.locator("#counts [data-f=community]").click()
        expect(page.locator("#groups tbody tr")).to_have_count(1)
        expect(page.locator("#groups [data-community]")).to_contain_text("Free")
        expect(page.locator("#groups")).to_contain_text("Harbor Lights")
        expect(page.locator("#groups .community-line")).to_contain_text("Factrack community")
        page.locator("#q").fill("nonsense")
        expect(page.locator("#groups")).to_contain_text("Nothing matches")
        page.get_by_role("button", name="Clear filters").click()
        expect(page.locator("#groups tbody tr")).to_have_count(3)
        shot("07-first-library")
        ok("community matches, an empty search and clearing filters before any bulk job")
        page.locator("#lib-actions summary").click()
        page.get_by_role("button", name="Get facts for every title").click()
        warn = page.locator("#costwarn")
        expect(warn).to_be_visible()
        expect(warn).to_contain_text("Community facts come first")
        expect(warn).to_contain_text("costs money")  # the AI is set up: say plainly it's paid, before anything starts
        shot("07a-cost-warning")
        page.locator("#cw-go").click()
        expect(warn).to_be_hidden()
        expect(page.locator("#groups")).to_contain_text("No subtitles", timeout=30000)
        expect(page.locator("#groups")).not_to_contain_text("Queued", timeout=30000)
        expect(page.locator("#groups")).not_to_contain_text("Working", timeout=30000)
        expect(page.locator("#subtitle-gaps")).to_contain_text("1 needs subtitles")
        page.locator("#subtitle-gaps").click()
        expect(page.locator("#groups")).to_contain_text("Fogbound")
        page.locator("#counts [data-f=ready]").click()
        expect(page.locator("#groups")).not_to_contain_text("Fogbound")
        expect(page.locator("#groups")).to_contain_text("Harbor Lights")
        page.get_by_role("button", name="Clear filters").click()
        shot("07-library")
        ok("library shows every title's status")

        check_library_filters(browser, shots)
        ok("mixed communities, episode filters, no usage, phone layout, saved or offline catalogs and empty state")

        # 7b. Where facts appear and how to turn them on: the Library's next step, the page, and a title that can't show any
        nxt = page.locator("#watchnext")
        expect(nxt).to_contain_text("pick “No linguistic content”")
        nxt.get_by_role("link", name="Show me how").click()
        expect(page.locator(".trackmenu")).to_contain_text("Uncoded language (SRT External)")
        expect(page.locator("#now-url")).to_have_text(BASE + "/now")
        shot("07b-how-to-watch", full=True)
        page.goto(BASE + "/")
        nxt.get_by_role("button", name="Got it").click()
        page.reload()
        expect(page.locator("#groups")).to_contain_text("Fogbound")
        expect(nxt).to_be_hidden()
        page.goto(BASE + "/title/103")
        expect(page.locator("#watch-note")).to_contain_text("can’t appear for this title yet")
        expect(page.locator("#watch ol")).to_be_hidden()
        page.goto(BASE + "/")
        ok("a newcomer is told where facts appear and how to turn them on, and when a title can't show any")

        # 8. Review page with proof
        page.get_by_role("link", name="The Lighthouse Keeper (1994)").click()
        expect(page.locator(".note")).to_have_count(5, timeout=10000)
        expect(page.locator("#watch-note")).to_contain_text("The first fact appears about")
        expect(page.locator("#watch ol")).to_be_visible()
        expect(page.locator(".proof").first).to_contain_text("Pemaquid Point Light")
        expect(page.locator("#rej")).to_contain_text("the source doesn't say this")
        expect(page.locator("#rej")).to_contain_text("nobody says the line")
        expect(page.locator("#rej")).to_contain_text("cult following")
        shot("08-review", full=True)
        ok("review page shows proof for each note and why rejected notes were dropped")
        from urllib.parse import parse_qs, urlparse
        share = page.get_by_role("link", name="Share").first.get_attribute("href")
        q = {k: v[0] for k, v in parse_qs(urlparse(share).query).items()}
        assert share.startswith("https://github.com/cmgfender/factrack/issues/new?"), share
        assert "labels" not in q
        assert q["template"] == "note.yml" and q["imdb"] == "tt9000001" and q["time"] == "0:00:08", q
        assert q["line"] == "Welcome to Gull Rock, Mr. Hale." and q["quote"].startswith("Principal photography"), q
        ok("Share opens the community's note form already filled in with the note, its moment and its proof")

        # 9. Edit a note and save
        first = page.locator("[data-text='0']")
        first.fill("Principal photography took place over six weeks at the Pemaquid Point Light in Bristol, Maine.")
        page.get_by_role("button", name="Save changes").click()
        expect(page.locator("#msg")).to_contain_text("copies the source sentence", timeout=10000)
        ok("saving a note pasted from the source is refused with a clear reason")
        page.locator("[data-text='0']").fill("Gull Rock is really Maine's Pemaquid Point Light, where the crew spent six autumn weeks.")
        page.locator("[data-rev='0']").check()
        page.get_by_role("button", name="Save changes").click()
        expect(page.locator("#dirty")).to_contain_text("Saved", timeout=10000)
        expect(page.locator("a[data-share-one]").first).to_be_visible()
        updated = page.locator("a[data-share-one]").first.get_attribute("href")
        assert parse_qs(urlparse(updated).query)["text"] == [first.input_value()]
        ok("edited a note in my own words, marked it checked, saved and refreshed the GitHub draft")

        # 10. Settings
        snapshot = httpx.get(BASE + "/api/ui/media").json()
        snapshot["sources"][0].update(reading=True, titles=0)
        def loading(route):
            route.fulfill(json=snapshot)

        page.route("**/api/ui/media", loading)
        page.goto(BASE + "/settings")
        expect(page.get_by_role("heading", name="Settings")).to_be_visible()
        count = page.locator("#sources [data-count]")
        expect(count).to_have_text("Reading titles…")
        page.locator('[data-change="plex"]').click()
        folder = page.locator("[data-path='0-0']")
        folder.fill("/pending-edit")
        page.unroute("**/api/ui/media", loading)
        total = len(service.items)
        expect(count).to_have_text(f"{total} title" + ("" if total == 1 else "s"), timeout=10000)
        expect(folder).to_have_value("/pending-edit")
        page.locator('[data-change="plex"]').click()
        ok("startup count refreshes without closing the library editor or losing an unsaved mapping")
        shot("09-settings", full=True)
        page.route("**/api/ui/plex/disconnect", lambda route: route.fulfill(
            status=409, json={"detail": "Factrack is still updating titles."}), times=1)
        page.once("dialog", lambda dialog: dialog.accept())
        disconnect = page.locator('[data-drop="plex"]')
        disconnect.click()
        expect(page.locator('[data-msg="plex"]')).to_contain_text("still updating titles")
        expect(disconnect).to_be_enabled()
        ok("a busy server explains why it stayed connected and allows retry")
        page.get_by_text("Only when I ask").click()
        page.locator('[data-k="ai_daily_limit"]').fill("3")
        page.locator('[data-k="ai_daily_limit"]').dispatch_event("change")
        expect(page.locator("#usage")).to_contain_text("of 3", timeout=5000)
        expect(page.locator("#usage")).to_contain_text("about")
        assert store.settings.ai_when == "ask" and store.settings.ai_daily_limit == 3
        page.locator(".usage").scroll_into_view_if_needed()
        shot("09b-when-notes-are-made")
        ok("Settings: choose when the AI writes notes (added / first play / only when asked), set limits, see usage")
        store.update_settings(ai_when="new", ai_daily_limit=10)
        page.locator('#jump a[href="#advanced"]').click()  # the link opens them: the schedule and backups live there
        expect(page.locator("#bk-get")).to_be_visible()
        page.locator('[data-k="schedule_every_h"]').select_option("6")
        page.locator('[data-k="schedule_hour"]').select_option("22")
        # Each change saves on its own; wait for the saved values themselves, not a "Saved" message that an
        # earlier change may already be showing.
        wait_until(lambda: (store.settings.schedule_every_h, store.settings.schedule_hour) == (6, 22), store.settings)
        page.locator('[data-k="auto_publish"]').uncheck()
        wait_until(lambda: store.settings.auto_publish is False, "auto_publish still on")
        store.update_settings(schedule_every_h=24, schedule_hour=3, auto_publish=True)
        ok("Settings: how often the scheduled check runs, community updates, and holding new AI facts for review")
        page.locator("#docrun").click()
        expect(page.locator("#docout .checks li")).to_have_count(9, timeout=20000)
        expect(page.locator("#docout")).to_contain_text("Connected to")
        expect(page.locator("#docout")).to_contain_text("Can write next to videos")
        page.locator("#doctor").scroll_into_view_if_needed()
        shot("09c-check-setup")
        ok("Check setup: Plex, folders, writing, subtitles, note repositories and AI, each with how to fix it")

        # 11. Phone width
        mobile = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2)
        mp = mobile.new_page()
        mp.goto(BASE + "/")
        expect(mp.locator("#counts [data-f=community] strong")).to_have_text("1")
        mp.locator("#counts [data-f=community]").click()
        expect(mp.locator("#groups")).to_contain_text("Harbor Lights")
        expect(mp.locator("#groups .community-line")).to_be_visible()
        mp.screenshot(path=str(shots / "10-library-phone.png"), full_page=True)
        assert mp.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), "library scrolls sideways"
        mp.get_by_role("button", name="Clear filters").click()
        ok("library matches can be found and cleared on a phone")
        mp.goto(BASE + "/title/101")
        expect(mp.locator(".note")).to_have_count(5, timeout=10000)
        mp.screenshot(path=str(shots / "10-review-phone.png"))
        assert mp.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"), "horizontal scroll on phone"
        ok("review page fits a phone screen")

        # 11b. Phone mode: a phone follows what any player is playing (SPEC 10.1), and the owner approves phones
        first = httpx.get(BASE + "/api/v1/plex/101/notes").json()["notes"][0]
        world.sessions[:] = [{"type": "movie", "ratingKey": "101", "title": "The Lighthouse Keeper",
                              "viewOffset": first["start_ms"] + 1500, "Session": {"id": "s1"}, "User": {"id": "1"},
                              "Player": {"state": "playing", "title": "Living Room", "product": "Infuse",
                                         "machineIdentifier": "atv"}}]
        mp.goto(BASE + "/now")
        expect(mp.locator(".np-now p")).to_have_text(first["text"], timeout=10000)
        expect(mp.locator(".np-sync")).to_contain_text("Syncing…")
        world.sessions[0]["viewOffset"] += 2000
        expect(mp.locator(".np-sync")).to_contain_text("In sync", timeout=7000)
        mp.screenshot(path=str(shots / "10b-now-playing-phone.png"))
        assert mp.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"), "now playing scrolls sideways"
        world.sessions[0]["Player"]["state"] = "paused"
        expect(mp.locator(".np-sync")).to_contain_text("Paused", timeout=6000)
        world.sessions[:] = []
        expect(mp.locator(".np-empty h1")).to_have_text("Nothing is playing", timeout=6000)
        ok("Now playing on a phone follows any player through Plex: the fact on screen, pause, and stop")
        # Same title and player. A late response from a previous cut must never replace the new facts.
        cut = browser.new_page()
        current = {"id": "a", "item": "101", "title": "Example", "player": {"id": "tv"},
                   "mine": True, "position_ms": 1000, "state": "paused", "notes_url": "/test-notes?version=0"}
        held = []
        cut.route("**/api/ui/now-playing", lambda route: route.fulfill(json={"sessions": [current]}))

        def facts(route):
            if route.request.url.endswith("=0"):
                held.append(route)
            else:
                route.fulfill(json={"notes": [dict(first, text="Second cut", start_ms=0, duration_ms=6000)]})

        cut.route("**/test-notes?version=*", facts)
        cut.route("**/api/ui/now-playing", lambda route: route.fulfill(json={"reading": True, "sessions": []}), times=1)
        with cut.expect_request("**/test-notes?version=0", timeout=10000):
            cut.goto(BASE + "/now", wait_until="domcontentloaded")
            expect(cut.locator(".np-empty h1")).to_have_text("Reading your Plex library…")
            ok("Now playing explains a pending first scan while the Plex copy is unknown")
        current["notes_url"] = "/test-notes?version=1"
        expect(cut.locator(".np-now p")).to_have_text("Second cut")
        with cut.expect_event("requestfinished", predicate=lambda req: req.url.endswith("test-notes?version=0")):
            held[0].fulfill(json={"notes": [dict(first, text="Old cut", start_ms=0, duration_ms=6000)]})
        cut.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())))")
        expect(cut.locator(".np-now p")).to_have_text("Second cut")
        current.update(state="playing", age_ms=120_000, position_ms=220_000, rate=1)
        expect(cut.locator(".np-sync")).to_contain_text("Lost the player · 2:10", timeout=7000)
        expect(cut.locator(".np-now, .np-next")).to_have_count(0)
        current.update(state="paused", position_ms=1000)
        expect(cut.locator(".np-sync")).to_contain_text("Paused · 0:01", timeout=7000)
        expect(cut.locator(".np-now p")).to_have_text("Second cut")
        current.update(state="playing", age_ms=0, position_ms=1000)
        expect(cut.locator(".np-sync")).to_contain_text("In sync", timeout=7000)
        ok("Now playing stops at the last reliable position and resumes with the player")
        cut.close()
        ok("Now playing reloads a changed cut and ignores the earlier response")

        req = httpx.post(BASE + "/api/v1/pair", json={"name": "Charles's iPhone"}).json()
        page.goto(BASE + "/settings")
        approve = page.locator("#pair-waiting").get_by_role("button", name="Approve")
        expect(approve).to_be_visible(timeout=8000)
        expect(page.locator("#pair-waiting")).to_contain_text(req["code"])
        page.locator("#phones").screenshot(path=str(shots / "10c-approve-phone.png"))
        approve.click()
        expect(page.locator("#pair-list")).to_contain_text("Charles's iPhone", timeout=6000)
        token = httpx.get(BASE + f"/api/v1/pair/{req['request']}").json()["token"]
        assert httpx.get(BASE + "/api/v1/now-playing").status_code == 401
        assert httpx.get(BASE + "/api/v1/now-playing", headers={"Authorization": "Bearer " + token}).json() == {"sessions": []}
        ok("a phone pairs with a code the owner approves in Settings, and only paired phones see what's playing")

        # 12. Paste notes from an AI chat
        page.goto(BASE + "/title/101")
        expect(page.locator(".note")).to_have_count(5, timeout=10000)
        page.get_by_role("button", name="Import facts").click()
        page.locator("#imp-text").fill(json.dumps({"notes": [{
            "time": "0:00:09", "line": "Welcome to Gull Rock",
            "text": "The keeper's cottage set was built from scratch beside the real lighthouse tower.",
            "category": "production", "source": {"name": "Wikipedia", "url": "https://en.wikipedia.org/wiki/X",
                                                 "quote": "A cottage set was constructed next to the tower for filming."}},
            {"time": "0:00:20", "text": "This one has no proof."}]}))
        page.get_by_role("button", name="Check facts", exact=True).click()
        expect(page.locator("#imp-out")).to_contain_text("1 new fact · 1 needs a fix", timeout=10000)
        expect(page.locator("#imp-out")).to_contain_text("Fact 2 (“This one has no proof.”): No source.")
        expect(page.get_by_role("button", name="Add 1 fact", exact=True)).to_be_enabled()
        expect(page.locator("#imp-advanced")).to_be_hidden()
        expect(page.locator("#imp-replace")).to_be_disabled()
        page.locator("#imp").scroll_into_view_if_needed()
        shot("11-import")
        ok("pasted JSON notes are checked before anything is added, each problem named")

        # 12. Quality tiers (SPEC 3.8): a small medal by the community's name, its meaning one click away
        page.goto(BASE + "/")
        expect(page.locator('tr:has-text("Harbor Lights") .medal.silver')).to_have_count(1, timeout=10000)
        page.goto(BASE + "/title/102")
        q = page.locator("#quality details.quality").first
        expect(q.locator(".medal.silver")).to_have_attribute("aria-label", "Community: Silver")
        expect(q).to_contain_text("Silver")
        q.locator("summary").click()
        expect(q).to_contain_text("To reach Gold")
        expect(q).to_contain_text("No fact from 1:27:04 to 1:45:07")
        shot("12-quality")
        ok("community tiers show as a small medal in the Library and on the title page, with what the next tier needs")
        check_library_jobs(browser, shots)
        ok("library scans, duplicate clicks, changed usage limits and interrupted submissions")
        check_keeping_the_place(browser)
        ok("the keyboard and clicks keep their place while the Library is drawn again; links into Settings stop in view")
        check_settings_saves(browser, shots)
        ok("Settings keeps limits and saved choices through invalid entries and interrupted saves")
        check_settings_updates(browser, shots)
        ok("Settings shows current changes, remembers dismissal and recovers interrupted reads")
        check_note_sharing(browser)
        ok("GitHub sharing uses saved notes, recovers failed requests and offers a copyable long draft")
        check_posters(browser)
        ok("titles show their posters, and a plain tile when there is no artwork")
        check_library_place(browser)
        ok("the Library keeps its place, shows open from the keyboard, and the API page works by itself")
        check_fact_list(browser)
        ok("facts read as a list, open to edit, and keep an edit when closed")
        check_editor_recovery(browser)
        ok("the editor preserves drafts and timing across conflicting actions and failed saves")
        check_title_page_goes_on(browser)
        ok("a title's page goes on by itself when the server drops out while facts are being made")
        check_editor_language(browser)
        ok("facts typed on a title's page are saved in the language facts are shown in")
        check_rewind_history(browser)
        ok("rewound facts appear once and history survives a brief interruption on the same screen")
        check_screen_selection(browser)
        ok("two screens with a shared or absent device ID keep separate positions and fact history")
        check_notification_clock(browser)
        ok("a failed notes request recovers and the countdown follows playback speed")
        browser.close()
        if os.environ.get("CHECK_WEBKIT"):
            webkit = pw.webkit.launch()
            check_first_open(webkit, root, shots)
            logs.setup(store)
            check_first_day(webkit, root)
            logs.setup(store)
            check_library_filters(webkit, shots)
            check_library_jobs(webkit, shots)
            check_settings_saves(webkit, shots)
            check_settings_updates(webkit, shots)
            check_note_sharing(webkit)
            check_editor_recovery(webkit)
            check_rewind_history(webkit)
            check_screen_selection(webkit)
            check_notification_clock(webkit)
            webkit.close()
            ok("WebKit opens the Library before a slow scan, retains search, and browses 15,065 titles")

    # ---- check what landed on disk ----
    movies = root / "media" / "Movies"
    a_srt = movies / "The Lighthouse Keeper (1994)" / "The Lighthouse Keeper (1994).zxx.srt"
    b_srt = movies / "Harbor Lights (1996)" / "Harbor Lights (1996).zxx.srt"
    assert a_srt.exists() and b_srt.exists()
    assert not (movies / "Fogbound (2001)" / "Fogbound (2001).zxx.srt").exists()
    a = read_srt(a_srt)
    assert a[0].start_ms == 8000 and "Gull Rock is really Maine's" in a[0].text, a[0]
    ok(f"trivia subtitle written next to the MKV with {len(a)} cues, starting on the right line, with the edit")
    comb = read_srt(a_srt.with_name("The Lighthouse Keeper (1994).mis.srt"))
    both = [c for c in comb if "\u24d8" in c.text and "Gull Rock" in c.text and "Welcome to Gull Rock" in c.text]
    assert both and all(x.end_ms <= y.start_ms for x, y in zip(comb, comb[1:]))
    ok("dialogue + trivia track written too: both on screen together, no overlapping cues")
    assert find_subtitles_check(movies / "The Lighthouse Keeper (1994)" / "The Lighthouse Keeper (1994).mkv")
    ok("Factrack's own tracks are never mistaken for the film's dialogue on the next run")
    b = read_srt(b_srt)
    assert [c.start_ms for c in b] == [47000, 302000], [c.start_ms for c in b]
    ok("community track re-synced to a copy with 12 extra seconds (35 s → 47 s, 290 s → 302 s)")

    track = store.load_track("movies/tt9000001")
    assert validate_track({k: v for k, v in track.items() if k != "rejected"}) == []
    assert track["notes"][0]["reviewed"] is True
    assert track["notes"][0]["sources"][0]["url"] == "https://en.wikipedia.org/w/index.php?oldid=1188000123"
    assert a_srt.read_text(encoding="utf-8") == to_srt(compile_track(track, "official", "heavy", "en"), store.settings.sub_prefix)
    ok("saved track passes validation, proof links the exact Wikipedia revision, .srt matches the spec renderer")
    assert set(world.refreshed) >= {"101", "102"}
    ok("asked Plex to refresh both titles")

    api = httpx.get(BASE + "/api/v1/tracks/tt9000001").json()
    window = httpx.get(BASE + "/api/v1/tracks/tt9000001/notes", params={"from_ms": 100000, "to_ms": 200000}).json()
    srt_api = httpx.get(BASE + "/api/v1/tracks/tt9000001.srt").text
    assert len(api["notes"]) == 5 and "rejected" not in api
    assert [n["id"] for n in window["notes"]] == ["n02", "n03"]
    assert srt_api == a_srt.read_text(encoding="utf-8")
    ok("REST API serves the track, a time window, and the same .srt")

    fitted = httpx.get(BASE + "/api/v1/plex/102/notes").json()
    assert fitted["fitted_to_file"] and [n["start_ms"] for n in fitted["notes"]] == [47000, 302000], fitted
    assert all(n["contribute_url"].startswith("https://github.com/cmgfender/factrack/issues/new?template=note.yml")
               for n in fitted["notes"]), fitted
    ok("player-app endpoint returns notes already timed to the user's exact file, each with a ready-filled contribute link")

    # Setup leaves spoilers off; these comparisons are about every fact.
    httpx.post(BASE + "/api/ui/settings", json={"notes_spoilers": True}).raise_for_status()
    # Light / Medium / Heavy: switching rewrites every subtitle file from the saved notes, no AI involved
    calls_before = ai.calls
    httpx.post(BASE + "/api/ui/settings", json={"notes_level": "light"}).raise_for_status()
    for _ in range(50):
        if sum("\u24d8" in c.text for c in read_srt(a_srt)) == 1 and len(read_srt(b_srt)) == 1:
            break
        time.sleep(0.1)
    light = read_srt(a_srt)
    starts = [c for c in light if "\u24d8" in c.text]  # each note's first page carries the prefix
    assert len(starts) == 1 and "Gull Rock" in starts[0].text, light  # 12 min spacing: one note in a 9.5 min film
    assert [c.start_ms for c in read_srt(b_srt)] == [302000], read_srt(b_srt)  # the master ranks c2 first
    assert ai.calls == calls_before
    heavy = httpx.get(BASE + "/api/v1/tracks/tt9000001", params={"level": "heavy"}).json()
    assert len(heavy["notes"]) == 5 and heavy["selection"] == {"set": "official", "level": "heavy"}
    bundle = httpx.get(BASE + "/api/v1/tracks/tt9000001/bundle").json()
    assert bundle["format"] == "factrack-bundle/0.2" and len(bundle["official"]) == 5
    ok("switching to Light rewrote the subtitles from the ranked master; apps can still ask for any level or the full bundle")

    # Kinds of notes, and a different community
    every = httpx.get(BASE + "/api/v1/tracks/tt9000001", params={"level": "heavy"}).json()["notes"]
    kinds = {n.get("category", "other") for n in every}
    pick = sorted(kinds)[0]
    only = httpx.get(BASE + "/api/v1/tracks/tt9000001", params={"level": "heavy", "categories": pick}).json()
    assert only["notes"] and all(n.get("category", "other") == pick for n in only["notes"]), only
    assert only["selection"]["categories"] == [pick]
    assert httpx.get(BASE + "/api/v1/tracks/tt9000001", params={"categories": "bloopers"}).status_code == 400
    goofs = httpx.get(BASE + "/api/v1/tracks/tt9000001", params={"level": "heavy", "categories": "goofs"}).json()
    assert all(n["category"] in ("continuity", "factual-error", "crew-visible", "anachronism", "revealing-mistake")
               for n in goofs["notes"])
    s1 = httpx.post(BASE + "/api/ui/settings", json={"community_repo": "someone/factrack-fork"}).json()
    assert s1["community_url"] == "https://raw.githubusercontent.com/someone/factrack-fork/dist", s1
    assert httpx.post(BASE + "/api/ui/settings", json={"community_repo": "not a repo"}).status_code == 400
    s2 = httpx.post(BASE + "/api/ui/settings", json={"community_repo": ""}).json()
    assert s2["community_repo"] == "cmgfender/factrack" and s2["community_url"].endswith("/cmgfender/factrack/dist"), s2
    ok("kinds of notes (?categories=goofs) and a different community repository are the user's choice")

    vtt = httpx.get(BASE + "/api/v1/tracks/tt9000001.vtt", params={"level": "heavy"})
    assert vtt.headers["content-type"].startswith("text/vtt") and vtt.text.startswith("WEBVTT\n\n1\n00:00:"), vtt.text[:80]
    nospoil = httpx.get(BASE + "/api/v1/tracks/tt9000001", params={"level": "heavy", "spoilers": "false"}).json()
    assert nospoil["selection"].get("spoilers") is False, nospoil["selection"]
    wk = httpx.get(BASE + "/.well-known/factrack").json()
    assert wk["factrack"] == "0.2" and wk["api"] == "/api/v1" and "vtt" in wk["formats"], wk
    ok("WebVTT for browsers and Apple players, a no-spoilers switch, and a discovery address for apps")

    # More than one note repository: a friend's is merged after the default and fitted to this copy
    s3 = httpx.post(BASE + "/api/ui/settings", json={"community_extra": [{"name": "Friend", "repo": "friend/notes"}]}).json()
    assert s3["community_extra"] == [{"name": "Friend", "repo": "friend/notes", "enabled": True,
                                      "url": "https://raw.githubusercontent.com/friend/notes/dist"}], s3
    assert httpx.post(BASE + "/api/ui/settings", json={"community_extra": [{"repo": "not a repo"}]}).status_code == 400
    repos = httpx.get(BASE + "/api/v1/tracks/movies/tt9000002/quality").json()["repositories"]
    assert [r["name"] for r in repos] == ["cmgfender/factrack", "Friend"], repos
    assert repos[0]["quality"]["en"]["tier"] == "silver" and repos[1]["quality"]["en"]["tier"] in ("bronze", "silver", "gold")
    ok("each note repository's tier: the default's as published, a friend's that grades nothing graded here")
    tested = httpx.post(BASE + "/api/ui/community/test").json()
    assert "cmgfender/factrack: 1 title" in tested["message"] and "Friend: 1 title" in tested["message"], tested
    many = httpx.get(BASE + "/api/v1/plex/102/notes", params={"source": "community", "level": "heavy"}).json()
    got = {n["id"]: (n["start_ms"], n["text"]) for n in many["notes"]}
    assert {k: v[0] for k, v in got.items()} == {"c1": 47000, "f1": 162000, "c2": 302000}, got
    assert got["c2"][1].startswith("The cast wore wetsuits"), got  # the default repository wins a shared id
    off = httpx.post(BASE + "/api/ui/settings", json={"community_extra": [dict(s3["community_extra"][0], enabled=False)]})
    off.raise_for_status()
    few = httpx.get(BASE + "/api/v1/plex/102/notes", params={"source": "community", "level": "heavy"}).json()
    assert [n["id"] for n in few["notes"]] == ["c1", "c2"], few
    httpx.post(BASE + "/api/ui/settings", json={"community_extra": []}).raise_for_status()
    ok("more than one note repository: each merged after the default, fitted to this copy, and switchable")

    states = {k: store.get_state(k)["status"] for k in ("101", "102", "103")}
    assert states == {"101": "ready", "102": "ready", "103": "no-subs"}, states
    (root / "e2e-result.json").write_text(json.dumps({"checks": checks, "states": states}, indent=2))
    print(f"\nAll {len(checks)} checks passed. Screenshots in {shots}")
    server.should_exit = True


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/factrack-e2e"))
