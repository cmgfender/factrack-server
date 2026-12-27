"""Rules from the 2026-12-04 legal scan: robots.txt, an identifying User-Agent, and no trivia-site sources."""
import httpx

from factrack import importer, lookup, sources, web_sources


def _client(robots: str | None, status: int = 200):
    def handle(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(status if robots is not None else 404, text=robots or "")
        return httpx.Response(200, headers={"content-type": "text/html"},
                              html="<html><title>Page</title><body><p>" + "A long enough sentence. " * 100 + "</p></body></html>")
    return httpx.Client(transport=httpx.MockTransport(handle))


def test_robots_txt_is_honoured():
    web_sources._robots.clear()
    ok = lambda host: True  # noqa: E731
    with _client("User-agent: *\nDisallow: /private/\n") as c:
        assert web_sources.fetch_page(c, "https://a.example/private/page", check_address=ok) is None
        assert web_sources.fetch_page(c, "https://a.example/open/page", check_address=ok) is not None
    with _client("User-agent: factrack-server\nDisallow: /\n") as c:
        assert web_sources.fetch_page(c, "https://b.example/page", check_address=ok) is None
    with _client(None) as c:  # no robots.txt: allowed
        assert web_sources.fetch_page(c, "https://c.example/page", check_address=ok) is not None
    with _client("", status=403) as c:  # robots.txt itself forbidden: stay out
        assert web_sources.fetch_page(c, "https://d.example/page", check_address=ok) is None


def test_user_agent_names_this_project():
    assert sources.USER_AGENT.startswith("factrack-server/")
    assert "github.com/cmgfender/factrack-server" in sources.USER_AGENT
    assert lookup.AGENT == sources.USER_AGENT  # Wikidata is asked with the version that's really running


def test_wikipedia_copies_count_as_trivia_sites():
    for url in ("https://kids.kiddle.co/X", "https://www.wikiwand.com/en/X", "https://tvtropes.org/pmwiki/X"):
        assert importer.trivia_site(url), url
    assert not importer.trivia_site("https://en.wikipedia.org/w/index.php?oldid=1")
