"""Factrack web app: setup wizard, library, note review, settings, and the public REST API."""

from __future__ import annotations

import hashlib
import html
import ipaddress
import json
from urllib.parse import urlencode
import logging
import marshal
import os
import random
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath

import httpx
from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware
from fastapi.templating import Jinja2Templates

from . import apischema, auth
from .updates import HIGHLIGHTS

from .. import arrivals
from .. import backup as backup_mod
from .. import plex as plexmod
from .. import folders as folders_mod
from .. import jellyfin as jfmod
from .. import lookup as lookup_mod
from .. import media as media_mod
from ..llm import AI_DEFAULTS, ai_mismatch, explain as explain_ai_error, replacement_model
from ..config import TRACK_KEY, Store
from ..logs import version as _version
from ..addresses import own_machine, pasted, shown, tidy, trouble, unmasked, usable
from ..service import (CANT_SEE, NOT_KEPT, PICTURES_INSIDE, RESUMED, LibrarySelectionError, Service, count_unchecked,
                       friendly, listed_titles, media_trouble, title_row)
from ..writing import cannot_write, disk_trouble
from .. import client
from .. import highlights as highlights_mod
from ..client import identify as client_identify
from ..client import (CATEGORIES, CATEGORY_GROUPS, COMMUNITY_REPO, SOURCES, TS_ZERO, note_text,
                      expand_categories, fitting_cues, parse_srt, sync)
from ..compile import LEVELS, SETS
from ..fill import AMOUNTS, pick
from ..importer import SHARE_QUOTE_MAX, SHARE_URL_MAX, share_batches, share_note_url, share_proof
from ..posters import Busy, Posters, kind_of, version as poster_version
from ..render import to_srt, to_vtt
from ..sync import sync_track
from ..track import public_bundle, record_edits
from ..validate import validate_track

HERE = Path(__file__).parent
TOKEN_REFUSED = "GitHub no longer accepts the GitHub token saved here (it may have run out). Make a new one, or remove it."
TRY_AGAIN = "Try again in a minute."
LOCALHOST_HELP = ("In Docker or on Unraid, localhost is Factrack's own container. Use the address of the computer {0} runs "
                  "on, like http://192.168.1.10:{1}.")
LEVELS_DEFAULT = "medium"
MAX_DIALOGUE_BYTES = 5_000_000  # a feature film's dialogue is about 100 KB
MAX_FIT_CUES = 20_000  # a feature film has about 1,500 subtitle lines, a 4-hour cut about 4,000
# Any request body: a bundle is at most 16 MB (SPEC 12), and nothing the pages or apps send comes close. The fit endpoint
# and the sign-in page need no sign-in, so without a cap a stranger could fill the server's memory with one request.
MAX_BODY_BYTES = 16 << 20
RESCAN_EVERY_S = 30  # with no titles found, look again this often at most (ensure_scanned)
SCAN_PATIENCE_S = 20  # how long a request waits for a library reading already under way (ensure_scanned)
# settings that change what's in the subtitle files: changing one rewrites them for every title
RENDER_KEYS = Service.LOOK
log = logging.getLogger("factrack")



class _CachedStatic(StaticFiles):
    """Icons, styles and scripts: the browser keeps them for an hour. Pages link the styles and scripts with
    ?v=<their contents>, so an update still loads the new ones straight away."""
    async def get_response(self, path, scope):
        r = await super().get_response(path, scope)
        if r.status_code in (200, 304):
            r.headers["Cache-Control"] = "public, max-age=3600"
        return r


_BASE_RE = re.compile(r"^(/[A-Za-z0-9._~-]+)+$")


def base_path(raw: str | None = None) -> str:
    """The sub-path the pages are served under behind a reverse proxy (FACTRACK_BASE_PATH, such as /factrack), or ""
    for a server at the root of its address. Anything that isn't a plain path is left out, with a warning."""
    raw = (os.environ.get("FACTRACK_BASE_PATH", "") if raw is None else raw).strip().rstrip("/")
    if raw and not raw.startswith("/"):
        raw = "/" + raw
    if raw and not _BASE_RE.match(raw):
        log.warning("FACTRACK_BASE_PATH %r isn't a plain path like /factrack, so it's ignored", raw)
        return ""
    return raw


class _BasePath:
    """Serves the app under a sub-path (example.com/factrack). Works whether the proxy passes the sub-path on or
    strips it: a request that still carries it has it taken off, so the app inside always sees its own paths. Links,
    redirects, the API docs and the pairing address add the sub-path back (BASE in create_app)."""

    # Browsers also ask for these conventional root URLs without following
    # the links in <head>. Reuse the static handlers, including their cache.
    _icons = {"/favicon.ico": "/static/favicon.png",
              "/apple-touch-icon.png": "/static/icon.png",
              "/apple-touch-icon-precomposed.png": "/static/icon.png"}

    def __init__(self, app, base: str):
        self.app, self.base = app, base

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            path = scope.get("path", "")
            if self.base and (path == self.base or path.startswith(self.base + "/")):
                path = path[len(self.base):] or "/"
            if scope.get("method") in ("GET", "HEAD"):
                path = self._icons.get(path, path)
            if path != scope["path"]:
                scope = {**scope, "path": path, "raw_path": path.encode()}
        return await self.app(scope, receive, send)


class _HeadAsGet:
    """HEAD answers like GET without the body, as HTTP expects: uptime monitors and some proxies check a server with
    HEAD /healthz, which FastAPI otherwise refuses (405) on every route but the static files."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") != "HEAD":
            return await self.app(scope, receive, send)

        done = False

        async def headers_only(message):
            nonlocal done
            if message["type"] != "http.response.body":
                return await send(message)
            if not done:
                done = True
                await send({"type": "http.response.body", "body": b"", "more_body": False})
            if message.get("more_body"):  # a video or a live feed: stop it now rather than read it all for nothing
                raise _HeadDone
        try:
            await self.app({**scope, "method": "GET"}, receive, headers_only)
        except _HeadDone:
            pass
        except BaseExceptionGroup as e:  # raised from inside a task group (the http middlewares)
            _, rest = e.split(_HeadDone)
            if rest is not None:
                raise


class _HeadDone(Exception):
    pass


class _BodyLimit:
    """Refuses a request body over its limit before anything reads it into memory: at once when Content-Length says
    so, otherwise as soon as more than that has arrived. The body is read here, up to the limit, and handed on."""

    def __init__(self, app, limit: int = MAX_BODY_BYTES):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") in ("GET", "HEAD", "OPTIONS"):
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        limit = MAX_DIALOGUE_BYTES if path.endswith("/fit") else backup_mod.MAX_BYTES if path.endswith("/api/ui/restore-backup") \
            else self.limit
        too_big = JSONResponse({"detail": f"That request is too big: send at most {limit // 1_000_000} MB."}, 413)
        length = dict(scope.get("headers") or []).get(b"content-length", b"").strip()
        if re.fullmatch(rb"[0-9]{1,18}", length) and int(length) > limit:
            return await too_big(scope, receive, send)
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return  # the client went away
            body += message.get("body", b"")
            if len(body) > limit:
                return await too_big(scope, receive, send)
            if not message.get("more_body"):
                break
        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


class _PageRules:
    """What a browser may do with an answer. Pages: run only the scripts this server put there (each answer has its own
    mark, `nonce`, on its script tags), ask only this server, and be shown inside no other site's page, where a hidden
    frame could borrow your clicks. FACTRACK_ALLOWED_FRAMES adds a dashboard's address. Everything else is read as the
    type it says it is."""

    def __init__(self, app):
        self.app = app
        self.frames = " ".join(["'self'", *auth.allowed_frames()])

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        nonce = secrets.token_urlsafe(16)
        scope.setdefault("state", {})["nonce"] = nonce

        async def ruled(message):
            if message["type"] == "http.response.start":
                had = {k.lower(): v for k, v in message.get("headers", [])}
                add = [(b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"same-origin")]
                if had.get(b"content-type", b"").startswith(b"text/html"):
                    add.append((b"content-security-policy", (
                        f"default-src 'self'; script-src 'self' 'nonce-{nonce}'; style-src 'self' 'unsafe-inline'; "
                        "img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'self'; "
                        f"frame-ancestors {self.frames}").encode()))
                    if self.frames == "'self'":
                        add.append((b"x-frame-options", b"SAMEORIGIN"))
                message = {**message, "headers": [*message.get("headers", []), *((k, v) for k, v in add if k not in had)]}
            await send(message)
        await self.app(scope, receive, ruled)


class _Unchanged:
    """An ETag on the facts and lists apps ask for again and again, and an empty 304 when theirs is still current: a
    phone that checks a title for new facts gets a few bytes instead of the whole track."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "GET" or not apischema.has_etag(scope.get("path", "")):
            return await self.app(scope, receive, send)
        start, body = None, bytearray()

        async def hold(message):
            nonlocal start
            if message["type"] == "http.response.start":
                start = message
                if message["status"] != 200:
                    await send(message)
                return
            if start is None or start["status"] != 200:
                return await send(message)
            body.extend(message.get("body", b""))
            if message.get("more_body"):
                return
            tag = b'W/"' + hashlib.sha256(body).hexdigest()[:24].encode() + b'"'  # weak: compressed on the way or not
            kept = [(k, v) for k, v in start["headers"] if k.lower() != b"etag"]
            theirs = dict(scope["headers"]).get(b"if-none-match", b"")
            if theirs.strip() == b"*" or tag[2:] in {t.strip().removeprefix(b"W/") for t in theirs.split(b",")}:
                kept = [(k, v) for k, v in kept if k.lower() not in (b"content-length", b"content-type")]
                await send({**start, "status": 304, "headers": kept + [(b"etag", tag), (b"cache-control", b"no-cache")]})
                return await send({"type": "http.response.body", "body": b""})
            if not any(k.lower() == b"cache-control" for k, _ in kept):
                kept.append((b"cache-control", b"private, no-cache"))  # keep it, and ask whether it changed
            await send({**start, "headers": kept + [(b"etag", tag)]})
            await send({"type": "http.response.body", "body": bytes(body)})
        await self.app(scope, receive, hold)


class _AppsOnlyCORS(CORSMiddleware):
    """Apps on other origins may read the public API (/api/v1), never the settings pages' API."""

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "") if scope["type"] == "http" else ""
        # What someone is watching is private: never readable by another site (SPEC 10.1).
        # Nor is the list of every video file you own (a page on any site could otherwise read it from a
        # browser on your network), or /match, which says one name at a time whether a file is here; native apps
        # don't use CORS, so they're unaffected.
        if scope["type"] == "http" and (not path.startswith(("/api/v1", "/.well-known/"))
                                        or path.startswith(("/api/v1/now-playing", "/api/v1/pair"))
                                        or path.rstrip("/") in ("/api/v1/media/files", "/api/v1/match")):
            return await self.app(scope, receive, send)
        return await super().__call__(scope, receive, send)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    try:
        yield
    finally:
        # A new server can reopen the settings folder before Python exits.
        # Save both batches on orderly shutdown, even if one disk write fails.
        store = app.state.store
        for name, flush in (("title status", store.flush_state), ("file matches", store.flush_lookups)):
            try:
                flush()
            except OSError as exc:
                log.error("Couldn't save %s while stopping Factrack: %s", name, exc)


def create_app(store: Store | None = None, service: Service | None = None, background: bool = True) -> FastAPI:
    store = store or Store()
    service = service or Service(store)
    if not store.settings.client_id:
        store.update_settings(client_id=plexmod.new_client_id())
    if not store.settings.webhook_key:  # the Plex webhook address carries this, so strangers can't trigger work
        import secrets as _secrets
        store.update_settings(webhook_key=_secrets.token_urlsafe(18))

    from .. import logs
    logs.setup(store)
    BASE = base_path()
    app = FastAPI(title="Factrack", version=_version(), docs_url=None, redoc_url=None, lifespan=_lifespan)
    app.state.store, app.state.service = store, service

    @app.exception_handler(OSError)
    async def couldnt_read_or_write(request: Request, exc: OSError):  # (as "disk_trouble" it hid the function of that name)
        """A full or read-only disk says so, instead of "Internal Server Error"."""
        import errno as _errno
        if exc.errno in (_errno.ENOSPC, _errno.EDQUOT):
            log.error("Disk full: %s", exc)
            return JSONResponse({"detail": "The disk is full, so that couldn't be saved. Free some space (on Unraid: "
                                           "the disk or pool holding appdata) and try again."}, 507)
        if exc.errno == _errno.EIO:
            log.error("Disk error: %s", exc)
            return JSONResponse({"detail": "The disk answered with an error (input/output error). The drive holding "
                                           "Factrack's settings or your media may be failing: check it, then try "
                                           "again."}, 500)
        if exc.errno in (_errno.EROFS, _errno.EACCES, _errno.EPERM):
            log.error("Can't write: %s", exc)
            return JSONResponse({"detail": f"Factrack isn't allowed to write there ({exc.strerror}). Check the "
                                           "Config and Media paths and their owner (PUID/PGID)."}, 500)
        if exc.errno in (_errno.ENOENT, _errno.ENOTDIR, _errno.ESTALE):  # (Radarr renaming the film's folder just now)
            log.warning("A file went away meanwhile: %s", exc)
            return JSONResponse({"detail": "A file or folder this needs was moved or renamed just now. Try again in a "
                                           "moment."}, 409)
        log.exception("Unexpected error", exc_info=exc)
        return JSONResponse({"detail": "Something went wrong. Settings › Download diagnostics, and send the file."}, 500)

    @app.middleware("http")
    async def signed_in(request: Request, call_next):
        """With a password set (Settings > Password), every page and settings call needs the sign-in cookie."""
        s = store.settings
        if s.ui_password_hash and not auth.is_open(request.scope["path"]):
            got = request.cookies.get(auth.COOKIE, "")
            if not auth.session_ok(got, s.ui_password_hash, s.session_secret):
                if request.method == "GET" and not request.url.path.startswith("/api/"):
                    from urllib.parse import quote
                    return RedirectResponse(BASE + "/login?next=" + quote(request.url.path), 303)
                return JSONResponse({"detail": "Sign in first."}, 401)
        return await call_next(request)

    @app.middleware("http")
    async def known_address_only(request: Request, call_next):
        """With no password, the pages only answer at a home-network address. A web page that points its own domain at
        this server (DNS rebinding) would otherwise count as "this site" and could read and change settings.
        Apps (/api/v1) and the health check answer at any address; a password lifts the limit (the sign-in cookie
        can't be borrowed by another domain)."""
        path = request.url.path
        if not store.settings.ui_password_hash and not path.startswith(("/api/v1/", "/healthz", "/static/", "/.well-known/")):
            names = [request.headers.get("host") or ""] + ([request.headers["x-forwarded-host"]]
                                                           if request.headers.get("x-forwarded-host") else [])
            if not all(auth.host_is_local(n.split(",")[0]) for n in names):
                log.warning("Refused %s %s at address %s", request.method, path, ", ".join(names))
                msg = ("Factrack's pages only open at a home-network address (like 192.168.1.20:8642 or tower.local) "
                       "until you set a password. To use this address, set a password from a home-network address first, "
                       "or add FACTRACK_ALLOWED_HOSTS=" + (names[-1].split(":")[0] or "your.domain") + " to the container's settings.")
                if request.method == "GET" and not path.startswith("/api/"):
                    return HTMLResponse(f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                                        f"<title>Factrack</title><body style='font:16px system-ui;max-width:640px;margin:40px auto;padding:0 16px'>"
                                        f"<h1>This address isn't allowed yet</h1><p>{html.escape(msg)}</p>", 403)
                return JSONResponse({"detail": msg}, 403)
        return await call_next(request)

    @app.middleware("http")
    async def same_site_only(request: Request, call_next):
        """Another web site open in your browser must not be able to press buttons here (spend AI credits, change
        where your Plex token or AI key is sent). Browsers say where a request comes from; Plex's webhook and
        apps send no Origin, so they're unaffected."""
        # /fit only computes (nothing is saved or spent), so web players on other sites may call it (SPEC 10).
        if request.method not in ("GET", "HEAD", "OPTIONS") and not (
                request.url.path.startswith("/api/v1/tracks/") and request.url.path.endswith("/fit")):
            origin = request.headers.get("origin") or request.headers.get("referer")
            if origin and origin != "null":
                from urllib.parse import urlsplit
                ours = {(request.headers.get("host") or "").lower()}
                fwd = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip().lower()
                if fwd and auth.host_is_local(next(iter(ours))) and fwd.split(":")[0] in auth.allowed_hosts():
                    ours.add(fwd)  # behind your own proxy (its name is in FACTRACK_ALLOWED_HOSTS): count its name too
                try:
                    theirs = urlsplit(origin).netloc.lower()
                except ValueError:  # "http://[": no browser sends that, and it was a server error
                    theirs = None
                # Many reverse proxies pass on another Host than the one in the address bar (its port left out, or the
                # container's own name): pages opened and every change was refused. Over https the browser itself
                # says whether the page and this address are one site, which no page can fake.
                if theirs not in ours and request.headers.get("sec-fetch-site") != "same-origin":
                    log.warning("Refused %s %s from another site (%s, and this is %s)", request.method,
                                request.url.path, origin[:200], " or ".join(sorted(ours))[:200])
                    return JSONResponse({"detail": "Refused: this request came from another web site. If you open "
                                         "Factrack through a reverse proxy, have it pass on the address you typed "
                                         "(in nginx: proxy_set_header Host $http_host;)."}, 403)
                # A browser page at a domain pointed at this server (DNS rebinding) counts as "this site", and apps'
                # API needs no sign-in, so a browser may only ask it to do work (like spending AI credits) at a
                # home-network address or one listed in FACTRACK_ALLOWED_HOSTS. Apps send no Origin: unaffected.
                if request.url.path.startswith("/api/v1/") and not all(
                        auth.host_is_local(h.split(",")[0]) for h in ours if h):
                    log.warning("Refused %s %s from a browser at address %s", request.method, request.url.path,
                                ", ".join(h for h in ours if h))
                    return JSONResponse({"detail": "Refused: open Factrack at a home-network address, or add this "
                                                   "address to FACTRACK_ALLOWED_HOSTS."}, 403)
            elif origin == "null":
                return JSONResponse({"detail": "Refused: this request came from another web site."}, 403)
        return await call_next(request)

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        started = time.time()
        try:
            response = await call_next(request)
        except Exception:
            log.exception("%s %s failed", request.method, request.url.path)
            raise
        if response.status_code >= 500:
            log.warning("%s %s -> %s (%d ms)", request.method, request.url.path, response.status_code,
                        (time.time() - started) * 1000)
        return response

    from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
    from fastapi.exceptions import RequestValidationError

    @app.exception_handler(RequestValidationError)
    async def plain_bad_request(request: Request, exc: RequestValidationError):
        """SPEC 10: a bad value is a 400 with one sentence, e.g. "spoilers must be true or false"."""
        if not request.url.path.startswith("/api/v1"):
            try:
                return await request_validation_exception_handler(request, exc)
            except ValueError:
                # The usual answer quotes the body back, and a body that isn't UTF-8 text, or NaN, can't be quoted: it
                # was a server error with a traceback in the log, on the sign-in address too.
                return JSONResponse({"detail": "The request body must be JSON in UTF-8 text"}, 422)
        e = (exc.errors() or [{}])[0]
        name = str((e.get("loc") or ["", "value"])[-1])
        kind = {"bool_parsing": "true or false", "int_parsing": "a whole number", "float_parsing": "a number"}.get(
            e.get("type", ""), "in the right form")
        return JSONResponse({"detail": f"{name} must be {kind}"}, 400)

    @app.exception_handler(HTTPException)
    async def log_http_errors(request: Request, exc: HTTPException):
        if exc.status_code >= 400 and exc.status_code != 404:  # 404s are ordinary for apps asking about any title
            log.warning("%s %s -> %s: %s", request.method, request.url.path, exc.status_code, exc.detail)
        return await http_exception_handler(request, exc)

    @app.exception_handler(StarletteHTTPException)
    async def no_such_page(request: Request, exc: StarletteHTTPException):
        """An address typed wrong in a browser gets a page with the way back, not a line of JSON. Apps get the JSON."""
        if (exc.status_code == 404 and request.method == "GET" and "text/html" in request.headers.get("accept", "")
                and not request.url.path.startswith(("/api/", "/static/"))):
            return HTMLResponse(templates.get_template("missing.html").render(
                settings=store.settings.public(), version=_version(), request=request, page=True), status_code=404)
        return await http_exception_handler(request, exc)
    # Web players on any site may read the public API and send dialogue to /fit (it computes, never saves).
    app.add_middleware(_Unchanged)
    app.add_middleware(_AppsOnlyCORS, allow_origins=["*"], allow_methods=["GET", "POST"],
                       allow_headers=["Content-Type", "If-None-Match"], expose_headers=["ETag"])
    # Big lists (a Library of thousands of titles) go out compressed; a phone on Wi-Fi notices.
    app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=3)
    app.add_middleware(_BodyLimit)  # a body that's too big is refused before anything reads it
    app.add_middleware(_PageRules)
    app.add_middleware(_HeadAsGet)
    app.add_middleware(_BasePath, base=BASE)  # outermost: takes a reverse proxy's sub-path off first
    app.mount("/static", _CachedStatic(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals["base"] = BASE  # every page, including ones rendered without page()
    # What is in them, not the version: images of the main branch all carry the same one, so for an hour after an
    # update a new page ran with the old scripts.
    templates.env.globals["assets"] = hashlib.sha256(
        b"".join(p.read_bytes() for p in sorted((HERE / "static").glob("*.[cj]s*")))).hexdigest()[:12]

    def page(request: Request, name: str, **ctx):
        return templates.TemplateResponse(request, name, {"settings": store.settings.public(), "version": _version(),
                                                          "media_kind": (store.settings.sources() or [""])[0],
                                                          "media_label": _media_label(), **ctx})

    def _media_label() -> str:
        """The header's 'Plex: Tower', or every place the media is."""
        s = store.settings
        names = {"plex": s.plex_name, "jellyfin": s.jellyfin_name, "emby": s.emby_name}
        parts = [f"{plexmod.media_app(k)}: {names[k]}" if names.get(k) else plexmod.media_app(k) if k != "files"
                 else "Media folders" for k in s.sources()]
        return " · ".join(parts)

    def _visitor(request: Request) -> str:
        """Whose request this is, for limits counted per address. A reverse proxy on this machine or network
        (a private address) is every visitor's address at once, so the address it reports for the visitor counts
        instead: the last one in X-Forwarded-For, the one the proxy itself added. Anything else, and anyone
        reaching the server directly, counts as the address they connect from, so the header can't be used to
        pose as someone else. An IPv6 connection has billions of addresses of its own: it counts as one visitor."""
        def one(host: str) -> str:
            try:
                ip = ipaddress.ip_address(host.strip("[]"))
            except ValueError:
                return host
            if ip.version == 4 or ip.ipv4_mapped or not ip.is_global:
                return host
            return str(ipaddress.ip_network((int(ip), 64), strict=False))
        peer = request.client.host if request.client else ""
        last = (request.headers.get("x-forwarded-for") or "").split(",")[-1].strip()
        if not last:
            return one(peer)
        try:
            near = ipaddress.ip_address(peer)
            near = getattr(near, "ipv4_mapped", None) or near
            ipaddress.ip_address(last.strip("[]"))
        except ValueError:
            return one(peer)
        return f"{peer} for {one(last)}" if near.is_private or near.is_loopback or near.is_link_local else one(peer)

    scan_lock, last_scan_try = threading.Lock(), [float("-inf")]

    def library_chosen() -> bool:
        s = store.settings
        return any(k == "files" or (s.libraries if k == "plex" else getattr(s, f"{k}_libraries")) for k in s.sources())

    def ensure_scanned(wait: bool = True, patience: float | None = SCAN_PATIENCE_S):
        """Read the libraries on first use. With nothing found (the media server is off, or the library is empty)
        this is tried again at most every RESCAN_EVERY_S, by one request at a time: every app request used to
        start its own scan, so a few players polling could keep a slow or stopped Plex busy and tie up the server.
        wait=False: read them in the background instead, and don't wait for a reading already under way.
        patience: how long a request waits for a reading already under way (a big library after a start can take
        minutes) before it is answered 503 "try again", instead of holding one of the server's request threads
        and answering "not in your libraries" for a title that is. None: wait for it (background work).
        Also during setup, once the libraries are chosen: a container started again halfway, to put right the
        permissions or the folder that setup named, showed an empty library and offered no facts at the end."""
        if service.items or not (store.settings.setup_complete or library_chosen()):
            return
        if not wait:
            if not scan_lock.locked():
                threading.Thread(target=ensure_scanned, kwargs={"patience": None}, daemon=True, name="scan").start()
            return
        if not scan_lock.acquire(timeout=-1 if patience is None else patience):
            if service.items:
                return
            raise HTTPException(503, "Factrack is reading your libraries after a start. Try again in a moment.",
                                headers={"Retry-After": "10"})
        try:
            if service.items or time.monotonic() - last_scan_try[0] < RESCAN_EVERY_S:
                return
            last_scan_try[0] = time.monotonic()
            try:
                service.scan()
            except (httpx.HTTPError, OSError, ValueError) as e:
                log.warning("scan failed: %s", e)
        finally:
            scan_lock.release()

    # ---------------- pages ----------------
    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        if not store.settings.setup_complete:
            return RedirectResponse(BASE + "/setup")
        # Send the page immediately. The data requests wait for the shared scan.
        ensure_scanned(wait=False)
        return page(request, "library.html")

    @app.get("/setup", response_class=HTMLResponse)
    def setup(request: Request):
        return page(request, "setup.html", ai_defaults={k: v[0] for k, v in AI_DEFAULTS.items()})

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request):
        return page(request, "settings.html", highlights=HIGHLIGHTS, tautulli_data=arrivals.TAUTULLI)

    @app.get("/watch", response_class=HTMLResponse)
    def watch_page(request: Request):
        return page(request, "watch.html")

    @app.get("/api/docs", response_class=HTMLResponse, include_in_schema=False)
    def api_docs(request: Request):
        """The API's description, from this server alone: FastAPI's own page loads its viewer from the internet and
        stays blank without it. Open like the API itself, so someone not signed in sees no menu and no server name."""
        s = store.settings
        signed_in = not s.ui_password_hash or auth.session_ok(request.cookies.get(auth.COOKIE, ""), s.ui_password_hash,
                                                              s.session_secret)
        return page(request, "apidocs.html", nav="docs" if signed_in else "login")

    @app.get("/title/{key}", response_class=HTMLResponse)
    def title_page(request: Request, key: str):
        ensure_scanned()
        if key not in service.items:  # an old bookmark, or a title removed from Plex: a page, not a bare error
            return HTMLResponse(templates.get_template("missing.html").render(
                settings=store.settings.public(), version=_version(), request=request), status_code=404)
        return page(request, "title.html", key=key)

    # ---------------- UI API: settings ----------------
    @app.get("/api/ui/settings")
    def get_settings():
        # The schedule runs on the server's clock, which in Docker is often UTC: show it so the hour makes sense.
        return {**store.settings.public(), "server_clock": datetime.now().strftime("%H:%M")}

    @app.post("/api/ui/settings")
    def post_settings(changes: dict = Body(...)):
        for private in ("ui_password_hash", "session_secret", "webhook_key", "client_id", "plex_name", "notify_url", "notify_kind"):  # never set here
            changes.pop(private, None)
        for kind in jfmod.KINDS:  # the same rule for Jellyfin and Emby: only their own Connect sets them
            if any(changes.get(f"{kind}_{k}") for k in ("url", "token", "user_id")):
                raise HTTPException(400, f"Connect to {kind.title()} from Settings › Where your media is, not by "
                                    "changing its address here")
            for k in ("url", "token", "user_id", "name"):
                changes.pop(f"{kind}_{k}", None)
        if "media_folders" in changes:
            raise HTTPException(400, "Pick media folders from Settings › Where your media is")
        changes.pop("media_profiles", None)
        if any(k in changes for k in ("libraries", "jellyfin_libraries", "emby_libraries", "path_mappings")):
            raise HTTPException(400, "Choose libraries and folder mappings in Settings › Where your media is.")
        changes.pop("first_version", None)  # recorded when setup finishes
        changes.pop("file_matches", None)  # set by Fix match on a title page
        # Where media is mounted into the container is the fence for every folder this server lists or reads
        # (_inside_roots): set with the container, never from a page (["/"] would open the whole disk to browsing).
        changes.pop("media_roots", None)
        if changes.get("plex_url") or changes.get("plex_token"):
            # Only Connect (/api/ui/plex/connect) chooses the Plex server: it sends the saved token only to your own Plex.
            # Changing the address here would send that token to any address someone typed.
            raise HTTPException(400, "Connect to a Plex server from Settings › Plex, not by changing its address here")
        changes.pop("plex_url", None)  # a blank address must not disconnect the current server
        for secret, name in (("plex_token", "Plex token"), ("ai_api_key", "API key"), ("github_token", "GitHub token"),
                             ("opensubtitles_api_key", "OpenSubtitles API key")):
            if isinstance(changes.get(secret), str):
                changes[secret] = _pasted(changes[secret], name)
            if secret in changes and changes[secret] is None and secret in ("github_token", "opensubtitles_api_key"):
                changes[secret] = ""  # (taken away, not left alone)
            elif secret in changes and not changes[secret]:
                changes.pop(secret)  # blank means "keep what's saved"
        try:  # an address the page got without its password (Settings.public) comes back with it
            known = store.settings.addresses()
            chosen = str(changes.get("ai_provider", store.settings.ai_provider))
            profile, switched = store.settings.ai_profiles.get(chosen), chosen != store.settings.ai_provider
            first = {"community_url": store.settings.community_url,
                     "ai_base_url": profile.get("base_url") if switched and isinstance(profile, dict) else store.settings.ai_base_url}
            for k in ("ai_base_url", "community_url"):
                if k in changes:  # (two services behind one gateway look the same masked: the one it was shown for first)
                    changes[k] = unmasked(changes[k], [first[k], *known])
            if isinstance(changes.get("community_extra"), list):
                changes["community_extra"] = [
                    {**e, "url": unmasked(e.get("url"), known), "name": shown(e["name"]) if isinstance(e.get("name"), str) else e.get("name")}
                    if isinstance(e, dict) else e for e in changes["community_extra"]]
        except ValueError as e:
            raise HTTPException(400, str(e))
        pasted_key = changes.get("ai_api_key") or ""  # typed with this change, not a saved one brought back below
        if (changes.get("notes_level", LEVELS_DEFAULT) not in AMOUNTS or changes.get("notes_set", "official") not in SETS
                or changes.get("notes_source", "both") not in SOURCES):
            raise HTTPException(400, "Unknown level, set or source")
        if "notes_spoilers" in changes and not isinstance(changes["notes_spoilers"], bool):
            raise HTTPException(400, "notes_spoilers must be true or false")
        if "notes_categories" in changes:
            try:
                expand_categories(list(changes["notes_categories"] or []))
            except (TypeError, ValueError) as e:
                raise HTTPException(400, f"notes_categories: {e}" if isinstance(e, ValueError) else
                                    "notes_categories must be a list of names")
        if "schedule_every_h" in changes and changes["schedule_every_h"] not in SCHEDULE_STEPS:
            raise HTTPException(400, "Check every must be 1, 6, 12, 24 or 168 hours")
        if "schedule_hour" in changes and (not isinstance(changes["schedule_hour"], int)
                                           or not 0 <= changes["schedule_hour"] <= 23):
            raise HTTPException(400, "Start hour must be 0 to 23")
        if changes.get("ai_when", "new") not in ("new", "play", "ask"):
            raise HTTPException(400, "ai_when must be new, play or ask")
        for k in ("ai_daily_limit", "ai_monthly_limit"):
            if k in changes:
                value = changes[k]
                # Zero explicitly removes a limit. Never round a fraction or treat blank input as zero.
                if isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
                    try:
                        value = changes[k] = int(value.strip())
                    except ValueError:
                        raise HTTPException(400, "That limit is too large.")
                if isinstance(value, float) and value.is_integer():
                    value = changes[k] = int(value)
                if type(value) is not int or value < 0:
                    raise HTTPException(400, "Enter a whole number above zero, or enter 0 for no limit.")
        _check_settings(changes, store.settings)
        if "community_repo" in changes:  # a different community: its files and its note form move together
            repo = (changes["community_repo"] or "").strip().strip("/") or COMMUNITY_REPO
            if not _REPO.fullmatch(repo):
                raise HTTPException(400, "Community repository should look like owner/name")
            changes["community_repo"] = repo
            changes.setdefault("community_url", f"https://raw.githubusercontent.com/{repo}/dist")
        if "community_url" in changes:
            url = (changes["community_url"] or "").strip().rstrip("/")
            if url and not re.match(r"^https?://", url):
                raise HTTPException(400, "Community tracks URL should start with https://")
            if url and not usable(url):
                raise HTTPException(400, "Community tracks URL has a typo in it")
            changes["community_url"] = url or f"https://raw.githubusercontent.com/{store.settings.community_repo}/dist"
        if "community_extra" in changes:  # more note repositories, read after the default one
            extras = []
            for e in changes["community_extra"] or []:
                if not isinstance(e, dict) or any(not isinstance(e.get(k) or "", str) for k in ("repo", "url", "name")):
                    raise HTTPException(400, "community_extra must be a list of repositories")
                repo = (e.get("repo") or "").strip().strip("/")
                url = (e.get("url") or "").strip().rstrip("/")
                if repo and not _REPO.fullmatch(repo):
                    raise HTTPException(400, f"{repo!r} should look like owner/name")
                if url and not re.match(r"^https?://", url):
                    raise HTTPException(400, f"{url!r} should start with https://")
                if url and not usable(url):
                    raise HTTPException(400, f"{url!r} has a typo in it")
                if not (repo or url):
                    continue
                extras.append({"name": (e.get("name") or repo or shown(url)).strip(), "repo": repo,
                               "url": url or f"https://raw.githubusercontent.com/{repo}/dist",
                               "enabled": e.get("enabled", True) is not False})
            changes["community_extra"] = extras
        changes.pop("ai_api_keys", None), changes.pop("ai_profiles", None)  # kept by the server, not set directly
        provider = changes.get("ai_provider", store.settings.ai_provider)
        if provider not in AI_DEFAULTS:
            raise HTTPException(400, "AI provider must be none, anthropic, gemini, openai or ollama")
        if provider != store.settings.ai_provider:  # put the old provider's key and model away, bring the new one's back
            s = store.settings
            keys, profiles = dict(s.ai_api_keys), dict(s.ai_profiles)
            if s.ai_provider != "none":
                keys[s.ai_provider] = s.ai_api_key
                profiles[s.ai_provider] = {"model": s.ai_model, "base_url": s.ai_base_url}
            back = profiles.get(provider) or {"model": AI_DEFAULTS[provider][0], "base_url": AI_DEFAULTS[provider][1]}
            changes.setdefault("ai_model", back["model"])
            changes.setdefault("ai_base_url", back["base_url"])
            changes.setdefault("ai_api_key", keys.get(provider, ""))
            changes["ai_api_keys"], changes["ai_profiles"] = keys, profiles
        was = store.settings.ai_base_url if provider == store.settings.ai_provider else \
            (store.settings.ai_profiles.get(provider) or {}).get("base_url", AI_DEFAULTS[provider][1])
        if "ai_base_url" in changes and provider in ("openai", "ollama") and not pasted_key \
                and not _key_may_go(changes["ai_base_url"], was):
            # The saved AI key goes only where it went before, to OpenAI, or to your home network. A new address
            # elsewhere needs the key pasted with it, so nobody can send your key to their own server.
            changes["ai_api_key"] = ""
            changes["ai_api_keys"] = {k: v for k, v in changes.get("ai_api_keys", store.settings.ai_api_keys).items()
                                      if k != provider}
        if "ai_api_key" in changes and provider != "none" and changes["ai_api_key"]:
            changes["ai_api_keys"] = {**changes.get("ai_api_keys", store.settings.ai_api_keys), provider: changes["ai_api_key"]}
        if new := replacement_model(provider, changes.get("ai_model", store.settings.ai_model),
                                    changes.get("ai_base_url", store.settings.ai_base_url)):
            changes["ai_model"] = new  # a retired model would only fail: save its replacement instead
        # (which communities are read decides what a title shows as much as the display settings do: a title went
        # on saying "Showing 12 facts, from the community", and showing them, after the community was switched off)
        before = {k: getattr(store.settings, k) for k in RENDER_KEYS + ("community_url", "community_extra")}
        store.update_settings(**changes)
        if any(k.startswith("community_") for k in changes):
            service.forget_community(None)
        log.info("Settings changed: %s", ", ".join(
            f"{k}=(hidden)" if k in ("plex_token", "ai_api_key", "github_token", "ai_api_keys") else f"{k}={changes[k]!r}"
            for k in changes))
        if any(getattr(store.settings, k) != v for k, v in before.items()):
            threading.Thread(target=service.settings_changed, args=(before,), daemon=True).start()
        return store.settings.public()

    @app.post("/api/ui/notify")
    def set_notify(body: dict = Body(...)):
        """Save where notifications go once a test message has arrived there. An empty address turns them off; none at
        all tests the saved one."""
        from .. import notify
        s = store.settings
        if body.get("url") == "" and not body.get("token"):
            store.update_settings(notify_url="", notify_kind="")
            return {**store.settings.public(), "message": "Notifications are off."}
        kind = str(body.get("kind") or "")
        if kind and kind not in notify.KINDS:
            raise HTTPException(400, "kind must be one of " + ", ".join(notify.KINDS))
        try:
            given = {k: str(body.get(k) or "").strip() for k in ("url", "token", "to")}
            new = any(k in body for k in given)
            url = s.notify_url
            if new:  # (Telegram and Pushover have no address to ask for: address() says what is missing)
                url = (notify.address(kind or notify.kind_of(given["url"]), **given)
                       if any(given.values()) or kind in ("telegram", "pushover") else "")
        except ValueError as e:
            raise HTTPException(400, str(e))
        if not url:
            raise HTTPException(400, "Paste an address first.")
        kind = kind or ("" if new else s.notify_kind) or notify.kind_of(url)
        try:
            notify.send(url, kind, "test", "Factrack notifications work", "You'll hear here about new facts, and about "
                        "problems only you can fix.", transport=service.notifier.transport)
        except (httpx.HTTPError, ValueError, UnicodeError) as e:
            raise HTTPException(502, f"The test message didn't arrive: {notify.trouble(e, kind)}. Nothing was saved."
                                if new else f"The test message didn't arrive: {notify.trouble(e, kind)}.")
        store.update_settings(notify_url=url, notify_kind=kind)
        return {**store.settings.public(), "message": f"{notify.NAMES[kind]} took the test message."}

    # ---------------- UI API: Plex ----------------
    @app.post("/api/ui/plex/pin")
    def plex_pin():
        try:
            return plexmod.create_pin(store.settings.client_id, transport=service.plex_transport)
        except httpx.HTTPError as e:
            raise HTTPException(502, f"Couldn't get a sign-in code from plex.tv just now ({trouble(e)}). Try again in a minute.")

    @app.get("/api/ui/plex/pin/{pin_id}")
    def plex_pin_check(pin_id: int):
        """Polled every 2 s while the person signs in on plex.tv. A blip on the way keeps it waiting instead of
        ending the sign-in; only a code plex.tv no longer knows ends it."""
        try:
            token = plexmod.check_pin(store.settings.client_id, pin_id, transport=service.plex_transport)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                raise HTTPException(410, "That sign-in code ran out. Press Sign in with Plex again.")
            log.warning("plex.tv answered %s while waiting for sign-in", e.response.status_code)
            return {"done": False}
        except httpx.HTTPError as e:
            log.warning("Couldn't reach plex.tv while waiting for sign-in: %s", type(e).__name__)
            return {"done": False}
        if not token:
            return {"done": False}
        # A new sign-in may fail discovery or be abandoned. Keep a working server's
        # token until Connect confirms the selected server. Initial setup still allows
        # a manual address after discovery fails.
        if not store.settings.plex_url:
            store.update_settings(plex_token=token)
        try:
            return {"done": True, "servers": _servers(token)}
        except httpx.HTTPError as e:
            raise HTTPException(502, f"Signed in, but plex.tv didn't list your servers ({trouble(e)}). "
                                     "Try signing in again or enter the server address and token.")

    def _servers(token: str) -> list[dict]:
        servers = plexmod.list_servers(store.settings.client_id, token, transport=service.plex_transport)
        app.state.plex_choices = servers
        return [{"name": s["name"], "connections": s["connections"]} for s in servers]

    @app.get("/api/ui/plex/servers")
    def plex_servers():
        if not store.settings.plex_token:
            return []
        try:
            return _servers(store.settings.plex_token)
        except httpx.HTTPError as e:
            if isinstance(e, httpx.HTTPStatusError) and e.response.status_code in (401, 403):
                raise HTTPException(502, "plex.tv didn't accept Factrack's sign-in. Sign in with Plex again.")
            raise HTTPException(502, f"Couldn't get your servers from plex.tv just now ({trouble(e)}). Try again in a minute.")

    @app.post("/api/ui/plex/connect")
    def plex_connect(body: dict = Body(...)):
        """Try a server URL (or each URL in a list) and save the first that answers."""
        urls = body.get("urls") or [body.get("url")]
        if not isinstance(urls, list) or not all(isinstance(u, (str, type(None))) for u in urls):
            raise HTTPException(400, "urls must be a list of addresses")
        pasted = _pasted(body.get("token"), "Plex token")
        token = pasted or store.settings.plex_token
        if not pasted and "name" in body:
            # Display names can repeat. Match the addresses the user actually selected.
            addresses = {u.strip().rstrip("/") for u in urls if u and u.strip()}
            choices = [(s, {u.rstrip("/") for u in s["connections"]})
                       for s in getattr(app.state, "plex_choices", []) if s["name"] == body["name"]]
            matches = ([s for s, known in choices if addresses == known]
                       or [s for s, known in choices if addresses and addresses <= known])
            if len(matches) != 1:
                raise HTTPException(409, "Couldn't identify that Plex server. Sign in again or enter its address and token.")
            token = matches[0]["token"]
        if not token:
            raise HTTPException(400, "Sign in with Plex or paste a token first")
        errors, silent, refused = [], False, ""
        for url in [tidy(u) for u in urls if u and u.strip()]:
            if not usable(url):
                errors.append(f"{url} (not an address: it looks like http://192.168.1.10:32400)")
                continue
            if not pasted and not _token_may_go(url):
                # The saved Plex token only goes to your own Plex: an address plex.tv listed for your servers, the one
                # already saved, or one on your home network. Anything else needs the token pasted with it.
                errors.append(f"{url} (not one of your Plex server's addresses: paste the token to use it anyway)")
                continue
            px = plexmod.PlexServer(url, token, store.settings.client_id, transport=service.plex_transport,
                                    verify=False)
            try:
                ident = px.identity()
            except httpx.HTTPError as e:
                errors.append(f"{url} ({trouble(e)})")
                if isinstance(e, httpx.HTTPStatusError) and e.response.status_code in (401, 403):
                    refused = refused or url
                silent = silent or own_machine(url) and isinstance(e, httpx.TransportError)
                continue
            switched = _change_media("plex", server_id=ident.pop("machine_id", ""), plex_url=url,
                                     plex_token=token, plex_name=ident.get("name") or "")
            return {"ok": True, "url": url, **ident, **switched}
        if refused:  # it's there: the address is right and the token isn't
            raise HTTPException(502, f"Found Plex at {refused}, but it didn't accept "
                                + ("that token. Check it was copied whole, or use Sign in with Plex instead." if pasted
                                   else "Factrack's sign-in. Sign in with Plex again."))
        if not errors:
            raise HTTPException(400, "Enter your Plex server's address, such as http://192.168.1.10:32400")
        raise HTTPException(502, "Couldn't reach the server. Tried: " + "; ".join(errors) + (
            ". " + LOCALHOST_HELP.format("Plex", 32400) if silent else ""))

    def _token_may_go(url: str) -> bool:
        try:
            u = httpx.URL(url)
        except (httpx.InvalidURL, TypeError, ValueError):
            return False
        if u.scheme not in ("http", "https") or not u.host:
            return False
        host = u.host.lower().rstrip(".")
        if url.rstrip("/") == (store.settings.plex_url or "").rstrip("/"):
            return True
        if any(url.rstrip("/") == c.rstrip("/") for s in getattr(app.state, "plex_choices", [])
               for c in s["connections"]):
            return True
        try:
            ip = ipaddress.ip_address(host)
            return ip.is_private or ip.is_loopback or ip.is_link_local
        except ValueError:
            return host == "localhost" or "." not in host or host.endswith(auth.LOCAL_SUFFIXES)

    def _key_may_go(url: str, before: str) -> bool:
        """May the saved AI key be sent to `url`? Yes for the address it already goes to, OpenAI's, or one on your
        home network (Ollama, a local proxy)."""
        try:
            u, was = httpx.URL((url or "").strip()), httpx.URL((before or "").strip() or "https://api.openai.com/v1")
        except (httpx.InvalidURL, TypeError, ValueError):
            return False
        if not url.strip():  # back to the provider's own address
            return True
        host = (u.host or "").lower().rstrip(".")
        if (u.scheme, host, u.port) == (was.scheme, (was.host or "").lower().rstrip("."), was.port):
            return True
        if u.scheme == "https" and host == "api.openai.com":
            return True
        try:
            ip = ipaddress.ip_address(host)
            return ip.is_private or ip.is_loopback or ip.is_link_local
        except ValueError:
            return host == "localhost" or ("." not in host and bool(host)) or host.endswith(auth.LOCAL_SUFFIXES)

    @app.get("/api/ui/plex/libraries")
    def plex_libraries():
        revision = service.connection_revision
        if not store.settings.plex_url:
            raise HTTPException(400, "Connect to Plex first")
        try:
            libs = service.plex().libraries()
        except httpx.HTTPError as e:
            raise HTTPException(502, media_trouble("plex", e, TRY_AGAIN))
        for lib in libs:
            lib["selected"] = lib["key"] in store.settings.libraries
            lib["connection"] = revision
            lib["paths"] = _library_paths(lib, service.plex())
        return libs

    def _library_paths(lib: dict, server) -> list[dict]:
        """Each folder of a library as its media server names it, and as this container sees it."""
        maps, roots, samples, out = store.settings.path_mappings, store.settings.media_roots, None, []
        for loc in lib["locations"]:
            mapped = maps.get(loc)
            if not mapped:
                if samples is None:
                    try:
                        samples = server.sample_files(lib)
                    except (httpx.HTTPError, ValueError):  # its name has to do
                        samples = []
                mapped = plexmod.find_mapping(loc, samples, roots)
            out.append({"plex": loc, "local": mapped, "ok": bool(mapped and Path(mapped).is_dir())})
        return out

    def _save_libraries(kind: str, body: dict) -> dict:
        keys, paths = body.get("keys"), body.get("paths", [])
        if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k.strip() for k in keys):
            raise HTTPException(400, "Pick at least one library.")
        if not isinstance(paths, list):
            raise HTTPException(400, "Check the folder mappings and try again.")
        mappings = {}
        for pair in paths:
            if not isinstance(pair, dict):
                raise HTTPException(400, "Check the folder mappings and try again.")
            remote, local = pair.get("plex"), pair.get("local")
            if not isinstance(remote, str) or not remote.strip() or not isinstance(local, (str, type(None))):
                raise HTTPException(400, "Check the folder mappings and try again.")
            if not local:
                continue  # The server may not have a local mount for every library.
            if not Path(local).is_dir():
                raise HTTPException(400, "This folder doesn't exist inside the container: " + local)
            if remote in mappings and mappings[remote] != local:
                raise HTTPException(400, "Choose one local folder for each media server path.")
            mappings[remote] = local
        try:
            return {"items": service.select_libraries(kind, list(dict.fromkeys(keys)), mappings,
                                                       revision=body.get("connection"))}
        except LibrarySelectionError as e:
            raise HTTPException(409, str(e))
        except httpx.HTTPError as e:
            name = plexmod.media_app(kind)
            if isinstance(e, httpx.HTTPStatusError) and e.response.status_code in (401, 403):
                raise HTTPException(502, f"{name} denied access. Sign in again and retry the library selection.")
            if library := getattr(e, "library", None):
                raise HTTPException(502, f"{name} didn't list what's in {library}, so your selection wasn't saved. "
                                         f"Try again, or go on without {library} and add it later in Settings.")
            raise HTTPException(502, f"Couldn't read all selected libraries from {name}. "
                                     "Your selection wasn't saved. Check the connection and try again.")

    @app.post("/api/ui/plex/libraries")
    def save_libraries(body: dict = Body(...)):
        return _save_libraries("plex", body)

    @app.post("/api/ui/plex/disconnect")
    def plex_disconnect():
        _change_media("plex", disconnect=True)
        return _rescan_after_change()

    # ---------------- UI API: where the media is ----------------
    @app.get("/api/ui/media")
    def media_sources():
        """Every place this server reads titles from, for the setup page and Settings."""
        s = store.settings
        revision, loaded = service.connection_revision, service.index_loaded
        counts: dict[str, int] = {}
        for it in list(service.items.values()):
            counts[it.source] = counts.get(it.source, 0) + 1
        out = []
        for src in s.sources():
            name = (s.plex_name if src == "plex" else getattr(s, f"{src}_name", "") if src in jfmod.KINDS
                    else ", ".join(s.media_folders))
            selected = src == "files" or bool(s.libraries if src == "plex" else getattr(s, f"{src}_libraries"))
            error = service.scan_errors.get(src)
            reading = s.setup_complete and selected and not loaded and not counts and not error
            if reading:
                ensure_scanned(wait=False)
            out.append({"kind": src, "name": name or plexmod.media_app(src), "titles": counts.get(src, 0),
                        "reading": reading, "connection": revision, "experimental": src != "plex", "error": error})
        return {"sources": out, "media_roots": s.media_roots}

    def _change_media(kind: str, **updates) -> dict:
        try:
            replaced = service.change_media(kind, **updates)
        except LibrarySelectionError as exc:
            raise HTTPException(409, str(exc))
        if "plex" in replaced or (kind == "plex" and updates.get("disconnect")):
            app.state.plex_choices = []
        if replaced:
            log.info("Switched media from %s to %s", ", ".join(replaced), kind)
        return {"replaced": replaced}

    def _kind(kind: str) -> str:
        if kind not in jfmod.KINDS:
            raise HTTPException(404, "No such media server kind")
        return kind

    def _rescan_after_change() -> dict:
        try:
            count = service.scan()
        except httpx.HTTPError as e:
            return {"items": 0, "warning": media_trouble((store.settings.sources() or ["files"])[0], e)}
        return {"items": count}

    def _server_at(kind: str, url: str, token: str = "", user_id: str = "") -> jfmod.MediaServer:
        if not usable(url):
            raise HTTPException(400, f"That isn't an address Factrack can use. {kind.title()}'s address looks like "
                                "http://192.168.1.10:8096")
        return jfmod.MediaServer(kind, url, token, user_id, device_id=store.settings.client_id or "factrack",
                                 transport=service.media_transport)

    @app.post("/api/ui/{kind}/check")
    def media_server_check(kind: str, body: dict = Body(...)):
        """Is this address a Jellyfin or Emby server? Says which, so the page can warn about a mix-up."""
        url = tidy(body.get("url"))
        srv = _server_at(_kind(kind), url)
        try:
            info = srv.public_info()
        except httpx.HTTPError as e:
            if isinstance(e, httpx.HTTPStatusError) and e.response.is_redirect:
                to, asked, _ = str(e.response.headers.get("location") or "").partition("/System/Info/Public")
                if asked and usable(to):  # (http:// to https://, most often; not to a sign-in page in front of it)
                    raise HTTPException(400, f"That address sends visitors on to {to}. Use that one.")
            if isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 503:
                raise HTTPException(502, media_trouble(kind, e, "Try again in a minute."))
            if own_machine(url) and isinstance(e, httpx.TransportError):  # (an answer means the address is right)
                raise HTTPException(502, f"Couldn't reach {srv.name} there. {LOCALHOST_HELP.format(srv.name, 8096)}")
            raise HTTPException(502, f"Couldn't reach {srv.name} at that address ({trouble(e)}). Check the "
                                "address and port (Jellyfin and Emby usually use 8096).")
        quick = False
        if kind == "jellyfin":
            try:
                quick = srv._get("/QuickConnect/Enabled") is True
            except httpx.HTTPError:
                quick = False
        return {**info, "quick_connect": quick, "same_kind": info["product"] == kind}

    @app.post("/api/ui/{kind}/quickconnect")
    def quick_connect_start(kind: str, body: dict = Body(...)):
        if _kind(kind) != "jellyfin":
            raise HTTPException(400, "Emby has no Quick Connect: sign in with a user name and password")
        url = tidy(body.get("url"))
        srv = _server_at(kind, url)
        try:
            got = srv.quick_connect_start()
        except httpx.HTTPError as e:
            raise HTTPException(502, str(e) if isinstance(e, jfmod.MediaServerError) else
                                f"Jellyfin didn't start Quick Connect ({trouble(e)}). Try again, or sign in with a user "
                                "name and password.")
        pending = getattr(app.state, "quick_connect", {})
        pending[got["secret"]] = url
        app.state.quick_connect = dict(list(pending.items())[-20:])
        return got

    @app.post("/api/ui/{kind}/quickconnect/check")
    def quick_connect_check(kind: str, body: dict = Body(...)):
        secret = str(body.get("secret") or "")
        url = getattr(app.state, "quick_connect", {}).get(secret)
        if _kind(kind) != "jellyfin" or not url:
            raise HTTPException(400, "Start Quick Connect again")
        srv = _server_at(kind, url)
        try:
            if not srv.quick_connect_done(secret):
                return {"done": False}
            got = srv.quick_connect_finish(secret)
        except httpx.HTTPError as e:
            raise HTTPException(502, f"Jellyfin didn't finish signing in ({trouble(e)}). Try again.")
        app.state.quick_connect.pop(secret, None)
        return {"done": True, **_save_server(kind, url, got)}

    @app.post("/api/ui/{kind}/signin")
    def media_server_signin(kind: str, body: dict = Body(...)):
        url = tidy(body.get("url"))
        srv = _server_at(_kind(kind), url)
        try:
            got = srv.sign_in(str(body.get("username") or ""), str(body.get("password") or ""))
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (401, 403):
                raise HTTPException(400, "That user name and password didn't work")
            raise HTTPException(502, f"{srv.name} didn't sign in ({trouble(e)})")
        except httpx.HTTPError as e:
            raise HTTPException(502, str(e) if isinstance(e, jfmod.MediaServerError) else
                                f"Couldn't reach {srv.name} ({trouble(e)})")
        return _save_server(kind, url, got)

    def _save_server(kind: str, url: str, got: dict) -> dict:
        srv = _server_at(kind, url, got["token"], got["user_id"])
        try:
            info = srv.public_info()
        except httpx.HTTPError:
            info = {}
        name = info.get("name") or ""
        switched = _change_media(kind, server_id=info.get("id") or "", **{
            f"{kind}_url": url, f"{kind}_token": got["token"], f"{kind}_user_id": got["user_id"],
            f"{kind}_name": name or kind.title()})
        log.info("Connected to %s at %s as %s", kind.title(), url, got.get("user") or "a user")
        return {"ok": True, "name": name, "user": got.get("user") or "", **switched}

    @app.get("/api/ui/{kind}/libraries")
    def media_server_libraries(kind: str):
        revision = service.connection_revision
        s = store.settings
        if not getattr(s, f"{_kind(kind)}_token"):
            raise HTTPException(400, f"Connect to {kind.title()} first")
        server = service.media_server(kind)
        try:
            libs = server.libraries()
            chosen = {jfmod.canonical_id(kind, k) for k in getattr(s, f"{kind}_libraries")}
            for lib in libs:
                lib["selected"] = jfmod.canonical_id(kind, lib["key"]) in chosen
                lib["connection"] = revision
                lib["paths"] = _library_paths(lib, server)
            return libs
        except httpx.HTTPError as e:
            raise HTTPException(502, media_trouble(kind, e, TRY_AGAIN))
        finally:
            server.client.close()

    @app.post("/api/ui/{kind}/libraries")
    def media_server_save_libraries(kind: str, body: dict = Body(...)):
        return _save_libraries(_kind(kind), body)

    @app.post("/api/ui/{kind}/disconnect")
    def media_server_disconnect(kind: str):
        _change_media(_kind(kind), disconnect=True)
        return _rescan_after_change()

    # ---- plain folders ----
    def _inside_roots(path: str) -> Path:
        """A folder inside one of the media roots (where Docker mounts media), resolved. Nothing else is listed or read."""
        try:
            p = Path(path).resolve()
        except (OSError, RuntimeError, ValueError):
            raise HTTPException(400, "That isn't a folder")
        for root in store.settings.media_roots:
            r = Path(root).resolve()
            if p == r or r in p.parents:
                return p
        raise HTTPException(400, "Pick a folder inside " + " or ".join(store.settings.media_roots)
                            + " (where your media is mounted into the container)")

    @app.get("/api/ui/folders/browse")
    def browse_folders(path: str = ""):
        """The folders inside a media root, to pick which hold movies and shows."""
        roots = [r for r in store.settings.media_roots if Path(r).is_dir()]
        if not path:
            return {"path": "", "parent": None, "folders": [{"path": r, "name": r} for r in roots],
                    "videos": 0, "missing": [r for r in store.settings.media_roots if r not in roots]}
        p = _inside_roots(path)
        if not p.is_dir():
            raise HTTPException(404, "That folder isn't there")
        try:
            subs = sorted((c for c in p.iterdir() if c.is_dir() and not c.name.startswith(".")),
                          key=lambda c: c.name.lower())[:500]
            videos = sum(1 for c in p.iterdir() if c.is_file() and c.suffix.lower() in folders_mod.VIDEO)
        except OSError as e:
            raise HTTPException(400, f"Can't read that folder: {e.strerror or e}")
        parent = str(p.parent) if any(Path(r).resolve() in p.parents for r in roots) else ""
        return {"path": str(p), "parent": parent, "folders": [{"path": str(c), "name": c.name} for c in subs],
                "videos": videos}

    @app.post("/api/ui/folders")
    def save_folders(body: dict = Body(...)):
        """The folders to read (experimental). Empty switches plain folders off."""
        wanted = body.get("folders")
        if not isinstance(wanted, list) or not all(isinstance(f, str) and f.strip() for f in wanted):
            raise HTTPException(400, "folders must be a list of folders")
        picked = []
        for f in wanted:
            p = _inside_roots(f)
            if not p.is_dir():
                raise HTTPException(400, f"{f} isn't a folder")
            # A parent covers its children, even when the user added the child first.
            if any(p == q or q in p.parents for q in picked):
                continue
            picked = [q for q in picked if p not in q.parents]
            picked.append(p)
        switched = _change_media("files", disconnect=not picked, media_folders=[str(p) for p in picked])
        got = {**_rescan_after_change(), **switched}
        files = [it for it in list(service.items.values()) if it.source == "files"]
        return {**got, "videos": len(files), "matched": sum(1 for it in files if it.track_key),
                "looking_up": sum(1 for it in files if not it.track_key and it.extra.get("by") == "name")}

    @app.get("/api/ui/lookup")
    def lookup_titles(q: str, year: int | None = None, kind: str = "movie"):
        """Search for a film or show by name, for Fix match."""
        if kind not in ("movie", "episode"):
            raise HTTPException(400, "kind must be movie or episode")
        try:
            with httpx.Client(transport=service.lookup_transport, timeout=20) as c:
                found = lookup_mod.search(q, year, kind, client=c)
        except httpx.HTTPError as e:
            raise HTTPException(502, f"Couldn't search just now ({trouble(e)}). Try again, or type the IMDb id.")
        return {"results": found[:10]}

    @app.post("/api/ui/items/{key}/match")
    def match_item(key: str, body: dict = Body(...)):
        """Fix match for a file: which title it is (an IMDb id, or ids from the search), or null to guess again."""
        ensure_scanned()
        it = service.items.get(key)
        if it is None:
            raise HTTPException(404, "No such title")
        ids = body.get("ids") if isinstance(body.get("ids"), dict) else {}
        imdb = str(body.get("imdb") or ids.get("imdb") or "").strip()
        m = re.search(r"tt\d{7,9}", imdb)
        show = m.group(0) if m else next((f"{k}-{int(ids[k])}" for k in ("tmdb", "tvdb")
                                          if re.fullmatch(r"[0-9]{1,12}", str(ids.get(k) or ""))), None)
        if body.get("clear"):
            track_key = None
        elif not show:
            raise HTTPException(400, "Pick a title from the search, or type its IMDb id (like tt0111161)")
        elif it.kind == "episode":
            season, episode = body.get("season", it.season), body.get("episode", it.episode)
            if not isinstance(season, int) or not isinstance(episode, int) or season < 0 or episode < 0:
                raise HTTPException(400, "Give the season and episode numbers too")
            track_key = f"tv/{show}/s{season:02}e{episode:02}"
        else:
            if show.startswith("tvdb-"):
                raise HTTPException(400, "That's a show. Pick a movie")
            track_key = f"movies/{show}"
        title, year = body.get("title"), body.get("year")
        try:  # (a title that wasn't text was kept, and the Library couldn't be opened any more)
            new = service.match_file(key, track_key, title[:300] if isinstance(title, str) else None,
                                     year if isinstance(year, int) else None, show=body.get("show") is True)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if new.track_key:  # what the community has comes at once; the AI only as Settings allow for a new title
            service.enqueue(new.rating_key, "new")
        return service.item_dict(new)

    # ---------------- UI API: AI ----------------
    @app.post("/api/ui/community/test")
    def community_test():
        """Read every note repository's index.json and say how each one did."""
        sources = service.community_sources()
        if not sources:
            raise HTTPException(400, "No fact collections are switched on.")
        lines, failed = [], 0
        token_works = service.github_token_works()
        for name, base in sources:
            url = base.rstrip("/") + "/index.json"
            try:
                with httpx.Client(transport=service.http_transport, timeout=20, follow_redirects=True) as c:
                    r = c.get(url, headers=service.repo_headers(url))
                if r.status_code == 404:
                    private = "" if service.store.settings.github_token and token_works else (
                        ". If the repository is private, add a GitHub token under More fact collections" if token_works else
                        ". If it's private, it needs a new token")
                    lines.append(f"{name}: {service.nothing_there(base)}{private}")
                    failed += 1
                    continue
                r.raise_for_status()
                n = len(listed_titles(r))
                lines.append(f"{name}: {n} title{'' if n == 1 else 's'}")
            except (httpx.HTTPError, ValueError) as e:
                lines.append(f"{name}: couldn't read {shown(url)} ({trouble(e)})")
                failed += 1
        if not token_works:
            lines.append(TOKEN_REFUSED)
        if failed == len(sources):
            raise HTTPException(502, " · ".join(lines))
        return {"ok": True, "message": "Connected. " + " · ".join(lines)}

    @app.post("/api/ui/doctor")
    def check_setup():
        """Check everything a first run depends on. No AI calls."""
        from .. import doctor
        checks = doctor.run(service)
        summary = doctor.summary(checks)
        log.info("Check setup: %s", summary)
        for c in checks:
            if c["status"] != "ok":
                log.warning("Check setup: %s [%s] %s", c["name"], c["status"], c["detail"])
        return {"summary": summary, "checks": checks}

    @app.get("/api/ui/diagnostics")
    def diagnostics():
        """Logs, settings without secrets, the setup check and each title's status, as one zip to send for help."""
        from .. import doctor
        try:
            checks = doctor.run(service)
        except Exception:
            log.exception("Check setup failed while making diagnostics")
            checks = None
        data = logs.diagnostics(store, service, checks)
        name = "factrack-diagnostics-" + time.strftime("%Y%m%d-%H%M") + ".zip"
        log.info("Diagnostics downloaded (%d KB)", len(data) // 1024)
        return Response(data, media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    backup_lock = threading.Lock()

    @app.post("/api/ui/backup")
    def download_backup(request: Request, body: dict = Body(default={})):
        """Settings, facts and each title's status in one file. Sign-ins and keys only with the server's password: on
        a server without one, anyone on the network could take them."""
        sign_ins = body.get("sign_ins") is True
        if sign_ins:
            if not store.settings.ui_password_hash:
                raise HTTPException(400, "Set a password first (Settings › Password). Without one, anyone on your network "
                                    "could download your sign-ins and keys.")
            if not _right_password(request, body.get("password")):
                raise HTTPException(403, "The password isn't right.")
        with backup_lock:
            data = backup_mod.make(store, with_secrets=sign_ins)
        name = "factrack-backup-" + time.strftime("%Y%m%d-%H%M") + ".zip"
        log.info("Backup downloaded (%d KB, %s sign-ins and keys)", len(data) // 1024, "with" if sign_ins else "without")
        return Response(data, media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})

    @app.post("/api/ui/restore-backup")
    async def restore_backup_file(request: Request):
        """Put a backup back (the .zip itself is the body). What was here is kept as before-restore.zip."""
        from starlette.concurrency import run_in_threadpool
        def put_back(data):
            if not backup_lock.acquire(blocking=False):
                raise HTTPException(409, "A backup or restore is in progress. Wait for it to finish and try again.")
            try:
                return _restore_backup(data)
            finally:
                backup_lock.release()

        return await run_in_threadpool(put_back, await request.body())

    def _restore_backup(data: bytes) -> dict:
        try:
            files = backup_mod.read(data)
        except backup_mod.BadBackup as e:
            raise HTTPException(400, str(e))

        def inside(folder: str) -> bool:
            try:
                return bool(_inside_roots(folder))
            except HTTPException:
                return False
        sign_ins = json.loads(files["factrack-backup.json"]).get("sign_ins") is True
        settings = backup_mod.merged_settings(store.settings, json.loads(files["settings.json"]), sign_ins, inside)
        try:
            _check_settings({k: settings[k] for k in (*_RANGES, "sub_lang", "sub_combined_lang", "sub_prefix", "notes_lang")},
                            store.settings)
        except HTTPException as e:
            raise HTTPException(400, f"A setting in this backup isn't right: {e.detail}.")
        before = {k: getattr(store.settings, k) for k in RENDER_KEYS}
        try:
            with service.restoring():
                backup_mod.restore(store, files, settings)
        except LibrarySelectionError as e:
            raise HTTPException(409, str(e))
        except backup_mod.IncompleteRestore as e:
            raise HTTPException(500, str(e))
        except OSError as e:
            log.exception("Restoring a backup failed")
            raise HTTPException(500, f"Couldn't finish restoring the backup. {e.strerror or e}. Check the settings "
                                "folder's free space and permissions, then check the server log before retrying.")
        devices.reload()

        def catch_up():
            try:
                service.show_restored(before)
            except Exception as e:  # noqa: BLE001 - the Library says why the media server didn't answer
                log.warning("After the restore: couldn't read the libraries yet: %s", e)
        if store.settings.sources():
            threading.Thread(target=catch_up, daemon=True).start()
        connected = bool(store.settings.sources())
        return {"ok": True, "setup_complete": store.settings.setup_complete, "connected": connected,
                "message": "Restored." if connected else "Restored. Connect your media server again: this backup has no "
                           "sign-ins in it."}

    @app.post("/api/ui/ai/test")
    def ai_test():
        model = service.llm_factory()
        if model is None:
            return {"ok": True, "message": "Community tracks only. No AI needed."}
        mismatch = ai_mismatch(store.settings)
        if mismatch:
            raise HTTPException(400, mismatch)
        try:
            reply = model.complete("Reply with exactly: OK", "Connection test")
        except Exception as e:  # what it means, then whatever the provider said
            log.warning("AI test failed: %s: %s", type(e).__name__, e)
            raise HTTPException(502, explain_ai_error(e))
        return {"ok": True, "message": f"Connected. The model replied: {reply.strip()[:60]}"}

    # ---------------- UI API: library ----------------
    @app.post("/api/ui/scan")
    def scan():
        try:
            count = service.scan()
            return {"items": count, "partial": bool(service.scan_errors)}
        except httpx.HTTPError as e:
            raise HTTPException(502, media_trouble((store.settings.sources() or ["files"])[0], e, TRY_AGAIN))

    @app.get("/api/ui/community-matches")
    def community_matches(suggest: bool = False):
        """Load separately so an unavailable community never holds up browsing local titles."""
        ensure_scanned()
        library = service.items
        data = service.library_communities({it.track_key for it in library.values() if it.track_key})
        for source in data["sources"]:
            source["name"] = friendly(source["name"])
        if suggest:
            data["looking_up"] = service.looking_up()
            data["unmatched"] = sum(1 for it in library.values() if not it.track_key)
            data["titles"] = len(library)
            data["waiting"] = sum(1 for it in library.values() if it.track_key in data["matches"]
                                  and (store.get_state(it.rating_key).get("status") or "new") in ("new", "missing"))
            # Offer one per title in setup, preferring titles that don't need a subtitle fix.
            choices = {}
            for it in library.values():
                if it.track_key in data["matches"]:
                    state = store.get_state(it.rating_key).get("status", "new")
                    rank = (state != "ready", state in ("no-subs", "error", "skipped"), it.label.casefold())
                    if it.track_key not in choices or rank < choices[it.track_key][0]:
                        choices[it.track_key] = (rank, it)
            best = [it for _, it in sorted(choices.values(), key=lambda pair: pair[0])[:18]]
            # The first title someone tries should work: ones whose copy has no subtitles go last. Looking can mean
            # opening a video on a slow drive, so stop at six good ones or after a few seconds.
            good, unsure, without, until = [], [], [], time.monotonic() + 4
            for it in best:
                if len(good) == 6:
                    break
                if store.get_state(it.rating_key).get("status") == "ready":
                    good.append(it)
                elif time.monotonic() > until or service.local_video(it) is None:
                    unsure.append(it)
                else:
                    found = service.subtitle_source(it)
                    (without if not found else unsure if found == PICTURES_INSIDE else good).append(it)
            data["suggestions"] = [service.item_dict(it) for it in (good + unsure + without)[:6]]
        return data

    # The Library asks every 2 seconds while titles are being made. `since` (the `mark` of its last answer) gets only the
    # rows that changed: for 8,000 titles the whole list was 5 MB each time.
    row_lock = threading.Lock()
    # title -> (the change number it last changed at, a print of its row, one of where it sorts): not the rows, 1 KB each
    rows_seen: dict[str, tuple[int, int, int]] = {}
    row_run = [os.urandom(4).hex(), 0, 0]  # this start of the server, the last change, the last one that needs a whole list

    def _changed_rows(rows: dict[str, dict], since: str) -> tuple[str, list[dict] | None]:
        """(mark, the rows changed since then), or None for the rows when the whole list is needed: another start of
        the server, or titles came or went."""
        with row_lock:
            now = row_run[1] + 1
            moved = False
            for key, row in rows.items():
                old, what = rows_seen.get(key), hash(marshal.dumps(row, 2))
                if old is None or old[1] != what:
                    place = hash(tuple(row[k] for k in ("title", "kind", "show_title", "season", "episode")))
                    if old is None or old[2] != place:
                        row_run[2] = now  # new, or it sorts elsewhere now
                    rows_seen[key] = (now, what, place)
                    moved = True
            for key in [k for k in rows_seen if k not in rows]:
                del rows_seen[key]
                row_run[2] = now
                moved = True
            if moved:
                row_run[1] = now
            run, _, at = since.partition("-")
            last = int(at) if at.isascii() and at.isdigit() and len(at) < 16 else -1
            whole = run != row_run[0] or not row_run[2] <= last <= row_run[1]
            return f"{row_run[0]}-{row_run[1]}", None if whole else [rows[k] for k, seen in rows_seen.items() if seen[0] > last]

    @app.get("/api/ui/items")
    def items(q: str = "", status: str = "", limit: int = 0, include_quality: bool = True, compact: bool = False,
              since: str | None = None):
        """limit > 0 sends only the first `limit` matches; 0 sends all (the Library groups and pages them itself).
        Each title's state carries `unchecked`: its AI notes nobody has checked yet."""
        ensure_scanned()
        # Titles made before the Library counted unchecked AI notes: count once from the saved notes and remember it.
        store.set_states({it.rating_key: {"unchecked": count_unchecked(store.load_track(it.track_key))}
                          for it in list(service.items.values()) if it.track_key
                          and "unchecked" not in store.get_state(it.rating_key)
                          and store.get_state(it.rating_key).get("status") in ("ready", "review", "empty")})
        out = []
        mark, changed, rows = None, None, {}
        if since is not None and compact and not (q or status or limit or include_quality):
            rows = {it.rating_key: service.library_row(it) for it in list(service.items.values())}
            mark, changed = _changed_rows(rows, since)
            if changed is not None:
                return JSONResponse({"changed": changed, "mark": mark, "queue": service.queue.qsize(), "current": service.current,
                                     "ai_waiting": service.ai_waiting(), "media_errors": sorted(set(service.scan_errors.values()))})
        lang = store.settings.notes_lang or "en"
        for it in list(service.items.values()):
            d = rows.get(it.rating_key) or (service.library_row(it) if compact else service.item_dict(it))
            st = d["state"]
            if include_quality and d.get("track_key"):  # the Library reads all communities separately
                tier = service.index_quality(d["track_key"]).get(lang)
                if tier:
                    d["quality"] = tier
            if q and q.lower() not in d["label"].lower():
                continue
            if status and (st.get("status") or "new") != status:
                continue
            out.append(d)
        out.sort(key=lambda d: (d["kind"], (d["show_title"] or d["title"]).lower(), d["season"] or 0, d["episode"] or 0))
        counts: dict[str, int] = {}
        for it in list(service.items):
            s = store.get_state(it).get("status") or "new"
            counts[s] = counts.get(s, 0) + 1
        matching = len(out)
        if limit > 0:
            out = out[:limit]
        result = {"items": out, "matching": matching, "counts": counts, "queue": service.queue.qsize(),
                  "current": service.current, "ai_waiting": service.ai_waiting(),
                  "media_errors": sorted(set(service.scan_errors.values()))}
        if mark:
            result["mark"] = mark
        return JSONResponse(result)  # (plain values already: FastAPI's own check of each took most of the time)

    @app.post("/api/ui/items/{key}/run")
    def run_item(key: str, regenerate: bool = False, fill: bool = False, more: bool = False, community: bool = False):
        """community=true only checks community notes and never calls your provider."""
        if key not in service.items:
            raise HTTPException(404)
        service.enqueue(key, "community" if community else "regenerate" if regenerate else "fill-manual" if fill
                        else "more-manual" if more else "manual")
        return store.get_state(key)

    @app.post("/api/ui/run-missing")
    def run_missing(library: str = "", show: str = "", preview: bool = False,
                    confirmation: str | None = None, series: str | None = None):
        """Preview a bulk job or start it. Clients that preview pass its confirmation back to check the scope."""
        import hashlib
        from copy import copy

        def in_scope(it):
            # New clients specify a library even for unnamed sources, and a series ID when known.
            # An empty series ID is the unmatched group. Older clients omit this parameter.
            if series is None:
                return (not library or it.extra.get("library") == library) and (not show or it.show_title == show)
            if not library or not show or it.kind != "episode" or (it.show_title or it.title) != show:
                return False
            track = it.track_key or ""
            series_id = track.split("/")[1] if track.startswith("tv/") else ""
            return (it.extra.get("library") or "TV shows") == library and series_id == series

        items = [it for key, it in list(service.items.items())
                 if in_scope(it)
                 and ((status := store.get_state(key).get("status") or "new") in ("new", "missing", "error")
                      or status == "no-sources" and it.track_key and service.may_have_community_notes(it.track_key))]
        u = store.usage()
        s = copy(store.settings)
        left = [lim - used for lim, used in ((s.ai_daily_limit, u["auto_today"]), (s.ai_monthly_limit, u["auto_month"]))
                if lim]
        ai_left = max(0, min(left)) if left else None
        ai_on = s.ai_provider != "none" and s.notes_source != "community"  # (what it writes wouldn't be shown)
        most = 0 if not ai_on else len(items) if ai_left is None else min(len(items), ai_left)
        if preview or confirmation is not None:
            # Equal totals can hide a different title or a different provider. No credentials in this revision.
            sources = service.community_sources()
            scope = [service.connection_revision, library, show, series, sorted((it.rating_key, it.track_key) for it in items),
                     sources, s.ai_provider, s.ai_model, s.ai_base_url, s.ai_daily_limit, s.ai_monthly_limit,
                     most, s.research_web, s.verify_notes, s.notes_level, s.fill_every_s, s.ai_when]
            revision = hashlib.sha256(json.dumps(scope).encode()).hexdigest()[:24]
            if preview:
                m = u["month"]
                return {"titles": len(items), "confirmation": revision, "community_on": bool(sources),
                        "ai_on": ai_on, "provider": s.ai_provider, "model": s.ai_model if ai_on else "",
                        "daily_limit": s.ai_daily_limit, "monthly_limit": s.ai_monthly_limit, "ai_left": ai_left,
                        "ai_most": most, "tokens_per_title": m["tokens"] // m["titles"] if m["titles"] else None,
                        "research_web": s.research_web, "verify_notes": s.verify_notes}
            if confirmation != revision:
                raise HTTPException(409, "Titles or usage settings changed. Review the request again.")
        trigger = "bulk" if most else "bulk-community"
        # What the community has comes first: those are ready in seconds, and were waiting behind every title it lacks.
        listed = {it.rating_key for it in items if it.track_key and service.may_have_community_notes(it.track_key)}
        items.sort(key=lambda it: it.rating_key not in listed)
        queued = sum(service.enqueue_if_current(it, trigger) for it in items)
        return {"queued": queued, "ai_left": ai_left}

    @app.post("/api/ui/stop-ai")
    def stop_ai():
        """A long job was started by mistake, or costs more than expected: the rest goes on without the AI."""
        stopped = service.stop_ai()
        log.info("Stop the AI: %d waiting titles go on without it", stopped)
        return {"stopped": stopped, "by_itself": store.settings.ai_when == "new"}

    @app.get("/api/ui/usage")
    def usage():
        return store.usage()

    def _share_title(it, bundle: dict) -> dict:
        """The saved notes belong to this library title even when a source filter hides them."""
        key = it.track_key.split("/")[1]
        kind, _, number = key.partition("-")
        ids = {kind: number} if number else {"imdb": key}
        episode = {"season": it.season, "episode": it.episode} if it.kind == "episode" else None
        return dict(bundle, ids=ids, episode=episode, title=bundle.get("title") or it.show_title or it.title)

    def _editor_source():
        # Keep local notes available for editing and copying, even with community-only playback.
        return "server" if store.settings.notes_source == "server" else "both"

    @app.get("/api/ui/items/{key}")
    def item_detail(key: str):
        ensure_scanned()
        it = service.items.get(key)
        if it is None:
            raise HTTPException(404)
        # This page always shows the community's notes as they are now. The Library's counts and the subtitles in
        # Plex are only rewritten when the title is run again, which the scheduled check may not do for a week: so
        # when the community's notes for this title have changed since, run it again now (no AI).
        st = store.get_state(key)
        if (store.settings.community_updates and st.get("status") in ("ready", "empty") and it.track_key):
            try:
                if service.community_answered(it.track_key) and (
                        service.community_ids(it.track_key) != st.get("community_ids", [])
                        or service.community_print(it.track_key) != st.get("community_print", "")):
                    service.enqueue_if_current(it, "community")
            except Exception:
                log.warning("Community check failed for %s", key, exc_info=True)
        d = service.item_dict(it)
        home, _, others = service.show_files(it)
        d["fix_show"] = {"folder": home.name, "others": len({service.items[k].files[0] for k in others if k in service.items}),
                         "picked": str(home) in store.settings.file_matches} if home else None
        view = _editor_source()
        # Read the revision first. A write during fitting must never give old text a newer revision.
        d["track_rev"] = _track_rev(it.track_key) if it.track_key else ""
        bundle, cues = service.bundle_for_item(it, view)
        if bundle and not cues and isinstance(bundle.get("notes"), list):
            # A title with no subtitles to fit to listed its facts in the order they were written (42:30, 1:53:37,
            # 1:09:26), under a line that reads "from start to end"; every other title lists them by time.
            when = lambda n: n.get("start_ms") if isinstance(n, dict) and isinstance(n.get("start_ms"), int) else 0  # noqa: E731
            bundle = {**bundle, "notes": sorted(bundle["notes"], key=when)}
        d["track"] = bundle
        d["edited"] = [p.name for p in service.edited_files(it)] if "edited by hand" in (st.get("message") or "") else []
        if bundle:  # where each note comes from, so the page can label it and offer Share only for ours
            theirs = set(service.community_ids(it.track_key))
            from ..service import checked_wins
            own = {n["id"] for n in checked_wins(store.load_track(it.track_key) or {},
                                                 service.community_bundles(it.track_key)).get("notes") or []}
            from ..importer import only_trivia_sites
            unshared = {n["id"] for n in service.to_share(it.track_key, cues=cues, include_trivia=True)}
            # "shared": one of ours the community has too, not reviewed yet (a reviewed one replaces ours in this view)
            d["from"] = {n["id"]: ("edited" if n["id"] in own else "community") if n["id"] in theirs
                         else "yours" if n["id"] in unshared else "shared" for n in bundle.get("notes") or []}
            # Ours whose only proof is a trivia site: kept here, but Share is refused (the community won't take it).
            d["trivia_only"] = [n["id"] for n in bundle.get("notes") or [] if only_trivia_sites(n.get("sources"))]
            eligible = {n["id"] for n in bundle.get("notes") or [] if n["id"] in unshared and share_proof(n)}
            d["to_share"] = len(eligible)
            d["share_limit"] = SHARE_URL_MAX
            d["share_quote_limit"] = SHARE_QUOTE_MAX
            d["proof_needed"] = len(unshared - eligible)
            title = _share_title(it, bundle)
            repo = store.settings.community_repo or COMMUNITY_REPO
            d["share_urls"] = {n["id"]: share_note_url(n, title, repo) for n in bundle.get("notes") or []
                               if n["id"] in eligible}
        if bundle:
            s = store.settings
            # The editor retains local edits even when playback uses only the community originals.
            playback = bundle
            if s.notes_source == "community":
                playback, _ = service.bundle_for_item(it, "community", cues=cues)
            d["levels"] = {lv: [n["id"] for n in service.playable(playback, level=lv)["notes"]] if playback else []
                           for lv in AMOUNTS}
            d["choice"] = {"set": s.notes_set, "level": s.notes_level, "lang": s.notes_lang,
                           "source": s.notes_source}
            # Stretches of dialogue with no note for fill_every_s: what Maximalist would fill (shaded on the timeline).
            d["gaps"] = service.gaps_for(it.track_key, cues=cues) if it.track_key else []
            d["fill_every_s"] = s.fill_every_s
        video = service.local_video(it)
        d["video"] = str(video) if video else None
        return d

    posters = Posters(service)

    @app.get("/api/ui/items/{key}/poster")
    def item_poster(key: str):
        """The title's poster (an episode's show's), small, from the media server or beside the video. Behind the
        password like the pages. The address the pages use changes with the picture, so browsers may keep it."""
        it = service.items.get(key)
        try:
            data = posters.fetch(it) if it else None
        except Busy:
            return Response(status_code=404, headers={"Cache-Control": "no-store"})  # none now; asked again next time
        if data is None:
            return Response(status_code=404, headers={"Cache-Control": "private, max-age=600"})
        # (a picture beside a video can be replaced under the same name: look again after a day)
        days = 1 if it.source == "files" else 30
        return Response(data, media_type=kind_of(data), headers={
            "Cache-Control": f"private, max-age={days * 86400}", "X-Content-Type-Options": "nosniff"})

    @app.get("/api/ui/items/{key}/backups")
    def item_backups(key: str):
        it = service.items.get(key)
        if it is None:
            raise HTTPException(404)
        return store.backups(it.track_key) if it.track_key else []

    LEFT = "The title left the library just now. Your facts are saved, and show when it is back."

    @app.post("/api/ui/items/{key}/restore")
    def item_restore(key: str, backup: str, rev: str | None = None):
        it = service.items.get(key)
        if it is None or not it.track_key:
            raise HTTPException(404)
        try:
            with _commit(key, it.track_key, rev):
                store.restore_backup(it.track_key, backup)
        except FileNotFoundError:
            raise HTTPException(404, "That backup is gone.")
        except ValueError as e:
            raise HTTPException(400, str(e))
        log.info("%s: restored notes from backup %s", it.label, backup)
        try:
            return service.send(key, origin="edited")
        except KeyError:
            if key in service.items:
                raise
            return {"status": "error", "message": LEFT}

    def _publish_saved(key, **kwargs):
        """The edit is on disk even if the player's subtitle file cannot be updated."""
        if kwargs.get("origin"):  # said now: files that wait (a full disk, someone watching) are written by a check
            store.set_state(key, origin=kwargs["origin"])
        try:
            state = service.send(key, **kwargs)
        except KeyError:
            if key in service.items:
                raise
            # (its file was renamed or removed while this was being saved: the next look at the library finds it again)
            return {"warning": LEFT}
        except OSError as e:
            log.exception("Updating subtitles after saving %s failed", key)
            state = store.set_state(key, status="error", message=disk_trouble(e) or "Check subtitle files and storage permissions.")
        if state.get("status") not in ("ready", "empty"):
            return {"warning": state.get("message") or "The subtitle file could not be updated."}
        return {}

    def _view_stamp(track_key):
        # Community reads may use the network. Keep them outside the local commit lock.
        source = store.settings.notes_source
        return source, service.community_print(track_key) if source != "server" else ""

    def _track_rev(track_key: str, view=None) -> str:
        """Identify the title and all the notes the editor could hide or change."""
        import hashlib
        view = view or _view_stamp(track_key)
        with store.track_lock(track_key):
            snapshot = (track_key, store.load_track(track_key), store.load_layer(track_key), view)
        return hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()[:16]

    def _check_revision(before, rev):
        if rev and before != rev:
            raise HTTPException(409, "These facts changed after you opened them. Copy any edits you want to keep, "
                                     "then reload the title and try again.")

    @contextmanager
    def _commit(key, track_key, expected):
        """Validate and fit before entering. Recheck the snapshot and commit in one critical section."""
        view = _view_stamp(track_key)
        with store.track_lock(track_key):
            current = service.items.get(key)
            if not current or current.track_key != track_key:
                raise HTTPException(409, "This title changed. Reload it before saving.")
            _check_revision(_track_rev(track_key, view), expected)
            try:
                yield
            except FileNotFoundError:
                raise
            except OSError as e:
                log.exception("Could not save notes for %s", key)
                raise HTTPException(503, "Couldn’t save the facts. Check storage space and permissions, then try again.") from e

    def _with_credits(it, track: dict, before: list[dict]) -> dict:
        """`track` with this copy's whole length. Facts fitted to a copy say it ends with its last subtitle, but some
        show over the closing credits: on a third of the films any edit was refused, because of facts nobody touched."""
        reference = track.get("reference") if isinstance(track.get("reference"), dict) else {}
        said = reference.get("runtime_ms")
        if not isinstance(said, int) or said <= 0:
            return track
        starts = [n["start_ms"] for n in before if isinstance(n, dict) and isinstance(n.get("start_ms"), int)]
        end = max(said, service.video_length(it) or 0, *starts)
        return dict(track, reference=dict(reference, runtime_ms=end))

    @app.put("/api/ui/items/{key}/track")
    def save_track(key: str, track: dict = Body(...), rev: str | None = None):
        it = service.items.get(key)
        if it is None or not it.track_key:
            raise HTTPException(404)
        track_key = it.track_key
        before = _track_rev(track_key)
        _check_revision(before, rev)
        from ..track import as_bundle
        notes = track.get("notes")
        if not isinstance(notes, list) or not all(isinstance(n, dict) and isinstance(n.get("id"), str)
                                                    and isinstance(n.get("start_ms"), int) for n in notes):
            raise HTTPException(400, "Each fact needs an id and a time. Reload the page and try again.")
        track = as_bundle(track)
        track["notes"] = sorted(track.get("notes", []), key=lambda n: n["start_ms"])
        ids = {n["id"] for n in track["notes"]}
        ranked = track.get("official")
        official = [i for i in ranked if isinstance(i, str) and i in ids] if isinstance(ranked, list) else []
        track["official"] = official + sorted(ids - set(official))  # new notes join the end of the ranking
        shown, _ = service.bundle_for_item(it, _editor_source())
        track = _with_credits(it, track, (shown or {}).get("notes") or [])
        problems = _problems(track, (shown or {}).get("notes") or [])
        if problems:
            raise HTTPException(400, "; ".join(problems[:5]))
        layer = None
        if store.settings.notes_source != "server":
            track, layer = service.prepare_edits(track_key, track, cues=service.item_dialogue(it))
        with _commit(key, track_key, before):
            if track is not None:
                record_edits(store.load_track(track_key), track)
            if layer is None:
                store.save_track(track_key, track)
            else:
                store.save_edits(track_key, track, layer)
        result = {"ok": True}
        if service.local_video(it):
            result.update(_publish_saved(key, origin="edited"))
        else:
            result["warning"] = service.no_video_message(it)
        return result

    @app.post("/api/ui/items/{key}/publish")
    def publish_item(key: str):
        """Send to Plex: write this title's subtitle files now and ask Plex to refresh it."""
        if key not in service.items:
            raise HTTPException(404)
        if service.items[key].track_key:
            service.forget_community(service.items[key].track_key)
        return service.send(key)

    @app.post("/api/ui/items/{key}/turn-on")
    def turn_on_item(key: str, track: str = "facts", show: bool = False):
        """Turn this title's facts track on (or off) in Plex, for the Plex account signed in here."""
        if key not in service.items:
            raise HTTPException(404)
        try:
            return service.turn_on_in_plex(key, track, show)
        except ValueError as e:
            raise HTTPException(400, str(e))
        except httpx.HTTPStatusError as e:
            raise HTTPException(502, "Plex didn't allow the change. Sign in to Plex again in Settings, or pick the "
                                "track in your Plex app." if e.response.status_code in (401, 403) else
                                f"Plex answered with an error ({e.response.status_code}). Try again.") from e
        except httpx.HTTPError as e:
            raise HTTPException(502, "Plex didn't answer. Check that it's running, then try again.") from e

    @app.post("/api/ui/items/{key}/unedit")
    def unedit_item(key: str):
        """Use Factrack's facts again: files edited by hand are set aside (kept in the settings folder) and written
        anew."""
        if key not in service.items:
            raise HTTPException(404)
        return service.unedit(key)

    def _import_context(key: str):
        it = service.items.get(key)
        if it is None or not it.track_key:
            raise HTTPException(404)
        from ..media import NoSubtitles
        video = service.local_video(it)
        if video is None:
            raise HTTPException(400, service.no_video_message(it))
        try:
            cues, where = service.dialogue(video, key)
        except NoSubtitles as e:
            raise HTTPException(400, f"{e} Imported facts are pinned to this copy's dialogue, so it needs subtitles.")
        return it, cues, where

    @app.get("/api/ui/items/{key}/import-template", response_class=PlainTextResponse)
    def import_template(key: str, with_notes: bool = False):
        """The prompt to hand an AI chat. with_notes: include every note shown now, with its id, so the answer
        can fix them and add to them without repeats."""
        from ..importer import template
        it, cues, where = _import_context(key)
        title = it.show_title if it.kind == "episode" else it.title
        existing = service.bundle_for(it.track_key, _editor_source(), cues=cues) if with_notes else None
        return template(title or it.label, (it.track_key or "/").split("/")[1],
                        cues[-1].end_ms if cues else 0, store.settings.notes_lang, existing)

    @app.get("/api/ui/items/{key}/export", response_class=PlainTextResponse)
    def export_current(key: str):
        """Every note shown for this title, in the paste format (ids kept, so a paste back updates them)."""
        from ..importer import export_notes
        it = service.items.get(key)
        if it is None or not it.track_key:
            raise HTTPException(404)
        bundle, _ = service.bundle_for_item(it, _editor_source())
        return export_notes(bundle or {"notes": []})

    @app.post("/api/ui/items/{key}/import")
    def import_notes(key: str, body: dict = Body(...)):
        """Paste JSON notes. apply=false only checks them. A note with the id of one already shown updates it
        (an edit to a community note is kept as your change on top of it); others are added, unless they repeat
        a fact already there. mode replace first sets your own notes aside (to a backup); community notes stay."""
        from ..importer import parse
        from ..track import FORMAT
        text, mode, apply = str(body.get("text") or ""), body.get("mode", "add"), bool(body.get("apply"))
        if mode not in ("add", "replace"):
            raise HTTPException(400, "mode must be add or replace")
        if not text.strip():
            raise HTTPException(400, "Paste some JSON first.")
        if len(text) > 2_000_000:
            raise HTTPException(413, "That's too much to paste at once (2 MB at most).")
        it, cues, where = _import_context(key)
        track_key = it.track_key
        before = _track_rev(track_key) if apply or body.get("rev") else None
        _check_revision(before, body.get("rev"))
        own = store.load_track(track_key)
        own_ids = {n["id"] for n in (own or {}).get("notes") or []}
        shown = (service.bundle_for(it.track_key, _editor_source(), cues=cues) or {}).get("notes") or []
        existing = shown if mode == "add" else [n for n in shown if n["id"] not in own_ids]
        result = parse(text, cues, existing, store.settings.notes_lang, cues[-1].end_ms if cues else 0)
        result.update(applied=False, timed_to=where, lines=len(cues), local_count=len(own_ids))
        # Never replace the whole local set with just the rows that passed validation.
        if mode == "replace" and result["problems"]:
            return result
        if not apply or not (result["notes"] or result["updates"]):
            return result
        title = it.show_title if it.kind == "episode" else it.title
        fresh = {"format": FORMAT, "title": title or it.label,
                 "ids": {k: v for k, v in {"imdb": it.show_imdb if it.kind == "episode" else it.imdb,
                                           "tmdb": it.show_tmdb if it.kind == "episode" else it.tmdb,
                                           "tvdb": it.show_tvdb if it.kind == "episode" else None}.items() if v},
                 "episode": {"season": it.season, "episode": it.episode} if it.kind == "episode" else None,
                 "reference": {"runtime_ms": cues[-1].end_ms if cues else 0, "edition": None},
                 "license": "CC-BY-SA-4.0", "official": [], "notes": []}
        base = own if own is not None and mode == "add" else fresh
        notes = {n["id"]: n for n in base.get("notes") or []}
        official = list(base.get("official") or [])
        for n in result["updates"]:  # a note of ours: replaced; a community note: our change on top of it
            notes[n["id"]] = n
            if n["id"] not in official:
                official.append(n["id"])
        for n in result["notes"]:
            notes[n["id"]] = n
            official.append(n["id"])
        track = dict(base, notes=sorted(notes.values(), key=lambda n: n["start_ms"]), official=official)
        track = _with_credits(it, track, base.get("notes") or [])
        problems = validate_track(public_bundle(track))
        if problems:
            raise HTTPException(400, "; ".join(problems[:5]))
        with _commit(key, track_key, before):
            if own is not None and mode == "replace":
                store.backup_track(track_key)
            else:
                record_edits(own, track)
            store.save_track(track_key, track)
        log.info("%s: imported %d new and %d updated notes (%s); %d repeats, %d with problems", it.label,
                 len(result["notes"]), len(result["updates"]), mode, len(result["duplicates"]), len(result["problems"]))
        result.update(_publish_saved(key, cues=cues, origin="imported", where=where))
        result["applied"] = True
        return result

    @app.get("/api/ui/items/{key}/share")
    def share_links(key: str, rev: str | None = None, note: str | None = None):
        """Prepare drafts of saved local notes. The page handles oversized single notes by offering a copy."""
        it = service.items.get(key)
        if it is None or not it.track_key:
            raise HTTPException(404)
        before = _track_rev(it.track_key)
        if rev is not None and rev != before:
            raise HTTPException(409, "These facts have changed. Reload the page before sharing.")
        bundle, cues = service.bundle_for_item(it, "both")
        notes = [n for n in service.to_share(it.track_key, cues=cues) if share_proof(n)]
        if note is not None:
            notes = [n for n in notes if n["id"] == note]
        own = store.load_track(it.track_key) or {}
        if _track_rev(it.track_key) != before:
            raise HTTPException(409, "These facts have changed. Reload the page before sharing.")
        bundle = _share_title(it, bundle or own)
        runtime = (own.get("reference") or {}).get("runtime_ms")
        similar = []
        links = share_batches(notes, bundle, store.settings.community_repo or COMMUNITY_REPO,
                              runtime_ms=runtime, similar=similar)
        result = {"notes": len(notes), "links": links}
        if similar:
            result["similar"] = similar
        return result

    @app.get("/api/ui/items/{key}/subtitles")
    def item_subtitles(key: str):
        """The dialogue around the notes, for the review page's context."""
        from ..media import NoSubtitles
        it = service.items.get(key)
        video = service.local_video(it) if it else None
        if not video:
            return []
        try:
            cues, _ = service.dialogue(video, key)
        except NoSubtitles:
            return []
        return [{"start_ms": c.start_ms, "text": c.text} for c in cues]

    @app.post("/api/ui/setup/finish")
    def setup_finish(add_facts: bool = False):
        """add_facts also queues every title the community covers. It never calls an AI provider."""
        s = store.settings
        if not s.setup_complete:
            if not s.sources():
                raise HTTPException(400, "Go back to step 1 and choose where your media is.")
            if not library_chosen():
                raise HTTPException(400, "Go back to step 2 and pick at least one library.")
            store.update_settings(setup_complete=True, first_version=HIGHLIGHTS[0][0])
        queued = len(owed_facts(store, service, set(), asked=True)) if add_facts else 0
        return {"ok": True, "queued": queued}

    @app.get("/api/ui/setup/trouble")
    def setup_trouble():
        """What would keep facts from reaching the chosen library, said while it's being set up."""
        ensure_scanned()
        return {"trouble": service.write_trouble()}

    # ---------------- Public API v1 ----------------
    def _find_track(track_id: str, source: str | None = "server", cues=None) -> tuple[str, dict]:
        """source: server (saved here), community, or both; None means the server's setting."""
        if source is not None and source not in SOURCES:
            raise HTTPException(400, f"source must be one of {', '.join(SOURCES)}")
        tid = track_id.strip("/")
        candidates = [c for c in (tid, f"movies/{tid}", f"movies/tmdb-{tid}") if TRACK_KEY.fullmatch(c)]
        for c in candidates:
            t = service.bundle_for(c, source, cues=cues)
            if t:
                return c, t
        raise HTTPException(404, "No track for that ID")

    def _pick(which: str | None, level: str | None, lang: str | None, categories: str | None = None,
              spoilers: bool | None = None) -> tuple:
        if which and which not in SETS:
            raise HTTPException(400, f"set must be one of {', '.join(SETS)}")
        if level and level not in LEVELS:
            raise HTTPException(400, f"level must be one of {', '.join(LEVELS)}")
        if lang is not None and not re.fullmatch(r"[a-z]{2,3}(-[A-Z]{2})?", lang):
            raise HTTPException(400, "lang must be a language tag like en, es or pt-BR")
        cats = None
        if categories is not None:  # ?categories=goofs,music ; an empty value means every category
            cats = [c.strip() for c in categories.split(",") if c.strip()]
            try:
                expand_categories(cats)
            except ValueError as e:
                raise HTTPException(400, str(e))
        return which, level, lang, cats, spoilers

    @app.get("/.well-known/factrack")
    def well_known():
        """SPEC 10.1: lets an app that was given only this server's address find out what it offers."""
        return {"factrack": "0.2", "name": store.settings.plex_name or "factrack-server", "api": "/api/v1",
                "classes": ["Server", "Reader", "Merger", "Fitter", "Renderer"],
                "sources": list(SOURCES), "formats": ["json", "srt", "vtt"],
                "generate": bool(store.settings.app_generate and store.settings.ai_provider != "none"),
                "more": bool(store.settings.app_generate and store.settings.ai_provider != "none"),
                "repositories": [{"name": shown(n), "url": shown(u)} for n, u in service.community_sources()],
                "libraries": _libraries(), "match": True, "quality": True, "highlights": True,
                "now_playing": (store.settings.sources() or [None])[0] in ("plex", "jellyfin", "emby")}

    def _libraries() -> list[dict]:
        s = store.settings
        names = {"plex": s.plex_name, "jellyfin": s.jellyfin_name, "emby": s.emby_name, "files": "Media folders"}
        return [{"id": src, "kind": src, "name": names.get(src) or plexmod.media_app(src)} for src in s.sources()]

    def _to_cut(track: dict, edition: str | None, duration_ms: int | None) -> dict:
        """SPEC 6.7: an app without dialogue for its copy says which cut it plays; move the notes to that cut."""
        if duration_ms is not None and duration_ms < 1:
            raise HTTPException(400, "duration_ms must be a whole number of milliseconds from 1 up")
        if not edition and not duration_ms:
            return track
        return client.to_cut(track, edition, duration_ms)[0]

    # The last list built in full, per source, kept on disk so the first list after a restart needn't wait for
    # every title to be built again (about 16 s on a real library). A saved row is used only while its title's
    # notes and its community index entry are what they were when it was saved, and only until this start's
    # first full build is done.
    saved_path = store.root / "cache" / "track-list.json"
    lists_lock = threading.Lock()
    warm: set[str] = set()      # sources whose list has been built in full since this start
    building: set[str] = set()  # sources being built in full in the background now
    saved: dict[str, dict] = {}
    try:
        _data = json.loads(saved_path.read_text(encoding="utf-8"))
        if isinstance(_data, dict) and _data.get("format") == 1 and isinstance(_data.get("lists"), dict):
            saved.update({k: v for k, v in _data["lists"].items() if k in SOURCES and isinstance(v, dict)})
    except (OSError, ValueError):
        pass

    def save_list(source: str, rows: dict[str, tuple]) -> None:
        entry = {k: {"print": p, "row": r} for k, (p, r) in rows.items() if p}
        with lists_lock:
            if saved.get(source) == entry:
                return
            saved[source] = entry
            try:
                saved_path.parent.mkdir(parents=True, exist_ok=True)
                Store._write_json(saved_path, {"format": 1, "lists": saved})
            except OSError as e:
                log.warning("Couldn't save the title list: %s", e)

    def build_list(source: str) -> None:
        try:
            ensure_scanned(patience=None)
            track_list(source)
        except Exception:
            log.exception("Couldn't build the title list")
        finally:
            with lists_lock:
                building.discard(source)

    def build_list_later(source: str) -> None:
        with lists_lock:
            if source in building:
                return
            building.add(source)
        threading.Thread(target=build_list, args=(source,), daemon=True, name="build-track-list").start()

    def track_list(source: str | None, quick: bool = False) -> list[dict]:
        """Every title with notes from `source`, counted as GET /api/v1/tracks/{id} serves them. A title whose notes
        haven't changed is counted from what was last built, and built again in the background once that's a few
        minutes old: building every title on request (each fitted to its dialogue) took longer than apps wait.

        quick (the first lists after a start, before the first full build is done): a title isn't built on request
        when its row can be known without: from the list saved at the last full build, when nothing it depends on
        has changed since, or else from its community index entry (SPEC 3.6), when that alone says what it holds.
        The full build then runs in the background."""
        source = source or store.settings.notes_source
        keys = set(store.all_tracks())
        if source != "server":
            # Library titles the community has notes for. Not every title in the library: checking each of tens of
            # thousands of episodes that have none was most of the list's time on a big library.
            library = service.title_groups().keys()
            if quick and not service.items:  # the libraries aren't read yet since the start
                library = set(saved.get(source) or {})
            listed = community_listed()
            keys |= library if listed is None else library & listed
        out, rows, partial = [], {}, False
        for key in sorted(keys):
            row = service.kept_bundle(key, source, summary=True)
            if quick and row is NOT_KEPT:
                row = None
                kept = (saved.get(source) or {}).get(key)
                if kept and kept.get("print") and kept["print"] == service.list_print(key, source):
                    row = dict(kept["row"])
                elif source != "server" and service.may_have_community_notes(key) and \
                        (e := service.index_entry(key)) is not None:
                    if not (isinstance(e.get("notes"), int) and e["notes"] > 0):
                        continue
                    row = {"id": key, "title": e.get("title"), "ids": e["ids"] if isinstance(e.get("ids"), dict) else {},
                           "languages": sorted(x for x in e.get("languages") or [] if isinstance(x, str)),
                           "notes": e["notes"], "official": e.get("official") if isinstance(e.get("official"), int)
                           else 0}
                if row is not None:  # else neither says: built now, as before
                    partial = True
                    q = service.index_quality(key)
                    if q:
                        row["quality"] = q
                    out.append(row)
                    continue
                row = NOT_KEPT
            if row is NOT_KEPT:
                try:
                    row = title_row(key, service.bundle_for(key, source, stale_ok=True))
                except KeyError:  # a saved file whose name isn't a title id
                    continue
            if row:
                rows[key] = (service.list_print(key, source), row)
                q = service.index_quality(key)  # add current tiers without changing the stored row
                out.append(dict(row, quality=q) if q else row)
        if partial:
            build_list_later(source)
        else:
            save_list(source, rows)
            warm.add(source)
        return out

    def community_listed() -> frozenset | None:
        """Every title the switched-on note repositories list in their indexes (each cached for minutes), or None
        when one has no readable index: then every library title has to be asked about, as before."""
        listed: set = set()
        for _, url in service.community_sources():
            paths = service.index_paths(url)
            if paths is None:
                return None
            listed |= paths
        return frozenset(listed)

    def startup_library():
        """Restore library metadata and interrupted work. A viewer may never request the full list of notes."""
        time.sleep(5)
        ensure_scanned(patience=None)
        try:  # started again with the right user or mount: titles that failed for that go on now, not in ten minutes
            look_again(store, service, {})
            owed_facts(store, service, set())
            service.finish_lost()
            arrived_while_off(store, service)
        except Exception:
            log.exception("Couldn't look again at titles that were waiting")

    shown_highlights: dict = {}  # key -> (the bundle they were worked out from, its highlights)

    @app.get("/api/v1/highlights")
    def list_highlights():
        """SPEC 9.4 for this server's own notes: each title's kinds of fact and first spoiler-free notes, per
        language, from its ranked master. Repositories publish their own highlights.json, which apps read
        directly, so the community's notes aren't repeated here."""
        titles = {}
        for key in sorted(store.all_tracks()):
            b = service.kept_bundle(key, "server")
            if b is NOT_KEPT:
                try:
                    b = service.bundle_for(key, "server", stale_ok=True)
                except KeyError:
                    continue
            if not b:
                continue
            hit = shown_highlights.get(key)
            if hit and hit[0] is b:
                h = hit[1]
            else:
                h = highlights_mod.highlights(b)
                shown_highlights[key] = (b, h)
            if h:
                titles[key] = h
        return {"format": highlights_mod.FORMAT, "titles": titles}

    @app.get("/api/v1/tracks")
    def list_tracks(source: str | None = None):
        """Every title this server serves notes for, from `source` (default: the server's setting), counted as
        GET /api/v1/tracks/{id} serves them: the community's notes, this server's, or both merged."""
        if source is not None and source not in SOURCES:
            raise HTTPException(400, f"source must be one of {', '.join(SOURCES)}")
        quick = (source or store.settings.notes_source) not in warm
        # The first lists after a start don't wait for the libraries to be read when a saved list can stand in.
        ensure_scanned(wait=not (quick and saved.get(source or store.settings.notes_source)))
        return {"tracks": track_list(source, quick), "levels": list(LEVELS), "sets": list(SETS),
                "sources": list(SOURCES), "category_groups": CATEGORY_GROUPS, "categories": CATEGORIES,
                "default": {"spoilers": store.settings.notes_spoilers, "categories": store.settings.notes_categories, "source": store.settings.notes_source,
                            # Maximalist isn't a spec level: apps get the set and level it plays, plus the amount's name
                            "set": pick(store.settings.notes_set, store.settings.notes_level)[0],
                            "level": pick(store.settings.notes_set, store.settings.notes_level)[1],
                            "amount": store.settings.notes_level,
                            "lang": store.settings.notes_lang}}

    @app.get("/api/v1/tracks/{track_id:path}/bundle")
    def track_bundle(track_id: str, source: str | None = None):
        """Everything: the title, its ranked master and every note with translations, for apps that offer
        their own choices. Compile it with the reference compiler (tools/factrack_compile.py)."""
        _, t = _find_track(track_id, source)
        return public_bundle(t)

    @app.get("/api/v1/tracks/{track_id:path}/notes")
    def track_notes(track_id: str, from_ms: int = 0, to_ms: int | None = None, set: str | None = None,
                    level: str | None = None, lang: str | None = None, source: str | None = None,
                    categories: str | None = None, spoilers: bool | None = None, edition: str | None = None,
                    duration_ms: int | None = None):
        _, t = _find_track(track_id, source)
        notes = [n for n in _to_cut(service.playable(t, *_pick(set, level, lang, categories, spoilers)), edition,
                                    duration_ms)["notes"]
                 # on screen at some moment from from_ms to to_ms: start <= t < start + duration (SPEC 5)
                 if n["start_ms"] + n["duration_ms"] > from_ms and (to_ms is None or n["start_ms"] <= to_ms)]
        return {"notes": notes}

    @app.get("/api/v1/tracks/{track_id:path}.srt", response_class=PlainTextResponse)
    def track_srt(track_id: str, top: bool = False, set: str | None = None, level: str | None = None,
                  lang: str | None = None, source: str | None = None, categories: str | None = None,
                  spoilers: bool | None = None, edition: str | None = None, duration_ms: int | None = None):
        _, t = _find_track(track_id, source)
        return to_srt(_to_cut(service.playable(t, *_pick(set, level, lang, categories, spoilers)), edition,
                              duration_ms), store.settings.sub_prefix, position_top=top)

    @app.get("/api/v1/tracks/{track_id:path}.vtt")
    def track_vtt(track_id: str, top: bool = False, set: str | None = None, level: str | None = None,
                  lang: str | None = None, source: str | None = None, categories: str | None = None,
                  spoilers: bool | None = None, edition: str | None = None, duration_ms: int | None = None):
        """The track as WebVTT, for browsers, HLS and Apple players."""
        _, t = _find_track(track_id, source)
        body = to_vtt(_to_cut(service.playable(t, *_pick(set, level, lang, categories, spoilers)), edition,
                              duration_ms), store.settings.sub_prefix, position_top=top)
        return Response(body, media_type="text/vtt; charset=utf-8")

    @app.post("/api/v1/tracks/{track_id:path}/fit")
    async def fit_track(track_id: str, request: Request, set: str | None = None, level: str | None = None,
                        lang: str | None = None, source: str | None = None, categories: str | None = None,
                        spoilers: bool | None = None, ts_zero: int = TS_ZERO):
        """SPEC 10: the track fitted to the caller's copy. POST that copy's dialogue (SubRip or WebVTT, as
        text/plain) and get {"track", "stats"} back, for players that would rather not fit notes themselves."""
        body = await request.body()
        if len(body) > MAX_DIALOGUE_BYTES:
            raise HTTPException(413, "That subtitle file is too big: send at most 5 MB of SubRip or WebVTT text")
        # Reading and fitting take real work, and anyone may call this: do it off the thread that answers every
        # other request, so one big subtitle file can't stop the pages and apps answering meanwhile.
        from starlette.concurrency import run_in_threadpool
        cues = await run_in_threadpool(parse_srt, body.decode("utf-8", errors="replace"), ts_zero)
        if len(cues) > MAX_FIT_CUES:
            raise HTTPException(413, f"That's {len(cues):,} subtitle lines: send one title's dialogue "
                                     f"(at most {MAX_FIT_CUES:,} lines)")

        def fit():
            dialogue = fitting_cues(cues)
            if not dialogue:
                raise HTTPException(400, "No subtitle lines found: send the copy's dialogue as SubRip or WebVTT text")
            _, t = _find_track(track_id, source, cues=dialogue)
            wanted = service.playable(t, *_pick(set, level, lang, categories, spoilers))
            return sync(wanted, dialogue)  # the same facts the subtitle files show
        track, stats = await run_in_threadpool(fit)
        return {"track": track, "stats": stats}

    def _find_more(rating_key: str) -> dict:
        now = _generation(rating_key)
        why = ("This server has no AI set up. Add one in the server's Settings."
               if store.settings.ai_provider == "none" else service.ai_permission("app"))
        if now["state"] in ("queued", "working", "unavailable") or why:
            return dict(now, started=False, can_start=False, reason=now["reason"] or why)
        it = service.items[rating_key]
        bundle, _ = service.bundle_for_item(it)
        if not (bundle or {}).get("notes"):
            return dict(now, started=False, reason="This title has no facts yet: ask for facts first (generate).")
        log.info("An app asked to find more notes for %s", now["title"])
        service.enqueue(rating_key, "app-more")
        return dict(_generation(rating_key), started=True)

    def _item_for_track(track_id: str) -> str:
        """The Plex item a track belongs to (the copy with a video this server can read, when there are several)."""
        keys = [k for k, it in list(service.items.items()) if it.track_key == track_id.strip("/")]
        if not keys:
            raise HTTPException(404, "No title in this server's libraries has that track")
        return next((k for k in keys if service.local_video(service.items[k])), keys[0])

    @app.get("/api/v1/tracks/{track_id:path}/quality")
    def track_quality(track_id: str):
        """SPEC 10: each repository's quality tiers for a title (SPEC 3.8), the default first."""
        tid = track_id.strip("/")
        for c in (tid, f"movies/{tid}", f"movies/tmdb-{tid}"):
            if TRACK_KEY.fullmatch(c):
                repos = service.quality(c)
                if repos:
                    return {"repositories": repos}
        raise HTTPException(404, "No repository grades that title")

    @app.get("/api/v1/tracks/{track_id:path}/more")
    def find_more_status(track_id: str):
        """SPEC 10 (optional): how Find more for this title is going; the same answer as Plex's /generate."""
        ensure_scanned()
        return _generation(_item_for_track(track_id))

    @app.post("/api/v1/tracks/{track_id:path}/more")
    def find_more(track_id: str):
        """SPEC 10 (optional): Find more. The title keeps every note; the AI looks for facts none of them covers
        and adds them, clear of the moments the existing notes appear. Same proof rules as every AI note, none
        reviewed, counts toward the AI limits. Poll GET of this address; new notes show up in the track."""
        ensure_scanned()
        return _find_more(_item_for_track(track_id))

    @app.get("/api/v1/tracks/{track_id:path}")
    def get_track(track_id: str, set: str | None = None, level: str | None = None, lang: str | None = None,
                  source: str | None = None, categories: str | None = None, spoilers: bool | None = None,
                  edition: str | None = None, duration_ms: int | None = None):
        """The ready-to-play track: the server's chosen set/level/language/source/categories unless you pass
        ?set=&level=&lang=&source=&categories= (source: server, community or both; categories: e.g. goofs,music).
        An app with no dialogue for its copy can pass ?edition= (e.g. Theatrical Cut) and ?duration_ms= to get the
        notes moved to that cut (SPEC 6.7)."""
        _, t = _find_track(track_id, source)
        return _to_cut(service.playable(t, *_pick(set, level, lang, categories, spoilers)), edition, duration_ms)

    @app.get("/api/v1/plex/{rating_key}/notes")
    def plex_item_notes(rating_key: str, set: str | None = None, level: str | None = None, lang: str | None = None,
                        source: str | None = None, categories: str | None = None, spoilers: bool | None = None,
                        version: int | None = None):
        """Notes for one Plex item, already picked and timed to that exact file. The easiest way for a player
        app to show Factrack: it knows the ratingKey of what's playing; the server does the matching."""
        ensure_scanned()
        it = service.items.get(rating_key)
        return _item_notes(it, set, level, lang, source, categories, spoilers, _notes_video(it, version))

    def _notes_video(it, version: int | None) -> Path | None:
        if it is None or version is None:
            return None  # keep the default first available video
        if it.source in ("plex", *jfmod.KINDS):
            video = service.media_version(it, version)
            if video is None:
                raise HTTPException(404, f"That {it.app} version is unavailable. Check the file and refresh the library.")
            return video
        return _file_version(it, version) if it.source == "files" and version else None

    def _item_notes(it, set, level, lang, source, categories, spoilers, video: Path | None = None):
        if it is None or not it.track_key:
            raise HTTPException(404, "Not in Factrack's libraries")
        if source is not None and source not in SOURCES:
            raise HTTPException(400, f"source must be one of {', '.join(SOURCES)}")
        bundle, cues = service.bundle_for_item(it, source, video=video)
        if bundle is None:
            raise HTTPException(404, "No track for this title yet")
        track = service.playable(bundle, *_pick(set, level, lang, categories, spoilers))
        fitted, stats = service.fit_for_video(track, cues, video, it.rating_key, bundle=bundle)
        as_written = {n["id"]: n for n in track["notes"]}  # contributions carry the times the notes were written on
        repo = store.settings.community_repo or COMMUNITY_REPO
        # Where each note comes from, so a player mixing sources can say so: "community" for a note the community
        # repository has under this id, "server" for one written or kept here.
        # A community note changed here (same id, other words) is this server's. Compared in the track's language,
        # so a community note shown in a translation is still the community's.
        theirs = {}
        for b in service.community_bundles(it.track_key):
            for n in b.get("notes") or []:
                if isinstance(n, dict) and isinstance(n.get("id"), str) and isinstance(n.get("text"), str):
                    theirs.setdefault(n["id"], (note_text(n, track["language"]) or {}).get("text"))
        return {"key": it.track_key, "title": it.label, "ids": track.get("ids") or {}, "language": track["language"],
                "selection": track["selection"], "fitted_to_file": _has_fit(stats), "sync": stats,
                "notes": [dict({k: v for k, v in n.items() if k != "sync"},
                               contribute_url=share_note_url(as_written[n["id"]], track, repo),
                               **{"from": "community" if theirs.get(n["id"], n) == as_written[n["id"]].get("text") else "server"})
                          for n in fitted["notes"]]}

    def _generation(key: str) -> dict:
        """Where writing notes for one Plex item stands, in words a viewer can be shown (see POST below)."""
        it = service.items[key]
        st = store.get_state(key)
        status = st.get("status") or "new"
        s = store.settings
        own = store.load_track(it.track_key) if it.track_key else None
        live = st.get("live") or {}
        out = {"title": it.label, "state": "idle", "message": st.get("message") or "", "progress": None,
               "notes": len((own or {}).get("notes") or []), "covered": (live.get("covered") or []) if status == "working" else [],
               "unreviewed": count_unchecked(own) > 0,  # SPEC 5: AI notes no person has checked
               "can_start": False, "reason": None, "queue_position": None}
        if not it.track_key:
            return dict(out, state="unavailable", reason=it.unmatched_reason(), message=it.unmatched_reason())
        if status == "queued" or service._triggers.get(key):
            pos = service.queue.position(key)
            return dict(out, state="queued", progress=0, queue_position=pos,
                        message="Next in line." if pos in (None, 1) else f"Waiting: {pos - 1} titles are ahead of this one.")
        if status == "working":
            return dict(out, state="working", progress=st.get("progress") or 0.05)
        if status in ("ready", "empty", "review"):
            # What a viewer gets: the community's notes with this server's, as the title page and Plex show them.
            b, _ = service.bundle_for_item(it)
            n, ai = len((b or {}).get("notes") or []), count_unchecked(b)
            return dict(out, state="done", progress=1, notes=n, unreviewed=ai > 0,
                        message=("1 fact ready." if n == 1 else f"{n} facts ready.")
                        + ("" if not ai else " Written by AI and not yet checked by a person." if ai == n
                           else f" {ai} written by AI and not yet checked by a person."))
        if status in ("error", "no-subs", "no-sources", "skipped"):
            out.update(state="failed", reason=out["message"])
        if kept := service._own_not_shown(it.track_key):  # (it has facts: asking again would end the same way)
            return dict(out, reason=kept)
        why = ("This server has no AI set up. Add one in the server's Settings." if s.ai_provider == "none"
               else service.ai_permission("app"))
        # Why it failed, and what stops another try (a limit reached, apps not allowed), both in words to show.
        return dict(out, can_start=why is None, reason=" ".join(r for r in (out["reason"], why) if r) or None)

    @app.get("/api/v1/plex/{rating_key}/generate")
    def generation_status(rating_key: str):
        """How writing notes for this title is going: poll it (every few seconds) while showing progress."""
        ensure_scanned()
        if rating_key not in service.items:
            raise HTTPException(404, "Not in Factrack's libraries")
        return _generation(rating_key)

    @app.post("/api/v1/plex/{rating_key}/generate")
    def generate_now(rating_key: str, from_ms: int = 0, fill: bool = False, more: bool = False):
        """For a title with no notes, have the AI write some now, for someone about to watch it from from_ms. With
        fill=true (the Maximalist amount), the title keeps its notes and the AI writes notes only for stretches of
        dialogue that have none for the server's fill_every_s; poll this the same way. Notes
        for the next 20 minutes from there come first, so a player can start right away and show each note as it
        arrives (poll /notes). Same proof rules as every AI note: each cites its source, and none is reviewed.
        Counts toward the server's AI limits. Answers like GET, with started: true when it was queued."""
        ensure_scanned()
        if rating_key not in service.items:
            raise HTTPException(404, "Not in Factrack's libraries")
        if from_ms < 0:
            raise HTTPException(400, "from_ms must be 0 or more")
        now = _generation(rating_key)
        if more:  # Find more: a title that has notes gets new facts, anywhere, that none of its notes covers
            return _find_more(rating_key)
        if fill:  # Maximalist: notes for the empty stretches of a title that already has some
            why = ("This server has no AI set up. Add one in the server's Settings."
                   if store.settings.ai_provider == "none" else service.ai_permission("app"))
            if now["state"] in ("queued", "working", "unavailable") or why:
                return dict(now, started=False, can_start=False, reason=now["reason"] or why)
            it = service.items[rating_key]
            if not service.gaps_for(it.track_key, cues=service.item_dialogue(it)):
                return dict(now, started=False, reason="No empty stretches to fill.")
            log.info("An app asked to fill the empty stretches of %s", now["title"])
            service.enqueue(rating_key, "app-fill")
            return dict(_generation(rating_key), started=True)
        if now["state"] in ("queued", "working", "done", "unavailable") or not now["can_start"]:
            return dict(now, started=False)
        log.info("An app asked for notes for %s (from %s)", now["title"], from_ms)
        service.enqueue(rating_key, "app", from_ms=from_ms)
        return dict(_generation(rating_key), started=True)

    # ---------------- Apps: any media library (SPEC 10, Media libraries) ----------------
    def _media_key(library: str, item: str) -> str:
        """A library's own id for a title, as this server's key. Plex keys are Plex's ratingKeys."""
        if library not in store.settings.sources():
            raise HTTPException(404, f"This server has no {library} library")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", item or ""):
            raise HTTPException(404, "Not in Factrack's libraries")
        return item if library == "plex" else folders_mod.item_key(item) if library == "files" else jfmod.item_key(library, item)

    @app.get("/api/v1/media")
    def media_libraries():
        """Where this server's titles come from: an app asks for notes by that library's own ids below."""
        return {"libraries": _libraries()}

    @app.get("/api/v1/media/{library}/{item}/notes")
    def media_item_notes(library: str, item: str, set: str | None = None, level: str | None = None,
                         lang: str | None = None, source: str | None = None, categories: str | None = None,
                         spoilers: bool | None = None, version: int | None = None):
        """Notes for one title of a library, picked and already timed to that exact file (SPEC 10). item is Plex's
        ratingKey, Jellyfin's or Emby's item id, or for media folders the file id from /match or /api/v1/media/files."""
        key = _media_key(library, item)
        ensure_scanned()
        it = service.items.get(key)
        if it is not None and not it.track_key:
            raise HTTPException(404, it.unmatched_reason())
        return _item_notes(it, set, level, lang, source, categories, spoilers, _notes_video(it, version))

    @app.get("/api/v1/media/{library}/{item}/generate")
    def media_generation_status(library: str, item: str):
        return generation_status(_media_key(library, item))

    @app.post("/api/v1/media/{library}/{item}/generate")
    def media_generate_now(library: str, item: str, from_ms: int = 0, fill: bool = False, more: bool = False):
        return generate_now(_media_key(library, item), from_ms, fill, more)

    @app.get("/api/v1/media/files")
    def media_files(request: Request, q: str = "", limit: int = 200, offset: int = 0):
        """The titles in the media folders, for an app that plays them from this server. Like the videos
        themselves, the list of what you own goes only to devices on your own network. A big collection
        comes a page at a time: ask again from `next_offset` until it is null."""
        _lan_only(request)
        ensure_scanned()
        ql = q.lower().strip()
        out = []
        for key, it in list(service.items.items()):
            if it.source != "files" or (ql and ql not in it.label.lower()):
                continue
            out.append({"id": key.split("-", 1)[1], "title": it.label, "kind": it.kind, "year": it.year,
                        "key": it.track_key, "show": it.show_title, "season": it.season, "episode": it.episode,
                        "name": Path(it.files[0]).name if it.files else "",
                        "stream": f"/api/v1/media/files/{key.split('-', 1)[1]}/stream"})
        # The id breaks ties, so two pages never share a file or skip one.
        out.sort(key=lambda x: ((x["show"] or x["title"] or "").lower() + f"{x['season'] or 0:04}{x['episode'] or 0:05}",
                                x["id"]))
        start = max(0, min(offset, len(out)))
        page = out[start:start + max(1, min(limit, 5000))]
        end = start + len(page)
        return {"files": page, "total": len(out), "offset": start, "next_offset": end if end < len(out) else None}

    def _lan_only(request: Request) -> None:
        """Your video files go only to devices on your own network (an Apple TV, a laptop), never across the
        internet, even with this server published behind a reverse proxy."""
        def private(host: str) -> bool:
            try:
                host = host.strip()
                if host.startswith("["):  # [fd00::5]:4711
                    host = host[1:].split("]", 1)[0]
                elif host.count(":") == 1:  # 192.168.1.5:4711
                    host = host.split(":", 1)[0]
                ip = ipaddress.ip_address(host)
                ip = getattr(ip, "ipv4_mapped", None) or ip  # ::ffff:192.168.1.5 is 192.168.1.5
                # 100.64.0.0/10 is what Tailscale and other private overlays give your own devices.
                return ip.is_private or ip.is_loopback or ip.is_link_local or ip in ipaddress.ip_network("100.64.0.0/10")
            except ValueError:
                return False
        hops = [request.client.host if request.client else ""]
        fwd = request.headers.get("x-forwarded-for") or ""
        hops += [h for h in fwd.split(",") if h.strip()]
        # RFC 7239 names are case-insensitive (For=, FOR=); a for= that isn't an address (unknown, _hidden) or a
        # proxy that reports the visitor only as X-Real-IP must not pass as "nobody outside".
        hops += [h.strip().strip('"') for h in re.findall(r"(?i)\bfor\s*=\s*(\"[^\"]*\"|[^;,\s]+)",
                                                             request.headers.get("forwarded") or "")]
        hops += [h for h in (request.headers.get("x-real-ip") or "").split(",") if h.strip()]
        if not all(private(h) for h in hops):
            raise HTTPException(403, "Videos play only on your own network")
        _known_address(request)

    def _known_address(request: Request) -> None:
        """What you own isn't told to a web page that pointed its own domain at this server (DNS rebinding): to a
        browser that page is this server, and it is on your network. With a password set, your own domain can't be told
        from a stranger's unless FACTRACK_ALLOWED_HOSTS names it."""
        host = request.headers.get("host") or ""
        if (not store.settings.ui_password_hash or auth.allowed_hosts()) and not auth.host_is_local(host):
            log.warning("Refused %s at address %s", request.scope["path"], host[:200])
            raise HTTPException(403, "Refused: use Factrack's home-network address, or add this address to "
                                     "FACTRACK_ALLOWED_HOSTS.")

    def _file_version(it, version: int) -> Path:
        videos = service.local_videos(it) if it else []
        if not videos:
            raise HTTPException(404, "That file isn't there any more")
        return videos[min(max(version, 0), len(videos) - 1)]

    @app.get("/api/v1/media/files/{item}/stream")
    def stream_file(item: str, request: Request, version: int = 0):
        """The video itself, with seeking (HTTP range requests), for a player on your network (SPEC 10)."""
        _lan_only(request)
        key = _media_key("files", item)
        ensure_scanned()
        it = service.items.get(key)
        video = _file_version(it, version)
        return FileResponse(video, filename=video.name, content_disposition_type="inline")

    def _file_subtitles(item: str, version: int) -> list[dict]:
        key = _media_key("files", item)
        ensure_scanned()
        it = service.items.get(key)
        return media_mod.viewer_subtitles(_file_version(it, version))

    def _subtitle_id(path: Path) -> str:
        # A downloader can change the sort order between listing and playing. Identify the
        # selected file by its name and folder so a re-sync in place keeps working.
        import hashlib
        return hashlib.sha256(os.fsencode(path)).hexdigest()[:24]

    @app.get("/api/v1/media/files/{item}/subtitles")
    def file_subtitles(item: str, request: Request, version: int = 0):
        """The subtitle files beside a video (Movie.en.srt, Movie.en.forced.srt, Subs/English.srt), for a player on
        your network to offer the viewer (SPEC 10). Factrack's own trivia tracks are left out."""
        _lan_only(request)
        subs = _file_subtitles(item, version)
        return {"subtitles": [{"id": i, "language": s["language"], "forced": s["forced"], "sdh": s["sdh"],
                               "format": s["format"], "name": s["path"].name,
                               "url": f"/api/v1/media/files/{item}/subtitles/{i}?track={_subtitle_id(s['path'])}"
                                      + (f"&version={version}" if version else "")}
                              for i, s in enumerate(subs)]}

    @app.get("/api/v1/media/files/{item}/subtitles/{n}")
    def file_subtitle(item: str, n: int, request: Request, version: int = 0, track: str | None = None):
        """One subtitle file beside the video, as it is on disk (SPEC 10)."""
        _lan_only(request)
        subs = _file_subtitles(item, version)
        if track is None:  # older players address the current list by position
            selected = subs[n] if 0 <= n < len(subs) else None
        else:
            selected = next((s for s in subs if _subtitle_id(s["path"]) == track), None)
        if selected is None:
            raise HTTPException(404, "No such subtitle file")
        p = selected["path"]
        kind = {"vtt": "text/vtt"}.get(selected["format"], "text/plain")
        try:
            charset = media_mod.text_charset(p)
        except OSError:
            raise HTTPException(404, "No such subtitle file")
        return FileResponse(p, filename=p.name, media_type=f"{kind}; charset={charset}", content_disposition_type="inline")

    lookups_seen: dict[tuple, tuple[float, dict | None]] = {}
    lookups_running = threading.BoundedSemaphore(2)

    def _lookup_by_name(title: str, year, kind: str) -> dict | None:
        """A title looked up in the catalogue by name, remembered (a miss for ten minutes, a hit for a day). Anyone
        who can reach this server can call /match, so without this each call was a new request to Wikidata, and
        any number ran at once: a loop could get this server's address refused there and tie up every worker."""
        title = title[:200]
        sig = (lookup_mod.norm(title), year, kind)
        seen = lookups_seen.get(sig)
        if seen and time.monotonic() - seen[0] < (86400 if seen[1] else 600):
            return seen[1]
        if not lookups_running.acquire(timeout=10):
            raise HTTPException(503, "Busy looking up other titles: try again in a moment")
        try:
            with httpx.Client(transport=service.lookup_transport, timeout=20) as c:
                hit = lookup_mod.best(lookup_mod.search(title, year, kind, client=c), title, year, kind)
        except httpx.HTTPError:
            return None  # not remembered: the catalogue may answer next time
        finally:
            lookups_running.release()
        if len(lookups_seen) >= 2000:
            lookups_seen.clear()
        lookups_seen[sig] = (time.monotonic(), hit)
        return hit

    @app.get("/api/v1/match")
    def match(request: Request, name: str = "", hash: str = "", size: int = 0):
        """Which title is this file? From its path or name and/or its hash and size (SPEC 10, Appendix D)."""
        _known_address(request)
        if not name and not hash:
            raise HTTPException(400, "Give the file's name, its hash and size, or both")
        if hash and not re.fullmatch(r"[0-9a-fA-F]{16}", hash):
            raise HTTPException(400, "hash is 16 hexadecimal digits (the OpenSubtitles hash)")
        ensure_scanned()
        hash = hash.lower()
        # A file this server has: the same hash and size, or the same file name. A name that two titles' files share
        # (Show A/S01E01.mkv, Show B/S01E01.mkv) is settled by its folder's name, else it settles nothing.
        asked = PurePosixPath(name.replace("\\", "/")) if name else None
        hits = []
        for key, it in list(service.items.items()):
            if it.source != "files" or not it.track_key or hash and hits:  # the same copy: sure, look no further
                continue
            for f in it.files:
                if asked and asked.name != Path(f).name:
                    continue
                if hash:
                    try:
                        if Path(f).stat().st_size != size or service.file_hash(f) != hash:
                            continue
                    except OSError:
                        continue
                hits.append((key, it, Path(f)))
                break
        if not hash and len({it.track_key for _, it, _ in hits}) > 1:
            hits = [h for h in hits if len(asked.parts) > 1 and h[2].parent.name == asked.parent.name]
            hits = hits if len({it.track_key for _, it, _ in hits}) == 1 else []
        if hits:
            key, it, _ = hits[0]
            return {"key": it.track_key, "title": it.label, "year": it.year, "kind": it.kind,
                    "by": it.extra.get("by") or "tag", "same_copy": bool(hash), "file": key.split("-", 1)[1]}
        found = client_identify(name) if name else None
        if found and found["key"]:
            own = store.load_track(found["key"]) or {}
            ref = own.get("reference") or {}
            return {"key": found["key"], "title": found["title"], "year": found["year"], "kind": found["kind"],
                    "by": found["by"], "same_copy": bool(hash and ref.get("hash") == hash and ref.get("size") == size)}
        if found and found.get("title"):
            hit = _lookup_by_name(found["title"], found["year"], found["kind"])
            if hit:
                ids = hit["ids"]
                show = ids.get("imdb") or (f"tmdb-{ids['tmdb']}" if ids.get("tmdb") else f"tvdb-{ids['tvdb']}" if ids.get("tvdb") else None)
                key = (f"tv/{show}/s{found['season']:02}e{found['episode']:02}" if found["kind"] == "episode" and show
                       and found["season"] is not None and found["episode"] is not None
                       else f"movies/{show}" if found["kind"] == "movie" and show and not show.startswith("tvdb-") else None)
                if key:
                    return {"key": key, "title": hit["title"], "year": hit.get("year"), "kind": found["kind"], "by": "name",
                            "same_copy": False}
        raise HTTPException(404, "Couldn't tell which title that is")

    wrong_key_said = [0.0]

    def _wrong_webhook_key(app_name: str) -> None:
        """Said once in ten minutes: a media server still holding an old address sends one for every play, and each
        wrote its own warning."""
        if time.monotonic() - wrong_key_said[0] > 600 or not wrong_key_said[0]:
            wrong_key_said[0] = time.monotonic()
            log.warning("%s webhook without the right key: ignored. Copy the webhook address from Factrack's Settings "
                        "into %s again.", app_name, app_name)

    @app.post("/api/v1/media/webhook")
    async def media_webhook(request: Request, kind: str = "jellyfin"):
        """Jellyfin's Webhook plugin or Emby's webhooks (Settings shows the address): new titles get notes right away."""
        if not auth.same(request.query_params.get("key", ""), store.settings.webhook_key):
            _wrong_webhook_key(plexmod.media_app(kind) if kind in jfmod.KINDS else "The media server")
            raise HTTPException(403, "This webhook address needs its key. Copy it from Factrack's Settings page.")
        if kind not in jfmod.KINDS:
            raise HTTPException(400, "kind must be jellyfin or emby")
        try:
            payload = await request.json()
        except (ValueError, RecursionError):
            try:
                form = await request.form()
                payload = json.loads(str(form.get("data") or "{}"))
            except (ValueError, RecursionError, TypeError):
                payload = None
        if not isinstance(payload, dict):
            return {"ok": False}
        event = str(payload.get("NotificationType") or payload.get("Event") or "")
        it = payload.get("Item") if isinstance(payload.get("Item"), dict) else {}
        item_id = str(payload.get("ItemId") or it.get("Id") or "")
        active = store.settings.sources()
        if active and kind not in active:
            return {"ok": True}  # old webhook after a switch
        key = jfmod.item_key(kind, item_id) if item_id else ""
        log.info("%s webhook: %s for %s", kind.title(), event, key or "nothing")
        if event in ("ItemAdded", "library.new") and store.settings.auto_new_media:
            with new_lock:
                if len(new_pending) < 500:
                    new_pending.append((service.connection_revision, key, {}))
                start = not new_busy
                new_busy[:] = [True]
            if start:
                threading.Thread(target=_webhook_new_batch, daemon=True).start()
        elif event in ("PlaybackStart", "playback.start") and key:
            _webhook_play(key)
        return {"ok": True}

    folder_lock, folder_news, folder_busy = threading.Lock(), {"files": {}, "last": 0.0, "first": 0.0}, []

    @app.post("/api/v1/files/webhook", include_in_schema=False)  # (its name when only Radarr and Sonarr had it)
    @app.post("/api/v1/apps/webhook")
    async def apps_webhook(request: Request):
        """The programs around your media server (Settings shows the address and what to do in each): Radarr and Sonarr
        when they import, upgrade, rename or delete a file, Seerr when a request is available, Tautulli when something is
        added or played, Bazarr when it saved subtitles. Looked at within minutes, not at the next scheduled check."""
        if not auth.same(request.query_params.get("key", ""), store.settings.webhook_key):
            _wrong_webhook_key("Radarr, Sonarr, Seerr, Tautulli or Bazarr")
            raise HTTPException(403, "This webhook address needs its key. Copy it from Factrack's Settings page.")
        revision = service.connection_revision
        news = arrivals.read(await request.body())
        if revision != service.connection_revision:
            return {"ok": True}
        if not news.app:
            return {"ok": False}
        log.info("%s webhook: %s", news.app, news.event or "no event")
        source = (store.settings.sources() or [""])[0]
        if news.playing and source == "plex":
            _webhook_play(news.playing)
        if not news.look or not service.note_arrival(revision, news.files):
            return {"ok": True}
        with folder_lock:
            if revision != service.connection_revision:
                return {"ok": True}
            now = time.monotonic()
            if folder_news.get("revision") != revision:
                folder_news.update(revision=revision, files={}, first=now)
            for name, hit in news.files.items():
                path = hit.get("path") or name
                if path in folder_news["files"] or len(folder_news["files"]) < arrivals.MAX_NAMES:
                    folder_news["files"][path] = hit
            folder_news["last"] = now
            start = not folder_busy
            if start:
                folder_busy[:] = [True]
                folder_news["first"] = now
        if start:
            threading.Thread(target=_folder_news, daemon=True).start()
        return {"ok": True}

    def _folder_news():
        """One look at the folders once a run of imports has gone quiet (a season pack sends one per episode)."""
        while True:
            time.sleep(1)
            with folder_lock:
                now = time.monotonic()
                if now - folder_news["last"] < FOLDER_QUIET_S and now - folder_news["first"] < FOLDER_WAIT_S:
                    continue
                names, folder_news["files"] = folder_news["files"], {}
                revision = folder_news["revision"]
                folder_busy.clear()
            break
        try:
            if revision == service.connection_revision and store.settings.auto_new_media:
                look_in_folders(store, service, names)
        except Exception:  # noqa: BLE001 - the next scheduled check finds them
            log.exception("Webhook: couldn't look at the media folders")

    @app.post("/api/v1/plex/webhook")
    async def plex_webhook(request: Request):
        """Point Plex (Settings > Webhooks, needs Plex Pass) here to pick up new media right away."""
        if not auth.same(request.query_params.get("key", ""), store.settings.webhook_key):
            _wrong_webhook_key("Plex")
            raise HTTPException(403, "This webhook address needs its key. Copy it from Factrack's Settings page.")
        try:
            form = await request.form()
            raw = form.get("payload", "{}")
            payload = json.loads(raw) if isinstance(raw, str) else None
        except (ValueError, RecursionError, TypeError):
            payload = None
        meta = payload.get("Metadata") if isinstance(payload, dict) else None
        if not isinstance(payload, dict) or not isinstance(meta or {}, dict):
            return {"ok": False}  # not a Plex webhook
        meta = meta or {}
        key = str(meta.get("ratingKey", ""))
        log.info("Plex webhook: %s for %s (%s)", payload.get("event"), meta.get("title"), key)
        if payload.get("event") == "library.new" and store.settings.auto_new_media:
            with new_lock:  # a burst of events (a whole season, or someone flooding the address) means one Plex scan
                if len(new_pending) < 500:
                    new_pending.append((service.connection_revision, key, meta))
                start = not new_busy
                new_busy[:] = [True]
            if start:
                threading.Thread(target=_webhook_new_batch, daemon=True).start()
        elif payload.get("event") in ("media.play", "media.resume"):
            _webhook_play(key)
        return {"ok": True}

    def _webhook_play(key: str):
        """Someone started watching: write notes now if the title has none (and the limits allow), or look again for
        subtitles that weren't there before (often picked in the player just now). A file holding two episodes plays
        both, and the media app names only one of them."""
        if key not in service.items:
            return
        files = set(service.items[key].files)
        for k in [key] + [k for k, it in list(service.items.items()) if k != key and files & set(it.files)]:
            status = store.get_state(k).get("status") or "new"
            if status == "no-subs" or (store.settings.ai_when == "play" and status in ("new", "missing")):
                service.enqueue(k, "play")

    new_lock, new_pending, new_busy = threading.Lock(), [], []

    def _webhook_new_batch():
        while True:
            time.sleep(30)  # give Plex a moment to finish matching the items
            with new_lock:
                batch = new_pending[:]
                new_pending.clear()
                if not batch:
                    new_busy.clear()
                    return
            if not store.settings.auto_new_media or not any(rev == service.connection_revision for rev, _, _ in batch):
                continue
            try:
                service.scan()
            except Exception as e:  # any failure: this worker must live on, or every later webhook is ignored
                log.warning("Webhook: couldn't read the libraries (%s). The next scheduled check picks the new "
                            "titles up.", e)
                continue
            for revision, key, meta in batch:
                if revision != service.connection_revision or not store.settings.auto_new_media:
                    continue
                try:
                    _webhook_new(key, meta)
                except Exception:
                    log.exception("Plex webhook: couldn't queue %s", key)

    def _webhook_new(key: str, meta: dict | None = None):
        meta = meta or {}
        if key in service.items:
            # and the other episodes of a file holding several (Jellyfin and Emby send one item for S01E01-E02)
            keys = [key] + [k for k in list(service.items) if k.startswith(key + "-e")]
        else:  # several episodes at once: Plex sends one event for the show (or season), not one per episode
            show = meta.get("title") if meta.get("type") == "show" else meta.get("parentTitle") \
                if meta.get("type") == "season" else None
            season = meta.get("index") if meta.get("type") == "season" else None
            keys = [k for k, it in list(service.items.items()) if show and it.kind == "episode" and it.show_title == show
                    and (season is None or it.season == season)]
        for k in keys:
            if (store.get_state(k).get("status") or "new") in ("new", "missing"):
                service.enqueue(k, "new")

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request, next: str = "/"):
        # only a path on this server: never //host or /\host (browsers read both as another site), no control characters
        safe = re.fullmatch(r"/(?![/\\])[^\\\x00-\x1f\x7f]*", next or "")
        return page(request, "login.html", next=next if safe else "/")

    def _signed_in(resp: Response, request: Request) -> Response:
        s = store.settings
        https = request.url.scheme == "https" or \
            request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https"
        resp.set_cookie(auth.COOKIE, auth.session_token(s.ui_password_hash, s.session_secret), max_age=auth.SESSION_DAYS * 86400,
                        httponly=True, samesite="lax", secure=https,  # secure: never sent over plain http once on https
                        path=BASE or "/")  # under a sub-path, other apps on the same domain never see it
        return resp

    # Wrong passwords per address: 10 in 10 minutes locks sign-in for that address only, so someone guessing can't
    # lock the owner out from their own devices. Guessing from many addresses at once meets a higher limit for all.
    wrong_tries: dict[str, list[float]] = {}
    WRONG_EACH, WRONG_ALL, WRONG_WINDOW_S = 10, 100, 600
    tries_lock = threading.Lock()

    def _right_password(request: Request, password) -> bool:
        """Every place that asks for the password counts here. A try counts before it is checked: a burst sent all at
        once was checked whole, before the first of it had counted."""
        now, addr = time.time(), _visitor(request)
        # A device at home that connects directly meets its own limit only: guessing from outside can't lock it out.
        # (One a proxy speaks for may be anyone.)
        try:
            ip = ipaddress.ip_address(addr)
            home = ip.is_private or ip.is_loopback or ip.is_link_local
        except ValueError:
            home = False
        with tries_lock:
            for a in list(wrong_tries):
                wrong_tries[a] = [t for t in wrong_tries[a] if 0 <= now - t < WRONG_WINDOW_S]
                if not wrong_tries[a]:
                    del wrong_tries[a]
            if len(wrong_tries.get(addr, [])) >= WRONG_EACH or not home and sum(map(len, wrong_tries.values())) >= WRONG_ALL:
                raise HTTPException(429, "Too many wrong passwords. Wait 10 minutes, then try again.")
            wrong_tries.setdefault(addr, []).append(now)
        if auth.check_password(str(password or ""), store.settings.ui_password_hash):
            with tries_lock:
                if now in wrong_tries.get(addr, []):
                    wrong_tries[addr].remove(now)
            return True
        time.sleep(1)  # slows down guessing
        log.warning("Wrong password from %s", addr or "an unknown address")
        return False

    @app.post("/api/ui/login")
    def login(request: Request, body: dict = Body(...)):
        s = store.settings
        if not s.ui_password_hash:
            return {"ok": True}
        if not _right_password(request, body.get("password")):
            raise HTTPException(401, "That password isn't right.")
        return _signed_in(JSONResponse({"ok": True}), request)

    @app.post("/api/ui/logout")
    def logout():
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(auth.COOKIE, path=BASE or "/")
        return resp

    @app.post("/api/ui/password")
    def set_password(request: Request, body: dict = Body(...)):
        """Set, change or remove (empty new password) the password. Needs the current one when there is one."""
        s = store.settings
        new = body.get("new")
        if not isinstance(new, str):
            raise HTTPException(400, "Enter a new password or choose Remove password.")
        if s.ui_password_hash and not _right_password(request, body.get("current")):
            raise HTTPException(403, "The current password isn't right.")
        if new and len(new) < 8:
            raise HTTPException(400, "Use at least 8 characters.")
        import secrets as _secrets
        store.update_settings(ui_password_hash=auth.hash_password(new) if new else "",
                              session_secret=_secrets.token_hex(32))
        log.info("Password %s", "set" if new else "removed")
        resp = JSONResponse({"ok": True, "ui_password_set": bool(new)})
        return _signed_in(resp, request) if new else resp

    @app.get("/healthz")
    async def health():  # answered on the event loop: busy request threads must not make Docker call it unhealthy
        return {"ok": True}

    @app.get("/api/v1/status")
    def server_status():
        """Counts for a dashboard (Homepage, Home Assistant, Uptime Kuma). Numbers only: no titles, names or addresses."""
        counts: dict[str, int] = {}
        facts = unchecked = 0
        for key in list(service.items):
            st = store.get_state(key)
            status = st.get("status") or "new"
            counts[status] = counts.get(status, 0) + 1
            if status == "ready":
                facts += st.get("notes") if isinstance(st.get("notes"), int) else 0
                unchecked += st.get("unchecked") if isinstance(st.get("unchecked"), int) else 0
        kind = (store.settings.sources() or [None])[0]
        return {"version": _version(), "titles": len(service.items), "with_facts": counts.get("ready", 0), "facts": facts,
                "unchecked": unchecked, "to_review": counts.get("review", 0), "need_subtitles": counts.get("no-subs", 0),
                "failed": counts.get("error", 0), "in_progress": counts.get("queued", 0) + counts.get("working", 0),
                "media": {"kind": kind, "ok": bool(kind) and not service.scan_errors},
                "ok": bool(kind) and not service.scan_errors}

    # ---------------- now playing (SPEC 10.1): phones and web pages beside any player ----------------
    from .. import nowplaying as np_mod
    devices = np_mod.Devices(store.root)
    app.state.devices = devices
    watchers: dict[tuple, np_mod.Watcher] = {}
    fitted_cache: dict[tuple[str, int | None], tuple[bool | None, float]] = {}  # item key -> (fitted to that copy's dialogue, when)
    FITTED_RECHECK_S = 600  # subtitles may have been added or replaced since

    def _np_key(source: str, item: str) -> str:
        return item if source == "plex" else jfmod.item_key(source, item)

    def _has_fit(stats):
        return bool(stats.get("anchored") or stats.get("timing_matches"))

    def _fitted(source: str, item: str, version: int | None = None):
        """Whether this copy's notes are fitted to its dialogue: found out once per title, in the background
        (reading a file's subtitles can take a while), and None until then."""
        key = _np_key(source, item)
        cache_key = (store.state_key(key), version)
        hit = fitted_cache.get(cache_key)
        if hit is not None and time.monotonic() - hit[1] < FITTED_RECHECK_S:
            return hit[0]
        fitted_cache[cache_key] = (None if hit is None else hit[0], time.monotonic())
        if len(fitted_cache) > 2000:  # a long-running server follows many titles: keep the newest
            for k, _ in sorted(list(fitted_cache.items()), key=lambda kv: kv[1][1])[:1000]:  # a snapshot: finders add
                fitted_cache.pop(k, None)

        def find():
            it = service.items.get(key)
            ok = False
            if it is not None:
                video = service.media_version(it, version) if version is not None else service.local_video(it)
                if video:
                    from ..media import NoSubtitles
                    try:
                        cues = service.dialogue(video, it.rating_key)[0]
                        bundle = service.bundle_for(it.track_key, cues=cues) if cues and it.track_key else None
                        if bundle:
                            wanted = service.playable(bundle)
                            _, stats = sync_track(wanted, cues)
                            ok = _has_fit(stats)
                    except (NoSubtitles, OSError, ValueError):
                        ok = False
                    except Exception:
                        log.warning("Couldn't check %s's subtitles for now playing", key, exc_info=True)
            fitted_cache[cache_key] = (ok, time.monotonic())
        threading.Thread(target=find, daemon=True, name="np-fitted").start()
        return fitted_cache[cache_key][0]

    def watcher_for() -> np_mod.Watcher | None:
        """The watcher for this server's one media place, made again when that place changes. Folders have no
        player sessions, so none."""
        s = store.settings
        src = (s.sources() or [None])[0]
        if src not in ("plex", "jellyfin", "emby"):
            return None
        sig = (src, getattr(s, f"{src}_url"), getattr(s, f"{src}_token"), getattr(s, f"{src}_user_id", ""))
        w = watchers.get(sig)
        if w is None:
            if src == "plex":
                server = service.plex()
                def fetch():
                    mc = server._get("/status/sessions")
                    # A session can arrive before the first library request after a restart. A single Media
                    # row may be the second cut. Let the scan resolve it before sending any facts, then read
                    # the sessions again in case the viewer switched or stopped during the scan.
                    settings = store.settings
                    if (settings.setup_complete and settings.libraries and not service.items
                            and any(isinstance(m, dict) and m.get("Media")
                                    and m.get("type") in ("movie", "episode")
                                    and isinstance(m.get("Player"), dict) and m["Player"].get("state") in np_mod.STATES
                                    for m in mc.get("Metadata") or [])):
                        if time.monotonic() - last_scan_try[0] >= RESCAN_EVERY_S:
                            ensure_scanned(wait=False)
                            return None
                        if scan_lock.locked():
                            return None
                    return np_mod.plex_sessions(mc, lambda item, row: plexmod.session_version(service.items.get(item), row))
                listen = server
            else:
                server = service.media_server(src)
                copies = jfmod.SessionCopies(src)

                def fetch():
                    rows = server._get("/Sessions")
                    if not isinstance(rows, list):
                        raise jfmod.MediaServerError("Expected a list of playback sessions.")
                    # A cold start can see playback before the library scan.
                    # An early, unscoped hook would time a second cut to the first.
                    if (rows and not service.items and not service.index_loaded
                            and getattr(store.settings, f"{src}_libraries")
                            and any(isinstance(r, dict) and isinstance(r.get("PlayState"), dict)
                                    and r["PlayState"].get("MediaSourceId") for r in rows)):
                        if time.monotonic() - last_scan_try[0] >= RESCAN_EVERY_S:
                            ensure_scanned(wait=False)
                            return None
                        if scan_lock.locked():
                            return None
                    items = service.items

                    def alias_of(playing):
                        found = copies.alias(items, playing)
                        title = items.get(jfmod.item_key(src, found[0])) if found else None
                        return (title, found[2]) if title is not None else None

                    return np_mod.server_sessions(rows, server.user_id, lambda it, ps: copies.resolve(items, it, ps),
                                                  alias_of)

                listen = None

            def key_for(item, src=src):
                it = service.items.get(_np_key(src, item))
                return it.track_key if it is not None else None
            w = np_mod.Watcher(fetch, src, key_for=key_for,
                               fitted_for=lambda item, version=None: _fitted(src, item, version))
            watchers.clear()
            watchers[sig] = w
            if listen is not None and background:
                threading.Thread(target=np_mod.plex_pushes, daemon=True, name="plex-pushes",
                                 args=(listen.client, w, lambda w=w, sig=sig: watchers.get(sig) is w)).start()
        return w

    def _hook_notes(item: str, version: int | None = None) -> list[dict]:
        w = watcher_for()
        try:
            return media_item_notes(w.library, item, version=version)["notes"] if w else []
        except HTTPException:
            return []

    follow = np_mod.Follow(watcher_for, devices, _hook_notes)
    app.state.follow = follow

    def _device(request: Request) -> dict:
        d = devices.check(request.headers.get("authorization"))
        if d is None:
            raise HTTPException(401, "Pair this device with the server first (SPEC 10.1), then send its token.")
        return d

    def _watcher_or_404() -> np_mod.Watcher:
        w = watcher_for()
        if w is None:
            raise HTTPException(404, "This server's media is plain folders, which have no players to follow. "
                                     "Connect Plex, Jellyfin or Emby to follow what's playing.")
        return w

    def _now(w: np_mod.Watcher, device: dict | None = None) -> dict:
        w.wanted()
        if time.monotonic() - w._last_poll >= np_mod.POLL_S:
            w.poll()
        out = w.answer(for_browser=True) if device is None else w.answer(follow=device.get("follow"))
        if w.error:
            out["error"] = w.error
        return out

    @app.post("/api/v1/pair")
    def pair_start(request: Request, body: dict = Body(...)):
        """Start pairing a phone or other device: the server's owner approves the code on the Settings page."""
        try:
            return devices.start(body.get("name") if isinstance(body, dict) else "",
                                 origin=_visitor(request))
        except ValueError as e:
            raise HTTPException(400, str(e))
        except PermissionError as e:
            raise HTTPException(429, str(e))

    @app.post("/api/v1/pair/invite")
    def pair_invite(body: dict = Body(...)):
        """Pair with the one-time code from the QR on the owner's Settings page: the token at once (SPEC 10.1)."""
        body = body if isinstance(body, dict) else {}
        try:
            token = devices.redeem(body.get("invite"), body.get("name"))
        except PermissionError as e:
            raise HTTPException(429, str(e))
        if token is None:
            raise HTTPException(404, "That code has been used or has run out. Show a new one in the server's Settings.")
        return {"state": "approved", "token": token}

    @app.get("/api/v1/pair/{request_id}")
    def pair_status(request_id: str):
        got = devices.status(request_id)
        if got is None:
            raise HTTPException(404, "No such pairing request. Start again.")
        return got

    @app.get("/api/v1/now-playing")
    def now_playing(request: Request):
        """What the paired account is playing from this server's media, from any player (SPEC 10.1)."""
        return _now(_watcher_or_404(), _device(request))

    @app.get("/api/v1/now-playing/events")
    async def now_playing_events(request: Request):
        """The same as Server-Sent Events: at every start, stop, pause, play or seek, and at least every 10 s."""
        import asyncio
        from starlette.concurrency import run_in_threadpool
        from fastapi.responses import StreamingResponse
        device = _device(request)
        w = _watcher_or_404()

        async def stream():
            sent_version, sent_at = -1, 0.0
            while not await request.is_disconnected():
                if not any(d is device for d in devices.devices) or watcher_for() is not w:
                    break  # removed device, new media server or disconnected library
                w.wanted()
                if time.monotonic() - w._last_poll >= np_mod.POLL_S:  # also at once after a push (Watcher.kick)
                    await run_in_threadpool(w.poll)
                version = w.version
                if version != sent_version or time.monotonic() - sent_at >= 10:
                    body = w.answer(follow=device.get("follow"))
                    if not any(d is device for d in devices.devices) or watcher_for() is not w:
                        break  # the connection changed while reading a slow player
                    if body.get("reading") and not w.error:
                        await asyncio.sleep(0.5)
                        continue  # hold the stream open without sending a false stop
                    if w.error:
                        body["error"] = w.error
                    yield f"data: {json.dumps(body, ensure_ascii=False)}\n\n"
                    sent_version, sent_at = version, time.monotonic()
                await asyncio.sleep(0.5)
        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.post("/api/v1/now-playing/hooks")
    def now_playing_hook(request: Request, body: dict = Body(...)):
        """Have the server POST what's playing, and the notes coming up, to an https address (SPEC 10.1)."""
        d = _device(request)
        _watcher_or_404()
        try:
            return devices.add_hook(d, body.get("url") if isinstance(body, dict) else "")
        except ValueError as e:
            raise HTTPException(400, str(e))
        except PermissionError as e:
            raise HTTPException(429, str(e))

    @app.delete("/api/v1/now-playing/hooks/{hook_id}")
    def now_playing_unhook(request: Request, hook_id: str):
        if not devices.delete_hook(_device(request), hook_id):
            raise HTTPException(404, "No such hook")
        return {"ok": True}

    # The owner's pages: approve phones, and the Now Playing page (same sign-in as every other page).
    people_cache: dict = {"at": float("-inf"), "of": None, "people": {}}

    def _people(w: np_mod.Watcher) -> list[dict]:
        """Who plays from this media server, for "whose playback" on each paired device: the media server's own
        accounts (Plex Home and friends' accounts, or Jellyfin and Emby users), plus anyone seen playing."""
        if people_cache["of"] is not w or time.monotonic() - people_cache["at"] > 600:  # (another server: other people)
            got: dict[str, str] = {}
            try:
                if w.library == "plex":
                    for a in plexmod._rows(service.plex()._get("/accounts"), "Account"):
                        if str(a.get("id") or "0") != "0":
                            got[str(a["id"])] = plexmod.text(a.get("name"))
                else:
                    for u in service.media_server(w.library)._get("/Users") or []:
                        if isinstance(u, dict) and u.get("Id"):
                            got[str(u["Id"]).replace("-", "").lower()] = plexmod.text(u.get("Name"))
            except Exception as e:  # an older server or no rights: the people seen playing still show
                log.debug("Couldn't list the media server's accounts: %s", e)
            people_cache.update(at=time.monotonic(), of=w, people=got)
        people = {**w.people(), **people_cache["people"]}
        return sorted(({"id": k, "name": v or k} for k, v in people.items()), key=lambda p: p["name"].lower())

    @app.get("/api/ui/devices")
    def ui_devices():
        w = watcher_for()
        return {"waiting": devices.waiting(), "devices": devices.listing(), "available": w is not None,
                "people": _people(w) if w is not None else []}

    @app.post("/api/ui/devices/invite")
    def ui_device_invite(request: Request):
        """A QR code that pairs the phone that scans it (one use, 10 minutes). It holds this page's own address,
        which the phone must be able to reach too: a page opened as localhost says so instead."""
        import segno
        base = str(request.base_url).rstrip("/") + BASE
        host = request.url.hostname or ""
        inv = devices.invite()
        link = "factrack://pair?" + urlencode({"server": base, "invite": inv["invite"]})
        svg = segno.make(link, error="m").svg_inline(scale=5, border=2, dark="#120d0b", light="#ffffff")
        local_only = host in ("localhost", "127.0.0.1", "::1") or host.startswith("127.")
        return {"link": link, "svg": svg, "expires_in": inv["expires_in"], "server": base,
                "warning": ("This page is open as localhost, which a phone can't reach. Open Settings at this "
                            "computer's network address (like http://192.168.1.10:8642) and show the code again.")
                if local_only else None}

    @app.post("/api/ui/devices/{device_id}/follow")
    def ui_device_follow(device_id: str, body: dict = Body(...)):
        """Whose playback a paired device follows: "mine", "everyone" or a list of user ids."""
        try:
            ok = devices.set_follow(device_id, body.get("follow") if isinstance(body, dict) else None)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if not ok:
            raise HTTPException(404, "No such device")
        return {"ok": True}

    @app.post("/api/ui/devices/pair/{request_id}")
    def ui_pair_decide(request_id: str, body: dict = Body(...)):
        try:
            ok = devices.decide(request_id, bool(body.get("approve")) if isinstance(body, dict) else False)
        except PermissionError as e:
            raise HTTPException(429, str(e))
        if not ok:
            raise HTTPException(404, "That request has expired. Start pairing again on the device.")
        return {"ok": True}

    @app.delete("/api/ui/devices/{device_id}")
    def ui_device_remove(device_id: str):
        if not devices.remove(device_id):
            raise HTTPException(404, "No such device")
        return {"ok": True}

    @app.get("/api/ui/now-playing")
    def ui_now_playing():
        w = watcher_for()
        if w is None:
            return {"sessions": [], "unavailable": "Your media is in plain folders, which have no players to "
                                                  "follow. Connect Plex, Jellyfin or Emby in Settings."}
        out = _now(w)
        if out.get("reading"):
            out["library"] = w.library
        for s in out["sessions"]:
            key = _media_key(w.library, s["item"])
            s["rating_key"], s["poster"] = key, poster_version(service.items[key]) if key in service.items else None
        return out

    @app.get("/now", response_class=HTMLResponse)
    def now_page(request: Request):
        return page(request, "now.html", nav="now")

    if background:
        threading.Thread(target=_scheduler, args=(store, service), daemon=True).start()
        follow.start()
        threading.Thread(target=startup_library, daemon=True, name="startup-library").start()
        threading.Thread(target=_community_watcher, args=(store, service), daemon=True, name="community-watch").start()
        threading.Thread(target=_library_watcher, args=(store, service), daemon=True, name="library-watch").start()
    described = app.openapi

    def for_apps() -> dict:
        """The API's description holds what apps call and nothing else. It is open to anyone who can reach the
        server, so it named every private call behind the pages (settings, sign-in, the library) to a visitor who
        wasn't signed in."""
        if app.openapi_schema is None:
            spec = described()
            spec["paths"] = {path: ops for path, ops in spec.get("paths", {}).items()
                             if path.startswith(("/api/v1/", "/.well-known/")) or path == "/healthz"}
            apischema.describe(spec)
        return app.openapi_schema
    app.openapi = for_apps
    return app


SCHEDULE_STEPS = (1, 6, 12, 24, 168)


_REPO = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*/[A-Za-z0-9_-][A-Za-z0-9_.-]*")  # owner/name, never ../x
_LANG = re.compile(r"[a-z]{2,3}(-[A-Z]{2})?")
_RANGES = {"max_notes": (1, 200, "Most facts the AI writes per title"), "min_gap_s": (0, 3600, "Minimum seconds between facts")}


def _problems(track: dict, shown: list[dict]) -> list[str]:
    """What's wrong with a title's facts as someone saves them, each fact called by its words. A fact another
    repository shares may break a rule itself: only what was written or changed here has to be right, or nothing
    could be saved for that title at all."""
    every = validate_track(public_bundle(track))
    if not every:
        return []
    theirs = {n["id"]: n for n in shown if isinstance(n.get("id"), str)}
    ours = [n for n in track["notes"] if n != theirs.get(n["id"])]
    ids = {n["id"] for n in ours}
    problems = validate_track(public_bundle(dict(track, notes=ours, official=[i for i in track["official"] if i in ids])))
    problems += [p for p in every if p.startswith("duplicate note ids") and p not in problems]

    def called(note: dict) -> str:
        words = str(note.get("text") or "")
        return f"“{words[:40].rstrip()}{'…' if len(words) > 40 else ''}”" if words else "a fact without words"
    by_id = {n["id"]: called(n) for n in ours}
    out = []
    for p in problems:
        if (m := re.match(r"notes/(\d+)(?:/text)?(?=[:/])", p)) and int(m[1]) < len(ours):
            p = called(ours[int(m[1])]) + p[m.end():]
        elif (m := re.match(r"note (\S+)(?= )|note (\S+)(?=:)", p)) and (m[1] or m[2]) in by_id:
            p = by_id[m[1] or m[2]] + p[m.end():]
        out.append(p)
    return out


def _pasted(key, name: str) -> str:
    try:
        return pasted(key)
    except ValueError as e:
        raise HTTPException(400, f"That {name} has a character in it that doesn't belong there ({e}). Copy it again.")


def _check_settings(changes: dict, current) -> None:
    """Every setting has the right kind of value, in range, before it's saved: a typo must never break the server
    or quietly change something else."""
    from ..config import Settings
    defaults = Settings()
    for k in list(changes):
        if k not in Settings.__dataclass_fields__ or k in ("sub_codes_past", "sub_names_used"):  # (kept by the server itself)
            changes.pop(k)  # not a setting: ignored
            continue
        d, v = getattr(defaults, k), changes[k]
        if isinstance(d, bool):
            ok = isinstance(v, bool)
        elif isinstance(d, int):
            if isinstance(v, float) and v.is_integer():
                v = changes[k] = int(v)
            ok = isinstance(v, int) and not isinstance(v, bool)
        else:
            ok = isinstance(v, type(d))
        if not ok:
            raise HTTPException(400, f"{k} must be {type(d).__name__.replace('str', 'text').replace('bool', 'true or false').replace('int', 'a whole number')}")
    for k, (lo, hi, name) in _RANGES.items():
        if k in changes and not lo <= changes[k] <= hi:
            raise HTTPException(400, f"{name} must be {lo} to {hi}")
    for k in ("sub_lang", "sub_combined_lang"):
        if k in changes and not re.fullmatch(r"[a-z]{2,3}", changes[k]):
            raise HTTPException(400, "Subtitle track codes are 2 or 3 lowercase letters, like zxx or mis")
    if "sub_lang" in changes or "sub_combined_lang" in changes:
        a, b = (changes.get(k, getattr(current, k)) for k in ("sub_lang", "sub_combined_lang"))
        if a == b:
            raise HTTPException(400, "The facts track and the dialogue + facts track need different codes")
    if "notes_lang" in changes and not _LANG.fullmatch(changes["notes_lang"]):
        raise HTTPException(400, "Fact language should be a code like en, fr or pt-BR")
    if "sub_prefix" in changes and len(changes["sub_prefix"]) > 8:
        raise HTTPException(400, "The prefix on each fact can be 8 characters at most")
    if "sub_prefix" in changes and (re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029<>{}]", changes["sub_prefix"])
                                    or "--" in changes["sub_prefix"]):
        # It starts every note in the subtitle files: a line break, a control character, a tag or an arrow there
        # would be read by players as part of the file's structure.
        raise HTTPException(400, "The prefix on each fact can't hold line breaks, control characters, tags or arrows")
    if "fill_every_s" in changes and not 30 <= changes["fill_every_s"] <= 3600:
        raise HTTPException(400, "Fill a stretch with no fact after must be 30 to 3600 seconds")
    for k, name in (("plex_url", "Plex address"), ("ai_base_url", "API base URL")):
        if k in changes and changes[k] and not re.match(r"^https?://[^\s/]+", changes[k].strip()):
            raise HTTPException(400, f"{name} should start with http:// or https://")
        if k in changes and changes[k] and not usable(changes[k].strip()):
            raise HTTPException(400, f"{name} isn't a valid address (check it for typos, and the port number)")
    if "path_mappings" in changes and not all(isinstance(a, str) and isinstance(b, str) for a, b in changes["path_mappings"].items()):
        raise HTTPException(400, "Folder mappings must map a folder to a folder")


def next_run(now: datetime, every_h: int, hour: int) -> datetime:
    """The next scheduled check after `now`: every `every_h` hours, counted from `hour` o'clock (weekly: Sundays).
    Counted from one fixed day, not from when the server started: counted from the start, a weekly check moved a
    week away at every restart, and a server updated or restarted more often than weekly never ran it."""
    every_h = every_h if every_h in SCHEDULE_STEPS else 24
    anchor = datetime(2000, 1, 2, min(23, max(0, hour)))  # a Sunday
    step = timedelta(hours=every_h)
    return anchor + step * (int((now - anchor) / step) + 1)


LAST_CHECK = "last-check"  # in the settings folder: when the scheduled check last ran
CATCH_UP_S = 300  # a check missed while Factrack was off runs this long after the start


def missed_check(store: Store, now: datetime) -> bool:
    """Was a scheduled check due while Factrack was off? On a computer that is off at 3 AM it never ran at all, and
    facts corrected or added while it was off never came."""
    s = store.settings
    try:
        last = datetime.fromisoformat((store.root / LAST_CHECK).read_text(encoding="utf-8").strip())
        if last <= now:
            return next_run(last, s.schedule_every_h, s.schedule_hour) <= now
    except (OSError, ValueError, TypeError):
        pass
    note_check(store, now)  # nothing known yet (or noted by a clock that was ahead): count from now
    return False


def note_check(store: Store, now: datetime) -> None:
    try:
        store._write_text(store.root / LAST_CHECK, now.replace(tzinfo=None).isoformat(timespec="seconds") + "\n")
    except OSError as e:
        log.warning("Couldn't note when the scheduled check ran: %s", e)


def _scheduler(store: Store, service: Service, sleep=time.sleep):
    target, when = None, None
    if missed_check(store, datetime.now()):
        log.info("A scheduled check was missed while Factrack was off: running it in a few minutes")
        sleep(CATCH_UP_S)
        target, when = datetime.now(), (store.settings.schedule_every_h, store.settings.schedule_hour)
    while True:
        s = store.settings
        if (s.schedule_every_h, s.schedule_hour) != when or target is None:
            when = (s.schedule_every_h, s.schedule_hour)
            target = next_run(datetime.now(), *when)
        # (a clock set back while waiting, as when a NAS gets the right time after starting: without this the check
        # waited out the difference as well)
        target = min(target, next_run(datetime.now(), *when))
        wait = (target - datetime.now()).total_seconds()
        if wait > 0:
            sleep(min(300, max(1, wait)))  # wake often enough to notice a changed schedule
            continue
        target = None
        note_check(store, datetime.now())  # before it runs: one that stops the server must not do so at every start
        try:
            run_scheduled(store, service)
        except Exception:
            log.exception("The scheduled check failed")


COMMUNITY_WATCH_S = 900  # how often the note repositories' indexes are compared, for titles already in Plex
COMMUNITY_PEEK_S = 60    # how often GitHub is asked whether a repository published something new (see dist_commit)


def _community_watcher(store: Store, service: Service):
    """Compares the indexes as soon as a GitHub-published repository moves to a new commit (asked about every
    minute or two, a request that costs nothing when nothing changed), and every 15 minutes whatever happens, for
    repositories published elsewhere."""
    seen: dict[str, dict] = {}
    heads: dict[str, str | None] = {}
    owed: set[str] = set()
    outage: dict = {}
    last = float("-inf")  # the first look is at once: it is what later looks are compared with
    while True:
        try:
            moved = False
            owed_facts(store, service, owed)
            service.after_viewing()
            service.tell_apps()
            answered_again(store, service, outage)
            for _, url in service.community_sources():
                sha = service.dist_commit(url.rstrip("/"))
                moved = moved or (sha is not None and heads.get(url) not in (None, sha))
                heads[url] = sha or heads.get(url)
            if moved or seen.get(_RETRY) or time.monotonic() - last >= COMMUNITY_WATCH_S:
                last = time.monotonic()
                community_watch(store, service, seen)
        except Exception:
            log.exception("The community check failed")
        time.sleep(COMMUNITY_PEEK_S)


def answered_again(store: Store, service: Service, outage: dict, now=time.monotonic) -> list[str]:
    """Titles the community's repository gave no answer for go on once it answers. One minute without internet in the
    middle of "Get facts for every title" ended the job: thousands of titles were each marked as tried, to wait for
    the scheduled check. One title is asked about first, then less and less often while there's still no answer."""
    waiting = [it for key, it in list(service.items.items()) if it.track_key
               and (state := store.get_state(key)).get("unanswered") and state.get("status") not in ("queued", "working")]
    if not waiting:
        outage.clear()
        return []
    gap, due = outage.get("next", (COMMUNITY_PEEK_S, float("-inf")))
    if now() < due:
        return []
    one = random.choice(waiting)
    service.forget_community(one.track_key)
    if not service.community_answered(one.track_key):
        outage["next"] = (min(gap * 2, COMMUNITY_WATCH_S), now() + gap)
        return []
    outage.clear()
    queued = []
    for item in waiting:
        by = store.get_state(item.rating_key).get("queued_by")
        store.set_state(item.rating_key, unanswered=None)
        if service.enqueue_if_current(item, by if by in RESUMED else "new"):
            queued.append(item.rating_key)
    log.info("The community answers again: %d title%s queued", len(queued), "" if len(queued) == 1 else "s")
    return queued


OWED = "facts-owed"  # in the settings folder while facts asked for in setup couldn't all be looked up
OWED_FOR_S = 2 * 86400


def owed_facts(store: Store, service: Service, done: set[str], asked: bool = False) -> list[str]:
    """"Add facts when I finish" in setup, kept until it can be: with the community's list out of reach (no internet
    yet, GitHub down) or files still being looked up by name, nothing was queued then, and nothing asked again before
    the nightly check. `done` keeps a title from being sent twice."""
    note = store.root / OWED
    if asked:
        note.write_text(str(int(time.time())))
    elif not note.is_file():
        return []
    items = list(service.items.values())
    if not items:
        return []
    got = service.library_communities({it.track_key for it in items if it.track_key})
    queued = []
    for item in items:
        key = item.rating_key
        if (item.track_key in got["matches"] and key not in done
                and (store.get_state(key).get("status") or "new") in ("new", "missing")):
            done.add(key)
            if service.enqueue_if_current(item, "community"):
                queued.append(key)
    late = (any(s["state"] == "unavailable" for s in got["sources"])
            or any(service.lookup_state(it) == "searching" for it in items if not it.track_key))
    if not late or time.time() - note.stat().st_mtime > OWED_FOR_S:
        note.unlink(missing_ok=True)
    if queued and not asked:
        log.info("Facts asked for in setup: %d title%s queued", len(queued), "" if len(queued) == 1 else "s")
    return queued


_RETRY = "\0retry"  # in community_watch's `seen`: changed titles to act on at the next look


def community_watch(store: Store, service: Service, seen: dict) -> list[str]:
    """Between scheduled checks: new, corrected or removed community notes reach the subtitles in Plex (and
    Jellyfin, Emby, the media folders) within minutes, not at the next nightly check. Reads only each repository's
    index (one small cached request), and checks again only the titles whose entry changed since the last look.
    Never asks the AI: a title is only ever given the community's notes this way. `seen` is kept between calls."""
    s = store.settings
    if not (s.setup_complete and s.community_updates):
        return []
    # The first look is taken even before the library has been read: a publish that comes after it must count as a
    # change. (Taken only at the first commit move, that publish was the first look and nothing was sent.)
    changed: set[str] = set()
    for _, url in service.community_sources():
        service.index_paths(url)
        prints = service._index_prints.get(url)
        if prints is None:
            continue  # no readable index: the scheduled check covers this repository
        before, seen[url] = seen.get(url), dict(prints)
        if before is not None:  # the first look only notes what's there now
            changed |= {p for p in set(prints) | set(before) if prints.get(p) != before.get(p)}
    # Changes not acted on at an earlier look: the library wasn't read yet (just after a start, or the media server
    # was off), or the title was being worked on then, perhaps from the notes as they were before. Marking those
    # seen dropped them until the nightly check.
    retry = seen.setdefault(_RETRY, {})
    changed |= set(retry)
    if not changed:
        return []
    if not service.items:
        retry.update(dict.fromkeys(changed, True))
        return []
    retry.clear()
    queued = []
    for key, item in list(service.items.items()):
        if item.track_key not in changed:
            continue
        status = store.get_state(key).get("status") or "new"
        if status in ("ready", "empty", "missing") or (
                # the AI found nothing to read about it, but now someone wrote facts for it
                status == "no-sources" and service.may_have_community_notes(item.track_key)):
            service.enqueue(key, "community")
            queued.append(key)
        elif status == "working":
            retry[item.track_key] = True  # looked at again once this run is over
    if queued:
        log.info("Community notes changed for %d title%s: sending them again", len(queued), "" if len(queued) == 1 else "s")
    return queued


LIBRARY_WATCH_S = 600  # how often the media server is asked (cheaply) whether its libraries changed
UNMATCHED_S = 2 * 3600  # how long a new title with no match yet is looked at again at every look
HOUSEKEEPING_S = 86400


def _library_watcher(store: Store, service: Service, sleep=None):
    """New titles get notes within minutes without a webhook (Plex's needs Plex Pass, Jellyfin's a plugin), and the
    cache is kept in check once a day."""
    last: dict = {}
    housekept, early = float("-inf"), False
    while True:
        if time.monotonic() - housekept >= HOUSEKEEPING_S:
            housekept = time.monotonic()
            store.prune_cache()
        try:
            library_watch(store, service, last)
        except Exception as e:  # the media server is off or busy: try again at the next look
            log.info("Couldn't check the libraries for new titles just now: %s", e)
        try:
            look_for_named(store, service)
            look_again(store, service, last.setdefault("again", {}))
        except Exception:
            log.exception("Couldn't look again at titles that were waiting for a file")
        if not early:  # (two looks a minute apart can both meet one restart of the media server: not worth a message)
            service.notifier.sources(service.scan_errors)
        early = (sleep or service.arrivals.wait)(LIBRARY_WATCH_S)


LOOK_AGAIN_FOR_S = 12 * 3600


def look_again(store: Store, service: Service, seen: dict, now=time.time) -> list[str]:
    """New titles that were missing a file when they were looked at. Subtitles often arrive minutes after the film
    (Bazarr, or Plex's own search), and a media share can be mounted after the server started: those titles waited
    for the next scheduled check, often a whole day. A title without subtitles is looked at again after 10 minutes,
    then after twice as long each time, for half a day; only its files' names and times are read. One long job's
    titles aren't: that could be the whole library. `seen` is kept between calls. A title whose files were still
    changing when they were read is looked at again as well.

    Also titles whose files couldn't be written (a folder that isn't Factrack's, a read-only or full disk): once a file
    can be written there again they go on by themselves. Someone who had put the permissions right still had a library
    of errors, each to be pressed by hand or waited for until the next scheduled check."""
    s = store.settings
    if not s.setup_complete:
        return []
    tried = seen.pop(_BLOCKED, {})
    again = _writable_again(store, service, tried, now)
    if tried:
        seen[_BLOCKED] = tried
    if not s.auto_new_media:
        return again
    queued, waiting = [], {_BLOCKED}
    for key, item in list(service.items.items()):
        state = store.get_state(key)
        status, by = state.get("status"), state.get("queued_by")
        if not item.track_key:
            continue
        if status == "error" and str(state.get("message") or "").startswith(CANT_SEE):
            if service.local_videos(item) and service.enqueue_if_current(item, by if by in RESUMED else "new"):
                queued.append(key)
        elif status == "no-subs" and by not in ("bulk", "bulk-community", "nightly", "community"):
            started = state.get("started")
            if not isinstance(started, (int, float)) or now() - started >= LOOK_AGAIN_FOR_S:
                continue
            waiting.add(key)
            gap, due = seen.setdefault(key, (LIBRARY_WATCH_S, started + LIBRARY_WATCH_S))
            if now() + 5 < due <= now() + gap:  # (later than that: the clock was set back)
                continue
            seen[key] = (gap * 2, now() + gap * 2)
            if not service.scheduled_no_subs_same(key, item) and service.enqueue_if_current(item, "new"):
                queued.append(key)
        elif status in ("ready", "empty") and state.get("changing"):
            # its files were still changing when they were read: a video being copied, or subtitles that just came
            if not service.copy_changed(key, item):
                store.set_state(key, changing=None)
            elif service.enqueue_if_current(item, "community"):
                queued.append(key)
    for key in set(seen) - waiting:
        if store.get_state(key).get("status") not in ("queued", "working"):
            del seen[key]
    if queued:
        log.info("Their files are here now: %d title%s queued", len(queued), "" if len(queued) == 1 else "s")
    return again + queued


_BLOCKED = "\0blocked"  # in look_again's `seen`: folders found writable again, and when to try them next


def _writable_again(store: Store, service: Service, tried: dict, now) -> list[str]:
    folders: dict[str, list] = {}
    for key, item in list(service.items.items()):
        state = store.get_state(key)
        if state.get("status") == "error" and isinstance(state.get("blocked"), str) and item.track_key:
            folders.setdefault(state["blocked"], []).append((item, state.get("queued_by")))
    queued, full = [], set()
    for folder, titles in folders.items():
        gap, due = tried.get(folder, (LIBRARY_WATCH_S, 0))
        try:
            disk = os.stat(folder).st_dev
        except OSError:
            continue
        if now() + 5 < due <= now() + gap or disk in full or not os.access(folder, os.W_OK | os.X_OK):
            continue
        if cannot_write(Path(folder), sure=True):
            full.add(disk)  # looks open and isn't: a full disk, so no other folder on it is tried this time
            continue
        tried[folder] = (gap * 2, now() + gap)  # a file can be made there and yet its titles fail again: ask less often
        queued += [it.rating_key for it, by in titles
                   if service.enqueue_if_current(it, by if by in RESUMED else "new")]
    if queued:
        log.info("Their folders can be written to again: %d title%s queued", len(queued), "" if len(queued) == 1 else "s")
    return queued


def library_watch(store: Store, service: Service, last: dict) -> list[str]:
    """One look: when the media server's libraries changed since the last look, read them and queue the titles that
    weren't there before (as a webhook's "new title" would). `last` is kept between calls. The first look only notes
    what's there. Returns the keys it queued."""
    s = store.settings
    if not (s.setup_complete and s.auto_new_media):
        last.clear()
        (store.root / UNASKED).unlink(missing_ok=True)  # (what comes while this is off isn't fetched later either)
        return []
    source = (s.sources() or [None])[0]
    chosen = (service.connection_revision, *_chosen_libraries(s))

    def current():
        settings = store.settings
        return (settings.auto_new_media and settings.setup_complete
                and chosen == (service.connection_revision, *_chosen_libraries(settings)))

    try:
        mark = service.library_print()
    except (httpx.HTTPError, OSError, ValueError) as e:  # shown on the Library until the media server answers again
        if source and current():
            service.scan_errors = {**service.scan_errors, source: media_trouble(source, e)}
        raise
    if not current():
        return []
    if source in service.scan_errors and mark is not None:
        service.scan_errors = {k: v for k, v in service.scan_errors.items() if k != source}
    before, last["print"] = last.get("print"), mark
    # What was there at the last look, not what is known now: a new title can have been read meanwhile by someone
    # opening or refreshing the Library, and was then never taken for new. (Another choice of libraries starts over.)
    known = last.get("known") if last.get("chosen") == chosen else None
    arrived, now = [], time.time()
    # A selected library that was successfully read and has no titles
    # still needs a baseline. Otherwise its very first arrival is missed.
    selected = {jfmod.canonical_id(source, key) for key in chosen[2:]} if source != "files" else set()
    empty_read = (bool(selected) and service.index_loaded and not service.scan_errors
                  and any(jfmod.canonical_id(source, lib.get("key")) in selected for lib in service.libraries))
    if last.get("chosen") != chosen:
        last.pop("elsewhere", None)
    if service.items or empty_read:
        if "chosen" not in last:
            arrived = arrived_while_off(store, service)
        last["chosen"], last["known"] = chosen, set(service.items)
        _note_unasked(store, service, last)
    since, last["looked"] = min(last.get("looked", now), now), now  # (min: the clock may have been set back)
    # (a title read before the media server had matched it: matching it later doesn't always count as a change)
    unmatched = any(not it.track_key and time.time() - (store.get_state(k).get("skipped_at") or 0) < UNMATCHED_S
                    for k, it in list(service.items.items()))
    if mark is None or before is None or not (service.items or empty_read):
        return arrived  # first look, media folders, or the library wasn't read yet (then all are new)
    # (those a read didn't bring are in a library that wasn't chosen)
    elsewhere = last.setdefault("elsewhere", set())
    unread = set()
    rescan = True
    if mark == before and not unmatched:
        try:
            unread = service.unread_titles(since - 120) - elsewhere
            changed = False
            if not unread and (service.current is not None or not service.queue.empty()):
                last["looked"] = since  # (each title written is saved there again: compared once they're all done)
            elif not unread:
                changed = service.versions_changed(since - 120)
        except (httpx.HTTPError, OSError, ValueError):
            last["looked"], changed = since, False  # look again next time
        if not unread and not changed:
            # Opening the library can read a replacement before the poll.
            # Equal counts and no unread IDs do not mean the keys stayed the same.
            if known is None or service.items.keys() <= known:
                return arrived
            rescan = False
    if not current():
        return arrived
    had = set(service.items)
    known = had if known is None else known
    try:
        if rescan:
            service.scan()
    except (httpx.HTTPError, OSError, ValueError):
        last["print"], last["known"], last["looked"] = before, known, since  # look again next time
        raise
    if not current():
        return arrived
    if source in service.scan_errors:
        # scan() kept a cached index. A missing page is not evidence that
        # any of the newly announced titles belong to a different library.
        last["print"], last["known"], last["looked"] = before, known, since
        return arrived
    items = service.items
    last["known"] = set(items)
    elsewhere |= unread - last["known"]
    queued = list(arrived)
    for key, item in list(items.items()):
        if key in had and (store.get_state(key).get("status") or "new") != "new":
            continue  # looked at already since the last look (a webhook, or you)
        if key not in known and (store.get_state(key).get("status") or "new") in ("new", "missing"):
            if current() and service.enqueue_if_current(item, "new"):
                queued.append(key)
    if len(queued) > len(arrived):
        log.info("New in the library: %d title%s queued", len(queued), "" if len(queued) == 1 else "s")
    _note_unasked(store, service, last)
    return queued


UNASKED = "unasked-titles.json"  # in the settings folder: titles nobody has asked facts for, as of the last look


def _chosen_libraries(s) -> list[str]:
    source = (s.sources() or [""])[0]
    return [source, *map(str, s.media_folders if source == "files"
                         else getattr(s, "libraries" if source == "plex" else f"{source}_libraries", []))]


def _unasked(store: Store, service: Service) -> set[str]:
    return {k for k in list(service.items) if (store.get_state(k).get("status") or "new") == "new"}


def _note_unasked(store: Store, service: Service, last: dict) -> None:
    """What `arrived_while_off` needs after the next start. Every other title has a state, so it is known anyway."""
    if service.scan_errors:
        return  # a library that couldn't be read just now: its titles aren't new when they are back
    note = {"libraries": _chosen_libraries(store.settings), "titles": sorted(_unasked(store, service))}
    if note != last.get("noted"):
        store._write_text(store.root / UNASKED, json.dumps(note, separators=(",", ":")))
        last["noted"] = note


def arrived_while_off(store: Store, service: Service) -> list[str]:
    """Titles that came while Factrack was stopped, for an update or because the whole machine started again. The
    first look after a start only noted them, so a new film waited for the nightly check, and one swapped for a
    better copy meanwhile lost its facts until then. Without a note from before, or with other libraries chosen,
    nothing can be said to be new."""
    s = store.settings
    if not (s.setup_complete and s.auto_new_media):
        return []
    try:
        note = json.loads((store.root / UNASKED).read_text(encoding="utf-8"))
        if note["libraries"] != _chosen_libraries(s):
            return []
        before = set(note["titles"])
    except (OSError, ValueError, KeyError, TypeError):
        return []
    queued = [k for k in sorted(_unasked(store, service) - before)
              if (item := service.items.get(k)) and service.enqueue_if_current(item, "new")]
    if queued:
        log.info("Arrived while Factrack was stopped: %d title%s queued", len(queued), "" if len(queued) == 1 else "s")
    return queued


FOLDER_QUIET_S, FOLDER_WAIT_S = 20, 180


def look_in_folders(store: Store, service: Service, names: dict | set[str]) -> list[str]:
    """Read the media folders and queue the titles that are new, and those at `names` (folder/file) that changed."""
    revision = service.connection_revision
    known = set(service.items)
    service.scan()
    queued = []
    items = list(service.items.items())
    matched = folders_mod.reported_files((item for _, item in items), names)
    for key, item in items:
        if revision != service.connection_revision or not store.settings.auto_new_media:
            break
        named = any(f in matched for f in item.files)
        if not named and (key in known or not known):  # (nothing known yet: everything would look new)
            continue
        trigger = _file_news(store, service, key, item)
        if trigger and store.settings.auto_new_media and service.enqueue_if_current(item, trigger):
            queued.append(key)
    if queued:
        log.info("Radarr/Sonarr: %d title%s queued", len(queued), "" if len(queued) == 1 else "s")
    return queued


def _file_news(store: Store, service: Service, key: str, item) -> str | None:
    """Someone said this title's file is new or changed: how to look at it again, if that can bring anything."""
    status = store.get_state(key).get("status") or "new"
    if status in ("new", "missing", "no-subs", "error"):
        return "new"
    if status in ("ready", "empty") and item.track_key and (service.copy_changed(key, item)
                                                            or service.file_deleted(key, item)):
        # a better copy saved over the old one, or the same one again (Sonarr and Radarr delete the subtitle files
        # with the video they replace): fit again, never asking the AI
        return "community"
    return None


def look_for_named(store: Store, service: Service) -> list[str]:
    """The files Radarr, Sonarr or Bazarr named, among the titles of Plex, Jellyfin or Emby: an upgraded film is fitted
    again and one that waited for subtitles gets its facts, without waiting for the nightly check. A file the media
    server hasn't read yet is looked for again next time."""
    revision = service.connection_revision
    names, sequence = service.arrivals.snapshot()
    s = store.settings
    if not names or not (s.setup_complete and s.auto_new_media) or "files" in s.sources():
        return []
    queued, found = [], set()
    items = list(service.items.items())
    matched = folders_mod.reported_files((item for _, item in items), names)
    for key, item in items:
        mine = {name for f in item.files for name in matched.get(f, ())}
        if not mine or not item.track_key:
            continue
        if store.get_state(key).get("status") == "no-subs" and service.scheduled_no_subs_same(key, item):
            continue  # nothing has come yet
        trigger = _file_news(store, service, key, item)
        if (trigger and store.settings.auto_new_media and revision == service.connection_revision
                and service.enqueue_if_current(item, trigger)):
            queued.append(key)
            found |= mine
    service.arrivals.found(found, through=sequence)
    if queued:
        log.info("New files: %d title%s queued", len(queued), "" if len(queued) == 1 else "s")
    return queued


def run_scheduled(store: Store, service: Service) -> list[str]:
    """One scheduled check: new titles (if on), and community notes added or removed since a title was done (if on).
    Neither uses the AI unless "AI writes notes" allows it for new titles. Returns the keys it queued."""
    s = store.settings
    if not s.setup_complete or not (s.nightly_scan or s.community_updates):
        return []
    try:
        service.scan()
    except httpx.HTTPError:
        return []
    queued, names = [], service.names_once()
    for key, item in list(service.items.items()):
        state = store.get_state(key)
        status = state.get("status") or "new"
        trigger, gone = None, False
        if s.nightly_scan and status in ("new", "missing"):
            if not service.scheduled_index_miss(item):
                trigger = "nightly"
        elif (s.nightly_scan or s.community_updates) and status in ("no-subs", "error") and item.track_key:
            # subtitles often arrive after the film (Bazarr, or Plex's subtitle search, as the title's page says), and
            # an error is often fixed meanwhile (a folder mapping, a full disk, the AI provider back up)
            if not (status == "no-subs" and service.scheduled_no_subs_same(key, item)):
                trigger = "nightly" if s.nightly_scan else "community"
        elif status == "no-sources" and item.track_key and service.may_have_community_notes(item.track_key):
            trigger = "community"  # nothing for the AI to read, but the community has facts for it now
        elif status in ("ready", "empty") and item.track_key and (
                service.copy_changed(key, item, names) or (gone := service.file_deleted(key, item)) or service.own_changed(key, item)
                or service.looks_old(key) or service.written_elsewhere(key, item) and service.local_videos(item)):
            # a better copy saved over the old one, new or re-synced subtitles, a file of ours that something
            # deleted, or one written under other display settings: fit again, never asking the AI
            trigger = "community"
        elif s.community_updates and status in ("ready", "empty") and item.track_key:
            try:  # community notes added, removed, corrected, retimed or checked: refit and rewrite (no AI)
                # A repository that can't be reached is not "its notes were removed": leave the title as it is.
                if service.community_answered(item.track_key) and (
                        service.community_ids(item.track_key) != state.get("community_ids", [])
                        or service.community_print(item.track_key) != state.get("community_print", "")):
                    trigger = "community"
            except Exception:
                log.warning("Community check failed for %s", key, exc_info=True)
        if trigger and service.enqueue_if_current(item, trigger):
            queued.append(key)
            if gone:  # (noted before it was sure to be queued, a library read again just then left it deleted for good)
                store.set_state(key, put_back=True)
    log.info("Scheduled check: %d titles queued", len(queued))
    return queued


def main():
    import sys

    import uvicorn

    from ..config import ConfigNotWritable
    # An empty FACTRACK_PORT (a blank field in a container template) means the usual port; anything that isn't a
    # port number gets one clear line, like an unwritable settings folder, not a traceback.
    raw = os.environ.get("FACTRACK_PORT", "").strip() or "8642"
    if not raw.isascii() or not raw.isdigit() or not 1 <= int(raw) <= 65535:
        print(f"ERROR: FACTRACK_PORT must be a port number from 1 to 65535 (got {raw!r}). Leave it empty for 8642.",
              file=sys.stderr, flush=True)
        raise SystemExit(78)
    port = int(raw)
    try:
        app = create_app()
    except ConfigNotWritable as e:  # one clear line in the container log, not a traceback
        print(f"ERROR: {e}", file=sys.stderr, flush=True)
        raise SystemExit(78)  # EX_CONFIG
    # docker stop waits 10 s before it kills: an open now-playing stream must not hold the server past that, or the
    # last second of status changes is lost with it.
    config = uvicorn.Config(app, host=os.environ.get("FACTRACK_HOST", "").strip() or "0.0.0.0", port=port,
                            timeout_graceful_shutdown=5)
    from .. import logs
    logs.keep_uvicorn()  # after uvicorn's own logging setup, which the line above does
    server = uvicorn.Server(config)
    try:  # (what uvicorn.run does)
        server.run()
    except KeyboardInterrupt:
        pass
    if not server.started:
        raise SystemExit(3)  # couldn't start (the port is taken): the reason is in the log


if __name__ == "__main__":
    main()
