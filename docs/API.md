# Build a Factrack client

[Factrack Server](../README.md) / API · [Open standard](https://github.com/cmgfender/factrack/blob/main/SPEC.md) · [Client libraries](https://github.com/cmgfender/factrack#show-factrack-in-your-app)

The UI calls them facts. The API calls them **notes**. Start with the server’s own **`/api/docs`** for examples using your titles or **`/openapi.json`** for field types. Use the address your client can reach, including any configured base path. Keep the server on a trusted network.

## Read the facts for a playing movie

1. Pick a movie that is already **Ready**. Identify the playing item in your player. Use the media server’s item ID here, not a community movie ID.
2. Discover capabilities, the connected library type and its health. Substitute your host.

```bash
base='http://tower:8642'
curl -fsS "$base/.well-known/factrack"
curl -fsS "$base/api/v1/media"
curl -fsS "$base/api/v1/status"
```

3. Use a library ID from the response and the player’s item ID. This example uses a sample Plex `ratingKey`. For Jellyfin choose `jellyfin` and use the compact item ID returned by Jellyfin. For Emby choose `emby` and its item ID. For folders, use `files` and the file ID from the server.

```bash
library='plex'
item='12345'
curl -fsS "$base/api/v1/media/$library/$item/notes?lang=en&spoilers=false"
```

4. Read `notes` in the response. Display a fact while `start_ms <= position_ms < start_ms + duration_ms`. Re-evaluate after a seek or pause. Check `fitted_to_file` and `sync` before claiming the timing matches this edition. A successful response can have no selected facts. A 404 can mean an unknown item, missing library, unavailable version or absent track. Read the response detail before retrying.

### Multiple versions

For Plex, both `/api/v1/plex/{ratingKey}/notes` and `/api/v1/media/plex/{item}/notes` accept `version=N`. Use the zero-based index in the scanned Plex Media array. A split film occupies one position. Optimized and unavailable copies retain their positions and can return 404. When omitted, the first available file supplies the timing. Refresh the library after changing copies.

For Jellyfin and Emby, follow the session’s `notes_url`. When the server can identify a cut, `version=N` is its zero-based position in the scanned `MediaSources` list. Extra parts of a split film stay together. An explicitly requested copy that is unavailable returns 404. Refresh the library after changing copies. A request without a version keeps the first available file as its default.

For folder media, keep the same version across the video, dialogue subtitles and notes requests. Follow the returned URLs and preserve their query strings.

## Look up a community or saved track

Use `GET /api/v1/tracks` to discover available titles, supported sets, levels, sources, categories and defaults. A movie track can use `movies/tt0111161` or the bare IMDb ID. Episode track keys include the series and episode, for example `tv/tt1234567/s01e02`. Read the `id` field of a track in your own response.

```bash
track='movies/tt0111161'
curl -fsS "$base/api/v1/tracks/$track/notes?from_ms=0&to_ms=600000"
curl -fsS "$base/api/v1/tracks/$track.vtt?level=medium&lang=en"
```

| Request under `/api/v1` | What to use it for |
| --- | --- |
| `GET /tracks/{id}` | Play the selected track as JSON. |
| `GET /tracks/{id}/notes` | Read notes overlapping a time window in milliseconds. |
| `GET /tracks/{id}.srt` or `.vtt` | Render a subtitle file. `top=true` requests top positioning. |
| `GET /tracks/{id}/bundle` | Read the full master, translations and notes for client-side selection. Accepts `source`. |
| `GET /tracks/{id}/quality` | Read community quality tiers, including Bronze, Silver, Gold and Platinum, and what the next tier needs. Local notes do not receive a community tier. |
| `GET /highlights` | Read spoiler-free highlights and kinds of facts for discovery. |
| `GET /match?name=…` | Identify a video by filename or path. You can also supply the 16-digit hexadecimal OpenSubtitles `hash` and file `size`. Check `same_copy`. |
| `GET /media/files` | List folder media on the LAN. Optional `q`, `limit` and `offset`. Default limit 200, maximum 5,000. Continue with `next_offset` until null. |
| `GET /media/files/{id}/stream` | Play a local file using the returned stream URL. |
| `GET /media/files/{id}/subtitles` | Discover dialogue SRT, ASS, SSA or VTT files, language, forced and SDH flags, and URLs. Generated trivia is omitted. |

Folder listing, video and subtitle access are restricted to the local network. The web UI password is separate from API authorization. If the response includes an `ETag`, send it back as `If-None-Match`. Reuse the cached response on a 304.

### Choose notes and fit an edition

For playable tracks, timed notes, subtitle renders and fitting, use the parameters supported by the route. Omitting a selection uses the server’s settings.

- `level=light|medium|heavy` and `set=official|all` choose density and ranking. Maximalist maps to `set=all&level=heavy`. `default.amount` also records the server choice.
- `lang=en`, `categories=trivia,details` and `spoilers=false` select language, categories and spoiler policy.
- `source=community|server|both` selects community, local, or merged notes. A library browsing filter does not set this value.

For an app without subtitles, pass `edition=Theatrical%20Cut` and `duration_ms` to the playable track, track notes, SRT or WebVTT endpoint. For a copy with dialogue, submit that copy’s UTF-8 SubRip or WebVTT text to the server you trust. The fit route accepts up to 5 MB and returns `track` and `stats`.

```bash
curl -fsS -H 'Content-Type: text/plain' --data-binary '@Movie.en.srt' \
  "$base/api/v1/tracks/$track/fit?lang=en"
```

## Follow a screen

1. Check `now_playing` at `/.well-known/factrack`. Plex, Jellyfin and Emby can report playback. Plain folders cannot.
2. Send `POST /api/v1/pair` with a JSON body such as `{"name":"Kitchen tablet"}`. Display the returned code. The owner approves it in **Settings → Phones and tablets**.
3. Poll `GET /api/v1/pair/{request_id}` using the value of `request` for `{request_id}`. Store the one-time token securely when approved. The QR invitation flow instead uses `POST /api/v1/pair/invite` with the invite and device name.
4. Send `Authorization: Bearer <token>` to `GET /api/v1/now-playing` or `GET /api/v1/now-playing/events` for server-sent events. Follow the session’s `notes_url`, `state` and `position_ms`. Use the returned URL for the active cut when `media_version` is available.
5. During the initial scan, `reading: true` with no sessions means retry later. Distinguish a temporary loss of player updates from a deliberate stop.

For an approved HTTPS receiver, `POST /api/v1/now-playing/hooks` with a `url` forwards playback and upcoming facts to that destination. This discloses viewing information. Remove the subscription with `DELETE /api/v1/now-playing/hooks/{hook_id}`. [Library arrival webhooks](ADMIN.md#new-titles-and-webhooks) serve a different purpose.

## Request optional generation

Only offer this after checking `generate` in discovery and obtaining the viewer’s intent. Generation uses the server owner’s provider and limits. Read-only clients can skip this section.

- Use `GET /api/v1/media/{library}/{item}/generate` to check `can_start`, `reason`, `state`, `message` and `progress`.
- A `POST` to the same route queues work. `from_ms` prioritizes the part about to play. `fill=true` requests gaps with existing facts preserved. `more=true` looks for additional facts throughout the title. Choose one mode per request.
- Poll the GET route every few seconds and refresh the item’s `/notes` as drafts arrive. Treat `reviewed: false` as unreviewed. Avoid automatically repeating a POST after a connection error.
- The Plex form `/api/v1/plex/{ratingKey}/generate` and the track-specific `GET` and `POST /api/v1/tracks/{id}/more` are also available.

Apps can also read community tracks directly with the [client libraries](https://github.com/cmgfender/factrack#show-factrack-in-your-app) or use the [open Swift player](https://github.com/cmgfender/factrack-player).
