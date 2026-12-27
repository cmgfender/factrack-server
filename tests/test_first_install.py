"""What goes wrong in a first install, seen by installing the image as the README says: media that belongs to someone
else, read-only or not mounted, a full disk, and no internet while setup is finished. No network."""

import errno
import os

import pytest
from fastapi.testclient import TestClient

from factrack import doctor, writing
from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import Service
from factrack.web import app as web_module
from factrack.web.app import OWED, create_app, look_again, owed_facts


@pytest.fixture
def make(tmp_path, monkeypatch):
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, media_roots=[str(tmp_path / "media")])
    service = Service(store)
    (tmp_path / "media").mkdir()
    queued = []

    def enqueue(key, trigger="manual", from_ms=None):
        queued.append((key, trigger))
        store.set_state(key, status="queued", queued_by=trigger)
    monkeypatch.setattr(service, "enqueue", enqueue)
    service._ensure_worker = lambda: None

    def film(n):
        video = tmp_path / "media" / f"Film {n}" / f"Film {n}.mkv"
        video.parent.mkdir()
        video.touch()
        service.items[str(n)] = item = PlexItem(str(n), f"Film {n}", 2020, "movie", [str(video)],
                                                imdb=f"tt000000{n}", source="files")
        return item
    return store, service, queued, film


def closed(monkeypatch, folders, code=errno.EACCES):
    """These folders refuse files (the tests may run as root, who is allowed everything)."""
    real_access, real_write = os.access, type(next(iter(folders), None) or "").write_bytes

    def access(path, mode, **kw):
        return real_access(path, mode, **kw) if code == errno.ENOSPC or not any(str(f) == str(path) for f in folders) else False

    def write_bytes(self, data):
        if self.parent in folders:
            raise OSError(code, os.strerror(code), str(self))
        return real_write(self, data)
    monkeypatch.setattr(os, "access", access)
    monkeypatch.setattr(type(next(iter(folders))), "write_bytes", write_bytes)


# ---- the sentence says what to change ----

def test_someone_elses_folder_names_the_numbers_to_set(tmp_path, monkeypatch):
    monkeypatch.setattr(writing.os, "getuid", lambda: 99)
    monkeypatch.setattr(writing.os, "getgid", lambda: 100)
    folder = tmp_path / "Film"
    folder.mkdir()
    st = folder.stat()
    monkeypatch.setattr(type(folder), "stat", lambda self, **kw: os.stat_result((st.st_mode, 0, 0, 1, 1000, 1001, 0, 0, 0, 0)))
    said = writing.disk_trouble(PermissionError(errno.EACCES, "Permission denied", str(folder / "Film.zxx.srt")))
    assert "belongs to user 1000, group 1001" in said and "PUID=1000 and PGID=1001" in said and "99:100 now" in said


@pytest.mark.parametrize("owner", [0, 99])
def test_never_told_to_run_as_root_or_as_itself(tmp_path, monkeypatch, owner):
    monkeypatch.setattr(writing.os, "getuid", lambda: 99)
    st = tmp_path.stat()
    monkeypatch.setattr(type(tmp_path), "stat", lambda self, **kw: os.stat_result((st.st_mode, 0, 0, 1, owner, 100, 0, 0, 0, 0)))
    said = writing.disk_trouble(PermissionError(errno.EACCES, "Permission denied", str(tmp_path / "x.srt")))
    assert "PUID=" not in said and "write access" in said


def test_check_setup_and_the_setup_pages_say_it_too(make, monkeypatch, tmp_path):
    store, service, queued, film = make
    item = film(1)
    store.update_settings(media_folders=[str(tmp_path / "media")])
    client = TestClient(create_app(store, service))
    assert client.get("/api/ui/setup/trouble").json() == {"trouble": None}
    folder = service.local_video(item).parent
    closed(monkeypatch, {folder})
    assert str(folder) in client.get("/api/ui/setup/trouble").json()["trouble"]
    monkeypatch.setattr(service, "scan", lambda: 1)
    monkeypatch.setattr(service, "community_sources", lambda: [])
    check = next(c for c in doctor.run(service) if c["name"] == "Writing subtitles")
    assert check["status"] == "fail" and "isn't allowed to write" in check["fix"]


def test_nothing_mounted_at_the_media_folder(make, monkeypatch, tmp_path):
    store, service, queued, film = make
    root = tmp_path / "media"
    monkeypatch.setenv("container", "podman")
    assert writing.not_mounted(root) and "-v /path/to/your/media:" in service.write_trouble()
    monkeypatch.setattr(writing.os.path, "ismount", lambda p: str(p) == str(root))
    assert not writing.not_mounted(root)  # mounted and still empty: they know
    monkeypatch.undo()
    film(1)
    monkeypatch.setenv("container", "podman")
    assert not writing.not_mounted(root)


# ---- put right, the titles go on by themselves ----

def blocked(store, service, *items, by="community"):
    for it in items:
        store.set_state(it.rating_key, status="error", message="x", queued_by=by,
                        blocked=str(service.local_video(it).parent))


def test_titles_go_on_once_their_folder_can_be_written_to(make, monkeypatch):
    store, service, queued, film = make
    one, two = film(1), film(2)
    blocked(store, service, one, two)
    clock, seen = [1e9], {}
    with monkeypatch.context() as m:
        closed(m, {service.local_video(it).parent for it in (one, two)})
        assert look_again(store, service, seen, now=lambda: clock[0]) == []
    assert look_again(store, service, seen, now=lambda: clock[0]) == ["1", "2"]
    assert queued == [("1", "community"), ("2", "community")]
    # They fail again although a file can be made there: not every ten minutes for ever
    looks = []
    for _ in range(24):
        clock[0] += 600
        blocked(store, service, one, two)
        looks.append(bool(look_again(store, service, seen, now=lambda: clock[0])))
    assert 2 <= sum(looks) <= 5


def test_a_full_disk_is_tried_once_not_once_per_title(make, monkeypatch):
    store, service, queued, film = make
    items = [film(n) for n in range(1, 6)]
    blocked(store, service, *items, by="bulk")
    store.update_settings(auto_new_media=False)  # these were asked for: they aren't new titles
    tries = []
    with monkeypatch.context() as m:
        m.setattr(web_module, "cannot_write", lambda f, sure: tries.append(f) or OSError(errno.ENOSPC, "full"))
        assert look_again(store, service, {}) == [] and len(tries) == 1
    assert len(look_again(store, service, {})) == 5 and {t for _, t in queued} == {"bulk"}


def test_a_closed_folder_is_found_before_the_video_is_read(make, monkeypatch):
    store, service, queued, film = make
    item = film(1)
    monkeypatch.setattr(service, "_nothing_known", lambda key: False)
    monkeypatch.setattr(service, "file_dialogue", lambda *a, **k: pytest.fail("read the video"))
    closed(monkeypatch, {service.local_video(item).parent})
    st = service.process("1", trigger="community")
    assert st["status"] == "error" and "isn't allowed" in st["message"] and st["blocked"].endswith("Film 1")


# ---- "Add facts when I finish" without the community's list ----

def test_facts_asked_for_in_setup_come_once_the_list_can_be_read(make, monkeypatch):
    store, service, queued, film = make
    film(1), film(2)
    index = {"now": None}
    monkeypatch.setattr(service, "community_sources", lambda: [("Community", "http://c")])
    monkeypatch.setattr(service, "index_paths", lambda url: index["now"])
    client = TestClient(create_app(store, service))
    assert client.post("/api/ui/setup/finish?add_facts=true").json() == {"ok": True, "queued": 0}
    done = set()
    assert owed_facts(store, service, done) == [] and (store.root / OWED).is_file()
    index["now"] = {"movies/tt0000001"}
    assert owed_facts(store, service, done) == ["1"] and queued == [("1", "community")]
    assert not (store.root / OWED).exists() and owed_facts(store, service, done) == []


def test_also_for_files_still_being_looked_up_by_name(make, monkeypatch):
    store, service, queued, film = make
    late = film(1)
    late.imdb = None
    monkeypatch.setattr(service, "community_sources", lambda: [("Community", "http://c")])
    monkeypatch.setattr(service, "index_paths", lambda url: {"movies/tt0000001"})
    monkeypatch.setattr(service, "lookup_state", lambda it: "searching")
    done = set()
    assert owed_facts(store, service, done, asked=True) == [] and (store.root / OWED).is_file()
    late.imdb = "tt0000001"
    assert owed_facts(store, service, done) == ["1"] and not (store.root / OWED).exists()


def test_not_for_ever(make, monkeypatch):
    store, service, queued, film = make
    film(1)
    monkeypatch.setattr(service, "community_sources", lambda: [("Gone", "http://gone")])
    monkeypatch.setattr(service, "index_paths", lambda url: None)
    owed_facts(store, service, set(), asked=True)
    old = (store.root / OWED).stat().st_mtime - 3 * 86400
    os.utime(store.root / OWED, (old, old))
    assert owed_facts(store, service, set()) == [] and not (store.root / OWED).exists()
