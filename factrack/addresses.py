"""Is this an address that can be asked at all? A slip while typing one ("http://tower..local", "http://192.168.1.10:abc")
raises one of several unrelated errors, some of them only once it is used."""

from __future__ import annotations

import re
import unicodedata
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
    """The password in an address ("https://me:secret@notes.example.org"), as it is written there and as it is meant. A
    token on its own ("https://token@notes.example.org") is one too."""
    m = re.match(r"https?://(?:[^/?#@:]*:)?([^/?#]*)@", url, re.I) if isinstance(url, str) else None
    return sorted({m[1], unquote(m[1])}) if m and m[1] else []


def pasted(key) -> str:
    """A key or token as it was meant. Copied off a web page or out of a message it can bring along spaces, a line
    break, curly quotes or characters nobody sees; one of those in a GitHub token stopped every community fact. ValueError
    when it holds something no key does."""
    key = "".join(c for c in key if not c.isspace() and unicodedata.category(c) not in ("Cf", "Cc")
                  ).strip("\"'\u2018\u2019\u201c\u201d\u00ab\u00bb`") if isinstance(key, str) else ""
    if not key.isascii():
        raise ValueError(next(c for c in key if not c.isascii()))
    return key


def shown(url: str) -> str:
    """An address without its user name and password, for anyone to see."""
    return re.sub(r"^(https?://)[^/?#]*@", r"\1", url, flags=re.I)


HIDDEN = "***"


def masked(url):
    """An address as Settings shows it: that it has a sign-in in it, and not which."""
    return re.sub(r"^(https?://)[^/?#]*@", rf"\1{HIDDEN}@", url, flags=re.I) if isinstance(url, str) else url


def unmasked(url, saved) -> str:
    """What `masked` hid, back in an address that came from a page: the saved address it was shown for. An address that
    isn't one of `saved` gets no sign-in: ValueError."""
    if not isinstance(url, str) or masked(url) != url or f"://{HIDDEN}@" not in url:
        return url
    for real in saved:
        if isinstance(real, str) and masked(real).rstrip("/") == url.strip().rstrip("/"):
            return real
    raise ValueError("Type the user name and password in that address again: they stay with the address they were saved for.")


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


def trouble(e: Exception) -> str:
    """Why an address couldn't be read, in a few plain words, to go in a sentence."""
    if isinstance(e, httpx.HTTPStatusError):
        if e.response.is_redirect:
            return "it sends visitors on to another address"
        return {401: "it wants a sign-in", 403: "it didn't let Factrack in", 404: "it has nothing there",
                429: "it's getting too many requests just now",
                503: "it's still starting, or busy: try again in a minute"}.get(
                    e.response.status_code, f"it answered with an error, {e.response.status_code}")
    said = str(e)
    if isinstance(e, httpx.TimeoutException):
        return "no answer in time"
    if isinstance(e, httpx.ConnectError):
        if "WRONG_VERSION_NUMBER" in said or "record layer" in said:
            return "it doesn't use https, so start the address with http://"
        if "CERTIFICATE_VERIFY" in said:
            return "its https certificate isn't one that can be checked"
        if "Name or service" in said or "name resolution" in said or "nodename" in said or "No address" in said:
            return "there's no server by that name"
        return "nothing answers there"
    if isinstance(e, (httpx.TransportError, httpx.TooManyRedirects)):
        return "the connection broke off"
    if isinstance(e, httpx.DecodingError) or not isinstance(e, httpx.HTTPError) or not said:
        return "its answer made no sense"
    return said[0].lower() + said[1:].rstrip(".") if not re.match(r"(Plex|Jellyfin|Emby|Quick)\b", said) else said.rstrip(".")
