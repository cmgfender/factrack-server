"""factrack command line.

    factrack generate --subs "Movie (1994).en.srt" --imdb tt0111161 --title "The Shawshank Redemption"
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import httpx

from . import llm as llm_mod
from .generate import generate_notes
from .media import NoSubtitles, find_subtitles
from .sync import sync_track
from .validate import validate_file
from .sources import fetch_wikipedia, load_file_source, number_sources
from .srt import format_time, read_srt
from .compile import LEVELS, SETS, compile_track, load_bundle
from .track import as_bundle, build_track, track_to_srt, write_track


class Problem(Exception):
    """Something about the files given that the person can put right: said in one line."""


def sidecar_path(subs: Path, lang: str) -> Path:
    """Movie (1994).en.srt -> Movie (1994).<lang>.srt (next to the video, so Plex finds it)."""
    stem = re.sub(r"(\.[a-z]{2,3})?(\.(forced|sdh|cc))?$", "", subs.stem, flags=re.I)
    return subs.with_name(f"{stem}.{lang}.srt")


def _keep_theirs(out: Path, read: Path) -> None:
    """The file to write is never the dialogue that was read, nor another subtitle file someone put there: with
    --lang en the facts replaced the film's own English subtitles."""
    if not out.exists():
        return
    if out.samefile(read):
        raise Problem(f"That would write over {out.name}, the subtitles the times come from. Use another --lang, "
                      "or --out with another folder.")
    if out.suffix.lower() == ".srt" and not any(c.text.startswith("ⓘ") for c in read_srt(out)):
        raise Problem(f"{out} is there already, and it isn't one of Factrack's. Move it first, use another --lang, or "
                      "--out with another folder.")


def _count(n: int, thing: str) -> str:
    return f"{n} {thing}{'' if n == 1 else 's'}"


def cmd_generate(a: argparse.Namespace) -> int:
    if not a.subs and not a.video:
        print("Give --video (a movie file) or --subs (its .srt).", file=sys.stderr)
        return 2
    if a.video:
        video = Path(a.video)
        try:
            found, where = find_subtitles(video)
        except NoSubtitles as e:
            print(e, file=sys.stderr)
            return 1
        print(f"Dialogue from {where}")
        subs = video  # sidecar path is derived from the video name
    else:
        subs = found = Path(a.subs)
    cues = read_srt(found)
    if not cues:
        print(f"No subtitle cues found in {subs}", file=sys.stderr)
        return 1
    out_dir = Path(a.out) if a.out else subs.parent
    if a.video and not a.out:
        srt_path = subs.with_name(f"{subs.stem}.{a.lang}.srt")
    else:
        srt_path = sidecar_path(subs, a.lang) if not a.out else out_dir / sidecar_path(subs, a.lang).name
    _keep_theirs(srt_path, found)  # before the AI is paid for
    title = a.title or re.sub(r"\s*\(\d{4}\).*$|\..*$", "", subs.stem)
    print(f"{title}: {len(cues)} subtitle cues, runtime about {format_time(cues[-1].end_ms)[:8]}")

    sources = []
    if not a.no_wikipedia:
        try:
            wiki = fetch_wikipedia(a.imdb, title)
        except httpx.HTTPError as e:
            if not a.source:
                raise Problem("Wikipedia couldn't be read just now. Try again in a minute, or give it a text with "
                              "--source.") from e
            wiki = None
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
    try:
        accepted, rejected = generate_notes(
            model, title, cues, sources, max_notes=a.max_notes, verify=not a.no_verify,
            min_gap_ms=a.min_gap * 1000,
        )
    except Exception as e:  # noqa: BLE001 - each provider raises its own kinds
        if "could not resolve authentication" in str(e).lower():
            raise Problem("No API key was given. Set ANTHROPIC_API_KEY first, or pick another AI with --provider.") from e
        raise Problem(llm_mod.explain(e)) from e

    out_dir.mkdir(parents=True, exist_ok=True)
    base = a.imdb or re.sub(r"[^\w]+", "_", title).strip("_").lower()
    report = out_dir / f"{base}.report.txt"
    said = f"Accepted {_count(len(accepted), 'note')}, rejected {len(rejected)}."
    lines = [said, "", "ACCEPTED"]
    lines += [f"  {format_time(n.start_ms)[:8]}  {n.text}\n      at: \"{n.cue.text}\"\n      evidence: {n.evidence}" for n in accepted]
    lines += ["", "REJECTED"]
    lines += [f"  - {n.text}\n      reason: {n.rejected}" for n in rejected]
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"\n{said}")
    if not accepted:  # an empty subtitle file would be a track in the player that never shows anything
        print("So no track was written. " + ("The report says why each one was dropped." if rejected else
                                             "The AI found nothing to write in these sources."))
        print(f"Report:   {report}")
        return 1
    model_name = getattr(model, "model", "unknown")
    track = build_track(accepted, cues, a.imdb, a.tmdb, title, model_name, edition=a.edition)
    track_path = out_dir / f"{base}.factrack.json"
    write_track(track, track_path)
    track_to_srt(compile_track(track, "official", a.level, track["notes"][0]["lang"]), srt_path)
    print(f"Track:    {track_path}")
    print(f"Subtitle: {srt_path}")
    print(f"Report:   {report}")
    return 0


def _load_playable(a: argparse.Namespace) -> dict:
    """A title folder, a bundle or an old track -> the playable track for --set/--level/--lang."""
    src = Path(a.track)
    obj = load_bundle(src) if src.is_dir() else json.loads(src.read_text(encoding="utf-8"))
    if not isinstance(obj, dict) or not isinstance(obj.get("notes"), list):
        raise Problem(f"{src} isn't a Factrack track, bundle or title folder")
    if obj.get("format") != "factrack/0.2":
        obj = compile_track(as_bundle(obj), a.set, a.level, a.lang)
    if not obj.get("notes"):
        raise Problem(f"{src} has no {a.level} notes in {a.lang!r} to write")
    return obj


def _check_out(out: str) -> None:
    """The .srt to write must be a file in a folder that is there (said before the work, by its own name)."""
    path = Path(out)
    if path.is_dir():
        raise Problem(f"{out} is a folder. Give the .srt file to write, such as {path / 'facts.zxx.srt'}")
    if not path.absolute().parent.is_dir():
        raise Problem(f"The folder {path.absolute().parent} doesn't exist")


def cmd_sync(a: argparse.Namespace) -> int:
    _check_out(a.out)
    track = _load_playable(a)
    if a.video:
        subs, where = find_subtitles(Path(a.video))
        print(f"Dialogue from {where}")
    else:
        subs = Path(a.subs)
    cues = read_srt(subs)
    if not cues:
        raise Problem(f"No subtitle cues found in {subs}")
    if Path(a.out).exists() and Path(a.out).samefile(subs):
        raise Problem(f"That would write over {a.out}, the subtitles the times come from. Give another name.")
    synced, stats = sync_track(track, cues)
    speed = "" if stats["speed"] == 1 else f", playback speed {stats['speed']}"
    print(f"Matched {stats['anchored']} of {stats['notes']} notes by their dialogue line{speed}.")
    track_to_srt(synced, a.out)
    print(f"Wrote {a.out}")
    return 0


def cmd_validate(a: argparse.Namespace) -> int:
    bad = 0
    for f in a.files:
        problems = validate_file(f)
        if problems:
            bad += 1
            print(f"✗ {f}")
            for p in problems:
                print(f"    {p}")
        else:
            print(f"✓ {f}")
    return 1 if bad else 0


def cmd_serve(a: argparse.Namespace) -> int:
    import os
    os.environ.setdefault("FACTRACK_CONFIG", a.config)
    os.environ["FACTRACK_PORT"] = str(a.port)
    from .web.app import main as serve
    serve()
    return 0


def cmd_render(a: argparse.Namespace) -> int:
    _check_out(a.out)
    track = _load_playable(a)
    track_to_srt(track, a.out)
    print(f"Wrote {a.out}")
    return 0


def _pick_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--set", default="official", choices=list(SETS), help="official master or every note")
    p.add_argument("--level", default="medium", choices=list(LEVELS))
    p.add_argument("--lang", default="en", help="language of the notes (default en)")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="factrack", description="Timed trivia tracks for movies and shows.")
    sub = p.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("generate", help="make a Factrack from a subtitle file")
    g.add_argument("--subs", help="the movie's own .srt (the timeline notes are pinned to)")
    g.add_argument("--video", help="the movie file; uses its sidecar .srt or extracts its text subtitle track")
    g.add_argument("--imdb", help="IMDb ID, e.g. tt0111161 (finds the exact Wikipedia article)")
    g.add_argument("--tmdb", type=int, help="TMDb ID, stored in the track")
    g.add_argument("--title", help="title, if the filename isn't enough")
    g.add_argument("--edition", help="e.g. theatrical, extended")
    g.add_argument("--source", action="append", help="extra source text file (repeatable), e.g. a saved interview or article (not a trivia site)")
    g.add_argument("--no-wikipedia", action="store_true")
    g.add_argument("--max-notes", type=int, default=40, help="most notes to write; levels pick from them")
    g.add_argument("--min-gap", type=int, default=30, help="minimum seconds between notes")
    g.add_argument("--level", default="medium", choices=list(LEVELS), help="how many notes the .srt shows")
    g.add_argument("--no-verify", action="store_true", help="skip the second fact-check pass")
    g.add_argument("--lang", default="zxx", help="language code for the trivia subtitle file (default zxx)")
    g.add_argument("--out", help="output folder (default: next to the subtitle file)")
    g.add_argument("--provider", help="anthropic (default), gemini, openai or ollama")
    g.add_argument("--model", help="model name")
    g.add_argument("--base-url", help="API base URL for openai-compatible providers")
    g.set_defaults(func=cmd_generate)

    sy = sub.add_parser("sync", help="line a shared track up with your copy and write an .srt")
    sy.add_argument("track", help="a title folder, bundle or track file")
    _pick_args(sy)
    sy.add_argument("out")
    src = sy.add_mutually_exclusive_group(required=True)
    src.add_argument("--subs")
    src.add_argument("--video")
    sy.set_defaults(func=cmd_sync)

    v = sub.add_parser("validate", help="check .factrack.json / track files")
    v.add_argument("files", nargs="+")
    v.set_defaults(func=cmd_validate)

    sv = sub.add_parser("serve", help="run the web app")
    sv.add_argument("--port", type=int, default=8642)
    sv.add_argument("--config", default="./data", help="folder for settings and tracks")
    sv.set_defaults(func=cmd_serve)

    r = sub.add_parser("render", help="turn a .factrack.json into an .srt")
    r.add_argument("track", help="a title folder, bundle or track file")
    r.add_argument("out")
    _pick_args(r)
    r.set_defaults(func=cmd_render)

    a = p.parse_args(argv)
    try:
        return a.func(a)
    except NoSubtitles as e:
        problem = str(e)
    except json.JSONDecodeError as e:
        problem = f"Not valid JSON: {e}"
    except RecursionError:
        problem = "That file's JSON is nested too deep"
    except UnicodeDecodeError:
        problem = "That file isn't text in UTF-8."
    except OSError as e:  # no such file, a folder where a file goes, no permission, a full disk
        problem = f"{e.strerror or e}: {e.filename}" if e.filename else str(e)
    except Problem as e:
        problem = str(e)
    # One plain line, as for a bad option: a Python traceback read as the program having broken.
    print(f"factrack {a.cmd}: {problem}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
