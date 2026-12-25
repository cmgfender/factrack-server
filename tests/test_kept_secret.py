"""What must never leave Factrack: keys, tokens and passwords, in the log, a bug report, a backup or an answer."""

import io
import json
import logging
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient

from factrack import backup, logs, lookup
from factrack.addresses import shown, sign_in
from factrack.config import Store
from factrack.service import Service
from factrack.web.app import create_app

PLAIN = "pa/ss w0rd"
ADDRESS = "https://me:pa%2Fss%20w0rd@notes.example.org/facts"


@pytest.fixture
def made(tmp_path):
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, community_enabled=True, plex_token="plex-token-1234",
                          community_extra=[{"name": "Mine", "repo": "", "url": ADDRESS, "enabled": True}])
    service = Service(store, http_transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    return store, service, TestClient(create_app(store, service, background=False), client=("192.168.1.20", 4000))


def _hidden(text):
    return "w0rd" not in text and "plex-token-1234" not in text


def test_the_password_in_an_address():
    assert sign_in(ADDRESS) == sorted([PLAIN, "pa%2Fss%20w0rd"]) and shown(ADDRESS) == "https://notes.example.org/facts"
    for plain in ("https://notes.example.org/a@b:c", "http://tower:32400", "", None):
        assert sign_in(plain) == [] and shown(plain or "") == (plain or "")


def test_a_collections_password_is_not_told_to_whoever_asks(made):
    _, _, c = made
    said = c.get("/.well-known/factrack")
    assert "notes.example.org" in said.text and _hidden(said.text)
    assert _hidden(c.post("/api/ui/community/test").text) and _hidden(c.post("/api/ui/doctor").text)


def test_nor_written_in_the_log_or_a_bug_report(made):
    store, service, c = made
    path = logs.setup(store)
    path.write_text(f"a line from an older version: {ADDRESS} plex-token-1234\n")
    logging.getLogger("factrack").warning("Couldn't read %s", ADDRESS)
    for h in logging.getLogger("factrack").handlers:
        h.flush()
    assert "Couldn't read" in path.read_text() and _hidden(path.read_text().splitlines()[-1])
    with zipfile.ZipFile(io.BytesIO(c.get("/api/ui/diagnostics").content)) as z:
        for name in z.namelist():
            assert _hidden(z.read(name).decode()), name
        assert "older version: https://[hidden]@notes" in z.read("logs/factrack.log").decode()
        assert json.loads(z.read("settings.json"))["community_extra"][0]["name"] == "Mine"


def test_nor_in_a_backup_without_sign_ins_which_still_goes_back_where_it_came_from(made):
    store, _, _ = made
    with zipfile.ZipFile(io.BytesIO(backup.make(store))) as z:
        text = z.read("settings.json").decode()
        assert _hidden(text)
        saved = json.loads(text)
    assert saved["community_extra"][0]["url"] == "https://notes.example.org/facts"
    again = backup.merged_settings(store.settings, saved, False, lambda p: True)
    assert again["community_extra"][0]["url"] == ADDRESS
    other = Store(store.root.parent / "other")
    assert backup.merged_settings(other.settings, saved, False, lambda p: True)["community_extra"][0]["url"] == shown(ADDRESS)
    assert ADDRESS in zipfile.ZipFile(io.BytesIO(backup.make(store, with_secrets=True))).read("settings.json").decode()


def test_settings_noted_for_later_are_only_for_the_server_itself(made):
    store, service, _ = made
    service._display_pending(vars(store.settings).copy() | {"media_profiles": {}})
    assert service._display_file().stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("answer", [httpx.Response(200, text="<html>Sign in to the Wi-Fi</html>"), httpx.Response(200, json=[])])
def test_a_page_instead_of_a_catalogues_answer_counts_as_no_answer(made, answer):
    store, service, c = made
    service.lookup_transport = httpx.MockTransport(lambda r: answer)
    assert c.get("/api/ui/lookup?q=Heat").status_code == 502
    assert c.get("/api/v1/match?title=Heat&year=1995").status_code < 500
    with httpx.Client(transport=service.lookup_transport) as client, pytest.raises(httpx.TransportError):
        lookup.search("Heat", 1995, client=client)
