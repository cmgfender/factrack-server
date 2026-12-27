"""Can Factrack write its files here, and if not, what has to change? One place for those sentences: titles, the setup
pages and Check setup all give the same answer."""

from __future__ import annotations

import errno
import os
import uuid
from pathlib import Path

_BY_ITSELF = "Factrack then goes on by itself."

_DISK_TROUBLE = {
    errno.ENOSPC: "The disk is full: couldn't write to {where}. Free some space. " + _BY_ITSELF,
    errno.EDQUOT: "The disk quota is used up: couldn't write to {where}. Free some space. " + _BY_ITSELF,
    errno.EROFS: "{where} is read-only. Factrack writes a subtitle file next to each video: make the Media path "
                 "read/write (on Unraid, the template's Media path without :ro). " + _BY_ITSELF,
    errno.EACCES: "Factrack isn't allowed to write to {where}{owner} " + _BY_ITSELF,
    errno.EIO: "The disk holding {where} answered with an error (input/output error). The drive or its connection may "
               "be failing: check it, and that your backups are up to date. " + _BY_ITSELF,
    errno.ENAMETOOLONG: "A video's file name in {where} is too long to put a subtitle file beside it (a file name "
                        "can be at most 255 bytes, or 143 in an encrypted folder). Shorten the video's name, then press Get facts.",
}
_DISK_TROUBLE[errno.EPERM] = _DISK_TROUBLE[errno.EACCES]
ROOM = 1024 * 1024  # less than this free may be a full disk: a title's files take up to a few hundred kB


def _owner(folder: Path) -> str:
    """The numbers to set, when the folder is someone's: "give its user access" left people looking for which."""
    try:
        st, me = folder.stat(), os.getuid()
    except (OSError, AttributeError):  # (no user numbers on Windows)
        st = me = None
    if st is None or st.st_uid in (0, me):
        return ". Give its user (PUID/PGID, 99:100 on Unraid) write access to your media folders."
    return (f", which belongs to user {st.st_uid}, group {st.st_gid}. Start Factrack's container with PUID={st.st_uid} "
            f"and PGID={st.st_gid} (it runs as {me}:{os.getgid()} now), or give that user write access.")


def disk_trouble(e: BaseException) -> str | None:
    """The plain sentence for a full, read-only or forbidden folder, or None for any other error."""
    if not isinstance(e, OSError) or e.errno not in _DISK_TROUBLE:
        return None
    where = trouble_folder(e)
    return _DISK_TROUBLE[e.errno].format(where=where or "the media or settings folder",
                                         owner=_owner(where) if where else ".")


def trouble_folder(e: BaseException) -> Path | None:
    """The folder that couldn't be written to, for trouble that goes away without anything about the title changing."""
    if isinstance(e, OSError) and e.errno in _DISK_TROUBLE and e.filename:
        return Path(os.fsdecode(e.filename)).parent
    return None


def cannot_write(folder: Path, sure: bool = False) -> OSError | None:
    """Why no file can be written in this folder, or None when one can. A folder that looks closed or full is tried with
    a small file, removed at once; one that looks fine is tried only when `sure` is asked for."""
    probe = folder / f".factrack-write-test-{uuid.uuid4().hex[:6]}"
    try:
        fs = os.statvfs(folder) if hasattr(os, "statvfs") else None
        low = bool(fs and fs.f_blocks and fs.f_bavail * fs.f_frsize < ROOM)
        if not (sure or low) and os.access(folder, os.W_OK | os.X_OK):
            return None
        try:
            probe.write_bytes(b"\n" * (ROOM // 4 if low else 1))
        finally:
            probe.unlink(missing_ok=True)
    except OSError as e:
        return e if e.filename else OSError(e.errno, e.strerror, str(probe))
    return None


def not_mounted(folder: str | Path) -> bool:
    """In the Docker image /media is always there, empty until a folder is mounted on it: the one step of the install
    that's easy to miss, and "0 titles" didn't say so."""
    p = Path(folder)
    try:
        if not Path("/.dockerenv").exists() and "container" not in os.environ:  # (Podman sets that one)
            return False
        return p.is_dir() and not any(p.iterdir()) and not any(os.path.ismount(q) for q in (p, *p.parents[:-1]))
    except OSError:
        return False


def mount_help(folder: str | Path) -> str:
    return (f"No folder of yours is mounted at {folder}, so Factrack can't see any videos. Start the container with your "
            f"media folder there: -v /path/to/your/media:{folder} (on Unraid, the template's Media path).")
