"""Posters on the server's pages: from the owner's own media server or folders, small, and never anything but a picture."""
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from factrack import posters
from factrack.config import Store
from factrack.jellyfin import MediaServer
from factrack.plex import PlexItem, PlexServer
from factrack.service import Service
from factrack.web.app import create_app

LAN = ("192.168.1.2", 1234)
JPEG = b"\xff\xd8\xff\xe0" + b"poster" * 10
PNG = b"\x89PNG\r\n\x1a\n" + b"poster" * 10


def plex_app(tmp_path, answer, thumb="/library/metadata/1/thumb/1700000000"):
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, plex_url="http://plex:32400", plex_token="secret", libraries=["1"],
                          community_enabled=False)
    asked = []

    def handler(request):
        asked.append(request)
        return answer(request)
    service = Service(store, plex_transport=httpx.MockTransport(handler))
    item = PlexItem("1", "Heat", 1995, "movie", ["/movies/Heat.mkv"], imdb="tt0113277",
                    extra={"poster": thumb} if thumb else {})
    service.items = {"1": item}
    return store, service, TestClient(create_app(store, service, background=False), client=LAN), asked


def test_plex_poster_is_small_and_kept_by_the_browser(tmp_path):
    _, _, c, asked = plex_app(tmp_path, lambda r: httpx.Response(200, content=JPEG, headers={"Content-Type": "text/html"}))
    row = c.get("/api/ui/items?compact=true").json()["items"][0]
    assert row["poster"] and "secret" not in str(row)
    r = c.get("/api/ui/items/1/poster?v=" + row["poster"])
    assert r.status_code == 200 and r.content == JPEG
    assert r.headers["content-type"] == "image/jpeg" and r.headers["x-content-type-options"] == "nosniff"
    assert "private" in r.headers["cache-control"]
    assert asked[0].url.path == "/photo/:/transcode" and asked[0].url.params["url"] == "/library/metadata/1/thumb/1700000000"


def test_a_new_plex_poster_gets_a_new_address(tmp_path):
    one, two = (PlexItem("1", "Heat", 1995, "movie", [], extra={"poster": f"/library/metadata/1/thumb/{n}"}) for n in (1, 2))
    assert posters.version(one) != posters.version(two)
    assert posters.version(PlexItem("1", "Heat", 1995, "movie", [])) is None


def test_plex_that_cannot_resize_still_shows_the_picture(tmp_path):
    _, _, c, _ = plex_app(tmp_path, lambda r: httpx.Response(500) if "transcode" in r.url.path else httpx.Response(200, content=PNG))
    r = c.get("/api/ui/items/1/poster")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"


@pytest.mark.parametrize("body", [b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>", b"<html>", b""])
def test_only_pictures_are_passed_on(tmp_path, body):
    _, _, c, _ = plex_app(tmp_path, lambda r: httpx.Response(200, content=body, headers={"Content-Type": "image/svg+xml"}))
    assert c.get("/api/ui/items/1/poster").status_code == 404


def test_a_media_server_that_does_not_answer_is_left_alone_for_a_while(tmp_path):
    def down(request):
        raise httpx.ConnectError("down")
    _, _, c, asked = plex_app(tmp_path, down)
    for _ in range(5):
        r = c.get("/api/ui/items/1/poster")
        assert r.status_code == 404 and r.headers["cache-control"] == "no-store"
    assert len(asked) == 1


def test_posters_need_the_password_too(tmp_path):
    _, _, c, asked = plex_app(tmp_path, lambda r: httpx.Response(200, content=JPEG))
    assert c.post("/api/ui/password", json={"new": "correct horse"}).status_code == 200
    c.cookies.clear()
    assert c.get("/api/ui/items/1/poster").status_code == 401 and not asked


def test_plex_movies_and_episodes_name_their_poster():
    def answer(request):
        rows = {"1": [{"ratingKey": "1", "title": "Heat", "thumb": "/library/metadata/1/thumb/5"},
                      {"ratingKey": "2", "title": "Web", "thumb": "http://169.254.169.254/latest"},
                      {"ratingKey": "3", "title": "Up", "thumb": "/library/../../x"}],
                "2": [{"ratingKey": "9", "title": "Cheers", "thumb": "/library/metadata/9/thumb/7"}],
                "4": [{"ratingKey": "10", "title": "Pilot", "grandparentRatingKey": "9", "thumb": "/library/metadata/10/thumb/1"},
                      {"ratingKey": "11", "title": "Lost", "grandparentRatingKey": "8",
                       "grandparentThumb": "/library/metadata/8/thumb/2"}]}[request.url.params["type"]]
        return httpx.Response(200, json={"MediaContainer": {"size": len(rows), "Metadata": rows}})
    srv = PlexServer("http://plex:32400", "t", "c", transport=httpx.MockTransport(answer))
    assert [i.extra.get("poster") for i in srv.movies("1")] == ["/library/metadata/1/thumb/5", None, None]
    assert [i.extra.get("poster") for i in srv.episodes("1")] == ["/library/metadata/9/thumb/7", "/library/metadata/8/thumb/2"]


@pytest.mark.parametrize("kind", ["jellyfin", "emby"])
def test_jellyfin_and_emby_posters(tmp_path, kind):
    asked = []

    def answer(request):
        p, q = request.url.path, request.url.params
        if p.endswith("/Images/Primary"):
            asked.append(request)
            return httpx.Response(200, content=JPEG)
        rows = ([{"Id": "s1", "Name": "Cheers", "ImageTags": {"Primary": "showtag"}}] if q["IncludeItemTypes"] == "Series" else
                [{"Id": "m1", "Type": "Movie", "Name": "Heat", "Path": "/m/Heat.mkv", "ImageTags": {"Primary": "abc123"}},
                 {"Id": "m2", "Type": "Movie", "Name": "Bare", "Path": "/m/Bare.mkv"},
                 {"Id": "m3", "Type": "Movie", "Name": "Odd", "Path": "/m/Odd.mkv", "ImageTags": {"Primary": "a&b=../"}},
                 {"Id": "e1", "Type": "Episode", "Name": "Pilot", "SeriesId": "s1", "Path": "/t/e.mkv",
                  "ParentIndexNumber": 1, "IndexNumber": 1, "ImageTags": {"Primary": "still"}}])
        return httpx.Response(200, json={"Items": rows, "TotalRecordCount": len(rows)})
    transport = httpx.MockTransport(answer)
    items = MediaServer(kind, "http://media:8096", "tok", "u1", transport=transport).items({"key": "lib"})
    assert [i.extra.get("poster") for i in items] == ["/Items/m1/Images/Primary?tag=abc123", None, None,
                                                       "/Items/s1/Images/Primary?tag=showtag"]
    store = Store(tmp_path / "config")
    store.update_settings(**{f"{kind}_url": "http://media:8096", f"{kind}_token": "tok", f"{kind}_user_id": "u1"})
    assert posters.Posters(Service(store, media_transport=transport)).fetch(items[0]) == JPEG
    assert asked[0].url.params["tag"] == "abc123" and asked[0].url.params["maxWidth"] == "300"


def folder_item(root: Path, rel: str, kind="movie"):
    video = root / rel
    video.parent.mkdir(parents=True, exist_ok=True)
    video.touch()
    return PlexItem("files-1", "T", None, kind, [str(video)], source="files", extra={"root": str(root)})


@pytest.mark.parametrize("video,kind,picture,found", [
    ("Heat (1995)/Heat.mkv", "movie", "Heat (1995)/poster.jpg", True),
    ("Heat (1995)/Heat.mkv", "movie", "Heat (1995)/Folder.JPG", True),
    ("Heat (1995)/Heat.mkv", "movie", "Heat (1995)/Heat-poster.png", True),
    ("Heat.mkv", "movie", "Heat.jpg", True),
    ("Heat.mkv", "movie", "folder.jpg", False),  # the media folder's own picture
    ("Heat (1995)/Heat.mkv", "movie", "folder.jpg", False),
    ("Heat (1995)/Heat.mkv", "movie", "Heat (1995)/fanart.jpg", False),
    ("Cheers/Season 1/S01E01.mkv", "episode", "Cheers/poster.jpg", True),
    ("Cheers/S01E01.mkv", "episode", "Cheers/folder.jpg", True),
    ("Cheers/S01E01.mkv", "episode", "poster.jpg", False),
    ("Season 1/S01E01.mkv", "episode", "poster.jpg", False),
])
def test_a_picture_beside_the_video(tmp_path, video, kind, picture, found):
    item = folder_item(tmp_path, video, kind)
    (tmp_path / picture).write_bytes(JPEG)
    got = posters.beside(item)
    assert (got == tmp_path / picture) if found else got is None


def test_a_shows_poster_comes_before_its_seasons(tmp_path):
    item = folder_item(tmp_path, "Cheers/Season 1/S01E01.mkv", "episode")
    for p in ("Cheers/Season 1/folder.jpg", "Cheers/poster.jpg"):
        (tmp_path / p).write_bytes(JPEG)
    assert posters.beside(item) == tmp_path / "Cheers/poster.jpg"


def test_a_file_that_only_claims_to_be_a_picture_stays_private(tmp_path):
    item = folder_item(tmp_path, "Heat/Heat.mkv")
    (tmp_path / "secret").write_text("token")
    (tmp_path / "Heat/poster.jpg").symlink_to(tmp_path / "secret")
    assert posters.Posters(Service(Store(tmp_path / "config"))).fetch(item) is None


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_big_artwork_is_made_small(tmp_path):
    item = folder_item(tmp_path, "Heat/Heat.mkv")
    big = tmp_path / "Heat/poster.png"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1000x1500,noise=alls=40", "-frames:v", "1", str(big)], check=True)
    data = posters.Posters(Service(Store(tmp_path / "config"))).fetch(item)
    assert big.stat().st_size > 500_000 and posters.kind_of(data) == "image/jpeg" and len(data) < 150_000


def test_a_signed_out_media_server_is_not_remembered_as_no_poster(tmp_path):
    """401 was answered like "this title has no picture", which browsers keep: posters stayed missing after signing
    in again. With no address at all, every poster answered with a server error."""
    store, _, c, _ = plex_app(tmp_path, lambda r: httpx.Response(401))
    r = c.get("/api/ui/items/1/poster")
    assert r.status_code == 404 and r.headers["cache-control"] == "no-store"
    store.update_settings(plex_url="")  # signing out, or switching to another media server, with the page still open
    r = c.get("/api/ui/items/1/poster")
    assert r.status_code == 404 and r.headers["cache-control"] == "no-store"
