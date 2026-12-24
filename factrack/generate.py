"""Turn subtitles + sources into a checked, timed trivia track."""

from __future__ import annotations

from .client import CATEGORIES

import difflib
import math
import re
import unicodedata
from dataclasses import dataclass, field

from .llm import LLM, extract_json
from .sources import Source
from .srt import Cue, format_time

GENERATE_SYSTEM = """\
You write "Factrack" notes: short trivia pop-ups shown on screen while someone watches a movie or episode, \
like AMC's Story Notes or VH1's Pop-Up Video.

Rules that matter more than anything else:
- Use ONLY facts stated in the SOURCES provided. Do not use your own memory of the film, even if you are sure. \
If the sources don't support enough notes, write fewer. Zero notes is acceptable.
- A web page counts only for what it states as fact itself: ignore reader comments, ads, rumors it reports and \
other films it mentions in passing.
- Every note cites one source id and copies an `evidence` passage from that source word for word \
(one or two sentences, exactly as written, so it can be found by string search).
- Every note is attached to the subtitle cue where it is most relevant: give that cue's number and copy \
a few words from that cue word for word as `quote`.
- Pick the moment the fact is about (an actor's first scene, the scene that was filmed somewhere notable, \
the line that was improvised). If a fact has no specific moment, place it at a quiet moment early in the film.
- Write each note in your own words (do not copy the source sentence), at most 180 characters, \
plain and conversational. No spoilers for anything that hasn't happened yet at that point in the film.
- Spread notes across the whole runtime; do not cluster them.
- List the notes best first: the most surprising, scene-specific facts at the top. Viewers who want only a \
few notes see the top of your list, so the order matters.

Reply with JSON only, in this shape:
{"notes": [{"cue": 12, "quote": "words from that cue", "text": "the note", "source": "S1", \
"evidence": "exact sentence from the source", "category": "one of the categories below"}]}

Categories: production (behind the scenes), cast, music, location, adaptation (changes from the book or source), \
history (the real events), reception (box office, awards), continuity (a continuity error visible at that moment), \
factual-error, crew-visible (crew or equipment in shot), anachronism, revealing-mistake, easter-egg (a hidden \
detail), reference (a nod to another work), quote (about the line just spoken), other. A goof needs a source that \
describes the mistake, like any other note.
"""

VERIFY_SYSTEM = """\
You are a strict fact-checker. For each note, decide whether the cited evidence passage fully supports \
everything the note claims. Anything extra, exaggerated or unsupported means supported=false. \
Reply with JSON only: {"results": [{"id": "n01", "supported": true, "reason": "short reason"}]}
"""


@dataclass
class Note:
    id: str
    cue: Cue
    quote: str
    text: str
    source: Source
    evidence: str
    category: str = "other"
    start_ms: int = 0
    duration_ms: int = 9000
    rejected: str | None = None
    extra: dict = field(default_factory=dict)


def normalize(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9 ]+", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def contains_fuzzy(haystack: str, needle: str, threshold: float = 0.85) -> bool:
    """True if `needle` appears in `haystack` exactly or nearly (after normalizing)."""
    h, n = normalize(haystack), normalize(needle)
    if not n:
        return False
    if n in h:
        return True
    # A run of `need` characters of n always takes in n's middle, so only the places where that middle is need a
    # look. (Comparing every character with every other took a second for each passage a model made up.)
    need = math.ceil(threshold * len(n))
    first, last = len(n) - need, need
    if first >= last:
        return difflib.SequenceMatcher(None, h, n, autojunk=False).find_longest_match(0, len(h), 0, len(n)).size >= need
    middle, at = n[first:last], -1
    while (at := h.find(middle, at + 1)) >= 0:
        before, after = 0, 0
        while before < first and at > before and h[at - before - 1] == n[first - before - 1]:
            before += 1
        while last + after < len(n) and at + len(middle) + after < len(h) and h[at + len(middle) + after] == n[last + after]:
            after += 1
        if before + len(middle) + after >= need:
            return True
    return False


def find_cue(cues: list[Cue], cue_number: int | None, quote: str, window: int = 8) -> Cue | None:
    """Confirm the quote is really in the cue the model named (or a nearby one)."""
    if not quote.strip():
        return None
    by_index = {c.index: c for c in cues}
    if cue_number in by_index:
        order = [cue_number] + [cue_number + d * s for d in range(1, window + 1) for s in (-1, 1)]
        for i in order:
            c = by_index.get(i)
            if c and contains_fuzzy(c.text, quote):
                return c
    return None


def format_cues(cues: list[Cue]) -> str:
    return "\n".join(f"[{c.index}] {format_time(c.start_ms)[:8]} {c.text}" for c in cues)


def format_sources(sources: list[Source]) -> str:
    return "\n\n".join(f"<source id=\"{s.id}\" name=\"{s.name}\">\n{s.text}\n</source>" for s in sources)


def generate_notes(
    llm: LLM,
    title: str,
    cues: list[Cue],
    sources: list[Source],
    max_notes: int = 20,
    verify: bool = True,
    min_gap_ms: int = 60_000,
    log=print,
    covered: list[str] | None = None,
    part: str = "",
    first_id: int = 1,
    placed_ms: list[int] | None = None,
) -> tuple[list[Note], list[Note]]:
    """Return (accepted, rejected) notes. covered: notes the title already has (the community's): the model is told
    to skip those facts, even reworded, so its notes only fill the gaps.

    Writing a title in parts (so a viewer sees notes for the stretch they're about to watch first): `cues` is that
    part's dialogue, `part` tells the model which stretch it is, `first_id` keeps ids unique across parts and
    `placed_ms` (the start times of notes already written) keeps the new ones apart from them."""
    already = ""
    if covered:
        listed = "\n".join(f"- {t}" for t in covered[:80])
        already = ("ALREADY COVERED (these notes exist for this title already; do NOT write a note about any of these "
                   f"facts, even in other words or at another moment; find different facts):\n{listed}\n\n")
    user = (
        f"TITLE: {title}\nWrite up to {max_notes} notes.\n{part + chr(10) if part else ''}\n{already}"
        f"SOURCES:\n{format_sources(sources)}\n\n"
        f"SUBTITLE CUES ([number] time text):\n{format_cues(cues)}"
    )
    log(f"Asking the model for up to {max_notes} notes...")
    raw = _listed(extract_json(llm.complete(GENERATE_SYSTEM, user), "notes"), "notes")
    by_id = {s.id: s for s in sources}

    accepted: list[Note] = []
    rejected: list[Note] = []
    for i, item in enumerate(raw, 1):
        src = by_id.get(str(item.get("source", "")))
        cue = find_cue(cues, _int(item.get("cue")), str(item.get("quote", "")))
        note = Note(
            id=f"n{i + first_id - 1:02}",
            cue=cue or Cue(0, 0, 0, ""),
            quote=_plain(item.get("quote", "")),
            text=_plain(item.get("text", "")),
            source=src or Source("?", "unknown", None, ""),
            evidence=_plain(item.get("evidence", "")),
            category=str(item.get("category", "other")) if str(item.get("category")) in CATEGORIES else "other",
        )
        if not note.text:
            note.rejected = "empty note"
        elif src is None:
            note.rejected = "cites an unknown source"
        elif cue is None:
            note.rejected = "quote not found in the subtitles near the cue it named"
        elif len(normalize(note.evidence)) < 25:
            note.rejected = "evidence quote too short to prove anything"
        elif not contains_fuzzy(src.text, note.evidence, 0.95):
            note.rejected = "evidence not found in the source (possibly invented)"
        elif len(note.text) > 200:
            note.rejected = "too long"
        elif copied_from(note.text, note.evidence):
            note.rejected = "copies the source wording instead of rephrasing it"
        (rejected if note.rejected else accepted).append(note)

    if verify and accepted:
        log(f"Fact-checking {len(accepted)} notes against their evidence...")
        payload = "\n\n".join(
            f"id: {n.id}\nnote: {n.text}\nevidence: {n.evidence}" for n in accepted
        )
        results = _listed(extract_json(llm.complete(VERIFY_SYSTEM, payload), "results"), "results")
        verdict = {r["id"]: r for r in results if isinstance(r.get("id"), str)}
        still = []
        for n in accepted:
            r = verdict.get(n.id)
            if r is None or r.get("supported") is not True:
                # (a model that answers "reason": null for a note it turns down ended the whole title in an error,
                # after the request was paid for)
                reason = r.get("reason") if r else None
                n.rejected = "fact-check failed: " + (reason if isinstance(reason, str) and reason else "no verdict")
                rejected.append(n)
            else:
                still.append(n)
        accepted = still

    accepted = schedule(accepted, min_gap_ms, rejected, placed_ms)
    return accepted, rejected


def schedule(notes: list[Note], min_gap_ms: int, rejected: list[Note], placed_ms: list[int] | None = None) -> list[Note]:
    """Place notes at their cue, keep them apart (from each other and from notes already placed), and size their
    on-screen time."""
    notes = sorted(notes, key=lambda n: n.cue.start_ms)
    out: list[Note] = []
    for n in notes:
        n.start_ms = n.cue.start_ms
        n.duration_ms = reading_time(n.text)
        if any(abs(n.start_ms - t) < min_gap_ms for t in placed_ms or ()):
            n.rejected = "too close to a note already written"
            rejected.append(n)
            continue
        if out and n.start_ms - out[-1].start_ms < min_gap_ms:
            n.rejected = "too close to the previous note"
            rejected.append(n)
            continue
        out.append(n)
    return out


def reading_time(text: str) -> int:
    """About 15 characters a second, never under 6 s, never over 16 s."""
    return max(6000, min(16000, -(-len(text) * 1000 // 15)))


def copied_from(text: str, quote: str) -> bool:
    """True when a note is mostly the source's own sentence rather than a rewrite."""
    a, b = normalize(text), normalize(quote)
    if len(a) < 40:
        return False
    m = difflib.SequenceMatcher(None, a, b, autojunk=False)
    longest = m.find_longest_match(0, len(a), 0, len(b)).size
    return longest >= 0.6 * len(a)


def _listed(reply, name: str) -> list[dict]:
    """The entries a model's reply lists under `name`. A model sometimes answers `"notes": null`, or puts a stray
    word or number among the entries: that costs the stray entry, never the whole reply."""
    found = reply.get(name) if isinstance(reply, dict) else None
    return [entry for entry in found if isinstance(entry, dict)] if isinstance(found, list) else []


def _plain(v) -> str:
    """A model's words as one line of text. Half an emoji can't be saved: one in one note lost every note the answer
    held, after it was paid for."""
    return " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", str(v).encode("utf-8", "ignore").decode("utf-8")).split())


def _int(v) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError):
        return None
