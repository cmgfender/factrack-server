"""The power goes while facts are being written. What wasn't on the disk yet can come back empty or cut off, and a file
of ours then looked edited by hand, or like someone else's: it was never written again."""

import errno
import os
import time
from pathlib import Path

import pytest

import factrack.track as track_mod
from factrack.config import Store
from factrack.service import Service
from test_production import _sidecar_setup


def test_each_step_is_on_the_disk_before_the_next(tmp_path, monkeypatch):
    store, svc, video, track = _sidecar_setup(tmp_path)
    flushed, unsafe, order = set(), [], []
    fsync, replace, link = os.fsync, os.replace, os.link

    def named(what):
        def do(a, b, *rest, **how):
            (order.append(Path(b).name) if str(a) in flushed else unsafe.append(str(b)))
            return what(a, b, *rest, **how)
        return do

    def flush(fd):
        if os.fstat(fd).st_size:  # (a flush before the words are handed over puts an empty file on the disk)
            flushed.add(os.readlink(f"/proc/self/fd/{fd}"))
        return fsync(fd)
    monkeypatch.setattr(os, "fsync", flush)
    monkeypatch.setattr(os, "replace", named(replace))
    monkeypatch.setattr(os, "link", named(link))
    out, receipt = video.with_name("first.zxx.srt"), svc._receipt(video.with_name("first.zxx.srt"))
    svc.write_sidecar(video, track, [])
    assert order == [receipt.name, out.name]  # the record first: a file without one is refused
    order.clear()
    store.update_settings(sub_prefix="NEW ")
    order.clear()
    svc.write_sidecar(video, track, [])
    assert order == [receipt.name, out.name, receipt.name] and not unsafe


@pytest.mark.parametrize("left", ["", "4f2a90", "\0" * 64], ids=["empty", "cut off", "zeros"])
def test_a_record_that_never_reached_the_disk_is_no_record(tmp_path, left):
    store, svc, video, track = _sidecar_setup(tmp_path)
    out, _ = svc.write_sidecar(video, track, [])
    svc._receipt(out).write_text(left)
    svc = Service(store)
    svc.write_sidecar(video, track, [])  # it said "edited by hand"
    assert svc._owned(out) and svc._receipt(out).read_text().strip() != left


def test_an_edited_file_is_still_protected(tmp_path):
    store, svc, video, track = _sidecar_setup(tmp_path)
    out, _ = svc.write_sidecar(video, track, [])
    out.write_text(out.read_text() + "\nMy own line\n")
    with pytest.raises(FileExistsError, match="edited by hand"):
        svc.write_sidecar(video, track, [])
    assert "My own line" in out.read_text()


@pytest.mark.parametrize("links", [True, False], ids=["hard links", "no hard links"])
def test_dialogue_that_appears_meanwhile_is_never_written_over(tmp_path, monkeypatch, links):
    """Bazarr may save a file under the same name between the look and the write."""
    store, svc, video, track = _sidecar_setup(tmp_path)
    out = video.with_name("first.zxx.srt")
    real = track_mod.write_replacing
    if not links:  # exFAT, many network shares
        monkeypatch.setattr(os, "link", lambda *a, **k: (_ for _ in ()).throw(OSError(errno.EPERM, "Operation not permitted")))

    def meanwhile(path, text, **how):
        if path == out:
            out.write_text("Dialogue")
        return real(path, text, **how)
    monkeypatch.setattr("factrack.service.write_replacing", meanwhile)
    with pytest.raises(FileExistsError):
        svc.write_sidecar(video, track, [])
    assert out.read_text() == "Dialogue" and not svc._noted(out)
    monkeypatch.setattr("factrack.service.write_replacing", real)
    out.unlink()
    svc.write_sidecar(video, track, [])
    assert "A fact" in out.read_text() and svc._owned(out)
    assert not list(tmp_path.rglob("*.tmp"))


def test_a_drive_that_cannot_flush_is_written_to_anyway(tmp_path, monkeypatch):
    store, svc, video, track = _sidecar_setup(tmp_path)

    def refuse(code):
        def fsync(fd):
            raise OSError(code, os.strerror(code))
        return fsync
    monkeypatch.setattr(os, "fsync", refuse(errno.EINVAL))
    out, _ = svc.write_sidecar(video, track, [])
    assert "A fact" in out.read_text()
    out.unlink()
    monkeypatch.setattr(os, "fsync", refuse(errno.ENOSPC))  # a network share says only now that it is full
    with pytest.raises(OSError):
        svc.write_sidecar(video, track, [])
    assert not out.exists() and not list(tmp_path.rglob("*.tmp"))


def test_unfinished_files_are_cleared_away_but_not_one_being_written(tmp_path):
    store, svc, video, track = _sidecar_setup(tmp_path)
    root = store.root
    (root / "sidecars").mkdir(exist_ok=True)
    names = [root / ".settings.json.41.140353.tmp", root / "sidecars" / f".factrack-{'0' * 24}.tmp",
             root / "tracks" / ".x.json.7.9.tmp", video.with_name(f".factrack-{'a' * 24}.tmp"),
             video.with_name(".factrack-write-test-0a1b2c")]
    fresh = [root / ".state.json.41.140353.tmp", video.with_name(f".factrack-{'b' * 24}.tmp")]
    theirs = [root / "notes.tmp", video.with_name(".film.tmp"), video.with_name("factrack-list.tmp")]
    for p in names + fresh + theirs:
        p.write_text("half")
        if p not in fresh:
            os.utime(p, (time.time() - 3600,) * 2)
    Service(Store(root)).write_sidecar(video, track, [])
    assert not any(p.exists() for p in names)
    assert all(p.exists() for p in fresh + theirs)


_RESTORE = """
import os, sys, zipfile
from dataclasses import asdict
from pathlib import Path
from factrack import backup
from factrack.config import Store
root, at = Path(sys.argv[1]), int(sys.argv[2])
store = Store(root)
files = backup.read((root.parent / "backup.zip").read_bytes())
moves, replace = [0], Path.replace
def cut(path, dest):
    if ".restore-" in str(path):
        moves[0] += 1
        if moves[0] == at:
            os._exit(9)
    return replace(path, dest)
Path.replace = cut
import json
backup.restore(store, files, backup.merged_settings(store.settings, json.loads(files["settings.json"]), True, lambda f: True))
"""


def _server(root, titles, words, level):
    from factrack.config import Store
    store = Store(root)
    store.STATE_WRITE_S = 0
    store.update_settings(setup_complete=True, notes_level=level)
    for t in titles:
        store.save_track(f"movies/tt{t}", {"title": words, "notes": []})
        store.set_state(str(t), status="ready", message=words)
    store.flush_state()
    return store


def _known(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*")
            if p.is_file() and p.name not in ("before-restore.zip",)}


def test_the_power_goes_out_while_a_backup_is_put_back(tmp_path):
    """At every single move: what was there is all there again, nothing of the backup is mixed in, and nothing is left."""
    import subprocess
    import sys

    from factrack import backup
    from factrack.config import Store
    (tmp_path / "backup.zip").write_bytes(backup.make(_server(tmp_path / "other", (1, 2, 3), "from the backup", "light")))
    cut = 0
    while True:
        root = tmp_path / f"config{cut}"
        _server(root, (2, 3, 4), "from before", "heavy")
        before = _known(root)
        done = subprocess.run([sys.executable, "-c", _RESTORE, str(root), str(cut + 1)]).returncode
        store = Store(root)
        assert not list(root.glob(".restore-*")), cut
        assert store.settings.setup_complete
        if not done:
            assert store.settings.notes_level == "light"
            break
        assert done == 9
        assert _known(root) == before, cut
        cut += 1
    assert cut > 10


def test_a_command_beside_the_server_leaves_a_restore_alone(tmp_path, monkeypatch):
    """factrack doctor opens the settings folder as well: it must not undo the restore that is under way."""
    from dataclasses import asdict

    from factrack import backup
    from factrack.config import Store
    files = backup.read(backup.make(_server(tmp_path / "other", (1, 2), "from the backup", "light")))
    store = _server(tmp_path / "config", (2,), "from before", "heavy")
    load = Store._load_settings

    def beside(self):
        monkeypatch.setattr(Store, "_load_settings", load)
        Store(self.root)
        return load(self)
    monkeypatch.setattr(Store, "_load_settings", beside)
    backup.restore(store, files, asdict(store.settings))
    assert store.load_track("movies/tt2")["title"] == store.load_track("movies/tt1")["title"] == "from the backup"
    assert not list(store.root.glob(".restore-*"))
