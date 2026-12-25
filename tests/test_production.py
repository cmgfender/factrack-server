"""Things a server left running for months on someone's NAS runs into: hand-edited or damaged files, a settings
folder it can't write, a cache that only grows, and new titles with no webhook to announce them."""

import json
import os
import shutil
import time

import httpx
import pytest

from factrack.config import ConfigNotWritable, Store
from factrack.plex import PlexItem
from factrack.service import Service


# ---- damaged or hand-edited files never stop the server from starting ----

@pytest.mark.parametrize("name,content", [("state.json", "[]"), ("state.json", '"x"'), ("usage.json", "{}"),
                                          ("lookups.json", "[1]"), ("settings.json", "[]")])
def test_a_file_holding_the_wrong_kind_of_value_is_set_aside_not_fatal(tmp_path, name, content):
    (tmp_path / name).write_text(content)
    store = Store(tmp_path)
    Service(store)  # used to crash on a state.json that wasn't an object
    store.add_usage(time=time.time(), calls=1, chars=4)
    assert store.usage()["today"]["titles"] == 1
    assert store.lookups() == {} or name != "lookups.json"
    assert list(tmp_path.glob(f"{name}.broken-*")), "the odd file is kept for the owner to look at"


def test_a_title_status_that_isnt_an_object_is_dropped(tmp_path):
    (tmp_path / "state.json").write_text(json.dumps({"1": {"status": "ready"}, "2": "oops", "3": None}))
    store = Store(tmp_path)
    assert store.state == {"1": {"status": "ready"}}
    Service(store)


def test_a_track_file_that_isnt_an_object_reads_as_no_notes(tmp_path):
    store = Store(tmp_path)
    p = store.track_path("movies/tt1")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("[]")
    assert store.load_track("movies/tt1") is None


def test_damaged_paired_devices_are_kept_before_they_are_written_over(tmp_path):
    from factrack.nowplaying import Devices
    (tmp_path / "devices.json").write_text('{"devices": [')
    d = Devices(tmp_path)
    assert d.devices == []
    assert list(tmp_path.glob("devices.json.broken-*"))


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="root can write anywhere")
def test_a_settings_folder_it_cant_write_says_what_to_do(tmp_path):
    ro = tmp_path / "config"
    ro.mkdir()
    ro.chmod(0o555)
    try:
        with pytest.raises(ConfigNotWritable) as e:
            Store(ro)
        assert "PUID" in str(e.value) and str(ro) in str(e.value)
    finally:
        ro.chmod(0o755)


def test_the_message_for_a_folder_it_cant_write(tmp_path):
    msg = str(ConfigNotWritable(tmp_path, PermissionError(13, "Permission denied")))
    assert "Permission denied" in msg and "appdata" in msg and str(tmp_path) in msg


# ---- the cache doesn't grow for ever ----

def _file(p, size, age_days, now):
    p.write_bytes(b"x" * size)
    os.utime(p, (now - age_days * 86400, now - age_days * 86400))


def test_the_cache_drops_old_files_and_keeps_under_its_size(tmp_path, monkeypatch):
    store = Store(tmp_path)
    cache = tmp_path / "cache"
    cache.mkdir()
    now = time.time()
    _file(cache / "old.srt", 10, 400, now)
    _file(cache / "track-list.json", 10, 400, now)  # rewritten by the server itself: never removed here
    _file(cache / "a.srt", 600, 3, now)
    _file(cache / "b.srt", 600, 2, now)
    _file(cache / "c.srt", 600, 1, now)
    leftover = cache / "tmpabc"
    leftover.mkdir()
    (leftover / "dialogue.srt").write_text("half")
    os.utime(leftover, (now - 2 * 86400, now - 2 * 86400))
    fresh_tmp = cache / "tmpnew"
    fresh_tmp.mkdir()  # in use right now by a title being worked on
    monkeypatch.setattr(Store, "CACHE_MAX_BYTES", 1300)
    removed, freed = store.prune_cache(now)
    left = sorted(p.name for p in cache.iterdir())
    assert left == ["b.srt", "c.srt", "tmpnew", "track-list.json"]
    assert removed == 3 and freed == 610


def test_a_cached_subtitle_used_again_counts_as_used(tmp_path):
    from factrack.media import find_subtitles
    video = tmp_path / "Film.mkv"
    video.write_bytes(b"\0")
    (tmp_path / "Film.en.ass").write_text(
        "[Script Info]\nScriptType: v4.00+\n\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize\nStyle: Default,Arial,20\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,Hi there\n")
    cache = tmp_path / "cache"
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg to convert .ass")
    sub, _ = find_subtitles(video, cache)
    assert sub.parent == cache
    old = time.time() - 300 * 86400
    os.utime(sub, (old, old))
    find_subtitles(video, cache)
    assert sub.stat().st_mtime > old + 86400


# ---- new titles without a webhook ----

class FakePlex:
    def __init__(self):
        self.changed_at = "100"
        self.items = {"1": "Film One"}
        self.section_calls = self.all_calls = 0

    def handler(self, request):
        p = request.url.path
        if p == "/library/sections":
            self.section_calls += 1
            return httpx.Response(200, json={"MediaContainer": {"Directory": [
                {"key": "1", "title": "Movies", "type": "movie", "contentChangedAt": self.changed_at, "Location": []},
                {"key": "9", "title": "Other", "type": "movie", "contentChangedAt": str(time.time()), "Location": []}]}})
        if p == "/library/sections/1/all":
            self.all_calls += 1
            return httpx.Response(200, json={"MediaContainer": {"Metadata": [
                {"ratingKey": k, "title": t, "year": 2000, "type": "movie", "Guid": [{"id": f"imdb://tt{k}"}],
                 "Media": [{"Part": [{"file": f"/m/{t}.mkv"}]}]} for k, t in self.items.items()]}})
        return httpx.Response(404)


def _plex_setup(tmp_path):
    from factrack.web.app import library_watch
    store = Store(tmp_path)
    store.update_settings(setup_complete=True, auto_new_media=True, plex_url="http://plex:32400", plex_token="t",
                          libraries=["1"])
    plex = FakePlex()
    svc = Service(store, plex_transport=httpx.MockTransport(plex.handler))
    queued = []
    svc.enqueue = lambda key, trigger="manual", from_ms=None: queued.append((key, trigger))
    return store, svc, plex, queued, library_watch


def test_a_title_added_to_plex_is_queued_without_a_webhook(tmp_path):
    store, svc, plex, queued, library_watch = _plex_setup(tmp_path)
    svc.scan()
    last = {}
    assert library_watch(store, svc, last) == []  # the first look only notes what's there
    reads = plex.all_calls
    assert library_watch(store, svc, last) == [] and plex.all_calls == reads  # nothing changed: no full read
    plex.items["2"] = "Film Two"
    plex.changed_at = "200"
    assert library_watch(store, svc, last) == ["2"]
    assert queued == [("2", "new")]
    assert library_watch(store, svc, last) == []  # once only


def test_a_library_that_isnt_chosen_changing_reads_nothing(tmp_path):
    store, svc, plex, queued, library_watch = _plex_setup(tmp_path)
    svc.scan()
    last = {}
    library_watch(store, svc, last)
    reads = plex.all_calls
    library_watch(store, svc, last)  # section 9 changes every time; it isn't one of the chosen libraries
    assert plex.all_calls == reads and not queued


def test_new_titles_are_left_alone_when_the_owner_turned_it_off(tmp_path):
    store, svc, plex, queued, library_watch = _plex_setup(tmp_path)
    svc.scan()
    last = {}
    library_watch(store, svc, last)
    store.update_settings(auto_new_media=False)
    plex.items["2"], plex.changed_at = "Film Two", "200"
    assert library_watch(store, svc, last) == [] and not queued


def test_media_folders_are_not_watched(tmp_path):
    from factrack.web.app import library_watch
    store = Store(tmp_path)
    store.update_settings(setup_complete=True, auto_new_media=True, media_folders=[str(tmp_path)])
    svc = Service(store)
    assert svc.library_print() is None
    assert library_watch(store, svc, {}) == []


def test_jellyfin_counts_are_the_sign_of_change(tmp_path):
    store = Store(tmp_path)
    store.update_settings(setup_complete=True, jellyfin_url="http://jf:8096", jellyfin_token="t", jellyfin_user_id="u")
    counts = {"MovieCount": 3, "EpisodeCount": 10}
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if request.url.path == "/Items/Counts":
            return httpx.Response(200, json=counts)
        return httpx.Response(404)
    svc = Service(store, media_transport=httpx.MockTransport(handler))
    a = svc.library_print()
    counts["MovieCount"] = 4
    assert svc.library_print() != a
    assert "UserId=u" in seen[0]


def test_the_watcher_lives_through_a_media_server_that_is_off(tmp_path, monkeypatch):
    import factrack.web.app as appmod
    store, svc, plex, queued, library_watch = _plex_setup(tmp_path)
    calls = []

    def boom(*a):
        calls.append(1)
        raise httpx.ConnectError("off")
    monkeypatch.setattr(appmod, "library_watch", boom)
    pruned = []
    monkeypatch.setattr(store, "prune_cache", lambda: pruned.append(1))

    class Stop(Exception):
        pass

    def sleep(_):
        if len(calls) >= 3:
            raise Stop
    with pytest.raises(Stop):
        appmod._library_watcher(store, svc, sleep=sleep)
    assert len(calls) == 3 and pruned == [1]


# ---- a note repository that hangs instead of refusing ----

def test_a_repository_that_doesnt_answer_is_asked_once_not_once_per_title(tmp_path):
    store = Store(tmp_path)
    store.update_settings(setup_complete=True)
    asked = []

    def handler(request):
        asked.append(str(request.url))
        raise httpx.ReadTimeout("no answer", request=request)
    svc = Service(store, http_transport=httpx.MockTransport(handler))
    for n in range(50):
        svc.community_bundles(f"movies/tt{n + 1}")
    assert len(asked) <= 2, asked  # GitHub's commit check, then nothing until it has rested
    assert svc.community_down > 0


def test_a_resting_repository_is_asked_again_later_and_at_once_on_a_button(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.update_settings(setup_complete=True)
    down = [True]
    asked = []

    def handler(request):
        asked.append(request.url.path)
        if down[0]:
            raise httpx.ConnectTimeout("no answer", request=request)
        return httpx.Response(404)
    svc = Service(store, http_transport=httpx.MockTransport(handler))
    svc.community_bundles("movies/tt1")
    n = len(asked)
    svc.community_bundles("movies/tt2")
    assert len(asked) == n  # resting
    down[0] = False
    svc.forget_community("movies/tt2")  # Get notes pressed
    svc.community_bundles("movies/tt2")
    assert len(asked) > n
    monkeypatch.setattr(svc, "REPO_REST_S", 0)
    assert not svc._repo_resting(store.settings.community_url)


@pytest.mark.skipif(os.name != "posix", reason="byte file names are a POSIX thing")
def test_a_file_name_that_isnt_utf8_is_left_out_not_fatal_to_every_page(tmp_path):
    from fastapi.testclient import TestClient
    from factrack.web.app import create_app
    media = tmp_path / "media"
    good = media / "Good (2001) {imdb-tt0000001}"
    good.mkdir(parents=True)
    (good / "Good (2001).mkv").write_bytes(b"\0")
    try:
        with open(os.path.join(os.fsencode(media), b"Bad\xffname (2003).mkv"), "wb") as f:
            f.write(b"\0")
    except OSError:
        pytest.skip("this file system refuses such names")
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, media_folders=[str(media)], media_roots=[str(tmp_path)])
    svc = Service(store)
    svc.scan()
    c = TestClient(create_app(store, svc, background=False), client=("192.168.1.20", 50000))
    for path in ("/api/v1/media/files", "/api/ui/items"):
        r = c.get(path)
        assert r.status_code == 200, path
    assert [f["title"] for f in c.get("/api/v1/media/files").json()["files"]] == ["Good (2001)"]


# ---- a display setting changed while a title is being worked on ----

def test_the_title_being_worked_on_is_written_again_after_a_display_change(tmp_path):
    import threading
    store = Store(tmp_path)
    svc = Service(store)
    svc.items = {"1": PlexItem(rating_key="1", title="T", year=2000, kind="movie", files=["/m/T.mkv"], imdb="tt1")}
    started, release, done = threading.Event(), threading.Event(), threading.Event()
    rendered = []

    def process(key, trigger=None, **kw):
        store.set_state(key, status="working")
        started.set()
        release.wait(5)
        store.set_state(key, status="ready")
    svc.process = process
    svc._maybe_fill = lambda key: done.set()
    def rerender(key, item, previous):
        if store.get_state(key).get("status") in ("ready", "empty"):  # as the real one: a working title is skipped
            rendered.append((key, previous.get("notes_level")))
        return 1
    svc._rerender = rerender
    svc.enqueue("1", "manual")
    assert started.wait(5)
    before = vars(store.settings).copy()
    store.update_settings(notes_level="heavy")
    svc.rerender_all(before)  # the title is "working": skipped here...
    rendered_during = list(rendered)
    release.set()
    svc.queue.join()
    assert rendered_during == []
    assert rendered == [("1", "medium")]  # ...and written again by the worker once done (previous: what it was)


# ---- a full disk ----

def _sidecar_setup(tmp_path):
    store = Store(tmp_path / "config")
    store.update_settings(community_enabled=False, sub_combined=False)
    svc = Service(store)
    video = tmp_path / "first.mkv"
    video.touch()
    item = PlexItem("r", "Sample", 2026, "movie", [str(video)], imdb="tt1234567", source="files")
    svc.items["r"] = item
    store.save_track(item.track_key, {
        "format": "factrack-bundle/0.2", "title": "Sample", "ids": {"imdb": "tt1234567"}, "official": ["a"],
        "reference": {"runtime_ms": 7200000},
        "notes": [{"id": "a", "text": "A fact", "lang": "en", "start_ms": 8000, "duration_ms": 5000,
                   "origin": "human", "reviewed": True}]})
    return store, svc, video, store.load_track(item.track_key)


def _full_disk_when(monkeypatch, match):
    import errno
    from pathlib import Path as P
    real_open = P.open

    def open_(self, mode="r", *a, **k):
        f = real_open(self, mode, *a, **k)
        if "x" in mode and match(self):
            real_write = f.write

            def write(text):
                real_write(text[:3])
                raise OSError(errno.ENOSPC, "No space left on device")
            f.write = write
        return f
    monkeypatch.setattr(P, "open", open_)


def test_a_full_media_disk_leaves_no_half_file_that_later_looks_like_someone_elses(tmp_path, monkeypatch):
    store, svc, video, track = _sidecar_setup(tmp_path)
    out = video.with_name("first.zxx.srt")
    _full_disk_when(monkeypatch, lambda p: p.parent == out.parent)
    with pytest.raises(OSError):
        svc.write_sidecar(video, track, [])
    assert [p.name for p in out.parent.iterdir() if p.suffix != ".mkv" and p.is_file()] == []
    monkeypatch.undo()
    svc.write_sidecar(video, track, [])  # space again: written, not refused
    assert "A fact" in out.read_text()


def test_a_full_settings_disk_doesnt_orphan_the_subtitle_file(tmp_path, monkeypatch):
    store, svc, video, track = _sidecar_setup(tmp_path)
    out = video.with_name("first.zxx.srt")
    svc.write_sidecar(video, track, [])  # ours, with its receipt
    store.update_settings(sub_prefix="NEW ")
    receipts = tmp_path / "config" / "sidecars"
    # The receipt can't be rewritten after the file is: the file must still count as ours.
    import factrack.service as service_mod
    real = service_mod.write_replacing
    calls = []

    def flaky(path, text, **how):
        calls.append(path)
        if path.parent == receipts and len(calls) == 3:  # receipt (both) ok, file ok, final receipt fails
            raise OSError(28, "No space left on device")
        return real(path, text, **how)
    monkeypatch.setattr(service_mod, "write_replacing", flaky)
    with pytest.raises(OSError):
        svc.write_sidecar(video, track, [])
    monkeypatch.undo()
    assert "NEW A fact" in out.read_text()
    svc.write_sidecar(video, track, [])  # still ours: not refused


def test_an_empty_leftover_with_no_receipt_is_replaced(tmp_path):
    store, svc, video, track = _sidecar_setup(tmp_path)
    out = video.with_name("first.zxx.srt")
    out.write_text("")  # an older version ran out of space on its first write
    svc.write_sidecar(video, track, [])
    assert "A fact" in out.read_text()


def test_a_full_disk_message_says_what_to_do(tmp_path):
    import errno
    store, svc, video, track = _sidecar_setup(tmp_path)

    def process(key, trigger=None, **kw):
        raise OSError(errno.ENOSPC, "No space left on device", str(video.with_name("first.zxx.srt")))
    svc.process = process
    svc._maybe_fill = lambda key: None
    svc.enqueue("r", "manual")
    svc.queue.join()
    msg = store.get_state("r")["message"]
    assert "disk is full" in msg and str(tmp_path) in msg


def test_a_name_too_long_for_a_subtitle_file_says_what_to_do(tmp_path):
    """A video named with 251 bytes or more has no room for ".zxx.srt" in a 255-byte file name: the title said
    "[Errno 36] File name too long" and a whole path."""
    store, svc, video, track = _sidecar_setup(tmp_path)
    long = video.with_name("L" * 250 + ".mkv")
    long.touch()

    def process(key, trigger=None, **kw):
        svc.write_sidecar(long, track, [])
    svc.process = process
    svc._maybe_fill = lambda key: None
    svc.enqueue("r", "manual")
    svc.queue.join()
    msg = store.get_state("r")["message"]
    assert "too long" in msg and "Shorten the video's name" in msg and str(tmp_path) in msg and "LLLL" not in msg


def test_settings_that_cant_be_saved_arent_half_applied(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from factrack.web.app import create_app
    store = Store(tmp_path)
    c = TestClient(create_app(store, Service(store), background=False))
    monkeypatch.setattr(store, "save_settings", lambda: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    r = c.post("/api/ui/settings", json={"notes_level": "heavy"})
    assert r.status_code == 507 and "disk is full" in r.json()["detail"]
    assert store.settings.notes_level == "medium"


# ---- the media server stops accepting the sign-in ----

def test_a_revoked_plex_sign_in_is_shown_on_the_library_in_words(tmp_path):
    from fastapi.testclient import TestClient
    from factrack.web.app import create_app, library_watch
    store, svc, plex, queued, _ = _plex_setup(tmp_path)
    svc.scan()
    c = TestClient(create_app(store, svc, background=False))
    assert c.get("/api/ui/items").json()["media_errors"] == []
    real = plex.handler
    plex.handler = lambda request: httpx.Response(401)
    svc.plex_transport = httpx.MockTransport(lambda r: plex.handler(r))
    with pytest.raises(httpx.HTTPStatusError):
        library_watch(store, svc, {})
    errs = c.get("/api/ui/items").json()["media_errors"]
    assert len(errs) == 1 and "Sign in to Plex again" in errs[0]
    svc.scan()  # a scan keeps the titles it had and says the same
    assert len(svc.items) == 1 and "Sign in to Plex again" in svc.scan_errors["plex"]
    plex.handler = real
    library_watch(store, svc, {})  # it answers again: the message goes
    assert c.get("/api/ui/items").json()["media_errors"] == []


@pytest.mark.parametrize("raw,want", [("", ""), ("/factrack", "/factrack"), ("factrack/", "/factrack"),
                                      ("/apps/factrack", "/apps/factrack"), ("/fact rack", ""), ('/"><x', "")])
def test_the_base_path_setting_takes_only_a_plain_path(raw, want):
    from factrack.web.app import base_path
    assert base_path(raw) == want


@pytest.mark.parametrize("strips", [False, True])
def test_pages_work_behind_a_proxy_under_a_sub_path(tmp_path, monkeypatch, strips):
    """example.com/factrack: every link, script, redirect, the API docs and the pairing address carry the sub-path,
    whether the proxy passes it on (Traefik, Caddy handle_path off) or strips it (nginx proxy_pass with a slash)."""
    from fastapi.testclient import TestClient
    from factrack.web import app as appmod
    monkeypatch.setenv("FACTRACK_BASE_PATH", "/factrack")
    store = Store(tmp_path / "config")
    c = TestClient(appmod.create_app(store, Service(store), background=False), client=("192.168.1.20", 50000))
    p = "" if strips else "/factrack"
    r = c.get(p + "/", follow_redirects=False)  # setup isn't finished yet
    assert r.status_code in (302, 303, 307) and r.headers["location"] == "/factrack/setup"
    store.update_settings(setup_complete=True, community_enabled=False)
    html = c.get(p + "/settings").text
    assert 'window.BASE = "/factrack"' in html and 'src="/factrack/static/app.js' in html
    assert 'href="/' not in html.replace('href="/factrack/', "")  # no link escapes the sub-path
    assert c.get(p + "/static/app.js").status_code == 200
    assert c.get(p + "/api/ui/settings").status_code == 200
    assert "/factrack/openapi.json" in c.get(p + "/api/docs").text and c.get(p + "/openapi.json").status_code == 200
    inv = c.post(p + "/api/ui/devices/invite", json={}, headers={"Host": "192.168.1.10:8642"}).json()
    assert inv["server"] == "http://192.168.1.10:8642/factrack"
    store.update_settings(ui_password_hash=__import__("factrack.web.auth", fromlist=["x"]).hash_password("pw12345678"))
    r = c.get(p + "/settings", follow_redirects=False)
    assert r.headers["location"] == "/factrack/login?next=/settings"
    signed = c.post(p + "/api/ui/login", json={"password": "pw12345678"}, headers={"Origin": "http://testserver"})
    assert signed.status_code == 200 and "Path=/factrack" in signed.headers["set-cookie"]


def test_no_base_path_leaves_every_address_as_it_was(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from factrack.web import app as appmod
    monkeypatch.delenv("FACTRACK_BASE_PATH", raising=False)
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, community_enabled=False)
    c = TestClient(appmod.create_app(store, Service(store), background=False), client=("192.168.1.20", 50000))
    html = c.get("/settings").text
    assert 'window.BASE = ""' in html and 'src="/static/app.js' in html and 'href="/settings"' in html


def test_a_plex_tv_blip_while_waiting_for_sign_in_keeps_waiting(tmp_path):
    """The page asks every 2 s while the person signs in on plex.tv. One failed ask used to end the sign-in with
    "Internal Server Error"; now it keeps waiting, and only a code plex.tv forgot ends it, saying so."""
    from fastapi.testclient import TestClient
    from factrack.web import app as appmod
    answers = iter([httpx.ConnectError("down"), httpx.Response(503), httpx.Response(200, json={"authToken": None}),
                    httpx.Response(404)])

    def handler(request):
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return a
    store = Store(tmp_path / "config")
    svc = Service(store, plex_transport=httpx.MockTransport(handler))
    c = TestClient(appmod.create_app(store, svc, background=False), client=("192.168.1.20", 50000))
    assert [c.get("/api/ui/plex/pin/7").json() for _ in range(3)] == [{"done": False}] * 3
    gone = c.get("/api/ui/plex/pin/7")
    assert gone.status_code == 410 and "ran out" in gone.json()["detail"]


def test_an_odd_answer_from_plex_tv_when_starting_sign_in_says_so(tmp_path):
    from fastapi.testclient import TestClient
    from factrack.web import app as appmod
    store = Store(tmp_path / "config")
    svc = Service(store, plex_transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"oops": 1})))
    c = TestClient(appmod.create_app(store, svc, background=False), client=("192.168.1.20", 50000))
    r = c.post("/api/ui/plex/pin", headers={"Origin": "http://testserver"})
    assert r.status_code == 502 and "plex.tv" in r.json()["detail"]


@pytest.mark.parametrize("bad", [[1], [{"time": "x"}], [{}], [{"time": 1e30}], [{"time": True, "calls": "3"}]])
def test_a_hand_edited_usage_row_doesnt_stop_the_ai(tmp_path, bad):
    """The daily and monthly limits read usage.json before every AI run; one odd row used to crash each of them."""
    store = Store(tmp_path / "config")
    (tmp_path / "config" / "usage.json").write_text(json.dumps(bad + [{"time": time.time(), "calls": 2}]))
    u = store.usage()
    assert u["today"]["titles"] == 1 and u["today"]["calls"] == 2


def test_a_slow_scan_cant_put_back_libraries_a_newer_scan_dropped(tmp_path):
    """The 10-minute watch was reading Plex when you unticked a library; that scan finishing last used to bring the
    library back until the next one. Scans now take turns."""
    import threading
    started, release = threading.Event(), threading.Event()

    def handler(request):
        if request.url.path == "/library/sections":
            return httpx.Response(200, json={"MediaContainer": {"Directory": [
                {"key": k, "title": "Lib " + k, "type": "movie", "Location": []} for k in ("1", "2")]}})
        rows = []
        if request.url.path.startswith("/library/sections/1/all"):
            rows = [{"ratingKey": "11", "title": "A", "type": "movie", "year": 2000,
                     "Guid": [{"id": "imdb://tt0000001"}], "Media": []}]
            if not started.is_set():
                started.set(); release.wait(5)
        return httpx.Response(200, json={"MediaContainer": {"size": len(rows), "totalSize": len(rows), "Metadata": rows}})
    store = Store(tmp_path / "config")
    store.update_settings(plex_url="http://tower:32400", plex_token="t", libraries=["1", "2"], setup_complete=True)
    svc = Service(store, plex_transport=httpx.MockTransport(handler))
    slow = threading.Thread(target=svc.scan); slow.start()
    assert started.wait(5)
    store.update_settings(libraries=["2"])
    fast = threading.Thread(target=svc.scan); fast.start()
    time.sleep(0.2); release.set(); slow.join(5); fast.join(5)
    assert "11" not in svc.items


def test_head_answers_like_get_without_a_body(tmp_path):
    """Uptime monitors and some proxies check a server with HEAD /healthz; it used to be refused (405)."""
    from fastapi.testclient import TestClient
    from factrack.web import app as appmod
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, community_enabled=False)
    c = TestClient(appmod.create_app(store, Service(store), background=False), client=("192.168.1.20", 50000))
    for p in ("/healthz", "/", "/.well-known/factrack", "/static/app.js"):
        h, g = c.head(p), c.get(p)
        assert h.status_code == g.status_code == 200 and h.content == b"", p
        assert h.headers.get("content-type") == g.headers.get("content-type"), p
    assert c.head("/nothing-here").status_code == 404
