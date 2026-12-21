# Live playback and browser clock checks

## Old sessions returning after a stop

A late playback report could undo a stop, restore a previous title or move playback back before a seek. A delayed timeout could also replace a healthy response with an error. Requests can overlap because a browser, paired devices and background updates read the same session.

The server now numbers requests at the start and discards a reply or error older than the last one applied. The lock is released before waiting on the media server. Tests completed 100 overlapping reads with stops, seeks, title changes, pauses and buffering, including delayed timeouts on the same clock tick.

## The clock continuing when a player went quiet

After two minutes of identical reports, a browser following a title at 1:40 had advanced to 3:40. The page counted each successful server poll as a new player report. It now uses the reported age, freezes at 2:10 in that example, hides the current and next cards while disconnected, and jumps to the reported position on recovery. The server API still includes the actual age and projected position.

## Slow playback moving backward

At quarter speed a small correction moved the display from 50.250 to 49.500 seconds. The browser now lengthens the adjustment to keep the clock from going backward. Seeks still jump. A separate deterministic check sampled 180,090 clock points in 90 corrections, plus 90 scenarios for report age, pause, buffering and recovery, at ten rates between 0.1 and 4 times normal speed. All passed.
