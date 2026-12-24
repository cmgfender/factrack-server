"""Server addresses as people type and paste them."""

import httpx
import pytest
from fastapi.testclient import TestClient

from factrack.addresses import tidy, usable
from factrack.config import Store
from factrack.service import Service
from factrack.web.app import create_app

TYPOS = ("http://tower..local:8096", "http://192.168.1.10:abc", "http://x:99999", "http://[::1", "http://a b",
         "http://\u2603.home", "http://" + "a" * 70 + ".com", "http://", "ftp://tower")


@pytest.mark.parametrize("typed, meant", [
    ("192.168.1.10:8096", "http://192.168.1.10:8096"), ("tower", "http://tower"), (" Http://Tower:8096/ ", "http://Tower:8096"),
    ("http://tower:8096/web/#/home", "http://tower:8096"), ("http://tower:32400/web/index.html#!/", "http://tower:32400"),
    ("https://example.com/jellyfin/web/index.html?x=1#!/home", "https://example.com/jellyfin"),
    ("http://web:8096", "http://web:8096"), ("https://example.com/website", "https://example.com/website"),
    ("ftp://tower", "ftp://tower"), ("", ""), (None, "")])
def test_what_people_paste(typed, meant):
    assert tidy(typed) == meant


def test_typos_are_told_apart():
    assert not [u for u in TYPOS if usable(u)]
    good = ("http://192.168.1.10:8096", "http://[fd00::1]:8096", "http://my_nas.local", "http://m\u00fcnchen.home", "https://a.b/c")
    assert [u for u in good if usable(u)] == list(good)


@pytest.fixture
def web(tmp_path):
    asked = []

    def media(request):
        asked.append(str(request.url))
        if request.url.host == "old":
            return httpx.Response(301, headers={"location": "https://new.example.com" + request.url.path})
        if request.url.host == "gate":
            return httpx.Response(302, headers={"location": "https://login.example.com/?to=x"})
        if request.url.host in ("localhost", "gone"):
            raise httpx.ConnectError("refused")
        if request.url.path == "/QuickConnect/Enabled":
            return httpx.Response(200, json=False)
        return httpx.Response(200, json={"ServerName": "Tower", "Version": "12.4", "Id": "a", "ProductName": "Jellyfin Server",
                                         "AccessToken": "t", "User": {"Id": "u", "Name": "me"}})
    store = Store(tmp_path / "config")
    service = Service(store, media_transport=httpx.MockTransport(media), plex_transport=httpx.MockTransport(media))
    client = TestClient(create_app(store, service, background=False))
    client.asked = asked
    return store, client


def test_the_address_bar_works_as_an_address(web):
    store, client = web
    typed = {"url": "tower:8096/web/#/home"}
    assert client.post("/api/ui/jellyfin/check", json=typed).json()["name"] == "Tower"
    assert client.post("/api/ui/jellyfin/signin", json={**typed, "username": "me", "password": "x"}).status_code == 200
    assert store.settings.jellyfin_url == "http://tower:8096"


@pytest.mark.parametrize("url, says", [
    ("http://old:8096", "https://new.example.com. Use that one"), ("http://gate:8096", "Check the address and port"),
    ("localhost:8096", "Factrack's own container"), ("http://gone:8096", "Check the address and port")])
def test_why_an_address_did_not_answer(web, url, says):
    r = web[1].post("/api/ui/jellyfin/check", json={"url": url})
    assert r.status_code in (400, 502) and says in r.json()["detail"], r.text


@pytest.mark.parametrize("path, body", [
    ("jellyfin/check", lambda u: {"url": u}), ("emby/signin", lambda u: {"url": u, "username": "a", "password": "b"}),
    ("jellyfin/quickconnect", lambda u: {"url": u}), ("plex/connect", lambda u: {"url": u, "token": "t"}),
    ("notify", lambda u: {"url": u})])
def test_a_typo_gets_an_answer_not_a_fault(web, path, body):
    store, client = web
    for url in TYPOS:
        r = client.post(f"/api/ui/{path}", json=body(url))
        assert r.status_code in (400, 502) and r.json()["detail"], (url, r.text)
    assert client.asked == [] and not store.settings.sources()


def test_a_typo_is_never_saved(web):
    store, client = web
    was = store.settings.community_url
    for url in TYPOS:
        for body in ({"community_url": url}, {"community_extra": [{"name": "x", "url": url}]}, {"ai_base_url": url}):
            assert client.post("/api/ui/settings", json=body).status_code == 400, (url, body)
    assert store.settings.community_url == was
