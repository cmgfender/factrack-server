"""An optional password for the server's own pages. Apps (/api/v1), Plex's webhook and the health check stay open."""

from __future__ import annotations

import hashlib
import hmac
import secrets

COOKIE = "factrack_session"
ROUNDS = 200_000
OPEN = ("/login", "/api/ui/login", "/static/", "/api/v1/", "/healthz", "/.well-known/", "/api/docs", "/openapi.json")


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), ROUNDS).hex()
    return f"pbkdf2_sha256${ROUNDS}${salt}${digest}"


def check_password(password: str, stored: str) -> bool:
    try:
        algo, rounds, salt, digest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        got = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), int(rounds)).hex()
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, digest)


def session_token(stored_hash: str, secret: str) -> str:
    """Changes whenever the password does, so a new password signs everyone out."""
    return hmac.new(secret.encode("utf-8"), b"factrack-session:" + stored_hash.encode("utf-8"), "sha256").hexdigest()


def is_open(path: str) -> bool:
    return any(path == p.rstrip("/") or path.startswith(p) for p in OPEN)
