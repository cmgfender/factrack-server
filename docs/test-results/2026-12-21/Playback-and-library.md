# Library startup and playback timing

- With the first library scan held open, the browser used to wait for it before receiving the page. The page now loads independently and round trips only the list fields. The ordinary item response remains available to existing clients.
- Three isolated names in unrelated scenes hid nine of twelve test notes and shifted the others by 97 to 272 seconds. All twelve now follow the verified subtitle times. A separate test keeps three consistent short lines on a genuinely shorter cut.
- A frozen playback position could leave already scheduled facts active until the next five-minute refresh. The first stale report now clears upcoming notes, and a new position restarts them. Paused sessions do not trigger that transition.
- With four deliveries held open, a fifth could still send a playing update after a stop. It now checks for newer playback information before sending.
- At double speed the browser displayed a minute until a fact thirty seconds away. It now shows the actual wait while playing and the movie timestamp while paused. A temporary failure loading notes retries without waiting for the regular refresh.


## Additional checks

- WebKit retained an automatically expanded show when clearing search. That left 235 visible rows in a 200-row page. The Library now remembers manual expansion separately from filter results and ignores delayed events from replaced rows.
- With a mix of names, translated lines and unchanged dialogue, 756 of 1,080 generated cases still had incorrect times or missing facts after the first fix. The server now checks for agreement with the longer lines and requires timing evidence for uncertain scenes. All 1,080 passed on retest. The regression tests include a delayed fact, a merge and a second playback fit.


## Follow-up tests

- Simulated eight and 32 seconds of subtitle processing. Both notifications had the position from before processing. The sender now reads the in-memory clock just before delivery, drops expired facts and includes facts newly in range. It checks the current receiver and profile too. Tests for removal and profile changes during processing failed before this change and passed afterward.
- A truncated response could strand Library on its loading message. It now uses the same retry path as a dropped connection. Now Playing can start even when the browser blocks saved preferences.
- The browser test server could write to a deleted temporary log directory even after a passing check. Restored the main log destination after each temporary server exits.


## Playback speed and connection status

- At 2.5× and 3× a fact just beyond the ten-minute window expired before the five-minute update. The next schedule now follows the fastest playing screen selected by that receiver. At 0.5×, 1×, 1.5×, 2×, 2.5× and 3× the next fact arrived on refresh at 300, 300, 200, 150, 120 and 100 seconds respectively.
- During an outage the browser said “In sync” with a recent cached session and “Nothing is playing” without one. Both now show “Reconnecting…” until the player answers or the clock goes stale. The check also verifies normal playback and a confirmed stop.
