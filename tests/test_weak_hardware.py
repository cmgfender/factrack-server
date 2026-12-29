"""A big library on a small machine: little memory for reading it, few writes, and nothing done once per title that
goes through the whole library. No network."""

import subprocess
import time
from pathlib import Path

import httpx
import pytest

from factrack import jellyfin, linetimes, media, posters, service as service_mod
from factrack.config import Store
from factrack.jellyfin import MediaServer
from factrack.plex import PlexBadAnswer, PlexItem, PlexServer


class PagedPlex:
    """A Plex that answers a page at a time, as the real one does when asked to."""

    def __init__(self, n, pages=True):
        self.rows = [self.row(i) for i in range(n)]
        self.pages, self.sizes, self.before = pages, [], None

    @staticmethod
    def row(i):
        return {"ratingKey": str(i), "title": f"Film {i}", "year": 2001, "Guid": [{"id": f"imdb://tt{i:07}"}],
                "grandparentRatingKey": "s", "parentIndex": 1, "index": i, "Media": [{"Part": [{"file": f"/m/{i}.mkv"}]}]}

    def __call__(self, request):
        q = request.url.params
        if self.before:
            self.before(self, int(q["X-Plex-Container-Start"]))
        rows = [{"ratingKey": "s", "title": "Show", "Guid": [{"id": "imdb://tt0000001"}]}] if q["type"] == "2" else self.rows
        if not self.pages:
            return httpx.Response(200, json={"MediaContainer": {"size": len(rows), "Metadata": rows}})
        start, size = int(q["X-Plex-Container-Start"]), int(q["X-Plex-Container-Size"])
        page = rows[start:start + size]
        self.sizes.append(len(page))
        return httpx.Response(200, json={"MediaContainer": {"size": len(page), "totalSize": len(rows), "offset": start,
                                                            **({"Metadata": page} if page else {})}})

    def server(self):
        return PlexServer("http://plex:32400", "t", "x", transport=httpx.MockTransport(self))


@pytest.mark.parametrize("n", [0, 1, PlexServer.PAGE, PlexServer.PAGE + 1, 2 * PlexServer.PAGE + 7])
def test_a_plex_library_is_read_a_page_at_a_time(n):
    plex = PagedPlex(n)
    assert [i.rating_key for i in plex.server().movies("1")] == [str(i) for i in range(n)]
    assert max(plex.sizes) <= PlexServer.PAGE and len(plex.sizes) <= n // PlexServer.PAGE + 1
    episodes = plex.server().episodes("2")
    assert len(episodes) == n and all(e.show_title == "Show" and e.show_imdb == "tt0000001" for e in episodes)


def test_a_plex_that_ignores_pages_is_read_whole():
    assert len(PagedPlex(PlexServer.PAGE + 50, pages=False).server().movies("1")) == PlexServer.PAGE + 50


def _drop_first(server, start):
    if start:  # a title went away between two pages: everything after it moved up one, and one was never seen
        server.before = None
        server.rows = server.rows[1:]


def _swap(server, start):
    if start:  # one gone and one new, further on: the total says nothing
        server.before = None
        server.rows = [*server.rows[1:], server.row(9_999)]


def _add_first(server, start):
    server.rows = [server.row(20_000 + len(server.rows)), *server.rows]


def _add_last(server, start):
    server.rows = [*server.rows, server.row(20_000 + len(server.rows))]


class PagedJellyfin(PagedPlex):
    @staticmethod
    def row(i):
        return {"Id": str(i), "Name": f"Film {i}", "Type": "Movie", "Path": f"/m/{i}.mkv"}

    def __call__(self, request):
        q = request.url.params
        if q.get("IncludeItemTypes") != "Movie,Episode":
            return httpx.Response(200, json={"Items": [], "TotalRecordCount": 0})
        start, size = int(q["StartIndex"]), int(q["Limit"])
        if self.before:
            self.before(self, start)
        self.sizes.append(size)
        return httpx.Response(200, json={"Items": self.rows[start:start + size], "TotalRecordCount": len(self.rows)})

    def titles(self):
        server = MediaServer("jellyfin", "http://jf:8096", "t", "u", transport=httpx.MockTransport(self))
        return [i.rating_key.removeprefix("jellyfin-") for i in server.items({"key": "1"})]


def titles(server):
    return server.titles() if isinstance(server, PagedJellyfin) else [i.rating_key for i in server.server().movies("1")]


def name(row):
    return row.get("ratingKey") or row.get("Id")


@pytest.mark.parametrize("kind, change", [(PagedPlex, _drop_first), (PagedPlex, _swap), (PagedJellyfin, _drop_first)])
def test_a_library_that_loses_a_title_while_it_is_read_is_read_again(kind, change, monkeypatch):
    monkeypatch.setattr(jellyfin, "READ_AGAIN_S", 0)
    server = kind(PlexServer.PAGE + 20)
    server.before = change
    got = titles(server)
    assert len(got) == len(set(got)) and set(got) == {name(r) for r in server.rows}


@pytest.mark.parametrize("kind", [PagedPlex, PagedJellyfin])
@pytest.mark.parametrize("change", [_add_first, _add_last])
def test_a_library_still_being_filled_is_read_all_the_same(kind, change, monkeypatch):
    """A media app takes hours over a big new library on a small machine."""
    monkeypatch.setattr(jellyfin, "READ_AGAIN_S", 0)
    server = kind(3 * PlexServer.PAGE)
    there = {name(r) for r in server.rows}
    server.before = change
    got = titles(server)
    assert len(got) == len(set(got)) and there <= set(got)
    assert kind is PagedJellyfin or len(server.sizes) <= 5  # in one go


def test_a_jellyfin_library_is_never_held_whole_as_it_was_sent(monkeypatch):
    """30,000 titles took 350 MB, more than a small NAS has."""
    server, most = PagedJellyfin(2_000), []
    real = MediaServer._titles
    monkeypatch.setattr(MediaServer, "_titles", lambda self, rows, shows: (most.append(len(rows)), real(self, rows, shows))[1])
    assert len(titles(server)) == 2_000 and max(most) <= jellyfin.PAGE


def test_a_plex_library_that_keeps_losing_titles_is_no_scan():
    server = PagedPlex(3 * PlexServer.PAGE)
    server.before = lambda s, start: s.rows.pop(0)
    with pytest.raises(httpx.HTTPError, match="changed while"):
        titles(server)


@pytest.mark.parametrize("rows, total", [(lambda start, size: [PagedPlex.row(0)] if not start else [], 9),
                                         (lambda start, size: [PagedPlex.row(0)], 9),
                                         (lambda start, size: [PagedPlex.row(i) for i in range(size)], 5_000)])
def test_a_plex_that_stops_halfway_or_repeats_itself_is_no_scan(rows, total):
    def answer(request):
        q = request.url.params
        page = rows(int(q["X-Plex-Container-Start"]), int(q["X-Plex-Container-Size"]))
        return httpx.Response(200, json={"MediaContainer": {"totalSize": total, "Metadata": page}})
    with pytest.raises(PlexBadAnswer, match="stopped after|changed while"):
        PlexServer("http://plex:32400", "t", "x", transport=httpx.MockTransport(answer)).movies("1")


def test_a_plex_that_knows_no_pages_and_fills_one_exactly_ends():
    assert len(titles(PagedPlex(PlexServer.PAGE, pages=False))) == PlexServer.PAGE


def test_many_name_lookups_write_the_file_a_few_times_and_lose_nothing(tmp_path, monkeypatch):
    store = Store(tmp_path)
    monkeypatch.setattr(store, "STATE_BYTES_S", 1)  # any file is a big one
    written = []
    real = store._write_json
    monkeypatch.setattr(store, "_write_json", lambda path, data, **k: (written.append(path.name), real(path, data, **k)))
    for i in range(50):
        store.save_lookup(f"/m/{i}.mkv", {"ids": {"imdb": f"tt{i:07}"}})
        assert store.lookup(f"/m/{i}.mkv") and len(store.lookups()) == i + 1  # known at once all the same
    assert written == ["lookups.json"]
    store.flush_lookups()
    store.flush_lookups()  # nothing new: not written again
    assert len(written) == 2 and len(Store(tmp_path).lookups()) == 50


def test_a_match_that_cannot_be_saved_yet_is_kept_for_the_next_try(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.save_lookup("/m/a.mkv", {"ids": {}})
    monkeypatch.setattr(store, "STATE_BYTES_S", 1)
    store.save_lookup("/m/b.mkv", {"ids": {}})
    real = store._write_text
    monkeypatch.setattr(store, "_write_text", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    service_mod.Service(store)._save_matches()  # says so, and goes on
    monkeypatch.setattr(store, "_write_text", real)
    store.flush_lookups()
    assert set(Store(tmp_path).lookups()) == {"/m/a.mkv", "/m/b.mkv"}


def test_what_the_library_says_while_names_are_looked_up(tmp_path):
    service = service_mod.Service(Store(tmp_path))
    items = [PlexItem(str(i), "Film", None, "movie", [f"/m/{i}.mkv"], source="files") for i in range(3)]
    service._lookup_todo = [{"path": "/m/1.mkv"}, {"path": "/m/2.mkv"}]
    service.store.save_lookup("/m/0.mkv", {"ids": {}})
    assert [service.lookup_state(i) for i in items] == ["not-found", "searching", "searching"]
    service._lookup_todo.pop(0)
    service.store.save_lookup("/m/1.mkv", {"ids": {}})
    assert [service.lookup_state(i) for i in items] == ["not-found", "not-found", "searching"]


def test_a_double_episode_matched_by_name_brings_its_second_episode_along(tmp_path):
    show = tmp_path / "media" / "Some Show" / "Season 1"
    show.mkdir(parents=True)
    video = show / "Some Show - S01E01-E02.mkv"
    video.write_bytes(b"1")
    store = Store(tmp_path / "config")
    store.update_settings(media_folders=[str(tmp_path / "media")])
    service = service_mod.Service(store)
    service._queue_lookups = lambda todo: None
    service.scan()
    assert len(service.items) == 2 and not any(i.track_key for i in service.items.values())
    service._apply_lookup(str(video), {"ids": {"imdb": "tt1234567"}, "title": "Some Show", "by": "name", "at": 1.0}, None)
    assert sorted(i.track_key for i in service.items.values()) == ["tv/tt1234567/s01e01", "tv/tt1234567/s01e02"]


def test_subtitles_in_a_folder_of_thousands_ask_about_few_files(tmp_path, monkeypatch):
    for i in range(300):
        (tmp_path / f"Film {i}.mkv").write_bytes(b"1")
        (tmp_path / f"Film {i}.en.SRT").write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n")
    asked = []
    real = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda self, **k: (asked.append(self), real(self, **k))[1])
    assert [p.name for p in media.sidecar_candidates(tmp_path / "Film 7.mkv")] == ["Film 7.en.SRT"]
    assert len(asked) < 5


def test_whose_subtitles_they_are_is_still_told_right(tmp_path):
    def names(video, ext="srt"):
        return [p.name for p in media.sidecar_candidates(tmp_path / video, ext)]
    for f in ("Alien.mkv", "Alien.Director.mkv", "Alien [1979].mkv"):
        (tmp_path / f).write_bytes(b"1")
    for f in ("Alien.en.srt", "Alien.Director.en.srt", "Alien [1979].en.srt", "Aliens.en.srt"):
        (tmp_path / f).write_text("x")
    assert names("Alien.mkv") == ["Alien.en.srt"]
    assert names("Alien.Director.mkv") == ["Alien.Director.en.srt"]
    assert names("Alien [1979].mkv") == ["Alien [1979].en.srt"]
    # A shared Subs folder is one film's when it is alone in the folder. A folder with a video's name is no video.
    lone = tmp_path / "lone"
    (lone / "Subs").mkdir(parents=True)
    (lone / "Heat.mkv").write_bytes(b"1")
    (lone / "Extra.mkv").mkdir()
    (lone / "._Heat 2.mkv").write_bytes(b"1")
    (lone / "Subs" / "2_English.en.srt").write_text("x")
    assert names("lone/Heat.mkv") == ["2_English.en.srt"]
    (lone / "Heat 2.mkv").write_bytes(b"1")
    assert names("lone/Heat.mkv") == []
    assert names("gone/Heat.mkv") == []


def test_reading_ahead_rests_when_there_is_nothing_ahead_and_wakes_for_a_listed_title(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.update_settings(community_url="https://example.org/facts")
    service = service_mod.Service(store)
    service.items = {str(i): PlexItem(str(i), f"F{i}", 2000, "movie", [], imdb=f"tt{i:07}") for i in range(400)}
    service._index["https://example.org/facts"] = (time.time(), frozenset({"movies/tt0000300"}))
    read, looked = [], []
    monkeypatch.setattr(service, "_read_one_ahead", read.append)
    real = service.queue.next
    monkeypatch.setattr(service.queue, "next", lambda n: (looked.append(1), real(n))[1])
    for k in service.items:
        service._triggers[k] = "bulk"
        service.queue.put(k)
    while not service.queue.empty():
        service._read_ahead(service.queue.get())
    assert set(read) == {"movies/tt0000300"}
    assert len(looked) < 250  # not once for each of the 400 (the last hundred are few enough to look at)


def test_a_job_that_starts_while_it_is_still_being_queued_reads_ahead_all_the_same(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.update_settings(community_url="https://example.org/facts")
    service = service_mod.Service(store)
    service.items = {str(i): PlexItem(str(i), f"F{i}", 2000, "movie", [], imdb=f"tt{i:07}") for i in range(4)}
    service._index["https://example.org/facts"] = (time.time(), frozenset(i.track_key for i in service.items.values()))
    read = []
    monkeypatch.setattr(service, "_read_one_ahead", read.append)
    service._triggers = dict.fromkeys(service.items, "bulk")
    service._read_ahead("0")  # the first title, before the others are in the queue
    for k in "123":
        service.queue.put(k)
    service._read_ahead(service.queue.get())
    assert set(read) == {"movies/tt0000002", "movies/tt0000003"}


def test_the_first_library_page_works_out_each_row_once(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from factrack.web.app import create_app
    store = Store(tmp_path)
    store.update_settings(setup_complete=True)
    service = service_mod.Service(store)
    service.items = {str(i): PlexItem(str(i), f"F{i}", 2000, "movie", [], imdb=f"tt{i:07}") for i in range(20)}
    service.index_loaded = True
    made = []
    real = service.library_row
    monkeypatch.setattr(service, "library_row", lambda it: (made.append(it.rating_key), real(it))[1])
    got = TestClient(create_app(store, service, background=False)).get(
        "/api/ui/items", params={"compact": True, "include_quality": False, "since": ""}).json()
    assert len(got["items"]) == 20 and got["mark"] and len(made) == 20


def _jpeg(width, height, sof=b"\xff\xc0"):
    return (b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + sof + b"\x00\x11\x08"
            + height.to_bytes(2, "big") + width.to_bytes(2, "big") + b"\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01")


@pytest.mark.parametrize("width, asked", [(300, []), (899, []), (900, ["-lowres", "1"]), (2000, ["-lowres", "2"]),
                                          (6000, ["-lowres", "3"])])
def test_large_posters_are_read_at_a_fraction_of_their_size(width, asked):
    assert posters._fraction(_jpeg(width, width * 3 // 2)) == asked
    assert posters._fraction(_jpeg(width, width * 3 // 2, b"\xff\xc2")) == asked


@pytest.mark.parametrize("data", [b"", b"\xff\xd8", b"\xff\xd8\xff", b"\xff\xd8\xff\xe0\x00\x00" * 9, b"\x89PNG\r\n\x1a\n" + b"0" * 40,
                                  b"\xff\xd8\xff\xe0\xff\xff" + b"\0" * 20])
def test_a_picture_without_a_readable_width_is_read_whole(data):
    assert posters._fraction(data) == []


def test_a_shrunk_poster_keeps_its_colours(tmp_path):
    """The image's own small ffmpeg scrambled them. This one may not, so what it is asked is checked as well."""
    asked = []
    real = subprocess.run
    picture = tmp_path / "poster.jpg"
    real(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=1200x1800:d=1:r=1,noise=alls=40:allf=t",
          "-frames:v", "1", "-q:v", "2", str(picture)], check=True)
    assert picture.stat().st_size > 100_000
    posters.subprocess.run, keep = lambda cmd, **k: (asked.append(cmd), real(cmd, **k))[1], posters.subprocess.run
    try:
        small = posters._small(picture)
    finally:
        posters.subprocess.run = keep
    assert small and posters._jpeg_width(small) == posters.WIDTH
    assert "bitexact" in " ".join(asked[0])
    raw = real(["ffmpeg", "-v", "error", "-i", "pipe:0", "-vf", "scale=1:1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"],
               input=small, capture_output=True, check=True).stdout
    assert raw[0] > 180 and raw[1] < 60 and raw[2] < 60


def test_a_subtitle_file_with_a_stray_time_far_off_is_no_burden():
    """A last line at 99:59:59 would have been two thousand empty stretches."""
    lines = [40_000 + 4_000 * i + (i * i) % 1_700 for i in range(600)]
    fit = linetimes.fit_times([*lines, 359_999_000], [t + 5_000 for t in lines])
    assert fit and abs(linetimes.moved_by(fit, lines[300]) - 5_000) <= 300
