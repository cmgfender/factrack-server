# Subtitle checks on 20 December 2026

Tested the server released as v0.4.12 and the fixes through [54213b9](https://github.com/cmgfender/factrack-server/commit/54213b95442dfdacd9036a1f3ce2c224a1d9e26b). The release and the branch base used identical application code. No live library or subtitle provider was used.

## Problems reproduced and fixed

| What a viewer could see | Cause and fix | Regression check |
| --- | --- | --- |
| A film with an accent in its name played, but the subtitle beside it was missing from both the dialogue search and the player menu. A scheduled check could also miss the new file. | On macOS two spellings of an accent can open the same video. The filename pattern used to find a subtitle still needs the spelling on disk. Resolve each component of the mapped path separately. Consult directory entries only when different spellings point at the same file. Preserve exact matches, including distinct Linux files and hard links. | All four combinations of composed and decomposed movie and folder names failed on the Mac before the fix. The tests check discovery, the viewer menu, and change detection. Linux also checks separate files and hard links. |
| A viewer chose French and got English when a download arrived after opening the menu. | The old link used the position in a newly sorted list. New links include a stable identifier derived from the selected path. Look it up only among the current video's eligible subtitles. A replacement at that path is read again. A removed file returns 404. Older clients can still request numbered links. | Before the fix, the French link returned the newly added English text. Tested insertion, removal, movement in both directions, replacement, legacy links and existing LAN checks. |
| A forced subtitle named `Movie.en-forced.srt` appeared as an unlabelled regular track. | Read flags separated by hyphens or parentheses and keep regional language codes intact. | New cases include forced, SDH, hearing-impaired and custom tags, en-GB, es-419 and hi-IN. |
| Hindi dialogue could be selected for English note timing. | Treat a standalone `.hi.srt` as Hindi. Use `.en.hi.srt` or `.en.sdh.srt` for English hearing-impaired captions. Existing files are left untouched. | Nine of 17 label cases failed before these changes. All 17 now pass, including Hindi with and without a second hearing-impaired flag. |

## Results

- [Linux CI and container checks](https://github.com/cmgfender/factrack-server/actions/runs/50653162144) passed 373 tests and all 32 browser checks. Docker startup, restart, shutdown, permissions, settings, FFmpeg and the existing image checks passed. No image was published.
- Mac release baseline had 347 passes, one accented-path failure and one unsupported filename skip. After the fixes, 370 passed. Three filesystem-specific cases ran on Linux instead. Chromium could not start locally, so the browser result above is from Linux.
- The local checks ran from a fully downloaded copy. Files in a synced work folder timed out while reading test inputs and that run was discarded.
- Reproduce the focused tests with `python -m pytest -q tests/test_accented_subtitles.py tests/test_media_sources.py tests/test_subtitle_labels.py`. The full run used `python -m pytest -q` and `python tests/e2e/run_e2e.py /tmp/e2e` on Linux.

## Bazarr compatibility

A simulation on the release and branch used temporary files, fake catalogue responses and a mocked Bazarr request. An English hearing-impaired SRT arriving late moved a title from missing subtitles to ready on the scheduled retry. Regular English took priority once present. A re-timed file with an earlier modification time triggered a refit. Each unchanged follow-up check stayed idle. Both English files were preserved. A VTT replacement with the same byte count and an older modification time was converted again. Forced, commentary, signs-only and French tracks did not supply English dialogue in these fixtures.

Pilot with a separate copy first. [Bazarr’s writer](https://github.com/morpheus65535/bazarr/blob/v1.6.3/custom_libs/subliminal_patch/core.py#L1290-L1296) can replace an existing file at the download path. For a first deployment, let [Bazarr](https://wiki.bazarr.media/Getting-Started/Setup-Guide/) manage downloads for Radarr movies and Sonarr episodes. Use the same video and an English subtitle named `Movie.en.srt` beside it. Keep Factrack's `.zxx.srt` and `.mis.srt` separate. Enable scheduled checks or retry the title after downloading. A custom download directory outside Factrack's supported locations needs a different configuration.

A future manual search should match one exact file and use the [Radarr movie ID](https://github.com/morpheus65535/bazarr/blob/v1.6.3/bazarr/api/movies/movies_subtitles.py) or [Sonarr series and episode IDs](https://github.com/morpheus65535/bazarr/blob/v1.6.3/bazarr/api/episodes/episodes_subtitles.py). Bazarr returns 204 when the search is submitted. Confirm the resulting dialogue before displaying success. No live download or built-in API client was added.
