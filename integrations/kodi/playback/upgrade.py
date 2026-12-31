"""Exercise a real 0.1.1 profile before and after replacing only the add-on files."""
import hashlib
import os
import signal
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
PUBLISHED = "334c6b17881edaf0e86080b57261eb3077ffb29b172a40a4569dfe908fe529a0"


def install(home, package, phase):
    profile = home / ".kodi"
    with zipfile.ZipFile(package) as archive:
        assert archive.testzip() is None
        archive.extractall(profile / "addons")
    (home / "phase").write_text(phase)
    (home / "driver.py").write_bytes((HERE / "driver.py").read_bytes())
    maps = profile / "userdata/keymaps"
    maps.mkdir(parents=True, exist_ok=True)
    (maps / "test.xml").write_text(
        "<keymap><global><keyboard><f7>RunScript(" + str(home / "driver.py") +
        ")</f7><f8>Quit</f8></keyboard></global></keymap>")
    env = dict(os.environ, HOME=str(home), LIBGL_ALWAYS_SOFTWARE="1", KODI_AE_SINK="PULSE", LP_NUM_THREADS="2")
    kodi = subprocess.Popen(["kodi", "--windowing=x11", "-fs"], env=env, start_new_session=True)
    try:
        deadline = time.monotonic() + 65
        send = time.monotonic() + 7
        while time.monotonic() < deadline:
            time.sleep(.25)
            if (home / "problem").exists():
                raise RuntimeError((home / "problem").read_text())
            if (home / phase).exists():
                # Return from the Python driver before asking Kodi to quit.
                time.sleep(2)
                subprocess.run(["xdotool", "key", "F8"], check=True)
                code = kodi.wait(timeout=30)
                assert code == 0, (phase, code)
                break
            if kodi.poll() is not None:
                raise RuntimeError("Kodi exited before saving " + phase)
            if time.monotonic() >= send and not (home / "started").exists():
                subprocess.run(["xdotool", "key", "F7"], check=True)
                send = time.monotonic() + 4
        else:
            raise AssertionError("Timed out during " + phase)
    finally:
        if kodi.poll() is None:
            os.killpg(kodi.pid, signal.SIGKILL)
            kodi.wait()
        logfile = profile / "temp/kodi.log"
        log = logfile.read_text(errors="replace") if logfile.exists() else ""
        (RESULTS / (phase + ".log")).write_text(log)
        print("\n".join(s for s in log.splitlines() if "Factrack" in s or "Kodi test" in s)[-1500:])
        reports = list(home.glob("kodi_crashlog-*.log"))
        for report in reports:
            (RESULTS / (phase + "-crash.log")).write_bytes(report.read_bytes())
        print(phase, "last events", log.splitlines()[-5:])
    assert not reports and "Application stopped" in log, "Unclean exit on " + phase
    assert log.count("[Factrack] started") == 1, "Expected exactly one service on " + phase
    assert "has been asked to focus, but it can't" not in log, "Unexpected focus failure"
    (home / "started").unlink()


def verify(previous):
    assert hashlib.sha256(previous.read_bytes()).hexdigest() == PUBLISHED, "Unexpected 0.1.1 installer"
    current, = HERE.parent.glob("service.factrack-*.zip")
    RESULTS.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as temp:
        home = Path(temp)
        install(home, previous, "before-upgrade")
        install(home, current, "after-upgrade")
    print("Kodi upgrade passed with preserved settings, enabled add-on and one running service")


if __name__ == "__main__":
    import sys
    verify(Path(sys.argv[1]))
