"""Read and write Factrack files and render them as subtitles."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from .generate import Note
from .render import DEFAULT_PREFIX, to_srt
from .srt import Cue

FORMAT = "factrack/0.1"


def build_track(
    notes: list[Note],
    cues: list[Cue],
    imdb: str | None,
    tmdb: int | None,
    title: str,
    model: str,
    edition: str | None = None,
    episode: dict | None = None,
) -> dict:
    return {
        "format": FORMAT,
        "title": title,
        "ids": {k: v for k, v in {"imdb": imdb, "tmdb": tmdb}.items() if v},
        "episode": episode,
        "edition": edition,
        "reference_runtime_ms": cues[-1].end_ms if cues else None,
        "license": "CC-BY-SA-4.0",
        "generated": {
            "by": "factrack-server",
            "model": model,
            "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        "notes": [
            {
                "id": n.id,
                "start_ms": n.start_ms,
                "duration_ms": n.duration_ms,
                "anchor": {"text": n.cue.text, "cue_start_ms": n.cue.start_ms},
                "text": n.text,
                "category": n.category,
                "sources": [n.source.proof(n.evidence)],
                "origin": "ai",
                "reviewed": False,
            }
            for n in notes
        ],
    }


def write_track(track: dict, path: str | Path) -> None:
    Path(path).write_text(json.dumps(track, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def track_to_srt(track: dict, path: str | Path, prefix: str = DEFAULT_PREFIX, position_top: bool = False) -> None:
    Path(path).write_text(to_srt(track, prefix, position_top), encoding="utf-8", newline="\n")
