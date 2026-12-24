"""Import notes someone wrote elsewhere (often with an AI chat) by pasting JSON on a title's page.

The paste is forgiving: a list of notes, or an object with "notes" (a whole Factrack bundle works too). Each note
needs its words, a moment (a time like "1:02:03", or a short line of dialogue, or both) and its proof. Notes are
pinned to this copy's dialogue so they can be fitted to other copies later, checked like any other note, and
compared with the notes already there so nothing is added twice.
"""

from __future__ import annotations

import json
import re
import urllib.parse

from .client import _title_key, contribute_params  # the form's ID: tt…, else tmdb-…, else tvdb-… for a show
from .generate import reading_time
from .srt import Cue
from .track import FORMAT, near_lines
from .validate import validate_track

CATEGORIES = ["production", "cast", "music", "location", "adaptation", "history", "reception", "continuity",
              "factual-error", "crew-visible", "anachronism", "revealing-mistake", "easter-egg", "reference", "quote",
              "other"]
MAX_IMPORT = 500
# Trivia sites: the community doesn't take them as proof (their trivia is often unchecked, and their text isn't ours to
# copy). A note needs a source that isn't one of these: Wikipedia, an interview, a news story, a book.
# Copies of Wikipedia aren't proof either: link Wikipedia itself. Same list as the notes repo's tools/validate.py.
TRIVIA_SITES = ("imdb.com", "imdb.to", "moviemistakes.com", "trivia.com", "mentalfloss.com", "tvtropes.org",
                "funtrivia.com", "factinate.com", "ranker.com", "cbr.com", "screenrant.com", "looper.com",
                "kiddle.co", "wikiwand.com", "dbpedia.org", "alchetron.com", "wikizero.com", "everybodywiki.com")


def trivia_site(url) -> bool:
    """True for a link to a trivia site (TRIVIA_SITES), or to one of its subdomains."""
    try:
        host = (urllib.parse.urlsplit(str(url or "").strip()).hostname or "").lower().rstrip(".")
    except ValueError:
        return False  # a malformed URL is handled as missing proof
    return any(host == d or host.endswith("." + d) for d in TRIVIA_SITES)


def only_trivia_sites(sources) -> bool:
    """True when a note has sources and every one is a trivia site, so nothing allowed proves it."""
    links = [s.get("url") for s in sources if isinstance(s, dict)] if isinstance(sources, list) else []
    return bool(links) and all(trivia_site(u) for u in links)


def template(title: str, imdb: str, runtime_ms: int, lang: str = "en", existing: dict | None = None) -> str:
    """What to hand an AI chat: the instructions, then the exact shape to answer in. With `existing` (a bundle),
    the notes already there come along with their ids, so the answer can keep, fix or add to them."""
    h, m = divmod(runtime_ms // 60000, 60)
    example = {
        "film": title, "imdb": imdb,
        "notes": [{
            "time": "0:12:34",
            "line": "a few words someone says at that moment",
            "text": "One or two sentences of trivia, in your own words, about what's on screen right then.",
            "category": "production",
            "spoiler": False,
            "source": {"name": "Wikipedia: " + title, "url": "https://en.wikipedia.org/wiki/...",
                       "quote": "The sentence from the source that proves the note, copied word for word."},
        }],
    }
    return (
        f"Write timed trivia notes for the film \"{title}\" ({imdb}, runtime {h}:{m:02d}:00) in this JSON format.\n"
        "Rules:\n"
        "- time: when the note should appear, as H:MM:SS.\n"
        "- line: 3 to 8 words of dialogue spoken within a few seconds of that time (it pins the note to the scene; "
        "leave it out if you aren't sure of the exact words).\n"
        "- text: 1 or 2 sentences, under 200 characters, in your own words. Never copy the source's sentence.\n"
        f"- category: one of {', '.join(CATEGORIES)}.\n"
        "- spoiler: true if it gives away something that happens later in the film.\n"
        "- source: a real page you are sure of, and a quote from it of at least 25 characters that proves the note. "
        "Use Wikipedia, an interview, a news story or a book. Never IMDb or another trivia site: they aren't accepted "
        "as proof.\n"
        "- Space notes at least 30 seconds apart. Reply with the JSON only.\n\n"
        + (("These notes are already there. Keep each one's \"id\" if you return it (changed or not), and give new "
            "notes no id. Don't repeat a fact that's already covered.\n\n" + export_notes(existing) + "\n\n"
            "Answer in the same format, with the new notes (and any you corrected):\n")
           if existing and existing.get("notes") else "")
        + json.dumps(example, indent=2, ensure_ascii=False) + "\n"
    )


def hms(ms: int) -> str:
    """0:03:14, or 0:03:14.500 when the moment isn't on a whole second (so shared notes keep their exact time)."""
    out = f"{ms // 3_600_000}:{ms // 60_000 % 60:02}:{ms // 1000 % 60:02}"
    return out + f".{ms % 1000:03}" if ms % 1000 else out


def export_note(n: dict) -> dict:
    """A note in the paste format (what the template asks for), keeping its id so a paste back updates it."""
    # A note from a repository may be malformed: export what can be read rather than failing the whole title.
    sources = [{k: s[k] for k in ("name", "url", "quote", "retrieved") if isinstance(s.get(k), str) and s[k]}
               for s in (n.get("sources") if isinstance(n.get("sources"), list) else []) if isinstance(s, dict)]
    anchor = n.get("anchor") if isinstance(n.get("anchor"), dict) else {}
    out = {"id": n["id"], "time": hms(n["start_ms"]), "line": anchor.get("text") or "",
           "text": n["text"], "category": n.get("category") or "other", "spoiler": n.get("spoiler") is True,
           # SPEC 5: a note that doesn't say who wrote it counts as AI. Saying "human" here would drop its
           # "AI, not checked" warning when the export is pasted back.
           "origin": n.get("origin") if n.get("origin") in ("ai", "human") else "ai"}
    # Every source, so editing one note and pasting it back keeps all its proof (one source keeps the simple form).
    if len(sources) > 1:
        out["sources"] = sources
    else:
        out["source"] = sources[0] if sources else {}
    return out


def export_notes(bundle: dict) -> str:
    return json.dumps({"film": bundle.get("title", ""), "imdb": _title_key(bundle),
                       "notes": [export_note(n) for n in sorted(bundle.get("notes") or [], key=lambda n: n["start_ms"])]},
                      indent=2, ensure_ascii=False)


SHARE_QUOTE_MAX = 400  # community submission limit after whitespace normalization
# A signed-out visit encodes this link a second time as GitHub's return_to.
# Allow for expansion of every %xx to %25xx. A longer redirect can silently lose the draft.
SHARE_URL_MAX = 4000


def share_proof(note: dict) -> dict | None:
    """Both community forms accept one proof. Keep all the originals in local notes and exports."""
    sources = note.get("sources")
    for s in sources if isinstance(sources, list) else []:
        if not isinstance(s, dict) or not all(isinstance(s.get(k), str) and s[k].strip() for k in ("name", "url", "quote")):
            continue
        if len(" ".join(s["quote"].split())) > SHARE_QUOTE_MAX:
            continue  # never truncate evidence to make a submission pass
        try:
            link = urllib.parse.urlsplit(s["url"].strip())
        except ValueError:
            continue
        if link.scheme in ("https", "http") and link.hostname and not trivia_site(s["url"]):
            return s
    return None


def _for_form(note: dict) -> dict:
    proof = share_proof(note)
    return dict(note, sources=[proof] if proof else [])


def share_note_url(note: dict, title: dict, repo: str) -> str:
    """Open a draft. The issue template itself supplies the label for ordinary contributors."""
    fields = dict(contribute_params(_for_form(note), title))
    fields.pop("labels", None)
    fields["time"] = hms(note["start_ms"])
    return f"https://github.com/{repo}/issues/new?" + urllib.parse.urlencode(fields)


def share_batches(notes: list[dict], bundle: dict, repo: str, runtime_ms: int | None = None,
                  *, similar: list | None = None) -> list[str]:
    """Links to the community's "Add several notes" form, each filled with as many notes as fit. runtime_ms: the
    running time of this copy, which the notes' times are on (the community records it with a title's first notes)."""
    ep = bundle.get("episode") or None
    base = {"template": "notes.yml", "imdb": _title_key(bundle),
            "film": bundle.get("title", ""), "episode": f"S{ep['season']:02}E{ep['episode']:02}" if ep else "",
            "lang": next((n.get("lang") for n in notes if n.get("lang")), "en")}
    if runtime_ms:
        base["runtime"] = hms(int(runtime_ms))
    links, batch = [], []

    def link(items, part=None, parts=9):
        # "Notes: Home Alone, 8 notes, part 1 of 4": a bare "(8)" after a film's name read as its year or a sequel
        count = f"{len(items)} note{'' if len(items) == 1 else 's'}"
        q = dict(base, title=f"Notes: {bundle.get('title', '')}, {count}" + (f", part {part} of {parts}" if part else ""),
                 notes=json.dumps([{**{k: v for k, v in export_note(n).items() if k != "id"},
                                   **({"lang": n["lang"]} if n.get("lang") and n["lang"] != base["lang"] else {})}
                                  for n in items],
                                  indent=1, ensure_ascii=False))
        return f"https://github.com/{repo}/issues/new?" + urllib.parse.urlencode(q)

    for n in sorted(notes, key=lambda n: n["start_ms"]):
        n = _for_form(n)
        # Leave room for the final part number, even with ten or more parts.
        if batch and len(link(batch + [n], len(notes), len(notes))) > SHARE_URL_MAX:
            links.append(batch)
            batch = []
        batch.append(n)
    if batch:
        links.append(batch)
    if similar is not None:
        # Once a part is accepted, later parts can also match it. The community checks
        # the full text first, then word overlap. Compute each word set only once.
        from .client import _same_words
        from .service import _near, _words
        seen = []
        for part, group in enumerate(links, 1):
            for current in group:
                text = " ".join(current["text"].split())
                words = _words(text)
                for prev_part, prior, prev_text, prev_words in seen:
                    if text == prev_text or _same_words(words, prev_words, _near(prior, current)):
                        pair = {"part": part, "first": hms(prior["start_ms"]), "second": hms(current["start_ms"])}
                        if prev_part != part:
                            pair["first_part"] = prev_part
                        similar.append(pair)
                        break
                else:
                    seen.append((part, current, text, words))
    return [link(b, i + 1 if len(links) > 1 else None, len(links)) for i, b in enumerate(links)]


def _time(v) -> int | None:
    """'1:02:03', '62:03', '3723' or 3723 (seconds) -> ms."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v * 1000) if v >= 0 else None
    if not isinstance(v, str) or not re.fullmatch(r"\s*\d+(:\d{1,2}){0,2}([.,]\d+)?\s*", v):
        return None
    head, _, frac = v.strip().replace(",", ".").partition(".")
    secs = 0
    for part in head.split(":"):
        secs = secs * 60 + int(part)
    return secs * 1000 + (int((frac + "000")[:3]) if frac else 0)


_W = re.compile(r"[a-z0-9']+")


def _words(s: str) -> list[str]:
    return _W.findall(s.lower().replace("’", "'"))


def find_line(line: str, cues: list[Cue], near_ms: int | None = None) -> Cue | None:
    """The cue that says `line` (or most of it), the one nearest `near_ms` when it's said more than once."""
    want = _words(line)
    if len(want) < 2:
        return None
    hits = []
    for c in cues:
        have = _words(c.text)
        text = " ".join(have)
        if " ".join(want) in text:
            score = 1.0
        else:
            score = len(set(want) & set(have)) / len(set(want))
        if score >= 0.7:
            hits.append((score, c))
    if not hits:
        return None
    best = max(s for s, _ in hits)
    hits = [c for s, c in hits if s == best]
    return min(hits, key=lambda c: abs(c.start_ms - near_ms)) if near_ms is not None else hits[0]


def cue_at(ms: int, cues: list[Cue]) -> Cue | None:
    """The line spoken at or just before `ms` (within 30 s), else the next one (within 30 s)."""
    before = [c for c in cues if c.start_ms <= ms and ms - c.start_ms <= 30_000]
    if before:
        return before[-1]
    after = [c for c in cues if c.start_ms > ms and c.start_ms - ms <= 30_000]
    return after[0] if after else None


def _sources(raw: dict) -> list:
    src = raw.get("sources")
    if isinstance(src, list):
        items = src
    elif isinstance(raw.get("source"), dict):
        items = [raw["source"]]
    elif raw.get("url") or raw.get("quote"):
        items = [{"name": raw.get("source") if isinstance(raw.get("source"), str) else "", "url": raw.get("url"),
                  "quote": raw.get("quote")}]
    else:
        items = []
    out = []
    for s in items:
        if isinstance(s, dict):
            out.append({k: s[k].strip() if isinstance(s[k], str) else s[k] for k in ("name", "url", "quote", "retrieved")
                        if s.get(k) not in (None, "")})
    return out


def parse(text: str, cues: list[Cue], existing: list[dict], lang: str = "en", runtime_ms: int = 0) -> dict:
    """Read a paste. Returns {"notes": ready notes, "duplicates": [...], "problems": [...], "total": n}."""
    from .service import same_fact  # the same "says the same thing" check the community merge uses

    try:
        data = json.loads(text)
    except RecursionError:  # thousands of brackets inside each other: not notes, and not a server error either
        return {"notes": [], "updates": [], "unchanged": [], "duplicates": [], "total": 0,
                "problems": [{"n": 0, "text": "", "why": "That isn't a list of facts (it's nested too deeply)."}]}
    except json.JSONDecodeError as e:
        fenced = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)  # an AI chat often wraps it in a code block
        try:
            data = json.loads(fenced.group(1)) if fenced else None
        except json.JSONDecodeError:
            data = None
        if data is None:
            return {"notes": [], "updates": [], "unchanged": [], "duplicates": [], "total": 0,
                    "problems": [{"n": 0, "text": "", "why": f"That isn't valid JSON ({e.msg}, line {e.lineno})."}]}
    raw = data.get("notes") if isinstance(data, dict) else data
    if not isinstance(raw, list):
        return {"notes": [], "updates": [], "unchanged": [], "duplicates": [], "total": 0,
                "problems": [{"n": 0, "text": "", "why": "Expected a list of facts, or an object with \"notes\"."}]}
    raw = raw[:MAX_IMPORT]
    by_id = {n["id"]: n for n in existing if isinstance(n.get("id"), str)}
    taken = set(by_id)
    updates, same = [], []
    seen_texts = [str(n.get("text") or "") for n in existing]
    notes, dupes, problems = [], [], []
    for i, r in enumerate(raw, 1):
        if not isinstance(r, dict):
            problems.append({"n": i, "text": "", "why": "Not a fact (expected an object)."})
            continue
        words = str(r.get("text") or "").strip()
        why = lambda m: problems.append({"n": i, "text": words[:80], "why": m})  # noqa: E731
        if not words:
            why("No text.")
            continue
        at = r["start_ms"] if isinstance(r.get("start_ms"), int) and r["start_ms"] >= 0 else _time(r.get("time"))
        anchor = r.get("anchor")
        anchor_text = r.get("line") or (anchor.get("text") if isinstance(anchor, dict) else None)
        cue = find_line(anchor_text, cues, at) if isinstance(anchor_text, str) and anchor_text.strip() else None
        if cue is None and at is not None:
            cue = cue_at(at, cues)
        if at is None and cue is None:
            why("No time, and its line wasn't found in this copy's dialogue." if anchor_text else "No time.")
            continue
        if cue is None:
            why("No dialogue within 30 seconds of that time to pin it to. Add a line, or move it next to some.")
            continue
        if at is None or (anchor_text and abs(cue.start_ms - at) > 120_000):
            at = cue.start_ms  # the line is the better guide than a time that's well off
        sources = _sources(r)
        if not sources:
            why("No source. Each fact needs a source: its name, a link, and a quote that proves the fact.")
            continue
        if any(not str(x.get("name") or "").strip() for x in sources):
            why("The source needs a name, such as the site's, the book's or the interview's.")
            continue
        if any(len(str(x.get("quote") or "")) < 25 for x in sources):
            why("The source quote is missing or too short (25 characters at least, copied word for word).")
            continue
        if any(not re.match(r"^https?://[^/\s]+\.[^\s]+$", str(x.get("url") or "")) for x in sources):
            why("The source needs a full link starting with https://.")
            continue
        if only_trivia_sites(sources):
            why("Its only proof is IMDb or another trivia site, which isn't accepted. Give a source like Wikipedia, "
                "an interview or a news story.")
            continue
        given = r.get("id") if isinstance(r.get("id"), str) else None
        old = by_id.get(given)
        category = r.get("category") if r.get("category") in CATEGORIES else (old or {}).get("category") or "other"
        spoiler = r.get("spoiler") if isinstance(r.get("spoiler"), bool) else (old or {}).get("spoiler")
        duration = r.get("duration_ms")
        if type(duration) is not int or duration <= 0:
            duration = old.get("duration_ms") if old and old.get("text") == words else None
        language = r.get("lang") if isinstance(r.get("lang"), str) and r["lang"] else (old or {}).get("lang") or lang
        if old:
            # A correction can be a single URL, a second source or a fraction of a second.
            if (old.get("text") == words and (old.get("category") or "other") == category
                    and bool(old.get("spoiler")) == bool(spoiler)
                    and old["start_ms"] == at and old.get("duration_ms") == duration
                    and (old.get("lang") or lang) == language and _sources(old) == sources):
                same.append({"n": i, "text": words[:80]})
                continue
        elif any(same_fact(words, t) for t in seen_texts):
            dupes.append({"n": i, "text": words[:80]})
            continue
        if given and given in by_id:
            nid = given
        else:
            nid = re.sub(r"[^a-z0-9]+", "-", words.lower())[:32].strip("-") or "note"
            base, k = f"imp-{nid}", 1
            nid = base
            while nid in taken:
                k += 1
                nid = f"{base}-{k}"
        note = {
            "id": nid, "start_ms": at,
            "duration_ms": duration or reading_time(words),
            "anchor": {"text": cue.text, "cue_start_ms": cue.start_ms, "near": near_lines(cue, cues)},
            "lang": language,
            "text": words, "category": category, "sources": sources,
            "origin": r.get("origin") if r.get("origin") in ("ai", "human") else "ai", "reviewed": False,
        }
        if old:
            if old.get("author"):
                note["author"] = old["author"]
            if old.get("text") == words and old.get("lang") == language and old.get("translations"):
                note["translations"] = old["translations"]
            if (at == old["start_ms"] and isinstance(old.get("anchor"), dict)
                    and (not anchor_text or anchor_text == old["anchor"].get("text"))):
                note["anchor"] = old["anchor"]
        if isinstance(spoiler, bool):
            note["spoiler"] = spoiler
        trial = {"format": FORMAT, "title": "x", "ids": {"imdb": "tt0000001"}, "reference": {"runtime_ms": runtime_ms},
                 "license": "CC-BY-SA-4.0", "official": [nid], "notes": [note]}
        issues = [p.split(": ", 1)[-1] if p.startswith("notes/") else p for p in validate_track(trial)]
        if issues:
            why("; ".join(dict.fromkeys(issues))[:300])
            continue
        if nid in by_id:
            note["origin"] = by_id[nid].get("origin", note["origin"]) if r.get("origin") not in ("ai", "human") else note["origin"]
            updates.append(note)
            continue
        taken.add(nid)
        seen_texts.append(words)
        notes.append(note)
    return {"notes": notes, "updates": updates, "unchanged": same, "duplicates": dupes, "problems": problems,
            "total": len(raw)}
