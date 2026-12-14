# Factrack server development handoff

This branch extends 39ee392. No database schema changes, new runtime dependencies, release or merge are included.

## F-01 — Legacy subtitle ownership

Before upgrading, preserve the configuration directory and the subtitle files next to a representative test video. Include a personal dialogue file, a generated facts-only file and a combined track. Keep the original settings until you verify the results.

A display-settings update passes the previous rendering preferences into the background rewrite. Sending a title to the player can also recognize a matching legacy file under the current settings. A file without an ownership receipt qualifies only if a nonempty historical render matches byte for byte, including the fitted dialogue for combined files. A prefix alone is insufficient. Symlinks, edited files and files with mismatched receipts remain protected.

Before adoption, the server saves the matching bytes to sidecars/<path digest>.legacy under the configuration root. Keep that directory private. It can contain dialogue. The receipt uses the SHA-256 digest of the absolute path as its filename and records a digest of the content. An existing receipt is never silently replaced to authorize an edit.

After changing a display setting, check each affected title and inspect the generated file. Background write failures now mark the title as an error. A previous file may still contain outdated text or spoilers. If the bundle, language, edition, paths or dialogue changed, exact reconstruction can fail. Preserve the existing file, choose an unused subtitle language code or move the confirmed old generated file aside, then publish the title again. Never delete an unknown dialogue file to resolve a conflict. An error requires attention before the title is ready.

## F-02 — Playback delivery

Only HTTP success acknowledges a hook. Unsuccessful responses and transport errors schedule another attempt on a polling tick after approximately 2, 4, 8, 16, 32 and then 60 seconds. An updated playback version takes precedence over the failed state. Delivery is serialized per URL and scoped to the receiver's selection. An acknowledged stop is quiet. Retries are in memory and are not durable across server restarts. Receivers should accept duplicates idempotently.

## Operator checks and rollback

Run the server's Python test environment with `python -m pytest -q`. The focused suites are tests/test_sidecar_integrity.py and tests/test_now_playing.py. Exercise a receiver that returns 503 on the first stop, then 204. Check a second receiver listening to a different viewer. Restore connectivity and confirm the latest state is delivered once and the healthy receiver continues normally.

For rollback stop the test instance, return to the parent revision and restore configuration and affected subtitles together from the pre-upgrade copy. Keep any newer personal edits separately. The server cannot remove old tracks already cached by an external player. Refresh the media library and verify playback after migration. Live Plex, Jellyfin and Emby installations were not accessed.

The final Python server run passed all 233 tests, including the exact legacy render, protected personal file, failed stop retry and newer-state checks.
