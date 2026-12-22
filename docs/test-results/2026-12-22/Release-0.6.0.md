# Factrack server 0.6.0 release checks

With the v0.6.0 tag checks enabled, 894 tests and 10 subtests passed, with one skipped. All 56 browser checks passed on the same code. The package, Settings card, Unraid change list, README image pin and [release notes](../../releases/v0.6.0.md) agree.

## What changed since 0.5.3

- A first-time walkthrough covered setup, Library, title pages, Settings and How to watch on desktop and phone widths. After setup, every matching title had its facts, and no page scrolled sideways.
- Timing checks cover doubled, translated, foreign-scene-only and mismatched subtitles.
- Security checks cover sign-in and pairing limits behind a reverse proxy, requests from other websites, and home network addresses.

## Not covered

These checks use a simulated Plex server and disposable data. They don't cover the Plex app on a real TV, or a real Jellyfin or Emby server.
