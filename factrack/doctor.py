"""Check setup: every thing a first run depends on, each with what's wrong and how to fix it.

Read-only apart from one empty test file next to a video, which is removed straight away. No AI calls (those
cost money); Settings has its own AI test.
"""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path

import httpx

from .addresses import shown, trouble
from .plex import map_path, media_app
from .service import PICTURES_INSIDE, friendly, listed_titles
from .writing import cannot_write, disk_trouble, mount_help, not_mounted

OK, WARN, FAIL = "ok", "warn", "fail"


def _check(name: str, status: str, detail: str, fix: str = "") -> dict:
    return {"name": name, "status": status, "detail": detail, "fix": fix}


def _sample(items: list, n: int) -> list:
    """Up to n items spread across the list, so one odd folder doesn't decide the answer."""
    if len(items) <= n:
        return list(items)
    step = len(items) / n
    return [items[int(i * step)] for i in range(n)]


def run(service, sample: int = 12) -> list[dict]:
    s = service.store.settings
    out: list[dict] = []

    # Settings folder
    try:
        probe = service.store.root / f".write-test-{uuid.uuid4().hex[:6]}"
        probe.write_text("x")
        probe.unlink()
        out.append(_check("Settings folder", OK, f"{service.store.root} is writable"))
    except OSError as e:
        out.append(_check("Settings folder", FAIL, f"Can't write to {service.store.root}: {e.strerror}",
                          "Map a writable folder to /config, e.g. -v /mnt/user/appdata/factrack:/config"))

    # Tools in the image
    missing = [t for t in ("ffmpeg", "ffprobe") if not shutil.which(t)]
    out.append(_check("ffmpeg", WARN if missing else OK,
                      f"Not installed: {', '.join(missing)}. Subtitles inside video files can't be read." if missing
                      else "Installed: subtitles inside video files can be read",
                      "Use the Docker image, which includes it" if missing else ""))

    # Where the media is: Plex, Jellyfin, Emby, plain folders
    sources = s.sources()
    if not sources:
        out.append(_check("Media", FAIL, "No media set up yet", "Run the setup wizard and say where your media is"))
        return out
    servers = [(src, service.plex() if src == "plex" else service.media_server(src))
               for src in sources if src != "files"]
    for src, srv in servers:
        name = media_app(src)
        url = getattr(s, f"{src}_url")
        try:
            ident = srv.identity()
            out.append(_check(name, OK, f"Connected to {ident.get('name') or url} ({name} {ident.get('version')})"))
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            out.append(_check(name, FAIL, f"{url} answered {code}",
                              f"Sign in to {name} again in Settings" if code in (401, 403) else f"Check the {name} address in Settings"))
            return out
        except httpx.HTTPError as e:
            out.append(_check(name, FAIL, f"Can't reach {url}: {trouble(e)}",
                              "Check the address. Inside Docker, use the server's LAN IP rather than localhost."))
            return out
    if "files" in sources:
        there = [f for f in s.media_folders if Path(f).is_dir()]
        out.append(_check("Media folders", OK if len(there) == len(s.media_folders) else FAIL,
                          f"Reading {', '.join(there)}" if there else "None of the media folders is there",
                          "" if len(there) == len(s.media_folders) else
                          "Mount the folder into the container (-v /mnt/user/media:/media) or pick it again in Settings"))
    bare = next((r for r in s.media_roots if not_mounted(r)), None)

    # Libraries
    chosen = (len(s.libraries) if "plex" in sources else 0) + sum(
        len(getattr(s, f"{k}_libraries")) for k in ("jellyfin", "emby") if k in sources)
    if servers and not chosen:
        out.append(_check("Libraries", FAIL, "No libraries chosen", "Pick at least one in Settings"))
        return out
    try:
        service.scan()
    except httpx.HTTPError as e:
        out.append(_check("Libraries", FAIL, f"Couldn't list titles: {trouble(e)}", "Try again in a minute"))
        return out
    items = list(service.items.values())
    no_id = sum(1 for it in items if not it.track_key)
    looking = service.looking_up()
    if items and no_id == len(items) and not looking:
        # Nothing can get facts. "41 not matched to a title yet" with a tick beside it didn't say so.
        app, many = items[0].app, len(items) > 1
        detail = (f"Factrack can't tell which title any of your {len(items)} videos is, so none of them can get facts"
                  if many else "Factrack can't tell which title your video is, so it can't get facts")
        fix = ("Put the title and year in each file or folder name, like Heat (1995), or use Fix match in the Library"
               if items[0].source == "files" else
               f"{app} has no IMDb or TMDB ID for {'them' if many else 'it'}. In {app}, turn on a metadata downloader "
               "such as TheMovieDb for the library and refresh its metadata")
        out.append(_check("Libraries", FAIL, detail, fix))
    else:
        out.append(_check("Libraries", OK if items else FAIL if bare and "files" in sources else WARN,
                          f"{len(items)} title{'' if len(items) == 1 else 's'}"
                          + (f" in {chosen} librar{'y' if chosen == 1 else 'ies'}" if chosen else "")
                          + (f"; {looking} still being looked up by name" if looking else
                             f"; {no_id} not matched to a title yet, which will be skipped" if no_id else ""),
                          "" if items else mount_help(bare) if bare and "files" in sources
                          else "Check the chosen libraries have titles"))
    if not items:
        return out

    # Video files visible to this container
    picked = _sample(items, sample)
    seen, unseen, discs = [], [], []
    for it in picked:
        (seen if service.local_video(it) else discs if service.disc_folder(it) else unseen).append(it)
    disc_note = (f". {len(discs)} {'is a DVD or Blu-ray folder' if len(discs) == 1 else 'are DVD or Blu-ray folders'}"
                 f" (e.g. {discs[0].label}), which can't take subtitle files") if discs else ""
    if not seen and not unseen:
        out.append(_check("Video files", WARN, f"All {len(picked)} sampled titles are DVD or Blu-ray folders "
                          "(VIDEO_TS or BDMV), which can't take subtitle files",
                          "Players show facts with single video files, such as MKV or MP4"))
        return out
    if not seen:
        it = unseen[0]
        plex_file = it.files[0] if it.files else "(no file)"
        mapped = map_path(plex_file, s.path_mappings) if it.files else None
        out.append(_check("Video files", FAIL,
                          f"None of {len(picked)} sampled titles can be found. {it.app.capitalize()} has \"{plex_file}\", "
                          f"which here would be \"{mapped}\", and that doesn't exist.",
                          mount_help(bare) if bare else
                          f"Give the container the same media folder {it.app} uses (-v /mnt/user/media:/media), then "
                          "set the folder mapping in Settings"))
        return out
    out.append(_check("Video files", OK if not unseen else WARN,
                      f"Found {len(seen)} of {len(picked)} sampled titles"
                      + (f". Missing, e.g. {unseen[0].label}: \"{unseen[0].files[0] if unseen[0].files else ''}\""
                         if unseen else "") + disc_note,
                      "Add a folder mapping in Settings for the missing folder" if unseen else ""))

    # Writing next to videos
    folder = service.local_video(seen[0]).parent
    closed = cannot_write(folder, sure=True)
    out.append(_check("Writing subtitles", FAIL, f"Can't write in {folder}: {closed.strerror}", disk_trouble(closed)
                      or "Mount the media folder read-write (no :ro on the -v line), and check its owner") if closed
               else _check("Writing subtitles", OK, f"Can write next to videos (tested in {folder})"))

    # Dialogue subtitles: the timeline notes are pinned to
    have, where = [], {}
    for it in seen[:6]:
        kind = service.subtitle_source(it)
        if kind:
            have.append(it)
            where[kind] = where.get(kind, 0) + 1
        else:
            where.setdefault("_missing", []).append(it.label)
    n = len(seen[:6])
    detail = f"{len(have)} of {n} sampled titles have English subtitles to time facts with"
    kinds = {k: v for k, v in where.items() if k != "_missing"}
    if kinds:
        detail += " (" + ", ".join(f"{v} {k}" for k, v in kinds.items()) + ")"
    missing_titles = where.get("_missing", [])
    out.append(_check("Dialogue subtitles", OK if len(have) == n else WARN if have else FAIL,
                      detail + (f". None for: {', '.join(missing_titles[:3])}" if missing_titles else "")
                      + (". Pictures (Blu-ray, DVD) can time community facts, but not every title's"
                         if PICTURES_INSIDE in kinds else ""),
                      "" if not missing_titles else (
                          "In Plex, open the title, pick Subtitles > Search and choose an English one, or put an .srt "
                          "next to the video." if "plex" in s.sources() else
                          "Put an English .srt next to the video with the same name (Movie.en.srt), or have Jellyfin "
                          "or Emby download one with its OpenSubtitles plugin.")))

    # Note repositories
    sources = service.community_sources()
    if not sources:
        out.append(_check("Community facts", WARN, "Switched off: only this server's own facts will be used"))
    if sources and not service.github_token_works():
        out.append(_check("GitHub token", WARN, "GitHub no longer accepts it (it may have run out), so it isn't used",
                          "Make a new one on GitHub and save it in Settings, or remove it there: only private fact "
                          "collections need one"))
    for name, base in sources:  # an owner/name path means nothing to most people
        url = base.rstrip("/") + "/index.json"
        try:
            with httpx.Client(transport=service.http_transport, timeout=20, follow_redirects=True) as c:
                r = c.get(url, headers=service.repo_headers(url))
            if r.status_code == 404:
                out.append(_check(f"Facts from {friendly(name)}", WARN, upper(service.nothing_there(base)),
                                  "If the repository is private, add a GitHub token in Settings" if
                                  not s.github_token and "github" in url else ""))
                continue
            r.raise_for_status()
            titles = listed_titles(r)
            ours = {it.track_key for it in items if it.track_key}
            overlap = sum(1 for t in titles if t["path"] in ours)
            out.append(_check(f"Facts from {friendly(name)}", OK, f"{len(titles)} title{'' if len(titles) == 1 else 's'}"
                              + (f", {overlap} of them in your libraries" if titles else "")))
        except (httpx.HTTPError, ValueError) as e:
            out.append(_check(f"Facts from {friendly(name)}", WARN, f"Couldn't read {shown(url)}: {trouble(e)}",
                              "Check the address in Settings, or this server's internet access"))

    # AI
    if s.ai_provider == "none":
        # Community facts only is the choice setup recommends, so it isn't something to look at.
        out.append(_check("AI", OK, "Not used. Facts come from the community; titles it doesn't cover stay empty"))
    else:
        from .llm import ai_mismatch
        has_key = bool(s.ai_api_key) or s.ai_provider == "ollama"
        mismatch = ai_mismatch(s)
        out.append(_check("AI", OK if has_key and s.ai_model and not mismatch else FAIL,
                          f"{s.ai_provider}, model {s.ai_model or '(none)'}" + ("" if has_key else ", no API key"),
                          mismatch or ("" if has_key and s.ai_model else "Add the key and model in Settings, then press Test")))
    return out


def upper(text: str) -> str:
    return text[:1].upper() + text[1:]


def summary(checks: list[dict]) -> str:
    fails = [c for c in checks if c["status"] == FAIL]
    warns = [c for c in checks if c["status"] == WARN]
    if fails:
        return f"{len(fails)} problem{'' if len(fails) == 1 else 's'} to fix first"
    if warns:
        return f"Ready, with {len(warns)} thing{'' if len(warns) == 1 else 's'} to look at"
    return "Everything looks right"
