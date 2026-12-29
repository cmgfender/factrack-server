"""What real Plex, Jellyfin and Emby servers do that the simpler fakes in the other tests don't: versions and later
parts that are items of their own, fields Emby gives only when asked, and files renamed without any other sign."""
import httpx
import pytest
from test_media_sources import FakeMediaServer, _bundle, _note, _starts, _video

from factrack import jellyfin as jf
from factrack import nowplaying as np
from factrack.config import Store
from factrack.service import Service

FOLDER = "movies/Gull Rock (2026)"


class VersionsServer(FakeMediaServer):
    """One film kept as `versions`, each a list of files (more than one: split, the rest are additional parts)."""

    def __init__(self, kind):
        super().__init__(kind)
        self.versions, self.saved, self.asked, self.film_id = [["Gull Rock - 1080p.mkv"]], [], [], "m5"

    def path(self, name):
        return f"{self.root}/{FOLDER}/{name}"

    def ids(self, slot):
        """(the version's item id, its source id): the film's own first"""
        item = self.film_id if slot == 0 else f"v{slot}"
        return item, f"mediasource_{item}" if self.kind == "emby" else item

    def __call__(self, request):
        p, q = request.url.path, request.url.params
        if self.authed(request):
            self.asked.append(p)
            fields = q.get("Fields", "").split(",")
            if p.endswith("/AdditionalParts"):
                slot = next((i for i in range(len(self.versions)) if p == f"/Videos/{self.ids(i)[0]}/AdditionalParts"), None)
                if slot is None:
                    return httpx.Response(404)
                rows = []
                for n, name in enumerate(self.versions[slot][1:], 1):
                    row = {"Id": f"{self.ids(slot)[0]}p{n}", "Type": "Video", "RunTimeTicks": 36_000_000_000}
                    if self.kind == "jellyfin" or "Path" in fields:
                        row["Path"] = self.path(name)
                    rows.append(row)
                return httpx.Response(200, json={"Items": rows, "TotalRecordCount": len(rows)})
            if p == "/Items/Counts":
                return httpx.Response(200, json={"MovieCount": 1})
            if p == "/Items":
                return httpx.Response(200, json={"Items": [self.film(fields)] * bool(self.saved)
                                                 if len(self.saved) < 2 else [{"Id": f"x{i}"} for i in range(100)]})
            if p == "/Users/u1/Items" and q.get("ParentId") == "lm" and q.get("IncludeItemTypes") == "Movie,Episode":
                return httpx.Response(200, json={"Items": [self.film(fields)][int(q.get("StartIndex", 0)):],
                                                 "TotalRecordCount": 1})
        return super().__call__(request)

    def film(self, fields):
        every = self.kind == "jellyfin" or "AlternateMediaSources" in fields
        sources = []
        for slot, files in enumerate(self.versions if every else self.versions[:1]):
            item, source = self.ids(slot)
            sources.append({"Id": source, "Path": self.path(files[0]), "RunTimeTicks": 36_000_000_000,
                            **({"ItemId": item} if self.kind == "emby" else {})})
        return {"Id": self.film_id, "Type": "Movie", "Name": "Gull Rock", "ProductionYear": 2026,
                "ProviderIds": {"Imdb": "tt0111161"}, "Path": self.path(self.versions[0][0]), "MediaSources": sources,
                **({"PartCount": len(self.versions[0])} if self.kind == "jellyfin" or "PartCount" in fields else {})}

    def play(self, item, source=None, kind="Video", ticks=100_000_000):
        return {"Id": "s1", "UserId": "u1", "NowPlayingItem": {"Id": item, "Type": kind, "Name": "x"},
                "PlayState": {"PositionTicks": ticks, **({"MediaSourceId": source} if source else {})}}


def setup(tmp_path, kind, versions, monkeypatch):
    monkeypatch.setattr("factrack.service.video_duration_ms", lambda v: None)
    fake = VersionsServer(kind)
    fake.versions = versions
    media = tmp_path / "media"
    for name in [n for v in versions for n in v]:
        _video(media, f"{FOLDER}/{name}")
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, auto_new_media=True, community_enabled=False, notes_level="heavy",
                          path_mappings={"/data": str(media)},
                          **{f"{kind}_url": "http://tower:8096", f"{kind}_token": "tok-123", f"{kind}_user_id": "u1",
                             f"{kind}_libraries": ["lm"]})
    svc = Service(store, media_transport=httpx.MockTransport(fake))
    svc.scan()
    store.save_track("movies/tt0111161", _bundle())
    return fake, store, svc, media / FOLDER


def facts(folder):
    return sorted(p.name.split(".Factrack")[0] for p in folder.glob("*.Factrack.zxx.srt"))


@pytest.mark.parametrize("kind", ["jellyfin", "emby"])
def test_every_version_gets_its_facts(tmp_path, kind, monkeypatch):
    _, _, svc, folder = setup(tmp_path, kind, [["Gull Rock - 1080p.mkv"], ["Gull Rock - 4K.mkv"]], monkeypatch)
    assert svc.publish(f"{kind}-m5")["status"] == "ready"
    assert facts(folder) == ["Gull Rock - 1080p", "Gull Rock - 4K"]


@pytest.mark.parametrize("kind", ["jellyfin", "emby"])
def test_later_parts_of_any_version_get_their_facts(tmp_path, kind, monkeypatch):
    _, store, svc, folder = setup(tmp_path, kind, [["Gull Rock - 1080p.mkv"], ["Gull Rock - 4K - cd1.mkv", "Gull Rock - 4K - cd2.mkv"]],
                                  monkeypatch)
    store.save_track("movies/tt0111161", dict(_bundle(), official=["n1", "n2"], notes=[
        _note("n1", 10_000), _note("n2", 3_610_000)]))
    assert svc.publish(f"{kind}-m5")["status"] == "ready"
    assert "Gull Rock - 4K - cd2" in facts(folder)
    assert _starts(folder / "Gull Rock - 4K - cd2.Factrack.zxx.srt") == [10_000]


@pytest.mark.parametrize("kind", ["jellyfin", "emby"])
def test_a_version_added_renamed_or_removed_later_is_noticed(tmp_path, kind, monkeypatch):
    from factrack.web.app import library_watch
    fake, store, svc, folder = setup(tmp_path, kind, [["Gull Rock - 1080p.mkv"]], monkeypatch)
    svc.publish(f"{kind}-m5")
    svc.enqueue = lambda *a, **kw: None  # (nothing is compared while titles wait to be written)
    last = {}
    library_watch(store, svc, last)
    library_watch(store, svc, last)
    asked = len(fake.asked)
    library_watch(store, svc, last)
    assert "/Users/u1/Items" not in fake.asked[asked:]  # a quiet server isn't read again

    fake.versions.append(["Gull Rock - 4K.mkv"])
    _video(folder.parent.parent, f"{FOLDER}/Gull Rock - 4K.mkv")
    library_watch(store, svc, last)
    assert len(svc.items[f"{kind}-m5"].files) == 1  # (nothing says so before the server has saved the film)
    fake.saved = ["m5"]
    library_watch(store, svc, last)
    assert len(svc.items[f"{kind}-m5"].files) == 2

    fake.versions[1] = ["Gull Rock - 2160p.mkv"]
    library_watch(store, svc, last)
    assert svc.items[f"{kind}-m5"].files[1].endswith("2160p.mkv")
    fake.versions.pop()
    library_watch(store, svc, last)
    assert len(svc.items[f"{kind}-m5"].files) == 1
    asked = len(fake.asked)
    library_watch(store, svc, last)
    assert "/Users/u1/Items" not in fake.asked[asked:]  # still said to be saved, but as it is already known


def test_a_server_that_saved_its_whole_library_is_read_again(tmp_path, monkeypatch):
    fake, _, svc, _ = setup(tmp_path, "jellyfin", [["Gull Rock - 1080p.mkv"]], monkeypatch)
    assert svc.versions_changed(0) is False
    fake.saved = ["many", "more"]  # (as many rows as are compared one by one)
    assert svc.versions_changed(0) is True


def test_versions_are_compared_once_the_titles_being_written_are_done(tmp_path, monkeypatch):
    from factrack.web.app import library_watch
    fake, store, svc, _ = setup(tmp_path, "jellyfin", [["Gull Rock - 1080p.mkv"]], monkeypatch)
    last = {}
    library_watch(store, svc, last)
    asked = []
    monkeypatch.setattr(svc, "versions_changed", lambda since: asked.append(since) or False)
    looked, svc.current = last["looked"], "jellyfin-m5"
    library_watch(store, svc, last)
    assert not asked and last["looked"] == looked  # what was saved meanwhile is still looked at afterwards
    svc.current = None
    library_watch(store, svc, last)
    assert asked == [looked - 120]


@pytest.mark.parametrize("kind", ["jellyfin", "emby"])
def test_a_removed_version_leaves_no_facts_behind(tmp_path, kind, monkeypatch):
    fake, _, svc, folder = setup(tmp_path, kind, [["Gull Rock - 1080p.mkv"], ["Gull Rock - 4K.mkv"]], monkeypatch)
    svc.publish(f"{kind}-m5")
    fake.versions.pop()
    (folder / "Gull Rock - 4K.mkv").unlink()
    svc.scan()
    assert facts(folder) == ["Gull Rock - 1080p"]


def test_a_removed_version_is_cleared_when_the_film_comes_back_under_another_id(tmp_path, monkeypatch):
    """Jellyfin names a film by its first version: with that one gone, the film has the other one's id."""
    fake, _, svc, folder = setup(tmp_path, "jellyfin", [["Gull Rock - 1080p.mkv"], ["Gull Rock - 4K.mkv"]], monkeypatch)
    svc.publish("jellyfin-m5")
    fake.versions.pop(0)
    fake.film_id = "v1"
    (folder / "Gull Rock - 1080p.mkv").unlink()
    svc.scan()
    assert "jellyfin-v1" in svc.items and "jellyfin-m5" not in svc.items
    assert facts(folder) == ["Gull Rock - 4K"]


@pytest.mark.parametrize("kind", ["jellyfin", "emby"])
def test_a_version_or_later_part_played_as_an_item_of_its_own(tmp_path, kind, monkeypatch):
    fake, _, svc, _ = setup(tmp_path, kind, [["Gull Rock - 1080p - cd1.mkv", "Gull Rock - 1080p - cd2.mkv"], ["Gull Rock - 4K.mkv"]],
                            monkeypatch)
    copies = jf.SessionCopies(kind)

    def known(item):
        found = copies.alias(svc.items, item)
        return (svc.items[f"{kind}-{found[0]}"], found[2]) if found else None

    def now(*a, **kw):
        return np.server_sessions([fake.play(*a, **kw)], "u1", lambda it, ps: copies.resolve(svc.items, it, ps),
                                  known)
    (version,) = now("v1")
    assert (version["item"], version["media_version"], version["position_ms"]) == ("m5", 1, 10_000)
    (part,) = now("m5p1")
    assert (part["item"], part["media_version"], part["position_ms"]) == ("m5", 0, 3_610_000)  # an hour, and 10 s
    assert now("trailer") == []  # a video that isn't in the library is still nobody's


class RenamedInPlex:
    """Plex keeps a title's key and dates when its file gets another name, and "content changed" stays as it was."""

    def __init__(self):
        self.file, self.scanned, self.listed = "/data/movies/A.mkv", 100, 0

    def __call__(self, request):
        p = request.url.path
        if p == "/library/sections":
            return httpx.Response(200, json={"MediaContainer": {"Directory": [
                {"key": "1", "type": "movie", "title": "Films", "contentChangedAt": 7, "scannedAt": self.scanned}]}})
        if p == "/library/sections/1/all":
            self.listed += 1
            return httpx.Response(200, json={"MediaContainer": {"Metadata": [
                {"ratingKey": "5", "type": "movie", "title": "A", "year": 2001, "Guid": [{"id": "imdb://tt0111161"}],
                 "Media": [{"id": 1, "Part": [{"file": self.file}]}]}]}})
        return httpx.Response(200, json={"MediaContainer": {}})


def test_a_file_renamed_in_plex_is_noticed(tmp_path):
    from factrack.web.app import library_watch
    plex = RenamedInPlex()
    store = Store(tmp_path)
    store.update_settings(setup_complete=True, auto_new_media=True, community_enabled=False, plex_url="http://plex:32400",
                          plex_token="t", libraries=["1"])
    svc = Service(store, plex_transport=httpx.MockTransport(plex))
    svc.scan()
    last = {}
    for _ in range(3):
        library_watch(store, svc, last)
    listed = plex.listed
    library_watch(store, svc, last)
    assert plex.listed == listed  # Plex hasn't looked through the library: it isn't read
    plex.scanned = 200
    library_watch(store, svc, last)
    library_watch(store, svc, last)
    assert plex.listed == listed + 1  # looked, and nothing differs: compared once
    plex.scanned, plex.file = 300, "/data/movies/B.mkv"
    library_watch(store, svc, last)
    assert svc.items["5"].files == ["/data/movies/B.mkv"]


def test_a_plex_player_let_in_without_signing_in_is_the_owner():
    row = {"type": "movie", "ratingKey": "5", "title": "A", "sessionKey": "3", "viewOffset": 9000, "User": {},
           "Player": {"state": "playing", "machineIdentifier": "tv", "userID": 1}}
    assert np.plex_sessions({"Metadata": [row]})[0]["mine"] is True
    assert np.plex_sessions({"Metadata": [{**row, "User": {"id": "42"}}]})[0]["mine"] is False
    assert np.plex_sessions({"Metadata": [{**row, "Player": {**row["Player"], "userID": 42}}]})[0]["mine"] is False
