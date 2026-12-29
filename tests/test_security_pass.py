"""The 0.7.1 security pass: each of these worked against 0.7.0."""

import logging
import re
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from factrack.addresses import masked, unmasked
from factrack.config import Store
from factrack.service import Service
from factrack.web import app as webapp
from factrack.web import auth
from factrack.web.app import create_app


def make(tmp_path, monkeypatch):
    monkeypatch.setattr(webapp.time, "sleep", lambda s: None)
    store = Store(tmp_path / "config")
    media = tmp_path / "media" / "Heat (1995) {imdb-tt0113277}"
    media.mkdir(parents=True)
    (media / "Heat (1995).mkv").write_bytes(b"x" * 100)
    store.update_settings(media_roots=[str(tmp_path / "media")], media_folders=[str(tmp_path / "media")],
                          setup_complete=True)
    service = Service(store)
    return create_app(store, service, background=False), store, service


@pytest.fixture
def made(tmp_path, monkeypatch):
    return make(tmp_path, monkeypatch)


def client(app, peer="192.168.1.20", host="192.168.1.5:8642"):
    return TestClient(app, base_url=f"http://{host}", client=(peer, 4000), raise_server_exceptions=False)


# ---- passwords inside addresses ----

PRIVATE = "https://me:s3cretpw@notes.example.org/dist"


def test_a_collections_password_is_never_in_the_public_api(made):
    app, store, service = made
    store.update_settings(community_url=PRIVATE, community_repo="", community_extra=[{"url": PRIVATE + "2"}])
    key = "movies/tt0113277"
    service.index_paths = lambda url: {key}
    service._index_quality = {url: {key: {"en": "gold"}} for _, url in service.community_sources()}
    service._small_json = lambda *a: None
    r = client(app).get(f"/api/v1/tracks/{key}/quality")
    assert r.json()["repositories"][0]["url"] == "https://notes.example.org/dist"
    for path in (f"/api/v1/tracks/{key}/quality", "/.well-known/factrack", "/api/ui/settings", "/settings", "/setup"):
        assert "s3cretpw" not in client(app).get(path).text, path


def test_a_hidden_password_comes_back_with_its_own_address_only(made):
    app, store, _ = made
    c = client(app)
    assert c.post("/api/ui/settings", json={"community_extra": [{"url": PRIVATE}]}).status_code == 200
    extra = c.get("/api/ui/settings").json()["community_extra"]
    assert extra[0]["url"] == "https://***@notes.example.org/dist" and "me" not in extra[0]["name"]
    extra[0]["enabled"] = False
    assert c.post("/api/ui/settings", json={"community_extra": extra}).status_code == 200
    assert store.settings.community_extra[0]["url"] == PRIVATE and store.settings.community_extra[0]["enabled"] is False
    # "Make default" moves an address from one setting to another
    assert c.post("/api/ui/settings", json={"community_url": extra[0]["url"]}).status_code == 200
    assert store.settings.community_url == PRIVATE
    # sent on to another server it would be a password given away
    r = c.post("/api/ui/settings", json={"community_url": "https://***@evil.example/dist"})
    assert r.status_code == 400 and "again" in r.json()["detail"]
    assert store.settings.community_url == PRIVATE


def test_the_ai_address_keeps_its_password_when_the_provider_changes_and_back(made):
    app, store, _ = made
    c, url = client(app), "https://bob:proxypw1@ai.example.org/v1"
    c.post("/api/ui/settings", json={"ai_provider": "openai", "ai_base_url": url, "ai_api_key": "sk-abcdefgh"})
    c.post("/api/ui/settings", json={"ai_provider": "none"})
    got = c.get("/api/ui/settings").json()
    assert "proxypw1" not in str(got)
    c.post("/api/ui/settings", json={"ai_provider": "openai", "ai_base_url": got["ai_profiles"]["openai"]["base_url"]})
    assert store.settings.ai_base_url == url and store.settings.ai_api_key == "sk-abcdefgh"
    assert "proxypw1" not in (store.root / "logs" / "factrack.log").read_text()


@pytest.mark.parametrize("url", ["https://a.example/x", "", None, "https://a.example/@user"])
def test_an_address_without_a_password_is_shown_as_it_is(url):
    assert masked(url) == url and unmasked(url, []) == url
