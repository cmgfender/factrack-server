"""Settings and on-disk storage. Everything lives in one folder (/config in Docker)."""

from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

DEFAULT_COMMUNITY = "https://raw.githubusercontent.com/cmgfender/factrack/dist"  # built from main by CI


@dataclass
class Settings:
    setup_complete: bool = False
    client_id: str = ""
    plex_url: str = ""
    plex_token: str = ""
    plex_name: str = ""
    plex_verify_tls: bool = False  # Plex's local https certs often don't match the LAN IP
    libraries: list[str] = field(default_factory=list)  # section keys to process
    path_mappings: dict[str, str] = field(default_factory=dict)  # plex path -> local path
    media_roots: list[str] = field(default_factory=lambda: ["/media"])
    community_enabled: bool = True
    community_url: str = DEFAULT_COMMUNITY
    community_repo: str = "cmgfender/factrack"  # where "Share with the community" sends notes
    ai_provider: str = "none"  # none | anthropic | openai | ollama
    ai_model: str = ""
    ai_base_url: str = ""
    ai_api_key: str = ""
    notes_set: str = "official"  # official (the ranked master) | all (every community note)
    notes_level: str = "medium"  # light | medium | heavy
    notes_lang: str = "en"
    notes_source: str = "both"  # server (only this server's notes) | both (plus new community notes) | community
    max_notes: int = 40  # how many notes the AI may write per title; levels then pick from them
    min_gap_s: int = 30
    verify_notes: bool = True
    sub_lang: str = "zxx"  # trivia-only track
    sub_combined: bool = True  # also write a dialogue + trivia track
    sub_combined_lang: str = "mis"
    sub_prefix: str = "ⓘ "
    auto_new_media: bool = True
    nightly_scan: bool = True

    def public(self) -> dict:
        d = asdict(self)
        for secret in ("plex_token", "ai_api_key"):
            d[secret + "_set"] = bool(d.pop(secret))
        return d


class Store:
    def __init__(self, root: str | Path | None = None):
        self.root = Path(root or os.environ.get("FACTRACK_CONFIG", "./data"))
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "tracks").mkdir(exist_ok=True)
        self._lock = threading.RLock()
        self.settings = self._load_settings()
        self.state: dict[str, dict] = self._read_json(self.root / "state.json", {})

    # settings
    def _load_settings(self) -> Settings:
        raw = self._read_json(self.root / "settings.json", {})
        known = {k: v for k, v in raw.items() if k in Settings.__dataclass_fields__}
        return Settings(**known)

    def save_settings(self) -> None:
        with self._lock:
            self._write_json(self.root / "settings.json", asdict(self.settings))

    def update_settings(self, **changes) -> Settings:
        with self._lock:
            for k, v in changes.items():
                if k in Settings.__dataclass_fields__:
                    setattr(self.settings, k, v)
            self.save_settings()
            return self.settings

    # per-item status (keyed by Plex ratingKey)
    def set_state(self, rating_key: str, **fields) -> dict:
        with self._lock:
            st = self.state.setdefault(rating_key, {})
            st.update(fields)
            self._write_json(self.root / "state.json", self.state)
            return st

    def get_state(self, rating_key: str) -> dict:
        return self.state.get(rating_key, {})

    # tracks, stored in the same layout as the community repo
    def track_path(self, track_key: str) -> Path:
        return self.root / "tracks" / f"{track_key}.json"

    def load_track(self, track_key: str) -> dict | None:
        """The title's bundle (older single-file tracks are upgraded as they're read)."""
        from .track import as_bundle
        p = self.track_path(track_key)
        t = self._read_json(p, None) if p.exists() else None
        return as_bundle(t) if t else None

    def save_track(self, track_key: str, track: dict) -> Path:
        p = self.track_path(track_key)
        p.parent.mkdir(parents=True, exist_ok=True)
        self._write_json(p, track)
        return p

    def all_tracks(self) -> dict[str, Path]:
        base = self.root / "tracks"
        return {str(p.relative_to(base))[:-5]: p for p in base.rglob("*.json")}

    @staticmethod
    def _read_json(path: Path, default):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return default

    @staticmethod
    def _write_json(path: Path, data) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(path)
