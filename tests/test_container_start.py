"""docker-entrypoint.sh, run for real with stand-ins for the few programs that need root."""
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "docker-entrypoint.sh"
pytestmark = pytest.mark.skipif(not Path("/bin/sh").exists() or not Path("/usr/bin/find").exists(), reason="needs sh and find")


def start(tmp_path, may_switch=True, **env):
    tools = tmp_path / "bin"
    tools.mkdir(exist_ok=True)
    handed = tmp_path / "handed-over"
    handed.write_text("")
    for name, body in {"id": "echo 0", "chown": f'shift 2; printf "%s\\n" "$@" >> "{handed}"',
                       "setpriv": 'while [ "${1#--}" != "$1" ]; do shift; done; exec "$@"' if may_switch else "exit 127"}.items():
        (tools / name).write_text(f"#!/bin/sh\n{body}\n")
        (tools / name).chmod(0o755)
    config = tmp_path / "config"
    config.mkdir(exist_ok=True)
    got = subprocess.run(["sh", str(SCRIPT), "echo", "started"], capture_output=True, text=True, env={
        "PATH": f"{tools}:{os.environ['PATH']}", "FACTRACK_CONFIG": str(config), **{"PUID": "4242", **env}})
    return got, {str(Path(p).relative_to(config)) for p in handed.read_text().splitlines()}


def test_only_factracks_own_folders_change_owner(tmp_path):
    """Config set to all of appdata: every other app's files were given to Factrack's user, databases included."""
    config = tmp_path / "config"
    for p in ("tracks/movies/tt1.json", "sidecars/a", "logs/factrack.log", ".restore-x/previous/settings.json",
              "postgres/base/1", "plex/tracks/movies/x", "settings.json"):
        (config / p).parent.mkdir(parents=True, exist_ok=True)
        (config / p).write_text("x")
    got, handed = start(tmp_path)
    assert got.stdout == "started\n", got.stderr
    assert {".", "settings.json", "tracks", "tracks/movies/tt1.json", "sidecars/a", "logs/factrack.log",
            ".restore-x/previous/settings.json"} <= handed
    assert not [p for p in handed if p.startswith(("postgres", "plex"))]


def test_every_folder_the_server_makes_is_in_the_script():
    import re
    source = "\n".join(p.read_text(encoding="utf-8") for p in (SCRIPT.parent / "factrack").rglob("*.py"))
    made = set(re.findall(r'(?:store\.root|self\.root|Path\(root\)) / "([a-z-]+)"', source))
    made -= {"last-check", "subtitle-format"}  # files
    assert {"tracks", "cache", "sidecars", "logs", "edited-files", "picture-times"} == made
    assert all(f"! -name {name} " in SCRIPT.read_text() for name in made)


def test_a_container_that_may_not_switch_user_says_what_to_add(tmp_path):
    got, _ = start(tmp_path, may_switch=False)
    assert got.returncode == 78 and not got.stdout
    assert "--cap-add SETUID" in got.stderr and "--user 4242:100" in got.stderr


@pytest.mark.parametrize("puid, ok", [(" 99", True), ("99 ", True), ("", True), ("nobody", False), ("9 9", False),
                                      ("99999999999", False)])
def test_puid(tmp_path, puid, ok):
    got, _ = start(tmp_path, PUID=puid)
    assert (got.returncode == 0) == ok
    assert ok or "must be numbers" in got.stderr


@pytest.mark.parametrize("zone, warned", [("America/New York", True), ("Mars/Phobos", True), ("UTC", False), ("", False)])
def test_a_mistyped_time_zone_is_said(tmp_path, zone, warned):
    got, _ = start(tmp_path, TZ=zone)
    assert got.stdout == "started\n" and ("isn't a time zone" in got.stderr) == warned
