import json
from pathlib import Path

from factrack.cli import sidecar_path
from factrack.generate import contains_fuzzy, find_cue, generate_notes
from factrack.sources import Source, number_sources
from factrack.srt import parse_srt, read_srt
from factrack.track import build_track, track_to_srt

SAMPLE = Path(__file__).parent.parent / "examples" / "sample.en.srt"
SOURCE_TEXT = (
    "The film was shot at a real lighthouse on the Maine coast in 1993. "
    "The map prop was painted by the director's sister. "
    "Reviewers praised the storm sequence."
)


class FakeLLM:
    """Plays back canned replies so the pipeline can be tested offline."""

    model = "fake"

    def __init__(self, notes, verdicts):
        self.replies = [json.dumps({"notes": notes}), json.dumps({"results": verdicts})]
        self.calls = []

    def complete(self, system, user):
        self.calls.append(user)
        return "Here you go:\n```json\n" + self.replies.pop(0) + "\n```"


def test_parse_srt_strips_tags_and_times():
    cues = read_srt(SAMPLE)
    assert len(cues) == 4
    assert cues[1].text == "The storm rolled in at dusk."
    assert cues[1].start_ms == 90_000 and cues[1].end_ms == 93_500


def test_fuzzy_quote_matching():
    assert contains_fuzzy("Light the lamp before the ship arrives!", "light the lamp before")
    assert contains_fuzzy("I always knew the old map was a fake.", "I always knew the old map was fake")
    assert not contains_fuzzy("Welcome to the lighthouse, keeper.", "the treasure is buried here")


def test_find_cue_searches_nearby():
    cues = read_srt(SAMPLE)
    assert find_cue(cues, 2, "old map was a fake").index == 4  # model was off by two
    assert find_cue(cues, 1, "not in the film") is None


def test_pipeline_rejects_bad_notes():
    cues = read_srt(SAMPLE)
    sources = number_sources([Source("", "Wikipedia: Test", "https://example.org", SOURCE_TEXT)])
    notes = [
        {"cue": 1, "quote": "Welcome to the lighthouse", "text": "That lighthouse is real, on the Maine coast.",
         "source": "S1", "evidence": "The film was shot at a real lighthouse on the Maine coast in 1993."},
        {"cue": 4, "quote": "old map was a fake", "text": "The director's sister painted this map.",
         "source": "S1", "evidence": "The map prop was painted by the director's sister."},
        {"cue": 3, "quote": "Light the lamp", "text": "The lamp was borrowed from a museum.",
         "source": "S1", "evidence": "The lamp was borrowed from the Smithsonian."},  # invented evidence
        {"cue": 2, "quote": "a line nobody says", "text": "Storm scene was praised.",
         "source": "S1", "evidence": "Reviewers praised the storm sequence."},  # bad anchor
        {"cue": 2, "quote": "storm rolled in", "text": "This storm cost $10 million.",
         "source": "S1", "evidence": "Reviewers praised the storm sequence."},  # fails fact-check
    ]
    verdicts = [
        {"id": "n01", "supported": True},
        {"id": "n02", "supported": True},
        {"id": "n05", "supported": False, "reason": "cost not mentioned"},
    ]
    llm = FakeLLM(notes, verdicts)
    accepted, rejected = generate_notes(llm, "Test", cues, sources, min_gap_ms=30_000, log=lambda *_: None)

    assert [n.id for n in accepted] == ["n01", "n02"]
    reasons = {n.id: n.rejected for n in rejected}
    assert "evidence not found" in reasons["n03"]
    assert "quote not found" in reasons["n04"]
    assert "fact-check failed" in reasons["n05"]
    assert accepted[1].start_ms == 300_000


def test_track_round_trip(tmp_path):
    cues = read_srt(SAMPLE)
    sources = number_sources([Source("", "Wikipedia: Test", "https://example.org", SOURCE_TEXT)])
    llm = FakeLLM(
        [{"cue": 1, "quote": "lighthouse", "text": "Real lighthouse in Maine.", "source": "S1",
          "evidence": "shot at a real lighthouse on the Maine coast"}],
        [{"id": "n01", "supported": True}],
    )
    accepted, _ = generate_notes(llm, "Test", cues, sources, log=lambda *_: None)
    track = build_track(accepted, cues, "tt0000001", None, "Test", "fake")
    assert track["ids"] == {"imdb": "tt0000001"}
    assert track["notes"][0]["sources"][0]["url"] == "https://example.org"
    out = tmp_path / "t.zxx.srt"
    track_to_srt(track, out)
    srt = parse_srt(out.read_text(encoding="utf-8"))
    assert srt[0].start_ms == 5000 and "Real lighthouse" in srt[0].text


def test_sidecar_naming():
    assert sidecar_path(Path("/m/Movie (1994).en.srt"), "zxx").name == "Movie (1994).zxx.srt"
    assert sidecar_path(Path("/m/Movie (1994).eng.sdh.srt"), "zxx").name == "Movie (1994).zxx.srt"
    assert sidecar_path(Path("/m/Movie (1994).srt"), "zxx").name == "Movie (1994).zxx.srt"


def _note(i, start, line, cue_ms):
    return {"format": "factrack-note/0.2", "id": i, "start_ms": start, "duration_ms": 5000,
            "anchor": {"text": line, "cue_start_ms": cue_ms}, "lang": "en", "text": f"Note {i}.",
            "sources": [{"name": "x", "url": "https://example.org", "quote": "a quote long enough to count"}],
            "origin": "human", "reviewed": True}


def test_source_both_adds_community_notes_fitted_to_this_copy(tmp_path):
    from factrack.config import Store
    from factrack.service import Service
    from factrack.srt import Cue

    store = Store(tmp_path)
    svc = Service(store)
    lines = ["The storm rolled in at dusk tonight.", "Light the lamp before the ship arrives.",
             "Nobody has kept this light for years."]
    # The community timed its notes on a copy 12 s shorter at the start than this server's copy.
    community = {"format": "factrack-bundle/0.2", "title": "T", "ids": {"imdb": "tt1"},
                 "reference": {"runtime_ms": 1_000_000}, "license": "CC-BY-SA-4.0",
                 "official": ["c1", "c2"],
                 "notes": [_note("c1", 100_000, lines[0], 100_000), _note("c2", 400_000, lines[2], 400_000)]}
    own = dict(community, reference={"runtime_ms": 1_012_000}, official=["mine"],
               notes=[_note("mine", 252_000, lines[1], 252_000)])
    store.save_track("movies/tt1", own)
    svc.fetch_community = lambda key, url=None: community
    cues = [Cue(1, 112_000, 115_000, lines[0]), Cue(2, 252_000, 255_000, lines[1]),
            Cue(3, 412_000, 415_000, lines[2]), Cue(4, 1_010_000, 1_012_000, "The end of the film, at last.")]

    assert [n["id"] for n in svc.bundle_for("movies/tt1", "server", cues)["notes"]] == ["mine"]
    assert svc.bundle_for("movies/tt1", "community", cues) == community
    both = svc.bundle_for("movies/tt1", "both", cues)
    assert both["official"] == ["mine", "c1", "c2"]
    assert {n["id"]: n["start_ms"] for n in both["notes"]} == {"mine": 252_000, "c1": 112_000, "c2": 412_000}
    # Without this copy's dialogue the community times can't be trusted, so nothing is added.
    assert [n["id"] for n in svc.bundle_for("movies/tt1", "both", [])["notes"]] == ["mine"]


def test_several_note_repositories_are_merged_and_fitted(tmp_path):
    from factrack.config import Store
    from factrack.service import Service
    from factrack.srt import Cue

    store = Store(tmp_path)
    svc = Service(store)
    lines = ["The storm rolled in at dusk tonight.", "Light the lamp before the ship arrives.",
             "Nobody has kept this light for years."]
    cues = [Cue(1, 112_000, 115_000, lines[0]), Cue(2, 252_000, 255_000, lines[1]),
            Cue(3, 412_000, 415_000, lines[2]), Cue(4, 1_010_000, 1_012_000, "The end of the film, at last.")]
    base = {"format": "factrack-bundle/0.2", "title": "T", "ids": {"imdb": "tt1"}, "license": "CC-BY-SA-4.0"}
    # The default repository timed on a copy 12 s shorter; a friend's repository timed on this very copy.
    default = dict(base, reference={"runtime_ms": 1_000_000}, official=["c1"],
                   notes=[_note("c1", 100_000, lines[0], 100_000)])
    friend = dict(base, reference={"runtime_ms": 1_012_000}, official=["f1", "c1"],
                  notes=[_note("f1", 412_000, lines[2], 412_000), _note("c1", 999_000, lines[0], 999_000)])
    repos = {"https://raw.githubusercontent.com/cmgfender/factrack/dist": default,
             "https://example.org/friend": friend}
    svc.fetch_community = lambda key, url=None: repos.get(url)
    store.update_settings(community_extra=[{"name": "Friend", "url": "https://example.org/friend", "enabled": True}])

    assert [name for name, _ in svc.community_sources()] == ["cmgfender/factrack", "Friend"]
    merged = svc.bundle_for("movies/tt1", "community", cues)
    # The default repository wins a duplicate id, and every note lands on this copy's times.
    assert {n["id"]: n["start_ms"] for n in merged["notes"]} == {"c1": 112_000, "f1": 412_000}
    assert merged["official"] == ["c1", "f1"]

    # Switch the friend off: only the default repository is read.
    store.update_settings(community_extra=[{"name": "Friend", "url": "https://example.org/friend", "enabled": False}])
    svc._community.clear()
    assert svc.bundle_for("movies/tt1", "community", cues) == default

    # Make the friend the default and the old default an extra: the friend's notes and ranking now come first.
    store.update_settings(community_url="https://example.org/friend", community_repo="friend/notes",
                          community_extra=[{"name": "Old", "url": "https://raw.githubusercontent.com/cmgfender/factrack/dist"}])
    svc._community.clear()
    merged = svc.bundle_for("movies/tt1", "community", cues)
    assert merged["official"] == ["f1", "c1"]
    assert {n["id"]: n["start_ms"] for n in merged["notes"]} == {"f1": 412_000, "c1": 999_000}

    # This server's own notes stay exactly as saved, with every repository added after them.
    own = dict(base, reference={"runtime_ms": 1_012_000}, official=["mine"],
               notes=[_note("mine", 252_000, lines[1], 252_000)])
    store.save_track("movies/tt1", own)
    both = svc.bundle_for("movies/tt1", "both", cues)
    assert both["official"] == ["mine", "f1", "c1"]
    assert {n["id"]: n["start_ms"] for n in both["notes"]} == {"mine": 252_000, "f1": 412_000, "c1": 999_000}


def test_ai_runs_only_when_and_as_much_as_allowed(tmp_path):
    import time
    from factrack.config import Store
    from factrack.service import Service, _Metered

    store = Store(tmp_path)
    svc = Service(store)
    store.update_settings(ai_when="new", ai_daily_limit=2, ai_monthly_limit=3)
    assert svc.ai_permission("new") is None and svc.ai_permission("nightly") is None
    store.update_settings(ai_when="play")
    assert "plays it" in svc.ai_permission("new") and svc.ai_permission("play") is None
    store.update_settings(ai_when="ask")
    assert "Make notes" in svc.ai_permission("play") and "Make notes" in svc.ai_permission("nightly")
    assert svc.ai_permission("bulk") is None and svc.ai_permission("manual") is None

    store.update_settings(ai_when="new")
    for _ in range(2):
        store.add_usage(time=time.time(), key="1", title="A", calls=2, chars=4000, manual=False)
    store.add_usage(time=time.time(), key="2", title="B", calls=2, chars=4000, manual=True)  # by hand: not counted
    assert "daily limit" in svc.ai_permission("new") and "daily limit" in svc.ai_permission("bulk")
    assert svc.ai_permission("manual") is None  # one title you asked for always runs
    u = store.usage()
    assert (u["auto_today"], u["today"]["titles"], u["today"]["tokens"]) == (2, 3, 3000)
    store.update_settings(ai_daily_limit=0)
    store.add_usage(time=time.time() - 86400 * 1.5 if time.localtime().tm_mday > 2 else time.time(), key="3",
                    title="C", calls=1, chars=0, manual=False)
    assert "monthly limit" in svc.ai_permission("new")
    store.update_settings(ai_monthly_limit=0)
    assert svc.ai_permission("new") is None

    m = _Metered(type("L", (), {"model": "x", "complete": lambda self, s, u: "ok"})())
    m.complete("sys", "user")
    assert (m.calls, m.chars, m.model) == (1, 9, "x")


def test_webhook_for_a_whole_show_queues_its_new_episodes(tmp_path, monkeypatch):
    import json as _json
    from fastapi.testclient import TestClient
    from factrack.config import Store
    from factrack.plex import PlexItem
    from factrack.service import Service
    import factrack.web.app as appmod

    store = Store(tmp_path)
    svc = Service(store)
    eps = {str(k): PlexItem(str(k), f"Ep {k}", 2008, "episode", [], show_title="Breaking Bad", show_imdb="tt0903747",
                            season=1 + k // 10, episode=k % 10) for k in (1, 2, 11)}
    other = PlexItem("99", "Other", 2000, "movie", [], imdb="tt1")
    svc.scan = lambda: svc.items.update({**eps, "99": other}) or len(svc.items)
    queued = []
    svc.enqueue = lambda key, trigger="manual": queued.append((key, trigger))
    store.set_state("2", status="ready")
    monkeypatch.setattr(appmod.time, "sleep", lambda s: None)
    threads = []
    monkeypatch.setattr(appmod.threading, "Thread",
                        lambda target, args, daemon: threads.append((target, args)) or type("T", (), {"start": lambda self: None})())
    client = TestClient(appmod.create_app(store, svc, background=False))

    def hook(meta):
        queued.clear()
        threads.clear()
        client.post("/api/v1/plex/webhook", data={"payload": _json.dumps({"event": "library.new", "Metadata": meta})})
        for target, args in threads:
            target(*args)
        return sorted(queued)

    assert hook({"type": "show", "title": "Breaking Bad", "ratingKey": "500"}) == [("1", "new"), ("11", "new")]
    assert hook({"type": "season", "parentTitle": "Breaking Bad", "index": 2, "ratingKey": "501"}) == [("11", "new")]
    assert hook({"type": "movie", "ratingKey": "99"}) == [("99", "new")]


def test_episode_sources_never_pick_an_unrelated_article():
    import httpx
    from factrack.sources import episode_page

    def handler(hits):
        def h(request):
            q = request.url.params.get("srsearch", "")
            title = next((v for k, v in hits.items() if k in q), None)
            return httpx.Response(200, json={"query": {"search": [{"title": title}] if title else []}})
        return h

    c = httpx.Client(transport=httpx.MockTransport(handler({"Pilot (Breaking Bad": "Pilot (Breaking Bad)"})))
    assert episode_page(c, "Breaking Bad", "Pilot", 1, None) == "Pilot (Breaking Bad)"
    c = httpx.Client(transport=httpx.MockTransport(handler({"Grilled": "Grilled cheese", "season 2": "Breaking Bad season 2"})))
    assert episode_page(c, "Breaking Bad", "Grilled", 2, None) == "Breaking Bad season 2"
    c = httpx.Client(transport=httpx.MockTransport(handler({"Grilled": "Grilled cheese", "TV series": "Breaking Bad"})))
    assert episode_page(c, "Breaking Bad", "Grilled", None, None) == "Breaking Bad"


def test_community_bundles_are_read_tolerantly():
    from factrack.service import usable_bundle
    good = {"id": "a", "start_ms": 1000, "duration_ms": 5000, "text": "A fact.", "anchor": {"text": "Hi."},
            "a_field_from_the_future": {"x": 1}, "category": "a-category-from-the-future"}
    bad = {"id": "b", "start_ms": "soon", "duration_ms": 5000, "text": "Broken.", "anchor": {"text": "Hi."}}
    b = {"format": "factrack-bundle/0.3", "title": "T", "official": ["b", "a"], "notes": [good, bad], "new_top": 1}
    out = usable_bundle(b)
    assert [n["id"] for n in out["notes"]] == ["a"] and out["official"] == ["a"] and out["new_top"] == 1
    assert usable_bundle({"format": "factrack-bundle/1.0", "notes": [good]}) is None  # a breaking version
    assert usable_bundle({"format": "factrack-bundle/0.2", "notes": [bad]}) is None
    assert usable_bundle("not json object") is None


def test_ai_calls_survive_api_changes(monkeypatch):
    import anthropic
    import httpx
    import pytest
    from factrack.llm import AnthropicLLM

    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    seen = []

    class Msg:
        stop_reason = "end_turn"
        content = [type("B", (), {"type": "text", "text": "hi"})()]

    class Stream:
        def __init__(self, fail):
            self.fail = fail
        def __enter__(self):
            if self.fail:
                raise self.fail
            return self
        def __exit__(self, *a):
            return False
        def get_final_message(self):
            return Msg()

    def messages(fail_beta, fail_plain=None):
        class M:
            def __init__(self, beta):
                self.beta = beta
            def stream(self, **kw):
                seen.append(("beta" if self.beta else "plain", sorted(kw)))
                return Stream(fail_beta if self.beta else fail_plain)
        class C:
            def __init__(self, **kw):
                self.messages = M(False)
                self.beta = type("Beta", (), {"messages": M(True)})()
        return C

    bad = anthropic.BadRequestError("betas not supported", response=httpx.Response(400, request=req), body=None)
    gone = anthropic.NotFoundError("model not found", response=httpx.Response(404, request=req), body=None)
    monkeypatch.setattr(anthropic, "Anthropic", messages(bad))
    assert AnthropicLLM(api_key="k").complete("s", "u") == "hi"
    assert seen[-1] == ("plain", ["max_tokens", "messages", "model", "system"])
    monkeypatch.setattr(anthropic, "Anthropic", messages(gone))
    with pytest.raises(RuntimeError, match="retired"):
        AnthropicLLM(model="claude-old", api_key="k").complete("s", "u")


def test_private_note_repository_token_goes_to_github_only(tmp_path):
    import httpx
    from factrack.config import Store
    from factrack.service import Service
    seen = {}

    def handler(request):
        seen[request.url.host] = request.headers.get("authorization")
        return httpx.Response(404)

    store = Store(tmp_path)
    store.update_settings(github_token="ghp_secret", community_extra=[{"repo": "friend/notes", "url": "https://notes.example.org/dist"}])
    svc = Service(store)
    svc.http_transport = httpx.MockTransport(handler)
    svc.fetch_community("movies/tt0111161", "https://raw.githubusercontent.com/me/private/dist")
    svc.fetch_community("movies/tt0111161", "https://notes.example.org/dist")
    svc.fetch_community("movies/tt0111161", "http://raw.githubusercontent.com/me/private/dist")  # not over plain http
    assert seen["raw.githubusercontent.com"] is None  # the last call, over http, carried nothing
    assert seen["notes.example.org"] is None
    seen.clear()
    svc.fetch_community("movies/tt0111161", "https://raw.githubusercontent.com/me/private/dist")
    assert seen["raw.githubusercontent.com"] == "token ghp_secret"
    assert "github_token" not in store.settings.public() and store.settings.public()["github_token_set"] is True
