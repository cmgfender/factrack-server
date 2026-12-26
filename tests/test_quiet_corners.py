"""Parts of the server that no test had ever run: other people's services answering with something odd, or not at all."""

import httpx
import pytest

from factrack import lookup
from factrack.sources import NoAnswer
from test_leftovers import Home


@pytest.fixture
def home(tmp_path):
    return Home(tmp_path)


def _says(answer, code=200):
    return httpx.MockTransport(lambda q: httpx.Response(code, text=answer) if isinstance(answer, str)
                               else httpx.Response(code, json=answer))


# ---- OpenSubtitles, asked by a file's hash ----

def _by_hash(answer):
    return lookup.by_hash("0" * 16, 1, "key", httpx.Client(transport=_says(answer)))


def test_a_file_known_by_its_hash():
    film = {"attributes": {"moviehash_match": True, "feature_details": {
        "feature_type": "Movie", "imdb_id": 1201607, "title": "A Film", "year": 2011}}}
    show = {"attributes": {"moviehash_match": True, "feature_details": {
        "feature_type": "Episode", "parent_imdb_id": 96697, "parent_title": "A Show", "season_number": 5, "episode_number": 2}}}
    near = {"attributes": dict(film["attributes"], moviehash_match=False)}
    assert _by_hash({"data": [near, film]}) == {"kind": "movie", "ids": {"imdb": "tt1201607"}, "title": "A Film", "year": 2011}
    assert _by_hash({"data": [show]}) == {"kind": "episode", "ids": {"imdb": "tt0096697"}, "title": "A Show", "year": None,
                                          "season": 5, "episode": 2}
    assert _by_hash({"data": [near]}) is None


@pytest.mark.parametrize("data", ["abc", {"a": 1}, ["x", None, {"attributes": "y"}], [
    {"attributes": {"moviehash_match": True, "feature_details": [1]}}], None])
def test_an_odd_answer_about_a_hash_is_no_answer(data):
    """It ended the whole look-up, so the file's name was never tried."""
    assert _by_hash({"data": data}) is None


# ---- a fact collection's address that isn't one ----

@pytest.mark.parametrize("index", [[1], {"titles": None}, {"titles": 5}, "<html>"])
def test_an_address_that_is_no_fact_collection_is_named(home, index):
    """Test connection and Check setup both ended in a server error, with nothing about what to change."""
    home.svc.http_transport = _says(index)
    r = home.c.post("/api/ui/community/test")
    assert r.status_code == 502 and "couldn't read https://" in r.json()["detail"]
    r = home.c.post("/api/ui/doctor")
    assert r.status_code == 200 and "Couldn't read https://" in r.text


# ---- Wikipedia, which the AI writes from ----

class _AI:
    model = "m"

    def complete(self, system, user, **_):
        raise AssertionError("asked the AI with nothing to read")


def _no_wikipedia(home, answer):
    real = home.repo.handler
    home.svc.http_transport = httpx.MockTransport(lambda q: answer(q) if "wiki" in q.url.host else real(q))
    home.svc.llm = _AI()
    home.store.update_settings(ai_provider="openai", ai_model="m", ai_api_key="k")


def _down(q):
    raise httpx.ConnectTimeout("no answer")


@pytest.mark.parametrize("answer", [
    _down, lambda q: httpx.Response(429, text="slow down"), lambda q: httpx.Response(200, text="<html>Sign in"),
    lambda q: httpx.Response(200, json=[1]),
    lambda q: httpx.Response(200, json={"error": {"code": "maxlag", "info": "Waiting for a database server"}})])
def test_wikipedia_not_answering_is_said_and_costs_a_title_nothing(home, answer):
    """Find more marked a title whose facts show as an error, with the address it had asked. "Too busy" counted as
    "no Wikipedia article", so a new title was given up on."""
    _no_wikipedia(home, answer)
    home.svc.enqueue(next(k for k, i in home.svc.items.items() if i.title == "Film 1"), "more-manual")
    home.idle()
    said = home.state(1)
    assert said["status"] == "ready" and "Finding more failed: Wikipedia didn't answer" in said["message"]
    assert "Film 1.zxx.srt" in home.srt()

    new = home.media / "Film 3 (2003) {imdb-tt0000003}" / "Film 3.mkv"  # (one the community doesn't have)
    new.parent.mkdir()
    new.write_bytes(b"video")
    new.with_name("Film 3.en.srt").write_bytes(home.film(1).with_name("Film 1.en.srt").read_bytes())
    home.svc.scan()
    home.svc.enqueue(next(k for k, i in home.svc.items.items() if i.title == "Film 3"), "manual")
    home.idle()
    said = home.state(3)
    assert said["status"] == "error" and said["message"].startswith("Wikipedia didn't answer") and "http" not in said["message"]


def test_no_answer_is_a_network_error():
    assert issubclass(NoAnswer, httpx.HTTPError)  # (the command line catches those)


# ---- whose playback a phone follows ----

def test_the_people_offered_are_the_ones_of_the_media_server_in_use(home, monkeypatch):
    """For ten minutes after a switch, the list held the accounts of the server used before."""
    class Server:
        user_id, client = "u", None

        def __init__(self, who):
            self.who = who

        def _get(self, path, **_):
            return [{"Id": f"id-{self.who}", "Name": self.who}] if path == "/Users" else []

    monkeypatch.setattr(home.svc, "media_server", lambda kind: Server({"jellyfin": "Ann", "emby": "Bob"}[kind]))
    for kind, who in (("jellyfin", "Ann"), ("emby", "Bob")):
        home.svc.change_media(kind, server_id="s", **{f"{kind}_url": f"http://192.168.1.10/{kind}", f"{kind}_token": "t",
                                                      f"{kind}_user_id": "u", f"{kind}_name": "T"})
        assert [p["name"] for p in home.c.get("/api/ui/devices").json()["people"]] == [who]


# ---- small pages ----

def test_folders_to_pick_from(home):
    top = home.c.get("/api/ui/folders/browse").json()
    assert [f["path"] for f in top["folders"]] == [str(home.media)] and top["parent"] is None
    inside = home.c.get("/api/ui/folders/browse", params={"path": str(home.media)}).json()
    assert [f["name"][:6] for f in inside["folders"]] == ["Film 1", "Film 2"] and inside["parent"] == ""
    film = home.c.get("/api/ui/folders/browse", params={"path": inside["folders"][0]["path"]}).json()
    assert film["videos"] == 1 and film["parent"] == str(home.media)
    assert home.c.get("/api/ui/folders/browse", params={"path": str(home.media / "gone")}).status_code == 404


def test_the_dialogue_beside_the_facts(home):
    key = next(iter(home.svc.items))
    assert home.c.get(f"/api/ui/items/{key}/subtitles").json() == [
        {"start_ms": 1000, "text": "Hello there."}, {"start_ms": 60_000, "text": "Goodbye."}]
    assert home.c.get("/api/ui/items/nothing/subtitles").json() == []
