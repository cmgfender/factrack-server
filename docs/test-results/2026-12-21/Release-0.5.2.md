# Factrack server 0.5.2 release checks

The [merged changes](https://github.com/cmgfender/factrack-server/actions/runs/50925177291) passed 630 tests, 10 subtests, 52 browser checks and the container checks on the development build. The release change updates the package version, Settings highlights, Unraid change list, Docker version example and public release notes.

With the v0.5.2 tag checks enabled, 186 focused tests and 10 subtests passed. They covered Settings, browser icons, sharing, split dialogue, subtitle timing, Now playing, ownership of generated files and alternate cuts. The package version, Settings card, Unraid XML, Docker pin and release document agree.

## Findings and retests

- [Community sharing](Community-sharing.md) covers sign-in, source selection, possible duplicates and the offline intake rehearsal. The public sign-in test used fictional notes. It stopped before authentication and submitted nothing.
- [Playback and alternate cuts](Edition-playback.md) covers the one-time background refresh, archived originals and the comparison against 0.5.1.
- [Subtitle timing](Subtitle-clock.md) covers nearby cues and translated dialogue.
- [Setup and playback](Setup-and-playback.md) covers community matches, previews, narrow screens, seeks and multiple players.
- [Settings](Settings-updates.md) covers the version card, retrying a failed load and browser icons.
