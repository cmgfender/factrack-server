"""The Kodi add-on's own choices (integrations/kodi): which title plays and which subtitle file times its facts.
Kodi isn't needed; the Factrack library the add-on is built with stands in as this server's own copy of it."""

import importlib
import sys
import types
from pathlib import Path

import pytest

from factrack import client

ADDON = Path(__file__).parent.parent / "integrations/kodi/service.factrack"


@pytest.fixture(scope="module")
def title():
    package = types.ModuleType("kodi_lib")
    package.__path__ = [str(ADDON / "resources/lib")]
    sys.modules["kodi_lib"], sys.modules["kodi_lib.factrack_client"] = package, client
    yield importlib.import_module("kodi_lib.title")
    for name in [n for n in sys.modules if n.startswith("kodi_lib")]:
        del sys.modules[name]


def test_kodis_library_says_which_title_before_the_files_name(title):
    assert title.which("/x/a.mkv", "movie", "tt0133093") == {"imdb": "tt0133093", "season": None, "episode": None}
    assert title.which("/x/a.mkv", "episode", "tt9999999", "tt0903747", 2, 5) == {"imdb": "tt0903747", "season": 2, "episode": 5}
    assert title.which("/films/The Matrix (1999) [imdbid-tt0133093]/The Matrix (1999).mkv")["imdb"] == "tt0133093"
    assert title.which("/films/The Matrix (1999)/The Matrix (1999).mkv", "movie", "12345") is None  # a name alone isn't enough
    assert title.which("/x/a.mkv", "movie", "", nfo="<movie><uniqueid type='imdb'>tt0133093</uniqueid></movie>")["imdb"] == "tt0133093"
    assert title.which("plugin://x/?id=1", "", "") is None


def test_the_subtitles_that_time_the_facts(title):
    names = ["Film.mkv", "Film.zxx.srt", "Film.mis.srt", "Film.Factrack.zxx.srt", "Film.fr.srt", "Film.en.forced.srt",
             "Film.en.srt", "Film.eng.sdh.srt", "Other.en.srt", "Film.nfo", "Film.en.ass"]
    assert title.dialogue_file("Film.mkv", names) == "Film.en.srt"
    assert title.dialogue_file("Film.mkv", ["Film.fr.srt", "Film.zxx.srt"]) == "Film.fr.srt"
    assert title.dialogue_file("Film.mkv", ["Film.zxx.srt", "Film.Factrack.zxx.srt", "film.MIS.srt"]) is None
    assert title.dialogue_file("Film.mkv", []) is None
    assert title.dialogue_file("Alien.mkv", ["Alien 3.en.srt", "Aliens.en.srt", "Alien-trailer.srt"]) is None
    assert title.dialogue_file("Alien.mkv", ["Alien 3.srt", "Alien.English.srt"]) == "Alien.English.srt"


def test_the_fact_on_screen(title):
    notes = [{"id": "a", "start_ms": 1000, "duration_ms": 500}, {"id": "b", "start_ms": 1400, "duration_ms": 500}]
    at = lambda ms: (title.showing(notes, ms) or {}).get("id")  # noqa: E731
    assert [at(999), at(1000), at(1450), at(1899), at(1900)] == [None, "a", "b", "b", None]


def test_the_addon_is_whole():
    import xml.etree.ElementTree as ET
    addon = ET.parse(ADDON / "addon.xml").getroot()
    assert addon.get("id") == "service.factrack" and (ADDON / addon.find("extension[@point='xbmc.service']").get("library")).is_file()
    used = set(__import__("re").findall(r'label="(\d+)"|help="(\d+)"|<heading>(\d+)<|getLocalizedString\((\d+)\)',
                                        (ADDON / "resources/settings.xml").read_text() + (ADDON / "service.py").read_text()))
    words = (ADDON / "resources/language/resource.language.en_gb/strings.po").read_text()
    for number in {n for group in used for n in group if n}:
        assert f'msgctxt "#{number}"' in words, number
    compile((ADDON / "service.py").read_text(), "service.py", "exec")
