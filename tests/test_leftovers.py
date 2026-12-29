"""What a title shows in the player always matches what the server says about it: no fact files left beside videos
that are gone, under a code no longer used, or for a title that has no facts to show; and a change that was cut
short (a restart, a community that didn't answer) is finished later."""

import dataclasses
import errno
import json
import shutil
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from factrack import media
from factrack import service as service_module
from factrack.config import Store
from factrack.service import Service
from factrack.web import app as appmod


def _note(i, text="A fact."):
    return {"id": i, "start_ms": 1000, "duration_ms": 5000,
            "anchor": {"text": "Hello there."}, "lang": "en", "text": text,
            "sources": [{"name": "x", "url": "https://example.org", "quote": "a quote that is long enough to count"}],
            "origin": "human", "reviewed": True}


class Repo:
    def __init__(self):
        self.down = False
        self.bundles = {f"movies/tt000000{n}": {"format": "factrack-bundle/0.2", "title": f"Film {n}", "ids": {"imdb": f"tt000000{n}"}, "license": "CC-BY-SA-4.0",
                                          "reference": {"runtime_ms": 100_000}, "official": ["a"],
                                          "notes": [_note("a", f"A fact about film {n}.")]} for n in (1, 2)}

    def handler(self, request):
        if self.down:
            raise httpx.ConnectTimeout("no answer")
        path = request.url.path
        if request.url.host == "api.github.com":
            return httpx.Response(200, text="a" * 40)
        if path.endswith("/index.json"):
            return httpx.Response(200, json={"format": "factrack-index/0.2", "titles": [
                {"path": p, "notes": len(b["notes"]), "official": len(b["official"])} for p, b in self.bundles.items()]})
        for key, b in self.bundles.items():
            if path.endswith(f"/{key}/bundle.json"):
                return httpx.Response(200, json=b)
        return httpx.Response(404)


class Home:
    """A media folder with two films, each with English subtitles, and a server set up on it."""

    def __init__(self, tmp_path):
        self.root = tmp_path
        self.media = tmp_path / "media"
        for n in (1, 2):
            folder = self.media / f"Film {n} (2001) {{imdb-tt000000{n}}}"
            folder.mkdir(parents=True)
            (folder / f"Film {n}.mkv").write_bytes(b"video")
            (folder / f"Film {n}.en.srt").write_text("1\n00:00:01,000 --> 00:00:03,000\nHello there.\n\n"
                                                     "2\n00:01:00,000 --> 00:01:02,000\nGoodbye.\n", encoding="utf-8")
        self.repo = Repo()
        self.boot()
        self.store.update_settings(media_roots=[str(self.media)])
        assert self.c.post("/api/ui/folders", json={"folders": [str(self.media)]}).status_code == 200
        assert self.c.post("/api/ui/setup/finish?add_facts=true").status_code == 200
        self.idle()

    def boot(self):
        self.store = Store(self.root / "config")
        self.store.STATE_WRITE_S = 0
        self.svc = Service(self.store, http_transport=httpx.MockTransport(self.repo.handler))
        self.c = TestClient(appmod.create_app(self.store, self.svc, background=False), client=("192.168.1.50", 5000))

    def restart(self):
        self.idle()
        self.store.flush_state()
        self.boot()

    def idle(self):
        svc = self.svc
        for _ in range(3):
            end = time.time() + 30
            while (svc._triggers or svc.current or not svc.queue.empty() or svc._rendering) and time.time() < end:
                time.sleep(0.02)
            for name in ("_upgrade_thread", "_display_thread"):
                thread = getattr(svc, name, None)
                if thread is not None:
                    thread.join(30)
            time.sleep(0.1)

    def day(self):
        """What the server does by itself: look at the folders, then the scheduled check."""
        self.svc.scan()
        self.idle()
        appmod.run_scheduled(self.store, self.svc)
        self.idle()

    def set(self, **changes):
        assert self.c.post("/api/ui/settings", json=changes).status_code == 200
        time.sleep(0.2)
        self.idle()

    def film(self, n):
        return next(self.media.glob(f"Film {n} *")) / f"Film {n}.mkv"

    def state(self, n):
        return next(i["state"] for i in self.c.get("/api/ui/items").json()["items"] if i["title"].startswith(f"Film {n}"))

    def srt(self):
        return sorted(p.name for p in self.media.rglob("*.srt") if ".en." not in p.name)


@pytest.fixture
def home(tmp_path):
    return Home(tmp_path)


def test_setup_writes_both_tracks(home):
    assert home.srt() == ["Film 1.mis.srt", "Film 1.zxx.srt", "Film 2.mis.srt", "Film 2.zxx.srt"]
    assert home.state(1)["status"] == "ready"


# ---- videos that are gone ----
def test_files_beside_a_renamed_video_go_and_the_new_name_gets_its_own(home):
    video = home.film(1)
    video.rename(video.with_name("Film 1 1080p.mkv"))
    (video.parent / "Film 1.en.srt").rename(video.parent / "Film 1 1080p.en.srt")
    home.day()
    assert home.srt() == ["Film 1 1080p.mis.srt", "Film 1 1080p.zxx.srt", "Film 2.mis.srt", "Film 2.zxx.srt"]


def test_a_file_something_deleted_comes_back_once(home):
    """A cleanup tool, or a backup restored without them: the title went on saying "Showing 2 facts" with no file there.
    Whoever deletes it again means it."""
    folder = home.film(1).parent
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
    for name in ("Film 1.zxx.srt", "Film 1.mis.srt"):
        home.store.set_state(key, put_back=None)
        (folder / name).unlink()
        home.day()
        assert home.srt() == ["Film 1.mis.srt", "Film 1.zxx.srt", "Film 2.mis.srt", "Film 2.zxx.srt"]
        (folder / name).unlink()
        home.day()
        assert name not in home.srt()
        home.svc.send(key)  # asked for by hand
        assert name in home.srt()
    home.set(sub_combined=False)  # a track switched off isn't one that was deleted
    home.idle()
    assert home.srt() == ["Film 1.zxx.srt", "Film 2.zxx.srt"]
    home.store.set_state(key, put_back=None)
    assert appmod.run_scheduled(home.store, home.svc) == []


def test_a_file_edited_by_hand_stays_one_when_its_folder_is_renamed(home):
    """It read "isn't a Factrack file we can verify. Choose unused subtitle codes", an error, for the owner's own edit."""
    folder = home.film(1).parent
    mine = folder / "Film 1.zxx.srt"
    mine.write_text(mine.read_text(encoding="utf-8-sig") + "\n9\n00:01:30,000 --> 00:01:35,000\nMy words.\n", encoding="utf-8")
    new = folder.with_name("Film 1 (2001) Remastered {imdb-tt0000001}")
    folder.rename(new)
    home.day()
    home.day()
    assert "My words." in (new / "Film 1.zxx.srt").read_text(encoding="utf-8")
    assert home.state(1)["status"] == "ready" and "edited by hand" in home.state(1)["message"]


def _upgrade(home, n, name):
    video = home.film(n)
    video.rename(video.with_name(f"{name}.mkv"))
    (video.parent / f"Film {n}.en.srt").rename(video.parent / f"{name}.en.srt")


def test_a_video_replaced_under_a_new_name_keeps_its_facts_without_the_scheduled_check(home):
    """Radarr upgrades a film to a new file name. In media folders that made it a title never seen: no facts until
    the next scheduled check, and none at all with that check switched off."""
    home.set(nightly_scan=False, community_updates=False)
    for step in range(1, 4):
        for n in (1, 2):
            video = next(home.film(n).parent.glob("*.mkv"))
            video.rename(video.with_name(f"Film {n} v{step}.mkv"))
            sub = next(video.parent.glob("*.en.srt"))
            sub.rename(sub.with_name(f"Film {n} v{step}.en.srt"))
        home.svc.scan()
        home.idle()
        assert home.srt() == [f"Film {n} v{step}.{code}.srt" for n in (1, 2) for code in ("mis", "zxx")]
        assert home.state(1)["status"] == home.state(2)["status"] == "ready"
    assert len(home.store.state) == 2  # and the names it had before are not kept for ever


def test_a_renamed_folder_keeps_its_facts_too(home):
    home.set(nightly_scan=False, community_updates=False)
    folder = home.film(1).parent
    folder.rename(folder.with_name("Film 1 [Remastered] {imdb-tt0000001}"))
    home.svc.scan()
    home.idle()
    assert home.state(1)["status"] == "ready" and len(home.store.state) == 2
    assert home.srt() == ["Film 1.mis.srt", "Film 1.zxx.srt", "Film 2.mis.srt", "Film 2.zxx.srt"]


def test_files_that_moved_with_their_folder_are_not_copied_into_the_settings_folder(home, monkeypatch):
    """A changed setting that reached a renamed title first kept a copy of both its files for good: hundreds of MB for
    a large library whose folder got another name."""
    folder = home.film(1).parent
    folder.rename(folder.with_name("Film 1 [Remastered] {imdb-tt0000001}"))
    monkeypatch.setattr(home.svc, "enqueue", lambda *a, **k: False)
    home.svc.scan()
    home.set(sub_prefix="* ")
    assert "* " in next(home.media.rglob("Film 1.zxx.srt")).read_text(encoding="utf-8-sig")
    assert home.srt() == ["Film 1.mis.srt", "Film 1.zxx.srt", "Film 2.mis.srt", "Film 2.zxx.srt"]
    assert not list((home.root / "config" / "sidecars").glob("*.legacy"))


def test_a_new_copy_elsewhere_is_not_taken_for_a_deleted_one(home):
    """Only the same folder or the same file name says it is the same title's file."""
    home.set(nightly_scan=False, community_updates=False)
    old = home.film(1)
    other = home.media / "Other {imdb-tt0000001}"
    other.mkdir()
    (other / "Different.mkv").write_bytes(b"video")
    for f in list(old.parent.iterdir()):
        if f.suffix == ".mkv" or f.name.endswith(".en.srt"):
            f.unlink()
    home.svc.scan()
    home.idle()
    assert home.srt() == ["Film 2.mis.srt", "Film 2.zxx.srt"]
    states = [i["state"].get("status") for i in home.c.get("/api/ui/items").json()["items"]]
    assert sorted(states, key=str) in ([None, "ready"], ["new", "ready"])


def test_files_beside_a_deleted_video_go(home):
    home.film(1).unlink()
    home.day()
    assert home.srt() == ["Film 2.mis.srt", "Film 2.zxx.srt"]


def test_someone_elses_file_beside_a_deleted_video_stays(home):
    video = home.film(1)
    theirs = video.with_name("Film 1.zxx.srt")
    theirs.write_text("1\n00:00:01,000 --> 00:00:02,000\nMine.\n", encoding="utf-8")
    video.unlink()
    home.day()
    assert theirs.read_text(encoding="utf-8").endswith("Mine.\n")
    assert "Film 1.mis.srt" not in home.srt()


def test_a_folder_that_is_not_there_is_left_alone(home):
    kept = {p: p.read_bytes() for p in home.media.rglob("*.zxx.srt")}
    hidden = home.root / "unmounted"
    home.media.rename(hidden)
    home.svc.scan()
    home.idle()
    hidden.rename(home.media)
    assert {p: p.read_bytes() for p in home.media.rglob("*.zxx.srt")} == kept


# ---- a title with no facts left ----
def test_switching_the_community_off_takes_its_facts_away_at_once_and_on_brings_them_back(home):
    home.set(community_enabled=False)
    assert home.srt() == []
    st = home.state(1)
    assert st["status"] == "missing" and not st.get("notes") and "still show" not in st["message"]
    home.set(community_enabled=True)
    assert home.state(1)["status"] == "ready"
    assert home.srt() == ["Film 1.mis.srt", "Film 1.zxx.srt", "Film 2.mis.srt", "Film 2.zxx.srt"]


def test_this_server_only_takes_community_facts_away(home):
    home.set(notes_source="server")
    assert home.srt() == [] and home.state(2)["status"] == "missing"


def test_facts_written_here_come_back_when_they_count_again(home):
    """Community facts only, and back: a title with facts of its own that the community doesn't have stayed at "No
    facts to show yet", without its files, until someone pressed Get facts."""
    note = dict(home.repo.bundles["movies/tt0000001"]["notes"][0], id="mine", origin="human")
    home.store.save_track("movies/tt0000001", dict(home.repo.bundles["movies/tt0000001"], notes=[note], official=["mine"]))
    home.set(community_enabled=False)
    assert home.state(1)["status"] == "ready" and home.state(2)["status"] == "missing"
    home.set(notes_source="community")
    assert home.srt() == [] and home.state(1)["status"] == "missing"
    home.set(notes_source="both")
    assert home.srt() == ["Film 1.mis.srt", "Film 1.zxx.srt"] and home.state(1)["status"] == "ready"


def test_a_withdrawn_title_loses_its_files_but_an_outage_changes_nothing(home):
    home.repo.down = True
    home.svc.forget_community(None)
    home.day()
    assert len(home.srt()) == 4 and home.state(1)["status"] == "ready"
    home.repo.down = False
    del home.repo.bundles["movies/tt0000001"]
    home.svc.forget_community(None)
    home.svc._repo_down_until.clear()
    for _ in range(2):
        home.day()
    assert home.srt() == ["Film 2.mis.srt", "Film 2.zxx.srt"]
    assert home.state(1)["status"] == "missing"


def test_a_file_changed_by_hand_is_kept_when_facts_are_withdrawn(home):
    mine = home.film(1).with_name("Film 1.zxx.srt")
    mine.write_text("1\n00:00:01,000 --> 00:00:02,000\nMy own words.\n", encoding="utf-8")
    home.set(community_enabled=False)
    assert mine.exists() and "may still show" in home.state(1)["message"]


# ---- display changes ----
def test_a_code_change_saved_before_the_library_is_read_is_finished_after(home):
    home.restart()  # nothing scanned yet
    home.set(sub_lang="qaa", sub_combined_lang="qab")
    assert (home.store.root / "display-change.pending").exists()
    home.day()
    assert home.srt() == ["Film 1.qaa.srt", "Film 1.qab.srt", "Film 2.qaa.srt", "Film 2.qab.srt"]
    assert not (home.store.root / "display-change.pending").exists()


def test_a_display_change_cut_short_by_a_restart_is_finished_after(home):
    home.svc.rerender_all = lambda *a, **k: (_ for _ in ()).throw(SystemExit)  # the container stops mid-way
    with pytest.raises(SystemExit):
        home.svc.settings_changed({k: getattr(home.store.settings, k) for k in appmod.RENDER_KEYS}
                                  | {"sub_prefix": "old "})
    home.restart()
    home.store.update_settings(sub_prefix="* ")
    home.day()
    assert all("* A fact" in p.read_text(encoding="utf-8") for p in home.media.rglob("*.zxx.srt"))
    assert not (home.store.root / "display-change.pending").exists()


def test_a_display_change_waits_for_a_community_that_did_not_answer(home):
    home.repo.down = True
    home.svc.forget_community(None)
    home.set(sub_prefix="* ")
    assert not any("* A fact" in p.read_text(encoding="utf-8") for p in home.media.rglob("*.zxx.srt"))
    home.repo.down = False
    home.svc._repo_down_until.clear()  # (a repository that failed is left alone for a minute)
    home.day()
    assert all("* A fact" in p.read_text(encoding="utf-8") for p in home.media.rglob("*.zxx.srt"))


def test_a_title_without_subtitles_does_not_keep_files_under_an_old_code(home):
    home.film(1).with_name("Film 1.en.srt").unlink()
    facts = home.film(1).with_name("Film 1.zxx.srt").read_text(encoding="utf-8")
    home.day()
    st = home.state(1)
    assert st["status"] == "no-subs" and "still show in your player" in st["message"]
    assert "Film 1.zxx.srt" in home.srt()  # still timed right for this video
    home.set(sub_lang="qaa", sub_combined_lang="qab")
    assert home.srt() == ["Film 1.qaa.srt", "Film 1.qab.srt", "Film 2.qaa.srt", "Film 2.qab.srt"]
    assert home.film(1).with_name("Film 1.qaa.srt").read_text(encoding="utf-8") == facts  # moved, not written again
    assert home.store.settings.sub_codes_past == ["zxx", "mis"]
    home.set(sub_combined=False)
    assert home.srt() == ["Film 1.qaa.srt", "Film 2.qaa.srt"]
    home.svc.drop_sidecars(next(i for i in home.svc.items.values() if i.title.startswith("Film 1")))  # still ours
    assert home.srt() == ["Film 2.qaa.srt"]


def test_earlier_codes_are_the_servers_to_keep(home):
    home.set(sub_lang="qaa")
    home.set(sub_codes_past=[])
    assert home.store.settings.sub_codes_past == ["zxx"]


# ---- facts saved here ----
def _edit(home, n):
    key = next(i["rating_key"] for i in home.c.get("/api/ui/items").json()["items"] if i["title"].startswith(f"Film {n}"))
    detail = home.c.get(f"/api/ui/items/{key}").json()
    track = detail["track"]
    track["notes"][0]["text"] = "My own fact."
    for source in track["notes"][0]["sources"]:
        source["quote"] = source.get("quote") or "a quote that is long enough to count"
    assert home.c.put(f"/api/ui/items/{key}/track?rev={detail.get('track_rev', '')}", json=track).status_code == 200
    home.idle()


def test_a_renamed_video_with_facts_saved_here_gets_its_files_with_the_community_off(home):
    _edit(home, 1)
    home.set(community_enabled=False)
    video = home.film(1)
    video.rename(video.with_name("Film 1 1080p.mkv"))
    (video.parent / "Film 1.en.srt").rename(video.parent / "Film 1 1080p.en.srt")
    home.svc.scan()
    home.idle()
    assert home.srt() == ["Film 1 1080p.mis.srt", "Film 1 1080p.zxx.srt"]
    assert "My own fact." in (video.parent / "Film 1 1080p.zxx.srt").read_text(encoding="utf-8")


def test_the_count_is_the_copy_with_subtitles_not_a_copy_without(home):
    more = dict(_note("b", "Another fact."), start_ms=60_000, anchor={"text": "Goodbye."})
    bundle = home.repo.bundles["movies/tt0000001"]
    bundle.update(notes=bundle["notes"] + [more], official=["a", "b"])
    home.svc.forget_community(None)
    home.set(notes_level="maximalist")
    home.day()
    _edit(home, 1)
    video = home.film(1)
    (video.parent / "Film 1 - 4K.mkv").write_bytes(b"video")  # sorts first, has no subtitles
    home.day()
    st = home.state(1)
    shown = (video.parent / "Film 1.zxx.srt").read_text(encoding="utf-8").count("-->")
    assert st["status"] == "ready" and st["notes"] == shown == 2


def test_a_copy_without_subtitles_of_an_edited_title_gets_every_fact(home, monkeypatch):
    monkeypatch.setattr(service_module, "video_duration_ms", lambda video: 100_000)
    more = dict(_note("b", "Another fact."), start_ms=60_000, anchor={"text": "Goodbye."})
    bundle = home.repo.bundles["movies/tt0000001"]
    bundle.update(notes=bundle["notes"] + [more], official=["a", "b"])
    home.svc.forget_community(None)
    home.set(notes_level="maximalist")
    home.day()
    _edit(home, 1)
    video = home.film(1)
    (video.parent / "Film 1 - 4K.mkv").write_bytes(b"video")
    home.day()
    copy = (video.parent / "Film 1 - 4K.zxx.srt").read_text(encoding="utf-8")
    assert "My own fact." in copy and "Another fact." in copy  # it showed the edited fact alone
    assert "00:01:00,000 -->" in copy


# ---- the update's one-time rewrite ----
def test_titles_the_update_could_not_reach_are_written_again_later(home):
    before = home.film(1).with_name("Film 1.zxx.srt").read_text(encoding="utf-8")
    (home.store.root / "subtitle-format").write_text("an earlier version\n")
    home.restart()
    home.store.update_settings(sub_prefix="* ")  # stands in for a version that writes files differently
    home.repo.down = True
    home.svc.scan()
    home.idle()
    assert home.film(1).with_name("Film 1.zxx.srt").read_text(encoding="utf-8") == before
    waiting = json.loads((home.store.root / "subtitle-format.pending").read_text())
    assert len(waiting) == 2
    home.repo.down = False
    home.restart()
    home.svc.scan()
    home.idle()
    assert "* A fact" in home.film(1).with_name("Film 1.zxx.srt").read_text(encoding="utf-8")
    assert not (home.store.root / "subtitle-format.pending").exists()


# ---- smaller things ----
def test_a_damaged_file_is_kept_once_however_often_it_is_read(tmp_path):
    store = Store(tmp_path)
    (tmp_path / "usage.json").write_text("{ not json")
    for _ in range(3):
        store.usage()
        time.sleep(1.05)  # (copies were named by the second)
    assert len(list(tmp_path.glob("usage.json.broken-*"))) == 1


def test_titles_outside_the_library_do_not_pile_up_in_memory(home):
    home.svc.OTHER_TITLES_KEPT = 20
    for n in range(100, 180):
        home.c.get(f"/api/v1/tracks/movies/tt0{n}0000/bundle")
    assert len(home.svc._community) <= 20 + 2 and len(home.svc._bundles) <= 20 + 2
    assert home.c.get("/api/v1/tracks/movies/tt0000001/bundle").status_code == 200


def test_a_read_only_media_folder_is_named_after_a_display_change(home):
    def refuse(*a, **k):
        raise OSError(errno.EROFS, "Read-only file system")
    home.svc.write_sidecars = refuse
    home.set(sub_prefix="* ")
    message = home.state(1)["message"]
    assert home.state(1)["status"] == "error" and "read-only" in message.lower()


@pytest.mark.parametrize("port,ok", [("", True), ("  ", True), ("8700", True), ("abc", False), ("0", False), ("70000", False)])
def test_the_port_setting(monkeypatch, capsys, tmp_path, port, ok):
    import uvicorn
    monkeypatch.setenv("FACTRACK_PORT", port)
    monkeypatch.setenv("FACTRACK_CONFIG", str(tmp_path))
    ran = {}
    monkeypatch.setattr(uvicorn, "Config", lambda app, **kw: ran.update(kw))
    monkeypatch.setattr(uvicorn, "Server", lambda config: type("S", (), {"run": lambda self: None, "started": True})())
    monkeypatch.setattr(appmod, "create_app", lambda *a, **k: object())
    if ok:
        appmod.main()
        assert ran["port"] == int(port.strip() or 8642)
    else:
        with pytest.raises(SystemExit) as stop:
            appmod.main()
        assert stop.value.code == 78 and "FACTRACK_PORT" in capsys.readouterr().err


# ---- the same, with Plex naming the titles ----
class PlexHome(Home):
    """The same two films, listed by a Plex server that this server reads the folders of."""

    def __init__(self, tmp_path):
        self.listed = {}
        self.root = tmp_path
        self.media = tmp_path / "media"
        for n in (1, 2):
            folder = self.media / f"Film {n} (2001)"
            folder.mkdir(parents=True)
            (folder / f"Film {n}.mkv").write_bytes(b"video")
            (folder / f"Film {n}.en.srt").write_text("1\n00:00:01,000 --> 00:00:03,000\nHello there.\n\n"
                                                     "2\n00:01:00,000 --> 00:01:02,000\nGoodbye.\n", encoding="utf-8")
            self.listed[str(100 + n)] = {"n": n, "imdb": f"tt000000{n}", "file": f"/movies/Film {n} (2001)/Film {n}.mkv"}
        self.repo = Repo()
        self.boot()
        self.store.update_settings(setup_complete=True, plex_url="http://192.168.1.10:32400", plex_token="t",
                                   libraries=["1"], path_mappings={"/movies": str(self.media)},
                                   media_roots=[str(self.media)])
        self.svc.scan()
        assert self.c.post("/api/ui/run-missing").status_code == 200
        self.idle()

    def plex(self, request):
        path = request.url.path
        if path == "/library/sections":
            return httpx.Response(200, json={"MediaContainer": {"Directory": [
                {"key": "1", "title": "Movies", "type": "movie", "Location": [{"path": "/movies"}]}]}})
        if path == "/library/sections/1/all":
            return httpx.Response(200, json={"MediaContainer": {"Metadata": [
                {"ratingKey": key, "title": f"Film {m['n']}", "year": 2001, "Guid": [{"id": f"imdb://{m['imdb']}"}],
                 "Media": [{"Part": [{"file": m["file"]}]}]} for key, m in self.listed.items()]}})
        if path == "/":
            return httpx.Response(200, json={"MediaContainer": {"friendlyName": "Tower", "machineIdentifier": "m"}})
        if path.endswith("/refresh") and getattr(self, "refresh_fails", False):
            return httpx.Response(500)
        return httpx.Response(200 if path.endswith("/refresh") else 404, json={"MediaContainer": {}})

    def boot(self):
        self.store = Store(self.root / "config")
        self.store.STATE_WRITE_S = 0
        self.svc = Service(self.store, http_transport=httpx.MockTransport(self.repo.handler),
                           plex_transport=httpx.MockTransport(self.plex))
        self.c = TestClient(appmod.create_app(self.store, self.svc, background=False), client=("192.168.1.50", 5000))

    def text(self, n):
        return next(self.media.glob(f"Film {n} *")).joinpath(f"Film {n}.zxx.srt").read_text(encoding="utf-8")


@pytest.fixture
def plex_home(tmp_path):
    return PlexHome(tmp_path)


def test_plex_titles_get_their_files(plex_home):
    assert "film 1" in plex_home.text(1) and "film 2" in plex_home.text(2)


def test_a_title_added_to_plex_again_is_still_known_so_a_fix_match_replaces_its_facts(plex_home):
    home = plex_home
    folder = home.media / "Film 1 (2001)"
    (folder / "Film 1.en.srt").rename(folder / "Film 1.en.bak")  # it has lost its subtitles since
    home.listed["201"] = home.listed.pop("101")  # removed from Plex and added again: a new id
    home.day()
    assert home.store.get_state("201")["status"] == "no-subs" and not home.store.get_state("101")
    assert "film 1" in home.text(1)
    home.listed["201"]["imdb"] = "tt0000002"  # Fix Match: it was the other film all along
    home.day()
    assert "Film 1.zxx.srt" not in home.srt()  # not the first film's facts on what is now the second film


def test_a_replaced_file_under_an_earlier_code_leaves_nothing_behind(plex_home):
    home = plex_home
    folder = home.media / "Film 1 (2001)"
    home.svc.scan = lambda: 0  # the code changes while the library can't be read
    home.store.update_settings(sub_lang="qaa", sub_combined_lang="qab")
    del home.svc.scan
    (folder / "Film 1.mkv").rename(folder / "Film 1 WEBDL.mkv")
    (folder / "Film 1.en.srt").rename(folder / "Film 1 WEBDL.en.srt")
    home.listed["101"]["file"] = "/movies/Film 1 (2001)/Film 1 WEBDL.mkv"
    home.day()
    assert sorted(p.name for p in folder.glob("*.srt")) == ["Film 1 WEBDL.en.srt", "Film 1 WEBDL.qaa.srt",
                                                              "Film 1 WEBDL.qab.srt"]


def test_a_folder_renamed_with_another_video_in_it_leaves_nothing_behind(plex_home):
    """Radarr did both between two looks at the library, and the media app gave the title a new id."""
    home = plex_home
    folder = home.media / "Film 1 (2001)"
    new = folder.with_name("Film 1 (2001) Remastered")
    folder.rename(new)
    (new / "Film 1.mkv").rename(new / "Film 1 WEBDL.mkv")
    (new / "Film 1.en.srt").rename(new / "Film 1 WEBDL.en.srt")
    home.listed["201"] = dict(home.listed.pop("101"), file="/movies/Film 1 (2001) Remastered/Film 1 WEBDL.mkv")
    home.day()
    assert sorted(p.name for p in new.glob("*.srt")) == ["Film 1 WEBDL.en.srt", "Film 1 WEBDL.mis.srt",
                                                           "Film 1 WEBDL.zxx.srt"]


def test_a_folder_renamed_twice_does_not_make_its_files_look_edited_by_hand(plex_home):
    """The record of what was first written there went along to the third folder, beside a file written since: the
    title said its facts were edited by hand, and never got new ones."""
    home = plex_home
    folder, name = home.media / "Film 1 (2001)", "Film 1 (2001)"
    for turn, key in enumerate(("201", "301", "401")):
        name += " x"
        folder = folder.rename(home.media / name)
        home.listed[key] = dict(home.listed.pop(("101", "201", "301")[turn]), file=f"/movies/{name}/Film 1.mkv")
        home.day()
        home.set(sub_prefix=f"{turn} ")  # written again, other words
        home.day()
        assert "edited by hand" not in home.store.get_state(key)["message"], turn
        assert f"{turn} A fact" in (folder / "Film 1.zxx.srt").read_text(encoding="utf-8")


def test_a_fix_match_and_a_replaced_file_together_leave_nothing_behind(plex_home):
    home = plex_home
    folder = home.media / "Film 1 (2001)"
    (folder / "Film 1.mkv").rename(folder / "Film 1 WEBDL.mkv")
    (folder / "Film 1.en.srt").rename(folder / "Film 1 WEBDL.en.srt")
    home.listed["101"].update(file="/movies/Film 1 (2001)/Film 1 WEBDL.mkv", imdb="tt0000002")
    home.day()
    assert sorted(p.name for p in folder.glob("*.srt")) == ["Film 1 WEBDL.en.srt", "Film 1 WEBDL.mis.srt",
                                                              "Film 1 WEBDL.zxx.srt"]
    assert "film 2" in (folder / "Film 1 WEBDL.zxx.srt").read_text(encoding="utf-8")


def test_uvicorns_lines_reach_the_log_file(tmp_path):
    import logging

    from factrack import logs
    store = Store(tmp_path)
    logs.setup(store)
    server = logging.getLogger("fake-uvicorn")  # as uvicorn leaves its logger once configured: its own handler only
    server.handlers[:] = [logging.NullHandler()]
    server.setLevel(logging.INFO)
    assert logs.keep_uvicorn("fake-uvicorn") and not logs.keep_uvicorn("fake-uvicorn")
    logging.getLogger("fake-uvicorn.error").error("Exception in ASGI application")
    text = (tmp_path / "logs" / "factrack.log").read_text(encoding="utf-8")
    assert text.count("Exception in ASGI application") == 1


def test_a_body_that_is_not_text_is_a_bad_request(tmp_path):
    c = TestClient(appmod.create_app(Store(tmp_path), background=False), client=("192.168.1.50", 5000),
                   raise_server_exceptions=False)
    for path in ("/api/ui/login", "/api/ui/settings", "/api/ui/folders"):
        r = c.post(path, content=b"\xff\xfe")
        assert r.status_code == 422 and "UTF-8" in r.json()["detail"], path


def test_a_paired_device_that_cannot_be_read_does_not_break_the_rest(tmp_path):
    """devices.json edited by hand or cut short: one entry that wasn't whole failed Settings' list of devices."""
    import json as _json
    from factrack.nowplaying import Devices
    devices = Devices(tmp_path)
    devices.decide(devices.start("Phone")["request"], True)
    data = _json.loads(devices.path.read_text(encoding="utf-8"))
    data["devices"] += [{"token_sha256": 5}, {"token_sha256": "ab"},
                        {"token_sha256": "cd", "id": 1, "name": None, "created": "x", "hooks": "no"}]
    devices.path.write_text(_json.dumps(data), encoding="utf-8")
    for _ in range(3):
        again = Devices(tmp_path)
    assert [d["name"] for d in again.listing()] == ["Phone"]
    assert again.check("Bearer nothing") is None
    assert len(list(tmp_path.glob("devices.json.broken-*"))) == 1  # kept once, to put them back by hand


def test_the_status_line_reads_as_two_sentences_when_plex_does_not_answer(plex_home):
    """It read "from the community Plex didn't answer when asked..." with nothing between the two."""
    plex_home.set(community_enabled=False)
    plex_home.refresh_fails = True
    plex_home.set(community_enabled=True)
    message = plex_home.state(1)["message"]
    assert "from the community. Plex hasn't looked for the new subtitles yet" in message


def test_a_title_that_leaves_while_it_waits_is_skipped_without_an_error(home, caplog):
    """Queued, then its video renamed and the folders read again before its turn: a traceback in the log."""
    import logging
    key = next(k for k, it in home.svc.items.items() if it.title.startswith("Film 1"))
    home.store.set_state(key, status="queued", message="Waiting", before="ready")  # as enqueue() leaves it
    _upgrade(home, 1, "Film 1 1080p")
    home.svc.scan()
    with caplog.at_level(logging.INFO, logger="factrack"):
        home.svc._triggers[key] = "community"  # and now its turn comes
        home.svc.queue.put(key)
        home.idle()
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    # and the new name is known as the same title at once, with its facts (it waited for the next scheduled check)
    assert home.store.get_state(key) == {}
    assert home.state(1)["status"] == "ready" and "Film 1 1080p.zxx.srt" in home.srt()
    assert "Film 1.zxx.srt" not in home.srt()


def test_a_video_renamed_while_its_title_was_worked_on_is_known_again(home):
    """Worked on just as its video was renamed: "Can't see the video file", and the new name was a title never
    seen. It had files before, so it is the same title under its new name."""
    key = next(k for k, it in home.svc.items.items() if it.title.startswith("Film 1"))
    home.set(nightly_scan=False, community_updates=False)
    _upgrade(home, 1, "Film 1 1080p")
    home.svc.enqueue(key, "community")  # before the folders are read again
    home.idle()
    assert home.store.get_state(key)["status"] == "error"
    home.svc.scan()
    home.idle()
    assert home.state(1)["status"] == "ready" and "Film 1 1080p.zxx.srt" in home.srt()
    assert "Film 1.zxx.srt" not in home.srt() and len(home.store.state) == 2


def test_a_video_deleted_and_replaced_a_scan_later_keeps_its_facts(home):
    """Radarr removes the old file, the folders are read, and the better copy arrives after."""
    home.set(nightly_scan=False, community_updates=False)
    old = home.film(1)
    sub = old.with_name("Film 1.en.srt").read_text(encoding="utf-8")
    old.unlink()
    old.with_name("Film 1.en.srt").unlink()
    home.svc.scan()
    home.idle()
    assert home.srt() == ["Film 2.mis.srt", "Film 2.zxx.srt"]
    old.with_name("Film 1 2160p.mkv").write_bytes(b"better video")
    old.with_name("Film 1 2160p.en.srt").write_text(sub, encoding="utf-8")
    home.svc.scan()
    home.idle()
    assert home.srt() == ["Film 1 2160p.mis.srt", "Film 1 2160p.zxx.srt", "Film 2.mis.srt", "Film 2.zxx.srt"]
    assert len(home.store.state) == 2


def test_a_folder_and_file_renamed_together_in_plex_leave_nothing_behind(plex_home):
    """Radarr renames a film's folder and file in one go: our files under the old name came along to the new
    folder, where nothing looked for them."""
    folder = plex_home.film(1).parent
    new = folder.with_name("Film 1 (2001) [1080p]")
    folder.rename(new)
    (new / "Film 1.mkv").rename(new / "Film 1 1080p.mkv")
    (new / "Film 1.en.srt").rename(new / "Film 1 1080p.en.srt")
    plex_home.listed["101"]["file"] = "/movies/Film 1 (2001) [1080p]/Film 1 1080p.mkv"
    plex_home.day()
    assert plex_home.srt() == ["Film 1 1080p.mis.srt", "Film 1 1080p.zxx.srt", "Film 2.mis.srt", "Film 2.zxx.srt"]


def test_a_folder_deleted_while_its_facts_are_written_is_said_plainly(home, caplog, monkeypatch):
    import logging
    import shutil
    key = next(k for k, it in home.svc.items.items() if it.title.startswith("Film 1"))
    folder = home.film(1).parent
    real = home.svc.write_sidecar

    def gone_first(video, *args, **kwargs):
        shutil.rmtree(folder)
        return real(video, *args, **kwargs)
    monkeypatch.setattr(home.svc, "write_sidecar", gone_first)
    with caplog.at_level(logging.INFO, logger="factrack"):
        home.svc.enqueue(key, "community")
        home.idle()
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    state = home.store.get_state(key)
    assert state["status"] == "error" and "moved or deleted" in state["message"]


def test_a_folder_deleted_during_a_display_change_is_said_plainly_too(home, caplog, monkeypatch):
    import logging
    import shutil
    key = next(k for k, it in home.svc.items.items() if it.title.startswith("Film 1"))
    folder = home.film(1).parent
    real = home.svc.write_sidecar

    def gone_first(video, *args, **kwargs):
        if video.parent == folder:
            shutil.rmtree(folder, ignore_errors=True)
        return real(video, *args, **kwargs)
    monkeypatch.setattr(home.svc, "write_sidecar", gone_first)
    with caplog.at_level(logging.INFO, logger="factrack"):
        home.set(notes_level="heavy", sub_prefix="* ")
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert "moved or deleted" in home.store.get_state(key)["message"]


def test_a_second_copy_added_and_removed_does_not_bring_back_what_the_title_said_before(home, monkeypatch):
    """Two copies in one folder are one title, known by whichever comes first. Adding "Film 1 - 4K.mkv" gave it a
    new id and left the old entry behind. With the 4K copy removed again, the old entry came back: Ready, with the
    facts it had before, and no files beside the video."""
    home.set(nightly_scan=False, community_updates=False)
    monkeypatch.setattr(service_module, "video_duration_ms", lambda video: 100_000)  # both run as long
    video = home.film(1)
    (video.parent / "Film 1 - 4K.mkv").write_bytes(b"video in 4K")
    home.svc.scan()
    home.idle()
    assert len(home.store.state) == 2 and home.state(1)["status"] == "ready"
    assert "Film 1 - 4K.zxx.srt" in home.srt() and "Film 1.zxx.srt" in home.srt()
    home.set(notes_source="server")  # the community's facts go: nothing to show
    assert home.state(1)["status"] == "missing" and not [n for n in home.srt() if n.startswith("Film 1")]
    (video.parent / "Film 1 - 4K.mkv").unlink()
    home.svc.scan()
    home.idle()
    assert home.state(1)["status"] == "missing" and len(home.store.state) == 2
    home.set(notes_source="both")
    assert home.state(1)["status"] == "ready" and "Film 1.zxx.srt" in home.srt()


def test_a_code_change_while_a_title_without_subtitles_waits_its_turn_still_clears_the_old_code(home):
    """The change passes over a title that is busy, and one that ends without files kept the old code's."""
    key = next(k for k, it in home.svc.items.items() if it.title.startswith("Film 1"))
    home.film(1).with_name("Film 1.en.srt").unlink()
    home.day()
    assert home.state(1)["status"] == "no-subs" and "Film 1.zxx.srt" in home.srt()
    home.store.set_state(key, status="queued", message="Waiting", before="no-subs")  # as enqueue() leaves it
    home.set(sub_lang="qaa", sub_combined_lang="qab")
    assert "Film 1.zxx.srt" in home.srt()  # busy: left for its own turn
    home.svc._triggers[key] = "community"
    home.svc.queue.put(key)
    home.idle()
    assert home.srt() == ["Film 2.qaa.srt", "Film 2.qab.srt"]


def test_a_folder_renamed_during_a_display_change_is_not_an_error(home, caplog, monkeypatch):
    """The change was writing for where the video was; the folders have been read since, and the title is fine."""
    import logging
    folder = home.film(1).parent
    real = home.svc.write_sidecar

    def moved_first(video, *args, **kwargs):
        if video.parent == folder and folder.exists():
            folder.rename(folder.with_name("Film 1 [moved] {imdb-tt0000001}"))
            home.svc.scan()
        return real(video, *args, **kwargs)
    monkeypatch.setattr(home.svc, "write_sidecar", moved_first)
    with caplog.at_level(logging.INFO, logger="factrack"):
        home.set(sub_prefix="* ")
        home.day()
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert home.state(1)["status"] == "ready" and len(home.store.state) == 2
    assert home.srt() == ["Film 1.mis.srt", "Film 1.zxx.srt", "Film 2.mis.srt", "Film 2.zxx.srt"]


def test_an_episode_file_without_a_name_is_called_by_its_number(tmp_path):
    """It read "Breaking Bad S01E01 · Breaking Bad - S01E01": the show and the numbers twice."""
    from factrack import folders
    show = tmp_path / "Breaking Bad {imdb-tt0903747}" / "Season 01"
    show.mkdir(parents=True)
    (show / "Breaking Bad - S01E01.mkv").write_bytes(b"v")
    (show / "Breaking Bad - S01E02 - Cat's in the Bag.mkv").write_bytes(b"v")
    items, _ = folders.scan([str(tmp_path)])
    assert sorted(i.label for i in items) == ["Breaking Bad S01E01 · Episode 1", "Breaking Bad S01E02 · Cat's in the Bag"]


def test_a_film_in_parts_with_no_year_in_its_name_is_one_film_under_its_own_name(tmp_path):
    from factrack import folders
    for rel in ("Oz {imdb-tt0032138}/The Wizard of Oz - pt1.mkv", "Oz {imdb-tt0032138}/The Wizard of Oz - pt2.mkv",
                "X/Some Film cd1.avi", "X/Some Film cd2.avi", "Heat (1995)/Heat (1995) - pt1.mkv",
                "Heat (1995)/Heat (1995) - pt2.mkv", "Harry Potter and the Deathly Hallows Part 1.mkv",
                "Harry Potter and the Deathly Hallows Part 2.mkv"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(b"v")
    items, todo = folders.scan([str(tmp_path)])
    assert sorted((i.label, len(i.files)) for i in items) == [
        ("Harry Potter and the Deathly Hallows Part 1", 1), ("Harry Potter and the Deathly Hallows Part 2", 1),
        ("Heat (1995)", 2), ("Some Film", 2), ("The Wizard of Oz", 2)]
    assert "Some Film" in [t["title"] for t in todo]  # and looked up by the film's name, not "Some Film cd1"


def test_the_ai_badge_counts_the_facts_the_title_shows(home):
    """A title showing 2 of its 4 facts said "4 AI, not checked" beside the 2."""
    ai = dict(origin="ai", reviewed=False)
    notes = [dict(_note(f"n{i}", f"Fact number {i} about this film."), start_ms=1000 + i * 20_000, **ai) for i in range(4)]
    for note in notes:
        del note["anchor"]  # timed by the clock, 20 seconds apart
    bundle = home.repo.bundles["movies/tt0000001"]
    bundle.update(notes=notes, official=[n["id"] for n in notes])
    home.svc.forget_community(None)
    home.set(notes_level="maximalist")
    home.day()
    st = home.state(1)
    assert st["status"] == "ready" and st["notes"] == st["unchecked"] == 4
    home.set(notes_level="light")
    st = home.state(1)
    assert 0 < st["notes"] < 4 and st["unchecked"] == st["notes"]


def _no_subtitles_inside(monkeypatch):
    """(The stand-in videos here can't be read at all, which is worth another try.)"""
    monkeypatch.setattr(media, "_probe", lambda video: {"streams": [], "format": {}})
    monkeypatch.setattr(media, "_unprobed", set())


def test_a_title_without_subtitles_is_looked_at_again_only_when_something_beside_it_changed(home, monkeypatch):
    """Every scheduled check read every video without subtitles again; on a large library that took a long time."""
    _no_subtitles_inside(monkeypatch)
    sub = home.film(1).with_name("Film 1.en.srt")
    text = sub.read_text(encoding="utf-8")
    sub.unlink()
    home.day()
    assert home.state(1)["status"] == "no-subs"
    home.svc.scan()
    queued = appmod.run_scheduled(home.store, home.svc)
    home.idle()
    assert queued == []
    sub.write_text(text, encoding="utf-8")  # Bazarr brings the subtitles
    home.day()
    assert home.state(1)["status"] == "ready"


def test_a_title_without_subtitles_or_facts_says_so_once_the_community_answers(home, monkeypatch):
    """First looked at during an outage, it was told to add subtitles, for good, with no facts to show with them."""
    _no_subtitles_inside(monkeypatch)
    folder = home.media / "Film 3 (2001) {imdb-tt0000003}"
    folder.mkdir()
    (folder / "Film 3.mkv").write_bytes(b"video")
    home.repo.down = True
    home.svc.forget_community(None)
    home.svc.scan()
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 3"))
    home.svc.enqueue(key, "new")
    home.idle()
    assert home.state(3)["status"] == "no-subs"
    home.repo.down = False
    home.svc._repo_down_until.clear()
    home.svc.forget_community(None)
    home.day()
    assert home.state(3)["status"] == "missing"


def test_a_show_is_named_the_way_its_folder_spells_it(tmp_path):
    """Scene-named files listed the show as "marvels agents of s h i e l d", and one file in another spelling made a
    second show in the library."""
    from factrack import folders
    show = tmp_path / "Marvel's Agents of S.H.I.E.L.D (2013) {tvdb-263365}" / "Season 1"
    show.mkdir(parents=True)
    (show / "marvels.agents.of.s.h.i.e.l.d.s01e01.720p.mkv").write_bytes(b"v")
    (show / "Marvel's Agents of S.H.I.E.L.D - S01E02 - 0-8-4.mkv").write_bytes(b"v")
    other = tmp_path / "The Wire" / "Season 1"
    other.mkdir(parents=True)
    (other / "the wire 1x03.mkv").write_bytes(b"v")
    (other / "A Different Name S01E04.mkv").write_bytes(b"v")
    items, _ = folders.scan([str(tmp_path)])
    assert sorted({i.show_title for i in items}) == ["A Different Name", "Marvel's Agents of S.H.I.E.L.D", "The Wire"]


def test_a_pipe_named_like_a_subtitle_file_is_not_read(tmp_path):
    """Reading a pipe never ends: the title stayed on "Finding subtitles" and every title after it waited."""
    import os
    from factrack import media
    video = tmp_path / "Film (2000).mkv"
    video.write_bytes(b"v")
    os.mkfifo(tmp_path / "Film (2000).en.srt")
    (tmp_path / "Subs").mkdir()
    os.mkfifo(tmp_path / "Subs" / "2_English.srt")
    os.symlink(tmp_path / "gone.srt", tmp_path / "Film (2000).eng.srt")
    assert media.sidecar_candidates(video) == []


def test_a_full_settings_disk_is_called_full_at_start(tmp_path, monkeypatch):
    """It was reported as a permission problem, with a chown that fixes nothing."""
    import errno
    from factrack.config import ConfigNotWritable, Store

    def full(self, *a, **k):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(Path, "write_text", full)
    with pytest.raises(ConfigNotWritable) as e:
        Store(tmp_path / "config")
    assert "is full" in str(e.value) and "chown" not in str(e.value)


def test_damage_inside_the_saved_files_does_not_stop_the_server(tmp_path):
    """A list holding a number where a path belongs passed as "a list" and stopped every scan; a damaged
    subtitle-format marker ended the update's rewrite for good."""
    config = tmp_path / "config"
    config.mkdir()
    (config / "settings.json").write_text(json.dumps({
        "media_roots": [7], "media_folders": [None], "path_mappings": {"/a": 3}, "file_matches": {"/x.mkv": "y"},
        "notes_level": "heavy"}), encoding="utf-8")
    (config / "state.json").write_text(json.dumps({
        "file-1": {"status": "ready", "files": [-1], "sidecar": 5}, "file-2": {"status": "ready", "files": "x"}}),
        encoding="utf-8")
    store = Store(config)
    s = store.settings
    assert (s.media_roots, s.media_folders, s.path_mappings, s.file_matches) == (["/media"], [], {}, {})
    assert s.notes_level == "heavy"  # what fits is kept
    assert store.get_state("file-1") == {"status": "ready", "sidecar": None}
    assert "files" not in store.get_state("file-2")


def test_a_facts_file_edited_by_hand_is_said_to_be_edited_not_failed(home):
    """The file is left alone on purpose, but the title read "Subtitle update failed" after any rewrite."""
    own = home.film(1).with_name("Film 1.zxx.srt")
    mine = own.read_text(encoding="utf-8") + "\n999\n09:00:00,000 --> 09:00:02,000\nMy own line.\n"
    own.write_text(mine, encoding="utf-8")
    home.set(notes_level="heavy")  # every title is written again
    state = home.state(1)
    assert state["status"] == "ready"
    assert "edited by hand" in state["message"] and "failed" not in state["message"]
    assert own.read_text(encoding="utf-8") == mine
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
    assert home.svc.publish(key)["status"] == "ready"  # Get facts says the same, and still leaves it alone
    assert "edited by hand" in home.state(1)["message"] and own.read_text(encoding="utf-8") == mine
    assert home.c.get(f"/api/ui/items/{key}").json()["edited"] == ["Film 1.zxx.srt"]
    after = home.c.post(f"/api/ui/items/{key}/unedit").json()  # the way back the message names: one button
    assert after["status"] == "ready" and "edited by hand" not in after["message"]
    assert "My own line." not in own.read_text(encoding="utf-8")
    kept = list((home.root / "config" / "edited-files").iterdir())
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == mine  # nobody's work is lost
    assert home.c.get(f"/api/ui/items/{key}").json()["edited"] == []
    assert home.state(2)["status"] == "ready" and "edited" not in home.state(2)["message"]


def test_one_odd_entry_in_the_ai_answer_costs_that_entry_alone():
    """A model that answered "reason": null for a fact it turned down, or put a stray word among the facts, ended
    the whole title in an error after the request was paid for."""
    from factrack.generate import GENERATE_SYSTEM, generate_notes
    from factrack.sources import Source
    from factrack.srt import Cue
    cues = [Cue(i, i * 60000, i * 60000 + 3000, f"Line number {i} of the film, spoken aloud.") for i in range(1, 30)]
    proof = "The storm scene took three days to film because the rain machine kept failing"
    source = [Source("S1", "Wikipedia: Film", "https://example.org", proof + " on the set. ")]
    fact = {"quote": "of the film", "source": "S1", "evidence": proof, "category": "production"}
    notes = ["sure, here you go", None, {**fact, "cue": 5, "text": "Shooting the storm took three days."},
             {**fact, "cue": 9, "text": "A rain machine broke down again and again."},
             {**fact, "cue": float("inf"), "text": "Rain held the crew up for most of a week."}]
    verdicts = [{"id": "n01", "supported": True}, {"id": "n02", "supported": False, "reason": None}, 7, {"id": []}]

    class AI:
        def complete(self, system, user):
            return json.dumps({"notes": notes} if system == GENERATE_SYSTEM else {"results": verdicts})
    kept, dropped = generate_notes(AI(), "Film", cues, source, log=lambda *_: None)
    assert [n.text for n in kept] == ["Shooting the storm took three days."]
    assert sorted(n.rejected for n in dropped) == ["fact-check failed: no verdict",
                                                   "quote not found in the subtitles near the cue it named"]

    class Nothing:
        def complete(self, system, user):
            return '{"notes": null}'
    assert generate_notes(Nothing(), "Film", cues, source, log=lambda *_: None) == ([], [])


def test_an_ai_answer_that_cannot_be_read_is_said_in_words():
    """The title's status read "JSONDecodeError: Expecting ',' delimiter: line 4 column 3 (char 120)"."""
    from factrack import llm
    for reply in ("Sorry, I can't help with that.", '{"notes": [{"text": "cut sh', ""):
        with pytest.raises(llm.UnreadableReply) as e:
            llm.extract_json(reply)
        said = llm.explain(e.value)
        assert said.startswith("The AI's answer couldn't be read") and "Error" not in said


def test_an_ai_gateway_that_answers_with_bare_text_still_gets_the_right_message(monkeypatch):
    """A proxy in front of the provider answered 401 with "Unauthorized" as bare text: the title showed
    "AttributeError: 'str' object has no attribute 'get'" in place of "The provider didn't accept this key"."""
    from factrack import llm

    def answer(status, body):
        return lambda *a, **k: httpx.Response(status, content=json.dumps(body).encode(),
                                              request=httpx.Request("POST", "https://ai.example/v1"))
    ai = llm.OpenAICompatibleLLM(model="m", base_url="https://ai.example/v1", api_key="k")
    monkeypatch.setattr(httpx, "post", answer(401, "Unauthorized"))
    with pytest.raises(llm.ProviderError) as e:
        ai.complete("s", "u")
    assert llm.explain(e.value).startswith("The provider didn't accept this key")
    monkeypatch.setattr(httpx, "post", answer(200, {"choices": [{"message": {"content": ["not", "text"]}}]}))
    with pytest.raises(RuntimeError, match="didn't answer like an AI service"):
        ai.complete("s", "u")
    for status, body in ((429, []), (200, None), (200, {"candidates": True}), (200, {"candidates": [{"content": 5}]})):
        gemini = llm.GeminiLLM(api_key="k", transport=httpx.MockTransport(
            lambda r, status=status, body=body: httpx.Response(status, json=body)))
        try:
            assert gemini.complete("s", "u") == ""
        except RuntimeError:  # ProviderError is one too: said in words either way
            pass
        assert gemini.find_pages("Film") == []


def test_three_display_changes_in_a_row_are_all_followed(home):
    """The third change saved while the first was still being written failed and waited for the next scan."""
    first = dict(vars(home.store.settings))
    home.svc._display_pending(first)  # a change is under way (a big library, or a community that didn't answer)
    home.store.update_settings(sub_lang="qaa")
    second = home.svc._display_pending(dict(first))
    home.store.update_settings(sub_lang="qab")
    third = home.svc._display_pending(dict(first, sub_lang="qaa"))
    assert {"zxx", "qaa"} <= set(third["old_codes"]) and second["sub_lang"] == third["sub_lang"] == "zxx"
    home.set(notes_level="heavy")
    assert home.srt() == ["Film 1.mis.srt", "Film 1.qab.srt", "Film 2.mis.srt", "Film 2.qab.srt"]


def test_a_title_without_subtitles_lists_its_facts_by_time(home):
    """They came in the order they were written (42:30, 1:53:37, 1:09:26); every other title lists them by time."""
    home.film(1).with_name("Film 1.en.srt").unlink()
    home.repo.bundles["movies/tt0000001"]["notes"] = [
        dict(_note(i, f"Fact {i} about the film."), start_ms=ms) for i, ms in (("a", 42_000), ("b", 90_000), ("c", 7_000))]
    home.svc._community.clear()
    home.day()
    assert home.state(1)["status"] == "no-subs"
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
    notes = home.c.get(f"/api/ui/items/{key}").json()["track"]["notes"]
    times = [n["start_ms"] for n in notes]
    assert len(times) > 1 and times == sorted(times)


def test_the_api_description_holds_only_what_apps_call(home):
    """It is open to anyone who can reach the server, and named every private call behind the pages."""
    paths = home.c.get("/openapi.json").json()["paths"]
    assert "/api/v1/tracks" in paths and "/healthz" in paths and "/.well-known/factrack" in paths
    assert [p for p in paths if p.startswith("/api/ui") or p in ("/", "/settings", "/login", "/title/{key}")] == []
    page = home.c.get("/api/docs").text
    assert "/api/v1/media/files?limit=1" in page and 'library: "plex"' not in page  # examples come from this library


def test_plex_is_asked_one_small_question_about_a_title_without_subtitles(plex_home, monkeypatch):
    """Each scheduled check read the whole video again for every such title. Plex can download subtitles of its
    own, so it is asked whether it has any now; the video is read again only when it does."""
    _no_subtitles_inside(monkeypatch)
    home = plex_home
    folder = home.media / "Film 1 (2001)"
    (folder / "Film 1.en.srt").rename(folder / "Film 1.en.bak")
    (folder / "Film 1.mkv").write_bytes(b"another copy")  # a new file, so its facts are fitted again: no subtitles
    home.day()
    assert home.store.get_state("101")["status"] == "no-subs"
    streams, asked = [], []

    def plex(request):
        if request.url.path == "/library/metadata/101":
            asked.append(1)
            return httpx.Response(200, json={"MediaContainer": {"Metadata": [{
                "ratingKey": "101", "title": "Film 1", "Media": [{"Part": [{
                    "file": "/movies/Film 1 (2001)/Film 1.mkv", "Stream": streams}]}]}]}})
        return home.plex(request)
    home.svc.plex_transport = httpx.MockTransport(plex)
    home.svc.scan()
    assert appmod.run_scheduled(home.store, home.svc) == [] and asked
    streams.append({"streamType": 3, "key": "/library/streams/9", "codec": "srt", "languageCode": "eng"})
    assert appmod.run_scheduled(home.store, home.svc) == ["101"]  # Plex has downloaded some: look again
    home.idle()


def test_a_server_already_set_up_starts_on_a_full_disk(tmp_path, monkeypatch):
    """It refused to start, so apps and players lost their facts over a full appdata disk. It starts, serves what it
    has, and each save says the disk is full. A first start on a full disk still stops with the reason."""
    import errno
    Store(tmp_path / "config").update_settings(setup_complete=True, notes_level="heavy")
    real = Path.write_text

    def full(self, *a, **k):
        if ".write-test" in self.name:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "write_text", full)
    store = Store(tmp_path / "config")
    assert store.disk_full and store.settings.notes_level == "heavy"
    svc = Service(store, http_transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    c = TestClient(appmod.create_app(store, svc, background=False), client=("192.168.1.50", 5000))
    assert c.get("/api/v1/tracks").status_code == 200 and c.get("/settings").status_code == 200


def test_a_wrong_webhook_key_is_said_once_not_for_every_play(home, caplog):
    """A media server still holding an old address sends one for every play, and each wrote its own warning."""
    import logging
    with caplog.at_level(logging.WARNING, logger="factrack"):
        for _ in range(5):
            assert home.c.post("/api/v1/plex/webhook?key=old", data={"payload": "{}"}).status_code == 403
            assert home.c.post("/api/v1/media/webhook?key=old&kind=emby", json={}).status_code == 403
    assert len([r for r in caplog.records if "without the right key" in r.getMessage()]) == 1


def test_shows_named_by_date_or_by_number_alone_are_listed_as_shows(tmp_path):
    """They were films to look up by the show's name, so a daily show filled the film list and could be matched
    to a film of the same name. They are episodes of their show; a numbered sequel stays a film."""
    from factrack import folders
    names = ["TV/The Daily Show/The Daily Show - 2024-03-05 - A Guest.mkv", "TV/The Daily Show/The Daily Show - 2024-03-06.mkv",
             "Anime/One Piece/[SubsPlease] One Piece - 1071 (1080p) [ABCD1234].mkv", "Anime/Naruto/Naruto - 012 - Enter Naruto.mkv",
             "Movies/Star Wars - 04 - A New Hope.mkv", "Movies/Blade Runner - 2049.mkv"]
    for n in names:
        (tmp_path / n).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / n).write_bytes(n.encode() * 40)
    items = folders.scan([str(tmp_path)])[0]
    shown = sorted((i.kind, i.show_title or "", i.title, i.season, i.episode) for i in items)
    assert shown == [("episode", "Naruto", "Enter Naruto", None, 12),
                     ("episode", "One Piece", "Episode 1071", None, 1071),
                     ("episode", "The Daily Show", "2024-03-05 · A Guest", None, None),
                     ("episode", "The Daily Show", "2024-03-06", None, None),
                     ("movie", "", "Blade Runner", None, None),
                     ("movie", "", "Star Wars - 04 - A New Hope", None, None)]
    assert all(i.track_key is None for i in items if i.kind == "episode")  # never a guessed season


# ---- a new settings folder, and the files an earlier install wrote ----
def _install_again(home, *facts, **choices):
    """Factrack removed and installed again without its settings folder. The community's facts changed since."""
    b = home.repo.bundles["movies/tt0000001"]
    b["notes"] = [_note(f"f{i}", t) for i, t in enumerate(facts)]
    b["official"] = [n["id"] for n in b["notes"]]
    shutil.rmtree(home.store.root)
    home.boot()
    home.store.update_settings(media_roots=[str(home.media)], **choices)
    assert home.c.post("/api/ui/folders", json={"folders": [str(home.media)]}).status_code == 200
    assert home.c.post("/api/ui/setup/finish?add_facts=true").status_code == 200
    home.idle()


LONG = "The lighthouse in this scene is real, and still works."


def _with_long_fact(home):
    home.repo.bundles["movies/tt0000001"]["notes"][0]["text"] = LONG
    home.svc.forget_community(None)
    home.day()
    track = home.film(1).with_name("Film 1.zxx.srt")
    assert "lighthouse" in track.read_text(encoding="utf-8")
    return track


def test_installing_again_goes_on_with_the_files_of_the_install_before(home):
    """Every title ended in "already exists and isn't a Factrack file we can verify", for good."""
    track = _with_long_fact(home)
    same = home.film(2).with_name("Film 2.zxx.srt").stat().st_mtime_ns
    _install_again(home, "The storm took three days to film with two boats.", LONG)
    assert home.state(1)["status"] == home.state(2)["status"] == "ready"
    assert "storm took" in track.read_text(encoding="utf-8")
    assert home.film(2).with_name("Film 2.zxx.srt").stat().st_mtime_ns == same  # the same content: not written again
    assert not (home.store.root / "edited-files").exists()  # nothing in them that isn't known
    assert home.srt() == ["Film 1.mis.srt", "Film 1.zxx.srt", "Film 2.mis.srt", "Film 2.zxx.srt"]


NAMED = {"Film 1.zxx.srt": "Film 1.Factrack.zxx.srt", "Film 1.mis.srt": "Film 1.Subtitles + Factrack.mis.srt"}


@pytest.mark.parametrize("now", ["named", "plain"])
def test_installing_again_leaves_no_second_track_under_the_other_name(home, monkeypatch, now):
    """The install before was 0.6.1 with Jellyfin: its Film.zxx.srt stayed beside the new Film.Factrack.zxx.srt, and
    every title had each track twice. The same the other way round, after moving to Plex or media folders."""
    track = _with_long_fact(home)
    if now == "named":
        monkeypatch.setattr(Service, "_track_codes", lambda self, item, video=None: ("Factrack.zxx", "Subtitles + Factrack.mis"))
    else:
        for old, new in NAMED.items():
            track.with_name(old).rename(track.with_name(new))
    _install_again(home, "The storm took three days to film with two boats.", LONG)
    names = sorted(p.name for p in track.parent.glob("*.srt") if ".en." not in p.name)
    assert names == sorted(NAMED.values() if now == "named" else NAMED)


def test_installing_again_without_the_second_track_takes_the_old_one_away(home):
    track = _with_long_fact(home)
    _install_again(home, LONG, sub_combined=False)
    assert track.exists() and not track.with_name("Film 1.mis.srt").exists()


def _with_two_episodes(home) -> Path:
    """One file holding two episodes, each with a fact of its own. Returns the facts file."""
    folder = home.media / "Show (2001) {imdb-tt0000009}" / "Season 01"
    folder.mkdir(parents=True)
    (folder / "Show - S01E01-E02.mkv").write_bytes(b"video")
    (folder / "Show - S01E01-E02.en.srt").write_text(
        "1\n00:00:01,000 --> 00:00:03,000\nHello there.\n\n2\n00:01:00,000 --> 00:01:02,000\nWelcome back.\n", encoding="utf-8")
    facts = {1: "The pilot was filmed in a real town over two rainy weeks.", 2: "The second hour was written in one weekend by one person."}
    for n, line in ((1, "Hello there."), (2, "Welcome back.")):
        note = dict(_note("a", facts[n]), anchor={"text": line})
        home.repo.bundles[f"tv/tt0000009/s01e0{n}"] = dict(
            home.repo.bundles["movies/tt0000001"], title="Show", ids={"imdb": "tt0000009"},
            episode={"season": 1, "episode": n}, reference={"runtime_ms": 50_000}, notes=[note])
    home.svc.forget_community(None)
    home.day()
    track = folder / "Show - S01E01-E02.zxx.srt"
    assert track.is_file()
    return track


def test_installing_again_knows_the_facts_of_both_episodes_in_one_file(home):
    """The first episode was looked at alone, and the second one's facts passed for words written by hand: the file was
    left alone, for good."""
    track = _with_two_episodes(home)
    both = " ".join(track.read_text(encoding="utf-8").split())
    assert "real town" in both and "one weekend" in both
    _install_again(home, "A fact about film 1.", sub_prefix="* ")
    home.day()
    states = [home.store.get_state(k) for k, i in home.svc.items.items() if i.kind == "episode"]
    assert [st["status"] for st in states] == ["ready", "ready"] and not any("by hand" in st["message"] for st in states)
    both = " ".join(track.read_text(encoding="utf-8").split())
    assert "* The pilot was filmed in a real town" in both and "* The second hour was written in one weekend" in both


def test_a_track_under_the_other_name_with_unknown_words_is_offered_not_removed(home):
    track = _with_long_fact(home)
    named = track.with_name(NAMED[track.name])
    track.rename(named)
    named.write_text(named.read_text(encoding="utf-8") + "\n9\n00:01:10,000 --> 00:01:15,000\nWritten by the owner.\n",
                     encoding="utf-8")
    _install_again(home, LONG)
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
    assert "earlier install" in home.state(1)["message"] and named.exists()
    assert home.c.get(f"/api/ui/items/{key}").json()["edited"] == [named.name]
    assert home.c.post(f"/api/ui/items/{key}/unedit").status_code == 200
    home.idle()
    assert not named.exists() and track.exists()


def test_words_this_install_does_not_know_are_never_written_over(home):
    """The owner's own edit, or a fact only the install before had: it can't tell, so the file stays until asked."""
    track = _with_long_fact(home)
    before = track.read_text(encoding="utf-8") + "\n9\n00:01:10,000 --> 00:01:15,000\nWritten here by the owner alone.\n"
    track.write_text(before, encoding="utf-8")
    _install_again(home, LONG)
    state = home.state(1)
    assert state["status"] == "ready" and "earlier install" in state["message"] and "edited by hand" in state["message"]
    assert track.read_text(encoding="utf-8") == before
    home.day()
    assert track.read_text(encoding="utf-8") == before and "earlier install" in home.state(1)["message"]
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
    assert home.c.get(f"/api/ui/items/{key}").json()["edited"] == [track.name]  # its page shows the button
    assert home.state(1)["status"] == "ready"  # looking at it queues nothing
    assert home.c.post(f"/api/ui/items/{key}/unedit").status_code == 200
    home.idle()
    assert "owner alone" not in track.read_text(encoding="utf-8")
    assert [p.read_text(encoding="utf-8") for p in (home.store.root / "edited-files").iterdir()] == [before]


@pytest.mark.parametrize("words", ["ⓘ Signs and songs only, by someone else.", "Hello there, and goodbye to all of you."])
def test_another_subtitle_file_under_our_name_is_still_left_alone(home, words):
    """Its own dialogue proves nothing either, also when a fact opens with a line of the film."""
    track = _with_long_fact(home)
    theirs = f"1\n00:00:01,000 --> 00:00:03,000\n{words}\n"
    track.write_text(theirs, encoding="utf-8")
    home.film(1).with_name("Film 1.en.srt").write_text(
        "1\n00:00:01,000 --> 00:00:03,000\nHello there, and goodbye to all of you.\n", encoding="utf-8")
    _install_again(home, LONG, "“Hello there, and goodbye to all of you” was made up on the day.")
    assert home.state(1)["status"] == "error" and track.read_text(encoding="utf-8") == theirs


# ---- everything at once: buttons pressed while a job runs and folders are renamed ----
def test_an_edit_saved_on_a_full_disk_says_so(home, monkeypatch):
    """The edit was kept, and the answer was a server error: the function that words it was hidden by another."""
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
    page = home.c.get(f"/api/ui/items/{key}").json()
    notes = [dict(page["track"]["notes"][0], text="My own words.")]

    def full(*a, **k):
        raise OSError(errno.ENOSPC, "No space left on device", str(home.film(1).with_name("x.srt")))
    with monkeypatch.context() as m:
        m.setattr(home.svc, "write_sidecars", full)
        said = home.c.put(f"/api/ui/items/{key}/track", params={"rev": page["track_rev"]},
                          json=dict(page["track"], notes=notes))
    assert said.status_code == 200 and "disk is full" in said.json()["warning"]
    assert home.state(1)["status"] == "error"
    home.svc.enqueue(key, trigger="nightly")  # there is room again
    home.idle()
    assert home.state(1)["message"].endswith("edited here")  # it said "from the community"


def test_a_failing_drive_is_named_instead_of_something_went_wrong(home, monkeypatch):
    def failing(*a, **k):
        raise OSError(errno.EIO, "Input/output error", str(home.film(1).with_name("x.srt")))
    c = TestClient(home.c.app, client=("192.168.1.50", 5000), raise_server_exceptions=False)
    with monkeypatch.context() as m:
        m.setattr(home.store, "update_settings", failing)
        said = c.post("/api/ui/settings", json={"sub_lang": "qaa"})
    assert said.status_code == 500 and "input/output error" in said.json()["detail"]
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
    with monkeypatch.context() as m:
        m.setattr(home.svc, "write_sidecars", failing)
        home.svc.enqueue(key)
        home.idle()
    assert "may be failing" in home.state(1)["message"] and home.state(1)["blocked"] == str(home.film(1).parent)
    appmod.look_again(home.store, home.svc, {})  # the drive answers again
    home.idle()
    assert home.state(1)["status"] == "ready"


def test_a_folder_renamed_while_its_files_are_written_is_said_to_have_moved(home, monkeypatch):
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1"))

    def gone(*a, **k):
        raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(home.film(1)))
    monkeypatch.setattr(home.svc, "write_sidecars", gone)
    c = TestClient(home.c.app, client=("192.168.1.50", 5000), raise_server_exceptions=False)
    said = c.post(f"/api/ui/items/{key}/publish")
    assert said.status_code == 409 and "renamed" in said.json()["detail"]


def test_a_file_whose_folder_is_renamed_as_it_is_removed_is_still_known_as_ours(home):
    old = home.film(1).with_name("Film 1.zxx.srt")
    folder = old.parent.rename(old.parent.with_name("Film 1 (2001) renamed {imdb-tt0000001}"))
    home.svc._remove_own(old)
    assert home.svc._owned(folder / old.name)


def test_going_back_to_the_media_folders_after_trying_a_server_writes_the_facts_again(home):
    """Someone tried Jellyfin and went back: every title said "Showing 1 of 1 facts" with no file beside its video, for
    good. Jellyfin's files have a track name in theirs, so its names had replaced the folders' own."""
    written = home.srt()
    assert written and home.state(1)["status"] == "ready"
    home.svc.change_media("jellyfin", server_id="s", jellyfin_url="http://192.168.1.10:8096", jellyfin_token="t",
                          jellyfin_user_id="u")
    home.store.update_settings(sub_names_used=True)
    for path in home.media.rglob("*.srt"):  # what writing them for Jellyfin does
        if path.name.endswith((".zxx.srt", ".mis.srt")):
            name = "Factrack" if ".zxx." in path.name else "Subtitles + Factrack"
            assert home.svc._move_own(path, home.film(path.name[5]), f"{name}.{path.name.split('.')[-2]}")
    named = sorted(p.name for p in home.media.rglob("*Factrack*.srt"))
    assert len(named) == 4
    assert home.c.post("/api/ui/folders", json={"folders": [str(home.media)]}).status_code == 200
    home.idle()
    assert home.srt() == written and not list(home.media.rglob("*Factrack*.srt"))
    assert appmod.run_scheduled(home.store, home.svc) == []  # and nothing is written over and over


def test_a_title_whose_files_went_with_another_source_is_put_right_by_the_daily_check(home):
    """The same, on a server that was already in that state before this version."""
    written = home.srt()
    for path in list(home.media.rglob("*.srt")):
        if path.name.endswith((".zxx.srt", ".mis.srt")):
            home.svc._remove_own(path)
    assert home.state(1)["status"] == "ready"
    home.day()
    assert home.srt() == written


def test_a_named_track_belongs_to_the_video_it_is_named_after(tmp_path):
    from factrack.folders import videos
    for name in ("Heat.mkv", "Heat.zxx.srt", "Heat.Factrack.zxx.srt", "Heat.Subtitles + Factrack.mis.srt",
                 "Gone.zxx.srt", "Gone.Factrack.zxx.srt", "Heat.en.srt", "Gone.en.srt"):
        (tmp_path / name).write_bytes(b"x")
    strays = []
    assert [v.name for v in videos([str(tmp_path)], strays=strays, codes=(
        "zxx", "mis", "Factrack.zxx", "Subtitles + Factrack.zxx", "Factrack.mis", "Subtitles + Factrack.mis"))] == ["Heat.mkv"]
    assert sorted(p.name for p in strays) == ["Gone.Factrack.zxx.srt", "Gone.zxx.srt"]


def test_a_display_change_made_with_another_source_reaches_the_titles_of_the_one_before(home):
    """How many facts was changed while Jellyfin was in use. Back at the media folders, their titles kept the old
    choice for good: a change is written to the titles of the source in use only."""
    folders = {"folders": [str(home.media)]}
    home.svc.change_media("jellyfin", server_id="s", jellyfin_url="http://192.168.1.10:8096", jellyfin_token="t",
                          jellyfin_user_id="u")
    home.set(sub_prefix="* ")
    assert "* A fact" not in home.film(1).with_name("Film 1.zxx.srt").read_text(encoding="utf-8")
    assert home.c.post("/api/ui/folders", json=folders).status_code == 200
    home.idle()
    assert "* A fact" in home.film(1).with_name("Film 1.zxx.srt").read_text(encoding="utf-8")
    assert appmod.run_scheduled(home.store, home.svc) == []

    # The server stopped before it could: the daily check does it.
    for key in list(home.svc.items):
        home.store.set_state(key, look="another")
    assert len(appmod.run_scheduled(home.store, home.svc)) == 2
    home.idle()
    assert appmod.run_scheduled(home.store, home.svc) == []


@pytest.mark.parametrize("known", [None, {"status": "new", "message": "Not started"}])
def test_files_written_for_another_media_server_go_with_the_facts(home, known):
    """The community withdrew a title's facts while another media server was in use: the title is new to this one, and
    the files beside its video went on showing them."""
    home.repo.bundles.clear()
    home.svc.forget_community(None)
    for key in list(home.svc.items):
        home.store.state.pop(home.store.state_key(key), None)
        if known:  # as a stop before its turn came leaves it
            home.store.state[home.store.state_key(key)] = dict(known)
    assert appmod.run_scheduled(home.store, home.svc) == []
    assert home.state(1)["status"] == "missing"
    assert not [p for p in home.media.rglob("*.srt") if not p.name.endswith(".en.srt")]


def test_files_written_for_another_title_under_the_same_names_are_put_right(home):
    """Film 1 was picked as another film with Fix match in media folders. Plex, used for a while, took it for what its
    name says and wrote those facts, under the same names. Back at the folders they stayed, for good."""
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
    assert home.c.post(f"/api/ui/items/{key}/match", json={"imdb": "tt0000002", "title": "Film 2"}).status_code == 200
    home.idle()
    track = home.film(1).with_name("Film 1.zxx.srt")
    picked = track.read_bytes()
    assert b"film 2" in picked
    plex = dataclasses.replace(home.svc.items[key], imdb="tt0000001", source="plex")
    home.svc.write_sidecars([home.film(1)], home.repo.bundles["movies/tt0000001"], None, None,
                            cues=home.svc.bundle_for_item(plex, video=home.film(1))[1])
    assert b"film 1" in track.read_bytes()
    assert appmod.run_scheduled(home.store, home.svc) == [key]
    home.idle()
    assert track.read_bytes() == picked
    assert appmod.run_scheduled(home.store, home.svc) == []


def test_files_of_an_unlisted_title_go_also_from_a_folder_renamed_since(home):
    """Its facts were another title's, written before the move to this media server, and nobody has any for this one."""
    home.repo.bundles.clear()
    home.svc.forget_community(None)
    old = home.film(1).parent
    old.rename(old.with_name("Film 1 (2001) again {imdb-tt0000001}"))
    home.store.state.clear()
    home.day()
    assert home.state(1)["status"] == "missing"
    assert not [p for p in home.film(1).parent.glob("*.srt") if not p.name.endswith(".en.srt")]


def test_a_title_nobody_knows_any_more_while_its_job_runs_is_no_fault(home, caplog):
    """Its folder lost its id just then."""
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
    home.svc.items[key] = dataclasses.replace(home.svc.items[key], imdb=None)
    assert home.svc.publish(key, cues=[])["status"] != "error"
    assert "Traceback" not in caplog.text


def _meanwhile(monkeypatch, home, happens):
    """`happens` just after the title's facts were read, while its files are being written."""
    once, was = [happens], home.svc.write_sidecars

    def write(*a, **k):
        if once:
            once.pop()()
        return was(*a, **k)
    monkeypatch.setattr(home.svc, "write_sidecars", write)
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
    home.svc.enqueue(key, "community")
    home.idle()


@pytest.mark.parametrize("what", ["corrected", "withdrawn"])
def test_a_community_change_while_files_are_written_is_followed(home, monkeypatch, what):
    """It was noted as shown already, so no check looked at the title again."""
    def change():
        if what == "withdrawn":
            del home.repo.bundles["movies/tt0000001"]
        else:
            home.repo.bundles["movies/tt0000001"]["notes"][0]["text"] = "A corrected fact."
        home.svc.forget_community(None)
    _meanwhile(monkeypatch, home, change)
    home.day()
    track = home.film(1).with_name("Film 1.zxx.srt")
    assert track.exists() == (what == "corrected")
    assert what == "withdrawn" or "corrected" in track.read_text(encoding="utf-8")
    assert appmod.run_scheduled(home.store, home.svc) == []


def test_a_title_whose_file_was_away_when_its_job_began_is_read_again(home, monkeypatch):
    """Radarr was putting another copy in place: what is there afterwards was noted as what the facts were timed to."""
    was = home.svc.copy_stamp
    monkeypatch.setattr(home.svc, "copy_stamp", lambda item: None)
    _meanwhile(monkeypatch, home, lambda: monkeypatch.setattr(home.svc, "copy_stamp", was))
    assert home.state(1)["stamp"] == "unseen"
    assert len(appmod.run_scheduled(home.store, home.svc)) == 1
    home.idle()
    assert appmod.run_scheduled(home.store, home.svc) == []


def test_a_display_change_while_a_file_is_away_does_not_hide_the_new_copy(home, monkeypatch):
    """The same, when How many facts was changed just then: the new copy kept the old one's times for good."""
    with monkeypatch.context() as m:
        m.setattr(home.svc, "copy_stamp", lambda item: None)
        home.set(sub_prefix="* ")
    home.film(1).with_name("Film 1.en.srt").write_text(
        "1\n00:00:09,000 --> 00:00:11,000\nHello there.\n\n2\n00:01:08,000 --> 00:01:10,000\nGoodbye.\n", encoding="utf-8")
    home.day()
    assert "00:00:09,000 -->" in home.film(1).with_name("Film 1.zxx.srt").read_text(encoding="utf-8")
    assert appmod.run_scheduled(home.store, home.svc) == []


def test_a_title_kept_from_its_files_by_an_edited_one_is_not_written_again_at_every_check(home):
    """The facts of a copy that was replaced are cleared, but the dialogue track beside them had been edited by hand
    and stays: with nothing of ours under the facts' name, every check for good queued the title once more."""
    facts, both = (home.film(1).with_name(f"Film 1.{code}.srt") for code in ("zxx", "mis"))
    mine = both.read_text(encoding="utf-8") + "\n999\n09:00:00,000 --> 09:00:02,000\nMy own line.\n"
    both.write_text(mine, encoding="utf-8")
    home.svc._remove_own(facts)
    home.day()
    assert "edited by hand" in home.state(1)["message"]
    assert appmod.run_scheduled(home.store, home.svc) == []
    home.idle()
    assert both.read_text(encoding="utf-8") == mine


def _reads(home, monkeypatch) -> list:
    """The videos whose subtitles are looked for from here on."""
    seen, real = [], home.svc.dialogue
    monkeypatch.setattr(home.svc, "dialogue", lambda video, *a, **k: seen.append(video.name) or real(video, *a, **k))
    return seen


def test_this_server_only_does_not_read_every_video_again_at_every_check(home, monkeypatch):
    """Nothing can come from the community then, yet each check put every title without facts in the queue and read
    its subtitles, out of the video itself where no file has them."""
    home.set(notes_source="server")
    seen = _reads(home, monkeypatch)
    assert appmod.run_scheduled(home.store, home.svc) == []
    home.day()
    assert seen == [] and home.state(1)["status"] == "missing"
    assert "community facts are switched off in Settings" in home.state(1)["message"]
    home.set(notes_source="both")
    assert home.state(1)["status"] == "ready"


def test_with_this_server_only_the_ai_writes_for_a_title_the_community_has_when_asked(home, monkeypatch):
    """Get facts said "No facts to show yet" for good. By itself the AI still leaves those titles alone: it costs
    something, and was never asked to repeat what the community has."""
    asked = []
    monkeypatch.setattr(home.svc, "llm_factory", lambda: asked.append(1))  # (no model: it stops there)
    home.set(notes_source="server", ai_provider="gemini", ai_api_key="k" * 20, ai_when="new")
    seen = _reads(home, monkeypatch)
    home.day()
    assert asked == [] and seen == [] and home.state(1)["status"] == "missing"
    assert "Press Get facts to have the AI write some." in home.state(1)["message"]
    home.svc.process(next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1")))
    assert asked == [1]


def test_with_community_only_the_ai_writes_nothing_by_itself(home, monkeypatch):
    """Its facts are this server's own: each one cost something, and no player ever showed it."""
    del home.repo.bundles["movies/tt0000001"]
    home.svc.forget_community(None)
    asked = []
    monkeypatch.setattr(home.svc, "llm_factory", lambda: asked.append(1))  # (no model: it stops there)
    home.set(notes_source="community", ai_provider="gemini", ai_api_key="k" * 20, ai_when="new")
    seen = _reads(home, monkeypatch)
    home.day()
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
    assert home.c.post("/api/ui/run-missing?preview=true").json()["ai_most"] == 0
    for trigger in ("new", "play", "bulk"):
        home.svc.process(key, trigger=trigger)
    assert asked == [] and seen == [] and home.state(1)["status"] == "missing"
    assert "Community only" in home.state(1)["message"]
    home.svc.process(key)  # Get facts on the title itself: asked for, and its page shows them
    assert asked == [1]


def test_own_facts_not_shown_are_said_so_and_their_videos_left_alone(home, monkeypatch):
    """Community only, and a title only this server has facts for: every check read its subtitles again, and the title
    said "No facts to show yet"."""
    home.store.save_track("movies/tt0000001", home.repo.bundles.pop("movies/tt0000001"))
    home.svc.forget_community(None)
    home.day()
    assert home.state(1)["status"] == "ready"
    home.set(notes_source="community")
    seen = _reads(home, monkeypatch)
    for _ in range(2):
        home.day()
    assert seen == [] and home.state(1)["status"] == "missing"
    assert home.state(1)["message"].startswith("This server has facts of its own for this title")
    home.set(notes_source="both")
    assert home.state(1)["status"] == "ready"


def test_an_episode_without_facts_leaves_the_file_it_shares_alone(home):
    """Two episodes in one file: each look at the one without facts deleted the file and had it written again, with a
    word to the media app each time."""
    track = _with_two_episodes(home)
    first, second = (next(k for k, i in home.svc.items.items() if i.episode == n) for n in (1, 2))
    del home.repo.bundles["tv/tt0000009/s01e02"]
    home.svc.forget_community(None)
    for _ in range(2):
        home.day()
    words = " ".join(track.read_text(encoding="utf-8").split())
    assert "real town" in words and "one weekend" not in words  # the withdrawn one went
    assert home.store.get_state(second)["status"] == "missing" and home.store.get_state(first)["status"] == "ready"
    before = track.stat()
    home.svc.process(second)
    home.idle()
    after = track.stat()
    assert (before.st_ino, before.st_mtime_ns) == (after.st_ino, after.st_mtime_ns)


def _renamed_by_radarr(home) -> Path:
    """Film 1 and its files as Radarr renames them: ours lose their code. Returns the video."""
    video = home.film(1)
    for old in list(video.parent.iterdir()):
        rest = old.name[len("Film 1"):].replace(".zxx", "").replace(".mis", ".2")
        old.rename(old.with_name("Film 1 - 4K" + rest))
    return video.with_name("Film 1 - 4K.mkv")


@pytest.mark.parametrize("by_index", [False, True])
def test_files_renamed_with_the_video_go_when_the_facts_do(home, by_index):
    """Radarr renames our files to names without a code, and they stayed beside a title whose facts were gone."""
    video = _renamed_by_radarr(home)
    del home.repo.bundles["movies/tt0000001"]
    home.svc.forget_community(None)
    if by_index:  # the scheduled check, which doesn't open the title
        home.svc.enqueue = lambda *a, **k: None
        home.svc.scan()
        key, item = next((k, i) for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
        home.store.set_state(key, status="new", sidecar=None)  # as a title another media server lists first
        assert home.svc.scheduled_index_miss(item)
    else:
        for _ in range(2):
            home.day()
    assert sorted(p.name for p in video.parent.iterdir()) == ["Film 1 - 4K.en.srt", "Film 1 - 4K.mkv"]


def test_a_title_whose_video_is_away_just_then_is_not_taken_for_cleared(home):
    """Facts switched off a moment after Radarr renamed the video: there was nothing to remove under the old name, and
    the title was noted as done."""
    key, item = next((k, i) for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
    _renamed_by_radarr(home)
    assert home.store.get_state(key)["sidecar"]
    home.store.update_settings(notes_source="server")
    assert home.svc.publish(key)["sidecar"]  # still known to have files somewhere


def _twin(home) -> Path:
    """Film 1 once more, in a folder of its own (a 4K library beside the usual one). Returns its facts file."""
    folder = home.media / "4K" / "Film 1 (2001) {imdb-tt0000001}"
    folder.mkdir(parents=True)
    (folder / "Film 1 4K.mkv").write_bytes(b"video in 4K")
    (folder / "Film 1 4K.en.srt").write_bytes(home.film(1).with_name("Film 1.en.srt").read_bytes())
    home.day()
    track = folder / "Film 1 4K.zxx.srt"
    assert track.is_file()
    return track


def test_a_fact_changed_on_one_title_changes_for_the_same_film_in_another_library(home):
    """Each is a title of its own to the media app, and only the one whose page it was got the change."""
    track = _twin(home)
    key = next(k for k, i in home.svc.items.items() if i.files[0].endswith("Film 1.mkv"))
    page = home.c.get(f"/api/ui/items/{key}").json()
    page["track"]["notes"][0]["text"] = "Corrected here."
    assert home.c.put(f"/api/ui/items/{key}/track?rev={page['track_rev']}", json=page["track"]).status_code == 200
    home.idle()
    assert "Corrected here." in track.read_text(encoding="utf-8")
    page = home.c.get(f"/api/ui/items/{key}").json()
    page["track"]["notes"] = []
    assert home.c.put(f"/api/ui/items/{key}/track?rev={page['track_rev']}", json=page["track"]).status_code == 200
    home.idle()
    assert not track.exists() or "Corrected here." not in track.read_text(encoding="utf-8")
    assert appmod.run_scheduled(home.store, home.svc) == []


def test_facts_changed_while_nobody_was_told_are_written_at_the_next_check(home):
    """The facts are there and the files aren't: the server was stopped between the two."""
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
    page = home.c.get(f"/api/ui/items/{key}").json()
    note = dict(page["track"]["notes"][0], text="Corrected here.")
    home.store.save_track("movies/tt0000001", dict(home.repo.bundles["movies/tt0000001"], notes=[note], official=[note["id"]]))
    home.restart()
    home.day()
    assert "Corrected here." in home.film(1).with_name("Film 1.zxx.srt").read_text(encoding="utf-8")
    assert appmod.run_scheduled(home.store, home.svc) == []


def test_a_deleted_file_comes_back_also_when_the_library_was_read_just_then(home, monkeypatch):
    """It was noted as put back before the title was sure to be queued, and stayed away for good."""
    track = home.film(1).with_name("Film 1.zxx.srt")
    track.unlink()
    real = home.svc.enqueue_if_current
    monkeypatch.setattr(home.svc, "enqueue_if_current", lambda item, trigger: False)  # (a scan has replaced the item)
    appmod.run_scheduled(home.store, home.svc)
    monkeypatch.setattr(home.svc, "enqueue_if_current", real)
    home.day()
    assert track.is_file()
    track.unlink()
    home.day()
    assert not track.exists()  # deleted a second time: not wanted


def test_facts_hidden_here_do_not_keep_a_title_nobody_has_facts_for_busy(home, monkeypatch):
    home.store.save_layer("movies/tt0000001", {"hidden": ["a"]})
    del home.repo.bundles["movies/tt0000001"]
    home.svc.forget_community(None)
    for _ in range(2):
        home.day()
    seen = _reads(home, monkeypatch)
    assert home.state(1)["status"] == "missing" and appmod.run_scheduled(home.store, home.svc) == [] and seen == []


def test_a_video_renamed_while_its_files_are_written_keeps_them_known(home, monkeypatch):
    """Radarr renamed the video and our files a moment before the new ones were written: written under the old name,
    they took the record of the renamed ones with them, which then stayed for good."""
    video, svc = home.film(1), home.svc
    renamed = video.with_name("Film 1 - 4K.mkv")

    def rename(*_):  # called just before the files are written
        if video.exists():
            for old in sorted(video.parent.iterdir(), key=lambda p: p != video):
                rest = old.name[len("Film 1"):].replace(".zxx", "").replace(".mis", ".2")
                old.rename(old.with_name("Film 1 - 4K" + rest))
    monkeypatch.setattr(svc, "_take_over", rename)
    home.repo.bundles["movies/tt0000001"]["notes"][0]["text"] = "Another fact."
    svc.forget_community(None)
    home.day()
    monkeypatch.undo()
    for _ in range(2):
        home.day()
    assert renamed.is_file()
    assert sorted(p.name for p in video.parent.iterdir()) == [
        "Film 1 - 4K.en.srt", "Film 1 - 4K.mis.srt", "Film 1 - 4K.mkv", "Film 1 - 4K.zxx.srt"]


def test_a_container_started_again_during_setup_still_offers_the_facts(home):
    """Setup names a folder it can't write to, and what helps is outside its pages: the container is started again with
    another user. The page, still open, went on with an empty library and offered no facts at the end."""
    home.store.update_settings(setup_complete=False)
    home.restart()
    assert not home.svc.items
    assert home.c.get("/api/ui/setup/trouble").json() == {"trouble": None}
    assert home.c.get("/api/ui/items?limit=6").json()["matching"] == 2
    assert home.c.get("/api/ui/community-matches?suggest=true").json()["suggestions"]
    home.store.update_settings(media_folders=[])  # nothing chosen yet: nothing is read
    home.svc.items.clear()
    assert home.c.get("/api/ui/items?limit=6").json()["matching"] == 0


@pytest.mark.parametrize("name, said", [
    ("Film.1.2001.1080p.BluRay.srt", True), ("English.srt", True), ("film-one-eng.srt", True), ("Film 1 (2001).en.ass", True),
    ("Film.1.2001.spa.srt", False), ("Spanish.srt", False), ("Film.1.2001.forced.srt", False), ("._Film.1.srt", False)])
def test_a_subtitle_file_under_another_name_is_pointed_out(home, name, said):
    """"Add an .srt next to it" was all it said, to someone who had put one there as it was downloaded."""
    video = home.film(1)
    video.with_name("Film 1.en.srt").rename(video.with_name(name))
    home.svc.enqueue(next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1")), "manual")
    home.idle()
    message = home.state(1)["message"]
    assert home.state(1)["status"] == "no-subs"
    if said:
        assert f"{name} is in the same folder" in message and f"rename it to Film 1.en.{name.rsplit('.', 1)[1]}." in message
        video.with_name(name).rename(video.with_name("Film 1.en.srt"))
        home.day()
        assert home.state(1)["status"] == "ready"
    else:
        assert "same folder" not in message


def test_only_the_same_episode_is_pointed_out_in_a_season_folder(tmp_path):
    for n in (1, 2):
        (tmp_path / f"Show - S01E0{n}.mkv").write_bytes(b"v")
    (tmp_path / "show.s01e02.web.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHi.\n")
    (tmp_path / "Show - S01E01.fr.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nSalut.\n")
    assert media.named_otherwise(tmp_path / "Show - S01E01.mkv") is None
    assert media.named_otherwise(tmp_path / "Show - S01E02.mkv") == tmp_path / "show.s01e02.web.srt"


@pytest.mark.parametrize("number", ["1e999", "-1e999", "NaN", "1" + "0" * 400])
def test_a_number_without_end_in_the_settings_file_doesnt_stop_the_server(tmp_path, number):
    (tmp_path / "settings.json").write_text('{"max_notes": %s, "plex_token": "keep-me"}' % number)
    st = Store(tmp_path)
    assert (st.settings.max_notes, st.settings.plex_token) == (40, "keep-me")


@pytest.mark.parametrize("same_first", [False, True])
def test_a_moved_folder_keeps_its_files_ours_when_another_copy_takes_its_place(home, same_first):
    """The film's folder moved, and Radarr saved another copy where it was, before anyone looked."""
    old = home.film(1).parent
    moved = old.rename(old.with_name(old.name + " moved"))
    shutil.copytree(moved, old, ignore=lambda _, names: [n for n in names if ".zxx." in n or ".mis." in n])
    if same_first:  # the copy gets the very same files, and others later, while the moved folder is still unread
        home.svc.rerender_all()
    home.repo.bundles["movies/tt0000001"]["notes"][0]["text"] = "Corrected."
    home.svc.forget_community(None)
    if same_first:
        home.svc.rerender_all()
    home.day()
    assert [i["state"]["status"] for i in home.c.get("/api/ui/items").json()["items"]] == ["ready"] * len(home.svc.items)
    for folder in (old, moved):
        assert "Corrected." in (folder / "Film 1.zxx.srt").read_text(encoding="utf-8")


def test_an_edit_saved_while_its_title_leaves_the_library_is_kept_and_said(home, monkeypatch):
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
    detail = home.c.get(f"/api/ui/items/{key}").json()
    detail["track"]["notes"][0]["text"] = "My own fact."
    send = home.svc.send

    def gone(*a, **k):
        home.svc.items = {k: v for k, v in home.svc.items.items() if k != key}
        return send(*a, **k)
    monkeypatch.setattr(home.svc, "send", gone)
    r = home.c.put(f"/api/ui/items/{key}/track?rev={detail.get('track_rev', '')}", json=detail["track"])
    assert r.status_code == 200 and "saved" in r.json()["warning"]
    assert "My own fact." in json.dumps(home.store.load_track("movies/tt0000001"))


def test_a_copy_written_while_the_collections_changed_and_went_silent_is_written_again(home, monkeypatch):
    """The first copy's file had every fact; the second one's was made after a change in Settings had emptied what was
    known, with one collection out of reach. The title counted as up to date."""
    video = home.film(1)
    shutil.copy(video, video.with_name("Film 1 - 4K.mkv"))
    shutil.copy(video.parent / "Film 1.en.srt", video.parent / "Film 1 - 4K.en.srt")
    extra = Repo()
    extra.bundles = {"movies/tt0000001": dict(extra.bundles["movies/tt0000001"], official=["b"], notes=[
        dict(_note("b", "From the other collection."), start_ms=60_000, anchor={"text": "Goodbye."})])}
    main = home.repo.handler
    home.svc.http_transport = httpx.MockTransport(lambda r: extra.handler(r) if "/other/" in r.url.path else main(r))
    home.set(notes_level="maximalist", notes_set="all", community_extra=[
        {"name": "other", "repo": "x/other", "url": "https://raw.githubusercontent.com/x/other/dist", "enabled": True}])
    home.day()
    files = [video.parent / f"{stem}.zxx.srt" for stem in ("Film 1", "Film 1 - 4K")]
    whole = [f.read_text(encoding="utf-8") for f in files]
    assert all("other collection" in t and "about film 1" in t for t in whole)

    write, wrote = home.svc.write_sidecar, []

    def once(*a, **k):
        done = write(*a, **k)
        if not wrote:
            home.repo.down = True
            home.svc.forget_community(None)
        wrote.append(a[0])
        return done
    monkeypatch.setattr(home.svc, "write_sidecar", once)
    key = next(k for k, i in home.svc.items.items() if i.title.startswith("Film 1"))
    home.svc._rerender(key, home.svc.items[key], vars(home.store.settings).copy())
    assert len(wrote) == 2
    home.repo.down = False
    home.svc.forget_community(None)
    home.day()
    assert [f.read_text(encoding="utf-8") for f in files] == whole
