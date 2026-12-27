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
import time
import zipfile
from dataclasses import asdict
from pathlib import Path

from .addresses import shown
from .config import TRACK_KEY, Settings, Store
from .track import playable

log = logging.getLogger("factrack")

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
        for name in ("state.json", "usage.json", "lookups.json", *(("devices.json",) if with_secrets else ())):
            try:
                z.writestr(name, (store.root / name).read_bytes())
            except FileNotFoundError:
                pass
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


def restore(store: Store, files: dict[str, bytes], settings: dict) -> None:
    """Put a checked backup in place of what's here, which is kept as before-restore.zip in the settings folder. The
    caller makes sure nothing is being made meanwhile."""
    kept = store.root / "before-restore.zip"
    tmp = kept.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with open(fd, "wb") as f:
        f.write(make(store, with_secrets=True))
    tmp.replace(kept)
    with store._lock:
        tracks = store.root / "tracks"
        wanted = {n for n in files if n.startswith("tracks/")}
        for name in sorted(wanted | {n for n in files if n.startswith("edited-files/")}):
            _write(store.root / name, files[name])
        for p in list(tracks.rglob("*")):
            if p.is_file() and "tracks/" + p.relative_to(tracks).as_posix() not in wanted:
                p.unlink()
        for name in ("usage.json", "lookups.json", "devices.json"):
            if name in files:
                _write(store.root / name, files[name])
        store._lookups = None
        folder = store.root / "sidecars"
        folder.mkdir(exist_ok=True)
        for name, digests in json.loads(files.get("subtitle-files.json", b"{}")).items():
            if (_DIGEST.fullmatch(name) and isinstance(digests, list) and digests
                    and all(isinstance(d, str) and _DIGEST.fullmatch(d) for d in digests)
                    and not _says_something(folder / name)):
                _write(folder / name, "\n".join(digests[:3]).encode())
        store._write_json(store.root / "settings.json", settings, private=True)
        store.settings = store._load_settings()
        state = json.loads(files.get("state.json", b"{}"))
        for entry in state.values():  # what was being made then isn't now
            if isinstance(entry, dict) and entry.get("status") in ("queued", "working"):
                entry["status"] = entry.pop("before", None) or "new"
        store.load_state(state)
        store._state_changed()
    log.info("Restored a backup: %d titles' facts, %d titles' status. What was here is kept in %s", len(wanted),
             len(store.state), kept)


def _says_something(receipt: Path) -> bool:
    """Is there a record here already? It is about the subtitle file as it is now. The backup's is about the file as it
    was then: put in its place, every file written since counted as edited by hand and was never written again."""
    try:
        return bool(receipt.read_bytes().strip(b"\0 \n"))
    except OSError:
        return False


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name[:200]}.restore")
    tmp.write_bytes(data)
    tmp.replace(path)
