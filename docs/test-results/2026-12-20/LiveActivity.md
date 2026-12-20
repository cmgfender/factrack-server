# Paired phone Live Activity • December 20, 2026

Review branch `review/live-activity-clock`, based on `5c25ee1`. No release, server restart, production hook or database change.

## Problems and changes

- The existing now-playing webhook includes titles, player information and upcoming notes. A separate ephemeral clock sends only `positionMs`, `rate` and `playing`, or `stopped`. The phone chooses its own facts. The existing webhook protocol stays intact.
- A sleeping phone stops actively polling. Keep the watcher's existing poll active only while a subscription exists. Deliver via a separate bounded worker pool so outbound calls do not block polling. Coalesce steady movement, renew every five minutes and retry temporary failures using current state.
- A disconnected player could advance the timeline indefinitely. Pause on a missing stream, allow eight seconds for a restart on the same player and title, then end. Freeze a playing report older than 30 seconds at the same cutoff as the iPhone. Buffering also pauses the clock.
- A paired phone must never follow a different profile after revocation. Validate the initial session, library and item against the phone's filtered answer. Recheck access on every tick. A stale delete can only remove the matching device and channel.
- Reuse of the normal answer would run track and subtitle lookups each poll. The clock uses a small filtered projection instead.

## API and deployment

The paired iPhone opts in using its usual bearer credential. `POST /api/v1/now-playing/live` takes `session`, `item`, `library`, `host`, `channel` (32 lowercase hex characters) and `clockKey` (64 lowercase hex characters). One in-memory subscription per device expires after eight hours. `DELETE /api/v1/now-playing/live/{channel}` is idempotent. Both return `{"ok":true}` on success.

Outbound posts use HTTPS on port 443 to a validated two-label host under workers.dev, at `/v1/{channel}/clock`. No redirects. Only the channel key accompanies a timing update. The server receives no Apple push token, signing key or relay invitation. It does not need inbound internet access. On restart the server forgets the subscription. The relay expires an unrenewed paired clock after 370 seconds. Reopen the phone app and restart following if needed.

## Offline checks

Python 3.13, pinned server dependencies, simulated Plex, intercepted relay requests. No traffic to a real media server.

| Check | Result |
| --- | --- |
| `python -m pytest -q tests/test_now_playing.py tests/test_live_clock.py` | 38 passed |
| `python -m pytest -q` on this branch | 358 passed, 1 skipped, 1 failed |
| Unchanged base, isolated failing test | Same failure at test_media_sources.py line 976 |
| Disposable combination with `review/accented-subtitles` at `af9d2f5` | 381 passed, 3 skipped, 0 failures |

The Mac resolves composed and decomposed spellings of Amélie to the same file. The baseline test compares path strings. Confirmed that both paths exist and `samefile` succeeds. The separate subtitle branch covers this behavior. The combined run skipped two cases requiring distinct Unicode spellings on disk and one requiring a filename the filesystem rejects. No subtitle changes were included here.

Still to verify on hardware with a sandbox relay and signed phone build are delivery timing, long playback, media-server disconnect, session revocation and resumption after the phone locks.

## Apple TV pause regression • iPhone beta 29

A paired phone previously submitted its schedule before finding out whether the server could track a sleeping phone. A paired, read-only GET on `/api/v1/now-playing/live` now returns `{"liveClock":true}` when the server supports the clock and its playback watcher is available. An older installation returned 404 during a read-only check. This branch was not installed on that server.

The phone can now check support before sending a timeline. A positive response alone does not establish a live session. The phone still has to register the selected stream. Authorization and the existing profile filter apply. No hook or session is created by the capability check.

- 39 passed across `tests/test_live_clock.py` and `tests/test_now_playing.py`. Two loopback tests initially hit a shell permission error. Reran with local socket access and verified the full set.
- Passed synthetic Factrack Apple TV reports through the Plex parser, watcher and scoped phone clock. Paused at 9 seconds, resumed a minute later, paused during the fact at 13 seconds and resumed after 20 seconds. The five outbound timing reports contained no movie, account or player metadata.
- Fed those five reports to the relay tests with Apple traffic intercepted. The first fact appeared at 70 seconds of wall time, cleared on pause, resumed at the held position and cleared at 100 seconds. The second appeared at 110 seconds and the activity ended at 120 seconds. Network latency and physical iPhone delivery still need device checks.
