"""Play a generated video in a fresh Linux Kodi profile on an isolated X display."""
import http.server
import json
import os
import signal
import sqlite3
import subprocess
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from PIL import Image, ImageGrab

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
RESULTS.mkdir(exist_ok=True)
REQUESTS = []
UNREADABLE = []
SAMPLES = [("tt0078748", "Alien"), ("tt0090605", "Aliens"), ("tt2543164", "Arrival"),
           ("tt0816692", "Interstellar"), ("tt0052077", "Plan 9 from Outer Space"),
           ("tt0133093", "The Matrix"), ("tt0120382", "The Truman Show")]
FILM = os.environ.get("KODI_SCREEN_SAMPLES")
PAGES = {"scroll": "festival", "restored": "festival", "code": "studio stories",
         "search": "the courtyard", "sources": "community", "preferences": "show facts",
         "refreshed": "1004 titles",
         "local": "city lights", "play": "play in kodi", "demo": "sample timeline",
         "home": "my kodi library", "movies": "city lights", "details": "browse timeline",
         "timeline": "single shot", "nextfact": "skyline", "shows": "studio stories",
         "episodes": "first day", "tvfacts": "soundstage", "credits": "camera crew"}


class Tracks(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        REQUESTS.append(self.path)
        path = self.path.split("?")[0]
        if path == "/stream.mkv":
            self.send_response(200)
            self.send_header("Content-Type", "video/x-matroska")
            self.send_header("Content-Length", str(len(self.server.video)))
            self.end_headers()
            try:
                self.wfile.write(self.server.video)
            except (ConnectionResetError, BrokenPipeError):
                pass  # Kodi closes probe requests after inspecting the container.
            return
        if path == "/api/v1/tracks":
            self.server.visits += 1
            if self.server.visits == 1:
                return self.send_error(503)
            extra = [{"id": "movies/tt%07d" % (8500000 + i), "title": f"Festival film {i:04d}", "notes": 2}
                     for i in range(1000)]
            return self.send_json({"tracks": [
                {"id": "movies/tt0133093", "title": "City Lights", "notes": 2},
                {"id": "movies/tmdb-4242", "title": "Winter Workshop", "notes": 2},
                {"id": "movies/tt0111161", "title": "The Courtyard", "notes": 2},
                {"id": "tv/tt0903747/s01e01", "title": "Studio Stories: First Day", "notes": 2}] + extra})
        if path not in ("/api/v1/tracks/movies/tmdb-4242", "/api/v1/tracks/movies/tt0133093", "/api/v1/tracks/movies/tt0111161",
                         "/api/v1/tracks/tv/tt0903747/s01e01"):
            return self.send_error(404)
        notes = [{"id": str(start), "text": text, "start_ms": start * 1000, "duration_ms": 26000,
                  "origin": "human", "reviewed": True,
                  "category": "production" if start == 1 else "location"} for start, text in [
                      (1, "First fact. A single shot took the crew three days to film."),
                      (47, "Second fact. The skyline is a miniature built by hand.")]]
        if path.endswith("tt0111161"):
            notes[0]["text"] = "Stream fact. A rain machine filled the courtyard."
        if path.endswith("tmdb-4242"):
            notes[0]["text"] = "Workshop fact. The cabin was made from painted cardboard."
        if path.endswith("s01e01"):
            notes[0]["text"] = "Episode fact. The cafe was built on a soundstage."
            notes[0]["anchor"] = {"text": "Le studio ouvre ses portes.", "cue_start_ms": 1000}
            diary = {"name": "Production diary", "url": "https://example.org/diary"}
            address = "https://example.org/" + "archive/" * 11 + "storyboard"
            notes[0]["sources"] = [dict(diary, quote="The construction started in May."),
                                   dict(diary, quote="The cafe was built on a soundstage."),
                                   {"name": "Camera crew interviews", "url": address}]
        self.send_json({"notes": notes})

    def send_json(self, data):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def contents(path):
    return path.read_text(errors="replace") if path.exists() else ""


def snapshot(stage):
    path = RESULTS / (stage + ".png")
    ImageGrab.grab(xdisplay=os.environ["DISPLAY"]).convert("RGB").save(path)
    return path


def capture(stage):
    return inspect_frame(stage, snapshot(stage))


def inspect_frame(stage, path):
    with Image.open(path) as saved:
        frame = saved.convert("RGB")
    w, h = frame.size
    if stage == "sample-card":
        # The bottom card leaves the shadow visible near the top of the frame.
        area = frame.crop((int(.055*w), int(.65*h), int(.55*w), int(.833*h)))
        area.convert("L").point(lambda x: 255 if x < 145 else 0).save(RESULTS / "sample-words.png")
        result = subprocess.check_output(["tesseract", str(RESULTS / "sample-words.png"),
                                          "stdout", "--psm", "6"], text=True).lower()
        print("Community fact", " ".join(result.split()))
        assert "boom" in result and "cockpit" in result, result
        return 0
    if stage in ("outage", "sample-library", "sample-matrix", "sample-list"):
        return 0
    if stage in PAGES:
        if stage == "refreshed":
            # Check the count inside the section heading, away from Kodi's toast area.
            header = frame.crop((int(.05*w), int(.17*h), int(.54*w), int(.23*h))).convert("L")
            path, mode = RESULTS / "heading.png", "7"
            header.point(lambda pixel: 255 if pixel < 115 else 0).save(path)
        elif stage in ("home", "movies", "local", "details", "play", "shows", "episodes", "search", "code"):
            # The focused label is dark on coral. Reading the entire dark
            # window as one block drops this line. Isolate the selected text.
            selected = frame.crop((int(.063*w), int(.242*h), int(.394*w), int(.325*h))).getchannel("R")
            selected = selected.point(lambda pixel: 255 if pixel >= 115 else 0)
            selected.resize((selected.width * 2, selected.height * 2)).save(RESULTS / "selection.png")
            path, mode = RESULTS / "selection.png", "7"
        else:
            mode = "11"
        result = subprocess.check_output(["tesseract", str(path), "stdout", "--psm", mode], text=True).lower()
        print(stage, "visible words", " ".join(result.split()), flush=True)
        if stage in ("demo", "preferences") and "1004 titles" in " ".join(result.split()):
            UNREADABLE.append((stage, "catalog notification covered another screen"))
        if stage == "credits" and "storyboard" not in result:
            UNREADABLE.append((stage, "end of long web address"))
        if PAGES[stage] not in " ".join(result.split()):
            UNREADABLE.append((stage, PAGES[stage]))
        return 0
    # Skip Kodi's seek bar. The top card starts 85 units down a 1080-unit grid.
    crop = frame.crop((int(.04 * w), int(85 * h / 1080), int(.60 * w), int(.43 * h)))
    if stage in ("episode-early", "episode", "library-episode", "provider-movie", "upgrade-card"):
        crop = frame.crop((int(.04 * w), int(.50 * h), int(.60 * w), int(.86 * h)))
    # No texture or white pixels in the source movie. Look for the overlay lettering.
    count = sum(min(rgb) > 180 for rgb in crop.getdata())
    if stage != "last":
        expect = {"dialogue": "skyline", "rewound": "single shot", "enabled": "single shot",
                  "upgrade-card": "single shot", "controls-closed": "single shot", "normal-speed": "single shot",
                  "first": "single shot", "second": "skyline", "resumed": "skyline",
                  "cards": "skyline", "stream": "rain machine", "episode": "soundstage",
                  "provider-movie": "cardboard", "library-episode": "soundstage"}.get(stage)
        card = crop.convert("L").point(lambda x: 255 if x < 135 else 0)
        card.resize((card.width * 2, card.height * 2)).save(RESULTS / "card.png")
        result = subprocess.check_output(["tesseract", str(RESULTS / "card.png"), "stdout",
                                          "--psm", "6"], text=True).lower()
        print(stage, "visible words", result.strip(), flush=True)
        if expect:
            assert expect in " ".join(result.split()), result
        else:
            assert not any(key in result for key in ("skyline", "single shot", "soundstage", "factrack")), result
    print(stage, "bright pixels", count, flush=True)
    return count


def seed_movie(profile, home):
    # This is only called in run()'s newly created, disposable Kodi 20 profile.
    # Kodi has no AddMovie RPC. Seed the test fixture after it creates the DB.
    database, = (profile / "userdata/Database").glob("MyVideos*.db")
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT COUNT(*) FROM movie").fetchone()[0] == 0
        path_id = db.execute("INSERT INTO path(strPath) VALUES (?)", (str(home) + "/",)).lastrowid
        file_id = db.execute("INSERT INTO files(idPath,strFilename) VALUES (?,?)",
                             (path_id, "Sample [imdbid-tt0133093].mkv")).lastrowid
        movie_id = db.execute("INSERT INTO movie(idFile,c00,c11) VALUES (?, 'City Lights', '90')",
                              (file_id,)).lastrowid
        uid = db.execute("INSERT INTO uniqueid(media_id,media_type,value,type) VALUES (?, 'movie', 'tt0133093', 'imdb')",
                         (movie_id,)).lastrowid
        db.execute("UPDATE movie SET c09=? WHERE idMovie=?", (uid, movie_id))
        if not FILM:
            # No IMDb ID, filename tag or NFO. The only match is Kodi's typed TMDB ID.
            video = db.execute("INSERT INTO files(idPath,strFilename) VALUES (?, 'Workshop.mkv')", (path_id,)).lastrowid
            movie = db.execute("INSERT INTO movie(idFile,c00,c11) VALUES (?, 'Winter Workshop', '90')", (video,)).lastrowid
            uid = db.execute("INSERT INTO uniqueid(media_id,media_type,value,type) VALUES (?, 'movie', '4242', 'tmdb')",
                             (movie,)).lastrowid
            db.execute("UPDATE movie SET c09=? WHERE idMovie=?", (uid, movie))
            # Test the parent-show lookup independently of any file or folder IDs.
            show = db.execute("INSERT INTO tvshow(c00) VALUES ('Studio Stories')").lastrowid
            link = db.execute("INSERT INTO uniqueid(media_id,media_type,value,type) "
                              "VALUES (?, 'tvshow', 'tt0903747', 'imdb')", (show,)).lastrowid
            db.execute("UPDATE tvshow SET c12=? WHERE idShow=?", (link, show))
            db.execute("INSERT INTO tvshowlinkpath(idShow,idPath) VALUES (?,?)", (show, path_id))
            season = db.execute("INSERT INTO seasons(idShow,season) VALUES (?,1)", (show,)).lastrowid
            video = db.execute("INSERT INTO files(idPath,strFilename) VALUES (?, 'First Day.mkv')",
                               (path_id,)).lastrowid
            episode = db.execute("INSERT INTO episode(idFile,idShow,idSeason,c00,c09,c12,c13) "
                                 "VALUES (?,?,?, 'First Day', '90',1,1)", (video, show, season)).lastrowid
            unique = db.execute("INSERT INTO uniqueid(media_id,media_type,value,type) "
                                "VALUES (?, 'episode', 'tt9999999', 'imdb')", (episode,)).lastrowid
            db.execute("UPDATE episode SET c20=? WHERE idEpisode=?", (unique, episode))
    db.close()


def prepare_samples(home, server):
    # Only the seven local movie entries and silent video are fixtures.
    # Kodi retrieves the unmodified catalog and both tracks on its own.
    folder = Path(FILM)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-loop", "1", "-framerate", "2", "-i",
                    str(folder / "scene.png"), "-t", "306", "-an", "-vf", "scale=764:572,setsar=1",
                    "-c:v", "mpeg4", "-g", "2", "-q:v", "2", str(home / "Plan 9 [imdbid-tt0052077].mkv")],
                   check=True)
    with sqlite3.connect(next((home / ".kodi/userdata/Database").glob("MyVideos*.db"))) as db:
        path_id, = db.execute("SELECT idPath FROM path WHERE strPath=?", (str(home) + "/",)).fetchone()
        for imdb, name in SAMPLES:
            if imdb == "tt0133093":
                db.execute("UPDATE movie SET c00=? WHERE idMovie=1", (name,))
                continue
            video = home / (name + ".mkv")
            video.write_bytes(server.video)
            fid = db.execute("INSERT INTO files(idPath,strFilename) VALUES (?,?)", (path_id, video.name)).lastrowid
            mid = db.execute("INSERT INTO movie(idFile,c00) VALUES (?,?)", (fid, name)).lastrowid
            uid = db.execute("INSERT INTO uniqueid(media_id,media_type,value,type) VALUES (?, 'movie', ?, 'imdb')",
                             (mid, imdb)).lastrowid
            db.execute("UPDATE movie SET c09=? WHERE idMovie=?", (uid, mid))
    db.close()


def run(home, server):
    server.visits = 0
    address = "http://127.0.0.1:" + str(server.server_port)
    profile = home / ".kodi"
    keymaps = profile / "userdata/keymaps"
    keymaps.mkdir(parents=True)
    (keymaps / "test.xml").write_text(
        "<keymap><global><keyboard><f7>RunScript(" + str(home / "driver.py") +
        ")</f7></keyboard></global></keymap>")
    (home / "driver.py").write_bytes((HERE / "driver.py").read_bytes())
    (home / "address").write_text(address)
    package, = HERE.parent.glob("service.factrack-*.zip")
    (home / package.name).write_bytes(package.read_bytes())
    with zipfile.ZipFile(package) as archive:
        assert archive.testzip() is None
        archive.extractall(profile / "addons")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=c=0x244060:s=640x360:d=90:r=24", "-c:v", "mpeg4", "-g", "12",
                    str(home / "Sample [imdbid-tt0133093].mkv")], check=True)
    server.video = (home / "Sample [imdbid-tt0133093].mkv").read_bytes()
    (home / "First Day.mkv").write_bytes(server.video)
    (home / "Workshop.mkv").write_bytes(server.video)
    episodes = home / "Series [imdbid-tt0903747]/Season 01"
    episodes.mkdir(parents=True)
    (episodes / "S01E01.mkv").write_bytes(server.video)
    # The first parseable subtitle has no matching dialogue. Only this episode's
    # UTF-16 file (with legacy CR endings) can confirm the clock.
    (episodes / "S01E01.Extended.mkv").write_bytes(server.video)
    (episodes / "S01E01.Extended.en.srt").write_text("No timing cues\n")
    (episodes / "S01E01.en.srt").write_text("Incomplete download\n")
    (episodes / "S01E01.en.sdh.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nThe movie begins.\n")
    (episodes / "S01E01.en.lyrics.srt").write_text("No dialogue\n")
    (episodes / "S01E01.fr.srt").write_bytes(
        "1\r00:00:13,000 --> 00:00:15,000\rLe studio ouvre ses portes.\r".encode("utf-16"))
    (home / "Sample.Factrack.zxx.srt").write_text("1\n00:00:01,000 --> 00:01:20,000\nSubtitle fact\n")
    (home / "Dialogue.en.srt").write_text("1\n00:00:01,000 --> 00:01:20,000\nNormal dialogue\n")
    env = dict(os.environ, HOME=str(home), LIBGL_ALWAYS_SOFTWARE="1", KODI_AE_SINK="PULSE", LP_NUM_THREADS="2")
    kodi = subprocess.Popen(["kodi", "--windowing=x11", "-fs"], env=env, start_new_session=True)
    frames = {}
    try:
        deadline = time.monotonic() + 240
        send = time.monotonic() + 7
        while time.monotonic() < deadline:
            time.sleep(.25)
            if kodi.poll() is not None:
                raise RuntimeError("Kodi exited with " + str(kodi.returncode))
            if time.monotonic() >= send and not (home / "started").exists():
                subprocess.run(["xdotool", "key", "F7"], check=True)
                send = time.monotonic() + 4
            if (home / "problem").exists():
                raise RuntimeError(contents(home / "problem"))
            stage = contents(home / "stage")
            if stage == "seed" and not (home / "seen-seed").exists():
                seed_movie(profile, home)
                (home / "seen-seed").touch()
            if stage == "samples" and not (home / "seen-samples").exists():
                prepare_samples(home, server)
                (home / "seen-samples").touch()
            if stage == "done":
                break
            if stage in (*PAGES, "outage", "sample-library", "sample-matrix", "sample-list", "sample-card",
                         "controls", "controls-closed", "fast-forward", "normal-speed",
                         "dialogue", "rewound", "enabled", "disabled",
                         "first", "gap", "second", "paused", "resumed", "subtitles", "cards", "stream",
                         "episode-early", "episode", "library-episode", "provider-movie") and stage not in frames:
                # Acknowledge the saved frame immediately. Running OCR here
                # consumes the driver's capture deadline while the film plays.
                started = time.monotonic()
                frames[stage] = snapshot(stage)
                (home / ("seen-" + stage)).touch()
                print("Captured", stage, "in", round(time.monotonic() - started, 3), "seconds", flush=True)
        else:
            raise RuntimeError("Kodi did not finish the walkthrough")
        counts = {stage: inspect_frame(stage, path) for stage, path in frames.items()}
        if FILM:
            assert {"sample-card", "sample-library", "sample-list", "sample-matrix"} <= counts.keys(), counts
            assert not REQUESTS, "The Community profile must not use the test server"
            print("Captured live Community library, title, timeline and playback without a server")
            return
        assert server.visits >= 4, "Expected outage, retry, refresh and reopened library"
        assert set(PAGES) <= set(counts), set(PAGES) - set(counts)
        assert not UNREADABLE, UNREADABLE
        tracks = [p for p in REQUESTS if p.startswith("/api/v1/tracks")]
        assert any(p.startswith("/api/v1/tracks/movies/tmdb-4242?") for p in tracks), "Missing TMDB playback lookup"
        assert tracks and all("source=both" in p for p in tracks), REQUESTS
        assert tracks[0] == "/api/v1/tracks?source=both", REQUESTS
        assert min(counts[k] for k in ["first", "controls-closed", "normal-speed", "second", "resumed",
                                              "cards", "dialogue",
                                              "rewound", "enabled", "stream", "episode", "library-episode", "provider-movie"]) > 150, counts
        # The OSD has its own white labels. Check the missing card words in
        # capture(), and test brightness only in frames without Kodi controls.
        assert {"controls", "fast-forward"} <= counts.keys()
        assert max(counts[k] for k in ["gap", "paused", "subtitles", "disabled", "episode-early"]) < 100, counts
        print("Kodi playback passed")
    finally:
        if FILM:
            ImageGrab.grab(xdisplay=os.environ["DISPLAY"]).save(RESULTS / "sample-last.png")
        else:
            capture("last")
        if kodi.poll() is None:
            os.killpg(kodi.pid, signal.SIGTERM)
            try:
                kodi.wait(timeout=6)
            except subprocess.TimeoutExpired:
                os.killpg(kodi.pid, signal.SIGKILL)
                kodi.wait()
        log = contents(profile / "temp/kodi.log")
        (RESULTS / ("sample-kodi.log" if FILM else "kodi.log")).write_text(log)
        print("\n".join(line for line in log.splitlines() if "ActiveAE" not in line and
                        "AESink" not in line and any(key in line.lower()
                        for key in ("factrack", "python", "kodi test", "starting kodi", "driver.py", "error", "traceback", "exception", "default.py")))[-6500:])


    assert not any("Control 90 in window" in line and "asked to focus" in line for line in log.splitlines())
    assert "PythonToCppException" not in log
    assert "[Factrack] Loaded 2 facts with subtitle timing" in log, "Missing UTF-16 dialogue cues"
    print("PASS outage recovery, large list, source refresh, search and focus", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp, http.server.ThreadingHTTPServer(("127.0.0.1", 0), Tracks) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            run(Path(temp), server)
        finally:
            server.shutdown()
