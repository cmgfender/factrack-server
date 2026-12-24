"""Jellyfin renumbers a title's tracks when a file appears beside it, so new files wait for whoever has it open. No
network."""

import httpx
import pytest

from factrack import service as service_module
from factrack.service import WAITS_FOR_VIEWER
from tests.test_track_names import BOTH, FACTS, home  # noqa: F401 - a fixture


@pytest.fixture
def cinema(home, monkeypatch):  # noqa: F811
    service, use, files, video = home
    playing = []

    def answer(request):
        assert request.url.path == "/Sessions"
        if playing == ["down"]:
            raise httpx.ConnectError("off")
        return httpx.Response(200, json=[{"Id": "s0"}, *({"Id": "s", "NowPlayingItem": p} for p in playing)])
    service.media_transport = httpx.MockTransport(answer)
    service.store.update_settings(jellyfin_url="http://tower:8096", jellyfin_token="t", jellyfin_user_id="u",
                                  jellyfin_libraries=["l"])
    monkeypatch.setattr(service_module, "SESSIONS_S", 0)
    return service, use, files, video, playing


@pytest.mark.parametrize("now", [{"Id": "1"}, {"Id": "another-version", "Path": "THE VIDEO"}])
def test_new_files_wait_until_nobody_has_it_open(cinema, now):
    service, use, files, video, playing = cinema
    playing.append({k: str(video) if v == "THE VIDEO" else v for k, v in now.items()})
    st = use("jellyfin")
    assert st["message"] == WAITS_FOR_VIEWER and st["status"] == "new" and not files()
    assert service.after_viewing() == []
    playing.clear()
    assert service.after_viewing() == ["jellyfin-1"] and service._triggers == {"jellyfin-1": "community"}
    service.check_community("jellyfin-1")
    assert files() == {FACTS, BOTH} and service.store.get_state("jellyfin-1")["status"] == "ready"
    assert service.after_viewing() == []


def test_written_again_in_place_while_someone_watches(cinema):
    service, use, files, video, playing = cinema
    use("jellyfin")
    playing.append({"Id": "1"})
    before = video.with_name(FACTS).read_bytes()
    service.store.update_settings(sub_prefix="* ")
    assert service.rerender_all() == 1 and video.with_name(FACTS).read_bytes() != before


def test_a_track_added_or_taken_away_waits_too(cinema):
    service, use, files, video, playing = cinema
    use("jellyfin")
    playing.append({"Id": "1"})
    service.store.update_settings(sub_combined=False)
    assert service.rerender_all() == 0 and files() == {FACTS, BOTH}
    assert service.store.get_state("jellyfin-1")["status"] == "ready"
    playing.clear()
    assert service.after_viewing() == ["jellyfin-1"]
    service.check_community("jellyfin-1")
    assert files() == {FACTS}


def test_someone_elses_film_a_server_that_is_off_and_other_apps_hold_nothing_up(cinema):
    service, use, files, video, playing = cinema
    playing.append({"Id": "2", "Path": "/media/Other.mkv"})
    assert use("jellyfin")["status"] == "ready"
    for name in (FACTS, BOTH):
        video.with_name(name).unlink()
    playing[:] = ["down"]
    assert use("jellyfin")["status"] == "ready"
    playing[:] = [{"Id": "1"}]
    assert use("emby")["status"] == "ready"  # (its transport would fail the test if Emby were asked)
