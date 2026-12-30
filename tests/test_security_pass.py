"""The 0.8.0 security pass: each of these worked against 0.7.0."""

import logging
import re
import time
from types import SimpleNamespace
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
    # Patching the shared time module turns every server's background waits
    # into busy loops. Only shorten the web fixture's one-second delay.
    clock = SimpleNamespace(time=time.time, monotonic=time.monotonic, strftime=time.strftime,
                            sleep=lambda seconds: None if seconds == 1 else time.sleep(seconds))
    monkeypatch.setattr(webapp, "time", clock)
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


# ---- the log ----

def test_the_log_hides_keys_and_passwords_it_was_never_told_about(made):
    _, store, _ = made
    log = logging.getLogger("factrack")
    log.warning("x http://plex:32400/?X-Plex-Token=neversaved1 and https://tokenonly1@h.example/x")
    try:
        raise ValueError("for url 'https://p.example/a?api_key=neversaved2'")
    except ValueError:
        log.exception("failed")
    text = (store.root / "logs" / "factrack.log").read_text()
    assert "[hidden]" in text and not re.search("neversaved1|tokenonly1|neversaved2", text)


def test_a_name_cannot_write_its_own_log_line_or_color_a_terminal(made):
    _, store, _ = made
    logging.getLogger("factrack").info("Plex webhook: %s", "Heat\r\n2026-01-01 00:00:00 ERROR factrack: forged \x1b[31m")
    lines = (store.root / "logs" / "factrack.log").read_text().splitlines()
    assert not any(line.startswith("2026-01-01") for line in lines)
    assert "\x1b" not in "".join(lines) and "forged \\x1b[31m" in lines[-1]


# ---- guessing the password ----

def test_guesses_sent_all_at_once_meet_the_limit(made, monkeypatch):
    app, _, _ = made
    client(app).post("/api/ui/password", json={"new": "correct horse"})
    checked = []
    real = auth.check_password
    monkeypatch.setattr(auth, "check_password", lambda *a: checked.append(1) or real(*a))
    with ThreadPoolExecutor(30) as pool:
        codes = list(pool.map(lambda i: client(app).post("/api/ui/login", json={"password": f"no {i}"}).status_code, range(30)))
    assert len(checked) == 10 and codes.count(401) == 10 and codes.count(429) == 20


def test_an_ipv6_connection_is_one_visitor_and_cannot_lock_out_a_device_at_home(made):
    app, _, _ = made
    client(app).post("/api/ui/password", json={"new": "correct horse"})
    codes = [client(app, f"2a00:1450:4001:81b::{i:x}").post("/api/ui/login", json={"password": "x"}).status_code for i in range(1, 12)]
    assert codes == [401] * 10 + [429]
    for n in range(1, 11):  # many connections at once: the limit for all is met
        for _ in range(10):
            client(app, f"2a00:1450:4001:{n:x}::1").post("/api/ui/login", json={"password": "x"})
    assert client(app, "2a00:1450:4001:99::1").post("/api/ui/login", json={"password": "correct horse"}).status_code == 429
    # an address someone only claims to have doesn't count as home
    assert client(app).post("/api/ui/login", json={"password": "correct horse"},
                            headers={"X-Forwarded-For": "10.0.0.9"}).status_code == 429
    assert client(app).post("/api/ui/login", json={"password": "correct horse"}).status_code == 200


def test_a_borrowed_browser_cannot_guess_the_password_from_settings(made):
    app, _, _ = made
    c = client(app)
    c.post("/api/ui/password", json={"new": "correct horse"})
    codes = [c.post("/api/ui/backup", json={"sign_ins": True, "password": f"no {i}"}).status_code for i in range(5)]
    codes += [c.post("/api/ui/password", json={"new": "", "current": f"no {i}"}).status_code for i in range(6)]
    assert codes == [403] * 10 + [429]


# ---- DNS rebinding ----

PRIVATE_CALLS = ["/api/v1/media/files", "/api/v1/media/files/x/stream", "/api/v1/media/files/x/subtitles",
                 "/api/v1/match?name=Heat+(1995).mkv"]


@pytest.mark.parametrize("path", PRIVATE_CALLS)
def test_a_domain_pointed_at_this_server_cannot_read_what_you_own(made, monkeypatch, path):
    app, store, _ = made
    assert client(app, host="evil.example:8642").get(path).status_code == 403
    assert client(app).get(path).status_code != 403
    monkeypatch.setenv("FACTRACK_ALLOWED_HOSTS", "media.example.com")
    assert client(app, host="media.example.com").get(path).status_code != 403
    store.update_settings(ui_password_hash=auth.hash_password("correct horse"))
    assert client(app, host="evil.example:8642").get(path).status_code == 403
    monkeypatch.delenv("FACTRACK_ALLOWED_HOSTS")  # an app behind your own domain goes on working with a password set
    assert client(app, host="media.example.com").get(path).status_code != 403


@pytest.mark.parametrize("host, ok", [
    ("192.168.1.5:8642", True), ("tower", True), ("Tower.local:8642", True), ("[fd00::5]:8642", True), ("fd00::5", True),
    ("my_nas:8642", True), ("tower.", True), ("[::1].evil.example", False), ("tower/x?", False), ("a@tower", False),
    ("evil.example", False), ("", False), ("tower:80:80", False)])
def test_only_a_whole_home_address_is_one(host, ok):
    assert auth.host_is_local(host) is ok


# ---- what a browser may do with a page ----

def test_pages_run_only_their_own_scripts_and_cannot_be_framed(made):
    app, _, _ = made
    seen = set()
    for path in ("/", "/setup", "/settings", "/now", "/watch", "/login", "/api/docs", "/title/nope", "/nope"):
        r = client(app).get(path, headers={"accept": "text/html"})
        policy = r.headers["content-security-policy"]
        nonce = re.search(r"script-src 'self' 'nonce-([\w-]+)'", policy)[1]
        assert "frame-ancestors 'self'" in policy and r.headers["x-frame-options"] == "SAMEORIGIN"
        tags = re.findall(r"<script[^>]*>", r.text)
        assert all(f'nonce="{nonce}"' in t for t in tags), path
        assert not re.search(r"<[a-z][^>]*\son[a-z]+=", r.text), path
        seen.add(nonce)
    assert len(seen) == 9
    api = client(app).get("/api/v1/status").headers
    assert api["x-content-type-options"] == "nosniff" and api["referrer-policy"] == "same-origin"


def test_a_dashboard_can_be_allowed_to_show_the_pages(tmp_path, monkeypatch):
    monkeypatch.setenv("FACTRACK_ALLOWED_FRAMES", "https://dash.example.com/, bad; script-src *, http://192.168.1.9:7575")
    app, _, _ = make(tmp_path, monkeypatch)
    r = client(app).get("/setup")
    assert r.headers["content-security-policy"].endswith(
        "frame-ancestors 'self' https://dash.example.com http://192.168.1.9:7575")
    assert "x-frame-options" not in r.headers


def test_a_dashboards_address_works_as_it_was_copied_and_a_mistake_is_said(monkeypatch, caplog):
    from factrack.web.auth import allowed_frames
    monkeypatch.setenv("FACTRACK_ALLOWED_FRAMES",
                       "http://192.168.1.9:7575/board/1, 192.168.1.9:7575,dash.example.com/, *, https:, my dash, https://a.example/;x *")
    assert allowed_frames() == ["http://192.168.1.9:7575", "192.168.1.9:7575", "dash.example.com", "*", "https://a.example"]
    assert "'https:'" in caplog.text and "'my dash'" in caplog.text and "left out" in caplog.text


def test_two_services_behind_one_gateway_keep_their_own_sign_in(made):
    app, store, _ = made
    store.update_settings(ai_provider="ollama", ai_model="m", ai_base_url="https://one:first@gateway.example/v1",
                          ai_profiles={"openai": {"model": "gpt", "base_url": "https://two:second@gateway.example/v1"}})
    c = client(app)
    hidden = "https://***@gateway.example/v1"
    assert c.post("/api/ui/settings", json={"ai_provider": "ollama", "ai_base_url": hidden}).status_code == 200
    assert store.settings.ai_base_url == "https://one:first@gateway.example/v1"
    assert c.post("/api/ui/settings", json={"ai_provider": "openai", "ai_model": "gpt", "ai_base_url": hidden}).status_code == 200
    assert store.settings.ai_base_url == "https://two:second@gateway.example/v1"
    assert c.post("/api/ui/settings", json={"ai_provider": ["x"]}).status_code == 400
