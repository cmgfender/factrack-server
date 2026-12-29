"""Everything this server knows, in one file: settings, your facts, each title's status and which subtitle files are
Factrack's own. Not in it: the log and the cache, which are made again.

Without a password for it, a backup holds no sign-ins, keys or paired devices, so it is safe to keep anywhere.
"""
from __future__ import annotations

import io
import json
import logging
import os
import re
import shutil
import tempfile
import time
import zipfile
from dataclasses import asdict
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

from .addresses import shown
from .config import TRACK_KEY, Settings, Store, read_json
from .track import playable

log = logging.getLogger("factrack")

# In a restore's own folder: held while it runs, what it is moving, and "don't tidy this up"
BUSY, PLAN, KEEP = "busy", "plan.json", "KEEP.json"
FORMAT = "factrack-backup/1"
MAX_BYTES = 200 << 20         # the file as uploaded
MAX_OPEN_BYTES = 1 << 30      # and unpacked: a small file can unpack to fill a disk
MAX_FILES = 200_000
TOKENS = ("plex_token", "ai_api_key", "github_token", "jellyfin_token", "emby_token", "opensubtitles_api_key",
          "notify_url")
NEVER = ("ui_password_hash", "session_secret")   # the password stays the one this server has
AI = ("ai_provider", "ai_model", "ai_base_url", "ai_api_key", "ai_api_keys", "ai_profiles")
MEDIA = {"plex": ("plex_url", "plex_token", "plex_name", "plex_verify_tls", "libraries"),
         "jellyfin": ("jellyfin_url", "jellyfin_token", "jellyfin_user_id", "jellyfin_name", "jellyfin_libraries"),
         "emby": ("emby_url", "emby_token", "emby_user_id", "emby_name", "emby_libraries")}
_TRACK_FILE = re.compile(r"tracks/(?P<key>.+?)(\.json|\.layer|\.\d+\.bak)")
_EDITED = re.compile(r"edited-files/[^/\\\x00]{1,250}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


class BadBackup(ValueError):
    pass


class IncompleteRestore(OSError):
    """Some original files could not be put back automatically."""


def _without_passwords(settings: dict) -> dict:
    """An address can hold a password too: https://me:secret@notes.example.org"""
    out = {k: shown(v) if k.endswith("_url") and isinstance(v, str) else v for k, v in settings.items()}
    out["ai_base_url"] = shown(settings["ai_base_url"])
    out["ai_profiles"] = {k: {**p, "base_url": shown(str(p.get("base_url") or ""))} if isinstance(p, dict) else p
                          for k, p in settings["ai_profiles"].items()}
    out["community_extra"] = [{**e, "name": shown(str(e.get("name") or "")), "url": shown(str(e.get("url") or ""))}
                              for e in settings["community_extra"] if isinstance(e, dict)]
    return out


def make(store: Store, with_secrets: bool = False) -> bytes:
    store.flush_state()
    store.flush_lookups()
    buf = io.BytesIO()
    settings = asdict(store.settings)
    for k in NEVER:
        settings.pop(k, None)
    if not with_secrets:
        for k in (*TOKENS, "webhook_key", "client_id"):
            settings.pop(k, None)
        settings["ai_api_keys"] = {}
        settings = _without_passwords(settings)
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("factrack-backup.json", json.dumps({"format": FORMAT, "made": int(time.time()), "sign_ins": with_secrets}))
        z.writestr("settings.json", json.dumps(settings, ensure_ascii=False))
        # Absence used to mean both "empty here" and "preserve the destination".
        # Save explicit empty history so undoing a restore can clear imported
        # matches, usage and pairings. Ordinary backups still omit devices.
        defaults = {"state.json": b"{}", "usage.json": b"[]", "lookups.json": b"{}"}
        if with_secrets:
            defaults["devices.json"] = b'{"devices":[]}'
        for name, empty in defaults.items():
            try:
                data = (store.root / name).read_bytes()
            except FileNotFoundError:
                data = empty
            z.writestr(name, data)
        for p in [*sorted((store.root / "tracks").rglob("*")), *sorted((store.root / "edited-files").glob("*"))]:
            name = p.relative_to(store.root).as_posix()
            if not _allowed(name) or not p.is_file() or p.is_symlink():
                continue
            try:
                data = p.read_bytes()
                if name.startswith("tracks/") and not isinstance(json.loads(data), dict):
                    continue
                z.writestr(name, data)
            except (OSError, ValueError, RecursionError) as e:  # damaged, or a name that isn't text
                log.warning("Left out of the backup: %r (%s)", p.name, type(e).__name__)
        receipts = {}  # which subtitle files are ours: one small file each on disk, thousands in a big library
        for p in (store.root / "sidecars").glob("*"):
            if _DIGEST.fullmatch(p.name) and not p.is_symlink():
                try:
                    receipts[p.name] = p.read_text(encoding="ascii", errors="replace").split()[:3]
                except OSError:  # its subtitle file was removed just now
                    continue
        z.writestr("subtitle-files.json", json.dumps(receipts))
    return buf.getvalue()


def read(data: bytes) -> dict[str, bytes]:
    """The backup's files, checked: only the names a backup has, whole, and no bigger than a disk can take."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos = [i for i in z.infolist() if not i.is_dir()]
            if len(infos) > MAX_FILES or sum(i.file_size for i in infos) > MAX_OPEN_BYTES:
                raise BadBackup("This file unpacks to more than a Factrack backup can hold.")
            files = {}
            for i in infos:
                if not _allowed(i.filename):
                    raise BadBackup(f"This isn't a Factrack backup: it holds {i.filename[:80]!r}.")
                with z.open(i) as f:
                    files[i.filename] = f.read(i.file_size + 1)  # (the size a header claims isn't trusted)
                    if len(files[i.filename]) > i.file_size:
                        raise BadBackup("This backup is damaged.")
    except BadBackup:
        raise
    except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError, ValueError, EOFError) as e:
        raise BadBackup("This file isn't a Factrack backup, or it's damaged. Pick the .zip Factrack made.") from e
    head = _json(files, "factrack-backup.json", dict)
    if head.get("format") != FORMAT:
        raise BadBackup("This backup is from a newer version of Factrack. Update this server first."
                        if str(head.get("format") or "").startswith("factrack-backup/") else "This isn't a Factrack backup.")
    for name, kind in (("settings.json", dict), ("state.json", dict), ("usage.json", list), ("lookups.json", dict),
                       ("devices.json", dict), ("subtitle-files.json", dict)):
        if name in files or name == "settings.json":
            _json(files, name, kind)
    try:
        json.dumps(_json(files, "settings.json", dict), ensure_ascii=False).encode()
    except UnicodeEncodeError as e:  # it could never be saved again
        raise BadBackup("This backup is damaged (settings.json holds text that isn't text).") from e
    for name in [n for n in files if n.startswith("tracks/")]:
        if not _shows(_json(files, name, dict)):  # it failed every app that asked for the title
            del files[name]
            log.warning("Left out of the restore: %s holds damaged facts", name)
    return files


def _shows(track: dict) -> bool:
    notes = track.get("notes", [])  # (the file of what the owner hid and changed holds none)
    if not isinstance(notes, list) or not all(isinstance(n, dict) for n in notes):
        return False
    try:
        playable(track, "all", "heavy", "en")
        return True
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def _allowed(name: str) -> bool:
    if name in ("factrack-backup.json", "settings.json", "state.json", "usage.json", "lookups.json", "devices.json",
                "subtitle-files.json"):
        return True
    if m := _TRACK_FILE.fullmatch(name):
        return bool(TRACK_KEY.fullmatch(m["key"]))
    return bool(_EDITED.fullmatch(name)) and name.split("/")[1] not in (".", "..")


def _json(files: dict, name: str, kind: type):
    try:
        got = json.loads(files[name].decode("utf-8"))
    except (KeyError, ValueError, RecursionError) as e:
        raise BadBackup(f"This backup is damaged ({name} can't be read).") from e
    if not isinstance(got, kind):
        raise BadBackup(f"This backup is damaged ({name} isn't what it should be).")
    return got


def merged_settings(now: Settings, saved: dict, sign_ins: bool, inside) -> dict:
    """The settings after a restore. Keys and tokens are only ever used with the address they were saved for: a
    backup without them can't point a saved token at another server. `inside(path)`: is this folder one of those
    mounted into this container? The mounts themselves are the container's, never a file's."""
    current = asdict(now)
    new = {k: v for k, v in saved.items() if k in current and type(v) is type(current[k])}
    for k in (*NEVER, "media_roots"):
        new[k] = current[k]
    # Subtitle files written here since the backup stay ours: they are found by the names they were given, which can
    # be codes the backup never heard of (the ones in use until now among them).
    new["sub_names_used"] = current["sub_names_used"] or new.get("sub_names_used", False)
    new["sub_codes_past"] = list(dict.fromkeys(
        c for c in [*new.get("sub_codes_past", []), *current["sub_codes_past"], current["sub_lang"], current["sub_combined_lang"]]
        if isinstance(c, str)))[-12:]
    if not sign_ins:
        for k in (*TOKENS, "notify_kind", "webhook_key", "client_id"):
            new[k] = current[k]
        new["ai_api_keys"] = current["ai_api_keys"]
        # A collection's address that is here with its password goes on with it.
        here_now = {shown(e["url"]): e for e in current["community_extra"] if isinstance(e, dict) and isinstance(e.get("url"), str)}
        new["community_extra"] = [
            {**e, "url": here_now[e["url"]]["url"]}
            if isinstance(e, dict) and isinstance(e.get("url"), str) and e["url"] in here_now else e
            for e in new.get("community_extra", current["community_extra"])]
        if new.get("community_url") == shown(current["community_url"]):
            new["community_url"] = current["community_url"]
        if current["ai_api_key"] or current["ai_api_keys"]:
            new.update({k: current[k] for k in AI})
        if any(current[f"{k}_token"] for k in MEDIA) or current["media_folders"]:
            here = next(iter(now.sources()), None)
            if here not in MEDIA or saved.get(f"{here}_url") != current[f"{here}_url"]:
                for keys in MEDIA.values():
                    new.update({k: current[k] for k in keys})
                new.update({k: current[k] for k in ("media_profiles", "media_folders", "path_mappings")})
    new["media_folders"] = [f for f in new.get("media_folders", []) if isinstance(f, str) and inside(f)]
    new["path_mappings"] = {a: b for a, b in new.get("path_mappings", {}).items() if isinstance(b, str) and inside(b)}
    return {**current, **new}


def _stage(folder: Path, store: Store, files: dict[str, bytes], settings: dict) -> tuple[set[str], dict]:
    """Write every incoming file before changing anything in the live library."""
    staged = {n for n in files if n.startswith(("tracks/", "edited-files/"))
              or n in ("usage.json", "lookups.json", "devices.json")}
    for name in sorted(staged):
        _write(folder / name, files[name])
    if "devices.json" in staged:
        (folder / "devices.json").chmod(0o600)
    for name, digests in json.loads(files.get("subtitle-files.json", b"{}")).items():
        if (_DIGEST.fullmatch(name) and isinstance(digests, list) and digests
                and all(isinstance(d, str) and _DIGEST.fullmatch(d) for d in digests)
                and not _says_something(store.root / "sidecars" / name)):
            _write(folder / "sidecars" / name, "\n".join(digests[:3]).encode())
            staged.add("sidecars/" + name)
    state = read_json(files.get("state.json", b"{}"))
    for entry in state.values():  # what was being made then isn't now
        if isinstance(entry, dict) and entry.get("status") in ("queued", "working"):
            entry["status"] = entry.pop("before", None) or "new"
    store._write_text(folder / "state.json", json.dumps(state, ensure_ascii=False, separators=(",", ":")) + "\n")
    store._write_json(folder / "settings.json", settings, private=True)
    return staged, state


def restore(store: Store, files: dict[str, bytes], settings: dict) -> None:
    """Prepare a complete restore on the settings volume. Keep the previous files until the last rename succeeds."""
    root = store.root
    work = Path(tempfile.mkdtemp(prefix=".restore-", dir=root))
    incoming = work / "incoming"
    kept = root / "before-restore.zip"
    cleanup, busy = True, None
    try:
        busy = _hold(work / BUSY)
        incoming.mkdir()
        staged, state = _stage(incoming, store, files, settings)
        # A power interruption still has a separate recovery archive. A failed
        # preparation leaves even the previous recovery archive alone.
        archive = work / kept.name
        with open(os.open(archive, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(make(store, with_secrets=True))
            f.flush()
            os.fsync(f.fileno())
        # Use the same lock order as flush_state. An older, deferred state
        # write must never overtake a completed restore.
        with store._state_io, store._lock:
            obsolete = {p.relative_to(root).as_posix() for p in (root / "tracks").rglob("*")
                        if p.is_file() and _allowed(p.relative_to(root).as_posix())} - staged
            names = [*sorted(staged | obsolete), "state.json", "settings.json"]
            # Whole on the disk before anything moves, and with it what a start after a power cut needs (put_back).
            store._write_json(work / PLAN, {"names": names, "new": [n for n in names if not os.path.lexists(root / n)]})
            if hasattr(os, "sync"):
                os.sync()
            archive.replace(kept)
            changes = []
            try:
                for name in names:
                    dest = root / name
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    saved = None
                    if dest.is_file() or dest.is_symlink():
                        saved = work / "previous" / name
                        saved.parent.mkdir(parents=True, exist_ok=True)
                        dest.replace(saved)
                    elif dest.exists():
                        raise OSError(f"An existing folder or special file blocks {name}")
                    changes.append((dest, saved))
                    if name not in obsolete:
                        (incoming / name).replace(dest)
                loaded = store._load_settings()
                (work / PLAN).unlink()  # from here on it is done, whatever happens to the leftovers
            except Exception:
                for dest, saved in reversed(changes):
                    try:
                        if saved is not None:
                            saved.replace(dest)
                        else:
                            dest.unlink(missing_ok=True)
                    except OSError:
                        cleanup = False  # keep all remaining originals for recovery
                        log.exception("Could not undo restore of %s. Recovery files kept in %s", dest, work)
                if not cleanup:
                    (work / PLAN).replace(work / KEEP)  # it's for the owner to look at: no start tidies it up
                    raise IncompleteRestore("Restore stopped and some original files could not be put back. "
                                            f"Keep before-restore.zip and {work.name} in the settings folder. "
                                            "Check the server log before making further changes.")
                raise
            store.settings = loaded
            store.notify_revision += 1
            store._lookups, store._lookups_dirty = None, False
            store.load_state(state)
            store._state_dirty = False
    finally:
        if busy is not None:
            os.close(busy)
        if cleanup:
            try:
                (work / PLAN).unlink(missing_ok=True)
                shutil.rmtree(work)
            except OSError as e:
                log.warning("Could not remove the temporary restore folder %s: %s", work, e)
    log.info("Restored a backup: %d track files, %d titles' status. What was here is kept in %s",
             sum(n.startswith("tracks/") for n in staged), len(store.state), kept)


def _hold(lock: Path) -> int | None:
    """A lock in a restore's folder while the restore runs: a command (factrack doctor) may open the same settings folder
    beside the server, and must not take it for one that was cut off. None when another program has it."""
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    if fcntl is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return None
        except OSError:  # a drive without locks
            pass
    return fd


def put_back(root: Path) -> None:
    """At the start: a restore the power went out on, or whose container was killed, left some files from the backup,
    some from before, and perhaps no settings at all, which looks like a server nobody has set up. Everything goes back
    to how it was before the restore, which can then be done again."""
    for work in root.glob(".restore-*"):
        if not work.is_dir() or work.is_symlink() or (work / KEEP).exists():
            continue
        plan, busy = work / PLAN, None
        try:
            if (busy := _hold(work / BUSY)) is None:
                continue
            if plan.exists():
                todo = json.loads(plan.read_text(encoding="utf-8"))
                for name in reversed(todo["names"]):
                    dest, saved = root / name, work / "previous" / name
                    if os.path.lexists(saved):
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        saved.replace(dest)
                    elif name in todo["new"] and not (work / "incoming" / name).exists():
                        dest.unlink(missing_ok=True)
                plan.unlink()
                log.warning("Restoring a backup was cut off when Factrack stopped. Everything is as it was before: "
                            "restore the backup again.")
            shutil.rmtree(work)
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.error("Couldn't put back what a restore that was cut off left in %s: %s. What was here before is also in "
                      "before-restore.zip.", work, e)
        finally:
            if busy is not None:
                os.close(busy)


def _says_something(receipt: Path) -> bool:
    """Is there a record here already? It is about the subtitle file as it is now. The backup's is about the file as it
    was then: put in its place, every file written since counted as edited by hand and was never written again."""
    try:
        return bool(receipt.read_bytes().strip(b"\0 \n"))
    except OSError:
        return False


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # The private staging folder is discarded in full if a write fails.
    path.write_bytes(data)
