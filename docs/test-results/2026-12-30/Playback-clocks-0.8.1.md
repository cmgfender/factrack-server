# Server playback clocks for 0.8.1

Base `948c6e6a` (0.8.0). Simulated players, a controlled clock and a local HTTP receiver exercised the server polling and delivery code.

| Problem | Reproduction and fix |
| --- | --- |
| A viewer could scrub while paused without the receiver hearing the new position. | Seek two seconds while paused in Jellyfin or buffering in Plex. The old logic added two seconds of polling tolerance to every session. Keep that allowance only while playing and use the existing 1.5-second seek threshold for a held clock. |
| A schedule could drift for minutes even with regular reports. | Advance 1.5 seconds every two seconds. Comparing only with the previous sample misses every half-second slip. Also compare with the clock at the last version change. After four seconds of accumulated error the receiver got a corrected schedule without expired facts. |
| Split episodes could lose their show, season and episode in Now Playing. | Follow a second part reported as Video on Jellyfin or Emby. Use the matched library episode when the session lacks episode metadata. The test keeps season zero, the correct edition and the elapsed time of the first part. |

## Verification

- Six of eight new tests failed on 0.8.0. All eight and three existing recovery checks passed after the changes. The receiver saw the corrected paused position once and got a fresh schedule when playback resumed.
- Ran 31 existing playback cases locally with an isolated harness, including handoff, slow responses, stop, stale playback, retries and speed changes. The HTTP application suite runs in CI.
- Drove 20 simultaneous Emby sessions at each of six speeds from 0.5× to 3×. Across 120,000 synthetic reports with up to 400 ms of jitter there were no extra version changes. All six injected eight-second seeks were detected.
- Run `python -m pytest -q tests/test_follow_clocks.py tests/test_now_playing.py tests/test_server_recovery.py` for the normal test suite covering these changes.

This branch includes the same lookup-test flush boundary as #154 so it can be tested on the 0.8.0 base. No live server, phone, TV, or push service was used.
