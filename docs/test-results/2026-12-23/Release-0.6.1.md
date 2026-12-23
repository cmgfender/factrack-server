# Factrack server 0.6.1 release checks

With the v0.6.1 tag checks enabled, 1005 tests and 10 subtests passed, with one skipped. All 59 browser checks passed on the same code. The package, Settings card, Unraid change list, README image pin and [release notes](../../releases/v0.6.1.md) agree.

## What changed since 0.6.0

- Six rounds of testing covered upgrades from 0.4.12 to 0.6.0, renamed and replaced videos, a 3,000-title library, the server stopped mid-write 140 times, full and read-only disks, 48 kinds of damaged saved files, 4,500 odd webhook requests, 11,000 odd AI answers and six clients changing settings at once.
- The server, the community files (619 titles) and the JavaScript library gave the same facts and the same subtitle text, with no differences.
- The new naming rule gave the same answer as before for 5,850 file names made from the community's titles. The Swift library passed its 16 conformance tests.
- Pages were checked on desktop and phone widths in both themes, with an automatic accessibility check.

## Not covered

These checks use simulated Plex, Jellyfin and Emby servers and disposable data. They don't cover a real media server's posters, the Plex app on a real TV, or the image running on Unraid.
