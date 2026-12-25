"""What each call apps make answers with, for /openapi.json and the API page. A description only: nothing is checked or
left out of an answer because of it, and readers should ignore fields they don't know (SPEC 11.1)."""
from __future__ import annotations

from .. import client


def _obj(about: str = "", optional: str = "", **props) -> dict:
    """An object whose fields are always there, except those named in `optional`."""
    out = {"type": "object", "properties": props}
    need = [k for k in props if k not in optional.split()]
    if need:
        out["required"] = need
    return {**out, "description": about} if about else out


def _t(kind: str, about: str = "", null: bool = False, **more) -> dict:
    out = {"type": [kind, "null"] if null else kind, **more}
    return {**out, "description": about} if about else out


def text(about="", **kw): return _t("string", about, **kw)          # noqa: E704
def whole(about="", **kw): return _t("integer", about, **kw)        # noqa: E704
def yes(about="", **kw): return _t("boolean", about, **kw)          # noqa: E704
def rows(of, about=""): return _t("array", about, items=of)         # noqa: E704
def table(of, about=""): return _t("object", about, additionalProperties=of)  # noqa: E704
def ref(name): return {"$ref": f"#/components/schemas/{name}"}      # noqa: E704


IDS = _obj("The title's ids. A show's ids for an episode.", "imdb tmdb tvdb", imdb=text(), tmdb=whole(), tvdb=whole())
LINE = _obj("", "text cue_start_ms", text=text(), cue_start_ms=whole())
_NOTE = dict(
    id=text("Stays the same when the note is edited"),
    start_ms=whole("When to show it, in milliseconds from the start"), duration_ms=whole("How long to show it"),
    text=text("The fact, ready to show"), category=text("", enum=sorted(client.CATEGORIES)),
    sources=rows(_obj("Where the fact comes from", "name url quote retrieved", name=text(), url=text(), quote=text("The words that prove it"),
                      retrieved=text())),
    anchor=_obj("The line of dialogue it belongs to, to fit it to another copy", "text cue_start_ms near", text=text(),
                cue_start_ms=whole(), near=rows(LINE)),
    origin=text("ai: written by an AI. Until reviewed is true, show \"AI, not checked\" with it (SPEC 5)"),
    reviewed=yes("A person has checked it"), spoiler=yes("It gives away something that comes later"),
    sync=_obj("How it was placed on this copy", method=text()),
    translated_from=text("The language it was written in, when it is shown in another"))
_OPT = "category sources anchor origin reviewed spoiler sync translated_from"
EPISODE = {**_obj("For an episode; null or left out for a film", "season episode", season=whole(null=True), episode=whole(null=True)),
           "type": ["object", "null"]}
EDITIONS = rows(_obj(), "Maps to other cuts (SPEC 6.7)")
SELECTION = _obj("What was picked", "set level categories spoilers", set=text(), level=text(),
                 categories=rows(text(), "When only some were asked for"), spoilers=yes("False when spoilers were left out"))
SYNC = _obj("How the notes were fitted to this copy", "timing_matches pictures unchecked runtime_ms cut edition", notes=whole("Notes that fit"),
            anchored=whole("Placed by their own line of dialogue"), hidden=rows(text(), "Notes left out: their scene may not be in this copy"),
            speed=_t("number", "1 for the same speed, about 0.96 for PAL"), timing_matches=whole("Placed by when lines appear, not by their words"),
            pictures=yes("Timed by the copy's picture subtitles"),
            edition=text("The cut the copy was found to be, when the title has facts for more than one (SPEC 6.7)", null=True))
SCHEMAS = {
    "Error": _obj("Every answer that isn't 2xx", detail=text("One sentence, fit to show a person")),
    "Note": _obj("One fact (SPEC 4)", _OPT, **_NOTE),
    "ServedNote": _obj("One fact, fitted to the file", _OPT + " contribute_url from", **_NOTE,
                       contribute_url=text("Where a viewer can suggest a correction"),
                       **{"from": text("community, or server for one written or changed here")}),
    "BundleNote": _obj("One fact with every language it has", _OPT + " lang translations author format", **_NOTE, format=text(), lang=text(), author=text(),
                       translations=table(_obj("", "text", text=text()))),
    "Track": _obj("A title's notes, picked and ready to play, on the reference copy's clock (SPEC 3)",
                  "format title ids reference license language selection editions episode", format=text(), title=text(), ids=IDS,
                  reference=_obj("The copy the times were made on", "runtime_ms edition release hash size", runtime_ms=whole(),
                                 edition=text(null=True), release=text(null=True), hash=text(), size=whole()),
                  license=text(), language=text(), selection=SELECTION, episode=EPISODE, editions=EDITIONS, notes=rows(ref("Note"))),
    "Bundle": _obj("Every note a title has, in every language, and its ranked master (SPEC 3.2)",
                   "format title ids reference license editions episode checks generated", format=text(), title=text(), ids=IDS, reference=_obj(), license=text(),
                   episode=EPISODE, editions=EDITIONS, checks=_obj("The repository's checks of this title"),
                   generated=_obj("With facts this server's AI wrote: by what, and when"),
                   notes=rows(ref("BundleNote")), official=rows(text(), "Note ids, best first")),
    "ItemNotes": _obj("The notes for one file, already picked and timed to it: show each at start_ms", "ids", key=text("The title's Factrack id"), title=text(),
                      ids=IDS, language=text(), selection=SELECTION,
                      fitted_to_file=yes("True: timed to this file. False: the times are the reference copy's, and may be off"),
                      sync=SYNC, notes=rows(ref("ServedNote"))),
    "Generation": _obj("How making facts for a title is going", "started", title=text(),
                       started=yes("POST only: this call started it"),
                       state=text("", enum=["idle", "queued", "working", "done", "failed", "unavailable"]), message=text("Fit to show a viewer"),
                       progress=_t("number", "0 to 1", null=True), notes=whole("Notes ready now"),
                       covered=rows(rows(whole()), "Stretches [from_ms, to_ms] already done"), unreviewed=yes("Some are AI-written and unchecked"),
                       can_start=yes("POST would start it"), reason=text("Why not, or why it failed", null=True),
                       queue_position=whole("1 is next", null=True)),
    "Session": _obj("One thing being watched", "media_version", id=text(), mine=yes("By someone this device follows"),
                    player=_obj(), library=text(), item=text("That library's own id"), key=text("The title's Factrack id", null=True),
                    title=text(null=True), episode={}, state=text("playing, paused or buffering"), position_ms=whole("Moved on to now"),
                    age_ms=whole("Since the player last said"), rate=_t("number"), fitted=yes("Whether its notes are timed to that file", null=True),
                    notes_url=text("This copy's notes"), media_version=whole()),
}
_OK = _obj("", ok=yes())
_FILE = _obj("", id=text(), title=text(), kind=text("movie or episode"), year=whole(null=True), key=text(null=True), show=text(null=True),
             season=whole(null=True), episode=whole(null=True), name=text("The file's name"), stream=text("Where to play it from"))
_SUB = _obj("", id=whole(), language=text(null=True), forced=yes(), sdh=yes(), format=text("srt, ass, ssa or vtt"), name=text(), url=text())
_LIB = _obj("", id=text("plex, jellyfin, emby or files"), kind=text(), name=text())
ANSWERS = {
    "/.well-known/factrack": _obj("What this server offers (SPEC 10.1)", factrack=text("The spec version"), name=text(), api=text(),
                                  classes=rows(text()), sources=rows(text()), formats=rows(text()), generate=yes("Apps may ask the AI for notes"),
                                  more=yes(), repositories=rows(_obj("", name=text(), url=text())), libraries=rows(_LIB), match=yes(),
                                  quality=yes(), highlights=yes(), now_playing=yes()),
    "/api/v1/highlights": _obj("", format=text(), titles=table(_obj(), "By the title's Factrack id")),
    "/api/v1/tracks": _obj("", tracks=rows(_obj("", "ids title quality", id=text(), title=text(null=True), ids=IDS, languages=rows(text()),
                                                notes=whole("Every note"), official=whole("In the ranked master"),
                                                quality=table(text(), "Language to bronze, silver, gold or platinum"))),
                           levels=rows(text()), sets=rows(text()), sources=rows(text()), categories=table(text(), "Category to its name"),
                           category_groups=table(rows(text())), default=_obj("What this server picks when you don't ask")),
    "/api/v1/tracks/{track_id}": ref("Track"), "/api/v1/tracks/{track_id}/bundle": ref("Bundle"),
    "/api/v1/tracks/{track_id}/notes": _obj("", notes=rows(ref("Note"))),
    "/api/v1/tracks/{track_id}/fit": _obj("", track=ref("Track"), stats=SYNC),
    "/api/v1/tracks/{track_id}/quality": _obj("", repositories=rows(_obj("", name=text(), url=text(), quality=table(
        _obj("By language", "tier next", tier=text(null=True), next=rows(_obj()))))) ),
    "/api/v1/tracks/{track_id}/more": ref("Generation"),
    "/api/v1/plex/{rating_key}/notes": ref("ItemNotes"), "/api/v1/media/{library}/{item}/notes": ref("ItemNotes"),
    "/api/v1/plex/{rating_key}/generate": ref("Generation"), "/api/v1/media/{library}/{item}/generate": ref("Generation"),
    "/api/v1/media": _obj("", libraries=rows(_LIB)),
    "/api/v1/media/files": _obj("", files=rows(_FILE), total=whole(), offset=whole(), next_offset=whole("null on the last page", null=True)),
    "/api/v1/media/files/{item}/subtitles": _obj("", subtitles=rows(_SUB)),
    "/api/v1/match": _obj("", "file", key=text("The title's Factrack id"), title=text(), year=whole(null=True), kind=text("movie or episode"),
                          by=text("What settled it"), same_copy=yes("This server's notes were made on that exact file"), file=text()),
    "/api/v1/media/webhook": _OK, "/api/v1/files/webhook": _OK, "/api/v1/plex/webhook": _OK, "/healthz": _OK,
    "/api/v1/status": _obj("Counts only, no titles", version=text(), titles=whole("In the library"), with_facts=whole("Titles showing facts"),
                           facts=whole("Facts they show"), unchecked=whole("Of those, AI-written and unchecked"), to_review=whole("Titles waiting for the owner"),
                           need_subtitles=whole(), failed=whole(), in_progress=whole(), media=_obj("", kind=text(null=True), ok=yes()),
                           ok=yes("False while the media server doesn't answer")),
    "/api/v1/pair": _obj("", request=text("Poll GET /api/v1/pair/{request}"), code=text("Show it: the owner approves it in Settings"), expires_in=whole("Seconds")),
    "/api/v1/pair/invite": _obj("", state=text(), token=text("Send as Authorization: Bearer. Given once")),
    "/api/v1/pair/{request_id}": _obj("", "token", state=text("waiting, approved, denied or expired"), token=text("Given once, when approved")),
    "/api/v1/now-playing": _obj("", "reading", sessions=rows(ref("Session")), reading=yes("Still finding out: ask again")),
    "/api/v1/now-playing/hooks": _obj("", id=text("To delete it")), "/api/v1/now-playing/hooks/{hook_id}": _OK,
}
FILES = {"/api/v1/tracks/{track_id}.srt": ("text/plain", "SubRip"), "/api/v1/tracks/{track_id}.vtt": ("text/vtt", "WebVTT"),
         "/api/v1/media/files/{item}/stream": ("video/*", "The video. Range requests work"),
         "/api/v1/media/files/{item}/subtitles/{n}": ("text/plain", "The subtitle file as it is on disk"),
         "/api/v1/now-playing/events": ("text/event-stream", "The same answer as GET /api/v1/now-playing, at each change")}
UNCHANGED = "Not changed since the answer whose ETag you sent as If-None-Match. No body"


def describe(spec: dict) -> dict:
    spec.setdefault("components", {}).setdefault("schemas", {}).update(SCHEMAS)
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            answers = op.setdefault("responses", {})
            ok = answers.setdefault("200", {"description": "OK"})
            if path in FILES:
                kind, about = FILES[path]
                ok.update(description=about, content={kind: {"schema": {"type": "string"}}})
            elif path in ANSWERS:
                ok["content"] = {"application/json": {"schema": ANSWERS[path]}}
            if method == "get" and has_etag(path):
                answers["304"] = {"description": UNCHANGED}
            answers.pop("422", None)  # a bad value is a 400 here (SPEC 10)
            why = {"application/json": {"schema": ref("Error")}}
            answers["4XX"] = {"description": "Couldn't do it, and why", "content": why}
            answers["5XX"] = {"description": "Couldn't do it just now, and why: 503 for the moments after a start, 502 when the "
                                             "media server doesn't answer. Try again", "content": why}
            if path.endswith("/stream"):
                answers["206"] = {"description": "The part a Range header asked for", "content": ok["content"]}
                answers["416"] = {"description": "The file ends before the part a Range header asked for",
                                  "content": {"text/plain": {"schema": {"type": "string"}}}}
    return spec


def has_etag(path: str) -> bool:
    """Answers that stay the same for long: facts and lists. Never what's playing, pairing, videos or progress."""
    return path.startswith(("/api/v1/tracks", "/api/v1/highlights", "/api/v1/plex/", "/api/v1/media", "/.well-known/")) \
        and not path.endswith(("/stream", "/generate", "/more", "/webhook"))
