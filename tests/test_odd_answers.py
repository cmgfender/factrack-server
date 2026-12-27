"""Plex, Jellyfin, Emby, plex.tv, GitHub and Wikidata answering with something odd, or with an error: no title stops the
others, nothing that shows goes away because of it, and what the pages say is what to do about it."""

import httpx
import pytest

from factrack import lookup
from factrack.addresses import pasted, trouble
from factrack.jellyfin import MediaServer, MediaServerError
from factrack.nowplaying import plex_sessions, server_sessions
from factrack.plex import PlexBadAnswer, PlexServer, check_pin, create_pin, list_servers
from factrack.service import media_trouble
from test_leftovers import Home

PLEX = "http://192.168.1.10:32400"
ALL = ["Film 1.mis.srt", "Film 1.zxx.srt", "Film 2.mis.srt", "Film 2.zxx.srt"]


@pytest.fixture
def home(tmp_path):
    return Home(tmp_path)


def _answers(table: dict):
    """An address that answers with the table's entry for the path, or 404."""
    return httpx.MockTransport(lambda q: httpx.Response(200, json=table[q.url.path]) if q.url.path in table
                               else httpx.Response(404))


# ---- titles with odd details ----

ODD = [None, 5, 2.5, True, [1], {"a": 1}]


@pytest.mark.parametrize("odd", ODD)
def test_a_show_or_film_with_an_odd_name_is_still_a_title(odd):
    """A show whose name wasn't text stopped the server's work for every title after it, until a restart."""
    def plex(q):
        rows = {"1": [{"ratingKey": "1", "title": odd, "year": 2001, "Guid": [{"id": "imdb://tt0000001"}], "thumb": odd}],
                "2": [{"ratingKey": "9", "title": odd, "Guid": [{"id": "imdb://tt0000009"}], "thumb": odd}],
                "4": [{"ratingKey": "10", "title": odd, "grandparentRatingKey": "9", "parentIndex": 1, "index": 2}]}
        return httpx.Response(200, json={"MediaContainer": {"size": 1, "Metadata": rows[q.url.params["type"]]}})
    px = PlexServer(PLEX, "t", "c", transport=httpx.MockTransport(plex))
    film, episode = px.movies("1")[0], px.episodes("2")[0]
    assert film.track_key == "movies/tt0000001" and episode.track_key == "tv/tt0000009/s01e02"
    assert isinstance(film.label, str) and "S01E02" in episode.label

    def jellyfin(q):
        rows = [{"Id": "s", "Name": odd, "ProviderIds": {"Imdb": "tt0000009"}}] if q.url.params["IncludeItemTypes"] == "Series" \
            else [{"Id": "e", "Type": "Episode", "Name": odd, "SeriesId": "s", "IndexNumber": 2, "ParentIndexNumber": 1,
                   "MediaSources": odd}, {"Id": "f", "Type": "Movie", "Name": odd, "ProviderIds": odd, "MediaSources": odd}]
        return httpx.Response(200, json={"Items": rows, "TotalRecordCount": len(rows)})
    jf = MediaServer("jellyfin", "http://192.168.1.10:8096", "t", "u", transport=httpx.MockTransport(jellyfin))
    episode, film = jf.items({"key": "lib"})
    assert episode.track_key == "tv/tt0000009/s01e02" and "S01E02" in episode.label and isinstance(film.label, str)


@pytest.mark.parametrize("season, episode", [(-1, 1), (1, -1), (10 ** 9, 1), (float("inf"), 1), ("x", 1)])
def test_a_number_that_cant_be_right_is_no_match(season, episode):
    """It ended in "Something went wrong (KeyError: not a track id)" on the title."""
    rows = {"2": '{"ratingKey": "9", "title": "A Show", "Guid": [{"id": "imdb://tt0000009"}]}',
            "4": f'{{"ratingKey": "10", "title": "E", "grandparentRatingKey": "9", "parentIndex": '
                 f'{"1e999" if season == float("inf") else repr(season).replace(chr(39), chr(34))}, "index": {episode}}}'}
    px = PlexServer(PLEX, "t", "c", transport=httpx.MockTransport(lambda q: httpx.Response(
        200, text=f'{{"MediaContainer": {{"size": 1, "Metadata": [{rows[q.url.params["type"]]}]}}}}')))
    assert px.episodes("2")[0].track_key is None


def test_a_notification_that_fails_doesnt_stop_the_titles_after_it(home, monkeypatch):
    def broken(*_):
        raise TypeError("sequence item 0: expected str instance, int found")
    monkeypatch.setattr(home.svc.notifier, "title", broken)
    for key in list(home.svc.items):
        home.svc.enqueue(key, "community")
    home.idle()
    assert home.svc._worker.is_alive() and home.svc.current is None and home.svc.queue.empty()
    assert [home.state(n)["status"] for n in (1, 2)] == ["ready", "ready"]


# ---- signing in ----

@pytest.mark.parametrize("odd", ["", None, 5.5, [1], {"a": 1}, "caf\u00e9"])
def test_a_sign_in_that_isnt_one_is_no_sign_in(odd):
    """Saved as it came, every later request to the server failed on it."""
    if odd != 5.5:
        assert check_pin("c", 5, transport=_answers({"/api/v2/pins/5": {"id": 5, "authToken": odd}})) is None
        server = {"name": odd, "provides": "server", "accessToken": odd, "connections": [
            {"uri": PLEX, "local": True, "relay": odd}, {"uri": odd}, odd]}
        got = list_servers("c", "mine", transport=_answers({"/api/v2/resources": [server, odd]}))
        assert len(got) == 1 and got[0]["token"] == "mine" and got[0]["connections"][0] == PLEX
        with pytest.raises(MediaServerError):
            MediaServer("jellyfin", "http://x", transport=_answers({"/Users/AuthenticateByName": {
                "AccessToken": odd, "User": {"Id": "u", "Name": odd}}})).sign_in("me", "p")
    if odd in ("", None, [1], {"a": 1}):
        with pytest.raises(PlexBadAnswer):
            create_pin("c", transport=_answers({"/api/v2/pins": {"id": 5, "code": odd}}))
        with pytest.raises(MediaServerError):
            MediaServer("jellyfin", "http://x", transport=_answers({"/QuickConnect/Initiate": {
                "Secret": odd, "Code": "123456"}})).quick_connect_start()


@pytest.mark.parametrize("text, key", [
    (" abc123 ", "abc123"), ("\u201cabc123\u201d", "abc123"), ("abc\u200b123\u00a0", "abc123"), ("abc\n123\r\n", "abc123"),
    ("'abc123'", "abc123"), ("", ""), (None, ""), (5, "")])
def test_a_pasted_key_is_read_as_it_was_meant(text, key):
    assert pasted(text) == key


def test_a_key_with_a_letter_no_key_has_is_refused_by_name(home):
    """In a GitHub token it stopped every community fact, and in a Plex token the page answered with a server error."""
    r = home.c.post("/api/ui/settings", json={"github_token": "ghp_caf\u00e9"})
    assert r.status_code == 400 and "GitHub token" in r.json()["detail"] and "Copy it again" in r.json()["detail"]
    r = home.c.post("/api/ui/plex/connect", json={"url": PLEX, "token": "tok\u00e9n"})
    assert r.status_code == 400 and "Plex token" in r.json()["detail"]
    assert home.c.post("/api/ui/settings", json={"github_token": "\u200bghp_1 "}).json()["github_token_set"]
    assert home.store.settings.github_token == "ghp_1"
    home.c.post("/api/ui/settings", json={"github_token": ""})
    assert home.store.settings.github_token == "ghp_1"  # (left alone)
    assert not home.c.post("/api/ui/settings", json={"github_token": None}).json()["github_token_set"]


# ---- what the pages say ----

def _error(code, **headers):
    q = httpx.Request("GET", PLEX + "/library/sections?X-Plex-Token=abc")
    return httpx.HTTPStatusError("Client error for url 'http://...'", request=q, response=httpx.Response(code, headers=headers, request=q))


ERRORS = [_error(c) for c in (401, 403, 404, 429, 500)] + [
    _error(302, location="/login"), httpx.ReadTimeout("slow"), httpx.ConnectError("[Errno 111] Connection refused"),
    httpx.ConnectError("[Errno -2] Name or service not known"), httpx.ConnectError("[SSL: WRONG_VERSION_NUMBER] wrong version"),
    httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] self-signed"), httpx.RemoteProtocolError("peer closed"),
    httpx.DecodingError("bad gzip"), httpx.TooManyRedirects("20"), ValueError("Expecting value: line 1"),
    PlexBadAnswer("Plex sent something that isn't Plex data. Is the server address right?")]


@pytest.mark.parametrize("e", ERRORS, ids=lambda e: type(e).__name__)
def test_an_error_is_said_in_plain_words(e):
    """The pages showed "Client error '401 Unauthorized' for url '...' For more information check: https://developer..."."""
    for said in (trouble(e), media_trouble("plex", e)):
        assert said and not any(x in said for x in ("Errno", "url '", "http://.", "developer", "Client error", "SSL", "Error("))


def test_the_same_words_on_every_page(home):
    code = {"now": 401}

    def plex(q):
        if q.url.host == "plex.tv":
            return httpx.Response(code["now"])
        return httpx.Response(200, json={"MediaContainer": {"friendlyName": "T", "machineIdentifier": "m"}}) \
            if q.url.path == "/" else httpx.Response(code["now"])
    home.svc.plex_transport = httpx.MockTransport(plex)
    assert home.c.get("/api/ui/plex/libraries").json()["detail"] == "Connect to Plex first"
    assert home.c.post("/api/ui/plex/connect", json={"url": PLEX, "token": "t"}).status_code == 200
    for page, says in (("plex/libraries", "didn't accept Factrack's sign-in"), ("plex/servers", "Sign in with Plex again")):
        r = home.c.get(f"/api/ui/{page}")
        assert r.status_code == 502 and says in r.json()["detail"]
    code["now"] = 500
    for r in (home.c.get("/api/ui/plex/libraries"), home.c.get("/api/ui/plex/servers"), home.c.post("/api/ui/plex/pin")):
        assert r.status_code == 502 and "500" in r.json()["detail"] and "Try again in a minute" in r.json()["detail"]


# ---- Wikidata ----

@pytest.mark.parametrize("body", [
    '{"error": {"code": "maxlag", "info": "Waiting for a database server"}}', '{"search": 5}', "[1]", "<html>", "[" * 100_000])
def test_wikidata_being_busy_isnt_no_such_film(body):
    """It answers "too busy" as an ordinary page. A film was left without its facts for a week over that."""
    with pytest.raises(httpx.HTTPError):
        lookup.search("A Film", 2001, client=httpx.Client(transport=httpx.MockTransport(lambda q: httpx.Response(200, text=body))))


@pytest.mark.parametrize("odd", [None, 5, "x", [1], [[]], {"en": 5}, {"P345": [5, None, {"mainsnak": 5}]}])
def test_an_odd_entry_doesnt_hide_the_others(odd):
    good = {"labels": {"en": {"value": "A Film"}}, "descriptions": {"en": {"value": "2001 film"}},
            "claims": {"P345": [{"mainsnak": {"datavalue": {"value": "tt0000001"}}}]}}

    def wikidata(q):
        if q.url.params["action"] == "wbsearchentities":
            return httpx.Response(200, json={"search": [{"id": odd}, {"id": "Q1"}, {"id": "Q2"}, {"id": "Q3"}, {"id": "Q4"}]})
        return httpx.Response(200, json={"entities": {"Q1": odd, "Q2": dict(good, claims=odd), "Q3": good,
                                                      "Q4": dict(good, labels=odd, descriptions=odd)}})
    got = lookup.search("A Film", 2001, client=httpx.Client(transport=httpx.MockTransport(wikidata)))
    assert {"imdb": "tt0000001"} in [x["ids"] for x in got]


# ---- what's playing ----

@pytest.mark.parametrize("odd", ODD)
def test_sessions_with_odd_names(odd):
    said = plex_sessions({"Metadata": [odd, {"type": "episode", "ratingKey": "1", "title": odd, "grandparentTitle": odd,
                                             "sessionKey": "1", "viewOffset": 5, "User": {"id": 1, "title": odd},
                                             "Player": {"state": "playing", "title": odd, "product": odd}}]})
    said += server_sessions([odd, {"Id": "s", "UserId": "u", "UserName": odd, "DeviceName": odd, "Client": odd, "NowPlayingItem": {
        "Type": "Movie", "Id": "f", "Name": odd}, "PlayState": {"PositionTicks": 50_000}}], "u")
    assert len(said) == 2 and all(isinstance(s[k], str) for s in said for k in ("id", "title", "item"))
    assert all(isinstance(s[a][b], str) for s in said for a, b in (("user", "name"), ("player", "name"), ("player", "product")))
    assert plex_sessions({"Metadata": odd}) == [] and server_sessions(odd, "u") == []


# ---- a fact collection that is gone, or that GitHub won't show ----

class GitHub:
    """GitHub in front of the test repository: every file is "404" to a token it doesn't know, public ones too."""

    def __init__(self, home, private=False):
        self.home, self.private = home, private
        self.asked = []
        home.svc.http_transport = httpx.MockTransport(self.handler)

    def handler(self, q):
        token = q.headers.get("authorization")
        self.asked.append((q.url.host, token))
        good = token == "token good"
        if q.url.host == "api.github.com":
            if token and not good:
                return httpx.Response(401, json={"message": "Bad credentials"})
            if q.url.path == "/rate_limit":
                return httpx.Response(200, json={})
        if token and not good or self.private and not good:
            return httpx.Response(404, text="404: Not Found")
        return self.home.repo.handler(q)


def _nights(home, n=2):
    """Days pass: nothing read before is still kept."""
    for _ in range(n):
        for kept in (home.svc._heads, home.svc._community, home.svc._index, home.svc._bundles, home.svc._repo_down_until,
                     home.svc._odd):
            kept.clear()
        home.day()


@pytest.mark.parametrize("private", [False, True])
def test_a_github_token_that_ran_out_takes_no_facts_away(home, private):
    """GitHub's tokens run out by themselves, often after a month. The night after, every community fact was removed
    from the library, and the pages said nobody had added these titles yet."""
    GitHub(home, private)
    home.set(github_token="good")
    _nights(home)
    assert home.srt() == ALL
    home.set(github_token="ranout")
    _nights(home)
    assert home.srt() == ALL and home.state(1)["status"] == "ready"
    home.restart()  # (known over a restart too)
    GitHub(home, private)
    _nights(home)
    assert home.srt() == ALL and home.state(1)["status"] == "ready"
    said = home.c.post("/api/ui/community/test")
    assert "GitHub no longer accepts the GitHub token" in said.text and said.status_code == (502 if private else 200)
    checks = {c["name"]: c["status"] for c in home.c.post("/api/ui/doctor").json()["checks"]}
    assert checks["GitHub token"] == "warn"
    home.repo.bundles["movies/tt0000001"]["notes"][0]["text"] = "A corrected fact."
    if private:  # a new one: everything is read again
        home.set(github_token="good")
    _nights(home, 1)
    assert "A corrected fact." in home.film(1).with_name("Film 1.zxx.srt").read_text()
    if private:
        assert "GitHub token" not in {c["name"] for c in home.c.post("/api/ui/doctor").json()["checks"]}


@pytest.mark.parametrize("now", [
    lambda q: httpx.Response(404), lambda q: httpx.Response(200, text="<html>Sign in to go on</html>"),
    lambda q: httpx.Response(200, json={"format": "factrack-bundle/9.0"})])
def test_a_collection_that_is_gone_leaves_its_facts(home, now):
    """Renamed, made private, or a sign-in page in front of it: that isn't "no facts for this title"."""
    home.svc.http_transport = httpx.MockTransport(now)
    _nights(home)
    home.restart()
    home.svc.http_transport = httpx.MockTransport(now)
    _nights(home)
    assert home.srt() == ALL and home.state(1)["status"] == "ready"
    home.svc.http_transport = httpx.MockTransport(home.repo.handler)
    del home.repo.bundles["movies/tt0000001"]  # back, and really without this title
    _nights(home)
    assert home.srt() == ["Film 2.mis.srt", "Film 2.zxx.srt"]


def test_a_big_library_stops_asking_a_collection_that_is_gone(home):
    asked = []

    def nothing(q):
        asked.append(q.url.path)
        return httpx.Response(404)
    home.svc.http_transport = httpx.MockTransport(nothing)
    _nights(home, 1)
    asked.clear()
    assert not any(home.svc.community_answered(f"movies/tt{i:07}") for i in range(100, 400))
    assert len(asked) < 40


def test_a_collection_published_nearly_empty_takes_no_facts_away(home):
    """One mistake in publishing would have emptied every library that reads it, by the next morning."""
    films = {f"movies/tt{i:07}": home.repo.bundles["movies/tt0000001"] for i in range(100, 150)}
    home.repo.bundles.update(films)
    _nights(home, 1)
    full, home.repo.bundles = home.repo.bundles, {}
    _nights(home)
    home.restart()
    _nights(home)
    assert home.srt() == ALL
    home.repo.bundles = {k: b for k, b in full.items() if k != "movies/tt0000001"}  # (put right, less one title)
    _nights(home)
    assert home.srt() == ["Film 2.mis.srt", "Film 2.zxx.srt"]


def test_one_damaged_file_costs_that_title_nothing(home):
    real = home.repo.handler
    home.svc.http_transport = httpx.MockTransport(
        lambda q: httpx.Response(200, text='{"format": "factrack-bun') if q.url.path.endswith("tt0000001/bundle.json") else real(q))
    home.repo.bundles["movies/tt0000002"]["notes"][0]["text"] = "A corrected fact."
    _nights(home)
    assert home.srt() == ALL and "A corrected fact." in home.film(2).with_name("Film 2.zxx.srt").read_text()


def test_an_empty_collection_doesnt_hold_up_the_others(home):
    """Someone's own new repository with nothing published yet."""
    real = home.repo.handler
    home.svc.http_transport = httpx.MockTransport(lambda q: httpx.Response(404) if "/me/" in q.url.path else real(q))
    home.store.update_settings(community_extra=[{"repo": "me/mine", "url": "https://raw.githubusercontent.com/me/mine/dist"}])
    del home.repo.bundles["movies/tt0000001"]
    _nights(home)
    assert home.state(1)["status"] == "missing" and home.srt() == ["Film 2.mis.srt", "Film 2.zxx.srt"]
    assert "nothing published there yet" in home.c.post("/api/ui/community/test").text


# ---- one file, two episodes, named as the wrong ones ----

@pytest.mark.parametrize("picked, now", [(6, [5, 6]), (2, [1, 2]), (1, [0, 1]), (0, [0, 1])])
def test_the_second_episode_in_a_file_can_be_matched_to_any_number(home, picked, now):
    """S02E05-E06 named S01E01-E02: the pick was kept, but the page answered with a server error and stayed on a title
    that wasn't there any more."""
    folder = home.media / "A Show {tvdb-1}"
    folder.mkdir()
    (folder / "A Show - S01E01-E02.mkv").write_bytes(b"video")
    home.svc.scan()
    second = next(k for k, i in home.svc.items.items() if i.kind == "episode" and i.episode == 2)
    r = home.c.post(f"/api/ui/items/{second}/match", json={"imdb": "tt0000009", "season": 2, "episode": picked})
    assert r.status_code == 200 and r.json()["track_key"] == f"tv/tt0000009/s02e{picked:02}"
    assert home.c.get(f"/title/{r.json()['rating_key']}").status_code == 200
    assert sorted(i.episode for i in home.svc.items.values() if i.kind == "episode") == now
    home.svc.scan()  # (and it stays)
    assert home.svc.items[r.json()["rating_key"]].track_key == f"tv/tt0000009/s02e{picked:02}"


# ---- digits that aren't numbers ----

def test_a_raised_two_is_not_a_number(home):
    """'²'.isdigit() is true and int('²') fails: a cookie or an id with one ended in a server error."""
    key = next(iter(home.svc.items))
    assert home.c.post(f"/api/ui/items/{key}/match", json={"ids": {"tmdb": "²"}}).status_code == 400
    assert home.c.post(f"/api/ui/items/{key}/match", json={"ids": {"tvdb": "9" * 5000}}).status_code == 400
    assert home.c.post("/api/ui/password", json={"new": "correct horse"}).status_code == 200
    for cookie in ("²", "9" * 5000):
        r = home.c.get("/", headers={"cookie": f"factrack_session={cookie}.abc".encode("latin-1")}, follow_redirects=False)
        assert r.status_code < 500
