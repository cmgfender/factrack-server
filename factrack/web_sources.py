"""Research on the web too: pages beyond Wikipedia that notes may draw from.

The rules are the same as for Wikipedia. The server fetches every page itself and gives the AI that page's text, and
a note is kept only when its evidence is found word for word in the text that was fetched (generate.py). So a note's
proof is always a quote from a page that was really read, with its address and the date it was read.

Where the pages come from:
1. The articles the film's Wikipedia page itself cites (its references), for every AI provider.
2. When the provider can search the web (Claude, Gemini), what that search finds.

What's never used: IMDb and other trivia sites (the community doesn't accept them as proof), Wikipedia mirrors,
social media and video sites (nothing quotable), and any address that isn't on the public internet.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
import urllib.parse
from datetime import date
from html.parser import HTMLParser

import httpx

from .importer import trivia_site
from .sources import Source

log = logging.getLogger("factrack.web")

MAX_PAGES = 5  # pages fetched per title, besides Wikipedia
MAX_PAGE_BYTES = 3_000_000  # read no more of a page than this
MAX_PAGE_CHARS = 30_000  # text kept per page, so the AI's input stays affordable
MIN_PAGE_CHARS = 1_500  # less than this is a cookie wall, an index page or a stub
PER_HOST = 1  # one page per site, so one source doesn't dominate

SKIP_HOSTS = ("wikipedia.org", "wikimedia.org", "wikidata.org", "wikiwand.com", "youtube.com", "youtu.be",
              "twitter.com", "x.com", "facebook.com", "instagram.com", "tiktok.com", "reddit.com", "pinterest.com",
              "amazon.com", "google.com", "books.google.com", "worldcat.org", "doi.org", "jstor.org", "archive.ph")
GOOGLE_REDIRECT = "vertexaisearch.cloud.google.com"  # Gemini's grounding links; followed to the page itself


def _host(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _skipped_host(host: str) -> bool:
    return any(host == d or host.endswith("." + d) for d in SKIP_HOSTS)


def usable(url: str) -> bool:
    """An http(s) address worth trying: not a trivia site, not Wikipedia or social media."""
    if not isinstance(url, str) or not re.match(r"https?://", url, re.I) or len(url) > 2000:
        return False
    host = _host(url)
    return bool(host) and "." in host and not trivia_site(url) and not _skipped_host(host)


def public_address(host: str) -> bool:
    """True only if every address the name resolves to is on the public internet. The server sits on a home
    network: it must never be tricked into fetching the router, Plex, or itself."""
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError, OSError):
        return False
    addrs = {i[4][0] for i in infos}
    return bool(addrs) and all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addrs)


def wikipedia_references(client: httpx.Client, page_title: str) -> list[str]:
    """The outside pages a Wikipedia article cites, in the order it cites them."""
    r = client.get("https://en.wikipedia.org/w/api.php", params={
        "action": "parse", "page": page_title, "prop": "externallinks", "format": "json", "redirects": 1})
    r.raise_for_status()
    return [u for u in (r.json().get("parse") or {}).get("externallinks") or [] if isinstance(u, str)]


class _Text(HTMLParser):
    """Readable text of a page: paragraphs and headings, without scripts, menus, headers and footers."""
    SKIP = {"script", "style", "noscript", "nav", "header", "footer", "aside", "form", "svg", "button", "select",
            "template", "iframe"}
    BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "tr", "section", "article"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.depth, self.title, self._in_title = [], 0, "", False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.depth += 1
        elif tag == "title":
            self._in_title = True
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.depth:
            self.depth -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self.depth:
            self.out.append(data)


def page_text(html: str) -> tuple[str, str]:
    """(title, text) of an HTML page; text is whitespace-tidied, one paragraph per line."""
    p = _Text()
    try:
        p.feed(html)
        p.close()
    except Exception:  # noqa: BLE001  a broken page gives what was read so far
        pass
    lines = [re.sub(r"[ \t\r\f\v ]+", " ", x).strip() for x in "".join(p.out).split("\n")]
    text = "\n".join(x for x in lines if len(x) > 1)
    return re.sub(r"\s+", " ", p.title).strip(), text


def fetch_page(client: httpx.Client, url: str, check_address=public_address) -> Source | None:
    """One page as a source, or None. Every hop of a redirect is checked: public addresses only, never a
    trivia site. Only HTML and plain text, and only the first MAX_PAGE_BYTES."""
    for _ in range(6):
        host = _host(url)
        if not re.match(r"https?://", url, re.I) or not host or not check_address(host):
            return None
        if trivia_site(url) or (_skipped_host(host) and host != GOOGLE_REDIRECT):
            return None
        try:
            with client.stream("GET", url, follow_redirects=False, timeout=20,
                               headers={"Accept": "text/html,text/plain;q=0.9"}) as r:
                if r.is_redirect and r.headers.get("location"):
                    url = urllib.parse.urljoin(url, r.headers["location"])
                    continue
                kind = r.headers.get("content-type", "").split(";")[0].strip().lower()
                if r.status_code != 200 or kind not in ("text/html", "application/xhtml+xml", "text/plain"):
                    return None
                body = b""
                for chunk in r.iter_bytes():
                    body += chunk
                    if len(body) >= MAX_PAGE_BYTES:
                        break
                html = body.decode(r.encoding or "utf-8", errors="replace")
        except (httpx.HTTPError, ValueError) as e:
            log.info("Couldn't read %s: %s", url, e)
            return None
        title, text = page_text(html) if kind != "text/plain" else ("", html)
        if len(text) < MIN_PAGE_CHARS:
            return None
        site = re.sub(r"^www\.", "", host)
        name = f"{title[:100]} ({site})" if title else site
        return Source("", name, url, text[:MAX_PAGE_CHARS], retrieved=date.today().isoformat())
    return None


def gather(client: httpx.Client, wiki: Source | None, what: str, llm=None, limit: int = MAX_PAGES,
           check_address=public_address) -> list[Source]:
    """Up to `limit` readable web pages about a title: what the AI's own web search finds first (when the provider
    has one), then the pages Wikipedia cites. One page per site."""
    candidates: list[str] = []
    finder = getattr(llm, "find_pages", None)
    if callable(finder):
        try:
            from .importer import TRIVIA_SITES
            candidates += finder(what, avoid=TRIVIA_SITES) or []
        except Exception as e:  # noqa: BLE001  search is a bonus: Wikipedia's references still work
            log.info("Web search didn't work (%s); using the pages Wikipedia cites", e)
    if wiki is not None and wiki.url:
        try:
            candidates += wikipedia_references(client, urllib.parse.unquote(wiki.url.rsplit("/wiki/", 1)[-1]))
        except (httpx.HTTPError, ValueError) as e:
            log.info("Couldn't read Wikipedia's references: %s", e)
    out, seen_hosts, tried = [], {}, set()
    for url in candidates:
        if len(out) >= limit or len(tried) >= limit * 4:
            break
        host = _host(url)
        if url in tried or not (usable(url) or host == GOOGLE_REDIRECT) or seen_hosts.get(host, 0) >= PER_HOST:
            continue
        tried.add(url)
        page = fetch_page(client, url, check_address=check_address)
        if page is None:
            continue
        final = _host(page.url or "")
        if seen_hosts.get(final, 0) >= PER_HOST:
            continue
        seen_hosts[host] = seen_hosts[final] = seen_hosts.get(final, 0) + 1
        out.append(page)
    return out
