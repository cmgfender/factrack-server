"""Exercise a real 0.1.1 profile before and after replacing only the add-on files."""
import hashlib
import http.server
import os
import signal
import subprocess
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from PIL import ImageGrab

from check import REQUESTS, Tracks

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
PUBLISHED = "334c6b17881edaf0e86080b57261eb3077ffb29b172a40a4569dfe908fe529a0"


def check_picture():
    # This profile runs windowed. Read the whole virtual display so placement
    # and the initial Kodi window size can vary between Debian versions.
    frame = ImageGrab.grab(xdisplay=os.environ["DISPLAY"]).convert("L")
    frame.save(RESULTS / "upgraded-card.png")
    image = RESULTS / "upgraded-letters.png"
    frame.point(lambda x: 255 if x < 145 else 0).resize((frame.width * 2, frame.height * 2)).save(image)
    raw = subprocess.check_output(["tesseract", str(image), "stdout", "--psm", "11"], text=True)
    words = " ".join(raw.lower().split())
    print("Post-upgrade playback", words, flush=True)
    assert "single shot" in words, words


def install(home, package, phase):
    profile = home / ".kodi"
    if package:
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
    # The virtual X display cannot switch physical display modes. Use a
    # window for the profile test. The playback walkthrough runs fullscreen.
    settings = profile / "userdata/guisettings.xml"
    if not settings.exists():
        settings.write_text('<settings version="2"><setting id="videoscreen.screenmode">WINDOW</setting></settings>')
    if phase == "zip-picker":
        # Only inside this new disposable profile. There are no user shares.
        settings.write_text('<settings version="2"><setting id="videoscreen.screenmode">WINDOW</setting>'
                            '<setting id="addons.unknownsources">true</setting></settings>')
        (profile / "userdata/sources.xml").write_text(
            '<sources><files><source><name>00 Factrack packages</name><path pathversion="1">'
            + str(home / "packages") + '/</path></source></files></sources>')
    # Keep a native backtrace for exit failures in the disposable Linux profile.
    trace = RESULTS / (phase + "-exit.log")
    command = ["kodi", "--windowing=x11"]
    traced = os.environ.get("KODI_TRACE") == "1"
    if traced:
        binary, = Path("/usr/lib").glob("*/kodi/kodi.bin")
        command = ["gdb", "--batch", "--quiet", "--return-child-result",
                   "-ex", "set print thread-events off", "-ex", "handle SIGPIPE nostop noprint pass",
                   "-ex", "run", "-ex", "thread apply all bt 18", "--args", str(binary), "--windowing=x11"]
    with trace.open("wb") as out:
        kodi = subprocess.Popen(command, env=env, start_new_session=True, stdout=out, stderr=subprocess.STDOUT)
    code = None
    try:
        deadline = time.monotonic() + (110 if phase == "zip-picker" else 65)
        send = time.monotonic() + 7
        while time.monotonic() < deadline:
            time.sleep(.25)
            if (home / "problem").exists():
                raise RuntimeError((home / "problem").read_text())
            if (home / "stage").exists() and not (home / "seen-upgrade-card").exists():
                check_picture()
                (home / "seen-upgrade-card").touch()
            if (home / phase).exists():
                # Return from the Python driver before asking Kodi to quit.
                time.sleep(2)
                subprocess.run(["xdotool", "key", "F8"], check=True)
                try:
                    code = kodi.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    print(phase, "exit timed out")
                    if traced:
                        os.killpg(kodi.pid, signal.SIGINT)
                        try:
                            kodi.wait(timeout=8)
                        except subprocess.TimeoutExpired:
                            pass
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
        diagnostics = trace.read_text(errors="replace")
        print(phase, "exit code", code, diagnostics[:850], diagnostics[-2100:])
        print(next((s for s in log.splitlines() if "Starting Kodi" in s), "No Kodi startup record"))
        print(phase, "last events", log.splitlines()[-5:])
    if phase == "zip-picker":
        assert log.count("[Factrack] started") == 2, "Expected one startup per version"
        assert "[Factrack] Loaded 2 facts" in log and (home / "seen-upgrade-card").exists()
        assert any(path.startswith("/api/v1/tracks/movies/tt0133093?") and "level=heavy" in path
                   and "spoilers=true" in path for path in REQUESTS), REQUESTS
    elif package:
        assert log.count("[Factrack] started") == 1, "Expected exactly one service on " + phase
    else:
        assert "[Factrack]" not in log, "Control unexpectedly ran Factrack"
    assert "has been asked to focus, but it can't" not in log, "Unexpected focus failure"
    (home / "started").unlink()
    return code == 0 and "Application stopped" in log and not list(home.glob("kodi_crashlog-*.log"))


def verify(previous):
    assert hashlib.sha256(previous.read_bytes()).hexdigest() == PUBLISHED, "Unexpected 0.1.1 installer"
    current, = HERE.parent.glob("service.factrack-*.zip")
    RESULTS.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as clean:
        control = install(Path(clean), None, "driver-only")
    with tempfile.TemporaryDirectory() as temp:
        home = Path(temp)
        before = install(home, previous, "before-upgrade")
        after = install(home, current, "after-upgrade")
    exits = {"driver-only": control, "before-upgrade": before, "after-upgrade": after}
    with tempfile.TemporaryDirectory() as temp:
        home = Path(temp)
        packages = home / "packages"
        packages.mkdir()
        (packages / "service.factrack-0.1.1.zip").write_bytes(previous.read_bytes())
        (packages / current.name).write_bytes(current.read_bytes())
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
                        "color=c=0x244060:s=640x360:d=30:r=24", "-c:v", "mpeg4",
                        str(home / "Sample [imdbid-tt0133093].mkv")], check=True)
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Tracks) as server:
            (home / "address").write_text("http://127.0.0.1:" + str(server.server_port))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                exits["zip-picker"] = install(home, None, "zip-picker")
            finally:
                server.shutdown()
    print("Kodi clean exits", exits)
    assert all(exits.values()), exits
    print("Kodi upgrade passed with preserved settings, enabled add-on and one running service")


if __name__ == "__main__":
    import sys
    verify(Path(sys.argv[1]))
