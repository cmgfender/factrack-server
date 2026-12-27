# 0.7.0 preparation · Jellyfin provider preview

[Verification on a disposable Jellyfin 12.4 instance](https://github.com/cmgfender/factrack-server/actions/runs/52027628572) · plugin 0.1.0 · 26 December 2026

- The test instance sometimes answered before setup was available. The runner now waits for Jellyfin to return a version on initial startup and restart.
- A transient community lookup failed in an earlier run. A connection interruption or 5xx now gets one retry inside a seven-second budget. The source never changes. A missing track returns no result.
- Passed 22 track and URL checks, plus configuration choices, error reporting and retry in the settings controller.
- The plugin loaded, started disabled and served both settings resources. Manual search found 18 movie facts and 4 episode facts from the community without a Factrack Server.
- A temporary Factrack Server read the same Jellyfin library. Server search returned its fixture fact and no result for an absent episode. The plugin did not switch to the community when the server was offline.
- Jellyfin saved and streamed the trivia SRT. The existing English dialogue remained byte-identical. A subsequent search offered no duplicate. Both tracks, the chosen source and the address survived a restart.
- Scope was an isolated Linux container with synthetic videos. The test exercised subtitle delivery over Jellyfin’s API. Real player rendering, other Jellyfin versions and upgrading a previous public plugin release remain unverified. No production system or catalog was changed.
