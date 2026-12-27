"""A media server that takes seconds for every answer, or whose computer is off, doesn't hold up a long job."""

import json
import time

import httpx
import pytest

from factrack.config import Store
from factrack.service import Service
from test_leftovers import Home


class Slow:
    """Jellyfin with one library of films; every answer about new files takes `delay` seconds."""

    def __init__(self, media, delay):
        self.media, self.delay, self.asked, self.up = media, delay, [], True

    def __call__(self, q):
        p = q.url.path
        if p.endswith("/Refresh"):
            time.sleep(self.delay)
            self.asked.append(p.split("/")[2])
            if not self.up:
                raise httpx.ConnectTimeout("no answer")
            return httpx.Response(204)
        if p == "/Sessions":
            return httpx.Response(200, json=[])
        if p.endswith("/Views"):
            return httpx.Response(200, json={"Items": [{"Id": "lm", "Name": "Films", "CollectionType": "movies"}]})
        if p == "/Library/VirtualFolders":
            return httpx.Response(200, json=[{"ItemId": "lm", "Name": "Films", "Locations": [str(self.media)]}])
        rows = [{"Id": f"f{n}", "Type": "Movie", "Name": f"Film {n}", "ProductionYear": 2001, "Path": str(v),
                 "ProviderIds": {"Imdb": f"tt{n:07}"}, "MediaSources": [{"Id": f"f{n}", "Path": str(v)}]}
                for n in range(1, 9) for v in self.media.glob(f"Film {n} */*.mkv")]
        return httpx.Response(200, json={"Items": rows, "TotalRecordCount": len(rows)})


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(Service, "APP_SLOW_S", 0.05)
    h = Home(tmp_path)
    text = h.film(1).with_name("Film 1.en.srt").read_bytes()
    for n in range(3, 9):
        folder = h.media / f"Film {n} (2001) {{imdb-tt{n:07}}}"
        folder.mkdir()
        (folder / f"Film {n}.mkv").write_bytes(b"video")
        (folder / f"Film {n}.en.srt").write_bytes(text)
        h.repo.bundles[f"movies/tt{n:07}"] = json.loads(json.dumps(h.repo.bundles["movies/tt0000001"]).replace(
            "tt0000001", f"tt{n:07}"))
    h.svc.forget_community(None)
    h.app = Slow(h.media, 0.1)
    h.svc.media_transport = httpx.MockTransport(h.app)
    h.svc.change_media("jellyfin", server_id="s", jellyfin_url="http://tower:8096", jellyfin_token="t",
                       jellyfin_user_id="u", jellyfin_name="Tower")
    return h


def _all(home):
    assert home.c.post("/api/ui/jellyfin/libraries", json={"keys": ["lm"]}).status_code == 200
    home.c.post("/api/ui/run-missing")
    home.idle()
    assert [home.state(n)["status"] for n in range(1, 9)] == ["ready"] * 8


@pytest.mark.parametrize("up", [True, False])
def test_it_isnt_waited_for_with_every_title(home, up):
    home.app.up = up
    _all(home)
    assert 1 <= len(home.app.asked) <= 3  # the first, and the last (no other waits for it)
    waiting = [n for n in range(1, 9) if home.state(n).get("tell_app")]
    assert len(waiting) >= 5 and all("Factrack asks again by itself" in home.state(n)["message"] for n in waiting)
    home.app.up = True
    assert home.svc.tell_apps() == len(waiting)
    assert set(home.app.asked) == {f"f{n}" for n in range(1, 9)}
    assert not any(home.state(n).get("tell_app") or "asks again" in home.state(n)["message"] for n in range(1, 9))


def test_a_quick_one_is_told_at_once(home):
    home.app.delay = 0
    _all(home)
    assert len(home.app.asked) == 8 and home.svc.tell_apps() == 0


def test_telling_it_later_goes_in_turns(home, monkeypatch):
    """The same thread looks for new facts and titles: it isn't kept from that for hours."""
    _all(home)
    monkeypatch.setattr(Service, "TELL_S", 0.25)
    before = sum(bool(home.state(n).get("tell_app")) for n in range(1, 9))
    told = home.svc.tell_apps()
    assert 1 <= told < before
    for _ in range(9):
        told += home.svc.tell_apps()
    assert told == before


def test_files_that_went_are_told_later_too(home):
    """Taking a title's files away while the media server was off: it went on offering them until its own next scan."""
    _all(home)
    home.svc.tell_apps()
    home.app.up = False
    home.repo.bundles.pop("movies/tt0000005")
    home.svc.forget_community(None)
    home.svc.enqueue("jellyfin-f5", "community")
    home.idle()
    assert home.state(5)["status"] == "missing" and home.state(5)["tell_app"]
    home.app.up, home.app.asked = True, []
    assert home.svc.tell_apps() == 1 and home.app.asked == ["f5"]


def test_who_is_watching_is_asked_less_often_when_that_takes_long(tmp_path, monkeypatch):
    svc = Service(Store(tmp_path))
    clock, asked = [100.0], []
    monkeypatch.setattr("factrack.service.time.monotonic", lambda: clock[0])

    class Server:
        def _get(self, path):
            asked.append(clock[0])
            clock[0] += 20
            return []

    monkeypatch.setattr(svc, "media_server", lambda kind: Server())
    from factrack.plex import PlexItem
    item = PlexItem("jellyfin-1", "Film", 2001, "movie", ["/m/a.mkv"], source="jellyfin")
    for _ in range(8):
        assert svc.being_watched(item) is False
        clock[0] += 15
    assert asked == [100.0, 180.0]
