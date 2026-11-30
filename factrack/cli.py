"""factrack command line.

    factrack generate --subs "Movie (1994).en.srt" --imdb tt0111161 --title "The Shawshank Redemption"
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from . import llm as llm_mod
from .generate import generate_notes
from .sources import fetch_wikipedia, load_file_source, number_sources
from .srt import format_time, read_srt
from .track import build_track, track_to_srt, write_track


def sidecar_path(subs: Path, lang: str) -> Path:
    """Movie (1994).en.srt -> Movie (1994).<lang>.srt (next to the video, so Plex finds it)."""
    stem = re.sub(r"(\.[a-z]{2,3})?(\.(forced|sdh|cc))?$", "", subs.stem, flags=re.I)
    return subs.with_name(f"{stem}.{lang}.srt")


def cmd_generate(a: argparse.Namespace) -> int:
    subs = Path(a.subs)
    cues = read_srt(subs)
    if not cues:
        print(f"No subtitle cues found in {subs}", file=sys.stderr)
        return 1
    title = a.title or re.sub(r"\..*$", "", subs.stem)
    print(f"{title}: {len(cues)} subtitle cues, runtime about {format_time(cues[-1].end_ms)[:8]}")

    sources = []
    if not a.no_wikipedia:
        wiki = fetch_wikipedia(a.imdb, title)
        if wiki:
            print(f"Source: {wiki.name} ({len(wiki.text):,} characters)")
            sources.append(wiki)
        else:
            print("Wikipedia: no article found")
    for f in a.source or []:
        s = load_file_source(f)
        print(f"Source: {s.name} ({len(s.text):,} characters)")
        sources.append(s)
    if not sources:
        print("No sources, so no notes. Add --source files or allow Wikipedia.", file=sys.stderr)
        return 1
    number_sources(sources)

    model = llm_mod.from_env(a.provider, a.model, a.base_url)
    accepted, rejected = generate_notes(
        model, title, cues, sources, max_notes=a.max_notes, verify=not a.no_verify,
        min_gap_ms=a.min_gap * 1000,
    )

    model_name = getattr(model, "model", "unknown")
    track = build_track(accepted, cues, a.imdb, a.tmdb, title, model_name, edition=a.edition)
    out_dir = Path(a.out) if a.out else subs.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    base = a.imdb or re.sub(r"[^\w]+", "_", title).strip("_").lower()
    track_path = out_dir / f"{base}.factrack.json"
    write_track(track, track_path)
    srt_path = sidecar_path(subs, a.lang) if not a.out else out_dir / sidecar_path(subs, a.lang).name
    track_to_srt(track, srt_path)

    report = out_dir / f"{base}.report.txt"
    lines = [f"Accepted {len(accepted)} notes, rejected {len(rejected)}.", "", "ACCEPTED"]
    lines += [f"  {format_time(n.start_ms)[:8]}  {n.text}\n      at: \"{n.cue.text}\"\n      evidence: {n.evidence}" for n in accepted]
    lines += ["", "REJECTED"]
    lines += [f"  - {n.text}\n      reason: {n.rejected}" for n in rejected]
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"\nAccepted {len(accepted)} notes, rejected {len(rejected)}.")
    print(f"Track:    {track_path}")
    print(f"Subtitle: {srt_path}")
    print(f"Report:   {report}")
    return 0


def cmd_render(a: argparse.Namespace) -> int:
    track = json.loads(Path(a.track).read_text(encoding="utf-8"))
    track_to_srt(track, a.out)
    print(f"Wrote {a.out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="factrack", description="Timed trivia tracks for movies and shows.")
    sub = p.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("generate", help="make a Factrack from a subtitle file")
    g.add_argument("--subs", required=True, help="the movie's own .srt (the timeline notes are pinned to)")
    g.add_argument("--imdb", help="IMDb ID, e.g. tt0111161 (finds the exact Wikipedia article)")
    g.add_argument("--tmdb", type=int, help="TMDb ID, stored in the track")
    g.add_argument("--title", help="title, if the filename isn't enough")
    g.add_argument("--edition", help="e.g. theatrical, extended")
    g.add_argument("--source", action="append", help="extra source text file (repeatable), e.g. a saved IMDb trivia page")
    g.add_argument("--no-wikipedia", action="store_true")
    g.add_argument("--max-notes", type=int, default=20)
    g.add_argument("--min-gap", type=int, default=60, help="minimum seconds between notes")
    g.add_argument("--no-verify", action="store_true", help="skip the second fact-check pass")
    g.add_argument("--lang", default="zxx", help="language code for the trivia subtitle file (default zxx)")
    g.add_argument("--out", help="output folder (default: next to the subtitle file)")
    g.add_argument("--provider", help="anthropic (default), openai, or ollama")
    g.add_argument("--model", help="model name")
    g.add_argument("--base-url", help="API base URL for openai-compatible providers")
    g.set_defaults(func=cmd_generate)

    r = sub.add_parser("render", help="turn a .factrack.json into an .srt")
    r.add_argument("track")
    r.add_argument("out")
    r.set_defaults(func=cmd_render)

    a = p.parse_args(argv)
    return a.func(a)


if __name__ == "__main__":
    raise SystemExit(main())
