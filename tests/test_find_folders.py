"""Finding a media server's folders in this container: by name, and by the library's own files where names differ."""
import pytest

from factrack.plex import find_mapping


def _file(root, path):
    p = root / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x")
    return p


# What the media server calls the folder, one of its files, and where our container has it.
@pytest.mark.parametrize("location, inside, ours", [
    ("/data/tvshows", "Twin Peaks/S01E01.mkv", "TV"),                         # Jellyfin's Docker image, linuxserver
    ("/tv", "Twin Peaks/Season 1/S01E01.mkv", "Shows"),
    ("/data", "TV/Twin Peaks/S01E01.mkv", ""),                                # the whole share under another name
    ("/movies", "Heat (1995)/Heat.mkv", "data/media/films"),                  # the "TRaSH" layout
    ("D:\\Serien", "Twin Peaks\\S01E01.mkv", "tv"),                           # a media server on Windows
    ("/volume1/video/Films", "Am\u00e9lie (2001)/Am\u00e9lie.mkv", "Movies"),  # a NAS
])
def test_a_library_is_found_by_its_files_where_the_names_differ(tmp_path, location, inside, ours):
    media = tmp_path / "media"
    _file(media, "Kids/Up (2009)/Up.mkv")
    _file(media, "/".join(p for p in (ours, inside.replace("\\", "/")) if p))
    sep = "\\" if "\\" in location else "/"
    found = find_mapping(location, [f"{location}{sep}gone.mkv", location + sep + inside], [str(media)])
    assert found == str(media / ours if ours else media)


def test_the_right_one_of_two_folders_with_the_same_name(tmp_path):
    """/movies matched /media/Movies by name, though the library's films were on the other share."""
    media, other = tmp_path / "media", tmp_path / "media2"
    _file(media, "Movies/Up (2009)/Up.mkv")
    _file(other, "Movies/Heat (1995)/Heat.mkv")
    assert find_mapping("/movies", ["/movies/Heat (1995)/Heat.mkv"], [str(media), str(other)]) == str(other / "Movies")


def test_names_still_do_when_no_file_can_say(tmp_path):
    media = tmp_path / "media"
    (media / "Movies").mkdir(parents=True)
    assert find_mapping("/movies", [], [str(media)]) == str(media / "Movies")                          # an empty library
    assert find_mapping("/movies", ["/movies/Heat.mkv"], [str(media)]) == str(media / "Movies")        # not copied yet
    assert find_mapping("/shows", ["/shows/a/b.mkv"], [str(media), str(tmp_path / "none")]) is None    # not mounted


def test_a_big_library_isnt_searched_title_by_title(tmp_path, monkeypatch):
    media = tmp_path / "media"
    for i in range(400):
        (media / "Films" / f"Film {i}").mkdir(parents=True)
    _file(media, "z/tv/Twin Peaks/S01E01.mkv")
    looked = []
    import factrack.plex as plexmod
    real = plexmod.map_path
    monkeypatch.setattr(plexmod, "map_path", lambda f, m: looked.append(f) or real(f, m))
    assert find_mapping("/data/tvshows", ["/data/tvshows/Twin Peaks/S01E01.mkv"], [str(media)]) == str(media / "z/tv")
    assert len(looked) < 10


def test_setup_fills_in_a_jellyfin_tv_folder_with_another_name(tmp_path):
    """Jellyfin's Docker image calls it /data/tv, the share says "Series": the library came unticked with a red dot,
    and pressing Continue left every show without facts."""
    import httpx
    from fastapi.testclient import TestClient
    from factrack.config import Store
    from factrack.service import Service
    from factrack.web import app as appmod
    from test_media_sources import FakeMediaServer
    media = tmp_path / "media"
    _file(media, "Series/Twin Peaks/S01E02.mkv")
    _file(media, "movies/Heat (1995)/Heat.mkv")
    fake = FakeMediaServer()
    given = fake.items
    fake.items = lambda parent, types: [dict(r, Path=r["MediaSources"][0]["Path"]) if r.get("MediaSources") else r
                                        for r in given(parent, types)]
    store = Store(tmp_path / "config")
    store.update_settings(media_roots=[str(media)], community_enabled=False, jellyfin_url="http://tower:8096",
                          jellyfin_token=fake.token, jellyfin_user_id="u1")
    c = TestClient(appmod.create_app(store, Service(store, media_transport=httpx.MockTransport(fake)), background=False))
    movies, shows = c.get("/api/ui/jellyfin/libraries").json()
    assert movies["paths"] == [{"plex": "/data/movies", "local": str(media / "movies"), "ok": True}]
    assert shows["paths"] == [{"plex": "/data/tv", "local": str(media / "Series"), "ok": True}]
    # what the owner chose stays, whatever is in it
    store.update_settings(path_mappings={"/data/tv": str(media / "movies")})
    assert c.get("/api/ui/jellyfin/libraries").json()[1]["paths"][0]["local"] == str(media / "movies")


def test_setup_fills_in_a_plex_folder_with_another_name(tmp_path):
    import httpx
    from fastapi.testclient import TestClient
    from factrack.config import Store
    from factrack.service import Service
    from factrack.web import app as appmod
    media = tmp_path / "media"
    _file(media, "data/TV Shows/Twin Peaks/S01E01.mkv")

    def plex(request):
        p, q = request.url.path, request.url.params
        if p == "/library/sections":
            return httpx.Response(200, json={"MediaContainer": {"Directory": [
                {"key": "2", "title": "Shows", "type": "show", "Location": [{"path": "/tv"}]}]}})
        if p == "/library/sections/2/all" and q["type"] == "4":
            assert q["X-Plex-Container-Size"] == "5"  # not the whole library
            return httpx.Response(200, json={"MediaContainer": {"size": 1, "Metadata": [
                {"ratingKey": "9", "Media": [{"Part": [{"file": "/tv/Twin Peaks/S01E01.mkv"}]}]}]}})
        return httpx.Response(404)

    store = Store(tmp_path / "config")
    store.update_settings(media_roots=[str(media)], community_enabled=False, plex_url="http://plex:32400", plex_token="t")
    c = TestClient(appmod.create_app(store, Service(store, plex_transport=httpx.MockTransport(plex)), background=False))
    assert c.get("/api/ui/plex/libraries").json()[0]["paths"] == [
        {"plex": "/tv", "local": str(media / "data/TV Shows"), "ok": True}]
