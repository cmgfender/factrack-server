"""Poster art for the server's own pages, from where the owner's media already is: Plex, Jellyfin or Emby, or a picture
beside the video. Nothing is asked of any other service, and nothing is stored: the browser keeps what it has seen."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import httpx

from .jellyfin import KINDS
from .plex import MediaItem

log = logging.getLogger("factrack")

WIDTH, HEIGHT = 300, 450  # sharp at the largest size the pages show, on a high-density screen
MAX_BYTES = 12 * 1024 * 1024
RAW_MAX_BYTES = 2 * 1024 * 1024  # the most sent as it is; a larger picture that can't be made smaller gets the plain tile
TIMEOUT_S = 8
AT_ONCE = 4  # a scrolled Library asks for dozens: leave request threads for everything else
WAIT_S = 6
REST_S = 30  # a media server that didn't answer isn't asked again for this long
NAMES = ("poster", "folder", "cover", "movie", "show")
TYPES = (".jpg", ".jpeg", ".png", ".webp")
_SEASON = re.compile(r"(?:season|series|staffel|saison)[ ._-]*\d+|s\d{1,3}|specials", re.I)


class Busy(Exception):
    """The media server isn't answering just now, or enough posters are already being fetched."""


def kind_of(data: bytes) -> str | None:
    """The picture's type, from its first bytes. Only these are ever sent to a browser (never SVG, which can run scripts)."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def version(item: MediaItem) -> str | None:
    """Changes with the poster, so a browser can keep each one. None when the media server says there is none. Media
    folders aren't looked at here (a list of thousands of titles would read as many folders): theirs may turn out to
    have none."""
    ref = item.files[0] if item.source == "files" and item.files else item.extra.get("poster")
    return hashlib.sha256(os.fsencode(ref)).hexdigest()[:12] if isinstance(ref, str) and ref else None


def beside(item: MediaItem) -> Path | None:
    """A picture next to the video, by the names Plex, Jellyfin and Kodi use: Film-poster.jpg, poster.jpg, folder.jpg.
    An episode shows its show's. A media folder's own folder.jpg is not a title's poster."""
    if not item.files:
        return None
    video, root = Path(item.files[0]), item.extra.get("root") or ""
    top = Path(root) if root else None
    wanted: list[tuple[Path, str]] = []
    if item.kind == "episode":
        folder = video.parent
        if _SEASON.fullmatch(folder.name) and top is not None and folder != top:
            wanted += [(folder.parent, n) for n in NAMES if folder.parent != top]
        if folder != top:
            wanted += [(folder, n) for n in NAMES]
    else:
        wanted += [(video.parent, f"{video.stem}-poster"), (video.parent, video.stem)]
        if video.parent != top:
            wanted += [(video.parent, n) for n in NAMES]
    listed: dict[Path, dict[str, str]] = {}
    for folder, name in wanted:
        if folder not in listed:
            try:
                listed[folder] = {f.lower(): f for f in os.listdir(folder)}
            except OSError:
                listed[folder] = {}
        for ext in TYPES:
            found = listed[folder].get((name + ext).lower())
            if found and (folder / found).is_file():
                return folder / found
    return None


def _jpeg_width(data: bytes) -> int:
    """From the picture's own header; 0 when it isn't there."""
    at = 2
    while data[:2] == b"\xff\xd8" and at + 9 < len(data) and data[at] == 0xFF:
        if data[at + 1] in (0xC0, 0xC1, 0xC2):
            return int.from_bytes(data[at + 7:at + 9], "big")
        at += 2 + int.from_bytes(data[at + 2:at + 4], "big")
    return 0


def _fraction(data: bytes) -> list[str]:
    """Have ffmpeg read a large JPEG at a half, a quarter or an eighth of its size: a page of posters took a Raspberry Pi
    half a minute, nearly all of it to work out pixels that were then thrown away."""
    width, n = _jpeg_width(data), 0
    while n < 3 and width >> (n + 1) >= WIDTH * 3 // 2:
        n += 1
    return ["-lowres", str(n)] if n else []


def _small(path: Path) -> bytes | None:
    """The picture at the size the pages use. Artwork beside a video is often several megabytes."""
    if path.stat().st_size > MAX_BYTES:
        return None
    with path.open("rb") as f:
        data = f.read(MAX_BYTES + 1)
    if kind_of(data) is None:
        return None
    if len(data) > 100_000 and shutil.which("ffmpeg"):
        try:
            out = subprocess.run(["ffmpeg", "-v", "error", *_fraction(data), "-i", "pipe:0", "-vf",
                                  # bitexact: without it the PC image's small ffmpeg (no nasm) scrambled every colour
                                  f"scale='min({WIDTH},iw)':-2:flags=bicubic+bitexact",
                                  "-frames:v", "1", "-q:v", "4", "-c:v", "mjpeg", "-f", "image2pipe", "pipe:1"],
                                 input=data, capture_output=True, timeout=TIMEOUT_S).stdout
            if kind_of(out):
                return out
        except (OSError, subprocess.SubprocessError):
            pass
    # Not made smaller (no ffmpeg here, or a picture it can't read): a Library page of these was megabytes a title.
    return data if len(data) <= RAW_MAX_BYTES else None


def _get(client: httpx.Client, path: str, params: dict | None = None) -> bytes | None:
    """One picture from the media server, or None when it has none there."""
    with client.stream("GET", path, params=params, timeout=TIMEOUT_S) as r:
        # (401, 403: the sign-in ran out. That is not "this title has no picture", which browsers keep for a while:
        # posters stayed missing after signing in again.)
        if r.status_code in (401, 403, 408, 429) or r.status_code >= 500:
            r.raise_for_status()
        if r.status_code != 200:
            return None
        data = b""
        for chunk in r.iter_bytes():
            data += chunk
            if len(data) > MAX_BYTES:
                return None
    return data if kind_of(data) else None


class Posters:
    def __init__(self, service):
        self.service = service
        self._slots = threading.BoundedSemaphore(AT_ONCE)
        self._resting: dict[str, float] = {}

    def fetch(self, item: MediaItem) -> bytes | None:
        """The poster, or None when there is none. Raises Busy when it can't be had right now."""
        if version(item) is None:
            return None
        if time.monotonic() < self._resting.get(item.source, 0.0):
            raise Busy
        if not self._slots.acquire(timeout=WAIT_S):
            raise Busy
        try:
            if time.monotonic() < self._resting.get(item.source, 0.0):
                raise Busy  # it stopped answering while this one waited
            if item.source == "files":
                found = beside(item)
                return _small(found) if found else None
            return self._from_server(item)
        except httpx.TransportError as e:
            self._resting[item.source] = time.monotonic() + REST_S
            log.info("No posters for now: %s didn't answer (%s)", item.app, type(e).__name__)
            raise Busy from e
        except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError) as e:
            # (ValueError, InvalidURL: no media server address just now, as while its owner signs out or switches
            # to another one. Each poster on the page answered with a server error and a traceback in the log.)
            raise Busy from e
        finally:
            self._slots.release()

    def _from_server(self, item: MediaItem) -> bytes | None:
        ref = item.extra["poster"]
        if item.source in KINDS:
            srv = self.service.media_server(item.source)
            try:
                return _get(srv.client, f"{ref}&maxWidth={WIDTH}&quality=90")  # (ref ends in ?tag=…)
            finally:
                srv.client.close()
        srv = self.service.plex()
        try:
            try:
                small = _get(srv.client, "/photo/:/transcode",
                             {"url": ref, "width": WIDTH, "height": HEIGHT, "minSize": 1, "upscale": 0})
            except httpx.HTTPStatusError:
                small = None
            return small or _get(srv.client, ref)  # (a Plex server that can't resize still has the picture itself)
        finally:
            srv.client.close()
