# Library selection and connection recovery, 20 December 2026

## Failures reproduced on 0.4.17

A library change wrote settings before the scan. When a server timed out, a routine scan could keep the old titles and return their count as a successful save. Setup could advance with the wrong library. A missing list or blank ID could clear a working selection, an unavailable library could be silently omitted, and an incomplete folder mapping could cause an internal error. Isolated checks reproduced these failures with simulated Plex, Jellyfin and Emby libraries.

A second Plex check connected to an unrelated address that returned an empty JSON object. Incomplete responses could also clear the library. Starting a new sign-in replaced an existing server token even when discovery failed or returned no servers.

## Changes and checks

Read the proposed selection under the scan lock, verify each ID and check that the connection still matches before saving. Save selection and mappings together, then use the titles already read. Keep the last working selection and provide a retry on failure. Routine background scans still keep cached titles during an outage.

The candidate passed isolated timeout, partial list, malformed input, valid empty library, successful retry, full disk, restart and changed-connection checks. Plex checks covered wrong addresses, invalid responses, a genuine empty result and failed or empty discovery. The tests used temporary configurations with network access disabled and no live media mounts.

Regression coverage includes a browser check that interrupts the first library read on Continue, checks saved settings, reloads the list and verifies a successful retry.
