# Server guides and Community Apps

27 December 2026 · [Factrack Server 0.7.0](https://github.com/cmgfender/factrack-server/releases/tag/v0.7.0)

## Issues and fixes

- The Unraid listing displays a short overview before the embedded README. An in-page link in the previous README pointed to a raw content host there. Put the player benefits, install links and demonstration first. Use absolute GitHub destinations for guides and raw URLs for images. Preserve the template’s existing install settings.
- Jellyfin viewers had three different setup paths and no clear way to choose. Document the [automatic server tracks and optional item webhook](../../JELLYFIN.md) separately from the [manual subtitle provider](../../../integrations/jellyfin/README.md). The original plugin instructions assumed the reader had the DLL. Add a verified preview run and a build from the release tag for when the artifact expires.
- A first-time viewer could wait several minutes without knowing whether a track worked. Point the [first movie tutorial](../../FIRST-RUN.md) at the first fact time and explain why an active Jellyfin session can delay a new file.
- The old reference applied the same filters to every API. Document playback selection, bundle and quality endpoints separately. Distinguish the CLI output language code from the language of selected facts.

## Checks

- Rendered the README and ten guides as GitHub-flavored Markdown. Checked the 161 repository links and media references against the proposed files and section IDs. Root README links target the merged paths on main so the embedded listing can open them.
- Parsed the Unraid template and compared it with 0.7.0. Only the overview text changed. The repository, port, paths, permissions, support URL, gallery and README destination match the original.
- Checked shell syntax, parsed the Compose and dashboard YAML, matched the JSON template against Settings and verified 20 documented HTTP method and path combinations against the server routes.
- Ran the release CLI via `python3 -m factrack`. The sample render started at 60 seconds. With four distinct dialogue matches shifted two seconds, all four start and end times moved two seconds. With unrelated subtitles, zero matched although an SRT was still written. The guide explains this difference.
- Ran the Jellyfin settings checks. Verified all 12 files in the plugin directory matched the [tested preview source](https://github.com/cmgfender/factrack-server/actions/runs/52027844857). Checked the [Generic destination settings](https://github.com/jellyfin/jellyfin-plugin-webhook/blob/v22/Jellyfin.Plugin.Webhook/Configuration/Web/config.html) against the Webhook instructions.

## Limits

Reviewed the current Community Apps display. The revised listing can only be checked there after publication. The examples did not alter a live library, restore a live backup, start paid generation or deploy a container. The webhook example matches the tested receiver payload. Actual delivery with a third-party Webhook installation and playback on physical clients remain separate checks.
