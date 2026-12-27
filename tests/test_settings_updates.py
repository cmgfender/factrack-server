"""Release checks for the updates shown in Settings and the icons browsers request."""
import html
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from factrack.config import Store
from factrack.service import Service
from factrack.web.app import create_app
from factrack.web.updates import HIGHLIGHTS


@pytest.mark.parametrize("key", ["ai_daily_limit", "ai_monthly_limit"])
def test_invalid_limits_cannot_turn_off_or_reduce_a_saved_limit(tmp_path, key):
    store = Store(tmp_path)
    store.update_settings(setup_complete=True, community_enabled=False, ai_daily_limit=9, ai_monthly_limit=40)
    with TestClient(create_app(store, Service(store), background=False)) as client:
        before = store.settings.public()
        for value in ("", " ", None, False, True, [], {}, -1, -0.2, 0.9, 2.5, "2.5", "oops"):
            result = client.post("/api/ui/settings", json={key: value, "ai_when": "ask"})
            assert result.status_code == 400, repr(value)
            assert store.settings.public() == before
        for value in (7, "12", 3.0, "0", 0):
            result = client.post("/api/ui/settings", json={key: value})
            assert result.status_code == 200 and result.json()[key] == int(value)
            assert Store(tmp_path).settings.public()[key] == int(value)


def test_every_release_has_current_settings_highlights():
    project = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text()
    version = re.search(r'^version = "([^"]+)"', project, re.MULTILINE)[1]
    assert HIGHLIGHTS[0][0] == version, "Add this release to factrack/web/updates.py before publishing"
    if os.getenv("GITHUB_REF_TYPE") == "tag":
        assert os.environ["GITHUB_REF_NAME"] == "v" + version, "The release tag must match the package and Settings"
    releases = [v for v, _ in HIGHLIGHTS]
    assert len(releases) == len(set(releases))
    assert len({entries for _, entries in HIGHLIGHTS}) == len(releases)
    for _, entries in HIGHLIGHTS:
        assert entries
        for title, text, path in entries:
            assert title.strip() and text.strip()
            assert path is None or (path.startswith("/") and not path.startswith("//"))


@pytest.mark.parametrize("base,request_base", [("", ""), ("/watch", ""), ("/watch", "/watch")])
def test_settings_highlights_and_icon_requests(tmp_path, monkeypatch, base, request_base):
    monkeypatch.setenv("FACTRACK_BASE_PATH", base)
    store = Store(tmp_path)
    store.update_settings(setup_complete=True, community_enabled=False)
    service = Service(store)
    with TestClient(create_app(store, service, background=False), client=("192.168.1.20", 1000)) as c:
        response = c.get(request_base + "/settings")
        assert response.status_code == 200
        card = response.text.split('id="whatsnew"', 1)[1].split("</section>", 1)[0]
        assert f"What’s new in {HIGHLIGHTS[0][0]}" in card
        assert 'id="wn-hide"' in card and "New titles within minutes" not in card
        assert 'localStorage.setItem("factrack-wn", "0.4.0")' not in response.text
        for version, entries in HIGHLIGHTS:
            assert f'data-release="{version}"' in card
            for title, text, path in entries:
                assert title in html.unescape(card) and text in html.unescape(card)
                if path:
                    assert f'href="{base}{path}"' in card
        assert service.queue.empty()
        store.update_settings(ui_password_hash="password-set")
        assert c.get(request_base + "/settings", follow_redirects=False).status_code == 303
        for path, filename in [("/favicon.ico", "favicon.png"), ("/apple-touch-icon.png", "icon.png"),
                               ("/apple-touch-icon-precomposed.png", "icon.png")]:
            r = c.get(request_base + path, follow_redirects=False)
            assert r.status_code == 200 and r.headers["content-type"] == "image/png"
            assert r.content == c.get(request_base + "/static/" + filename).content
            assert r.headers["cache-control"] == "public, max-age=3600"
            assert c.get(request_base + path, headers={"If-None-Match": r.headers["etag"]}).status_code == 304
            assert not c.head(request_base + path).content
        assert c.get(request_base + "/favicon.ico/other", follow_redirects=False).status_code == 303


def test_an_update_with_the_same_version_number_loads_the_new_scripts(tmp_path, monkeypatch):
    """Images of the main branch all carry one version number: the page must still ask for the new files."""
    import re
    import shutil
    from factrack.config import Store
    from factrack.web import app as appmod
    here = tmp_path / "web"
    shutil.copytree(appmod.HERE, here, ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.setattr(appmod, "HERE", here)

    def links():
        page = TestClient(appmod.create_app(Store(tmp_path / "config"), background=False)).get("/setup").text
        return re.findall(r'/static/(?:app\.css|app\.js|media\.js)\?v=(\w+)', page)
    first = links()
    assert len(first) == 3 and len(set(first)) == 1 and links() == first
    (here / "static" / "app.js").write_text("// new", encoding="utf-8")
    assert set(links()).isdisjoint(first)
