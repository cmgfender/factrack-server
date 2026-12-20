# Opening a title after a community change

December 20, 2026 · Server 0.4.21

A test opened a ready title after its community notes disappeared. With automatic writing enabled, the detail page queued an ordinary scheduled job even when scheduled new-title scans were off. That job could start generation. The page now requests a community-only refresh for the same library item.

Before the fix, the queue assertion failed. After the fix, 57 focused tests passed. The page test checked the queued reason, zero provider calls, cleared note counts and unchanged subtitle bytes. With community updates switched off, the page queued nothing.
