# First-run setup on 20 December 2026

The baseline was [5c25ee1](https://github.com/cmgfender/factrack-server/commit/5c25ee102613dc9e08959c26b71606acd9c3317c). The checks use temporary settings, synthetic media and simulated provider responses. No live libraries, passwords or provider accounts were used.

## Problems and fixes

| What the owner saw | What changed | Evidence |
| --- | --- | --- |
| Blank first page if settings or media could not load. | Show the first step even on failure and give it a visible Retry button. | The browser failed with a hidden button on the [first attempt](https://github.com/cmgfender/factrack-server/actions/runs/50657765946). The walkthrough now requires a successful click after a 503. |
| Continue could skip library selection while the server was slow. An empty result could also advance setup. | Keep Continue unavailable until the current list is usable. Ignore late responses after Back, allow retry or changing servers, and require a source and saved library when finishing for the first time. A selected library can contain zero titles. | The [baseline](https://github.com/cmgfender/factrack-server/actions/runs/50657390770) enabled Continue too early. The browser now holds one response across Back, tries an empty response and a failed request, recovers and releases the old response. API coverage includes Plex, Jellyfin and Emby. |
| Selecting a subfolder first caused sibling folders to disappear. A malformed save could clear the selection. | Resolve and validate every path before changing settings. Keep the parent in either order. Only an explicit empty list turns folders off. | Both regressions failed on the baseline. Tests cover duplicates, blank or missing input, a nonexistent path and intentional removal. |
| Returning to setup after a restart could show zero titles. A delayed settings read could overwrite a new selection. | Rebuild the empty index when resuming with saved folders. Let the owner change folders, and wait for saved choices before enabling edits. | A new service loads stored settings with an empty index. The browser finds the test movie, retries an interrupted folder read, and opens the preview list. |
| A bad subtitle code appeared to leave Continue stuck. Returning to setup could overwrite separate schedules. | Show the server's validation message and restore the controls. Keep the two configured schedules when the checkbox is unchanged. | The browser corrects a duplicate code and reopens setup with the two schedules set differently. |
| Search errors looked like an empty library, and a new title could show the previous title's notes. | Show a retry, request at most six results, clear old notes and ignore obsolete searches and preview polls. | The browser retries a failed search, generates one track, then verifies that a failed second request leaves the previous notes cleared. |
| Retrying Finish could submit a newly saved password again. | After the password succeeds, clear and hide it. On failure retry only the unfinished action. | The folder walkthrough saves a real test password, interrupts Finish once, retries in the signed-in browser and reaches the library. |
| A pasted key or custom model could follow a switch to another provider. | Clear drafts and connection results on a switch. Restore the chosen provider's saved model and key status, omit hidden credentials and clear the key field after saving. | A stubbed settings request reproduced both stale fields on the baseline. The browser checks switching providers, switching to community-only mode and returning to a saved provider. |

## Verification

The [first complete run](https://github.com/cmgfender/factrack-server/actions/runs/50658403560) passed 354 Python tests and 36 browser checks. In the [earlier retry](https://github.com/cmgfender/factrack-server/actions/runs/50658107815), Playwright had already completed an intercepted route when the test tried to release it. The test now holds the promise inside the page and releases it after the newer list loads.

The [final run on 50cb188](https://github.com/cmgfender/factrack-server/actions/runs/50658717401) passed **354 Python tests** and **37 browser checks**, including the new provider checks. Both the test job and the container job passed. The branch-only test trigger was removed and the original release workflow restored after verification. No image was published.

Docker checks cover startup, an unwritable config directory, user and group permissions, a mistyped PUID, the file creation mask, timezone, FFmpeg tools, webhooks, shutdown and the image dependency check. Both Unraid XML files were parsed. The tests ran on Linux with Chromium and a local container. Physical Unraid hardware and live provider sign-in remain outside this run.

The Mac also reran the five new folder and setup API cases from the final source using a relocated environment. All five passed, with 349 unrelated cases deselected. Its temporary tree and output log were on external storage. This was a targeted repeat of the five cases already counted above.

```sh
python -m pytest -q -k 'first_setup or setup_folders or setup_incomplete_folder'
```
