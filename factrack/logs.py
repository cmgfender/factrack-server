"""Logging: a rotating log file in the settings folder, secrets masked, and a diagnostics bundle to send for help."""

from __future__ import annotations

import io
import json
import logging
import logging.handlers
import platform
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

log = logging.getLogger("factrack")
FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
# A key in an address that isn't the saved one: usually the right one with a letter missing, or the one before.
_QUERY_KEY = re.compile(r"([?&](?:key|token|x-plex-token|api_key)=)[^&\s\"']+", re.I)
# The user name and password, or the token, an address can have in it: https://me:secret@notes.example.org
_SIGN_IN = re.compile(r"(https?://)[^/?#\s\"'@]*@", re.I)
# What would move the cursor or color a terminal, or start a line that looks like one of ours
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]")


class _LogFile(logging.handlers.RotatingFileHandler):
    """The log file. On a full or read-only disk a line that can't be written is dropped quietly: Python's own
    answer is a traceback on the console for every line, which buried the one line saying the disk is full."""

    def handleError(self, record):
        if not isinstance(sys.exc_info()[1], OSError):
            super().handleError(record)


def version() -> str:
    """The version people see. A tagged image says exactly which (0.3.2-rc.6); an image built from main says
    0.3.2+main.abc1234, so a test build can't be mistaken for a release."""
    import os
    try:
        from importlib.metadata import version as v
        base = v("factrack-server")
    except Exception:  # running from a checkout
        base = "dev"
    build = os.environ.get("FACTRACK_BUILD", "").strip()
    if build.startswith("v") and build[1:2].isdigit():
        return build[1:]
    if build.startswith("main-") and len(build) > 5:
        return f"{base}+main.{build[5:12]}"
    return base


class _Redact(logging.Filter):
    """Masks every saved secret (Plex token, AI key, GitHub token) wherever it would appear in a log line."""

    def __init__(self, secrets):
        super().__init__()
        self.secrets = secrets

    def filter(self, record: logging.LogRecord) -> bool:
        values = [s for s in self.secrets() if s and len(s) >= 6]
        if isinstance(record.args, tuple) and record.name == "uvicorn.access":
            # uvicorn's access lines are formatted from their args (client, method, path with query, ...): mask
            # inside them and keep their shape. The webhook address carries its key in the query.
            def clean(a):
                if not isinstance(a, str):
                    return a
                for s in values:
                    a = a.replace(s, "[hidden]")
                return _QUERY_KEY.sub(r"\1[hidden]", a)
            record.args = tuple(clean(a) for a in record.args)
            return True
        msg = _hide(record.getMessage(), values)
        # Titles, file names and addresses come from outside: none may write a line of its own, or work the terminal.
        record.msg = _CONTROL.sub(lambda m: f"\\x{ord(m[0]):02x}", msg).replace("\n", "\n    ")
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = _hide(record.exc_text, values)
        return True


def log_dir(root: Path) -> Path:
    return Path(root) / "logs"


def setup(store, level: int = logging.INFO) -> Path:
    """Send factrack's logs (and uvicorn's) to {config}/logs/factrack.log, 5 files of 2 MB, plus the console.
    Safe to call more than once."""
    d = log_dir(store.root)
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:  # a full disk: the console still gets every line
        pass
    path = d / "factrack.log"
    redact = _Redact(lambda: store.settings.secrets())
    # uvicorn sets up its own access log handlers when it starts; a filter on the logger itself stays.
    access = logging.getLogger("uvicorn.access")
    for f in [f for f in access.filters if isinstance(f, _Redact)]:
        access.removeFilter(f)
    access.addFilter(redact)
    for name in ("factrack", "uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.setLevel(level)
        for h in list(lg.handlers):
            if getattr(h, "_factrack", False):
                lg.removeHandler(h)
                h.close()
        fh = _LogFile(path, maxBytes=2_000_000, backupCount=4, encoding="utf-8", delay=True)
        fh.setFormatter(logging.Formatter(FORMAT))
        fh.addFilter(redact)
        fh._factrack = True
        lg.addHandler(fh)
        if name == "factrack":
            ch = logging.StreamHandler(sys.stderr)
            ch.setFormatter(logging.Formatter(FORMAT))
            ch.addFilter(redact)
            ch._factrack = True
            lg.addHandler(ch)
            lg.propagate = False
    log.info("Factrack server %s starting (Python %s, %s); settings in %s",
             version(), platform.python_version(), platform.platform(terse=True), store.root)
    return path


def keep_uvicorn(server_log: str = "uvicorn") -> bool:
    """Call once uvicorn has set up its own logging (it replaces the handlers on its loggers when it is configured,
    setup()'s among them): its lines go to factrack.log too. Without this a request that failed with a traceback,
    or a port already in use, showed only in the container's console and never in the diagnostics bundle."""
    ours = [h for h in log.handlers if getattr(h, "_factrack", False) and isinstance(h, logging.FileHandler)]
    lg = logging.getLogger(server_log)
    if not ours or any(h is ours[0] for h in lg.handlers):
        return False
    for h in [h for h in lg.handlers if getattr(h, "_factrack", False)]:
        lg.removeHandler(h)
    for name in (server_log, server_log + ".error"):  # (.error hands its lines to its parent: one copy each)
        for h in [h for h in logging.getLogger(name).handlers if getattr(h, "_factrack", False)]:
            logging.getLogger(name).removeHandler(h)
    lg.addHandler(ours[0])
    return True


def _ffmpeg() -> str:
    if not shutil.which("ffmpeg"):
        return "not installed"
    try:
        out = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, timeout=10).stdout
        return out.splitlines()[0] if out else "installed"
    except (OSError, subprocess.SubprocessError):
        return "installed, but didn't answer"


def _hide(text: str, secrets) -> str:
    for s in secrets:
        if s and len(s) >= 6:
            text = text.replace(s, "[hidden]")
    return _QUERY_KEY.sub(r"\1[hidden]", _SIGN_IN.sub(r"\1[hidden]@", text))


def diagnostics(store, service, checks: list[dict] | None) -> bytes:
    """A zip to send when something's wrong: logs, settings without secrets, the setup check, each title's state.
    Holds no tokens, keys or subtitle text."""
    buf = io.BytesIO()
    secrets = store.settings.secrets()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        def write(name: str, data, **how) -> None:  # (addresses and messages can hold what the settings no longer show)
            z.writestr(name, _hide(json.dumps(data, indent=2, **how), secrets))
        z.writestr("README.txt",
                   "Factrack diagnostics, made " + time.strftime("%Y-%m-%d %H:%M:%S %Z") + ".\n"
                   "Contains: logs, settings with every token and key removed, the setup check, and each title's status.\n"
                   "It does not contain tokens, API keys, subtitles or notes.\n")
        about = {"factrack_server": version(), "python": platform.python_version(),
                 "platform": platform.platform(), "ffmpeg": _ffmpeg(), "settings_folder": str(store.root)}
        write("about.json", about)
        public = store.settings.public()
        if "webhook_path" in public:  # the key in the webhook address is a secret too: anyone with it starts scans
            public["webhook_path"] = public["webhook_path"].split("?", 1)[0] + "?key=[hidden]"
        write("settings.json", public, ensure_ascii=False)
        if checks is not None:
            write("check-setup.json", checks, ensure_ascii=False)
        titles = []
        for key, item in list(service.items.items()):
            st = dict(store.get_state(key))
            st.pop("sync", None)
            titles.append({"rating_key": key, "title": item.label, "kind": item.kind, "track_key": item.track_key,
                           "files": item.files, **st})
        write("titles.json", titles, ensure_ascii=False, default=str)
        try:
            write("usage.json", store.usage(), default=str)
        except Exception:  # never let one part stop the download
            pass
        d = log_dir(store.root)
        for p in sorted(d.glob("factrack.log*")):
            try:  # lines from before a key was saved here, or by an older version, aren't masked in the file itself
                z.writestr(f"logs/{p.name}", _hide(p.read_text(encoding="utf-8", errors="replace"), secrets))
            except OSError:  # put away for a new one just now
                continue
    return buf.getvalue()
