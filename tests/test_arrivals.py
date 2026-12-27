"""Titles that came without anyone telling Factrack: while it was stopped, or in place of another one."""

import httpx
import pytest

from factrack.config import Store
from factrack.plex import MediaItem
from factrack.service import Service
from factrack.web.app import UNASKED, arrived_while_off, library_watch


def _movie(key, n, source="jellyfin"):
    return MediaItem(key, f"Film {n}", 2020, "movie", [f"/media/{key}.mkv"], imdb=f"tt000000{n}", source=source)


class Home:
    """A Jellyfin with some titles, and a Factrack that can be stopped and started again."""

    def __init__(self, tmp_path, monkeypatch, **settings):
        self.root, self.monkeypatch, self.queued, self.scans = tmp_path, monkeypatch, [], 0
        self.titles = {f"jellyfin-{n}": _movie(f"jellyfin-{n}", n) for n in (1, 2)}
        self.saved: list[tuple[float, str]] = []  # when Jellyfin saved which id
        self.asked: list[str] = []
        self.settings = {"setup_complete": True, "jellyfin_url": "http://jf:8096", "jellyfin_token": "t",
                         "jellyfin_user_id": "u", "jellyfin_libraries": ["a"], **settings}
        self.start()

    def answer(self, request):
        self.asked.append(request.url.path)
        if request.url.path == "/Items/Counts":
            return httpx.Response(200, json={"MovieCount": len(self.titles)})
        if request.url.path == "/Items":
            assert request.url.params["MinDateLastSaved"].endswith("Z") and request.url.params["UserId"] == "u"
            return httpx.Response(200, json={"Items": [{"Id": i} for _, i in self.saved]})
        return httpx.Response(404)

    def start(self):
        self.store = Store(self.root / "config")
        self.store.update_settings(**self.settings)
        self.service = Service(self.store, media_transport=httpx.MockTransport(self.answer))
        self.service._ensure_worker = lambda: None

        def scan():
            self.scans += 1
            return self.service._apply_scan(["jellyfin"], [], dict(self.titles), {})

        def enqueue(key, trigger="manual", from_ms=None):
            self.queued.append((key, trigger))
            self.store.set_state(key, status="queued", queued_by=trigger)
        self.monkeypatch.setattr(self.service, "scan", scan)
        self.monkeypatch.setattr(self.service, "enqueue", enqueue)
        self.last = {}

    def look(self):
        return library_watch(self.store, self.service, self.last)

    def finish(self):
        for key, _ in self.queued:
            self.store.set_state(key, status="ready", files=list(self.titles[key].files) if key in self.titles else [])
        self.queued.clear()
        self.store.flush_state()


@pytest.fixture
def home(tmp_path, monkeypatch):
    return Home(tmp_path, monkeypatch)


def test_a_film_that_came_while_factrack_was_stopped_gets_its_facts(home):
    home.service.scan()
    assert home.look() == [] and home.queued == []  # nobody asked facts for the first two
    home.start()
    home.titles["jellyfin-3"] = _movie("jellyfin-3", 3)
    home.service.scan()
    assert arrived_while_off(home.store, home.service) == ["jellyfin-3"] and home.queued == [("jellyfin-3", "new")]
    home.finish()
    assert home.look() == [] and arrived_while_off(home.store, home.service) == []  # once only


def test_the_watch_finds_it_when_the_media_server_started_later(home):
    home.service.scan()
    home.look()
    home.start()
    home.titles["jellyfin-3"] = _movie("jellyfin-3", 3)
    assert home.look() == []  # Jellyfin answers, but its titles weren't read yet
    assert arrived_while_off(home.store, home.service) == []
    home.service.scan()
    assert home.look() == ["jellyfin-3"]


def test_titles_read_after_the_first_look_are_not_a_library_of_new_ones(home, caplog):
    """The first look comes before the library was read. One new film in the next minutes made every title nobody had
    asked facts for a new one."""
    assert home.look() == []
    home.service.scan()
    home.titles["jellyfin-3"] = _movie("jellyfin-3", 3)
    with caplog.at_level("INFO", "factrack"):
        assert home.look() == ["jellyfin-3"] and home.queued == [("jellyfin-3", "new")]
    assert "New in the library: 1 title queued" in caplog.text


def test_without_a_note_from_before_nothing_is_new(home):
    home.service.scan()
    assert arrived_while_off(home.store, home.service) == []  # the first start after an update
    home.look()
    home.settings["jellyfin_libraries"] = ["a", "b"]
    home.start()
    home.titles["jellyfin-3"] = _movie("jellyfin-3", 3)
    home.service.scan()
    assert arrived_while_off(home.store, home.service) == [] == home.queued  # another library was chosen
    home.look()
    home.store.root.joinpath(UNASKED).write_text("{half a fi")
    assert arrived_while_off(home.store, home.service) == []


def test_a_library_that_could_not_be_read_is_not_new_when_it_is_back(home):
    home.service.scan()
    home.look()
    gone = home.titles.pop("jellyfin-2")
    home.service._apply_scan(["jellyfin"], [], dict(home.titles), {"jellyfin": "no answer"})
    home.last.clear()
    home.monkeypatch.setattr(home.service, "library_print", lambda: None)
    home.look()
    home.titles["jellyfin-2"] = gone
    home.start()
    home.service.scan()
    assert arrived_while_off(home.store, home.service) == []


def test_nothing_is_fetched_with_new_titles_switched_off(home):
    home.service.scan()
    home.look()
    home.settings["auto_new_media"] = False
    home.start()
    home.titles["jellyfin-3"] = _movie("jellyfin-3", 3)
    home.service.scan()
    assert arrived_while_off(home.store, home.service) == [] and home.look() == []
    assert not (home.store.root / UNASKED).exists()


def test_a_film_swapped_for_a_better_copy_is_noticed_though_the_counts_are_the_same(home):
    home.service.scan()
    home.look()
    scans = home.scans
    assert home.look() == [] and home.scans == scans  # nothing new: the library isn't read again
    del home.titles["jellyfin-2"]
    home.titles["jellyfin-9"] = _movie("jellyfin-9", 2)
    home.saved = [(0, "9"), (0, "1")]
    assert home.look() == ["jellyfin-9"] and home.queued == [("jellyfin-9", "new")]
    assert home.look() == [] and home.scans == scans + 1


def test_titles_of_a_library_that_was_not_chosen_are_read_for_once(home):
    home.service.scan()
    home.look()
    scans = home.scans
    home.saved = [(0, "77")]
    assert home.look() == [] and home.scans == scans + 1
    assert home.look() == [] and home.scans == scans + 1


def test_a_server_that_does_not_say_what_it_saved_changes_nothing(home, monkeypatch):
    home.service.scan()
    home.look()
    monkeypatch.setattr(home.service, "unread_titles", lambda since: (_ for _ in ()).throw(httpx.ReadTimeout("slow")))
    looked = home.last["looked"]
    assert home.look() == [] and home.last["looked"] == looked  # asked again from the same moment
