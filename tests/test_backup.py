"""One file with everything, and putting it back. No network."""

import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from factrack import backup
from factrack.config import Store
from factrack.service import Service
from factrack.web import auth
from factrack.web.app import create_app

NOTE = {"id": "n1", "start_ms": 5000, "duration_ms": 8000, "lang": "en", "text": "Mine.", "category": "production",
        "anchor": {"text": "Hello there, friend.", "cue_start_ms": 5000}, "origin": "human", "reviewed": True,
        "sources": [{"name": "S", "url": "https://example.org/a", "quote": "Mine."}]}
SECRETS = dict(plex_token="PLEXSECRET", ai_api_key="AISECRET", ai_api_keys={"anthropic": "AISECRET"}, github_token="GHSECRET",
               notify_url="https://discord.com/api/webhooks/1/HOOKSECRET")


@pytest.fixture
def server(tmp_path, monkeypatch):
    def make(name, **settings):
        store = Store(tmp_path / name)
        store.update_settings(media_roots=[str(tmp_path / "media")], community_enabled=False, auto_new_media=False, **settings)
        service = Service(store)
        service._ensure_worker = lambda: None
        service.scan = lambda: 0
        return store, service, TestClient(create_app(store, service, background=False))
    (tmp_path / "media" / "films").mkdir(parents=True)
    return make


def full(server, name="old", **more):
    store, service, web = server(name, setup_complete=True, plex_url="http://plex:32400", libraries=["1"], notes_level="light",
                                 ai_provider="anthropic", path_mappings={"/data": str(store_root(server) / "films"), "/x": "/etc"},
                                 **SECRETS, **more)
    store.save_track("movies/tt1", {"title": "Film", "ids": {"imdb": "tt1"}, "official": ["n1"], "notes": [NOTE]})
    store.backup_track("movies/tt1")
    store.save_layer("movies/tt2", {"hidden": ["x"]})
    store.set_state("7", status="ready", notes=1)
    store.set_state("8", status="working", before="ready")
    (store.root / "sidecars").mkdir(exist_ok=True)
    (store.root / "sidecars" / ("a" * 64)).write_text("b" * 64)
    return store, service, web


def store_root(server):
    return Path(server("probe")[0].settings.media_roots[0])


def test_no_secret_in_an_ordinary_backup(server):
    store, _, web = full(server)
    store.update_settings(ui_password_hash="", webhook_key="WEBHOOKSECRET")
    data = web.post("/api/ui/backup", json={}).content
    z = zipfile.ZipFile(io.BytesIO(data))
    everything = b"".join(z.read(n) for n in z.namelist())
    assert b"SECRET" not in everything and b"session_secret" not in everything
    assert "devices.json" not in z.namelist()
    assert web.post("/api/ui/backup", json={"sign_ins": True}).status_code == 400  # no password: anyone could take them


def test_move_to_a_new_server(server):
    old, _, web = full(server)
    old.update_settings(ui_password_hash=auth.hash_password("correct horse"))
    web.post("/api/ui/login", json={"password": "correct horse"})
    assert web.post("/api/ui/backup", json={"sign_ins": True, "password": "no"}).status_code == 403
    data = web.post("/api/ui/backup", json={"sign_ins": True, "password": "correct horse"}).content
    new, service, web2 = server("new")
    key = new.settings.session_secret
    r = web2.post("/api/ui/restore-backup", content=data)
    assert r.status_code == 200, r.text
    assert r.json()["connected"] and r.json()["setup_complete"]
    s = new.settings
    assert (s.plex_token, s.ai_api_key, s.notes_level) == ("PLEXSECRET", "AISECRET", "light")
    assert s.ui_password_hash == "" and s.session_secret == key  # the new server's own password stays as it was
    assert list(s.path_mappings) == ["/data"]  # only folders mounted into this container
    assert new.load_track("movies/tt1")["notes"][0]["text"] == "Mine." and len(new.backups("movies/tt1")) == 1
    assert new.load_layer("movies/tt2") == {"hidden": ["x"]}
    assert new.get_state("7")["status"] == "ready" and new.get_state("8")["status"] == "ready"
    assert (new.root / "sidecars" / ("a" * 64)).read_text() == "b" * 64
    assert Store(new.root).settings.plex_token == "PLEXSECRET"  # and after a restart
    assert (new.root / "before-restore.zip").stat().st_mode & 0o777 == 0o600


def test_a_backup_without_keys_never_moves_a_saved_token(server):
    store, _, web = full(server)
    data = web.post("/api/ui/backup", json={}).content
    store.update_settings(notes_level="heavy")
    store.save_track("movies/tt5", {"title": "Later", "notes": [NOTE]})
    assert web.post("/api/ui/restore-backup", content=data).status_code == 200
    s = store.settings
    assert (s.plex_url, s.plex_token, s.notes_level, s.notify_url) == ("http://plex:32400", "PLEXSECRET", "light", SECRETS["notify_url"])
    assert store.load_track("movies/tt5") is None  # as it was then

    def edited(**changes):
        z, out = zipfile.ZipFile(io.BytesIO(data)), io.BytesIO()
        with zipfile.ZipFile(out, "w") as w:
            for n in z.namelist():
                w.writestr(n, json.dumps({**json.loads(z.read(n)), **changes}) if n == "settings.json" else z.read(n))
        return out.getvalue()
    evil = edited(plex_url="http://evil.example", ai_base_url="http://evil.example", ai_provider="openai", media_roots=["/"],
                  media_folders=["/etc"], ui_password_hash="x")
    assert web.post("/api/ui/restore-backup", content=evil).status_code == 200
    s = store.settings
    assert s.plex_url == "http://plex:32400" and "evil" not in json.dumps(vars(s))
    assert s.media_roots != ["/"] and s.media_folders == [] and s.ui_password_hash == ""
    assert web.post("/api/ui/restore-backup", content=edited(sub_lang="../x")).status_code == 400
    odd = edited(community_extra=[{"name": "A", "url": ["https://example.org"]}, {"url": {}}, 5])
    assert web.post("/api/ui/restore-backup", content=odd).status_code == 200  # (it answered with a bare error)
    assert web.get("/settings").status_code == 200 and web.get("/api/ui/settings").status_code == 200


@pytest.mark.parametrize("bad", ["text", "name", "json", "format", "bomb", "many", "track", "surrogate"])
def test_a_bad_file_changes_nothing(server, bad, monkeypatch):
    store, _, web = full(server)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("factrack-backup.json", json.dumps({"format": backup.FORMAT if bad != "format" else "factrack-backup/9"}))
        z.writestr("settings.json", {"json": "{", "surrogate": '{"sub_prefix": "\\ud800"}'}.get(bad, "{}"))
        if bad == "name":
            z.writestr("tracks/../../evil.json", "{}")
        if bad == "track":
            z.writestr("tracks/movies/tt1.json", "[]")
        if bad == "bomb":
            monkeypatch.setattr(backup, "MAX_OPEN_BYTES", 1000)
            z.writestr("state.json", "{" + " " * 5000 + "}")
        if bad == "many":
            monkeypatch.setattr(backup, "MAX_FILES", 2)
            z.writestr("state.json", "{}")
    r = web.post("/api/ui/restore-backup", content=b"hello" if bad == "text" else out.getvalue())
    assert r.status_code == 400 and r.json()["detail"]
    assert store.settings.notes_level == "light" and store.load_track("movies/tt1")
    assert not (store.root / "before-restore.zip").exists()


def test_not_while_titles_are_being_made(server):
    store, service, web = full(server)
    data = web.post("/api/ui/backup", json={}).content
    service.queue.put("7")
    assert web.post("/api/ui/restore-backup", content=data).status_code == 409


def test_files_written_since_the_backup_are_still_ours(server):
    store, _, web = full(server)
    data = web.post("/api/ui/backup", json={}).content
    store.update_settings(sub_names_used=True, sub_codes_past=["qaa"], notify_url="https://ntfy.sh/mine", notify_kind="ntfy")
    assert web.post("/api/ui/restore-backup", content=data).status_code == 200
    s = store.settings
    assert s.sub_names_used and "qaa" in s.sub_codes_past
    store.update_settings(sub_lang="art")
    store.update_settings(sub_combined_lang="und")
    assert web.post("/api/ui/restore-backup", content=data).status_code == 200
    s = store.settings  # (a file still under a code chosen after the backup stayed beside its video for good)
    assert (s.sub_lang, s.sub_combined_lang) == ("zxx", "mis") and {"qaa", "art", "und"} <= set(s.sub_codes_past)
    assert (s.notify_url, s.notify_kind) == ("https://ntfy.sh/mine", "ntfy")  # the two belong together


def test_damaged_facts_in_a_backup_are_left_out(server):
    """One title's broken file made every app that asked for it fail, for good."""
    store, _, web = full(server)
    good = json.dumps(store.load_track("movies/tt1"))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("factrack-backup.json", json.dumps({"format": backup.FORMAT}))
        z.writestr("settings.json", "{}")
        z.writestr("tracks/movies/tt1.json", good)
        z.writestr("tracks/movies/tt2.json", json.dumps({"title": "Odd", "notes": 5}))
        z.writestr("tracks/movies/tt3.json", json.dumps({"title": "Odd", "notes": [{"id": "n1", "start_ms": "x"}, 4]}))
    assert web.post("/api/ui/restore-backup", content=out.getvalue()).status_code == 200
    assert store.load_track("movies/tt1") and not store.load_track("movies/tt2") and not store.load_track("movies/tt3")


# ---- a backup (or a settings folder) with something of the wrong kind in it ----

@pytest.mark.parametrize("wrong", [{"official": 5}, {"notes": 7}, {"notes": [3, {"text": "no id"}]}, {"reference": [1]},
                                   {"ids": "x"}, {"title": "half \ud83d"}])
def test_facts_edited_by_hand_into_the_wrong_kind(tmp_path, wrong):
    """One wrong list in one title's file, and every app that asked for the titles got a server error."""
    import json
    from factrack.config import Store
    from factrack.service import Service
    from factrack.web.app import create_app
    store = Store(tmp_path / "config")
    good = {"format": "factrack-bundle/0.2", "title": "Heat", "ids": {"imdb": "tt0113277"}, "license": "CC-BY-SA-4.0",
            "reference": {"runtime_ms": 600_000}, "official": ["a"],
            "notes": [{"id": "a", "start_ms": 1000, "duration_ms": 5000, "text": "A fact."}]}
    path = store.track_path("movies/tt0113277")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(dict(good, **wrong)))
    store.update_settings(setup_complete=True, community_enabled=False)
    c = TestClient(create_app(store, Service(store), background=False), base_url="http://127.0.0.1:8642",
                   raise_server_exceptions=False)
    assert c.get("/api/v1/tracks").status_code == 200
    assert c.get("/api/v1/tracks/movies/tt0113277").status_code < 500


def test_a_setting_that_isnt_one_of_its_choices_goes_back_to_the_default(tmp_path):
    import json
    from factrack.config import Settings, Store
    (tmp_path / "settings.json").write_text(json.dumps(
        {"notes_source": "nowhere", "ai_provider": "x", "notes_level": "", "notes_set": "all", "ai_when": "ask"}))
    s = Store(tmp_path).settings
    assert (s.notes_source, s.ai_provider, s.notes_level) == (Settings.notes_source, Settings.ai_provider, Settings.notes_level)
    assert (s.notes_set, s.ai_when) == ("all", "ask")


def test_a_paired_devices_file_that_holds_no_list(tmp_path):
    from factrack.nowplaying import Devices
    (tmp_path / "devices.json").write_text('{"devices": 5}')
    assert Devices(tmp_path).devices == []
