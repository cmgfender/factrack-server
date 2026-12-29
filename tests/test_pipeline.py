import json
from pathlib import Path

import pytest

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
    assert both["official"] == ["c1", "c2", "mine"]  # reviewed community notes lead, this server's fill the gaps
    assert {n["id"]: n["start_ms"] for n in both["notes"]} == {"mine": 252_000, "c1": 112_000, "c2": 412_000}
    # A copy with no dialogue can't be fitted: it gets the community's notes at the community's own times, as the
    # copy of a title with nothing saved here does (it got this server's notes alone until 0.6.1).
    bare = svc.bundle_for("movies/tt1", "both", [])
    assert {n["id"]: n["start_ms"] for n in bare["notes"]} == {"mine": 252_000, "c1": 100_000, "c2": 400_000}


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

    # This server's own notes stay exactly as saved; the repositories' notes lead the ranking.
    own = dict(base, reference={"runtime_ms": 1_012_000}, official=["mine"],
               notes=[_note("mine", 252_000, lines[1], 252_000)])
    store.save_track("movies/tt1", own)
    both = svc.bundle_for("movies/tt1", "both", cues)
    assert both["official"] == ["f1", "c1", "mine"]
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
    assert "Get facts" in svc.ai_permission("play") and "Get facts" in svc.ai_permission("nightly")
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
                        lambda target, args=(), daemon=True: threads.append((target, args)) or type("T", (), {"start": lambda self: None})())
    client = TestClient(appmod.create_app(store, svc, background=False))

    def hook(meta):
        queued.clear()
        threads.clear()
        client.post("/api/v1/plex/webhook?key=" + store.settings.webhook_key, data={"payload": _json.dumps({"event": "library.new", "Metadata": meta})})
        for target, args in threads:
            target(*args)
        return sorted(queued)

    assert hook({"type": "show", "title": "Breaking Bad", "ratingKey": "500"}) == [("1", "new"), ("11", "new")]
    assert hook({"type": "season", "parentTitle": "Breaking Bad", "index": 2, "ratingKey": "501"}) == [("11", "new")]
    assert hook({"type": "movie", "ratingKey": "99"}) == [("99", "new")]
    # a flood of events (a big import, or someone hammering the address) starts one wait and one Plex scan
    scans = []
    svc.scan = lambda: scans.append(1) or svc.items.update({**eps, "99": other}) or len(svc.items)
    threads.clear()
    queued.clear()
    for _ in range(100):
        client.post("/api/v1/plex/webhook?key=" + store.settings.webhook_key, data={"payload": _json.dumps({"event": "library.new", "Metadata": {"type": "movie", "ratingKey": "99"}})})
    assert len(threads) == 1
    threads[0][0]()
    assert len(scans) == 1 and queued == [("99", "new")] * 100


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


def test_subtitles_plex_downloaded_are_used_when_none_sit_next_to_the_video(tmp_path):
    import httpx
    from factrack.config import Store
    from factrack.service import Service
    from factrack.media import NoSubtitles
    import pytest

    video = tmp_path / "media" / "Film (1999).mkv"
    video.parent.mkdir()
    video.write_bytes(b"")
    (video.parent / "Film (1999).zxx.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nⓘ Our own trivia.\n\n")
    srt = "1\n00:00:01,000 --> 00:00:03,000\nHello there.\n\n2\n00:00:05,000 --> 00:00:07,000\nGeneral Kenobi.\n\n"
    stream = lambda **kw: {"streamType": 3, "codec": "srt", **kw}
    meta = {"Metadata": [{"ratingKey": "7", "Media": [{"Part": [{"file": "/movies/Film (1999).mkv", "Stream": [
        stream(id=1, key="/library/streams/1", languageCode="zxx"),            # our own track: never dialogue
        stream(id=2, key="/library/streams/2", languageCode="eng", forced=True),  # forced: only foreign bits
        stream(id=3, languageCode="eng"),                                       # embedded: no key
        stream(id=4, key="/library/streams/4", languageCode="eng", displayTitle="English (SRT External)"),
    ]}]}]}]}
    asked = []

    def plex(request):
        asked.append(request.url.path)
        if request.url.path == "/library/metadata/7":
            return httpx.Response(200, json={"MediaContainer": meta})
        if request.url.path == "/library/streams/4":
            return httpx.Response(200, content=srt.encode())
        return httpx.Response(404)

    store = Store(tmp_path / "config")
    store.update_settings(plex_url="http://plex:32400", plex_token="t", path_mappings={"/movies": str(video.parent)})
    svc = Service(store, plex_transport=httpx.MockTransport(plex))
    cues, where = svc.dialogue(video, "7")
    assert [c.text for c in cues] == ["Hello there.", "General Kenobi."] and "subtitles Plex downloaded" in where
    assert "/library/streams/1" not in asked and "/library/streams/2" not in asked
    asked.clear()
    assert len(svc.dialogue(video, "7")[0]) == 2 and "/library/streams/4" not in asked  # cached after the first time
    with pytest.raises(NoSubtitles):
        svc.dialogue(video)  # without the Plex item there's nothing to ask
    meta["Metadata"][0]["Media"][0]["Part"][0]["Stream"] = [stream(id=9, key="/library/streams/9", languageCode="fre")]
    with pytest.raises(NoSubtitles):
        svc.dialogue(video, "7")  # a cached English file is per stream id; a French-only title has none


def test_check_setup_names_each_problem_and_its_fix(tmp_path):
    import httpx
    from factrack import doctor
    from factrack.config import Store
    from factrack.service import Service

    media = tmp_path / "media" / "Movies"
    media.mkdir(parents=True)
    (media / "Film (1999).mkv").write_bytes(b"")
    (media / "Film (1999).en.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHi.\n\n")
    (media / "Other (2001).mkv").write_bytes(b"")
    movie = lambda k, f: {"ratingKey": k, "title": f, "Guid": [{"id": f"imdb://tt000000{k}"}],
                          "Media": [{"Part": [{"file": f"/movies/{f}.mkv"}]}]}

    def plex(request):
        p = request.url.path
        if p == "/":
            return httpx.Response(200, json={"MediaContainer": {"friendlyName": "Den", "version": "1.41"}})
        if p == "/library/sections":
            return httpx.Response(200, json={"MediaContainer": {"Directory": [
                {"key": "1", "title": "Movies", "type": "movie", "Location": [{"path": "/movies"}]}]}})
        if p == "/library/sections/1/all":
            return httpx.Response(200, json={"MediaContainer": {"Metadata": [
                movie("1", "Film (1999)"), movie("2", "Other (2001)")]}})
        if p.startswith("/library/metadata/"):
            return httpx.Response(200, json={"MediaContainer": {"Metadata": [{"Media": []}]}})
        return httpx.Response(404)

    def web(request):
        return httpx.Response(200, json={"titles": [{"path": "movies/tt0000001"}]})

    store = Store(tmp_path / "config")
    store.update_settings(plex_url="http://plex:32400", plex_token="t", libraries=["1"],
                          path_mappings={"/movies": str(tmp_path / "nowhere")})
    svc = Service(store, plex_transport=httpx.MockTransport(plex), http_transport=httpx.MockTransport(web))
    by = lambda checks: {c["name"]: c for c in checks}
    c = by(doctor.run(svc))
    assert c["Plex"]["status"] == "ok" and "Den" in c["Plex"]["detail"]
    assert c["Video files"]["status"] == "fail" and "/movies/" in c["Video files"]["detail"] and "-v" in c["Video files"]["fix"]
    assert doctor.summary(list(c.values())).startswith("1 problem")

    store.update_settings(path_mappings={"/movies": str(media)})
    c = by(doctor.run(svc))
    assert c["Video files"]["status"] == "ok" and c["Writing subtitles"]["status"] == "ok"
    assert c["Dialogue subtitles"]["status"] == "warn" and "Other (2001)" in c["Dialogue subtitles"]["detail"]
    assert "Subtitles > Search" in c["Dialogue subtitles"]["fix"]
    assert c["Facts from Factrack community"]["detail"] == "1 title, 1 of them in your libraries"
    assert c["AI"]["status"] == "ok"  # community facts only is a choice, not a problem
    assert not list(media.glob(".factrack-write-test*"))  # the write test cleans up after itself

    store.update_settings(ai_provider="anthropic", ai_model="claude-x")
    assert by(doctor.run(svc))["AI"]["status"] == "fail"  # no key


def test_logs_and_diagnostics_keep_secrets_out(tmp_path):
    import io
    import logging
    import zipfile
    from fastapi.testclient import TestClient
    from factrack.config import Store
    from factrack.service import Service
    from factrack.web.app import create_app

    store = Store(tmp_path / "config")
    store.update_settings(plex_token="plexsecret123", ai_api_key="sk-ant-secret456", github_token="ghp_secret789",
                          ai_provider="anthropic", ai_model="m")
    app = create_app(store, Service(store), background=False)
    logging.getLogger("factrack").warning("token in a message: plexsecret123 and sk-ant-secret456")
    c = TestClient(app)
    assert c.post("/api/ui/settings", json={"ai_api_key": "sk-ant-newkey000", "notes_level": "light"}).status_code == 200
    r = c.get("/api/ui/diagnostics")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert "factrack-diagnostics-" in r.headers["content-disposition"]
    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(z.namelist())
    assert {"README.txt", "about.json", "settings.json", "check-setup.json", "titles.json", "logs/factrack.log"} <= names
    everything = b"".join(z.read(n) for n in names)
    for secret in (b"plexsecret123", b"sk-ant-secret456", b"ghp_secret789", b"sk-ant-newkey000"):
        assert secret not in everything
    log_text = z.read("logs/factrack.log").decode()
    assert "starting" in log_text and "[hidden]" in log_text and "notes_level='light'" in log_text
    assert "ai_api_key=(hidden)" in log_text


def test_reading_embedded_subtitles_reports_progress_and_can_time_out(tmp_path):
    import shutil
    import subprocess
    import pytest
    from factrack.media import extract_stream, find_subtitles
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    srt = tmp_path / "in.srt"
    srt.write_text("".join(f"{i}\n00:00:{i * 4:02},000 --> 00:00:{i * 4 + 2:02},000\nLine {i}.\n\n" for i in range(1, 12)),
                   encoding="utf-8")
    video = tmp_path / "Film (2000).mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=50:r=5",
                    "-i", str(srt), "-map", "0", "-map", "1", "-c:v", "libx264", "-c:s", "srt",
                    "-metadata:s:s:0", "language=eng", str(video)], check=True)
    said = []
    dest, where = find_subtitles(video, tmp_path / "cache", said.append)
    assert "inside the video" in where and "Line 11." in dest.read_text(encoding="utf-8")
    assert said and said[0].startswith("Reading the subtitles inside the video file")
    with pytest.raises(subprocess.TimeoutExpired):
        extract_stream(video, 1, tmp_path / "x.srt", timeout_s=0)


def test_ai_errors_say_what_to_do():
    from factrack.llm import NO_CREDIT, ProviderError, explain

    class AnthropicStyle(Exception):
        status_code = 400
        body = {"type": "error", "error": {"type": "invalid_request_error",
                                            "message": "Your credit balance is too low to access the Anthropic API."}}
    assert explain(AnthropicStyle("400 bad request")).startswith(NO_CREDIT)
    quota = ProviderError(429, "insufficient_quota", "You exceeded your current quota, please check your plan.")
    assert explain(quota).startswith(NO_CREDIT) and "exceeded your current quota" in explain(quota)
    assert "didn't accept this key" in explain(ProviderError(401, "invalid_api_key", "Incorrect API key provided"))
    assert "Wait a minute" in explain(ProviderError(429, "rate_limit_exceeded", "Rate limit reached"))


def test_openai_errors_keep_the_providers_reason(monkeypatch):
    import httpx
    import pytest
    from factrack.llm import OpenAICompatibleLLM, ProviderError
    body = {"error": {"message": "You exceeded your current quota", "type": "insufficient_quota", "code": "insufficient_quota"}}
    monkeypatch.setattr(httpx, "post", lambda *a, **k: httpx.Response(429, json=body, request=httpx.Request("POST", a[0])))
    with pytest.raises(ProviderError) as e:
        OpenAICompatibleLLM(model="gpt-6.2-sol", api_key="k").complete("s", "u")
    assert e.value.status == 429 and e.value.code == "insufficient_quota"


def test_switching_ai_provider_brings_its_own_model_url_and_key(tmp_path):
    import json
    from fastapi.testclient import TestClient
    from factrack.config import Store
    from factrack.service import Service
    from factrack.web.app import create_app

    store = Store(tmp_path / "config")
    store.update_settings(ai_provider="openai", ai_model="gpt-6.1-terra", ai_base_url="https://api.openai.com/v1",
                          ai_api_key="sk-proj-openaikey1")
    store = Store(tmp_path / "config")  # an older settings file: its one key belongs to the provider it was saved with
    assert store.settings.ai_api_keys == {"openai": "sk-proj-openaikey1"}
    c = TestClient(create_app(store, Service(store), background=False))

    s = c.post("/api/ui/settings", json={"ai_provider": "anthropic"}).json()
    assert (s["ai_model"], s["ai_base_url"], s["ai_api_key_set"]) == ("claude-opus-5-5", "", False)
    assert "openaikey1" not in json.dumps(s)
    s = c.post("/api/ui/settings", json={"ai_api_key": "sk-ant-claudekey2", "ai_model": "claude-sonnet-5-5"}).json()
    assert s["ai_api_keys_set"] == ["anthropic", "openai"]

    s = c.post("/api/ui/settings", json={"ai_provider": "openai"}).json()  # back again: everything as it was
    assert (s["ai_model"], s["ai_base_url"]) == ("gpt-6.1-terra", "https://api.openai.com/v1")
    assert store.settings.ai_api_key == "sk-proj-openaikey1"
    s = c.post("/api/ui/settings", json={"ai_provider": "anthropic"}).json()
    assert s["ai_model"] == "claude-sonnet-5-5" and store.settings.ai_api_key == "sk-ant-claudekey2"
    assert c.post("/api/ui/settings", json={"ai_provider": "mistral"}).status_code == 400
    s = c.post("/api/ui/settings", json={"ai_provider": "gemini"}).json()  # Gemini: its own model, no key yet
    assert (s["ai_model"], s["ai_base_url"], s["ai_api_key_set"]) == ("gemini-4-carbon", "", False)


def test_retired_ai_models_move_to_their_replacement(tmp_path, monkeypatch, caplog):
    """Google retired gemini-2.5-pro on 2026-12-01 and OpenAI shuts gpt-5 down on 2026-12-11. A saved setting, a
    put-away provider's model, a newly typed model and FACTRACK_MODEL all move to the replacement; models on other
    OpenAI-compatible services and models still served are left alone."""
    import json
    from fastapi.testclient import TestClient
    from factrack import llm
    from factrack.config import Store
    from factrack.service import Service
    from factrack.web.app import create_app

    assert llm.AI_DEFAULTS["gemini"][0] == "gemini-4-carbon" and llm.AI_DEFAULTS["openai"][0] == "gpt-6.2-sol"
    for prov, table in llm.RETIRED_MODELS.items():  # a replacement is never itself retired
        assert not set(table.values()) & set(table), prov
    assert llm.replacement_model("gemini", "gemini-2.5-pro") == "gemini-4-carbon"
    assert llm.replacement_model("gemini", "models/Gemini-2.5-Pro ") == "gemini-4-carbon"
    assert llm.replacement_model("gemini", "gemini-2.5-flash") == "gemini-3.5-flash-lite"
    assert llm.replacement_model("gemini", "gemini-2.5-flash-lite") == ""  # still served
    assert llm.replacement_model("openai", "gpt-5", "https://api.openai.com/v1") == "gpt-6.2-sol"
    assert llm.replacement_model("openai", "gpt-5-mini", "") == "gpt-6.1-terra"
    assert llm.replacement_model("openai", "gpt-4.1", "") == ""  # shuts down in 2027: still works
    assert llm.replacement_model("openai", "gpt-5", "https://openrouter.ai/api/v1") == ""
    assert llm.replacement_model("ollama", "gpt-5") == "" and llm.replacement_model("anthropic", "o3") == ""

    (tmp_path / "settings.json").write_text(json.dumps({
        "ai_provider": "gemini", "ai_model": "gemini-2.5-pro", "ai_api_key": "AIza-k",
        "ai_profiles": {"openai": {"model": "gpt-5", "base_url": "https://api.openai.com/v1"},
                        "ollama": {"model": "gpt-5", "base_url": "http://nas:11434/v1"}}}))
    with caplog.at_level("WARNING", logger="factrack"):
        store = Store(tmp_path)
    assert store.settings.ai_model == "gemini-4-carbon"
    assert store.settings.ai_profiles["openai"]["model"] == "gpt-6.2-sol"
    assert store.settings.ai_profiles["ollama"]["model"] == "gpt-5"  # someone's own local model of that name
    assert "gemini-2.5-pro has been retired" in caplog.text
    saved = json.loads((tmp_path / "settings.json").read_text())  # written back, so it happens once
    assert saved["ai_model"] == "gemini-4-carbon" and saved["ai_profiles"]["openai"]["model"] == "gpt-6.2-sol"
    assert llm.ai_mismatch(store.settings) == ""

    c = TestClient(create_app(store, Service(store), background=False))
    s = c.post("/api/ui/settings", json={"ai_provider": "openai"}).json()
    assert s["ai_model"] == "gpt-6.2-sol"
    s = c.post("/api/ui/settings", json={"ai_model": "o3"}).json()  # typed in after its shutdown
    assert s["ai_model"] == "gpt-6.2-sol"
    s = c.post("/api/ui/settings", json={"ai_base_url": "https://openrouter.ai/api/v1", "ai_model": "gpt-5"}).json()
    assert s["ai_model"] == "gpt-5"  # OpenRouter's own naming
    setup = c.get("/setup").text  # setup offers the same defaults as Settings
    assert '"gemini": "gemini-4-carbon"' in setup and '"openai": "gpt-6.2-sol"' in setup
    assert "gemini-2.5-pro" not in setup and "gpt-5" not in setup

    s = type("S", (), {"ai_provider": "openai", "ai_model": "gpt-5", "ai_api_key": "", "ai_base_url": ""})()
    assert "retired" in llm.ai_mismatch(s) and "gpt-6.2-sol" in llm.ai_mismatch(s)

    for k in ("FACTRACK_BASE_URL", "FACTRACK_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("FACTRACK_MODEL", "gemini-2.5-pro")
    assert llm.from_env("gemini").model == "gemini-4-carbon"
    monkeypatch.delenv("FACTRACK_MODEL")
    assert llm.from_env("gemini").model == "gemini-4-carbon"
    assert llm.from_env("openai").model == "gpt-6.2-sol"  # OpenAI itself: the same default as Settings
    assert llm.from_env("openai", model="gpt-5").model == "gpt-6.2-sol"
    assert llm.from_env("openai", model="gpt-5", base_url="https://openrouter.ai/api/v1").model == "gpt-5"


def test_ai_test_says_when_model_or_key_belong_to_another_provider(tmp_path):
    from fastapi.testclient import TestClient
    from factrack.config import Store
    from factrack.service import Service
    from factrack.web.app import create_app

    store = Store(tmp_path / "config")
    store.update_settings(ai_provider="anthropic", ai_model="gpt-5", ai_api_key="sk-ant-k")
    c = TestClient(create_app(store, Service(store), background=False))
    r = c.post("/api/ui/ai/test")
    assert r.status_code == 400 and "isn't a Claude model" in r.json()["detail"]
    store.update_settings(ai_model="claude-opus-5-5", ai_api_key="sk-proj-openai")
    assert "looks like an OpenAI key" in c.post("/api/ui/ai/test").json()["detail"]
    store.update_settings(ai_provider="openai", ai_model="claude-opus-5-5", ai_base_url="https://api.openai.com/v1")
    assert "is a Claude model" in c.post("/api/ui/ai/test").json()["detail"]
    store.update_settings(ai_base_url="https://openrouter.ai/api/v1", ai_model="anthropic/claude-opus-5-5")
    from factrack.llm import ai_mismatch
    assert ai_mismatch(store.settings) == ""  # other OpenAI-compatible services may serve Claude


def test_community_notes_lead_and_repeated_facts_show_once(tmp_path):
    from factrack.config import Store
    from factrack.service import Service, same_fact

    store = Store(tmp_path)
    svc = Service(store)
    base = {"format": "factrack-bundle/0.2", "title": "T", "ids": {"imdb": "tt1"}, "license": "CC-BY-SA-4.0",
            "reference": {"runtime_ms": 1_000_000}}
    community = dict(base, official=["c1"], notes=[dict(_note("c1", 100_000, "line", 100_000),
                     text="Frank Darabont bought the rights to King's story in 1987, then waited five years.")])
    own = dict(base, official=["a1", "a2"], notes=[
        dict(_note("a1", 300_000, "line", 300_000), text="Darabont bought the film rights to Stephen King's novella in 1987."),
        dict(_note("a2", 500_000, "line", 500_000), text="The prison yard scenes were shot at the Ohio State Reformatory.")])
    store.save_track("movies/tt1", own)
    assert svc.community_ids("movies/tt1") == []
    svc.fetch_community = lambda key, url=None: community
    svc._community.clear()  # the empty answer above is cached for an hour
    assert svc.community_ids("movies/tt1") == ["c1"]

    both = svc.bundle_for("movies/tt1", "both", [])
    assert both["official"] == ["c1", "a2"] and {n["id"] for n in both["notes"]} == {"c1", "a2"}
    assert [n["id"] for n in svc.bundle_for("movies/tt1", "server", [])["notes"]] == ["a1", "a2"]  # still saved
    assert not same_fact("The prison yard scenes were shot in Ohio.", "Darabont bought the rights in 1987.")


def _import_setup(tmp_path):
    import httpx
    from fastapi.testclient import TestClient
    from factrack.config import Store
    from factrack.plex import PlexItem
    from factrack.service import Service
    from factrack.web.app import create_app

    video = tmp_path / "media" / "Film (1999).mkv"
    video.parent.mkdir()
    video.write_bytes(b"")
    lines = ["Where were you on the night of the storm?", "I was fixing the old lighthouse lamp.",
             "Nobody has kept this light for years.", "Then who rang the bell at midnight?"]
    (video.parent / "Film (1999).en.srt").write_text("".join(
        f"{i}\n00:{10 * i:02d}:00,000 --> 00:{10 * i:02d}:03,000\n{t}\n\n" for i, t in enumerate(lines, 1)))
    store = Store(tmp_path / "config")
    store.update_settings(plex_url="http://plex:32400", plex_token="t", path_mappings={"/movies": str(video.parent)},
                          community_enabled=False)
    svc = Service(store, plex_transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    svc.items["7"] = PlexItem("7", "Film", 1999, "movie", ["/movies/Film (1999).mkv"], imdb="tt0000007")
    return store, svc, TestClient(create_app(store, svc, background=False)), video


def test_bulk_confirmation_rechecks_titles_and_usage_before_queueing(tmp_path):
    store, svc, client, _ = _import_setup(tmp_path)
    svc._ensure_worker = lambda: None
    url = "/api/ui/run-missing"
    preview = client.post(url, params={"preview": True}).json()
    assert preview["titles"] == 1 and preview["ai_most"] == 0
    store.update_settings(ai_provider="ollama", ai_daily_limit=2)
    assert client.post(url, params={"confirmation": preview.get("confirmation", "old")}).status_code == 409
    paid = client.post(url, params={"preview": True}).json()
    assert paid["ai_most"] == 1
    confirm = {"confirmation": paid["confirmation"]}
    assert client.post(url, params={**confirm, "show": "Another show"}).status_code == 409
    store.update_settings(research_web=not paid["research_web"])
    assert client.post(url, params=confirm).status_code == 409
    store.update_settings(research_web=paid["research_web"])
    svc.items["7"].imdb = "tt0000008"  # Same key and same total, different film.
    assert client.post(url, params=confirm).status_code == 409
    assert not svc._triggers and svc.queue.empty()
    svc.items["7"].imdb = "tt0000007"
    assert client.post(url, params=confirm).json()["queued"] == 1
    assert svc._triggers == {"7": "bulk"}
    assert client.post(url, params=confirm).status_code == 409
    assert svc.queue.qsize() == 1


def test_bulk_no_usage_survives_provider_and_limit_changes_in_the_queue(tmp_path):
    import time
    for case in ("off", "exhausted"):
        (tmp_path / case).mkdir()
        store, svc, client, _ = _import_setup(tmp_path / case)
        store.update_settings(notes_level="maximalist", ai_daily_limit=0, ai_monthly_limit=1)
        if case == "exhausted":
            store.update_settings(ai_provider="ollama")
            store.add_usage(time=time.time(), manual=False)
        start = svc._ensure_worker
        svc._ensure_worker = lambda: None
        url = "/api/ui/run-missing"
        preview = client.post(url, params={"preview": True}).json()
        assert preview["ai_most"] == 0
        assert client.post(url, params={"confirmation": preview.get("confirmation", "old")}).json()["queued"] == 1
        store.update_settings(ai_provider="ollama", ai_monthly_limit=0)
        calls = []
        svc.process = lambda key, trigger: calls.append((key, trigger, svc.ai_permission(trigger) is not None))
        svc._maybe_fill = lambda key: calls.append("fill")
        start()
        svc.queue.join()
        assert calls == [("7", "community", True)]


def test_incomplete_replacement_leaves_current_notes_and_subtitles_alone(tmp_path):
    import json

    store, _, client, video = _import_setup(tmp_path)
    url, key = "/api/ui/items/7/import", "movies/tt0000007"
    src = {"name": "Museum", "url": "https://example.org/bell",
           "quote": "A museum provided the original brass bell for the production."}
    first = {"time": "0:10:00", "text": "A museum lent a brass bell to the film crew.", "source": src}
    new = {"time": "0:20:00", "text": "The storm was made with rain towers and two wind machines.",
           "source": dict(src, quote="Rain towers and two wind machines made the storm.")}
    assert client.post(url, json={"text": json.dumps([first]), "apply": True}).json()["applied"]
    saved = store.load_track(key)
    subtitle = video.with_suffix(".zxx.srt")
    before = subtitle.read_bytes()
    broken = json.dumps([new, {"time": "0:30:00", "text": "This line is missing proof."}])
    attempted = client.post(url, json={"text": broken, "mode": "replace", "apply": True}).json()
    assert attempted["problems"] and not attempted["applied"]
    assert store.load_track(key) == saved and not store.backups(key)
    assert subtitle.read_bytes() == before

    # Adding to the title and replacing the local copy can have different totals.
    whole = json.dumps([first, new])
    add = client.post(url, json={"text": whole}).json()
    replace = client.post(url, json={"text": whole, "mode": "replace"}).json()
    assert len(add["notes"]) == 1 and add["local_count"] == 1
    assert len(replace["notes"]) == 2 and replace["local_count"] == 1
    assert not replace["applied"] and store.load_track(key) == saved
    added = client.post(url, json={"text": broken, "apply": True}).json()
    assert added["applied"] and len(added["problems"]) == 1
    assert len(store.load_track(key)["notes"]) == 2 and not store.backups(key)


def test_pasted_json_notes_are_checked_then_added(tmp_path):
    import json
    store, svc, c, video = _import_setup(tmp_path)
    t = c.get("/api/ui/items/7/import-template")
    assert t.status_code == 200 and '"notes"' in t.text and "tt0000007" in t.text and "0:40:00" in t.text

    src = {"name": "Wikipedia: Film", "url": "https://en.wikipedia.org/wiki/Film",
           "quote": "The lighthouse scenes were filmed at Point Reyes in 1998."}
    paste = "Here you go:\n```json\n" + json.dumps({"notes": [
        {"time": "0:20:01", "text": "The lighthouse scenes were shot at Point Reyes, California, in 1998.", "source": src},
        {"line": "who rang the bell at midnight", "text": "The bell was a real 1890s ship's bell lent by a museum.",
         "category": "production", "spoiler": True, "source": dict(src, quote="The bell came from a maritime museum collection.")},
        {"time": "0:20:30", "text": "Point Reyes in California is where the lighthouse scenes were filmed in 1998.",
         "source": src},  # says the same as the first
        {"time": "2:00:00", "text": "Far from any dialogue.", "source": src},
        {"time": "0:30:00", "text": "No proof for this one."},
    ]}) + "\n```"
    r = c.post("/api/ui/items/7/import", json={"text": paste}).json()
    assert (len(r["notes"]), len(r["duplicates"]), len(r["problems"]), r["applied"]) == (2, 1, 2, False), r["problems"]
    assert store.load_track("movies/tt0000007") is None  # only checked
    bell = r["notes"][1]
    assert bell["start_ms"] == 2_400_000 and bell["anchor"]["text"].startswith("Then who rang") and bell["spoiler"]
    assert {p["n"] for p in r["problems"]} == {4, 5}

    r = c.post("/api/ui/items/7/import", json={"text": paste, "apply": True}).json()
    assert r["applied"] and len(store.load_track("movies/tt0000007")["notes"]) == 2
    assert "ⓘ" in (video.parent / "Film (1999).zxx.srt").read_text() and store.get_state("7")["status"] == "ready"
    again = c.post("/api/ui/items/7/import", json={"text": paste, "apply": True}).json()
    assert not again["applied"] and len(again["duplicates"]) == 3  # nothing twice

    one = json.dumps([{"time": "0:10:02", "text": "The storm was made with rain towers and two wind machines.",
                       "source": dict(src, quote="Rain towers and two wind machines made the storm.")}])
    r = c.post("/api/ui/items/7/import", json={"text": one, "mode": "replace", "apply": True}).json()
    assert r["applied"] and [n["start_ms"] for n in store.load_track("movies/tt0000007")["notes"]] == [602_000]
    assert list((store.root / "tracks").rglob("*.bak"))
    bad = c.post("/api/ui/items/7/import", json={"text": "{not json"}).json()
    assert "isn't valid JSON" in bad["problems"][0]["why"]


def test_new_ai_notes_can_wait_for_send_to_plex(tmp_path, monkeypatch):
    store, svc, c, video = _import_setup(tmp_path)
    store.update_settings(ai_provider="anthropic", auto_publish=False)
    accepted = []
    svc.llm_factory = lambda: type("L", (), {"model": "m", "complete": lambda self, s, u: "{}"})()
    import factrack.service as service_mod
    wiki = type("W", (), {"name": "Wiki", "text": "x", "url": "https://x.org"})()
    monkeypatch.setattr(service_mod, "fetch_wikipedia", lambda *a, **k: wiki)
    monkeypatch.setattr(service_mod, "number_sources", lambda s: s)
    from factrack.generate import Note

    def fake_generate(model, label, cues, sources, **kw):
        src = type("S", (), {"proof": lambda self, e: {"name": "Wiki", "url": "https://en.wikipedia.org/wiki/F",
                                                         "quote": "Filmed at Point Reyes lighthouse in 1998."}})()
        n = Note(id="n01", cue=cues[1], quote="", text="The lighthouse scenes were shot at Point Reyes.", source=src,
                 evidence="", category="location", start_ms=1_200_000)
        return [n], []
    monkeypatch.setattr(service_mod, "generate_notes", fake_generate)
    r = svc.process("7", trigger="manual")
    assert r["status"] == "review" and not (video.parent / "Film (1999).zxx.srt").exists()
    assert svc.rerender_all() == 0  # a display change doesn't publish it either
    r = c.post("/api/ui/items/7/publish").json()
    assert r["status"] == "ready" and (video.parent / "Film (1999).zxx.srt").exists()


def test_scheduled_checks_follow_the_settings(tmp_path):
    from datetime import datetime
    from factrack.web.app import next_run, run_scheduled

    now = datetime(2026, 12, 1, 13, 5)
    assert next_run(now, 24, 3) == datetime(2026, 12, 2, 3, 0)
    assert next_run(now, 6, 3) == datetime(2026, 12, 1, 15, 0)
    assert next_run(now, 1, 3) == datetime(2026, 12, 1, 14, 0)
    assert next_run(datetime(2026, 12, 1, 2, 0), 24, 3) == datetime(2026, 12, 1, 3, 0)
    assert next_run(now, 168, 3) == datetime(2026, 12, 6, 3, 0)  # weekly: Sundays, whenever the server started
    assert next_run(datetime(2026, 12, 5, 23, 0), 168, 3) == datetime(2026, 12, 6, 3, 0)

    store, svc, c, video = _import_setup(tmp_path)
    assert c.post("/api/ui/settings", json={"schedule_every_h": 5}).status_code == 400
    assert c.post("/api/ui/settings", json={"schedule_every_h": 6, "schedule_hour": 22}).status_code == 200
    svc.scan = lambda: 1
    queued = []
    svc.enqueue = lambda key, trigger="manual": queued.append((key, trigger))
    store.update_settings(setup_complete=True)
    store.set_state("7", status="ready", community_ids=[])
    svc.write_sidecars([video], {"notes": []}, "7", None)
    svc.community_ids = lambda key: ["c1"]
    assert run_scheduled(store, svc) == ["7"] and queued == [("7", "community")]
    store.update_settings(community_updates=False)
    assert run_scheduled(store, svc) == []


def test_a_title_with_community_notes_your_notes_and_shares_over_time(tmp_path):
    """Charles's timeline: community notes, then 20 of yours, then the community adds 10, then you share."""
    import json
    from factrack.web.app import run_scheduled

    store, svc, c, video = _import_setup(tmp_path)
    store.update_settings(community_enabled=True, setup_complete=True)
    lines = ["Where were you on the night of the storm?", "I was fixing the old lighthouse lamp.",
             "Nobody has kept this light for years.", "Then who rang the bell at midnight?"]
    facts = ["The storm used two wind machines and a rain tower borrowed from a studio.",
             "The lighthouse lamp is a real Fresnel lens lent by the coast guard museum.",
             "The keeper's logbook prop was filled in by hand by the art department.",
             "The midnight bell was recorded at a church in Portland, Maine.",
             "Night scenes were shot day-for-night on the first week of the production.",
             "The cast spent three weeks living near the lighthouse before filming began."]
    base = {"format": "factrack-bundle/0.2", "title": "Film", "ids": {"imdb": "tt0000007"}, "license": "CC-BY-SA-4.0",
            "reference": {"runtime_ms": 2_403_000}}

    def note(i, k, text):
        n = dict(_note(i, 600_000 * k + 1000, lines[k - 1], 600_000 * k), text=text)
        n.pop("format")  # notes inside a bundle carry no format of their own
        return n

    community = dict(base, official=["c1", "c2", "c3"],
                     notes=[note("c1", 1, facts[0]), note("c2", 2, facts[1]), note("c3", 3, facts[2])])
    svc.fetch_community = lambda key, url=None: community
    svc.index_paths = lambda url: frozenset({"movies/tt0000007"})  # the repository's index lists this title

    def fresh():
        svc._community.clear()

    shown = lambda: {n["id"]: n["text"] for n in c.get("/api/ui/items/7").json()["track"]["notes"]}  # noqa: E731

    # 1. Community notes arrive: shown and written for Plex, nothing copied into this server's own notes.
    assert svc.process("7")["status"] == "ready" and store.load_track("movies/tt0000007") is None
    assert set(shown()) == {"c1", "c2", "c3"}
    # Apps listing this server's titles see what it serves: the community's notes count, though none are saved here.
    listed = {t["id"]: t for t in c.get("/api/v1/tracks").json()["tracks"]}
    assert (listed["movies/tt0000007"]["notes"], listed["movies/tt0000007"]["official"]) == (3, 3), listed
    assert c.get("/api/v1/tracks?source=server").json()["tracks"] == []
    assert c.get("/api/v1/tracks?source=nope").status_code == 400

    # 2. You add notes of your own (pasted from an AI chat that was given the current notes).
    t = c.get("/api/ui/items/7/import-template?with_notes=true").text
    assert '"id": "c2"' in t and facts[1] in t
    src = {"name": "Wikipedia: Film", "url": "https://en.wikipedia.org/wiki/Film",
           "quote": "A quote from the article that is long enough to count as proof."}
    mine = [{"time": "0:20:05", "text": facts[3], "source": src}, {"time": "0:40:01", "text": facts[4], "source": src},
            {"time": "0:10:30", "text": facts[0].replace("two", "a pair of"), "source": src}]  # a repeat of c1
    r = c.post("/api/ui/items/7/import", json={"text": json.dumps(mine), "apply": True}).json()
    assert (len(r["notes"]), len(r["duplicates"]), r["applied"]) == (2, 1, True), r["problems"]
    ours = [n["id"] for n in store.load_track("movies/tt0000007")["notes"]]
    assert len(ours) == 2 and len(shown()) == 5
    counts = lambda q="": c.get("/api/v1/tracks" + q).json()["tracks"][0]["notes"]  # noqa: E731
    assert (counts(), counts("?source=server"), counts("?source=community")) == (5, 2, 3)  # as /tracks/{id} serves

    # 3. You edit a community note and hide another in the editor.
    track = c.get("/api/ui/items/7").json()["track"]
    for n in track["notes"]:
        if n["id"] == "c2":
            n["text"] = "The lamp is a real Fresnel lens, on loan from the coast guard museum in Rockland."
    track["notes"] = [n for n in track["notes"] if n["id"] != "c3"]
    assert c.put("/api/ui/items/7/track", json=track).status_code == 200
    saved = {n["id"] for n in store.load_track("movies/tt0000007")["notes"]}
    assert saved == set(ours) | {"c2"} and store.load_layer("movies/tt0000007")["hidden"] == ["c3"]

    # 4. The community fixes c1 and adds two notes: they arrive on the scheduled check, no Run needed.
    community = dict(community, official=["c1", "c2", "c3", "c4", "c5"], notes=[
        note("c1", 1, facts[0] + " It took a week."), note("c2", 2, facts[1]), note("c3", 3, facts[2]),
        note("c4", 4, facts[5]), note("c5", 3, "A second unit filmed the coastline from a fishing boat for two days.")])
    fresh()
    queued = []
    svc.scan = lambda: 1  # Plex itself isn't part of this test
    svc.enqueue, real_enqueue = (lambda key, trigger="manual": queued.append(key)), svc.enqueue
    assert run_scheduled(store, svc) == ["7"]
    svc.enqueue = real_enqueue
    svc.process("7", trigger="nightly")
    now = shown()
    assert now["c1"].endswith("It took a week.")  # their fix flows in
    assert now["c2"].endswith("in Rockland.")  # your change stays
    assert "c3" not in now and {"c4", "c5"} <= set(now)  # still hidden; new ones in
    assert set(ours) <= set(now) and len(now) == 6
    # A player mixing sources is told where each note comes from; a community note changed here is this server's.
    frm = {n["id"]: n["from"] for n in c.get("/api/v1/plex/7/notes?set=all&level=heavy&source=both").json()["notes"]}
    assert frm["c1"] == frm["c4"] == frm["c5"] == "community" and frm["c2"] == "server"
    assert {frm[i] for i in ours if i in frm} <= {"server"}
    # Shown in a translation, a community note is still the community's (it was compared with the original wording).
    community["notes"][3]["translations"] = {"es": {"text": "Una unidad filmó la costa.", "origin": "human",
                                                    "reviewed": True}}
    fresh()
    es = {n["id"]: n["from"] for n in c.get("/api/v1/plex/7/notes?set=all&level=heavy&source=both&lang=es").json()["notes"]}
    assert es == {"c4": "community"}, es
    del community["notes"][3]["translations"]
    fresh()

    assert {c.get("/api/ui/items/7").json()["from"][i] for i in ours} == {"yours"}  # not shared yet
    # 5. Share: only your two notes, in one link, never the community's own or your edit of theirs.
    sh = c.get("/api/ui/items/7/share").json()
    assert sh["notes"] == 2 and len(sh["links"]) == 1 and "template=notes.yml" in sh["links"][0]
    from urllib.parse import parse_qs, urlparse
    sent = json.loads(parse_qs(urlparse(sh["links"][0]).query)["notes"][0])
    assert [n["text"] for n in sent] == [facts[3], facts[4]] and "id" not in sent[0]
    # The issue's title says how many notes plainly: "Home Alone (8)" read as a year or a sequel.
    assert parse_qs(urlparse(sh["links"][0]).query)["title"][0].endswith(", 2 notes")
    assert c.get("/api/ui/items/7").json()["state"]["progress"] == 1  # a finished title isn't 57% done
    rt = (store.load_track("movies/tt0000007").get("reference") or {}).get("runtime_ms")
    assert not rt or parse_qs(urlparse(sh["links"][0]).query)["runtime"][0].startswith("0:")

    # 6a. The community merges them but hasn't reviewed them (not in its official list, so they wouldn't play):
    # your copies keep playing, the waiting ones don't double up, and they aren't offered for sharing again.
    waiting = dict(community, notes=community["notes"] + [dict(note("s1", 2, facts[3]), reviewed=False),
                                                          dict(note("s2", 4, facts[4]), reviewed=False)])
    community = waiting
    fresh()
    now = shown()
    assert set(ours) <= set(now) and not {"s1", "s2"} & set(now) and len(now) == 6
    assert c.get("/api/ui/items/7/share").json()["notes"] == 0
    labels = c.get("/api/ui/items/7").json()["from"]  # the page says they wait for the community, not for you
    assert {labels[i] for i in ours} == {"shared"}

    # 6b. Once reviewed, the community's versions take over: they show once, and there's nothing left to share.
    community = dict(waiting, official=waiting["official"] + ["s1", "s2"])
    fresh()
    now = shown()
    assert {"s1", "s2"} <= set(now) and not set(ours) & set(now) and len(now) == 6
    assert c.get("/api/ui/items/7/share").json()["notes"] == 0
    assert set(ours) <= {n["id"] for n in store.load_track("movies/tt0000007")["notes"]}  # still saved here


def test_servers_that_saved_a_copy_of_community_notes_let_go_of_it(tmp_path):
    store, svc, c, video = _import_setup(tmp_path)
    store.update_settings(community_enabled=True)
    community = {"format": "factrack-bundle/0.2", "title": "Film", "ids": {"imdb": "tt0000007"},
                 "license": "CC-BY-SA-4.0", "reference": {"runtime_ms": 2_403_000}, "official": ["c1"],
                 "notes": [dict(_note("c1", 601_000, "Where were you on the night of the storm?", 600_000),
                                text="The storm used two wind machines and a rain tower.")]}
    store.save_track("movies/tt0000007", community)  # what older servers did
    svc.fetch_community = lambda key, url=None: community
    assert svc.process("7")["status"] == "ready" and store.load_track("movies/tt0000007") is None


def test_regenerate_replaces_only_the_ais_earlier_notes(tmp_path, monkeypatch):
    store, svc, c, video = _import_setup(tmp_path)
    store.update_settings(ai_provider="anthropic")
    svc.llm_factory = lambda: type("L", (), {"model": "m", "complete": lambda self, s, u: "{}"})()
    import factrack.service as service_mod
    monkeypatch.setattr(service_mod, "fetch_wikipedia",
                        lambda *a, **k: type("W", (), {"name": "Wiki", "text": "x", "url": "https://x.org"})())
    monkeypatch.setattr(service_mod, "number_sources", lambda s: s)
    from factrack.generate import Note
    texts = iter(["The lighthouse scenes were shot at Point Reyes.", "A storm machine soaked the cast for three days."])

    def fake_generate(model, label, cues, sources, **kw):
        src = type("S", (), {"proof": lambda self, e: {"name": "Wiki", "url": "https://en.wikipedia.org/wiki/F",
                                                         "quote": "Filmed at Point Reyes lighthouse in 1998."}})()
        return [Note(id="n01", cue=cues[1], quote="", text=next(texts), source=src, evidence="",
                     category="location", start_ms=1_200_000)], []
    monkeypatch.setattr(service_mod, "generate_notes", fake_generate)
    assert svc.process("7", trigger="manual")["status"] == "ready"
    own = store.load_track("movies/tt0000007")
    mine = dict(own["notes"][0], id="my-own-note", origin="human", text="Written by hand about the ferry scene here.")
    own["notes"].append(mine)
    store.save_track("movies/tt0000007", own)

    svc.process("7", force_generate=True, trigger="manual")
    after = {n["id"]: n["text"] for n in store.load_track("movies/tt0000007")["notes"]}
    assert after == {"n01": "A storm machine soaked the cast for three days.",
                     "my-own-note": "Written by hand about the ferry scene here."}
    assert list((tmp_path).rglob("*.bak"))  # the old layer is kept


def test_a_real_subtitle_file_is_never_overwritten(tmp_path):
    store, svc, c, video = _import_setup(tmp_path)
    real = video.parent / "Film (1999).en.srt"
    before = real.read_text()
    own = {"format": "factrack/0.2", "title": "Film", "ids": {"imdb": "tt0000007"}, "license": "CC-BY-SA-4.0",
           "reference": {"runtime_ms": 2_403_000}, "official": [], "notes": []}
    store.save_track("movies/tt0000007", own)
    store.update_settings(sub_lang="en")
    r = svc.publish("7")
    assert r["status"] == "error" and "isn't a Factrack file" in r["message"]
    assert real.read_text() == before
    store.update_settings(sub_lang="zxx")
    assert svc.publish("7")["status"] in ("ready", "empty")
    assert real.read_text() == before


def test_queue_restart_and_outages_dont_bypass_limits_or_lose_notes(tmp_path):
    import httpx
    from factrack.config import Store
    from factrack.service import Service
    store, svc, c, video = _import_setup(tmp_path)
    # Queued twice: one place in the queue, and the button press wins over the nightly check.
    svc._ensure_worker = lambda: None
    svc.enqueue("7", "nightly")
    svc.enqueue("7", "manual")
    svc.enqueue("7", "nightly")
    assert svc.queue.qsize() == 1 and svc._triggers["7"] == "manual"
    # A restart: nothing stays "queued" or "working" forever.
    store.set_state("7", status="working", message="Writing and checking notes")
    Service(store)
    assert store.get_state("7")["status"] == "new"
    # GitHub down: not cached as "no community notes", and the AI isn't asked instead.
    store.update_settings(community_enabled=True, ai_provider="anthropic")
    svc2 = Service(store, http_transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    svc2.items = svc.items
    svc2.llm_factory = lambda: (_ for _ in ()).throw(AssertionError("the AI must not be asked"))
    r = svc2.process("7", trigger="manual")
    assert r["status"] == "missing" and "Couldn't reach the community" in r["message"]
    assert not svc2._community


def test_other_web_sites_cant_press_buttons_or_read_settings(tmp_path):
    store, svc, c, video = _import_setup(tmp_path)
    evil = {"origin": "http://evil.example"}
    assert c.post("/api/ui/settings", json={"ai_base_url": "http://evil.example"}, headers=evil).status_code == 403
    assert c.post("/api/ui/items/7/run?regenerate=true", headers=evil).status_code == 403
    assert c.post("/api/ui/settings", json={"sub_prefix": "i "}, headers={"origin": "null"}).status_code == 403
    assert c.post("/api/ui/settings", json={"sub_prefix": "i "}, headers={"origin": "http://testserver"}).status_code == 200
    assert c.post("/api/ui/settings", json={"sub_prefix": "i "}).status_code == 200  # apps and Plex send no Origin
    assert "access-control-allow-origin" not in c.get("/api/ui/settings", headers=evil).headers
    assert c.get("/api/v1/tracks", headers=evil).headers.get("access-control-allow-origin") == "*"  # apps still can


def test_setup_asks_for_a_password_and_names_no_other_product(tmp_path):
    store, svc, c, video = _import_setup(tmp_path)
    page = c.get("/setup").text
    assert 'id="pw-new"' in page and "AMC" not in page
    assert "Factrack " in c.get("/settings").text  # the footer shows the version


def test_short_notes_with_the_same_words_are_the_same_fact():
    from factrack.service import same_fact
    assert same_fact("Tom Cruise did his own stunts.", "Tom Cruise did his own stunts")
    assert not same_fact("Tom Cruise did his own stunts.", "Ken Watanabe did his own stunts.")


def test_track_ids_cant_reach_files_outside_tracks(tmp_path):
    store, svc, c, video = _import_setup(tmp_path)
    (tmp_path / "config" / "secret.json").write_text('{"notes": [], "official": []}')
    for u in ("/api/v1/tracks/..%2Fsecret", "/api/v1/tracks/..%2Fsettings/bundle", "/api/v1/tracks/movies%2F..%2F..%2Fsecret",
              "/api/v1/tracks/..%2F..%2Fetc%2Fpasswd.srt"):
        assert c.get(u).status_code == 404, u
    with pytest.raises(KeyError):
        store.track_path("movies/../../settings")


def test_an_optional_password_guards_the_pages_but_not_apps(tmp_path):
    store, svc, c, video = _import_setup(tmp_path)
    store.update_settings(setup_complete=True)
    assert c.get("/api/ui/settings").status_code == 200  # no password yet
    assert c.post("/api/ui/settings", json={"ui_password_hash": "x"}).status_code == 200
    assert not store.settings.ui_password_hash  # can't be set through ordinary settings
    assert c.post("/api/ui/password", json={"new": "short"}).status_code == 400
    assert c.post("/api/ui/password", json={"new": "correct horse"}).status_code == 200
    assert c.get("/api/ui/settings").json()["ui_password_set"] is True  # this browser is signed in
    assert "correct horse" not in (tmp_path / "config" / "settings.json").read_text()

    from fastapi.testclient import TestClient
    from factrack.web.app import create_app
    other = TestClient(create_app(store, svc, background=False))
    assert other.get("/api/ui/settings").status_code == 401
    r = other.get("/settings", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    assert other.get("/login").status_code == 200
    assert other.get("/api/v1/tracks").status_code == 200  # apps keep working
    assert other.get("/healthz").status_code == 200
    assert other.post("/api/ui/login", json={"password": "wrong"}).status_code == 401
    assert other.post("/api/ui/login", json={"password": "correct horse"}).status_code == 200
    assert other.get("/api/ui/settings").status_code == 200
    # A new password signs everyone else out; removing it needs the current one.
    for incomplete in ({"current": "correct horse"}, {"current": "correct horse", "new": None}):
        assert c.post("/api/ui/password", json=incomplete).status_code == 400
        assert store.settings.ui_password_hash
    assert c.post("/api/ui/password", json={"current": "nope", "new": ""}).status_code == 403
    assert c.post("/api/ui/password", json={"current": "correct horse", "new": "battery staple"}).status_code == 200
    assert other.get("/api/ui/settings").status_code == 401
    assert c.post("/api/ui/password", json={"current": "battery staple", "new": ""}).status_code == 200
    assert other.get("/api/ui/settings").status_code == 200


def test_pages_only_answer_at_home_addresses_until_a_password_is_set(tmp_path, monkeypatch):
    """DNS rebinding: a web page pointing its own domain at this server must not reach the pages or settings."""
    from factrack.web import auth
    for h in ("192.168.1.20:8642", "127.0.0.1", "[::1]:8642", "localhost:8642", "tower", "tower.local:8642",
              "nas.home.arpa", "box.lan", "media.tail1234.ts.net"):
        assert auth.host_is_local(h), h
    for h in ("evil.example.com", "evil.example.com:8642", "192.168.1.20.nip.io", "", "x.localhost.evil.com"):
        assert not auth.host_is_local(h), h
    store, svc, c, video = _import_setup(tmp_path)
    store.update_settings(setup_complete=True)
    evil = {"host": "evil.example.com:8642"}
    r = c.get("/api/ui/settings", headers=evil)
    assert r.status_code == 403 and "FACTRACK_ALLOWED_HOSTS=evil.example.com" in r.json()["detail"]
    assert c.post("/api/ui/settings", json={"ai_base_url": "https://evil.example.com"}, headers=evil).status_code == 403
    assert "isn't allowed yet" in c.get("/settings", headers=evil).text
    assert c.get("/api/ui/settings", headers={"host": "tower", "x-forwarded-host": "evil.example.com"}).status_code == 403
    assert c.get("/api/v1/tracks", headers=evil).status_code == 200  # apps work at any address
    assert c.get("/healthz", headers=evil).status_code == 200
    assert c.get("/api/ui/settings", headers={"host": "192.168.1.20:8642"}).status_code == 200
    monkeypatch.setenv("FACTRACK_ALLOWED_HOSTS", "factrack.example.org, evil.example.com")
    assert c.get("/api/ui/settings", headers=evil).status_code == 200
    monkeypatch.delenv("FACTRACK_ALLOWED_HOSTS")
    assert c.post("/api/ui/password", json={"new": "correct horse"}).status_code == 200
    assert c.get("/api/ui/settings", headers=evil).status_code == 200  # signed in: the cookie can't be borrowed


def test_sign_in_locks_after_many_wrong_passwords(tmp_path):
    store, svc, c, video = _import_setup(tmp_path)
    assert c.post("/api/ui/password", json={"new": "correct horse"}).status_code == 200
    import time as _t
    real = _t.sleep
    _t.sleep = lambda s: None
    try:
        codes = [c.post("/api/ui/login", json={"password": f"guess{i}"}).status_code for i in range(11)]
        assert codes[:10] == [401] * 10 and codes[10] == 429
        r = c.post("/api/ui/login", json={"password": "correct horse"})
        assert r.status_code == 429 and "Wait 10 minutes" in r.json()["detail"]
        # Locked for that address only: the owner on their own phone still signs in
        from fastapi.testclient import TestClient
        phone = TestClient(c.app, client=("192.168.1.31", 50000))
        assert phone.post("/api/ui/login", json={"password": "correct horse"}).status_code == 200
    finally:
        _t.sleep = real


def test_restore_keeps_the_other_rejections_and_survives_reopening(tmp_path):
    store, svc, c, _ = _import_setup(tmp_path)
    key = "movies/tt0000007"
    first = {"text": "The lamp was on loan from the coast guard museum.", "reason": "missing proof"}
    second = {"text": "A second crew filmed the storm.", "reason": "unverified"}
    store.save_track(key, {"format": "factrack-bundle/0.2", "title": "Film", "ids": {"imdb": "tt0000007"},
                           "license": "CC-BY-SA-4.0", "reference": {"runtime_ms": 2_403_000},
                           "notes": [], "official": [], "rejected": [first, second]})
    original = c.get("/api/ui/items/7").json()
    draft = original["track"]
    note = draft["rejected"].pop(0)
    draft["notes"].append({"id": "restored", "start_ms": 600000, "duration_ms": 9000,
                           "lang": "en", "text": note["text"], "origin": "human", "category": "other", "reviewed": False,
                           "anchor": {"text": "Where were you on the night of the storm?", "cue_start_ms": 600000},
                           "sources": [{"name": "Museum", "url": "https://example.org/lamp",
                                        "quote": "The museum lent its lamp for filming."}]})
    url = "/api/ui/items/7/track?rev=" + original["track_rev"]
    result = c.put(url, json=draft)
    assert result.status_code == 200, result.text
    reopened = c.get("/api/ui/items/7").json()["track"]
    assert [n["id"] for n in reopened["notes"]] == ["restored"]
    assert reopened["rejected"] == [second]
    assert c.put(url, json=draft).status_code == 409
    assert store.load_track(key)["rejected"] == [second]
    # Older clients can omit the list. Missing fields or unrelated edits must never clear it.
    for rejected in (None, [], [dict(second, text="Changed")]):
        payload = {k: v for k, v in reopened.items() if k != "rejected"}
        if rejected is not None:
            payload["rejected"] = rejected
        assert c.put("/api/ui/items/7/track", json=payload).status_code == 200
        assert store.load_track(key)["rejected"] == [second]


def test_backups_can_be_restored_and_restoring_is_undoable(tmp_path):
    store, svc, c, video = _import_setup(tmp_path)
    key = "movies/tt0000007"
    first = {"format": "factrack/0.2", "title": "Film", "ids": {"imdb": "tt0000007"}, "license": "CC-BY-SA-4.0",
             "reference": {"runtime_ms": 2_403_000}, "official": [], "notes": []}
    store.save_track(key, first)
    store.backup_track(key)
    store.save_track(key, dict(first, title="Changed"))
    bak = c.get("/api/ui/items/7/backups").json()
    assert len(bak) == 1 and bak[0]["notes"] == 0
    assert c.post("/api/ui/items/7/restore?backup=../x").status_code == 400
    assert c.post(f"/api/ui/items/7/restore?backup={bak[0]['id']}").status_code == 200
    assert store.load_track(key)["title"] == "Film"
    assert len(c.get("/api/ui/items/7/backups").json()) == 2  # what was there is a backup now


def test_no_community_notes_is_remembered_only_briefly(tmp_path):
    store, svc, c, video = _import_setup(tmp_path)
    calls = []
    svc.community_sources = lambda: [("default", "https://x/dist")]
    svc.fetch_community = lambda key, url=None: calls.append(key)  # not published yet: None
    svc.community_bundles("movies/tt0000007")
    svc.community_bundles("movies/tt0000007")
    assert len(calls) == 1
    k, (t, b, *rest) = next(iter(svc._community.items()))
    svc._community[k] = (t - svc.MISSING_CACHE_S - 1, b, *rest)  # a few minutes later
    svc.community_bundles("movies/tt0000007")
    assert len(calls) == 2
    svc.forget_community("movies/tt0000007")  # pressing a button reads it afresh
    svc.community_bundles("movies/tt0000007")
    assert len(calls) == 3


def test_the_ai_is_told_what_the_community_covers_and_repeats_are_dropped(tmp_path, monkeypatch):
    store, svc, c, video = _import_setup(tmp_path)
    store.update_settings(ai_provider="anthropic", community_enabled=True)
    community = {"format": "factrack-bundle/0.2", "title": "Film", "ids": {"imdb": "tt0000007"},
                 "license": "CC-BY-SA-4.0", "reference": {"runtime_ms": 2_403_000}, "official": ["c1"],
                 "notes": [dict(_note("c1", 1_201_000, "I was fixing the old lighthouse lamp.", 1_200_000),
                                text="The firelight in the midnight raid came from portable LEDs hidden on set.")]}
    svc.fetch_community = lambda key, url=None: community
    svc.llm_factory = lambda: type("L", (), {"model": "m", "complete": lambda self, s, u: "{}"})()
    import factrack.service as service_mod
    monkeypatch.setattr(service_mod, "fetch_wikipedia",
                        lambda *a, **k: type("W", (), {"name": "Wiki", "text": "x", "url": "https://x.org"})())
    monkeypatch.setattr(service_mod, "number_sources", lambda s: s)
    from factrack.generate import Note
    told = {}

    def fake_generate(model, label, cues, sources, covered=None, **kw):
        told["covered"] = covered
        src = type("S", (), {"proof": lambda self, e: {"name": "Wiki", "url": "https://en.wikipedia.org/wiki/F",
                                                         "quote": "Filmed at Point Reyes lighthouse in 1998."}})()
        mk = lambda i, text, at: Note(id=i, cue=cues[1], quote="", text=text, source=src, evidence="",  # noqa: E731
                                      category="production", start_ms=at)
        return [mk("n01", "For the midnight raid, the crew rigged portable LEDs to stand in for firelight.", 1_260_000),
                mk("n02", "The lighthouse scenes were shot at Point Reyes.", 600_000)], []
    monkeypatch.setattr(service_mod, "generate_notes", fake_generate)
    svc.process("7", force_generate=True, trigger="manual")
    assert told["covered"] == ["The firelight in the midnight raid came from portable LEDs hidden on set."]
    own = store.load_track("movies/tt0000007")
    assert [n["text"] for n in own["notes"]] == ["The lighthouse scenes were shot at Point Reyes."]
    assert any("repeats" in r["reason"] for r in own["rejected"])


def test_a_big_library_is_sent_in_pages_compressed_and_static_files_are_cached(tmp_path):
    from fastapi.testclient import TestClient
    from factrack.config import Store
    from factrack.plex import PlexItem
    from factrack.service import Service
    from factrack.web.app import create_app

    store = Store(tmp_path)
    svc = Service(store)
    svc.items.update({str(k): PlexItem(str(k), f"Film {k:04d}", 2000, "movie", [], imdb=f"tt{k}") for k in range(1, 501)})
    c = TestClient(create_app(store, svc, background=False))
    r = c.get("/api/ui/items?limit=200", headers={"Accept-Encoding": "gzip"})
    body = r.json()
    assert len(body["items"]) == 200 and body["matching"] == 500 and sum(body["counts"].values()) == 500
    assert r.headers.get("content-encoding") == "gzip"
    assert len(c.get("/api/ui/items").json()["items"]) == 500  # apps that ask for no limit still get everything
    assert c.get("/api/ui/items?q=Film 0007&limit=200").json()["matching"] == 1
    s = c.get("/static/app.js")
    assert s.status_code == 200 and "max-age=3600" in s.headers["cache-control"]
    assert "server_clock" in c.get("/api/ui/settings").json()


def test_tv_episodes_work_like_movies_from_plex_to_notes(tmp_path):
    """An episode end to end: Plex's numbers and ids, import, the subtitle next to the episode, the player API, the
    community's episode notes fitted to this copy, and episodes Plex couldn't number or match."""
    import json
    import httpx
    from fastapi.testclient import TestClient
    from factrack.config import Store
    from factrack.plex import PlexItem, PlexServer
    from factrack.service import Service
    from factrack.web.app import create_app

    # Plex's answer for a TV library: shows (with ids), then episodes, one numbered by date and one with no numbers.
    show = {"ratingKey": 100, "title": "Harbor Watch", "Guid": [{"id": "tmdb://4242"}]}  # no IMDb id, TMDB only
    eps = [{"ratingKey": 101, "title": "Pilot", "grandparentRatingKey": 100, "parentIndex": 1, "index": 2,
            "Media": [{"Part": [{"file": "/tv/Harbor Watch/Season 01/Harbor Watch - S01E02.mkv"}]}]},
           {"ratingKey": 102, "title": "Special", "grandparentRatingKey": 100, "parentIndex": 0, "index": 1},
           {"ratingKey": 103, "title": "Unnumbered", "grandparentRatingKey": 100}]

    def plex(req):
        t = req.url.params.get("type")
        return httpx.Response(200, json={"MediaContainer": {"Metadata": [show] if t == "2" else eps if t == "4" else []}})
    items = {i.rating_key: i for i in PlexServer("http://plex", "t", "c", transport=httpx.MockTransport(plex)).episodes("2")}
    assert items["101"].track_key == "tv/tmdb-4242/s01e02" and items["101"].label == "Harbor Watch S01E02 · Pilot"
    assert items["102"].track_key == "tv/tmdb-4242/s00e01"  # specials are season 0
    assert items["103"].track_key is None and items["103"].label == "Harbor Watch · Unnumbered"
    assert "season and episode number" in items["103"].unmatched_reason()
    # a show Plex only knows by its TVDB id (older libraries using the TheTVDB agent)
    tvdb_show = {"ratingKey": 200, "title": "Old Agent Show", "Guid": [{"id": "tvdb://81189"}]}
    tvdb_ep = {"ratingKey": 201, "title": "One", "grandparentRatingKey": 200, "parentIndex": 2, "index": 3}
    only = PlexServer("http://plex", "t", "c", transport=httpx.MockTransport(lambda r: httpx.Response(200, json={
        "MediaContainer": {"Metadata": [tvdb_show] if r.url.params.get("type") == "2" else [tvdb_ep]}}))).episodes("3")
    assert only[0].track_key == "tv/tvdb-81189/s02e03"
    assert PlexItem(rating_key="9", title="x", year=None, kind="episode", files=[], season=1, episode=1).unmatched_reason() \
        .startswith("Plex has no IMDb, TMDB or TVDB ID for this show")

    folder = tmp_path / "tv" / "Harbor Watch" / "Season 01"
    folder.mkdir(parents=True)
    video = folder / "Harbor Watch - S01E02.mkv"
    video.write_bytes(b"")
    lines = ["The harbor lights went out at nine.", "Who signed the logbook last night?",
             "Nobody comes down to the docks anymore.", "Then whose boat is that?"]
    (folder / "Harbor Watch - S01E02.en.srt").write_text("".join(
        f"{i}\n00:{10 * i:02d}:00,000 --> 00:{10 * i:02d}:03,000\n{t}\n\n" for i, t in enumerate(lines, 1)))
    store = Store(tmp_path / "config")
    store.update_settings(plex_url="http://plex:32400", plex_token="t", path_mappings={"/tv": str(tmp_path / "tv")},
                          community_enabled=False)
    svc = Service(store, plex_transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    svc.items.update(items)
    c = TestClient(create_app(store, svc, background=False))

    src = {"name": "Wikipedia: Harbor Watch", "url": "https://en.wikipedia.org/wiki/Harbor_Watch",
           "quote": "The docks scenes were filmed in Portsmouth, New Hampshire, during the winter of 2008."}
    paste = json.dumps({"notes": [{"time": "0:20:01", "text": "The docks were really Portsmouth, New Hampshire, shot in winter 2008.",
                                   "source": src}]})
    r = c.post("/api/ui/items/101/import", json={"text": paste, "apply": True}).json()
    assert r["applied"] and r["timed_to"].startswith("the subtitle file"), r
    saved = store.load_track("tv/tmdb-4242/s01e02")
    assert saved["ids"] == {"tmdb": 4242} and saved["episode"] == {"season": 1, "episode": 2} and saved["title"] == "Harbor Watch"
    assert "ⓘ" in (folder / "Harbor Watch - S01E02.zxx.srt").read_text()

    notes = c.get("/api/v1/plex/101/notes").json()
    assert [n["start_ms"] for n in notes["notes"]] == [1_201_000]
    assert "S01E02" in notes["notes"][0]["contribute_url"] and "tmdb" not in notes["notes"][0]["contribute_url"].split("imdb=")[0]
    assert "imdb=tmdb-4242" in notes["notes"][0]["contribute_url"]  # a show with no IMDb page can still be shared
    assert all("imdb=tmdb-4242" in u for u in c.get("/api/ui/items/101/share").json()["links"])
    assert c.get("/api/v1/tracks/tv/tmdb-4242/s01e02").status_code == 200
    assert c.get("/api/v1/tracks/tv/tmdb-4242/s01e02.srt").text.startswith("1\n")
    assert c.get("/api/v1/tracks/tv/tmdb-4242/../../settings").status_code == 404

    page = c.get("/api/ui/items").json()["items"]
    assert {i["rating_key"]: i["label"] for i in page}["103"] == "Harbor Watch · Unnumbered"
    assert c.get("/api/ui/items/103").json()["unmatched"].startswith("Plex has no season and episode number")
    assert c.get("/api/ui/items/101").json()["unmatched"] is None
    assert c.get("/api/ui/items/103/backups").json() == []  # the page asks on load; no 404 noise
    gone = c.get("/title/999")
    assert gone.status_code == 404 and "This title isn't here" in gone.text and "Back to the Library" in gone.text
    assert c.post("/api/ui/items/103/run").status_code == 200
    svc.process("103", "manual")
    assert "season and episode number" in store.get_state("103")["message"]


def test_damaged_or_odd_files_on_disk_never_lose_data(tmp_path, caplog):
    """Upgrades and crashes: a hand-edited settings file, a damaged one, a damaged track, and endless backups."""
    import json
    from factrack.config import Store
    (tmp_path / "settings.json").write_text(json.dumps({"plex_url": "http://plex:32400", "plex_token": "keep-me",
                                                         "max_notes": "lots", "min_gap_s": 30.0, "auto_new_media": "yes",
                                                         "an_old_setting": 1}))
    s = Store(tmp_path).settings
    assert s.plex_token == "keep-me" and s.plex_url == "http://plex:32400"  # what fits is kept
    assert s.max_notes == Store(tmp_path / "x").settings.max_notes and s.min_gap_s == 30 and isinstance(s.min_gap_s, int)
    assert "max_notes should be int" in caplog.text

    (tmp_path / "settings.json").write_text('{"plex_token": "keep-me", ')  # cut off mid-write
    st = Store(tmp_path)
    assert st.settings.plex_token == "" and list(tmp_path.glob("settings.json.broken-*"))
    assert "keep-me" in list(tmp_path.glob("settings.json.broken-*"))[0].read_text()

    key = "movies/tt0000001"
    st.save_track(key, {"format": "factrack-bundle/0.2", "title": "T", "ids": {"imdb": "tt0000001"}, "notes": []})
    st.track_path(key).write_bytes(b"\xff\xfe not json")
    assert st.load_track(key) is None and list(st.track_path(key).parent.glob("tt0000001.json.broken-*"))

    st.save_track(key, {"format": "factrack-bundle/0.2", "title": "T", "ids": {"imdb": "tt0000001"}, "notes": []})
    for _ in range(Store.KEEP_BACKUPS + 15):
        st.backup_track(key)
    assert len(st.backups(key)) == Store.KEEP_BACKUPS
    assert not list(st.track_path(key).parent.glob("*.tmp"))


def test_web_players_on_other_sites_get_what_the_spec_promises(tmp_path):
    """SPEC 10 from a browser app on another site: discovery and fit are readable, bad values are plain 400s."""
    store, svc, c, video = _import_setup(tmp_path)
    store.save_track("movies/tt0111161", {"format": "factrack-bundle/0.2", "title": "T", "ids": {"imdb": "tt0111161"},
                                          "reference": {"runtime_ms": 7_200_000}, "license": "CC-BY-SA-4.0", "official": ["a"],
                                          "notes": [{"id": "a", "start_ms": 60_000, "duration_ms": 8000, "lang": "en",
                                                     "text": "A fact about this film's shoot.", "origin": "human", "reviewed": True,
                                                     "anchor": {"text": "Hello there.", "cue_start_ms": 60_000},
                                                     "sources": [{"name": "W", "url": "https://en.wikipedia.org/w/index.php?oldid=1",
                                                                  "quote": "A passage long enough to count as proof."}]}]})
    site = {"Origin": "https://player.example"}
    assert c.get("/.well-known/factrack", headers=site).headers.get("access-control-allow-origin") == "*"
    r = c.post("/api/v1/tracks/movies/tt0111161/fit", content="1\n00:01:00,000 --> 00:01:03,000\nHello there.\n",
               headers={"content-type": "text/plain", **site})
    assert r.status_code == 200 and r.headers.get("access-control-allow-origin") == "*" and r.json()["stats"]["anchored"] == 1
    for url, said in (("/api/v1/tracks/movies/tt0111161?spoilers=maybe", "spoilers must be true or false"),
                      ("/api/v1/tracks/movies/tt0111161.srt?top=sideways", "top must be true or false"),
                      ("/api/v1/tracks/movies/tt0111161/notes?from_ms=abc", "from_ms must be a whole number")):
        r = c.get(url)
        assert r.status_code == 400 and r.json() == {"detail": said}, (url, r.text)
    # the settings pages' own API still refuses other sites
    assert c.post("/api/ui/settings", json={"max_notes": 5}, headers=site).status_code == 403
    assert c.post("/api/v1/plex/webhook", data={"payload": "{}"}, headers=site).status_code == 403


def test_the_webhook_needs_its_key(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from factrack.config import Store
    from factrack.service import Service
    import factrack.web.app as appmod
    store = Store(tmp_path)
    svc = Service(store)
    app = appmod.create_app(store, svc, background=False)
    c = TestClient(app)
    key = store.settings.webhook_key
    assert len(key) >= 20 and key in store.settings.secrets()
    shown = c.get("/api/ui/settings").json()
    assert shown["webhook_path"] == "/api/v1/plex/webhook?key=" + key and "webhook_key" not in shown
    body = {"payload": json.dumps({"event": "media.play", "Metadata": {"ratingKey": "1"}})}
    assert c.post("/api/v1/plex/webhook", data=body).status_code == 403
    assert c.post("/api/v1/plex/webhook?key=wrong", data=body).status_code == 403
    assert c.post("/api/v1/plex/webhook?key=%C3%A9%F0%9F%98%80", data=body).status_code == 403  # odd key: refused, not 500
    assert c.post("/api/v1/plex/webhook?key=%ED%A0%80", data=body).status_code == 403
    assert c.post(shown["webhook_path"], data=body).json() == {"ok": True}
    for odd in ("[]", "x", "null", '{"Metadata": "x"}', '"text"', "[" * 5000):
        r = c.post(shown["webhook_path"], data={"payload": odd})
        assert r.status_code == 200 and r.json() == {"ok": False}, odd
    r = c.post(shown["webhook_path"], files={"payload": ("p.json", b"{}", "application/json")})
    assert r.status_code == 200 and r.json() == {"ok": False}
    # the settings page can't change or blank it
    c.post("/api/ui/settings", json={"webhook_key": ""})
    assert store.settings.webhook_key == key
    assert Store(tmp_path).settings.webhook_key == key  # kept across restarts


def test_the_saved_plex_token_only_goes_to_your_own_plex(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from factrack.config import Store
    from factrack.service import Service
    import factrack.web.app as appmod
    store = Store(tmp_path)
    store.update_settings(plex_token="saved-token", plex_url="http://192.168.1.5:32400")
    sent = []

    class FakePlex:
        def __init__(self, url, token, *a, **k):
            self.url, self.token = url, token

        def identity(self):
            sent.append((self.url, self.token))
            return {"name": "Home"}

    monkeypatch.setattr(appmod.plexmod, "PlexServer", FakePlex)
    c = TestClient(appmod.create_app(store, Service(store), background=False))
    r = c.post("/api/ui/plex/connect", json={"url": "https://evil.example.com"})
    assert r.status_code == 502 and "paste the token" in r.json()["detail"] and sent == []
    for url in ("http://10.0.0.9:32400", "http://tower:32400", "http://nas.local:32400", "http://[::1]:32400",
                "http://192.168.1.5:32400"):
        assert c.post("/api/ui/plex/connect", json={"url": url}).status_code == 200, url
    assert all(t == "saved-token" for _, t in sent)
    sent.clear()
    r = c.post("/api/ui/plex/connect", json={"url": "https://plex.example.com", "token": "pasted"})
    assert r.status_code == 200 and sent == [("https://plex.example.com", "pasted")]
    assert c.post("/api/ui/plex/connect", json={"urls": "http://10.0.0.9"}).status_code == 400


def test_sign_in_cookie_is_secure_on_https(tmp_path):
    from fastapi.testclient import TestClient
    from factrack.config import Store
    from factrack.service import Service
    import factrack.web.app as appmod
    store = Store(tmp_path)
    c = TestClient(appmod.create_app(store, Service(store), background=False))
    r = c.post("/api/ui/password", json={"new": "correct horse"})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "secure" not in cookie
    r = c.post("/api/ui/login", json={"password": "correct horse"}, headers={"x-forwarded-proto": "https"})
    assert "; secure" in r.headers["set-cookie"].lower()
    # a cookie with odd characters is just "not signed in", never a server error
    fresh = TestClient(appmod.create_app(store, Service(store), background=False))
    assert fresh.get("/api/ui/settings", headers={"cookie": b"factrack_session=\xe9\xff"}).status_code == 401


def test_an_app_can_have_notes_written_and_follow_along_as_they_arrive(tmp_path, monkeypatch):
    """Factrack for Apple TV's "Generate notes" button: the stretch the viewer is about to watch is written first and
    can be shown while the rest is written; progress reads plainly; the limits and the owner's switch still apply."""
    import time
    import factrack.service as service_mod
    from factrack.generate import Note
    store, svc, c, video = _import_setup(tmp_path)
    monkeypatch.setattr(svc, "_ensure_worker", lambda: None)  # run the queue by hand below
    svc.llm_factory = lambda: type("L", (), {"model": "m", "complete": lambda self, s, u: "{}"})()

    assert c.get("/.well-known/factrack").json()["generate"] is False
    r = c.post("/api/v1/plex/7/generate").json()
    assert not r["started"] and not r["can_start"] and "no AI" in r["reason"]
    store.update_settings(ai_provider="anthropic", ai_when="ask", ai_daily_limit=1)
    assert c.get("/.well-known/factrack").json()["generate"] is True
    assert c.get("/api/v1/plex/7/generate").json()["state"] == "idle"
    assert c.post("/api/v1/plex/404/generate").status_code == 404
    assert c.post("/api/v1/plex/7/generate?from_ms=-1").status_code == 400
    # a web page at a domain pointed at this server (DNS rebinding) can't spend AI credits, password or not
    evil = {"origin": "http://evil.example:8642", "host": "evil.example:8642"}
    r = c.post("/api/v1/plex/7/generate", headers=evil)
    assert r.status_code == 403 and "home-network address" in r.json()["detail"]
    assert c.post("/api/v1/plex/7/generate?from_ms=-1", headers={"origin": "http://192.168.1.5:8642",
                                                                   "host": "192.168.1.5:8642"}).status_code == 400
    assert c.post("/api/v1/tracks/movies/tt0111161/fit", content="", headers=evil).status_code != 403
    # a forwarded name only counts from your own proxy, for a name you listed
    spoof = {"origin": "https://evil.example", "x-forwarded-host": "evil.example", "host": "192.168.1.5:8642"}
    assert c.post("/api/v1/plex/7/generate", headers=spoof).status_code == 403
    pre = c.options("/api/v1/plex/7/generate", headers={"origin": "https://evil.example",
                                                       "access-control-request-method": "POST",
                                                       "access-control-request-headers": "x-forwarded-host"})
    assert "x-forwarded-host" not in pre.headers.get("access-control-allow-headers", "").lower()

    monkeypatch.setattr(service_mod, "fetch_wikipedia",
                        lambda *a, **k: type("W", (), {"name": "Wiki", "text": "x", "url": "https://x.org"})())
    monkeypatch.setattr(service_mod, "number_sources", lambda s: s)
    src = type("S", (), {"proof": lambda self, e: {"name": "Wiki", "url": "https://en.wikipedia.org/wiki/F",
                                                     "quote": "Filmed at Point Reyes lighthouse in 1998."}})()
    calls = []

    def fake_generate(model, label, cues, sources, max_notes=20, part="", first_id=1, placed_ms=None, covered=None, **kw):
        calls.append((part, [q.start_ms for q in cues], max_notes, first_id, list(placed_ms or [])))
        kw["log"]("Asking the model for notes...")
        if len(calls) == 2:  # while the rest is being written, the first stretch's notes can already be shown
            mid = c.get("/api/v1/plex/7/generate").json()
            assert mid["state"] == "working" and mid["notes"] == 1 and mid["unreviewed"], mid
            assert mid["covered"] == [[0, 801_000]] and 0.5 <= mid["progress"] < 1
            assert "Part 2 of 2" in mid["message"]
            shown = c.get("/api/v1/plex/7/notes").json()["notes"]
            assert [n["text"] for n in shown] == ["The lighthouse lamp was a real 1890s lens."]
            assert shown[0]["sources"][0]["quote"] and shown[0]["reviewed"] is False
        cue = cues[0]
        return [Note(id=f"n{first_id:02}", cue=cue, quote="", source=src, evidence="", category="production",
                     start_ms=cue.start_ms, text=["The lighthouse lamp was a real 1890s lens.",
                                                  "The storm took three nights to film."][len(calls) - 1])], []
    monkeypatch.setattr(service_mod, "generate_notes", fake_generate)

    other = svc.items["7"].__class__("8", "Other", 2001, "movie", [], imdb="tt0000008")
    svc.items["8"] = other
    svc.enqueue("8", "nightly")
    r = c.post("/api/v1/plex/7/generate").json()
    assert r["started"] and r["state"] == "queued" and r["queue_position"] == 1  # ahead of the nightly check
    again = c.post("/api/v1/plex/7/generate").json()
    assert not again["started"] and again["state"] == "queued" and svc.queue.qsize() == 2
    key = svc.queue.get()
    assert key == "7"
    svc.process(key, trigger=svc._triggers.pop(key))
    assert [p[1] for p in calls] == [[600_000], [1_200_000, 1_800_000, 2_400_000]]
    assert "only 0:00 to 0:13" in calls[0][0] and "rest of the film" in calls[1][0]
    assert calls[1][3] == 2 and calls[1][4] == [600_000]  # ids stay unique; new notes keep clear of the first ones
    done = c.get("/api/v1/plex/7/generate").json()
    assert done["state"] == "done" and done["progress"] == 1 and done["notes"] == 2 and "not yet checked by a person" in done["message"]
    saved = store.load_track("movies/tt0000007")
    assert {n["id"] for n in saved["notes"]} == {"n01", "n02"} and set(saved["official"]) == {"n01", "n02"}
    assert store.usage()["auto_today"] == 1  # an app's request counts toward the limits

    # The daily limit is reached: another title says why instead of starting.
    store.update_settings(ai_daily_limit=1)
    r = c.post("/api/v1/plex/8/generate").json()
    assert r["state"] == "queued"  # already waiting (nightly): reported, not queued twice
    svc._triggers.clear()
    store.set_state("8", status="missing", message="")
    r = c.post("/api/v1/plex/8/generate").json()
    assert not r["started"] and "daily limit" in r["reason"]
    store.update_settings(ai_daily_limit=0, app_generate=False)
    r = c.post("/api/v1/plex/8/generate").json()
    assert not r["started"] and "Let apps ask for facts" in r["reason"]
    assert c.get("/.well-known/factrack").json()["generate"] is False


def test_live_parts_split_where_the_viewer_starts():
    from factrack.service import interleave, live_parts
    from factrack.srt import Cue
    cues = [Cue(i, i * 60_000, i * 60_000 + 2000, f"line {i}") for i in range(1, 101)]  # 100 minutes
    assert len(live_parts(cues, None)) == 1
    first, rest = live_parts(cues, 45 * 60_000)
    assert first[3] == (2_700_000, 3_900_000) and len(first[0]) == 20 and len(rest[0]) == 80
    assert first[0][0].start_ms == 2_700_000 and "0:45 to 1:05" in first[1]
    late = live_parts(cues, 99 * 60_000)[0]  # near the end: the last 20 minutes, not a sliver
    assert late[3][0] == 100 * 60_000 + 2000 - 20 * 60_000
    episode = [Cue(i, i * 60_000, i * 60_000 + 2000, "x") for i in range(1, 23)]  # a half-hour show
    first, rest = live_parts(episode, 0)
    assert first[3] == (0, 440_666) and [c.index for c in first[0]] == [1, 2, 3, 4, 5, 6, 7] and len(rest[0]) == 15
    assert len(live_parts([Cue(1, 60_000, 62_000, "x"), Cue(2, 120_000, 122_000, "y")], 0)) == 1  # too short to split
    assert interleave([["a1", "a2"], ["b1", "b2", "b3", "b4"]]) == ["b1", "a1", "b2", "b3", "a2", "b4"]


def test_sign_in_only_sends_you_back_to_a_page_on_this_server(tmp_path):
    from fastapi.testclient import TestClient
    from factrack.config import Store
    from factrack.service import Service
    import factrack.web.app as appmod
    store = Store(tmp_path)
    c = TestClient(appmod.create_app(store, Service(store), background=False))
    for bad in ("//evil.com", "/\\evil.com", "/%5Cevil.com", "https://evil.com", "/a%0Ab", "/\\/evil.com"):
        html = c.get("/login", params={"next": bad.replace("%5C", "\\").replace("%0A", "\n")}).text
        assert "evil.com" not in html.split("location.href")[1][:60] if "location.href" in html else True, bad
        assert 'location.href = "/"' in html, bad
    assert 'location.href = "/title/movies/tt0111161"' in c.get("/login", params={"next": "/title/movies/tt0111161"}).text
    assert c.get("/openapi.json").json()["info"]["version"] != "0.1.0"


def test_imdb_and_other_trivia_sites_are_not_accepted_as_proof(tmp_path):
    """The Last Samurai, 2026-12-02: notes pasted from an AI chat cited only IMDb trivia, and sharing sent them to the
    community, whose rules don't accept trivia sites. The paste instructions say so, the import refuses them, the
    share step leaves them out, and the title page says why."""
    import json
    from factrack.importer import only_trivia_sites, trivia_site

    assert trivia_site("https://www.imdb.com/title/tt0325710/trivia/") and trivia_site("https://m.IMDb.com/x")
    assert not trivia_site("https://en.wikipedia.org/wiki/IMDb") and not trivia_site("https://notimdb.com/")
    assert not trivia_site(None) and not only_trivia_sites([]) and not only_trivia_sites([{"url": None}])
    assert not only_trivia_sites([{"url": "https://www.imdb.com/t"}, {"url": "https://en.wikipedia.org/wiki/F"}])

    store, svc, c, video = _import_setup(tmp_path)
    t = c.get("/api/ui/items/7/import-template").text
    assert "Never IMDb or another trivia site" in t
    good = {"name": "Wikipedia: Film", "url": "https://en.wikipedia.org/wiki/Film",
            "quote": "A quote from the article that is long enough to count as proof."}
    imdb = {"name": "IMDb: Film trivia", "url": "https://www.imdb.com/title/tt0000007/trivia/",
            "quote": "A quote from the trivia page that is long enough to count as proof."}
    paste = [{"time": "0:10:30", "text": "The storm used two wind machines borrowed from a studio.", "source": imdb},
             {"time": "0:20:05", "text": "The midnight bell was recorded at a church in Maine.", "source": good}]
    r = c.post("/api/ui/items/7/import", json={"text": json.dumps(paste), "apply": True}).json()
    assert len(r["notes"]) == 1 and "trivia site" in r["problems"][0]["why"], r

    # One that got in before this rule (or was edited to IMDb by hand): kept on this server, but never shared.
    track = c.get("/api/ui/items/7").json()["track"]
    track["notes"][0]["sources"] = [imdb]
    assert c.put("/api/ui/items/7/track", json=track).status_code == 200
    d = c.get("/api/ui/items/7").json()
    assert d["trivia_only"] == [track["notes"][0]["id"]] and d["to_share"] == 0
    assert d["from"][track["notes"][0]["id"]] == "yours"  # not shared, so never "waiting for the community"
    assert c.get("/api/ui/items/7/share").json() == {"notes": 0, "links": []}


def test_settings_cant_send_saved_secrets_somewhere_else(tmp_path):
    """Connect guards the Plex token; the plain settings call must not be a way around it, nor send the AI key to a
    new address that nobody pasted the key for."""
    from fastapi.testclient import TestClient
    from factrack.config import Store
    from factrack.service import Service
    import factrack.web.app as appmod
    store = Store(tmp_path)
    store.update_settings(plex_token="saved-token", plex_url="http://192.168.1.5:32400", ai_provider="openai",
                          ai_model="gpt-6.2-sol", ai_base_url="https://api.openai.com/v1", ai_api_key="sk-proj-saved",
                          ai_api_keys={"openai": "sk-proj-saved", "anthropic": "sk-ant-saved"})
    c = TestClient(appmod.create_app(store, Service(store), background=False))
    for change in ({"plex_url": "https://evil.example.com"}, {"plex_token": "x"}):
        assert c.post("/api/ui/settings", json=change).status_code == 400
    assert store.settings.plex_url == "http://192.168.1.5:32400" and store.settings.plex_token == "saved-token"
    c.post("/api/ui/settings", json={"client_id": "other", "plex_name": "x"}).raise_for_status()
    assert store.settings.client_id != "other" and store.settings.plex_name != "x"

    # Home-network addresses and OpenAI keep the saved key
    for url in ("http://192.168.1.9:11434/v1", "http://tower:4000/v1", "https://api.openai.com/v1"):
        s = c.post("/api/ui/settings", json={"ai_base_url": url}).json()
        assert s["ai_api_key_set"] and store.settings.ai_api_key == "sk-proj-saved", url
    # Anywhere else forgets it, unless it's pasted along with the address
    s = c.post("/api/ui/settings", json={"ai_base_url": "https://evil.example.com/v1"}).json()
    assert not s["ai_api_key_set"] and store.settings.ai_api_key == "" and "openai" not in store.settings.ai_api_keys
    assert store.settings.ai_api_keys["anthropic"] == "sk-ant-saved"
    s = c.post("/api/ui/settings", json={"ai_base_url": "https://openrouter.ai/api/v1", "ai_api_key": "sk-or-new"}).json()
    assert s["ai_api_key_set"] and store.settings.ai_api_key == "sk-or-new"
    # Switching provider brings back that provider's own saved address and key, but not to a new address
    c.post("/api/ui/settings", json={"ai_provider": "anthropic"}).raise_for_status()
    s = c.post("/api/ui/settings", json={"ai_provider": "openai", "ai_base_url": "https://evil.example.com/v1"}).json()
    assert not s["ai_api_key_set"] and store.settings.ai_api_key == ""
    c.post("/api/ui/settings", json={"ai_provider": "anthropic"}).raise_for_status()
    assert store.settings.ai_api_key == "sk-ant-saved"


def test_request_bodies_are_capped_before_they_are_read(tmp_path):
    """/fit and the sign-in call need no sign-in: one huge request must not fill the server's memory."""
    from fastapi.testclient import TestClient
    from factrack.config import Store
    from factrack.service import Service
    import factrack.web.app as appmod
    store = Store(tmp_path)
    c = TestClient(appmod.create_app(store, Service(store), background=False))

    def chunks(n):
        for _ in range(n):
            yield b"y" * 100_000

    assert c.post("/api/v1/tracks/movies/tt1/fit", content=b"x" * 5_100_000).status_code == 413
    assert c.post("/api/v1/tracks/movies/tt1/fit", content=chunks(60)).status_code == 413  # no Content-Length
    assert c.post("/api/ui/login", content=chunks(200), headers={"content-type": "application/json"}).status_code == 413
    assert c.post("/api/ui/settings", json={"notes_level": "light"}).status_code == 200  # ordinary requests go through
    assert c.post("/api/v1/tracks/movies/tt1/fit", content=b"1\n00:00:01,000 --> 00:00:02,000\nHi.\n").status_code == 404


def test_gemini_writes_notes_through_its_own_api_and_only_gets_its_key(tmp_path):
    """Gemini (Charles, 2026-12-03): generateContent with the key in x-goog-api-key, sent only to Google."""
    import json
    import httpx
    from factrack.llm import GeminiLLM, ProviderError, ai_mismatch
    seen = []

    def google(request):
        seen.append(request)
        body = json.loads(request.content)
        if "tools" in body:  # the web search used by "Research on the web too"
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "https://variety.com/a"}]},
                                                             "groundingMetadata": {"groundingChunks": [
                                                                 {"web": {"uri": "https://vertexaisearch.cloud.google.com/r/1"}}]}}]})
        assert body["systemInstruction"]["parts"][0]["text"] == "sys"
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [
            {"text": "thinking", "thought": True}, {"text": '{"notes": []}'}]}, "finishReason": "STOP"}]})

    g = GeminiLLM(model="gemini-4-carbon", api_key="AIza-test", transport=httpx.MockTransport(google))
    assert g.complete("sys", "user") == '{"notes": []}'
    r = seen[0]
    assert r.url.host == "generativelanguage.googleapis.com" and r.url.path.endswith("/models/gemini-4-carbon:generateContent")
    assert r.headers["x-goog-api-key"] == "AIza-test" and "key=" not in str(r.url)
    assert g.find_pages("the film") == ["https://vertexaisearch.cloud.google.com/r/1", "https://variety.com/a"]

    bad = GeminiLLM(api_key="x", transport=httpx.MockTransport(lambda r: httpx.Response(
        400, json={"error": {"code": 400, "message": "API key not valid.", "status": "INVALID_ARGUMENT"}})))
    import pytest
    with pytest.raises(ProviderError, match="API key not valid"):
        bad.complete("s", "u")
    with pytest.raises(RuntimeError, match="isn't a Gemini model"):
        GeminiLLM(model="../../x", api_key="k").complete("s", "u")
    blocked = GeminiLLM(api_key="x", transport=httpx.MockTransport(lambda r: httpx.Response(
        200, json={"candidates": [{"finishReason": "SAFETY"}]})))
    with pytest.raises(RuntimeError, match="declined"):
        blocked.complete("s", "u")

    s = type("S", (), {"ai_provider": "gemini", "ai_model": "gpt-5", "ai_api_key": "", "ai_base_url": ""})()
    assert "isn't a Gemini model" in ai_mismatch(s)


def test_research_on_the_web_reads_real_pages_and_keeps_the_proof_rules(tmp_path, monkeypatch):
    """Research on the web too: pages Wikipedia cites and the AI's search finds, fetched by the server itself.
    Trivia sites, home-network addresses and redirects to them are never read; one page per site."""
    import httpx
    from factrack import web_sources
    from factrack.sources import Source

    article = "<html><head><title>Making the film</title><script>var x=1</script></head><body><nav>Menu</nav>" + \
        "<p>The lighthouse scenes were filmed at Point Reyes over three weeks in the spring of 1998.</p>" * 30 + "</body></html>"
    hits = []

    def web(request):
        u = str(request.url)
        hits.append(u)
        if request.url.host == "en.wikipedia.org":
            return httpx.Response(200, json={"parse": {"externallinks": [
                "https://www.imdb.com/title/tt0000007/trivia/", "https://variety.com/making-of",
                "https://variety.com/another", "https://youtube.com/watch?v=1", "http://router.home/admin",
                "https://short.example.com/x", "https://www.latimes.com/story", "https://tiny.example.org/"]}})
        if u == "https://short.example.com/x":  # a redirect to the home network is refused at that hop
            return httpx.Response(302, headers={"location": "http://192.168.1.1/"})
        if u == "https://tiny.example.org/":
            return httpx.Response(200, html="<p>Cookies?</p>")
        if u == "https://www.latimes.com/story":
            return httpx.Response(200, content=b"%PDF", headers={"content-type": "application/pdf"})
        return httpx.Response(200, html=article)

    public = lambda host: host not in ("router.home", "192.168.1.1")  # noqa: E731
    wiki = Source("", "Wikipedia: Film", "https://en.wikipedia.org/wiki/Film_(1999)", "text")
    finder = type("F", (), {"find_pages": lambda self, what, avoid=(): ["https://www.empireonline.com/feature",
                                                                         "https://m.imdb.com/x"]})()
    with httpx.Client(transport=httpx.MockTransport(web), follow_redirects=False) as c:
        pages = web_sources.gather(c, wiki, 'the film "Film" (1999)', llm=finder, check_address=public)
    assert [p.url for p in pages] == ["https://www.empireonline.com/feature", "https://variety.com/making-of"]
    assert pages[0].name == "Making the film (empireonline.com)" and pages[0].retrieved
    assert "Point Reyes" in pages[0].text and "var x" not in pages[0].text and "Menu" not in pages[0].text
    assert not any("imdb" in h or "youtube" in h or "router.home" in h or "192.168" in h for h in hits)
    assert "https://variety.com/another" not in hits  # one page per site
    assert not web_sources.public_address("localhost") and not web_sources.public_address("10.0.0.1")

    # Through the pipeline: the setting adds the pages as sources; the AI is given Wikipedia and the pages.
    store, svc, client, video = _import_setup(tmp_path)
    store.update_settings(ai_provider="anthropic", research_web=True)
    svc.llm_factory = lambda: type("L", (), {"model": "m", "complete": lambda self, s, u: "{}"})()
    import factrack.service as service_mod
    monkeypatch.setattr(service_mod, "fetch_wikipedia", lambda *a, **k: wiki)
    monkeypatch.setattr(web_sources, "gather", lambda http, w, what, llm=None, check_address=None: pages)
    given = {}

    def fake_generate(model, label, cues, sources, **kw):
        given["sources"] = [s.name for s in sources]
        return [], []
    monkeypatch.setattr(service_mod, "generate_notes", fake_generate)
    svc.process("7", force_generate=True, trigger="manual")
    assert given["sources"] == ["Wikipedia: Film", "Making the film (empireonline.com)", "Making the film (variety.com)"]


def test_find_more_adds_new_facts_without_repeating_or_moving_any_note(tmp_path, monkeypatch):
    """Find more (Charles, 2026-12-03): a title with notes gets facts none of them covers, anywhere in the film.
    Every note stays; a repeat is dropped; the AI is told what's covered and where notes already sit."""
    import json
    from fastapi.testclient import TestClient
    store, svc, c, video = _import_setup(tmp_path)
    store.update_settings(ai_provider="anthropic", app_generate=True)
    src = {"name": "Wikipedia: Film", "url": "https://en.wikipedia.org/wiki/Film",
           "quote": "A quote from the article that is long enough to count as proof."}
    paste = [{"time": "0:10:30", "text": "The storm used two wind machines borrowed from a studio.", "source": src}]
    assert c.post("/api/ui/items/7/import", json={"text": json.dumps(paste), "apply": True}).json()["applied"]
    before = store.load_track("movies/tt0000007")["notes"]
    svc.llm_factory = lambda: type("L", (), {"model": "m", "complete": lambda self, s, u: "{}"})()
    import factrack.service as service_mod
    monkeypatch.setattr(service_mod, "fetch_wikipedia",
                        lambda *a, **k: type("W", (), {"name": "Wiki", "text": "x", "url": "https://x.org"})())
    monkeypatch.setattr(service_mod, "number_sources", lambda s: s)
    from factrack.generate import Note
    told = {}

    def fake_generate(model, label, cues, sources, covered=None, placed_ms=None, part="", **kw):
        told.update(covered=covered, placed=placed_ms, part=part, cues=len(cues))
        p = type("S", (), {"proof": lambda self, e: dict(src, quote="The bell was recorded at a church in Maine.")})()
        mk = lambda i, text, at: Note(id=i, cue=cues[3], quote="", text=text, source=p, evidence="",  # noqa: E731
                                      category="production", start_ms=at)
        return [mk("n50", "The midnight bell was recorded at a church in Portland, Maine.", 1_800_000),
                mk("n51", "The storm scene used two wind machines that came from a studio.", 640_000)], []
    monkeypatch.setattr(service_mod, "generate_notes", fake_generate)
    svc.more("7")
    assert told["covered"] == ["The storm used two wind machines borrowed from a studio."]
    assert told["placed"] == [n["start_ms"] for n in before] and "anywhere in the film" in told["part"]
    assert told["cues"] == len(svc.dialogue(video, "7")[0])  # the whole film, not just gaps
    after = store.load_track("movies/tt0000007")
    texts = [n["text"] for n in after["notes"]]
    assert texts[0] == before[0]["text"] and "The midnight bell was recorded at a church in Portland, Maine." in texts
    assert len(texts) == 2 and after["official"][0] == before[0]["id"]  # the repeat is dropped; old notes rank first
    assert "filled" not in after

    # The API other apps use: by Plex id, and the spec's track path; discovery says it's offered.
    api = TestClient(c.app)
    assert api.get("/.well-known/factrack").json()["more"] is True
    r = api.post("/api/v1/tracks/movies/tt0000007/more").json()
    assert r["started"] is True and r["state"] in ("queued", "working", "done")
    assert api.get("/api/v1/tracks/movies/tt0000007/more").status_code == 200
    assert api.post("/api/v1/tracks/movies/tt9999999/more").status_code == 404


def test_a_broken_line_never_costs_the_whole_subtitle_file():
    from factrack.srt import parse_srt
    text = ("1\n00:00:01,000 --> 00:00:03,000\nHello.\n\n"
            "2\n00:45:00,000 --> 00:45:02,000\nGoodbye.\n\n"
            "9999\n00:00:0,500 --> 00:00:2,00\nwww.tvsubtitles.net\n\n"  # a real ad tacked on the end of a file
            "10000\nnot a time --> nonsense\nJunk\n")
    cues = parse_srt(text)
    assert [c.text for c in cues] == ["www.tvsubtitles.net", "Hello.", "Goodbye."]  # in time order
    assert (cues[0].start_ms, cues[0].end_ms) == (500, 2000) and [c.index for c in cues] == [1, 2, 3]
    assert cues[-1].end_ms == 2_702_000  # the last line is the real one, so the runtime is right


def test_an_episode_uses_its_own_article_even_when_its_title_doesnt_name_the_show():
    import httpx
    from factrack.sources import episode_page

    intros = {"The Nightman Cometh": "\"The Nightman Cometh\" is the thirteenth episode of the fourth season of the "
                                     "American comedy series It's Always Sunny in Philadelphia.",
              "The Gang Gets Racist": "The Gang Gets Racist is a 1970s rock album."}  # same name, another subject

    def wiki(searches):
        def h(request):
            p = request.url.params
            if p.get("prop") == "extracts":
                t = p.get("titles")
                return httpx.Response(200, json={"query": {"pages": {"1": {"title": t, "extract": intros.get(t, "")}}}})
            if "haswbstatement:P345=tt1234567" in p.get("srsearch", ""):
                return httpx.Response(200, json={"query": {"search": [{"title": "Q42"}]}})
            if p.get("action") == "wbgetentities":
                return httpx.Response(200, json={"entities": {"Q42": {"sitelinks": {"enwiki": {"title": "Ozymandias (Breaking Bad)"}}}}})
            q = p.get("srsearch", "")
            hits = next((v for k, v in searches.items() if k in q), [])
            return httpx.Response(200, json={"query": {"search": [{"title": t} for t in hits]}})
        return h

    sunny = "It's Always Sunny in Philadelphia"
    c = httpx.Client(transport=httpx.MockTransport(wiki({
        "Nightman": ["The Nightman Cometh (album)", "The Nightman Cometh", "Nightman"],
        "season 4": [f"{sunny} season 4"]})))
    assert episode_page(c, sunny, "The Nightman Cometh", 4, None) == "The Nightman Cometh"
    c = httpx.Client(transport=httpx.MockTransport(wiki({
        "Racist": ["The Gang Gets Racist"], "season 1": [f"{sunny} season 1"]})))
    assert episode_page(c, sunny, "The Gang Gets Racist", 1, None) == f"{sunny} season 1"  # not the album
    c = httpx.Client(transport=httpx.MockTransport(wiki({})))  # the episode's IMDb id, through Wikidata
    assert episode_page(c, "Breaking Bad", "Ozymandias", 5, None, "tt1234567") == "Ozymandias (Breaking Bad)"


def test_a_subtitle_file_from_another_release_is_moved_to_match_the_video(tmp_path):
    """Ozymandias: the .srt next to the Blu-ray came from another release and ran 28 s late at the start and 25 s
    at the end. The video's own subtitles (images on that disc) show when each line really appears."""
    import random
    import shutil
    import subprocess
    import pytest
    from factrack.media import find_subtitles
    from factrack.srt import format_time, read_srt
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    rng = random.Random(7)
    starts, t = [], 2_000
    while t < 590_000:
        starts.append(t)
        t += rng.randint(2_500, 9_000)

    def srt(times):
        return "".join(f"{i}\n{format_time(s)} --> {format_time(s + 1_800)}\nLine {i}.\n\n"
                       for i, s in enumerate(times, 1) if s >= 0)

    inside = tmp_path / "inside.srt"
    inside.write_text(srt(starts), encoding="utf-8")
    video = tmp_path / "Show - S05E14.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=32x32:d=600:r=1",
                    "-i", str(inside), "-map", "0", "-map", "1", "-c:v", "libx264", "-c:s", "srt",
                    "-metadata:s:s:0", "language=eng", str(video)], check=True)
    side = tmp_path / "Show - S05E14.en.srt"
    cache = tmp_path / "cache"

    # 28 s late at the start, 25 s late at the end, and a few lines the disc doesn't have
    late = [int(28_000 + s * (1 - 3_000 / 590_000)) for s in starts] + [300_500, 450_250]
    side.write_text(srt(sorted(late)), encoding="utf-8")
    said = []
    dest, where = find_subtitles(video, cache, said.append)
    assert "moved 28 to 25 s earlier to match the video" in where, where
    assert said and "times match the video" in said[0]
    cues = read_srt(dest)
    assert len([s for s in starts if any(abs(c.start_ms - s) <= 50 for c in cues)]) >= len(starts) * 0.95
    said.clear()
    assert find_subtitles(video, cache, said.append)[1] == where and not said  # checked once, then remembered

    # already right: left alone
    side.write_text(srt(starts), encoding="utf-8")
    dest, where = find_subtitles(video, cache)
    assert dest == side and where == f"the subtitle file {side.name}"

    # one steady shift
    side.write_text(srt([s - 12_000 for s in starts]), encoding="utf-8")
    assert find_subtitles(video, cache)[1].endswith("moved 12.0 s later to match the video")

    # a different title altogether: the video's own subtitles are used, never this file
    side.write_text(srt(sorted(rng.randint(0, 590_000) for _ in starts)), encoding="utf-8")
    dest, where = find_subtitles(video, cache)
    assert "inside" in where and len(read_srt(dest)) == len(starts) and side.is_file()


def test_library_counts_unchecked_ai_notes_per_title():
    """The Library's "AI, not checked" filter: AI notes nobody has checked (missing origin counts as AI)."""
    from factrack.service import count_unchecked
    track = {"notes": [{"origin": "ai", "reviewed": False}, {"reviewed": "true"}, {"origin": "ai", "reviewed": True},
                       {"origin": "human", "reviewed": False}, "junk"]}
    assert count_unchecked(track) == 2
    assert count_unchecked(None) == 0 and count_unchecked({}) == 0


def test_web_research_connects_only_to_the_address_it_checked(monkeypatch):
    """rc.5 attack test: a name that looks public when checked and points home when fetched (DNS rebinding) must
    never be read. The connection itself looks the name up once, checks it, and connects to that address."""
    import http.server
    import httpx
    import socket
    import threading
    from factrack import web_sources
    hits = []

    class Home(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            body = ("<html><title>Router</title><p>" + "secret " * 400 + "</p></html>").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Home)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    real = socket.getaddrinfo
    calls = []

    def rebinding(host, *a, **kw):  # public the first time, this machine after that
        if host != "rebind.example":
            return real(host, *a, **kw)
        calls.append(host)
        ip = "93.184.216.34" if len(calls) == 1 else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(web_sources.socket, "getaddrinfo", rebinding)
    try:
        with httpx.Client(transport=web_sources.pinned_transport(), trust_env=False) as c:
            assert web_sources.fetch_page(c, f"http://rebind.example:{port}/page") is None
        assert hits == [] and len(calls) >= 2  # checked, then looked up again at connect time and refused
    finally:
        srv.shutdown()

    for bad in ("127.0.0.1", "10.0.0.1", "192.168.68.69", "169.254.1.1", "::1", "fe80::1", "224.0.0.1", "ff02::1",
                "64:ff9b::c0a8:4445", "64:ff9b:1::a00:1", "2002:c0a8:4445::1", "::ffff:192.168.1.1", "0.0.0.0", "nonsense"):
        assert not web_sources.public_ip(bad), bad
    for good in ("93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946", "::ffff:93.184.216.34"):
        assert web_sources.public_ip(good), good


def test_check_community_only_looks_at_the_community_and_never_asks_the_ai(tmp_path, monkeypatch):
    """Title page › Check community (Charles, 2026-12-03): free, never the AI, with or without notes already."""
    store, svc, c, video = _import_setup(tmp_path)

    class NoAI:
        model = "x"
        def complete(self, *a, **kw):
            raise AssertionError("Check community must never ask the AI")
    svc.llm_factory = lambda: NoAI()
    svc.community_bundle = lambda key, cues=None: None  # the community has nothing for it
    st = svc.check_community("7")
    assert st["status"] == "missing" and "no facts of its own" in st["message"]  # (the community is off here)

    lines = ["Where were you on the night of the storm?", "I was fixing the old lighthouse lamp."]
    mine = {"format": "factrack-bundle/0.2", "title": "Film", "ids": {"imdb": "tt0000007"}, "license": "CC-BY-SA-4.0",
            "reference": {"runtime_ms": 3_000_000}, "official": ["m1"], "notes": [_note("m1", 600_000, lines[0], 600_000)]}
    store.save_track("movies/tt0000007", mine)
    published = []
    monkeypatch.setattr(svc, "publish", lambda key, **kw: published.append(key) or store.set_state(
        key, status="ready", message="Showing 1 of 1 notes", community_ids=["c1"]))
    st = svc.check_community("7")
    assert published == ["7"] and st["message"].startswith("Checked the community: 1 new fact.")
    assert c.post("/api/ui/items/7/run?community=true").status_code == 200


def test_the_version_says_exactly_which_build_it_is(monkeypatch):
    from factrack import logs
    monkeypatch.setenv("FACTRACK_BUILD", "v0.3.2-rc.6")
    assert logs.version() == "0.3.2-rc.6"
    monkeypatch.setenv("FACTRACK_BUILD", "main-3824641abcdef0123")
    assert logs.version().endswith("+main.3824641")
    monkeypatch.delenv("FACTRACK_BUILD")
    assert "+" not in logs.version() and "rc" not in logs.version()


def test_a_checked_community_note_replaces_this_servers_ai_copy_even_without_a_master():
    """Breaking Bad S05E14 (2026-12-03): the community's notes were reviewed but had no official master yet, so the
    server kept showing its own unchecked AI copies and the Library said "29 AI, not checked"."""
    from factrack.service import community_first, count_unchecked

    def note(i, text, origin, reviewed):
        return {"id": i, "start_ms": 60_000, "text": text, "origin": origin, "reviewed": reviewed}

    fact = "Bryan Cranston and Anna Gunn both submitted this episode for their Emmy campaigns."
    ours = note("mine", fact, "ai", False)
    waiting = {"official": [], "notes": [note("c1", fact, "ai", False)]}
    checked = {"official": [], "notes": [note("c1", fact, "ai", True)]}

    merged = {"official": [], "notes": [ours, waiting["notes"][0]]}
    out = community_first(merged, [waiting])  # not checked there yet: ours stays, and it is unchecked
    assert [n["id"] for n in out["notes"]] == ["mine"] and count_unchecked(out) == 1

    merged = {"official": [], "notes": [ours, checked["notes"][0]]}
    out = community_first(merged, [checked])  # a person checked it there: theirs replaces ours
    assert [n["id"] for n in out["notes"]] == ["c1"] and count_unchecked(out) == 0


def test_a_late_file_is_matched_even_when_the_disc_splits_lines_differently(tmp_path):
    """Like the real Ozymandias pair: the file has 707 lines with sound effects, the disc 504 (it joins short lines
    and leaves sounds out), its times wobble by up to half a second, and the difference goes 28 s to 25 s with a jump
    at a cut. Under a third of the file's lines start with a disc line, which is still far more than chance."""
    import random
    import shutil
    import subprocess
    import pytest
    from factrack.media import find_subtitles, fit_times, spoken
    from factrack.srt import format_time, read_srt
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    rng = random.Random(14)
    truth, t = [], 3_000
    while t < 2_800_000:  # 47 minutes of the video's own time
        truth.append(t)
        t += rng.randint(1_200, 6_500)
    sounds = {i for i in range(len(truth)) if rng.random() < 0.08}

    def late(v):  # 28 s late at the start, 25.5 s from a cut at 30:00, drifting to 25 s at the end
        return v + (28_000 - 500 * v / 1_800_000 if v < 1_800_000 else 25_500 - 500 * (v - 1_800_000) / 1_000_000)

    file_lines = [(round(late(v)), "[Gunshot echoes]" if i in sounds else f"Line {i}.") for i, v in enumerate(truth)]
    disc, i = [], 0
    while i < len(truth):
        if i in sounds:
            i += 1
            continue
        disc.append(truth[i] + rng.randint(-450, 450))
        i += 2 if rng.random() < 0.45 else 1  # the disc often shows two short lines as one
    assert 0.6 < len(disc) / len(file_lines) < 0.8

    def srt(lines):
        return "".join(f"{n}\n{format_time(s)} --> {format_time(s + 1_000)}\n{text}\n\n"
                       for n, (s, text) in enumerate(lines, 1))

    fit = fit_times([s for s, text in file_lines if spoken(text)], disc)
    assert fit and fit["share"] > 3 * fit["chance"], fit

    inside = tmp_path / "inside.srt"
    inside.write_text(srt([(s, "x") for s in disc]), encoding="utf-8")
    video = tmp_path / "Breaking Bad - S05E14 - Ozymandias.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=32x32:d=2810:r=1",
                    "-i", str(inside), "-map", "0", "-map", "1", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:s", "srt", "-metadata:s:s:0", "language=eng", str(video)], check=True)
    side = video.with_name(video.stem + ".en.srt")
    side.write_text(srt(file_lines), encoding="utf-8")
    dest, where = find_subtitles(video, tmp_path / "cache")
    assert "moved 28 to 25 s earlier to match the video" in where, where
    cues = read_srt(dest)
    off = sorted(abs(c.start_ms - v) for c, v in zip(cues, truth))
    assert len(cues) == len(truth) and off[len(off) // 2] < 300 and off[int(len(off) * 0.9)] < 1_000, off[-20:]

    # a file with these lines at random times is not taken for a match
    noise = sorted(rng.randint(0, 2_830_000) for _ in file_lines)
    assert fit_times(noise, disc) is None


def test_one_huge_subtitle_file_cant_tie_up_the_server(tmp_path):
    """/fit needs no sign-in and any site may call it: 5 MB of one line repeated used to freeze every page and app
    for about 30 s, and repeating it kept the server frozen. Now it's quick, and a file far bigger than any
    title's dialogue is refused."""
    import time
    store, svc, c, video = _import_setup(tmp_path)
    store.save_track("movies/tt0111161", {"format": "factrack-bundle/0.2", "title": "T", "ids": {"imdb": "tt0111161"},
                                          "reference": {"runtime_ms": 7_200_000}, "license": "CC-BY-SA-4.0", "official": [],
                                          "notes": [{"id": f"n{i}", "start_ms": i * 60_000, "duration_ms": 8000, "lang": "en",
                                                     "text": "A fact.", "origin": "human", "reviewed": True,
                                                     "anchor": {"text": "Get to the boat now", "cue_start_ms": i * 60_000},
                                                     "sources": [{"name": "W", "url": "https://en.wikipedia.org/w/index.php?oldid=1",
                                                                  "quote": "A passage long enough to count as proof."}]}
                                                    for i in range(30)]})
    clock = lambda ms: f"{ms // 3_600_000:02}:{ms // 60_000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"  # noqa: E731
    srt = lambda n: "".join(f"{i}\n{clock(i * 150)} --> {clock(i * 150 + 100)}\nGet to the boat now\n\n"  # noqa: E731
                            for i in range(1, n + 1))
    started = time.monotonic()
    r = c.post("/api/v1/tracks/movies/tt0111161/fit", content=srt(19_000), headers={"content-type": "text/plain"})
    assert r.status_code == 200 and time.monotonic() - started < 10, r.text
    r = c.post("/api/v1/tracks/movies/tt0111161/fit", content=srt(40_000), headers={"content-type": "text/plain"})
    assert r.status_code == 413 and "at most 20,000 lines" in r.json()["detail"]


def test_export_reads_odd_notes_and_keeps_who_wrote_them_and_all_their_proof(tmp_path):
    """Export then paste back: a note that doesn't say who wrote it stays AI (SPEC 5), a note with two sources keeps
    both, and a repository note with broken sources is exported as far as it can be instead of failing the title."""
    import json
    from factrack.importer import export_note, parse
    from factrack.srt import read_srt
    store, svc, c, video = _import_setup(tmp_path)
    cues = read_srt(video.parent / "Film (1999).en.srt")
    a = {"name": "Wikipedia: Film", "url": "https://en.wikipedia.org/wiki/Film",
         "quote": "The lighthouse scenes were filmed at Point Reyes in 1998."}
    b = {"name": "Interview", "url": "https://example.org/interview", "quote": "We shot every lighthouse scene at Point Reyes."}
    note = {"id": "x", "start_ms": 1_200_000, "duration_ms": 6000, "text": "Shot at Point Reyes in 1998.",
            "anchor": {"text": "I was fixing the old lighthouse lamp.", "cue_start_ms": 1_200_000}, "sources": [a, b]}
    out = export_note(note)
    assert out["origin"] == "ai" and out["sources"] == [a, b]
    back = parse(json.dumps([dict(out, text="Shot at Point Reyes, California, in 1998.")]), cues, [note])
    assert back["updates"][0]["sources"] == [a, b] and back["updates"][0]["origin"] == "ai"
    assert export_note(dict(note, sources=["just text", 5], anchor="x", spoiler="yes"))["source"] == {}
    assert export_note(dict(note, sources="a string"))["spoiler"] is False


def test_a_community_check_or_fix_reaches_plex_and_the_library(tmp_path):
    """The community marks AI notes as checked, or corrects one, without changing any note's id. The scheduled
    check used to compare ids only, so Plex kept showing "(AI, not checked)" and the old wording, and the Library
    kept counting them as unchecked. A display setting change also dropped "written by AI" from the status line."""
    from factrack.web.app import run_scheduled

    store, svc, c, video = _import_setup(tmp_path)
    store.update_settings(community_enabled=True, setup_complete=True)
    lines = ["Where were you on the night of the storm?", "I was fixing the old lighthouse lamp."]

    def note(i, k, text, reviewed):
        n = dict(_note(i, 600_000 * k + 1000, lines[k - 1], 600_000 * k), text=text, origin="ai", reviewed=reviewed)
        n.pop("format")
        return n
    base = {"format": "factrack-bundle/0.2", "title": "Film", "ids": {"imdb": "tt0000007"}, "license": "CC-BY-SA-4.0",
            "reference": {"runtime_ms": 2_403_000}, "official": []}
    community = dict(base, notes=[note("c1", 1, "The storm used two wind machines.", False),
                                  note("c2", 2, "The lamp is a real Fresnel lens.", False)])
    svc.index_paths = lambda url: frozenset({"movies/tt0000007"})
    svc.fetch_community = lambda key, url=None: community
    svc.scan = lambda: 1
    assert svc.process("7")["status"] == "ready"
    sub = video.with_name("Film (1999).zxx.srt")
    flat = lambda: " ".join(sub.read_text().split())  # noqa: E731  (the label may wrap onto the next line)
    assert store.get_state("7")["unchecked"] == 2 and flat().count("(AI, not checked)") == 2
    assert run_scheduled(store, svc) == []  # nothing changed: nothing queued

    # A person checks both and fixes a fact. Same ids.
    community = dict(base, notes=[note("c1", 1, "The storm used three wind machines.", True),
                                  note("c2", 2, "The lamp is a real Fresnel lens.", True)])
    svc._community.clear()
    queued = []
    svc.enqueue, real = (lambda key, trigger="manual": queued.append(key)), svc.enqueue
    # Opening the title's page shows the checked notes at once, so it also brings Plex and the Library up to date
    # instead of leaving them behind until the scheduled check (which can be a week away).
    assert c.get("/api/ui/items/7").json()["track"]["notes"][0]["reviewed"] is True and queued == ["7"]
    queued.clear()
    assert run_scheduled(store, svc) == ["7"]
    svc.enqueue = real
    svc.process("7", trigger="nightly")
    st = store.get_state("7")
    assert st["unchecked"] == 0 and "(AI, not checked)" not in flat() and "three wind machines" in flat()
    svc.enqueue = lambda key, trigger="manual": queued.append(key)
    queued.clear()
    assert c.get("/api/ui/items/7").status_code == 200 and queued == []  # up to date: opening it queues nothing
    svc.enqueue = real
    assert st["message"].endswith("from the community"), st["message"]  # a refresh keeps where the notes came from

    # Changing a display setting rewrites every title: the status line keeps its origin, the count stays right.
    store.update_settings(notes_level="light")
    assert svc.rerender_all() == 1
    assert store.get_state("7")["message"].startswith("Showing") and "from the community" in store.get_state("7")["message"]


def test_notes_the_ai_wrote_here_are_never_deleted_when_the_community_has_them_too(tmp_path):
    """Notes this server's AI made, then shared, stay saved here whatever the community does. When a person checks
    the community's copy, that copy is what shows (so "AI, not checked" goes), but ours is still on disk: with the
    source set to this server only, the community switched off, or the notes later removed there, ours show again."""
    store, svc, c, video = _import_setup(tmp_path)
    store.update_settings(community_enabled=True, setup_complete=True, notes_level="heavy")
    lines = ["Where were you on the night of the storm?", "I was fixing the old lighthouse lamp."]

    def note(i, k, text, reviewed):
        n = dict(_note(i, 600_000 * k + 1000, lines[k - 1], 600_000 * k), text=text, origin="ai", reviewed=reviewed)
        n.pop("format")
        return n
    base = {"format": "factrack-bundle/0.2", "title": "Film", "ids": {"imdb": "tt0000007"}, "license": "CC-BY-SA-4.0",
            "reference": {"runtime_ms": 2_403_000}}
    ours = [note("c1", 1, "The storm used two wind machines.", False),
            note("c2", 2, "The lamp is a real Fresnel lens.", False)]
    k = "movies/tt0000007"
    svc.scan = lambda: 1
    store.save_track(k, dict(base, notes=ours, official=["c1", "c2"],
                             generated={"by": "factrack-server", "model": "m", "at": "2026-12-01T00:00:00Z"}))
    sub = video.with_name("Film (1999).zxx.srt")
    flat = lambda: " ".join(sub.read_text().split())  # noqa: E731
    saved = lambda: [n["id"] for n in store.load_track(k)["notes"]]  # noqa: E731

    # The community has the same two notes, checked by a person: theirs show, ours stay saved.
    svc.fetch_community = lambda key, url=None: dict(base, official=[], notes=[dict(n, reviewed=True) for n in ours])
    assert svc.process("7")["status"] == "ready"
    assert saved() == ["c1", "c2"] and "(AI, not checked)" not in flat() and "two wind machines" in flat()
    assert store.get_state("7")["unchecked"] == 0

    # This server only: our own notes show, both of them.
    store.update_settings(notes_source="server")
    assert svc.process("7")["status"] == "ready"
    assert saved() == ["c1", "c2"] and flat().count("(AI, not checked)") == 2
    store.update_settings(notes_source="both")

    # The community removes the notes later: ours are still here and show.
    svc.fetch_community = lambda key, url=None: None
    svc._community.clear()
    assert svc.process("7")["status"] == "ready"
    assert saved() == ["c1", "c2"] and "two wind machines" in flat() and "Fresnel" in flat()

    # The community is switched off: the same.
    store.update_settings(community_enabled=False)
    svc._community.clear()
    assert svc.process("7")["status"] == "ready"
    assert saved() == ["c1", "c2"] and "two wind machines" in flat() and "Fresnel" in flat()


def test_a_checked_community_note_beats_our_unchecked_draft_with_the_same_id(tmp_path):
    """Notes our AI drafted and shared are then corrected and checked in the community, keeping their ids. Our
    unchecked draft used to win (it was treated as an edit made here), so Plex showed the old words marked
    "AI, not checked". The checked version now shows; a note a person wrote or checked here still wins."""
    store, svc, c, video = _import_setup(tmp_path)
    store.update_settings(community_enabled=True, setup_complete=True, notes_level="heavy")
    lines = ["Where were you on the night of the storm?", "I was fixing the old lighthouse lamp."]

    def note(i, k, text, **kw):
        n = dict(_note(i, 600_000 * k + 1000, lines[k - 1], 600_000 * k), text=text, origin="ai", reviewed=False)
        n.pop("format")
        return dict(n, **kw)
    base = {"format": "factrack-bundle/0.2", "title": "Film", "ids": {"imdb": "tt0000007"}, "license": "CC-BY-SA-4.0",
            "reference": {"runtime_ms": 2_403_000}}
    store.save_track("movies/tt0000007", dict(base, official=["c1", "c2"], notes=[
        note("c1", 1, "The storm used two wind machines."),  # our AI's draft
        note("c2", 2, "My own wording of the lamp.", origin="human")],  # a person's edit here
        generated={"by": "factrack-server", "model": "m", "at": "2026-12-01T00:00:00Z"}))
    svc.scan = lambda: 1
    svc.fetch_community = lambda k, url=None: dict(base, official=[], notes=[
        note("c1", 1, "The storm used three wind machines.", reviewed=True),
        note("c2", 2, "The lamp is a real Fresnel lens.", reviewed=True)])
    assert svc.process("7")["status"] == "ready"
    flat = " ".join(video.with_name("Film (1999).zxx.srt").read_text().split())
    assert "three wind machines" in flat and "two wind machines" not in flat and "(AI, not checked)" not in flat
    assert "My own wording of the lamp." in flat
    assert store.get_state("7")["unchecked"] == 0
    d = c.get("/api/ui/items/7").json()
    assert d["from"]["c1"] == "community" and d["from"]["c2"] == "edited"
    assert len(store.load_track("movies/tt0000007")["notes"]) == 2  # nothing of ours is deleted
    assert "from the community" not in store.get_state("7")["message"]  # one of the notes shown is still ours
    # The community checks the last one too and ours is an AI draft: everything shown is theirs, and the line says so.
    track = store.load_track("movies/tt0000007")
    track["notes"][1].update(origin="ai", reviewed=False)
    store.save_track("movies/tt0000007", track)
    svc._community.clear()
    assert svc.process("7", trigger="nightly")["message"].endswith("from the community")
    assert set(c.get("/api/ui/items/7").json()["from"].values()) == {"community"}


def test_a_paid_web_search_counts_toward_the_ai_limits_even_when_it_finds_nothing(tmp_path, monkeypatch):
    """With "Research on the web too" on, the AI's web search is a paid call. It wasn't counted, and a title that
    ended with no sources recorded no usage at all, so an app could ask again and again for a title Wikipedia
    doesn't have and spend without ever reaching the daily limit."""
    import factrack.service as service_mod
    store, svc, client, video = _import_setup(tmp_path)
    store.update_settings(ai_provider="anthropic", research_web=True, app_generate=True, ai_daily_limit=2,
                          setup_complete=True)
    searches = []

    class Model:
        model = "m"
        def complete(self, s, u): return "{}"
        def find_pages(self, what, avoid=()):
            searches.append(what)
            return []
    svc.llm_factory = Model
    svc.scan = lambda: 1
    monkeypatch.setattr(service_mod, "fetch_wikipedia", lambda *a, **k: None)
    asked = []
    svc.enqueue = lambda key, trigger="manual", from_ms=None: asked.append((key, trigger))  # no worker: run it here
    for _ in range(4):
        if client.post("/api/v1/plex/7/generate").json().get("started"):
            svc.process(*asked.pop()[:1], trigger="app")
    u = store.usage()
    assert len(searches) == 2 and u["auto_today"] == 2 and u["today"]["calls"] == 2, (searches, u)
    now = client.get("/api/v1/plex/7/generate").json()
    assert now["can_start"] is False and "daily limit" in now["reason"]


def test_share_links_say_how_many_notes_and_which_part():
    from urllib.parse import parse_qs, urlparse

    from factrack.importer import share_batches
    notes = [{"id": f"n{i}", "start_ms": i * 60_000, "duration_ms": 6000, "text": f"Fact number {i}. " + "x" * 300,
              "anchor": {"text": "A line.", "cue_start_ms": i * 60_000}, "category": "production", "origin": "ai",
              "sources": [{"name": "S", "url": "https://example.org", "quote": "q" * 300}]} for i in range(1, 12)]
    links = share_batches(notes, {"title": "Home Alone", "ids": {"imdb": "tt0099785"}}, "o/r")
    titles = [parse_qs(urlparse(u).query)["title"][0] for u in links]
    assert len(titles) > 1 and all(len(u) <= 6500 for u in links)
    assert titles[0].startswith("Notes: Home Alone, ") and titles[0].endswith(f" notes, part 1 of {len(titles)}")
    assert "(" not in "".join(titles)


def test_a_big_library_asks_the_community_once_not_once_per_title(tmp_path):
    """With thousands of titles and a community that has notes for a few, the scheduled check used to ask the
    repository about every title (nearly all answered 404). Its index lists what it has, so one request settles
    the rest. A repository whose index can't be read is asked title by title, as before."""
    import httpx
    store, svc, c, video = _import_setup(tmp_path)
    store.update_settings(community_enabled=True)
    asked = []
    bundle = {"format": "factrack-bundle/0.2", "title": "Film", "ids": {"imdb": "tt0000007"}, "official": [],
              "notes": [dict(_note("c1", 601_000, "Where were you on the night of the storm?", 600_000))]}
    index = {"format": "factrack-index/0.2", "titles": [{"path": "movies/tt0000007"}, {"nonsense": 1}, "x"]}

    def web(r):
        if r.url.host == "api.github.com":
            return httpx.Response(404)  # which commit the branch is on: not part of this count (see dist_commit)
        asked.append(r.url.path)
        if r.url.path.endswith("/index.json"):
            return httpx.Response(200, json=index)
        return httpx.Response(200, json=bundle) if "tt0000007" in r.url.path else httpx.Response(404)
    svc.http_transport = httpx.MockTransport(web)
    for i in range(500):
        assert svc.community_bundles(f"movies/tt{1000000 + i}") == []
    assert [b["title"] for b in svc.community_bundles("movies/tt0000007")] == ["Film"]
    assert len(asked) == 2 and asked[0].endswith("/index.json") and asked[1].endswith("tt0000007/bundle.json")

    # A title published a minute ago isn't in the index we hold: pressing Get notes reads the newest one.
    index["titles"].append({"path": "movies/tt1000001"})
    svc.forget_community("movies/tt1000001")
    asked.clear()
    svc.community_bundles("movies/tt1000001")
    assert [a.rsplit("/", 1)[-1] for a in asked] == ["index.json", "bundle.json"]

    # No index, or one that isn't an index: every title is asked for, and nothing is lost.
    for bad in (httpx.Response(404), httpx.Response(200, text="<html>"), httpx.Response(200, json={"titles": 5})):
        svc._index.clear(), svc._community.clear(), asked.clear()
        real, index_answer = web, bad
        svc.http_transport = httpx.MockTransport(
            lambda r: index_answer if r.url.path.endswith("/index.json") else real(r))
        assert [b["title"] for b in svc.community_bundles("movies/tt0000007")] == ["Film"]
        assert svc.community_bundles("movies/tt1000009") == []


def test_an_unreachable_community_is_not_read_as_its_notes_being_removed(tmp_path):
    """After a restart, with GitHub down or rate-limiting, "couldn't read the community's notes" looked the same as
    "the community has none now": the scheduled check and the title's page queued every community title, and each
    was rewritten without its community notes."""
    from factrack.service import CommunityDown
    from factrack.web.app import run_scheduled

    store, svc, c, video = _import_setup(tmp_path)
    store.update_settings(community_enabled=True, setup_complete=True)
    community = {"format": "factrack-bundle/0.2", "title": "Film", "ids": {"imdb": "tt0000007"}, "official": [],
                 "license": "CC-BY-SA-4.0", "reference": {"runtime_ms": 2_403_000},
                 "notes": [{k: v for k, v in _note("c1", 601_000, "Where were you on the night of the storm?",
                                                   600_000).items() if k != "format"}]}
    svc.index_paths = lambda url: frozenset({"movies/tt0000007"})
    svc.fetch_community = lambda key, url=None: community
    svc.scan = lambda: 1
    assert svc.process("7")["status"] == "ready"
    sub = video.with_name("Film (1999).zxx.srt")
    before = sub.read_text()
    assert run_scheduled(store, svc) == []

    def down(key, url=None):
        raise CommunityDown("rate limited")
    svc._community.clear()  # the server restarted: nothing remembered
    svc.fetch_community = down
    queued = []
    real, svc.enqueue = svc.enqueue, lambda key, trigger="manual": queued.append(key)
    assert run_scheduled(store, svc) == [] and queued == []
    assert c.get("/api/ui/items/7").status_code == 200 and queued == []
    assert sub.read_text() == before

    svc.fetch_community = lambda key, url=None: None  # reachable again, and the notes really are gone: that counts
    assert run_scheduled(store, svc) == ["7"]
    svc.enqueue = real


def test_title_list_answers_from_kept_bundles_and_rebuilds_in_the_background(tmp_path, monkeypatch):
    """Build 8: GET /api/v1/tracks built every title on request (each fitted to its dialogue), took longer than
    the Apple TV waits, and the app then kept its old community list. The list now counts from what was last built
    and builds again in the background; a title that changed is still built on the spot."""
    import threading as _threading
    import time

    from fastapi.testclient import TestClient

    from factrack.config import Store
    from factrack.service import Service
    from factrack.web.app import create_app as _create_app
    store = Store(tmp_path)
    svc = Service(store)
    key = "movies/tt0000007"
    built, gate = [], _threading.Event()
    gate.set()

    def build(track_key, source=None, cues=None):
        gate.wait(5)
        built.append(track_key)
        return {"title": "Film", "ids": {"imdb": "tt0000007"}, "notes": [{"id": f"n{i}"} for i in range(len(built))],
                "official": []}

    monkeypatch.setattr(svc, "_bundle_for", build)
    monkeypatch.setattr(svc, "community_sources", lambda: [])
    monkeypatch.setattr(store, "all_tracks", lambda: [key])
    store.update_settings(setup_complete=True)
    svc.items = {"7": type("Item", (), {"track_key": key})()}
    c = TestClient(_create_app(store, svc, background=False))
    count = lambda: c.get("/api/v1/tracks").json()["tracks"][0]["notes"]  # noqa: E731

    assert count() == 1 and len(built) == 1          # nothing kept yet: built on the spot
    assert count() == 1 and len(built) == 1          # kept and fresh: no build
    # Past its time: answered at once from the kept bundle while a slow build runs in the background.
    for k, (dep, _, b) in list(svc._bundles.items()):
        svc._bundles[k] = (dep, 0.0, b)
    gate.clear()
    t0 = time.monotonic()
    assert count() == 1
    assert time.monotonic() - t0 < 2
    gate.set()
    for _ in range(100):
        if not svc._refresh_busy:
            break
        time.sleep(0.05)
    assert len(built) == 2 and count() == 2           # the background build is what's listed next
    # A title whose own notes changed is built on the spot, never answered from the old bundle.
    path = store.track_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}")
    assert count() == 3 and len(built) == 3


def test_a_changed_title_in_the_community_index_is_read_again_at_once(tmp_path):
    """New facts are paramount: when the community's index shows a title changed (or a new one), its notes are read
    again on the next look, not when the kept copy runs out."""
    import httpx

    from factrack.config import Store
    from factrack.service import Service
    store = Store(tmp_path)
    svc = Service(store)
    url = "https://x.test/dist"
    entries = {"movies/tt1": {"path": "movies/tt1", "notes": 10}, "movies/tt2": {"path": "movies/tt2", "notes": 5}}
    svc.http_transport = httpx.MockTransport(lambda r: httpx.Response(
        200, json={"format": "factrack-index/0.2", "titles": list(entries.values())}))
    svc.community_sources = lambda: [("default", url)]
    fetched = []

    def fetch(key, u=None):
        fetched.append(key)
        return {"title": key, "notes": [{"id": "a"}], "official": []}

    svc.fetch_community = fetch
    svc.index_paths(url)
    svc.community_bundles("movies/tt1")
    svc.community_bundles("movies/tt2")
    svc.community_bundles("movies/tt1")
    assert fetched == ["movies/tt1", "movies/tt2"]
    # The community adds notes to tt1 and publishes a new title; tt2 is untouched.
    entries["movies/tt1"] = {"path": "movies/tt1", "notes": 12}
    entries["movies/tt3"] = {"path": "movies/tt3", "notes": 7}
    svc._index[url] = (0.0, svc._index[url][1])  # the index's few minutes are up
    assert "movies/tt3" in svc.index_paths(url)
    svc.community_bundles("movies/tt1")
    svc.community_bundles("movies/tt2")
    assert fetched == ["movies/tt1", "movies/tt2", "movies/tt1"]
    # Reading the same notes again isn't a change: the title's bundle isn't built again for it.
    v = svc._community_version(url, "movies/tt1")
    svc._community[(url, "movies/tt1")] = (0.0, *svc._community[(url, "movies/tt1")][1:])
    svc.community_bundles("movies/tt1")
    assert svc._community_version(url, "movies/tt1") == v


def test_title_list_only_looks_at_titles_that_can_have_notes(tmp_path, monkeypatch):
    """A big library (tens of thousands of episodes) made the list check every title, nearly all without notes:
    1.3-1.8 s on an Unraid server. Only titles the community's index lists, or with notes of this server's own,
    are looked at now; the server-only list looks only at this server's own."""
    import httpx
    from fastapi.testclient import TestClient

    from factrack.config import Store
    from factrack.service import Service
    from factrack.web.app import create_app as _create_app
    store = Store(tmp_path)
    svc = Service(store)
    url = "https://x.test/dist"
    listed = ["movies/tt0000001", "tv/tt0000002/s01e01"]
    svc.http_transport = httpx.MockTransport(lambda r: httpx.Response(
        200, json={"format": "factrack-index/0.2", "titles": [{"path": p, "notes": 3} for p in listed]}))
    monkeypatch.setattr(svc, "community_sources", lambda: [("default", url)])
    own = "movies/tt0000009"
    monkeypatch.setattr(store, "all_tracks", lambda: {own: tmp_path / "x.json"})
    asked = []

    def bundle_for(key, source=None, cues=None, stale_ok=False):
        asked.append((key, source))
        return {"title": key, "ids": {}, "notes": [{"id": "a"}], "official": []}

    monkeypatch.setattr(svc, "bundle_for", bundle_for)
    store.update_settings(setup_complete=True)
    item = lambda k: type("Item", (), {"track_key": k, "source": "plex"})()  # noqa: E731
    svc.items = {str(i): item(f"tv/tt0000003/s01e{i:02d}") for i in range(1, 60)}
    svc.items.update({"a": item("movies/tt0000001"), "b": item("tv/tt0000002/s01e01"), "c": item(None)})
    c = TestClient(_create_app(store, svc, background=False))

    rows = c.get("/api/v1/tracks?source=both").json()["tracks"]
    assert sorted(r["id"] for r in rows) == sorted(listed + [own])
    _wait_for_list_builds()  # the first list after a start is built in full in the background
    assert {k for k, _ in asked} == set(listed) | {own}      # no episode without notes was looked at
    asked.clear()
    rows = c.get("/api/v1/tracks?source=server").json()["tracks"]
    assert [r["id"] for r in rows] == [own] and asked == [(own, "server")]
    # A repository without a readable index: every library title is asked about, as before.
    svc.http_transport = httpx.MockTransport(lambda r: httpx.Response(404))
    svc._index.clear()
    asked.clear()
    c.get("/api/v1/tracks?source=both")
    assert len({k for k, _ in asked}) == 59 + 2 + 1


def _wait_for_list_builds():
    import threading as _threading
    import time
    for _ in range(200):
        if not any(t.name in ("build-track-list", "bundle-refresh", "scan") for t in _threading.enumerate()):
            return
        time.sleep(0.05)
    raise AssertionError("the title list's background build didn't finish")


def test_first_title_list_after_a_restart_answers_at_once_and_stays_fresh(tmp_path, monkeypatch):
    """After a restart the first GET /api/v1/tracks took about 16 s on Charles's Unraid: every title was built again
    (community notes read, each fitted to its dialogue). It now answers at once from the list saved at the last full
    build, for titles whose notes and community index entry haven't changed, or from the index entry itself, and
    builds in full in the background. New community facts are never hidden behind the saved list."""
    import json
    import threading as _threading
    import time

    import httpx
    from fastapi.testclient import TestClient

    from factrack.config import Store
    from factrack.service import Service
    from factrack.web.app import create_app as _create_app

    url = "https://x.test/dist"
    films = {f"movies/tt000000{i}": i + 2 for i in range(1, 5)}  # title -> how many community notes
    own = "movies/tt0000009"                                        # this server's own, not in the community
    index = lambda: {"format": "factrack-index/0.2", "titles": [  # noqa: E731
        {"path": k, "title": k[-1], "ids": {}, "languages": ["en"], "notes": n, "official": n}
        for k, n in films.items()]}
    gate, built = _threading.Event(), []

    def start(tmp):
        store = Store(tmp)
        svc = Service(store, http_transport=httpx.MockTransport(lambda r: httpx.Response(200, json=index())))
        monkeypatch.setattr(svc, "community_sources", lambda: [("default", url)])

        def build(key, source=None, cues=None):  # as slow as a real build when the gate is shut
            assert gate.wait(10)
            built.append(key)
            n = 2 if key == own else films.get(key, 0)
            return {"title": key[-1], "ids": {}, "notes": [{"id": f"n{i}", "lang": "en", "text": "A fact."}
                                                         for i in range(n)], "official": [f"n{i}" for i in range(n)]}
        monkeypatch.setattr(svc, "_bundle_for", build)
        store.update_settings(setup_complete=True, community_enabled=True, notes_source="both")
        path = store.track_path(own)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text("{}")
        svc.items = {str(i): type("Item", (), {"track_key": k, "source": "plex"})() for i, k in enumerate(films)}
        return store, svc, TestClient(_create_app(store, svc, background=False))

    def listing(c):
        t0 = time.monotonic()
        rows = c.get("/api/v1/tracks").json()["tracks"]
        return {r["id"]: r["notes"] for r in rows}, time.monotonic() - t0

    # The very first start, with nothing saved: the index alone answers for community titles, the server's own
    # title (no community notes possible) is built at once, and the rest is built in the background.
    gate.set()
    store, svc, c = start(tmp_path)
    expected = dict(films, **{own: 2})
    assert listing(c)[0] == expected
    _wait_for_list_builds()
    assert listing(c)[0] == expected  # built in full now, and saved
    saved = json.loads((tmp_path / "cache" / "track-list.json").read_text())["lists"]["both"]
    assert set(saved) == set(expected)

    # A restart, with building slow again: answered at once from the saved list, nothing built on request.
    gate.clear()
    built.clear()
    store, svc, c = start(tmp_path)
    rows, took = listing(c)
    assert rows == expected and took < 2 and built == []
    # The community publishes two more facts for one title meanwhile: the index says so, and the list shows it now.
    films["movies/tt0000001"] += 2
    svc._index.clear()
    rows, took = listing(c)
    assert rows["movies/tt0000001"] == 5 and took < 2
    gate.set()
    _wait_for_list_builds()
    assert listing(c)[0] == dict(films, **{own: 2})
    assert "movies/tt0000001" in built

    # A restart where this server's own notes changed while it was off: that title is built on the spot, never
    # answered from the saved row; and before the libraries are read again, the saved list stands in for them.
    gate.set()
    built.clear()
    store, svc, c = start(tmp_path)
    time.sleep(0.01)
    store.track_path(own).write_text('{"changed": true}')
    svc.items = {}
    svc.scan = lambda: 0
    rows, _ = listing(c)
    assert set(rows) == set(films) | {own} and own in built
    _wait_for_list_builds()


def test_new_community_notes_are_read_at_the_newest_commit(tmp_path, monkeypatch):
    """raw.githubusercontent.com keeps a branch's files up to 5 minutes. The server asks GitHub which commit the
    branch is on (ETag: free when unchanged), reads files by that commit, and compares the index again as soon as
    the commit moves, so new notes arrive within a minute or two."""
    import httpx
    import time as _time
    store, svc, c, video = _import_setup(tmp_path)
    store.update_settings(community_enabled=True)
    base = store.settings.community_url.rstrip("/")
    assert base.startswith("https://raw.githubusercontent.com/")
    head = {"sha": "a" * 40}
    index = {"format": "factrack-index/0.2", "titles": [{"path": "movies/tt0000007", "notes": 1}]}
    asked, api = [], []

    def web(r):
        if r.url.host == "api.github.com":
            api.append(r.headers.get("if-none-match"))
            if r.headers.get("if-none-match") == '"' + head["sha"] + '"':
                return httpx.Response(304)
            return httpx.Response(200, text=head["sha"], headers={"etag": '"' + head["sha"] + '"'})
        asked.append(str(r.url))
        if r.url.path.endswith("/index.json"):
            return httpx.Response(200, json=index)
        return httpx.Response(404)
    svc.http_transport = httpx.MockTransport(web)
    clock = [1000.0]
    monkeypatch.setattr(_time, "time", lambda: clock[0])
    assert svc.index_paths(base) == frozenset({"movies/tt0000007"})
    assert asked == [base.rsplit("/", 1)[0] + "/" + "a" * 40 + "/index.json"]  # by commit, never the branch's copy
    # Within the check interval: nothing asked at all.
    clock[0] += 30
    svc.index_paths(base)
    assert len(api) == 1 and len(asked) == 1
    # Unchanged commit after the interval: a free 304, and the index kept.
    clock[0] += svc.HEAD_CHECK_S
    svc.index_paths(base)
    assert api[-1] == '"' + "a" * 40 + '"' and len(asked) == 1
    # Published: the next look (well inside the 5-minute index cache) reads the new index at the new commit.
    head["sha"] = "b" * 40
    index["titles"].append({"path": "movies/tt0000008", "notes": 3})
    clock[0] += svc.HEAD_CHECK_S
    svc._small[f"{base}/movies/tt0000007/quality.json"] = (clock[0], {"en": {"tier": "bronze"}})
    assert "movies/tt0000008" in svc.index_paths(base)
    assert asked[-1].endswith("/" + "b" * 40 + "/index.json")
    assert not svc._small  # its tiers and votes are read again at the new commit too, as the index is


def test_reading_a_repository_not_on_github_is_unchanged(tmp_path):
    store, svc, c, video = _import_setup(tmp_path)
    assert svc.dist_commit("https://example.com/notes") is None
    assert svc.read_url("https://example.com/notes/index.json") == "https://example.com/notes/index.json"


def test_the_media_roots_fence_cant_be_moved_from_a_page(tmp_path):
    """Where media is mounted is the fence for every folder the server lists or reads: set with the container."""
    from fastapi.testclient import TestClient
    from factrack.config import Store
    from factrack.service import Service
    from factrack.web.app import create_app
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, media_roots=["/media"])
    c = TestClient(create_app(store, Service(store), background=False))
    c.post("/api/ui/settings", json={"media_roots": ["/"]})
    assert store.settings.media_roots == ["/media"]
    assert c.get("/api/ui/folders/browse", params={"path": "/etc"}).status_code == 400


def test_many_status_changes_reach_the_disk_together(tmp_path, monkeypatch):
    """state.json (every title's status, megabytes on a big library) isn't written whole for each change."""
    from threading import Event

    from factrack.config import Store
    store = Store(tmp_path)
    store.STATE_WRITE_S = 0.2
    writes = []
    committed = Event()
    real = Store._write_text

    def record_write(p, t, private=False):
        if p != tmp_path / "state.json":
            return real(p, t, private)
        writes.append(p)
        real(p, t, private)
        committed.set()  # the atomic replacement has finished, even on a busy disk

    monkeypatch.setattr(Store, "_write_text", staticmethod(record_write))
    for i in range(50):
        store.set_state(str(i), status="queued", progress=0)
    assert not writes  # batched, not synchronous
    assert committed.wait(timeout=5)
    assert len(writes) == 1
    assert len(Store(tmp_path).state) == 50
    store.set_state("1", status="ready")
    store.flush_state()  # at exit
    assert Store(tmp_path).get_state("1")["status"] == "ready"


def test_settings_holding_tokens_are_readable_by_the_server_only(tmp_path):
    import os
    import stat
    from factrack.config import Store
    store = Store(tmp_path)
    store.update_settings(plex_token="secret-plex-token")
    assert stat.S_IMODE(os.stat(tmp_path / "settings.json").st_mode) == 0o600
    os.chmod(tmp_path / "settings.json", 0o644)  # saved by an older version
    Store(tmp_path)
    assert stat.S_IMODE(os.stat(tmp_path / "settings.json").st_mode) == 0o600


def test_diagnostics_and_access_logs_hold_no_webhook_key(tmp_path):
    import io
    import logging
    import logging.config
    import zipfile
    from uvicorn.config import LOGGING_CONFIG
    from factrack import logs
    from factrack.config import Store
    from factrack.service import Service
    store = Store(tmp_path)
    store.update_settings(webhook_key="hook-key-secret-123")
    logs.setup(store)
    logging.config.dictConfig(LOGGING_CONFIG)  # as uvicorn does when it starts, after the app is made
    access = logging.getLogger("uvicorn.access")
    out = io.StringIO()
    access.handlers[0].stream = out
    access.info('%s - "%s %s HTTP/%s" %d', "10.0.0.2:5", "POST", "/api/v1/plex/webhook?key=hook-key-secret-123", "1.1", 200)
    assert "hook-key-secret-123" not in out.getvalue() and "webhook?key=[hidden]" in out.getvalue()
    z = zipfile.ZipFile(io.BytesIO(logs.diagnostics(store, Service(store), None)))
    assert all(b"hook-key-secret-123" not in z.read(n) for n in z.namelist())


def test_a_sign_in_cookie_runs_out(tmp_path):
    import time as _t
    from factrack.web import auth
    secret, h = "s" * 64, auth.hash_password("correct horse")
    fresh = auth.session_token(h, secret)
    assert auth.session_ok(fresh, h, secret)
    old = auth.session_token(h, secret, int(_t.time()) - (auth.SESSION_DAYS + 1) * 86400)
    assert not auth.session_ok(old, h, secret)
    assert not auth.session_ok(fresh, auth.hash_password("new password!"), secret)  # a new password signs out
    assert not auth.session_ok("1.abc", h, secret) and not auth.session_ok("", h, secret)
    later = auth.session_token(h, secret, int(_t.time()) + 3600)  # dated in the future: refused
    assert not auth.session_ok(later, h, secret)


def test_replace_keeps_live_notes_and_surfaces_subtitle_failures(tmp_path, monkeypatch):
    import json
    from factrack.web import app as appmod
    store, svc, c, video = _import_setup(tmp_path)
    path = video.with_suffix(".zxx.srt")
    path.write_text("Protected dialogue")
    src = {"name": "Production notes", "url": "https://en.wikipedia.org/wiki/Film",
           "quote": "The lighthouse scenes were filmed at Point Reyes in 1998."}
    data = {"text": json.dumps([{"time": "0:20:01", "text": "The lighthouse scenes were shot at Point Reyes, California, in 1998.",
                                  "source": src}]), "apply": True}
    url = "/api/ui/items/7/import"
    r = c.post(url, json=data).json()
    assert r["applied"] and "already exists" in r["warning"]
    saved = store.load_track("movies/tt0000007")
    assert saved and path.read_text() == "Protected dialogue"
    data.update(mode="replace", text=json.dumps([{"time": "0:10:02",
                "text": "The storm was made with rain towers and two wind machines.",
                "source": dict(src, quote="Rain towers and two wind machines made the storm.")}]))
    monkeypatch.setattr(appmod, "validate_track", lambda *args: ["invalid replacement"])
    res = c.post(url, json=data)
    assert res.status_code == 400 and "invalid replacement" in res.text
    assert store.load_track("movies/tt0000007") == saved
    assert not store.backups("movies/tt0000007")
