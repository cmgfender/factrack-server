# Now Playing notifications during an interruption

## Playback went offline

A player reported 10 seconds. The media server went offline. On the next five-minute refresh the notification included a fact for minute 15, based only on projecting the old report to 311 seconds. A failed first poll could also look like a stop.

Delivery now waits for a successful playback read. In the replay no notification went out during the outage, and each confirmed stop, pause or seek reached the receiver once.

## A player kept sending the same position

A reachable server could still report an unmoving player. The notification keeps the session and its report age but leaves its upcoming notes empty after 30 seconds without a position update. This matches the stale clock limit on the Now Playing page. The first fresh position triggers an immediate refresh even when it agrees with the projected time.

Two simultaneous sessions covered this case. The fresh player received its notes while the frozen player skipped the lookup. Both received notes together on recovery.

## The player moved while the server fitted notes

A newer poll could supersede a notification during subtitle fitting. Delivery now checks playback again before queuing the message. A stop, seek, lost connection or pending copy identification during fitting discarded the old message in all four replays. The next confirmed stop was delivered once.

All scenarios used simulated players and a local receiver with network access disabled. The change applies to server webhooks. It cannot recall messages already accepted by a receiver.
