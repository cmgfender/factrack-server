"""Jellyfin and Emby show a word before the language code as the track's name, so ours is called Factrack there. No
network."""

import pytest

from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import Service

NOTE = {"id": "n1", "start_ms": 5000, "duration_ms": 8000, "lang": "en", "text": "A fact.", "category": "production",
        "anchor": {"text": "Hello there, friend.", "cue_start_ms": 5000}, "origin": "human", "reviewed": True,
        "sources": [{"name": "S", "url": "https://example.org/a", "quote": "A fact."}]}
FACTS, BOTH = "Film.Factrack.zxx.srt", "Film.Subtitles + Factrack.mis.srt"


@pytest.fixture
def home(tmp_path):
    video = tmp_path / "media" / "Film.mkv"
    video.parent.mkdir()
    video.write_bytes(b"0" * 2000)
    video.with_name("Film.en.srt").write_text("1\n00:00:05,000 --> 00:00:07,000\nHello there, friend.\n")
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, community_enabled=False)
    store.save_track("movies/tt1", {"title": "Film", "ids": {"imdb": "tt1"}, "official": ["n1"], "notes": [NOTE]})
    service = Service(store)
    service._ensure_worker = lambda: None
    service.refresh_in_app = lambda item: True

    def use(source):
        key = "1" if source == "plex" else f"{source}-1"
        service.items = {key: PlexItem(key, "Film", 2020, "movie", [str(video)], imdb="tt1", source=source)}
        return service.process(key)

    def files():
        return {p.name for p in video.parent.glob("*.srt")} - {"Film.en.srt"}
    return service, use, files, video


def test_named_in_jellyfin_and_emby(home):
    _, use, files, _ = home
    for source in ("jellyfin", "emby"):
        assert use(source)["status"] == "ready"
        assert files() == {FACTS, BOTH}
    assert use("plex")["status"] == "ready"  # moved to another media server: one set of files, under its names
    assert files() == {"Film.zxx.srt", "Film.mis.srt"}


def test_facts_come_before_the_whole_dialogue():
    # Jellyfin's default settings turn on the first subtitle file by itself: never the film's captions nobody asked for
    assert sorted([FACTS, BOTH]) == [FACTS, BOTH] and sorted([FACTS.lower(), BOTH.lower()]) == [FACTS.lower(), BOTH.lower()]


def test_files_from_before_are_renamed_by_the_update(home, monkeypatch):
    service, use, files, _ = home
    with monkeypatch.context() as m:
        m.setattr(Service, "_track_codes", lambda self, *_: ("zxx", "mis"))
        use("jellyfin")
    assert files() == {"Film.zxx.srt", "Film.mis.srt"}
    service.rerender_all()
    assert files() == {FACTS, BOTH}


def test_the_update_renames_the_files_of_a_title_that_lost_its_subtitles(home, monkeypatch):
    """They were written again at the community's own times, or, once the title said it has no subtitles, deleted."""
    service, use, files, video = home
    for noticed in (False, True):
        video.with_name("Film.en.srt").write_text("1\n00:00:15,000 --> 00:00:17,000\nHello there, friend.\n")
        with monkeypatch.context() as m:
            m.setattr(Service, "_track_codes", lambda self, *_: ("zxx", "mis"))
            assert use("jellyfin")["status"] == "ready"
            before = video.with_name("Film.zxx.srt").read_text(encoding="utf-8")
            assert "00:00:15" in before
            video.with_name("Film.en.srt").unlink()
            if noticed:
                assert use("jellyfin")["status"] == "no-subs"
        service.rerender_all()
        assert files() == {FACTS, BOTH}
        assert video.with_name(FACTS).read_text(encoding="utf-8") == before
        service.drop_sidecars(service.items["jellyfin-1"])
        assert files() == set()


def test_the_update_renames_the_files_of_a_copy_that_lost_its_subtitles(home, monkeypatch):
    """Two copies of a film, and the first one's subtitles are gone: its facts keep their times under the new names."""
    service, _, files, video = home
    other = video.with_name("Film 4K.mkv")
    other.write_bytes(b"4" * 2000)
    service.items = {"jellyfin-1": PlexItem("jellyfin-1", "Film", 2020, "movie", [str(video), str(other)], imdb="tt1",
                                            source="jellyfin")}
    for v, second in ((video, 15), (other, 25)):
        v.with_name(f"{v.stem}.en.srt").write_text(f"1\n00:00:{second},000 --> 00:00:{second + 2},000\nHello there, friend.\n")
    with monkeypatch.context() as m:
        m.setattr(Service, "_track_codes", lambda self, *_: ("zxx", "mis"))
        assert service.process("jellyfin-1")["status"] == "ready"
    before = video.with_name("Film.zxx.srt").read_text(encoding="utf-8")
    assert "00:00:15" in before
    video.with_name("Film.en.srt").unlink()
    service.rerender_all()
    assert files() == {FACTS, BOTH, "Film 4K.en.srt", *(n.replace("Film.", "Film 4K.") for n in (FACTS, BOTH))}
    assert video.with_name(FACTS).read_text(encoding="utf-8") == before
    assert "00:00:25" in other.with_name("Film 4K.Factrack.zxx.srt").read_text(encoding="utf-8")
    assert service.store.get_state("jellyfin-1")["status"] == "ready"


def test_an_edited_old_file_stays_the_only_one(home, monkeypatch):
    service, use, files, video = home
    with monkeypatch.context() as m:
        m.setattr(Service, "_track_codes", lambda self, *_: ("zxx", "mis"))
        use("jellyfin")
    mine = video.with_name("Film.zxx.srt")
    mine.write_text(mine.read_text().replace("A fact.", "My own words."))
    assert "edited by hand" in use("jellyfin")["message"]
    assert FACTS not in files() and "My own words." in mine.read_text()
    service.unedit("jellyfin-1")
    assert files() == {FACTS, BOTH}


def test_removed_with_the_title_and_when_switched_off(home):
    service, use, files, video = home
    use("jellyfin")
    service.store.update_settings(sub_combined=False)
    service.rerender_all()
    assert files() == {FACTS}
    service.drop_sidecars(service.items["jellyfin-1"])
    assert files() == set()


@pytest.mark.parametrize("room, wanted", [(255 - 29, "both named"), (255 - 17, "facts named"), (255 - 8, "plain")])
def test_a_long_name_leaves_out_the_track_name_that_does_not_fit(home, room, wanted):
    """0.6.1's shorter names still fitted beside such a video. With the new ones the title showed an error."""
    service, _, _, video = home
    film = video.with_name("影" * (room // 3) + "x" * (room % 3) + ".mkv")
    video.rename(film)
    video.with_name("Film.en.srt").rename(film.with_suffix(".en.srt"))
    service.items = {"jellyfin-1": PlexItem("jellyfin-1", "Film", 2020, "movie", [str(film)], imdb="tt1", source="jellyfin")}
    codes = {"both named": (".Factrack.zxx.srt", ".Subtitles + Factrack.mis.srt"),
             "facts named": (".Factrack.zxx.srt", ".mis.srt"), "plain": (".zxx.srt", ".mis.srt")}[wanted]
    names = {film.stem + c for c in codes}
    here = lambda: {p.name for p in film.parent.glob("*.srt")} - {film.stem + ".en.srt"}  # noqa: E731
    for _ in range(2):
        assert service.process("jellyfin-1")["status"] == "ready" and here() == names
        service._retire_old_files(service.items["jellyfin-1"])
        service.rerender_all()
        assert here() == names


def test_a_folder_that_takes_only_short_names(home, monkeypatch):
    service, use, files, video = home
    film = video.with_name("F" * 120 + ".mkv")
    video.rename(film)
    video.with_name("Film.en.srt").rename(film.with_suffix(".en.srt"))
    service.items = {"emby-1": PlexItem("emby-1", "Film", 2020, "movie", [str(film)], imdb="tt1", source="emby")}
    monkeypatch.setattr("factrack.service.os.pathconf", lambda folder, what: 143)
    assert service.process("emby-1")["status"] == "ready"
    assert files() - {film.stem + ".en.srt"} == {film.stem + ".Factrack.zxx.srt", film.stem + ".mis.srt"}
