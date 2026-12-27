"""Plex isn't the only place media lives: Jellyfin, Emby and plain folders of files (all experimental).

Fakes stand in for Jellyfin, Emby and Wikidata, with the shapes their real APIs send; the files are real files."""

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from factrack import folders
from factrack.config import Store
from factrack.plex import MediaItem
from factrack.service import Service
from factrack.web import app as appmod

SRT = ("1\n00:00:10,000 --> 00:00:12,000\nWelcome to Gull Rock.\n\n"
       "2\n00:01:10,000 --> 00:01:12,000\nNobody stays out here past October.\n\n")
LAN = ("192.168.1.40", 50000)


def _bundle(imdb="tt0111161", title="The Shawshank Redemption", episode=None):
    note = {"id": "n1", "start_ms": 10_000, "duration_ms": 8000, "lang": "en", "origin": "human", "reviewed": True,
            "text": "The lighthouse is real.", "anchor": {"text": "Welcome to Gull Rock.", "cue_start_ms": 10_000},
            "sources": [{"name": "Wikipedia", "url": "https://en.wikipedia.org/w/index.php?oldid=1",
                         "quote": "A passage long enough to count as proof."}]}
    return {"format": "factrack-bundle/0.2", "title": title, "ids": {"imdb": imdb}, "episode": episode,
            "license": "CC-BY-SA-4.0", "official": ["n1"], "notes": [note]}


def _video(root: Path, rel: str, srt: bool = True) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"\0" * 2048)
    if srt:
        p.with_name(p.stem + ".en.srt").write_text(SRT, encoding="utf-8")
    return p


# ---------- plain folders ----------

def wikidata(entities: dict):
    """A fake Wikidata: search by label, then the entities' claims."""
    def handler(request: httpx.Request):
        q = request.url.params
        if q.get("action") == "wbsearchentities":
            term = q.get("search", "").lower()
            return httpx.Response(200, json={"search": [{"id": k, "label": e["label"]} for k, e in entities.items()
                                                        if term in e["label"].lower()]})
        if q.get("action") == "wbgetentities":
            out = {}
            for k in q.get("ids", "").split("|"):
                e = entities[k]
                claims = {p: [{"mainsnak": {"datavalue": {"value": v}}}] for p, v in e["claims"].items()}
                out[k] = {"labels": {"en": {"value": e["label"]}}, "descriptions": {"en": {"value": e["desc"]}},
                          "claims": claims}
            return httpx.Response(200, json={"entities": out})
        return httpx.Response(404)
    return httpx.MockTransport(handler)


WD = {
    "Q1": {"label": "Heat", "desc": "1995 film by Michael Mann",
           "claims": {"P345": "tt0113277", "P577": {"time": "+1995-12-15T00:00:00Z"}, "P4947": "949"}},
    "Q2": {"label": "Heat", "desc": "1986 film directed by Dick Richards",
           "claims": {"P345": "tt0093164", "P577": {"time": "+1986-01-01T00:00:00Z"}}},
    "Q3": {"label": "Twin Peaks", "desc": "American television series",
           "claims": {"P345": "tt0098936", "P580": {"time": "+1990-04-08T00:00:00Z"}, "P4835": "70533"}},
}


def folder_app(tmp_path, transport=None):
    media = tmp_path / "media"
    media.mkdir()
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, media_roots=[str(media)], community_enabled=False)
    svc = Service(store, http_transport=transport or wikidata(WD))
    return media, store, svc, TestClient(appmod.create_app(store, svc, background=False), client=LAN)


def wait_lookups(svc):
    if svc._lookup_thread:
        svc._lookup_thread.join(10)


def test_folders_find_titles_by_tags_nfo_and_name(tmp_path):
    media, store, svc, c = folder_app(tmp_path)
    _video(media, "Movies/The Shawshank Redemption (1994) {imdb-tt0111161}/The Shawshank Redemption (1994).mkv")
    _video(media, "Movies/Heat (1995)/Heat (1995).mkv")  # only a name: looked up
    _video(media, "Movies/Alien (1979)/Alien.mkv").with_name("Alien.nfo").write_text(
        '<movie><uniqueid type="imdb">tt0078748</uniqueid></movie>')
    _video(media, "TV/Twin Peaks/Season 1/Twin Peaks - S01E02 - Traces to Nowhere.mkv")
    _video(media, "Movies/Heat (1995)/Extras/Making of.mkv")  # extras aren't titles
    _video(media, "Movies/.hidden/Secret (2000).mkv")
    (media / "Movies" / "notes.txt").write_text("not a video")

    r = c.post("/api/ui/folders", json={"folders": [str(media / "Movies"), str(media / "TV")]})
    assert r.status_code == 200, r.text
    assert r.json()["videos"] == 4 and r.json()["matched"] >= 2  # (more when the names are looked up at once)
    wait_lookups(svc)
    by_name = {it.label: it for it in svc.items.values()}
    assert by_name["The Shawshank Redemption (1994)"].track_key == "movies/tt0111161"
    assert by_name["Alien (1979)"].track_key == "movies/tt0078748"
    assert by_name["Heat (1995)"].track_key == "movies/tt0113277"  # the 1995 film, not the 1986 one
    ep = next(it for it in svc.items.values() if it.kind == "episode")
    assert ep.track_key == "tv/tt0098936/s01e02" and ep.title == "Traces to Nowhere" and ep.show_title == "Twin Peaks"
    assert all(it.source == "files" and it.app == "your player" for it in svc.items.values())
    # A lookup is remembered: a rescan doesn't ask again.
    assert store.lookups()[str(media / "Movies/Heat (1995)/Heat (1995).mkv")]["by"] == "name"


@pytest.mark.parametrize("kind", ["plex", "jellyfin", "emby"])
def test_first_setup_requires_a_source_and_library_but_allows_empty_media(tmp_path, kind):
    media, store, svc, c = folder_app(tmp_path)
    store.update_settings(setup_complete=False)
    assert c.post("/api/ui/setup/finish").status_code == 400
    assert not store.settings.setup_complete
    store.update_settings(**{f"{kind}_url": "http://media.test", f"{kind}_token": "example"})
    response = c.post("/api/ui/setup/finish")
    assert response.status_code == 400 and "step 2" in response.json()["detail"]
    assert not store.settings.setup_complete
    key = "libraries" if kind == "plex" else f"{kind}_libraries"
    store.update_settings(**{key: ["movies"]})
    assert c.post("/api/ui/setup/finish").status_code == 200
    assert store.settings.setup_complete
    assert c.post("/api/ui/setup/finish").status_code == 200


def test_setup_folders_keep_the_parent_in_either_order(tmp_path):
    media, store, svc, c = folder_app(tmp_path)
    store.update_settings(setup_complete=False)
    _video(media, "Movies/Heat (1995) {imdb-tt0113277}/Heat.mkv")
    _video(media, "Classics/Alien (1979) {imdb-tt0078748}/Alien.mkv")
    parent, child = str(media), str(media / "Movies")
    for picked in ([child, parent, child], [parent, child]):
        saved = c.post("/api/ui/folders", json={"folders": picked})
        assert saved.status_code == 200, saved.text
        assert store.settings.media_folders == [parent]
        assert saved.json()["videos"] == 2


def test_setup_incomplete_folder_request_keeps_previous_selection(tmp_path):
    media, store, svc, c = folder_app(tmp_path)
    store.update_settings(setup_complete=False)
    _video(media, "Heat (1995) {imdb-tt0113277}/Heat.mkv")
    assert c.post("/api/ui/folders", json={"folders": [str(media)]}).status_code == 200
    for payload in ({}, {"folders": [""]}, {"folders": [str(media / "gone")]}):
        assert c.post("/api/ui/folders", json=payload).status_code == 400
        assert store.settings.media_folders == [str(media)]
        assert len(svc.items) == 1
    assert c.post("/api/ui/folders", json={"folders": []}).status_code == 200
    assert store.settings.media_folders == [] and not svc.items


def test_folders_must_be_inside_the_media_mount(tmp_path):
    media, store, svc, c = folder_app(tmp_path)
    assert c.post("/api/ui/folders", json={"folders": ["/etc"]}).status_code == 400
    assert c.post("/api/ui/folders", json={"folders": [str(media / ".." / "config")]}).status_code == 400
    assert c.get("/api/ui/folders/browse", params={"path": "/"}).status_code == 400
    (media / "Movies").mkdir()
    listing = c.get("/api/ui/folders/browse", params={"path": str(media)}).json()
    assert [f["name"] for f in listing["folders"]] == ["Movies"]
    assert c.post("/api/ui/settings", json={"media_folders": ["/etc"]}).status_code == 400


def test_fix_match_for_a_file_sticks_and_can_be_undone(tmp_path):
    media, store, svc, c = folder_app(tmp_path, transport=wikidata({}))
    v = _video(media, "Movies/Home video.mkv")
    c.post("/api/ui/folders", json={"folders": [str(media / "Movies")]})
    wait_lookups(svc)
    key = next(iter(svc.items))
    assert svc.items[key].track_key is None and "Fix match" in svc.items[key].unmatched_reason()
    assert c.post(f"/api/ui/items/{key}/match", json={"imdb": "not an id"}).status_code == 400
    got = c.post(f"/api/ui/items/{key}/match", json={"imdb": "https://www.imdb.com/title/tt0099785/", "title": "Home Alone",
                                                     "year": 1990}).json()
    assert got["track_key"] == "movies/tt0099785" and got["matched_by"] == "viewer"
    svc.scan()
    assert svc.items[key].track_key == "movies/tt0099785"  # survives a rescan
    assert store.settings.file_matches[str(v)]["key"] == "movies/tt0099785"
    c.post(f"/api/ui/items/{key}/match", json={"clear": True})
    assert svc.items[key].track_key is None


def test_apps_get_notes_and_the_video_for_a_file(tmp_path):
    media, store, svc, c = folder_app(tmp_path)
    v = _video(media, "Movies/The Shawshank Redemption (1994) {imdb-tt0111161}/The Shawshank Redemption (1994).mkv")
    c.post("/api/ui/folders", json={"folders": [str(media / "Movies")]})
    store.save_track("movies/tt0111161", _bundle())
    assert c.get("/.well-known/factrack").json()["libraries"] == [{"id": "files", "kind": "files", "name": "Media folders"}]
    files = c.get("/api/v1/media/files").json()["files"]
    assert len(files) == 1 and files[0]["key"] == "movies/tt0111161"
    fid = files[0]["id"]
    notes = c.get(f"/api/v1/media/files/{fid}/notes").json()
    assert notes["key"] == "movies/tt0111161" and notes["fitted_to_file"] and [n["id"] for n in notes["notes"]] == ["n1"]
    # Plays with seeking on your network...
    h = c.head(f"/api/v1/media/files/{fid}/stream")  # players check the size first
    assert h.status_code == 200 and h.headers["content-length"] == str(v.stat().st_size) and h.content == b""
    r = c.get(f"/api/v1/media/files/{fid}/stream", headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and len(r.content) == 100
    # ...but never across the internet, even behind a proxy on your network.
    assert TestClient(c.app, client=("8.8.8.8", 1)).get(f"/api/v1/media/files/{fid}/stream").status_code == 403
    assert c.get(f"/api/v1/media/files/{fid}/stream", headers={"X-Forwarded-For": "8.8.8.8"}).status_code == 403
    # An app with only the file finds its title by name or by hash.
    by_name = c.get("/api/v1/match", params={"name": "C:\\Videos\\The Shawshank Redemption (1994).mkv"}).json()
    assert by_name["key"] == "movies/tt0111161" and by_name["file"] == fid
    from factrack.client import file_hash
    h, size = file_hash(v)
    assert c.get("/api/v1/match", params={"hash": h, "size": size}).json()["same_copy"] is True
    assert c.get("/api/v1/match", params={"name": "Fargo (1996) tt0116282.mkv"}).json()["key"] == "movies/tt0116282"
    assert c.get("/api/v1/match", params={"hash": "zz"}).status_code == 400
    assert c.get("/api/v1/media/plex/1/notes").status_code == 404  # no Plex on this server
    assert c.get("/api/v1/media/files/../../etc/notes").status_code == 404


def test_the_trivia_subtitles_go_next_to_the_file(tmp_path):
    media, store, svc, c = folder_app(tmp_path)
    v = _video(media, "Movies/The Shawshank Redemption (1994) {imdb-tt0111161}/The Shawshank Redemption (1994).mkv")
    c.post("/api/ui/folders", json={"folders": [str(media / "Movies")]})
    store.save_track("movies/tt0111161", _bundle())
    key = next(iter(svc.items))
    st = svc.publish(key)
    assert st["status"] == "ready", st
    assert "The lighthouse is real." in v.with_name(v.stem + ".zxx.srt").read_text(encoding="utf-8")
    d = c.get(f"/api/ui/items/{key}").json()
    assert d["app"] == "your player" and d["send_label"] == "Update subtitles"


def test_a_file_without_subtitles_says_how_to_add_them(tmp_path):
    media, store, svc, c = folder_app(tmp_path)
    _video(media, "Movies/Fargo (1996) tt0116282.mkv", srt=False)
    c.post("/api/ui/folders", json={"folders": [str(media / "Movies")]})
    store.save_track("movies/tt0116282", _bundle())  # (without facts to show it says that)
    st = svc.process(next(iter(svc.items)))
    assert st["status"] == "no-subs" and ".srt file next to the video" in st["message"] and "Plex" not in st["message"]


# ---------- Jellyfin and Emby ----------

class FakeMediaServer:
    """Jellyfin (or Emby) with one movie library and one show library, and Quick Connect."""

    def __init__(self, kind="jellyfin", path_root="/data"):
        self.kind, self.root, self.refreshed, self.qc_ok = kind, path_root, [], False
        self.token = "tok-123"

    def authed(self, request):
        if self.kind == "emby":
            return request.headers.get("x-emby-token") == self.token
        return f'Token="{self.token}"' in request.headers.get("authorization", "")

    def __call__(self, request: httpx.Request):
        p, q = request.url.path, request.url.params
        if p == "/System/Info/Public":
            return httpx.Response(200, json={"ServerName": "Tower", "Version": "10.11.2", "Id": "abc",
                                             **({"ProductName": "Jellyfin Server"} if self.kind == "jellyfin" else {})})
        if p == "/QuickConnect/Enabled":
            return httpx.Response(200, json=True)
        if p == "/QuickConnect/Initiate":
            return httpx.Response(200, json={"Secret": "s3cret", "Code": "123456"})
        if p == "/QuickConnect/Connect":
            return httpx.Response(200, json={"Authenticated": self.qc_ok})
        if p in ("/Users/AuthenticateWithQuickConnect", "/Users/AuthenticateByName"):
            body = json.loads(request.content)
            if p.endswith("ByName") and body.get("Pw") != "right":
                return httpx.Response(401)
            return httpx.Response(200, json={"AccessToken": self.token, "User": {"Id": "u1", "Name": "charles"}})
        if not self.authed(request):
            return httpx.Response(401)
        if p == "/Users/u1/Views":
            return httpx.Response(200, json={"Items": [{"Id": "lm", "Name": "Movies", "CollectionType": "movies"},
                                                       {"Id": "lt", "Name": "Shows", "CollectionType": "tvshows"},
                                                       {"Id": "lx", "Name": "Music", "CollectionType": "music"}]})
        if p == "/Library/VirtualFolders":
            return httpx.Response(200, json=[{"ItemId": "lm", "Locations": [f"{self.root}/movies"]},
                                             {"ItemId": "lt", "Locations": [f"{self.root}/tv"]}])
        if p == "/Users/u1/Items":
            rows = self.items(q.get("ParentId"), q.get("IncludeItemTypes"))
            start, limit = int(q.get("StartIndex", 0)), int(q.get("Limit", 100))
            return httpx.Response(200, json={"Items": rows[start:start + limit], "TotalRecordCount": len(rows)})
        if p == "/Users/u1/Items/m1":
            return httpx.Response(200, json={"Id": "m1", "MediaSources": [{"Id": "ms1", "Path": f"{self.root}/movies/Heat (1995)/Heat.mkv",
                "MediaStreams": [{"Type": "Subtitle", "Index": 3, "Codec": "subrip", "Language": "eng", "IsExternal": True,
                                  "DisplayTitle": "English - SUBRIP - External"},
                                 {"Type": "Subtitle", "Index": 4, "Codec": "subrip", "Language": "zxx", "IsExternal": True}]}]})
        if p == "/Videos/m1/ms1/Subtitles/3/Stream.srt":
            return httpx.Response(200, content=SRT.encode())
        if p.startswith("/Items/") and p.endswith("/Refresh") and request.method == "POST":
            if self.kind == "emby" and q.get("ImageRefreshMode") == "None":  # (as the real 4.8, 4.9 and 4.10 answer)
                return httpx.Response(400, text="Requested value 'None' was not found.")
            self.refreshed.append(p.split("/")[2])
            return httpx.Response(204)
        return httpx.Response(404)

    def items(self, parent, types):
        if parent == "lm" and types == "Movie,Episode":
            return [{"Id": "m1", "Type": "Movie", "Name": "Heat", "ProductionYear": 1995,
                     "ProviderIds": {"Imdb": "tt0113277", "Tmdb": "949"},
                     "MediaSources": [{"Id": "ms1", "Path": f"{self.root}/movies/Heat (1995)/Heat.mkv"}]},
                    {"Id": "m2", "Type": "Movie", "Name": "Unknown", "ProviderIds": {}, "Path": f"{self.root}/movies/x.mkv"}]
        if parent == "lt" and types == "Series":
            return [{"Id": "s1", "Type": "Series", "Name": "Twin Peaks", "ProviderIds": {"Tvdb": "70533"}}]
        if parent == "lt" and types == "Movie,Episode":
            return [{"Id": f"e{i}", "Type": "Episode", "Name": f"Episode {i}", "SeriesId": "s1", "SeriesName": "Twin Peaks",
                     "ParentIndexNumber": 1, "IndexNumber": i, "ProviderIds": {"Imdb": f"tt00{i:05}"},
                     "MediaSources": [{"Id": f"mse{i}", "Path": f"{self.root}/tv/Twin Peaks/S01E{i:02}.mkv"}]}
                    for i in range(1, 8)]
        return []


@pytest.mark.parametrize("kind", ["jellyfin", "emby"])
def test_jellyfin_and_emby_sign_in_list_libraries_and_titles(tmp_path, kind, monkeypatch):
    monkeypatch.setattr("factrack.jellyfin.PAGE", 3)  # several pages of titles
    media = tmp_path / "media"
    heat = _video(media, "movies/Heat (1995)/Heat.mkv", srt=False)
    fake = FakeMediaServer(kind)
    store = Store(tmp_path / "config")
    store.update_settings(media_roots=[str(media)], community_enabled=False)
    svc = Service(store, media_transport=httpx.MockTransport(fake))
    c = TestClient(appmod.create_app(store, svc, background=False))

    info = c.post(f"/api/ui/{kind}/check", json={"url": "http://tower:8096"}).json()
    assert info["name"] == "Tower" and info["same_kind"] and info["quick_connect"] == (kind == "jellyfin")
    if kind == "jellyfin":
        code = c.post("/api/ui/jellyfin/quickconnect", json={"url": "http://tower:8096"}).json()
        assert code["code"] == "123456"
        assert c.post("/api/ui/jellyfin/quickconnect/check", json={"secret": code["secret"]}).json() == {"done": False}
        fake.qc_ok = True
        assert c.post("/api/ui/jellyfin/quickconnect/check", json={"secret": code["secret"]}).json()["done"]
    else:
        assert c.post("/api/ui/emby/quickconnect", json={"url": "http://tower:8096"}).status_code == 400
        bad = c.post("/api/ui/emby/signin", json={"url": "http://tower:8096", "username": "charles", "password": "wrong"})
        assert bad.status_code == 400 and "didn't work" in bad.json()["detail"]
        assert c.post("/api/ui/emby/signin", json={"url": "http://tower:8096", "username": "charles", "password": "right"}).json()["ok"]
    assert getattr(store.settings, f"{kind}_token") == "tok-123"
    assert c.get("/api/ui/settings").json()[f"{kind}_token_set"] is True  # never sent back to the page
    # Nobody can point the saved token at another address through plain settings.
    assert c.post("/api/ui/settings", json={f"{kind}_url": "http://evil:8096"}).status_code == 400

    libs = c.get(f"/api/ui/{kind}/libraries").json()
    assert [lib["title"] for lib in libs] == ["Movies", "Shows"]  # music isn't for trivia
    assert libs[0]["paths"][0] == {"plex": "/data/movies", "local": str(media / "movies"), "ok": True}
    r = c.post(f"/api/ui/{kind}/libraries", json={"keys": ["lm", "lt"], "paths": libs[0]["paths"]}).json()
    assert r["items"] == 9
    heat_item = svc.items[f"{kind}-m1"]
    assert heat_item.track_key == "movies/tt0113277" and heat_item.app == kind.title()
    assert svc.items[f"{kind}-e3"].track_key == "tv/tvdb-70533/s01e03"
    assert "Identify" in svc.items[f"{kind}-m2"].unmatched_reason()
    assert svc.local_video(heat_item) == heat

    # No subtitles next to the file: the ones the server downloaded are used (never Factrack's own zxx track).
    cues, where = svc.dialogue(heat, f"{kind}-m1")
    assert len(cues) == 2 and f"subtitles {kind.title()} downloaded" in where
    store.save_track("movies/tt0113277", _bundle("tt0113277", "Heat"))
    st = svc.publish(f"{kind}-m1")
    assert st["status"] == "ready" and fake.refreshed == ["m1"]
    notes = c.get(f"/api/v1/media/{kind}/m1/notes").json()
    assert notes["key"] == "movies/tt0113277" and notes["fitted_to_file"]
    assert c.get("/.well-known/factrack").json()["libraries"][0]["kind"] == kind
    unmatched = c.get(f"/api/v1/media/{kind}/m2/notes")
    assert unmatched.status_code == 404 and kind.title() in unmatched.json()["detail"]

    assert c.post(f"/api/ui/{kind}/disconnect").json()["items"] == 0
    assert store.settings.sources() == []


def test_only_one_place_at_a_time(tmp_path):
    """Hard rule: Factrack reads ONE place. Connecting another replaces it; notes already written are kept."""
    media = tmp_path / "media"
    _video(media, "Movies/Fargo (1996) tt0116282.mkv")
    store = Store(tmp_path / "config")
    store.update_settings(media_roots=[str(media)], community_enabled=False)
    fake = FakeMediaServer("emby")
    svc = Service(store, media_transport=httpx.MockTransport(fake))
    c = TestClient(appmod.create_app(store, svc, background=False))
    r = c.post("/api/ui/folders", json={"folders": [str(media / "Movies")]}).json()
    assert r["videos"] == 1 and r["replaced"] == [] and store.settings.sources() == ["files"]
    store.save_track("movies/tt0116282", _bundle("tt0116282", "Fargo"))

    got = c.post("/api/ui/emby/signin", json={"url": "http://tower:8096", "username": "charles", "password": "right"}).json()
    assert got["ok"] and got["replaced"] == ["files"]
    assert store.settings.sources() == ["emby"] and store.settings.media_folders == []
    assert not [it for it in svc.items.values() if it.source == "files"]  # its titles go at once
    assert store.load_track("movies/tt0116282")  # its notes stay
    assert [m["kind"] for m in c.get("/api/ui/media").json()["sources"]] == ["emby"]

    # Back to folders: Emby is forgotten, token and all.
    assert c.post("/api/ui/folders", json={"folders": [str(media / "Movies")]}).json()["replaced"] == ["emby"]
    assert store.settings.sources() == ["files"] and not store.settings.emby_token


def test_an_old_settings_file_with_several_places_reads_only_one(tmp_path):
    media = tmp_path / "media"
    _video(media, "Movies/Fargo (1996) tt0116282.mkv")
    store = Store(tmp_path / "config")
    store.update_settings(media_roots=[str(media)], media_folders=[str(media / "Movies")], jellyfin_url="http://tower:8096",
                          jellyfin_token="tok", jellyfin_user_id="u1", jellyfin_libraries=["lm"])
    assert store.settings.sources() == ["jellyfin"]


def test_the_place_down_says_so(tmp_path):
    store = Store(tmp_path / "config")
    store.update_settings(jellyfin_url="http://tower:8096", jellyfin_token="tok", jellyfin_user_id="u1",
                          jellyfin_libraries=["lm"])
    svc = Service(store, media_transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    with pytest.raises(httpx.HTTPError):
        svc.scan()
    c = TestClient(appmod.create_app(store, svc, background=False))
    srcs = c.get("/api/ui/media").json()["sources"]
    assert [(s["kind"], s["experimental"], bool(s["error"])) for s in srcs] == [("jellyfin", True, True)]


def test_jellyfin_webhook_needs_its_key_and_queues_new_titles(tmp_path):
    store = Store(tmp_path / "config")
    svc = Service(store)
    c = TestClient(appmod.create_app(store, svc, background=False))
    assert c.post("/api/v1/media/webhook?kind=jellyfin&key=wrong", json={"NotificationType": "ItemAdded"}).status_code == 403
    ok = c.post(f"/api/v1/media/webhook?kind=emby&key={store.settings.webhook_key}",
                json={"Event": "system.notificationtest"})
    assert ok.json() == {"ok": True}


# ---------- scan 6: what a stranger on the network can make the server do ----------

def test_an_empty_library_is_not_scanned_again_on_every_request(tmp_path):
    media, store, svc, c = folder_app(tmp_path)
    c.post("/api/ui/folders", json={"folders": [str(media)]})
    scans = []
    real = svc.scan
    svc.scan = lambda: scans.append(1) or real()
    for _ in range(20):
        assert c.get("/api/v1/tracks").status_code == 200
        assert c.get("/api/v1/plex/nope/notes").status_code == 404
    assert len(scans) <= 1


def test_match_by_name_asks_the_catalogue_once(tmp_path):
    asked = []
    inner = wikidata(WD)

    def counting(request):
        asked.append(str(request.url))
        return inner.handle_request(request)
    media, store, svc, c = folder_app(tmp_path, httpx.MockTransport(counting))
    for _ in range(5):
        assert c.get("/api/v1/match", params={"name": "Heat (1995).mkv"}).json()["key"] == "movies/tt0113277"
    first = len(asked)
    for _ in range(5):
        assert c.get("/api/v1/match", params={"name": "No Such Film At All (2031).mkv"}).status_code == 404
    assert first <= 2 and len(asked) - first <= 2  # a search and its entities, once each


def test_the_list_of_files_stays_on_the_home_network(tmp_path):
    media, store, svc, c = folder_app(tmp_path)
    _video(media, "Movies/The Shawshank Redemption (1994) {imdb-tt0111161}.mkv")
    c.post("/api/ui/folders", json={"folders": [str(media)]})
    assert c.get("/api/v1/media/files").json()["total"] == 1
    assert TestClient(c.app, client=("8.8.8.8", 1)).get("/api/v1/media/files").status_code == 403
    assert c.get("/api/v1/media/files", headers={"X-Forwarded-For": "8.8.8.8"}).status_code == 403
    # Tailscale and other private overlays hand out 100.64.0.0/10: your own device, so it may play.
    assert TestClient(c.app, client=("100.101.102.103", 1)).get("/api/v1/media/files").status_code == 200


def test_a_damaged_community_file_never_breaks_the_list_of_titles(tmp_path):
    """One repository file with members of the wrong type used to answer 500 for /api/v1/tracks: every title gone."""
    from factrack.service import usable_bundle
    bad = dict(_bundle(), ids=["n1"], episode=[1], reference=True, checks=5, rejected="x", title=[1], official=[["n1"], "n1", 7])
    bad["notes"] = bad["notes"] + [{"id": "n2", "start_ms": 70000.0, "duration_ms": 8000, "lang": "en", "text": "No anchor, still a note."},
                                   {"id": [[]], "start_ms": 1, "duration_ms": 1, "text": "x"}, 5, None]
    got = usable_bundle(bad)
    assert [n["id"] for n in got["notes"]] == ["n1"]  # 70000.0 is only whole once read with the spec's number rule
    assert got["official"] == ["n1"] and got["title"] == "" and not {"ids", "episode", "reference", "checks", "rejected"} & set(got)
    assert usable_bundle(dict(_bundle(), notes=5)) is None and usable_bundle(dict(_bundle(), official=5))["official"] == []

    def repo(request):
        if str(request.url).endswith("bundle.json"):
            return httpx.Response(200, content=json.dumps(bad).encode())
        return httpx.Response(404)
    media = tmp_path / "media"
    media.mkdir()
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, media_roots=[str(media)], community_enabled=True, community_repo="http://repo.test/dist")
    svc = Service(store, http_transport=httpx.MockTransport(repo))
    c = TestClient(appmod.create_app(store, svc, background=False), client=LAN)
    _video(media, "Movies/The Shawshank Redemption (1994) {imdb-tt0111161}.mkv")
    c.post("/api/ui/folders", json={"folders": [str(media)]})
    fid = c.get("/api/v1/media/files").json()["files"][0]["id"]
    assert c.get("/api/v1/tracks").status_code == 200
    notes = c.get(f"/api/v1/media/files/{fid}/notes", params={"set": "all", "level": "heavy"}).json()["notes"]
    assert [n["id"] for n in notes] == ["n1", "n2"]  # the note without an anchor plays, as it does in every app
    assert all(n["contribute_url"].startswith("https://github.com/") for n in notes)


def test_the_list_of_files_comes_a_page_at_a_time(tmp_path):
    media, store, svc, c = folder_app(tmp_path)
    for i in range(7):
        _video(media, f"Movies/Film {i} (199{i}).mkv")
    c.post("/api/ui/folders", json={"folders": [str(media)]})
    seen, offset, pages = [], 0, 0
    while offset is not None:
        page = c.get("/api/v1/media/files", params={"limit": 3, "offset": offset}).json()
        assert page["total"] == 7 and page["offset"] == offset
        seen += [f["id"] for f in page["files"]]
        offset, pages = page["next_offset"], pages + 1
    assert pages == 3 and len(seen) == 7 == len(set(seen))
    whole = c.get("/api/v1/media/files").json()
    assert [f["id"] for f in whole["files"]] == seen and whole["next_offset"] is None
    # Past the end, or nonsense: an empty last page, never an error.
    for odd in (7, 99, -5):
        page = c.get("/api/v1/media/files", params={"offset": odd, "limit": 3}).json()
        assert page["total"] == 7 and (page["files"] == [] or odd < 0) and (odd < 0 or page["next_offset"] is None)
    # A search pages the same way, and its total counts only what matched.
    page = c.get("/api/v1/media/files", params={"q": "film 3"}).json()
    assert page["total"] == 1 and page["next_offset"] is None


def test_subtitle_files_beside_a_video_are_offered_to_players(tmp_path):
    media, store, svc, c = folder_app(tmp_path)
    v = _video(media, "Movies/Alien (1979) {imdb-tt0078748}/Alien (1979).mkv")
    d = v.parent
    (d / "Alien (1979).en.forced.srt").write_text(SRT, encoding="utf-8")
    (d / "Alien (1979).fr.sdh.ass").write_text("[Script Info]\n", encoding="utf-8")
    (d / "Alien (1979).zxx.srt").write_text(SRT, encoding="utf-8")          # Factrack's own trivia track
    (d / "Alien (1979).de.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nⓘ a note\n", encoding="utf-8")
    (d / "Aliens (1986).en.srt").write_text(SRT, encoding="utf-8")         # another film's
    (d / "Subs").mkdir()
    (d / "Subs" / "2_English.srt").write_text(SRT, encoding="utf-8")
    c.post("/api/ui/folders", json={"folders": [str(media / "Movies")]})
    fid = c.get("/api/v1/media/files").json()["files"][0]["id"]
    subs = c.get(f"/api/v1/media/files/{fid}/subtitles").json()["subtitles"]
    got = [(s["name"], s["language"], s["forced"], s["sdh"], s["format"]) for s in subs]
    assert got == [("Alien (1979).en.forced.srt", "en", True, False, "srt"),
                   ("Alien (1979).en.srt", "en", False, False, "srt"),
                   ("Alien (1979).fr.sdh.ass", "fr", False, True, "ass"),
                   ("2_English.srt", "en", False, False, "srt")]
    assert [s["id"] for s in subs] == [0, 1, 2, 3]
    r = c.get(subs[1]["url"])
    assert r.status_code == 200 and r.text == SRT and r.headers["content-type"] == "text/plain; charset=utf-8"
    # served unchanged, and labelled with the character set it's written in (it said UTF-8 for every file)
    (d / "Alien (1979).en.srt").write_bytes("1\n00:00:01,000 --> 00:00:02,000\nCaf\u00e9\n".encode("cp1252"))
    r = c.get(subs[1]["url"])
    assert r.headers["content-type"] == "text/plain; charset=windows-1252" and r.text.endswith("Caf\u00e9\n")
    (d / "Alien (1979).en.srt").write_bytes(b"\xff\xfe" + "1\n00:00:01,000 --> 00:00:02,000\nHi\n".encode("utf-16-le"))
    r = c.get(subs[1]["url"])
    assert r.headers["content-type"] == "text/plain; charset=utf-16" and r.content[:2] == b"\xff\xfe"
    assert c.get(f"/api/v1/media/files/{fid}/subtitles/9").status_code == 404
    assert c.get(f"/api/v1/media/files/{fid}/subtitles/-1").status_code == 404
    assert c.get("/api/v1/media/files/0000000000000000/subtitles").status_code == 404
    # Your files stay on your network, subtitles too.
    far = TestClient(c.app, client=("8.8.8.8", 1))
    assert far.get(f"/api/v1/media/files/{fid}/subtitles").status_code == 403
    assert far.get(subs[1]["url"]).status_code == 403


def test_subtitle_links_still_select_the_requested_language(tmp_path):
    media, _, _, client = folder_app(tmp_path)
    video = _video(media, "Movies/Fargo (1996) tt0116282.mkv", srt=False)
    french = video.with_suffix(".fr.srt")
    french.write_text(SRT.replace("Welcome", "Bienvenue"), encoding="utf-8")
    client.post("/api/ui/folders", json={"folders": [str(video.parent)]})
    item = client.get("/api/v1/media/files").json()["files"][0]["id"]
    menu = f"/api/v1/media/files/{item}/subtitles"
    selected, = client.get(menu).json()["subtitles"]
    assert selected["language"] == "fr"
    url = selected["url"]
    assert "Bienvenue" in client.get(url).text

    # A background download sorts before French. The old link should still fetch French.
    video.with_suffix(".en.srt").write_text(SRT, encoding="utf-8")
    assert "Bienvenue" in client.get(url).text
    assert client.get(menu + "/0").text == SRT  # older clients requesting by position
    french.write_text(SRT.replace("Welcome", "Bonjour"), encoding="utf-8")
    assert "Bonjour" in client.get(url).text
    later = client.get(menu).json()["subtitles"][1]["url"]
    video.with_suffix(".en.srt").unlink()
    assert "Bonjour" in client.get(later).text  # it moved back to the first position
    video.with_suffix(".en.srt").write_text(SRT, encoding="utf-8")
    french.unlink()
    assert client.get(url).status_code == 404


def test_a_video_without_subtitle_files_offers_none(tmp_path):
    media, store, svc, c = folder_app(tmp_path)
    _video(media, "Movies/Fargo (1996) tt0116282.mkv", srt=False)
    c.post("/api/ui/folders", json={"folders": [str(media / "Movies")]})
    fid = c.get("/api/v1/media/files").json()["files"][0]["id"]
    assert c.get(f"/api/v1/media/files/{fid}/subtitles").json() == {"subtitles": []}


def _editing_title(tmp_path):
    media, store, svc, client = folder_app(tmp_path)
    _video(media, "Movies/Lighthouse (1994) {imdb-tt0111161}/Lighthouse.mkv")
    client.post("/api/ui/folders", json={"folders": [str(media / "Movies")]})
    key = next(iter(svc.items))
    track = svc.items[key].track_key
    assert track == "movies/tt0111161"
    store.save_track(track, _bundle())
    return store, svc, client, track, f"/api/ui/items/{key}"


def test_simultaneous_saves_keep_the_first_commit(tmp_path, monkeypatch):
    """Hold one request in validation while a second tab finishes its save."""
    import copy
    import threading
    from concurrent.futures import ThreadPoolExecutor

    store, _, c, key, url = _editing_title(tmp_path)
    opened = c.get(url).json()
    late, winner = (copy.deepcopy(opened["track"]) for _ in range(2))
    late["notes"][0]["text"] = "This draft stayed open while another tab saved."
    winner["notes"][0]["text"] = "The keeper was played by a local fisherman."
    endpoint = url + "/track?rev=" + opened["track_rev"]
    entered, resume = threading.Event(), threading.Event()
    validate = appmod.validate_track

    def pause_first(draft):
        if draft["notes"][0]["text"] == late["notes"][0]["text"]:
            entered.set()
            assert resume.wait(15)
        return validate(draft)

    monkeypatch.setattr(appmod, "validate_track", pause_first)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(c.put, endpoint, json=late)
        try:
            assert entered.wait(10)
            assert c.put(endpoint, json=winner).status_code == 200
        finally:
            resume.set()
        assert first.result().status_code == 409
    assert store.load_track(key)["notes"][0]["text"] == winner["notes"][0]["text"]


def test_edit_during_page_load_never_gives_old_text_a_new_revision(tmp_path, monkeypatch):
    store, svc, c, key, url = _editing_title(tmp_path)
    read = svc.bundle_for_item
    changed = _bundle()
    changed["notes"][0]["text"] = "The keeper was played by a local fisherman."

    def edit_while_loading(*a, **kw):
        result = read(*a, **kw)
        monkeypatch.setattr(svc, "bundle_for_item", read)
        store.save_track(key, changed)
        return result

    monkeypatch.setattr(svc, "bundle_for_item", edit_while_loading)
    opened = c.get(url).json()
    if opened["track"]["notes"][0]["text"] != changed["notes"][0]["text"]:
        result = c.put(url + "/track?rev=" + opened["track_rev"], json=opened["track"])
        assert result.status_code == 409
    assert store.load_track(key) == changed


def test_stale_page_cannot_hide_new_community_notes_or_revive_hidden_ones(tmp_path, monkeypatch):
    store, svc, c, key, url = _editing_title(tmp_path)
    community = _bundle()
    community["notes"][0].update(id="c1", start_ms=70000, text="The boat belonged to a fisherman from Maine.")
    community["official"] = ["c1"]
    monkeypatch.setattr(svc, "community_bundles", lambda k: [community])
    opened = c.get(url).json()
    assert len(opened["track"]["notes"]) == 2
    endpoint = url + "/track?rev=" + opened["track_rev"]
    store.save_layer(key, {"hidden": ["c1"]})
    assert c.put(endpoint, json=opened["track"]).status_code == 409
    assert store.load_layer(key)["hidden"] == ["c1"]
    hidden = c.get(url).json()
    community["notes"].append(dict(community["notes"][0], id="c2", text="The museum provided the lamp."))
    community["official"].append("c2")
    assert c.put(url + "/track?rev=" + hidden["track_rev"], json=hidden["track"]).status_code == 409
    assert store.load_layer(key)["hidden"] == ["c1"]


@pytest.mark.parametrize("previous", [{}, {"hidden": ["older"]}])
def test_failed_local_save_does_not_hide_community_notes(tmp_path, monkeypatch, previous):
    store, svc, c, key, url = _editing_title(tmp_path)
    layer = store.track_path(key).with_suffix(".layer")
    if previous:
        layer.write_text(json.dumps(previous) + "\n")
    community = _bundle()
    community["notes"][0].update(id="c1", start_ms=70000, text="The boat belonged to a fisherman from Maine.")
    community["official"] = ["c1"]
    monkeypatch.setattr(svc, "community_bundles", lambda k: [community])
    opened = c.get(url).json()
    assert len(opened["track"]["notes"]) == 2
    draft = _bundle()
    draft["notes"][0]["text"] = "The lamp came from a museum in Maine."

    def full(*args, **kwargs):
        raise OSError("Disk full")

    monkeypatch.setattr(store, "save_track", full)
    response = c.put(url + "/track?rev=" + opened["track_rev"], json=draft)
    assert response.status_code == 503 and "storage space" in response.json()["detail"]
    assert store.load_track(key) == _bundle()
    assert store.load_layer(key) == previous
    if previous:
        assert layer.read_bytes() == (json.dumps(previous) + "\n").encode()
    else:
        assert not layer.exists()
    assert not list(store.track_path(key).parent.glob(".layer-*"))


def test_failed_track_flush_preserves_notes_and_cleans_up(tmp_path, monkeypatch):
    import os
    store = Store(tmp_path / "config")
    key = "movies/tt0111161"
    store.save_track(key, _bundle())
    path = store.track_path(key)
    original = path.read_bytes()

    def full(fd):
        raise OSError("Disk full")

    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(OSError, match="Disk full"):
        store.save_track(key, dict(_bundle(), title="Failed edit"))
    assert path.read_bytes() == original
    assert not list(path.parent.glob("*.tmp"))


def test_stale_import_and_restore_do_not_replace_the_newer_save(tmp_path):
    store, _, c, key, url = _editing_title(tmp_path)
    store.backup_track(key)
    backup = store.backups(key)[0]["id"]
    rev = c.get(url).json()["track_rev"]
    newer = _bundle()
    newer["notes"][0]["text"] = "The newer edit must survive."
    store.save_track(key, newer)
    text = json.dumps([{"time": "0:00:11", "text": "The storm was filmed off the coast of Maine.",
                        "source": {"name": "Museum", "url": "https://example.org/story",
                                   "quote": "The storm was filmed in Maine in 1999."}}])
    result = c.post(url + "/import", json={"text": text, "apply": True, "mode": "replace", "rev": rev})
    assert result.status_code == 409
    assert c.post(url + "/restore", params={"backup": backup, "rev": rev}).status_code == 409
    assert store.load_track(key) == newer
    assert len(store.backups(key)) == 1
    current = c.get(url).json()["track_rev"]
    assert c.post(url + "/restore", params={"backup": backup, "rev": current}).status_code == 200
    assert store.load_track(key) == _bundle()


def test_saving_an_old_page_cant_wipe_out_notes_written_since(tmp_path):
    """The title page opened before the AI finished (or in another tab): its save is refused with a reason, rather
    than replacing the new notes. A page that reloaded after saving can save again."""
    import copy
    media, store, svc, c = folder_app(tmp_path)
    _video(media, "Movies/The Shawshank Redemption (1994) {imdb-tt0111161}/The Shawshank Redemption (1994).mkv")
    c.post("/api/ui/folders", json={"folders": [str(media / "Movies")]})
    store.update_settings(notes_source="server")
    store.save_track("movies/tt0111161", _bundle())
    key = next(iter(svc.items))
    opened = c.get(f"/api/ui/items/{key}").json()
    mine = copy.deepcopy(opened["track"]); mine["notes"][0]["text"] = "The lighthouse was built for the film."
    later = _bundle(); later["notes"].append(dict(later["notes"][0], id="n2", start_ms=60_000, text="Written by the AI."))
    later["official"].append("n2")
    store.save_track("movies/tt0111161", later)  # the AI finished meanwhile
    r = c.put(f"/api/ui/items/{key}/track?rev={opened['track_rev']}", json=mine)
    assert r.status_code == 409 and "changed after you opened" in r.json()["detail"]
    assert [n["id"] for n in store.load_track("movies/tt0111161")["notes"]] == ["n1", "n2"]
    fresh = c.get(f"/api/ui/items/{key}").json()
    for _ in range(2):  # save, reload, save again
        t = copy.deepcopy(fresh["track"]); t["notes"][0]["text"] += " Really."
        assert c.put(f"/api/ui/items/{key}/track?rev={fresh['track_rev']}", json=t).status_code == 200
        fresh = c.get(f"/api/ui/items/{key}").json()
    assert c.put(f"/api/ui/items/{key}/track", json=fresh["track"]).status_code == 200  # apps that send no rev


def test_folders_film_in_parts_is_one_title(tmp_path):
    media, store, svc, c = folder_app(tmp_path)
    _video(media, "Movies/Heat (1995) {imdb-tt0113277}/Heat (1995) {imdb-tt0113277} - pt2.mkv")
    _video(media, "Movies/Heat (1995) {imdb-tt0113277}/Heat (1995) {imdb-tt0113277} - pt1.mkv")
    # Two films whose titles end in "Part 1" and "Part 2", side by side in one folder, stay two titles
    _video(media, "Movies/Harry Potter and the Deathly Hallows Part 1.mkv")
    _video(media, "Movies/Harry Potter and the Deathly Hallows Part 2.mkv")
    r = c.post("/api/ui/folders", json={"folders": [str(media / "Movies")]})
    assert r.status_code == 200, r.text
    wait_lookups(svc)
    heat = [it for it in svc.items.values() if it.track_key == "movies/tt0113277"]
    assert len(heat) == 1 and [Path(f).name for f in heat[0].files] == [
        "Heat (1995) {imdb-tt0113277} - pt1.mkv", "Heat (1995) {imdb-tt0113277} - pt2.mkv"]
    assert sum(1 for it in svc.items.values() if "Deathly Hallows" in it.label) == 2


# ---------- films split into several files, and files holding several episodes ----------

class SplitFilesServer(FakeMediaServer):
    """Jellyfin (or Emby) as it lists a film in two files (one item, the second file as its additional part, named
    "part a" / "part b", which only the app stacks) and a file holding two episodes (one item, IndexNumberEnd)."""

    def __call__(self, request: httpx.Request):
        p = request.url.path
        if self.authed(request):
            if p == "/Videos/m5/AdditionalParts":
                return httpx.Response(200, json={"Items": [{"Id": "m5b", "Type": "Movie", "Name": "Gull Rock",
                    "Path": f"{self.root}/movies/Gull Rock (2026)/Gull Rock - part b.mkv", "RunTimeTicks": 18_000_000_000,
                    "MediaSources": [{"Id": "msb", "Path": f"{self.root}/movies/Gull Rock (2026)/Gull Rock - part b.mkv"}]}],
                    "TotalRecordCount": 1})
            if p == "/Users/u1/Items/m5b":  # the later part's own subtitles, which the app downloaded for it
                return httpx.Response(200, json={"Id": "m5b", "MediaSources": [{"Id": "msb",
                    "Path": f"{self.root}/movies/Gull Rock (2026)/Gull Rock - part b.mkv",
                    "MediaStreams": [{"Type": "Subtitle", "Index": 3, "Codec": "subrip", "Language": "eng",
                                      "IsExternal": True, "DisplayTitle": "English"}]}]})
            if p == "/Videos/m5b/msb/Subtitles/3/Stream.srt":
                return httpx.Response(200, content=SRT.encode())
        return super().__call__(request)

    def items(self, parent, types):
        if parent == "lm" and types == "Movie,Episode":
            return [{"Id": "m5", "Type": "Movie", "Name": "Gull Rock", "ProductionYear": 2026, "PartCount": 2,
                     "ProviderIds": {"Imdb": "tt0111161"}, "Path": f"{self.root}/movies/Gull Rock (2026)/Gull Rock - part a.mkv",
                     "MediaSources": [{"Id": "msa", "Path": f"{self.root}/movies/Gull Rock (2026)/Gull Rock - part a.mkv",
                                       "RunTimeTicks": 36_000_000_000}]}]
        if parent == "lt" and types == "Movie,Episode":
            return [{"Id": "e9", "Type": "Episode", "Name": "Pilot", "SeriesId": "s1", "SeriesName": "Twin Peaks",
                     "ParentIndexNumber": 1, "IndexNumber": 1, "IndexNumberEnd": 2,
                     "MediaSources": [{"Id": "mse9", "Path": f"{self.root}/tv/Twin Peaks/Twin Peaks - S01E01-E02.mkv"}]}]
        return super().items(parent, types)


def _note(nid, start_ms, line="Welcome to Gull Rock."):
    return {"id": nid, "start_ms": start_ms, "duration_ms": 8000, "lang": "en", "origin": "human", "reviewed": True,
            "text": f"Fact {nid}.", "anchor": {"text": line, "cue_start_ms": start_ms},
            "sources": [{"name": "Wikipedia", "url": "https://en.wikipedia.org/w/index.php?oldid=1",
                         "quote": "A passage long enough to count as proof."}]}


def _starts(path: Path) -> list[int]:
    from factrack.srt import read_srt
    return [c.start_ms for c in read_srt(path)]


@pytest.mark.parametrize("kind", ["jellyfin", "emby"])
def test_split_film_and_double_episode_from_jellyfin_and_emby(tmp_path, kind, monkeypatch):
    monkeypatch.setattr("factrack.service.video_duration_ms", lambda v: None)  # lengths come from the app
    media = tmp_path / "media"
    part_a = _video(media, "movies/Gull Rock (2026)/Gull Rock - part a.mkv", srt=False)
    part_b = _video(media, "movies/Gull Rock (2026)/Gull Rock - part b.mkv", srt=False)
    double = _video(media, "tv/Twin Peaks/Twin Peaks - S01E01-E02.mkv", srt=False)
    store = Store(tmp_path / "config")
    store.update_settings(community_enabled=False, notes_level="heavy", path_mappings={"/data": str(media)},
                          **{f"{kind}_url": "http://tower:8096", f"{kind}_token": "tok-123", f"{kind}_user_id": "u1",
                             f"{kind}_libraries": ["lm", "lt"]})
    svc = Service(store, media_transport=httpx.MockTransport(SplitFilesServer(kind)))
    svc.scan()

    # The film: one title over both files, in the app's order, each part on its own clock
    film = svc.items[f"{kind}-m5"]
    assert [Path(f).name for f in film.files] == ["Gull Rock - part a.mkv", "Gull Rock - part b.mkv"]
    store.save_track("movies/tt0111161", dict(_bundle(), official=["n1", "n2"],
                                              notes=[_note("n1", 10_000, "A line from the first part."),
                                                     _note("n2", 3_610_000)]))
    name = "Factrack."
    assert svc.publish(f"{kind}-m5")["status"] == "ready"
    assert _starts(part_a.with_name(f"Gull Rock - part a.{name}zxx.srt")) == [10_000]
    assert _starts(part_b.with_name(f"Gull Rock - part b.{name}zxx.srt")) == [10_000]  # 1 h 0 min 10 s into the film
    # The later part's dialogue is the subtitles the app downloaded for that part
    cues, where = svc.file_dialogue(part_b, f"{kind}-m5")
    assert len(cues) == 2 and "downloaded" in where

    # The two-episode file: a title for each episode, and the file holds both, one after the other
    first, second = svc.items[f"{kind}-e9"], svc.items[f"{kind}-e9-e2"]
    assert (first.episode, second.episode, first.files) == (1, 2, second.files)
    assert second.track_key == "tv/tvdb-70533/s01e02" and second.extra["id"] == "e9"
    for n in (1, 2):
        store.save_track(f"tv/tvdb-70533/s01e{n:02}", dict(_bundle(), reference={"runtime_ms": 1_300_000},
                                                         notes=[_note("n1", 100_000)]))
    store.set_state(f"{kind}-e9", status="ready")
    assert svc.publish(f"{kind}-e9-e2")["status"] == "ready"
    assert _starts(double.with_name(f"Twin Peaks - S01E01-E02.{name}zxx.srt")) == [100_000, 1_400_000]


@pytest.mark.parametrize("name, last, title", [
    ("Show S01E03-E04 - Cat", 4, "Cat"), ("Show S01E03E04E05 Cat", 5, "Cat"), ("Show S01E03-05 Cat", 5, "Cat"),
    ("Show.S01E03.S01E04.Cat.1080p", 4, "Cat"), ("Show - S01E03-S01E04 - Cat", 4, "Cat"),  # two of Sonarr's ways
    ("Show - S01E03 - S01E04 - Cat", 4, "Cat"), ("Show - 1x03-1x04-1x05 - Cat", 5, "Cat"),
    ("Show S01E03+E04 Cat", 4, "Cat"), ("Show S01E03 & E04 - Cat", 4, "Cat"),
    ("Show - S01E03 - Cat", 3, "Cat"), ("Show S01E03-S02E04", 3, None), ("Show S01E03 & 4 More", 3, "& 4 More"),
    ("Show - S01E03-1080p", 3, ""), ("Show 1x03 - 10 Cats", 3, "10 Cats"), ("Show - S01E03 - 12 Cats", 3, "12 Cats"),
    ("Show - S01E03 - S02 Recap", 3, "S02 Recap"), ("Show S01E03-S01E03", 3, None)])
def test_the_episodes_a_file_holds_from_its_name(name, last, title):
    """S01E03.S01E04 and 1x03-1x04 were taken as their first episode alone: the second one's facts never showed."""
    assert folders.last_episode(name, 3) == last
    assert title is None or folders._episode_title(name) == title


def test_folders_file_holding_two_episodes_is_two_titles(tmp_path):
    from factrack import folders
    media = tmp_path / "media"
    v = _video(media, "TV/Twin Peaks {tvdb-70533}/Season 01/Twin Peaks - S01E01-E02.mkv", srt=False)
    _video(media, "TV/Twin Peaks {tvdb-70533}/Season 01/Twin Peaks - S01E03 - 1080p.mkv", srt=False)
    items, _ = folders.scan([str(media / "TV")])
    got = sorted((it.episode, it.rating_key.endswith("-e2"), it.files == [str(v)]) for it in items)
    assert got == [(1, False, True), (2, True, True), (3, False, False)]
    assert {it.track_key for it in items} == {f"tv/tvdb-70533/s01e0{n}" for n in (1, 2, 3)}


# ---------- DVD and Blu-ray folders ----------

def test_folders_leave_out_disc_folders(tmp_path):
    """The VOBs of a VIDEO_TS folder and the streams of a BDMV folder are pieces of one disc, not titles: each had
    become a title of its own, and the subtitle files written beside them reach no player."""
    from factrack import folders
    media = tmp_path / "media"
    for rel in ("Movies/Heat (1995)/VIDEO_TS/VTS_01_1.VOB", "Movies/Heat (1995)/VIDEO_TS/VTS_01_2.VOB",
                "Movies/Alien (1979)/BDMV/STREAM/00000.m2ts", "Movies/Ran (1985)/Ran (1985).mkv"):
        _video(media, rel, srt=False)
    assert [p.name for p in folders.videos([str(media / "Movies")])] == ["Ran (1985).mkv"]


def test_jellyfin_disc_folder_gets_a_clear_message_and_no_stray_file(tmp_path):
    """Jellyfin and Emby list a DVD or Blu-ray folder as a title whose path is the folder. Its notes were written as
    "<folder>.zxx.srt" beside the folder, where no player reads them."""
    disc = tmp_path / "media" / "Heat (1995)"
    (disc / "VIDEO_TS").mkdir(parents=True)
    (disc / "VIDEO_TS" / "VTS_01_1.VOB").write_bytes(b"\0" * 2048)
    store = Store(tmp_path / "config")
    svc = Service(store)
    item = MediaItem(rating_key="jf-1", title="Heat", year=1995, kind="movie", files=[str(disc)], imdb="tt0113277",
                     source="jellyfin")
    assert svc.local_videos(item) == [] and svc.disc_folder(item)
    assert "DVD or Blu-ray folder" in svc.no_video_message(item)
    gone = MediaItem(rating_key="jf-2", title="Alien", year=1979, kind="movie", files=[str(tmp_path / "nope.mkv")],
                     imdb="tt0078748", source="jellyfin")
    assert not svc.disc_folder(gone) and "folder mappings" in svc.no_video_message(gone)


# ---------- titles looked at again ----------

def _record(svc):
    queued = []
    svc.enqueue = lambda key, trigger="manual", from_ms=None: queued.append((key, trigger))
    return queued


def test_a_title_without_subtitles_is_looked_at_again(tmp_path):
    """Subtitles often arrive after the film (Bazarr, or the subtitle search the title's page suggests). A title once
    marked No subtitles was never looked at again, even after they arrived."""
    media, store, svc, c = folder_app(tmp_path)
    v = _video(media, "Movies/Fargo (1996) tt0116282.mkv", srt=False)
    c.post("/api/ui/folders", json={"folders": [str(media / "Movies")]})
    key = next(iter(svc.items))
    store.save_track("movies/tt0116282", _bundle())
    assert svc.process(key)["status"] == "no-subs"
    queued = _record(svc)
    assert appmod.run_scheduled(store, svc) == [key] and queued == [(key, "nightly")]
    v.with_name(v.stem + ".en.srt").write_text(SRT, encoding="utf-8")
    assert svc.process(key, trigger="nightly")["status"] == "ready"
    assert v.with_name(v.stem + ".zxx.srt").is_file()


def test_a_title_matched_again_loses_the_other_titles_notes(tmp_path):
    """Fix Match in Plex (Identify in Jellyfin and Emby) keeps the item and changes the title it is. Its subtitle
    files kept the notes of the title it had been taken for, and it still showed as ready."""
    media, store, svc, c = folder_app(tmp_path)
    v = _video(media, "Movies/Fargo (1996) tt0116282.mkv")
    c.post("/api/ui/folders", json={"folders": [str(media / "Movies")]})
    key = next(iter(svc.items))
    store.save_track("movies/tt0116282", _bundle())
    assert svc.publish(key)["track_key"] == "movies/tt0116282"
    trivia = v.with_name(v.stem + ".zxx.srt")
    assert trivia.is_file()
    svc.scan()  # the same title: nothing happens
    assert trivia.is_file() and store.get_state(key)["status"] == "ready"
    store.set_state(key, track_key="movies/tt0099785")  # as if written while the app took it for Home Alone
    queued = _record(svc)
    svc.scan()
    assert not trivia.exists() and queued == [(key, "new")] and store.get_state(key)["status"] == "new"
    assert v.with_name(v.stem + ".en.srt").is_file()  # the viewer's own dialogue is never touched


def test_fix_match_by_hand_takes_the_wrong_titles_notes_away(tmp_path):
    media, store, svc, c = folder_app(tmp_path)
    v = _video(media, "Movies/Fargo (1996) tt0116282.mkv")
    c.post("/api/ui/folders", json={"folders": [str(media / "Movies")]})
    key = next(iter(svc.items))
    store.save_track("movies/tt0116282", _bundle())
    svc.publish(key)
    assert v.with_name(v.stem + ".zxx.srt").is_file()
    assert c.post(f"/api/ui/items/{key}/match", json={"imdb": "tt0099785", "title": "Home Alone"}).status_code == 200
    assert not v.with_name(v.stem + ".zxx.srt").exists() and v.with_name(v.stem + ".en.srt").is_file()


def test_a_media_server_on_windows_maps_to_this_containers_folders(tmp_path):
    """Plex, Jellyfin or Emby on a Windows PC name files D:\\Movies\\Heat.mkv: no folder mapping could match them, so
    every title said "Can't see the video file" even with the mapping set."""
    from factrack.plex import map_path, suggest_mapping
    movies = tmp_path / "media" / "Movies"
    (movies / "Heat (1995)").mkdir(parents=True)
    maps = {"D:\\Movies": str(movies), "\\\\nas\\tv\\": "/media/tv", "/data": "/media/data"}
    assert map_path("D:\\Movies\\Heat (1995)\\Heat.mkv", maps) == movies / "Heat (1995)" / "Heat.mkv"
    assert map_path("d:\\movies\\Heat (1995)\\Heat.mkv", maps) == movies / "Heat (1995)" / "Heat.mkv"
    assert map_path("\\\\NAS\\TV\\Show\\S01E01.mkv", maps) == Path("/media/tv/Show/S01E01.mkv")
    assert map_path("D:\\MoviesOld\\Heat.mkv", maps) == Path("D:\\MoviesOld\\Heat.mkv")  # another folder
    assert map_path("/data/a.mkv", maps) == Path("/media/data/a.mkv")  # Linux paths as before
    assert suggest_mapping("D:\\Movies", [str(tmp_path / "media")]) == str(movies)


def test_a_title_showing_an_error_is_tried_again_on_schedule(tmp_path):
    """"Can't see the video file" stayed after the folder mapping was fixed, until Get notes was pressed by hand."""
    media, store, svc, c = folder_app(tmp_path)
    _video(media, "Movies/Fargo (1996) tt0116282.mkv")
    c.post("/api/ui/folders", json={"folders": [str(media / "Movies")]})
    key = next(iter(svc.items))
    store.set_state(key, status="error", message="Can't see the video file. Check folder mappings in Settings.")
    queued = _record(svc)
    assert appmod.run_scheduled(store, svc) == [key] and queued == [(key, "nightly")]


def test_an_upgraded_video_file_gets_the_notes_again(tmp_path):
    """Radarr and Sonarr upgrade a film to a new file name (Bluray-1080p to Remux-2160p). Plex keeps the title, so it
    stayed Ready while the new file had no trivia track, and the old file's track was left behind."""
    media, store, svc, c = folder_app(tmp_path)
    _video(media, "Movies/Fargo (1996) tt0116282.mkv")
    c.post("/api/ui/folders", json={"folders": [str(media / "Movies")]})
    key = next(iter(svc.items))
    store.save_track("movies/tt0116282", _bundle())
    assert svc.publish(key)["files"] == svc.items[key].files
    svc.scan()  # the same file: nothing happens
    assert store.get_state(key)["status"] == "ready"
    old = _video(tmp_path / "before", "Fargo (1996) Bluray-1080p.mkv")  # the copy the notes were written for
    svc.write_sidecar(old, store.load_track("movies/tt0116282"), [])
    left = old.with_name(old.stem + ".zxx.srt")
    assert left.is_file()
    old.unlink()  # replaced by the upgrade
    store.set_state(key, files=[str(old)])
    queued = _record(svc)
    svc.scan()
    assert queued == [(key, "community")] and not left.exists()  # ours beside the gone file, not the viewer's own
    assert old.with_name(old.stem + ".en.srt").is_file()
    assert store.get_state(key)["files"] == svc.items[key].files


def test_a_copy_saved_over_the_old_one_is_fitted_again(tmp_path):
    """Radarr or Sonarr keeping the file name ("Fargo (1996).mkv"), or Bazarr replacing or re-syncing the subtitles:
    the names stayed the same, so the title stayed Ready with notes timed to the copy that was there before."""
    import os
    media, store, svc, c = folder_app(tmp_path)
    v = _video(media, "Movies/Fargo (1996) tt0116282.mkv")
    c.post("/api/ui/folders", json={"folders": [str(media / "Movies")]})
    key = next(iter(svc.items))
    store.save_track("movies/tt0116282", _bundle())
    assert svc.publish(key)["stamp"]
    queued = _record(svc)
    assert appmod.run_scheduled(store, svc) == [] and queued == []  # nothing changed
    v.write_bytes(b"\1" * 4096)  # the better copy, same name
    assert appmod.run_scheduled(store, svc) == [key] and queued == [(key, "community")]  # never the AI
    svc.publish(key)
    queued.clear()
    sub = v.with_name(v.stem + ".en.srt")
    sub.write_text(sub.read_text(encoding="utf-8") + "\n", encoding="utf-8")  # Bazarr re-synced it
    os.utime(sub, ns=(1, 1))
    assert appmod.run_scheduled(store, svc) == [key]
    svc.publish(key)
    queued.clear()
    v.with_name(v.stem + ".zxx.srt").write_text("ours, rewritten", encoding="utf-8")  # our own files don't count
    assert appmod.run_scheduled(store, svc) == []
    store.set_state(key, stamp=None)  # written by an earlier version: what's there now is noted, nothing queued
    assert appmod.run_scheduled(store, svc) == [] and store.get_state(key)["stamp"]
    from unittest import mock
    with mock.patch.object(Path, "open", side_effect=AssertionError("read a file")), \
            mock.patch.object(Path, "read_bytes", side_effect=AssertionError("read a file")):
        assert svc.copy_stamp(svc.items[key]) == store.get_state(key)["stamp"]  # names and times only, every night


def test_a_trailer_beside_the_film_is_not_the_film(tmp_path):
    """Plex, Jellyfin, Emby and Kodi read "Heat (1995)-trailer.mkv" (and -deleted2, " trailer", trailer.mkv) beside
    the film as its extras. The folder scan took each for another copy of the film and wrote the film's notes beside
    it; an episode's extra became an episode called "trailer"."""
    media, store, svc, c = folder_app(tmp_path)
    film = _video(media, "Movies/Fargo (1996) tt0116282/Fargo (1996) tt0116282.mkv")
    extras = [_video(media, f"Movies/Fargo (1996) tt0116282/{n}.mkv", srt=False) for n in
              ("Fargo (1996) tt0116282-trailer", "Fargo (1996) tt0116282-deleted2", "Fargo (1996) tt0116282 Trailer",
               "trailer")]
    _video(media, "Movies/Fargo (1996) tt0116282/clips/Interview.mkv", srt=False)  # a Jellyfin extras folder
    _video(media, "TV/Twin Peaks {tvdb-70533}/Season 1/Twin Peaks - S01E02.mkv")
    _video(media, "TV/Twin Peaks {tvdb-70533}/Season 1/Twin Peaks - S01E02-behindthescenes.mkv", srt=False)
    # what an earlier version wrote beside a trailer, and someone's own file beside another extra: only ours goes
    store.save_track("movies/tt0116282", _bundle())
    svc.write_sidecar(extras[0], store.load_track("movies/tt0116282"), [])
    ours = extras[0].with_name(extras[0].stem + ".zxx.srt")
    theirs = extras[1].with_name(extras[1].stem + ".zxx.srt")
    theirs.write_text("1\n00:00:01,000 --> 00:00:02,000\nMine.\n", encoding="utf-8")
    c.post("/api/ui/folders", json={"folders": [str(media / "Movies"), str(media / "TV")]})
    assert sorted((it.kind, [Path(f).name for f in it.files]) for it in svc.items.values()) == [
        ("episode", ["Twin Peaks - S01E02.mkv"]), ("movie", [film.name])]
    assert not ours.exists() and theirs.is_file()


def test_a_show_sharing_its_name_is_never_guessed(tmp_path):
    """"The Office" is a British and an American sitcom, "The Twilight Zone" four shows, and Wikidata's first
    "Battlestar Galactica (2003)" is a video game. The name lookup took the first, so a British Office got the
    American one's notes. Now a name that fits more than one title waits for the owner to pick."""
    wd = {
        "Q1": {"label": "The Office", "desc": "American sitcom broadcast on NBC",
               "claims": {"P345": "tt0386676", "P580": {"time": "+2005-03-24T00:00:00Z"}}},
        "Q2": {"label": "The Office", "desc": "British sitcom television series",
               "claims": {"P345": "tt0290978", "P580": {"time": "+2001-07-09T00:00:00Z"}}},
        "Q3": {"label": "Battlestar Galactica", "desc": "2003 video game based on the original 1978 series",
               "claims": {"P345": "tt0368594", "P577": {"time": "+2003-10-21T00:00:00Z"}}},
        "Q4": {"label": "Battlestar Galactica", "desc": "2004–2009 American science fiction television series",
               "claims": {"P345": "tt0407362", "P580": {"time": "+2003-12-08T00:00:00Z"}}},
        "Q5": {"label": "Battlestar Galactica", "desc": "American science fiction television series of the 1970s",
               "claims": {"P345": "tt0076984", "P580": {"time": "+1978-09-17T00:00:00Z"}}},
    }
    media, store, svc, c = folder_app(tmp_path, transport=wikidata(wd))
    office = _video(media, "TV/The Office/Season 1/The Office - S01E01.mkv")
    _video(media, "TV/The Office/Season 1/The Office - S01E02.mkv")
    _video(media, "TV/Battlestar Galactica (2003)/Season 1/Battlestar Galactica (2003) - S01E01.mkv")
    _video(media, "TV/Battlestar Galactica (1978)/Season 1/Battlestar Galactica (1978) - S01E01.mkv")
    c.post("/api/ui/folders", json={"folders": [str(media / "TV")]})
    wait_lookups(svc)
    keys = sorted(str(it.track_key) for it in svc.items.values())
    assert keys == ["None", "None", "tv/tt0076984/s01e01", "tv/tt0407362/s01e01"]

    # A match an earlier version made by name is made again, and the wrong title's notes beside the file go.
    key = folders_key(office)
    store.save_track("tv/tt0386676/s01e01", _bundle("tt0386676", "The Office", episode={"season": 1, "episode": 1}))
    svc.write_sidecar(office, store.load_track("tv/tt0386676/s01e01"), [])
    wrong = office.with_name(office.stem + ".zxx.srt")
    store.save_lookup(str(office), {"ids": {"imdb": "tt0386676"}, "title": "The Office", "year": 2005, "by": "name",
                                    "at": 1})
    store.set_state(key, status="ready", track_key="tv/tt0386676/s01e01")
    assert wrong.is_file()
    svc.scan()
    wait_lookups(svc)
    assert svc.items[key].track_key is None and not wrong.exists()
    assert store.get_state(key)["status"] == "new" and "Fix match" in store.get_state(key)["message"]
    assert store.lookups()[str(office)]["v"] == 2 and "cached" not in store.lookups()[str(office)]
    svc.scan()  # and it stays unmatched
    assert svc.items[key].track_key is None and store.get_state(key)["status"] == "new"


def folders_key(video):
    from factrack import folders
    return folders.item_key(folders.file_id(video))


def test_an_app_asking_by_a_shared_file_name_gets_its_own_title(tmp_path):
    """Files of two titles can share a name (Show A/Season 1/S01E01.mkv). An app asking which title its file is got
    whichever of them the server listed first: another show's notes."""
    media, store, svc, c = folder_app(tmp_path)
    _video(media, "TV/Twin Peaks {tvdb-70533}/S01E01.mkv")
    _video(media, "TV/Fargo {tvdb-269613}/S01E01.mkv")
    c.post("/api/ui/folders", json={"folders": [str(media / "TV")]})
    assert sorted(it.track_key for it in svc.items.values()) == ["tv/tvdb-269613/s01e01", "tv/tvdb-70533/s01e01"]
    for show, key in (("Fargo {tvdb-269613}", "tv/tvdb-269613/s01e01"), ("Twin Peaks {tvdb-70533}", "tv/tvdb-70533/s01e01")):
        got = c.get("/api/v1/match", params={"name": f"/Volumes/TV/{show}/S01E01.mkv"}).json()
        assert got["key"] == key
    assert c.get("/api/v1/match", params={"name": "S01E01.mkv"}).status_code == 404  # which one? it can't tell


def test_plexs_own_optimized_copies_get_no_trivia_file(tmp_path):
    """Plex's Optimize keeps its copies in a "Plex Versions" folder beside the film, and lists them as versions of
    it. A trivia file was written beside each (where Plex never shows it, and deletes it with the folder), and a
    folder scan took the copy for a second film."""
    from factrack.plex import _files, _lengths
    meta = {"Media": [
        {"Part": [{"file": "/data/Movies/Heat (1995)/Heat (1995).mkv", "duration": 10_200_000}]},
        {"proxyType": 42, "target": "Optimized for TV", "Part": [
            {"file": "/data/Movies/Heat (1995)/Plex Versions/Optimized for TV/Heat (1995).mp4", "duration": 10_200_000}]},
        {"Part": [{"file": "D:\\Movies\\Heat (1995)\\Plex Versions\\Optimized for Mobile\\Heat (1995).mp4"}]}]}
    assert _files(meta) == ["/data/Movies/Heat (1995)/Heat (1995).mkv"]
    assert list(_lengths(meta)) == ["/data/Movies/Heat (1995)/Heat (1995).mkv"]
    media, store, svc, c = folder_app(tmp_path)
    _video(media, "Movies/Fargo (1996) tt0116282/Fargo (1996) tt0116282.mkv")
    _video(media, "Movies/Fargo (1996) tt0116282/Plex Versions/Optimized for TV/Fargo (1996) tt0116282.mp4", srt=False)
    c.post("/api/ui/folders", json={"folders": [str(media / "Movies")]})
    assert [[Path(f).name for f in it.files] for it in svc.items.values()] == [["Fargo (1996) tt0116282.mkv"]]
    # A trivia file an earlier version wrote beside the copy goes once the title's files are next looked at.
    key = next(iter(svc.items))
    store.save_track("movies/tt0116282", _bundle())
    svc.publish(key)
    copy = media / "Movies/Fargo (1996) tt0116282/Plex Versions/Optimized for TV/Fargo (1996) tt0116282.mp4"
    svc.write_sidecar(copy, store.load_track("movies/tt0116282"), [])
    left = copy.with_name(copy.stem + ".zxx.srt")
    store.set_state(key, files=svc.items[key].files + [str(copy)])
    queued = _record(svc)
    svc.scan()
    assert not left.exists() and copy.is_file() and queued == [(key, "community")]


def test_fix_match_follows_a_renamed_folder(tmp_path):
    """The owner's pick was kept by the file's path: renaming or moving the folder (Radarr moving the film, a tidy-up)
    lost it, and the film went back to a guess with no notes."""
    media, store, svc, c = folder_app(tmp_path, transport=wikidata({}))
    v = _video(media, "Movies/Home video/Home video.mkv")
    other = _video(media, "Movies/Elsewhere/Home video.mkv")  # same name, another size: not the same file
    other.write_bytes(b"\0" * 4096)
    c.post("/api/ui/folders", json={"folders": [str(media / "Movies")]})
    wait_lookups(svc)
    key = folders_key(v)
    c.post(f"/api/ui/items/{key}/match", json={"imdb": "tt0099785", "title": "Home Alone", "year": 1990})
    (media / "Movies/Home video").rename(media / "Movies/Home Alone (1990)")
    moved = media / "Movies/Home Alone (1990)/Home video.mkv"
    svc.scan()
    assert svc.items[folders_key(moved)].track_key == "movies/tt0099785"
    assert svc.items[folders_key(other)].track_key is None
    assert list(store.settings.file_matches) == [str(moved)]
    # going back to a guess still works after the move
    assert c.post(f"/api/ui/items/{folders_key(moved)}/match", json={"clear": True}).status_code == 200
    svc.scan()
    assert store.settings.file_matches == {} and svc.items[folders_key(moved)].track_key is None


def test_a_media_server_on_a_mac_finds_accented_names(tmp_path):
    """A Mac writes "Amélie" with the accent as its own character; a NAS share usually keeps "é" as one. Plex on a
    Mac named the file one way and this container saw it the other, so every title with an accent said it couldn't
    see the video file."""
    import unicodedata
    from factrack.plex import map_path
    movies = tmp_path / "media" / "Movies"
    film = movies / "Amélie (2001)" / "Amélie (2001).mkv"
    film.parent.mkdir(parents=True)
    film.write_bytes(b"\0")
    maps = {"/Volumes/Movies": str(movies)}
    decomposed = unicodedata.normalize("NFD", "/Volumes/Movies/Amélie (2001)/Amélie (2001).mkv")
    assert map_path(decomposed, maps) == film and map_path(decomposed, maps).is_file()
    assert map_path("/Volumes/Movies/Amélie (2001)/Amélie (2001).mkv", maps) == film
    assert map_path("/Volumes/Movies/Gone (2001).mkv", maps) == movies / "Gone (2001).mkv"  # not there: as before


def test_subtitles_without_match_are_not_reported_as_fitted(tmp_path):
    media, store, svc, c = folder_app(tmp_path)
    _video(media, "Movies/Example (1994) {imdb-tt0111161}/Example (1994).mkv")
    c.post("/api/ui/folders", json={"folders": [str(media / "Movies")]})
    bundle = _bundle()
    bundle["notes"][0]["anchor"]["text"] = "Entirely different dialogue"
    bundle["reference"] = {"runtime_ms": 69000}
    store.save_track("movies/tt0111161", bundle)
    fid = c.get("/api/v1/media/files").json()["files"][0]["id"]
    notes = c.get(f"/api/v1/media/files/{fid}/notes").json()
    assert notes["fitted_to_file"] is False
    assert notes["sync"]["speed"] == 1 and notes["notes"][0]["start_ms"] == 10000


def test_a_jellyfin_library_of_links_gets_facts_beside_the_links(tmp_path):
    """Jellyfin 10.11 gives the file a link leads to as each version's path, and looks for subtitle files beside the
    link. Seen on a real 10.11.11: the facts never showed up. Files written there before are taken away."""
    media = tmp_path / "media"
    real = [_video(media, f"store/{n}.mkv", srt=False) for n in ("a", "b")]
    lib = media / "movies" / "Heat (1995)"
    lib.mkdir(parents=True)
    links = [lib / f"Heat (1995) - {n}.mkv" for n in ("1080p", "2160p")]
    for link, to in zip(links, real):
        link.symlink_to(to)
        link.with_name(f"{link.stem}.en.srt").write_text(SRT)
        to.with_name(f"{to.stem}.en.srt").write_text(SRT)
    asked = []

    class Links(FakeMediaServer):
        links_shown = False

        def __call__(self, request):
            q = dict(request.url.params)
            if q.get("Ids"):
                asked.append(q["Ids"])
                return httpx.Response(200, json={"Items": [{"Id": "m1b", "Path": str(links[1] if self.links_shown else real[1])}]})
            if request.url.path == "/Users/u1/Items/m1":
                return httpx.Response(200, json=self.items("lm", "Movie,Episode")[0])
            return super().__call__(request)

        def items(self, parent, types):
            if parent != "lm" or types != "Movie,Episode":
                return []
            return [{"Id": "m1", "Type": "Movie", "Name": "Heat", "ProductionYear": 1995, "ProviderIds": {"Imdb": "tt0113277"},
                     "Path": str(links[0] if self.links_shown else real[0]),
                     "MediaSources": [{"Id": "m1b", "Path": str(real[1])}, {"Id": "m1", "Path": str(real[0])}]}]

    fake = Links("jellyfin")
    fake.root = str(media)
    store = Store(tmp_path / "config")
    store.update_settings(media_roots=[str(media)], community_enabled=False, jellyfin_url="http://tower:8096",
                          jellyfin_token="tok-123", jellyfin_user_id="u1", jellyfin_libraries=["lm"])
    store.save_track("movies/tt0113277", _bundle("tt0113277", "Heat"))
    svc = Service(store, media_transport=httpx.MockTransport(fake))
    svc._ensure_worker = lambda: None
    svc.scan()  # as 0.6.1 saw it
    svc.publish("jellyfin-m1")
    beside_real = [p.with_name(f"{p.stem}.Factrack.zxx.srt") for p in real]
    assert all(p.is_file() for p in beside_real)

    fake.links_shown = True
    svc.scan()
    assert sorted(svc.items["jellyfin-m1"].files) == sorted(map(str, links))
    assert asked[-1] == "m1b"
    assert [s["Path"] for s in svc.media_server("jellyfin").item("m1")["MediaSources"]] == [str(links[1]), str(links[0])]
    svc.publish("jellyfin-m1")
    assert all(p.with_name(f"{p.stem}.Factrack.zxx.srt").is_file() for p in links)
    assert not any(p.is_file() for p in beside_real)
    assert all(p.with_name(f"{p.stem}.en.srt").is_file() for p in real)  # only ever its own


def test_a_video_replaced_while_its_facts_are_written_leaves_nothing_behind(tmp_path, monkeypatch):
    folder = tmp_path / "Heat (1995)"
    folder.mkdir()
    old, new = folder / "Heat 1080p.mkv", folder / "Heat 2160p.mkv"
    for video in (old, new):
        video.with_suffix(".en.srt").write_text(SRT)
    old.write_bytes(b"x")

    class Upgraded(FakeMediaServer):
        def items(self, parent, types):
            path = str(old if old.exists() else new)
            return [{"Id": "m1", "Type": "Movie", "Name": "Heat", "ProductionYear": 1995, "Path": path, "ProviderIds": {
                "Imdb": "tt0113277"}, "MediaSources": [{"Id": "m1", "Path": path}]}] if types == "Movie,Episode" else []

    store = Store(tmp_path / "config")
    store.update_settings(media_roots=[str(tmp_path)], community_enabled=False, jellyfin_url="http://tower:8096",
                          jellyfin_token="tok-123", jellyfin_user_id="u1", jellyfin_libraries=["lm"])
    store.save_track("movies/tt0113277", _bundle("tt0113277", "Heat"))
    svc = Service(store, media_transport=httpx.MockTransport(Upgraded("jellyfin")))
    svc._ensure_worker = lambda: None
    svc.scan()
    write = svc.write_sidecars

    def upgraded_meanwhile(*args, **kwargs):
        old.unlink()
        new.write_bytes(b"xx")
        svc.scan()
        return write(*args, **kwargs)

    monkeypatch.setattr(svc, "write_sidecars", upgraded_meanwhile)
    svc.publish("jellyfin-m1")
    monkeypatch.setattr(svc, "write_sidecars", write)
    svc.publish("jellyfin-m1")  # what that scan asked for
    assert [p.name for p in folder.glob("*.zxx.srt")] == ["Heat 2160p.Factrack.zxx.srt"]


@pytest.mark.parametrize("kind", ["jellyfin", "emby"])
def test_playing_a_file_with_two_episodes_asks_for_the_facts_of_both(tmp_path, kind):
    """The media app names one episode of the file, and with "The first time someone plays it" the other's facts were
    never written: nobody plays it by itself."""
    from fastapi.testclient import TestClient
    import factrack.web.app as appmod
    store = Store(tmp_path / "config")
    store.update_settings(community_enabled=False, ai_when="play",
                          **{f"{kind}_url": "http://tower:8096", f"{kind}_token": "tok-123", f"{kind}_user_id": "u1",
                             f"{kind}_libraries": ["lm", "lt"]})
    svc = Service(store, media_transport=httpx.MockTransport(SplitFilesServer(kind)))
    svc.scan()
    asked = []
    svc.enqueue = lambda key, trigger="manual", **_: asked.append((key, trigger))
    client = TestClient(appmod.create_app(store, svc, background=False))
    url = f"/api/v1/media/webhook?kind={kind}&key={store.settings.webhook_key}"
    event = {"jellyfin": {"NotificationType": "PlaybackStart", "ItemId": "e9"},
             "emby": {"Event": "playback.start", "Item": {"Id": "e9"}}}[kind]
    assert client.post(url, json=event).json() == {"ok": True}
    assert asked == [(f"{kind}-e9", "play"), (f"{kind}-e9-e2", "play")]
    store.set_state(f"{kind}-e9", status="ready")
    assert client.post(url, json=event).json() == {"ok": True}
    assert asked[2:] == [(f"{kind}-e9-e2", "play")]


@pytest.mark.parametrize("kind", ["jellyfin", "emby"])
def test_a_title_added_in_jellyfin_or_emby_is_looked_at_within_the_minute(tmp_path, monkeypatch, kind):
    """Their webhook names one item of a file holding two episodes: both get facts."""
    import time
    from fastapi.testclient import TestClient
    import factrack.web.app as appmod
    store = Store(tmp_path / "config")
    store.update_settings(community_enabled=False, auto_new_media=False,
                          **{f"{kind}_url": "http://tower:8096", f"{kind}_token": "tok-123", f"{kind}_user_id": "u1",
                             f"{kind}_libraries": ["lm", "lt"]})
    svc = Service(store, media_transport=httpx.MockTransport(SplitFilesServer(kind)))
    asked, real = [], time.sleep
    svc.enqueue = lambda key, trigger="manual", **_: asked.append((key, trigger))
    monkeypatch.setattr(appmod.time, "sleep", lambda s: real(0.01))
    client = TestClient(appmod.create_app(store, svc, background=False))
    url = f"/api/v1/media/webhook?kind={kind}&key={store.settings.webhook_key}"
    event = {"jellyfin": {"NotificationType": "ItemAdded", "ItemId": "e9"},
             "emby": {"Event": "library.new", "Item": {"Id": "e9"}}}[kind]
    assert client.post(url, json=event).json() == {"ok": True}
    real(0.2)
    assert not svc.items and not asked  # "Get facts for new titles automatically" is off
    store.update_settings(auto_new_media=True)
    for _ in range(2):  # and the second event, once the first is done with, is still listened to
        asked.clear()
        assert client.post(url, json=event).json() == {"ok": True}
        for _ in range(300):
            if len(asked) == 2:
                break
            real(0.01)
        assert asked == [(f"{kind}-e9", "new"), (f"{kind}-e9-e2", "new")]
        real(0.1)


# ---------- a whole library's check, asked of the disk ----------

def _questions(monkeypatch, root: Path, f) -> int:
    """How often f asked for something under this folder: over a network share, each one is a trip."""
    import os
    n = 0

    def counted(name):
        real = getattr(os, name)

        def ask(path=".", *a, **k):
            nonlocal n
            n += isinstance(path, (str, Path)) and str(path).startswith(str(root))
            return real(path, *a, **k)
        return ask
    with monkeypatch.context() as m:
        for name in ("stat", "lstat", "scandir", "listdir"):
            m.setattr(os, name, counted(name))
        f()
    return n


def test_a_library_check_asks_the_disk_little(tmp_path, monkeypatch):
    """Four .nfo files and eight Subs folders were looked for beside every title, on each scan and nightly check."""
    from factrack.config import Store
    from factrack.service import Service
    media = tmp_path / "media"
    for n in range(20):
        _video(media, f"Film {n} (2001) {{imdb-tt00000{n:02}}}/Film {n}.mkv")
        _video(media, f"A Show {{tvdb-1}}/Season 01/A Show - S01E{n + 1:02}.mkv")
    svc = Service(Store(tmp_path / "config"))
    svc.store.update_settings(setup_complete=True, media_roots=[str(media)], media_folders=[str(media)],
                              community_enabled=False)
    assert _questions(monkeypatch, media, svc.scan) < 100  # 40 titles in 22 folders
    assert len(svc.items) == 40
    names = svc.names_once()
    assert _questions(monkeypatch, media, lambda: [svc.copy_changed(k, i, names) for k, i in svc.items.items()]) < 130


@pytest.mark.parametrize("nfo", ["Film.nfo", "Film.NFO", "movie.nfo"])
def test_an_nfo_is_still_read_when_the_folder_lists_one(tmp_path, nfo):
    _video(tmp_path, "Somebody/Film.mkv").with_name(nfo).write_text("https://www.imdb.com/title/tt0000005/")
    _video(tmp_path, "Shows/Season 1/S01E02.mkv")
    (tmp_path / "Shows/tvshow.nfo").write_text('<tvshow><title>Shows</title><uniqueid type="imdb">tt0000006</uniqueid></tvshow>')
    found = {i.track_key for i in folders.scan([str(tmp_path)])[0]}
    assert found == {"tv/tt0000006/s01e02", None if nfo == "Film.NFO" else "movies/tt0000005"}


@pytest.mark.parametrize("folder", ["Subs", "subs", "Subtitles", "subtitles", "Subs/Film", "SUBS"])
def test_a_new_file_in_a_subs_folder_is_a_change(tmp_path, folder):
    from factrack.config import Store
    from factrack.service import Service
    video = _video(tmp_path, "Film [1080p]/Film [1080p].mkv" if folder != "Subs/Film" else "Film/Film.mkv")
    svc = Service(Store(tmp_path / "config"))
    item = folders.scan([str(tmp_path)])[0][0]
    before = svc.copy_stamp(item)
    (video.parent / folder).mkdir(parents=True)
    assert svc.copy_stamp(item) == before
    (video.parent / folder / "English.srt").write_text(SRT)
    assert (svc.copy_stamp(item) != before) == (folder != "SUBS")


def test_a_check_just_after_a_change_sees_it(tmp_path):
    """What one check read of a folder isn't used by the next: a file renamed in between was looked for in vain."""
    from factrack.config import Store
    from factrack.service import Service
    video = _video(tmp_path / "media", "Film (2001)/Film.mkv")
    svc = Service(Store(tmp_path / "config"))
    svc.store.update_settings(setup_complete=True, media_roots=[str(tmp_path / "media")],
                              media_folders=[str(tmp_path / "media")], community_enabled=False)
    svc.scan()
    (key, item), = svc.items.items()
    assert not svc.copy_changed(key, item, svc.names_once())  # noted
    video.with_name("Film.en.srt").rename(video.with_name("Film.de.srt"))
    assert svc.copy_changed(key, item, svc.names_once())
