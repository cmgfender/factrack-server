"""Is this an address that can be asked at all? A slip while typing one ("http://tower..local", "http://192.168.1.10:abc")
raises one of several unrelated errors, some of them only once it is used."""

from __future__ import annotations

import re
from urllib.parse import unquote

import httpx


def usable(url) -> bool:
    if not isinstance(url, str) or not re.match(r"^https?://[^\s/]+", url, re.I) or re.search(r"[\s\x00-\x1f]", url):
        return False
    try:
        u = httpx.URL(url)
        host = u.raw_host.decode("ascii")
        if not u.host or not host:
            return False
        if ":" not in host:  # (not an IPv6 address)
            host.encode("idna")  # what the connection does with it: an empty or overlong part fails here
        return u.port is None or 1 <= u.port <= 65535
    except (httpx.InvalidURL, ValueError, TypeError):
        return False


def sign_in(url) -> list[str]:
    """The password in an address ("https://me:secret@notes.example.org"), as it is written there and as it is meant."""
    m = re.match(r"https?://[^/?#@:]*:([^/?#]*)@", url, re.I) if isinstance(url, str) else None
    return sorted({m[1], unquote(m[1])}) if m and m[1] else []


def shown(url: str) -> str:
    """An address without its user name and password, for anyone to see."""
    return re.sub(r"^(https?://)[^/?#]*@", r"\1", url, flags=re.I)


def tidy(url) -> str:
    """A media server's own address, out of what people paste: the browser's address bar ("http://tower:8096/web/#/home"),
    or an address with nothing in front ("192.168.1.10:8096")."""
    url = url.strip() if isinstance(url, str) else ""
    if not url:
        return ""
    if m := re.match(r"https?://", url, re.I):  # (a phone's keyboard starts with a capital: Http://)
        scheme, rest = m[0].lower(), url[m.end():]
    elif "://" in url:
        return url
    else:
        scheme, rest = "http://", url.lstrip("/")
    host, slash, path = re.split(r"[?#]", rest, maxsplit=1)[0].partition("/")
    path = re.sub(r"(?:^|/)web(?:/.*)?$", "", slash and path.rstrip("/"), flags=re.I)
    return scheme + host + (f"/{path}" if path else "")


def own_machine(url: str) -> bool:
    """"localhost": inside a container that is the container, not the computer it runs on."""
    try:
        host = httpx.URL(url).host.lower().rstrip(".")
    except (httpx.InvalidURL, ValueError, TypeError):
        return False
    return host == "localhost" or host.startswith("127.") or host == "::1"
