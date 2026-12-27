"""Behaviour that could be broken without any test failing, found by breaking the code one spot at a time."""

import httpx
import pytest

from factrack import sources
from test_leftovers import Home


@pytest.fixture
def home(tmp_path):
    return Home(tmp_path)


def test_an_error_page_with_data_in_it_is_no_answer():
    """Wikipedia's error pages are JSON as well: one without the word "error" read as "there is no article"."""
    client = httpx.Client(transport=httpx.MockTransport(lambda q: httpx.Response(503, json={"batchcomplete": True})))
    with pytest.raises(sources.NoAnswer):
        sources.wikipedia_title_for_imdb(client, "tt0000001")


@pytest.mark.parametrize("extra", [["me/facts"], [{"repo": 5}], [{"url": ["https://example.org"]}], [{"name": {"a": 1}}]])
def test_more_repositories_that_make_no_sense_are_refused(home, extra):
    r = home.c.post("/api/ui/settings", json={"community_extra": extra})
    assert r.status_code == 400 and "list of repositories" in r.text
    assert home.store.settings.community_extra == []


@pytest.mark.parametrize("ai_when, asked", [("new", ["no-subs"]), ("play", ["no-subs", "new", "missing"])])
def test_pressing_play_looks_again_only_where_it_can_help(home, ai_when, asked):
    """Subtitles picked in the player are looked for whatever the AI may do; the AI writes on play only when told to."""
    home.store.update_settings(ai_when=ai_when)
    key, tried = next(k for k, i in home.svc.items.items() if i.title == "Film 1"), []
    home.svc.enqueue = lambda k, trigger="manual", **_: tried.append((k, trigger))
    for status in ("no-subs", "new", "missing", "ready", "empty", "error"):
        home.store.set_state(key, status=status)
        tried.clear()
        r = home.c.post(f"/api/v1/plex/webhook?key={home.store.settings.webhook_key}",
                        data={"payload": '{"event": "media.play", "Metadata": {"ratingKey": "%s"}}' % key})
        assert r.json() == {"ok": True}
        assert tried == ([(key, "play")] if status in asked else []), status


def test_the_episode_picked_is_found_in_its_own_file(home):
    """Another show with an episode of the same number doesn't take its place."""
    for name, eps in (("Another Show {tvdb-2}", "S02E06"), ("The Show {tvdb-1}", "S01E01-E02")):
        (home.media / name).mkdir()
        (home.media / name / f"{name.split(' {')[0]} - {eps}.mkv").write_bytes(b"video")
    home.svc.scan()
    second = next(k for k, i in home.svc.items.items() if i.kind == "episode" and i.episode == 2)
    r = home.c.post(f"/api/ui/items/{second}/match", json={"imdb": "tt0000009", "season": 2, "episode": 6})
    assert r.status_code == 200 and r.json()["track_key"] == "tv/tt0000009/s02e06"
    assert "The Show" in home.svc.items[r.json()["rating_key"]].files[0]


def test_two_copies_of_a_film_tell_each_other_once(home):
    """The same film as two titles: an edit on one reaches the other, and then nothing is left to do."""
    copy = home.media / "4K" / "Film 1 (2001) {imdb-tt0000001}"
    copy.mkdir(parents=True)
    (copy / "Film 1.mkv").write_bytes(b"video 4K")
    (copy / "Film 1.en.srt").write_bytes(home.film(1).with_name("Film 1.en.srt").read_bytes())
    home.svc.scan()
    keys = [k for k, i in home.svc.items.items() if i.track_key == "movies/tt0000001"]
    for k in keys:
        home.svc.enqueue(k, "community")
    home.idle()
    assert len(keys) == 2 and len(home.srt()) == 6
    published, publish = [], home.svc.publish
    home.svc.publish = lambda k, *a, **kw: published.append(k) or publish(k, *a, **kw)
    note = dict(home.repo.bundles["movies/tt0000001"]["notes"][0], text="Written here.")
    home.store.save_track("movies/tt0000001", dict(home.repo.bundles["movies/tt0000001"], notes=[note], official=[note["id"]]))
    home.svc.enqueue(keys[0], "community")
    home.idle()
    assert [("Written here." in p.read_text()) for p in home.media.rglob("Film 1.zxx.srt")] == [True, True]
    assert sorted(published) == sorted(keys)  # (once each: they don't go on telling each other)
