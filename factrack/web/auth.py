"""An optional password for the server's own pages. Apps (/api/v1), Plex's webhook and the health check stay open."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import os
import re
import secrets

COOKIE = "factrack_session"
ROUNDS = 200_000
log = logging.getLogger("factrack")

OPEN = ("/login", "/api/ui/login", "/static/", "/api/v1/", "/healthz", "/.well-known/", "/api/docs", "/openapi.json")


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), ROUNDS).hex()
    return f"pbkdf2_sha256${ROUNDS}${salt}${digest}"


def same(got: str, want: str) -> bool:
    """Constant-time comparison that is simply False for any odd input (hmac.compare_digest raises on non-ASCII str)."""
    return hmac.compare_digest((got or "").encode("utf-8", "surrogatepass"), (want or "").encode("utf-8", "surrogatepass"))


def check_password(password: str, stored: str) -> bool:
    try:
        algo, rounds, salt, digest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        got = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), int(rounds)).hex()
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, digest)


SESSION_DAYS = 30


def session_token(stored_hash: str, secret: str, issued: int | None = None) -> str:
    """A sign-in cookie: when it was given, signed. Changes whenever the password does, so a new password signs
    everyone out, and runs out after SESSION_DAYS: a copied cookie no longer works for good."""
    import time
    issued = int(time.time()) if issued is None else int(issued)
    mac = hmac.new(secret.encode("utf-8"), f"factrack-session:{issued}:".encode() + stored_hash.encode("utf-8"),
                   "sha256").hexdigest()
    return f"{issued}.{mac}"


def session_ok(cookie: str, stored_hash: str, secret: str) -> bool:
    import time
    issued, _, _ = (cookie or "").partition(".")
    if not re.fullmatch(r"[0-9]{1,15}", issued) or not 0 <= time.time() - int(issued) <= SESSION_DAYS * 86400:
        return False
    return same(cookie, session_token(stored_hash, secret, int(issued)))


def is_open(path: str) -> bool:
    return any(path == p.rstrip("/") or path.startswith(p) for p in OPEN)


# Names that only resolve inside a home network. Anything else, with no password set, may be a web page that pointed
# its own domain at this server (DNS rebinding) to read settings or send your AI key elsewhere.
LOCAL_SUFFIXES = (".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain", ".localhost", ".ts.net")


def allowed_hosts() -> set[str]:
    """Names listed in FACTRACK_ALLOWED_HOSTS (comma-separated), lowercase."""
    return {h.strip().lower() for h in os.environ.get("FACTRACK_ALLOWED_HOSTS", "").split(",") if h.strip()}


_HOST = re.compile(r"(\[[0-9a-f:.%]+\]|[a-z0-9._-]+)(:[0-9]{1,5})?|[0-9a-f:]+")  # an address or a name, and a port


_FRAME = re.compile(r"((?:https?://)?(?:[A-Za-z0-9*._-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?)(?:/.*)?")


def allowed_frames() -> list[str]:
    """Addresses listed in FACTRACK_ALLOWED_FRAMES (comma-separated, such as https://dash.example.com): a dashboard that
    may show Factrack's pages inside its own. "*" is any. As copied from the address bar will do: a browser compares
    only the part before the first slash."""
    out = []
    for listed in filter(None, (f.strip() for f in os.environ.get("FACTRACK_ALLOWED_FRAMES", "").split(","))):
        if got := _FRAME.fullmatch(listed):
            out.append(got[1])
        else:
            log.warning("FACTRACK_ALLOWED_FRAMES: %r isn't an address, so it's left out. Use one like "
                        "http://192.168.1.9:7575, and commas between several.", listed[:200])
    return out


def host_is_local(host_header: str) -> bool:
    """True for an IP address, localhost, a bare machine name (tower), a home-network name (tower.local), or a name
    listed in FACTRACK_ALLOWED_HOSTS (comma-separated, for a reverse proxy's domain)."""
    host = (host_header or "").strip().lower()
    if not _HOST.fullmatch(host) and "*" not in allowed_hosts():
        return False  # nothing a browser would send ("[::1].evil.example", "tower/x")
    if host.startswith("["):  # [::1]:8642
        host = host[1:].split("]", 1)[0]
    elif host.count(":") == 1:
        host = host.rsplit(":", 1)[0]
    host = host.rstrip(".")
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    extra = allowed_hosts()
    if "*" in extra or host in extra:
        return True
    return host == "localhost" or "." not in host or host.endswith(LOCAL_SUFFIXES)
