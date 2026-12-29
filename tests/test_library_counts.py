"""Jellyfin and Emby lists that don't add up: a count that is wrong for good, and titles that move between pages."""
import httpx
import pytest

from factrack import jellyfin as jf


@pytest.fixture(autouse=True)
def small_pages(monkeypatch):
    monkeypatch.setattr(jf, "PAGE", 5)
    monkeypatch.setattr(jf, "READ_AGAIN_S", 0)


def server(kind, answer):
    """answer(read, start) -> (rows, total); `read` counts how often the list was begun"""
    reads = [0]

    def get(req):
        start = int(req.url.params["StartIndex"])
        reads[0] += start == 0
        rows, total = answer(reads[0], start)
        return httpx.Response(200, json={"Items": rows, **({} if total is None else {"TotalRecordCount": total})})
    srv = jf.MediaServer(kind, "http://media.test", "t", "me", transport=httpx.MockTransport(get))
    srv.reads = reads
    return srv


def ids(rows):
    return [r["Id"] for r in rows]


@pytest.mark.parametrize("kind", jf.KINDS)
def test_a_count_that_is_always_too_high_doesnt_cost_the_library(kind):
    films = [{"Id": f"f{i}"} for i in range(12)]
    srv = server(kind, lambda read, start: (films[start:start + 5], 15))
    assert ids(srv._all()) == ids(films)
    assert srv.reads == [2]  # the same twice is an answer


@pytest.mark.parametrize("kind", jf.KINDS)
def test_a_title_listed_twice_or_without_an_id_costs_only_itself(kind):
    films = [{"Id": f"f{i}"} for i in range(8)]
    films[4:4] = [{"Id": "f0"}, {"Name": "no id"}, None]
    srv = server(kind, lambda read, start: (films[start:start + 5], len(films)))
    assert ids(srv._all()) == [f"f{i}" for i in range(8)]


@pytest.mark.parametrize("kind", jf.KINDS)
def test_titles_that_move_while_the_server_is_still_adding_them(kind):
    def answer(read, start):
        films = [{"Id": f"f{i:02}"} for i in range(10 + read)]
        if start and read < 3:  # one was added in front of the second page: its first row was on the first page already
            return films[start - 1:start + 4], len(films)
        return films[start:start + 5], len(films)
    assert sorted(ids(server(kind, answer)._all())) == [f"f{i:02}" for i in range(13)]


def test_a_list_that_never_settles_is_all_that_was_seen():
    def answer(read, start):
        films = [{"Id": f"f{i:02}"} for i in range(9 + read) if i != read]  # each read misses another one
        return films[start:start + 5], 9 + read
    assert sorted(ids(server("jellyfin", answer)._all())) == [f"f{i:02}" for i in range(12)]


def test_a_server_that_ignores_the_page_asked_for_is_not_asked_for_ever():
    films = [{"Id": f"f{i}"} for i in range(5)]
    assert ids(server("emby", lambda read, start: (films, None))._all()) == ids(films)


def test_half_a_list_is_refused():
    films = [{"Id": f"f{i}"} for i in range(20)]
    with pytest.raises(jf.MediaServerError, match="listed only 5 of 20 titles"):
        server("jellyfin", lambda read, start: (films[:5] if not start else [], 20))._all()
