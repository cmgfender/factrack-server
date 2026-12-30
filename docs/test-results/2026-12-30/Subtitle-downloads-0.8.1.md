# Downloaded subtitles for Factrack Server 0.8.1

Base `948c6e6a` (0.8.0). Used local files and simulated Plex, Jellyfin and Emby HTTP responses.

| Reproduction | Impact and fix |
| --- | --- |
| Replace a video without changing its path, provider item ID or stream number. | Old dialogue could be timed against a different cut. Include the video copy tag in the download cache key. Capture it before fetching metadata and check it again before using the cues. |
| Change just the subtitle path and reuse the same stream number. | A correction stayed invisible. Include the track path, labels and available revision metadata in the key. Unchanged copies and streams still reuse the download. |
| Keep two Emby editions and ask for subtitles for the second. | The detail request could omit the requested edition. Request alternate media sources as the library scan does and retain the exact file check. |
| Put a commentary or forced marker only in a Plex display label or filename. | A partial track could be used as dialogue. Check all labels, skip Factrack tracks, and ignore malformed rows without losing good siblings. |
| Remove the first Plex stream between listing and fetching. | A missing stream hid good subtitles. On HTTP 404 or 410 try only another stream on that copy. Propagate outages and close the client even on errors. |

## Verification

- Eight of nine test methods exposed problems on 0.8.0. All nine pass with the fix, including replacement in flight and a 503 that must stop after one request.
- Run `python -m unittest discover -s tests -p test_downloaded_subtitle_updates.py` from the repository root.
- Local media check with FFmpeg and real probing for all three providers. Read a three-second MKV twice, replace it with a six-second MKV at the same path with the same modification time, then read twice again. Each provider made two subtitle requests across four reads and returned the revised Unicode text.
- The existing cut-alignment fixture now supplies a closable Plex client. Its timing and full-disk assertions are unchanged.

Existing cache files need no migration. The new keys incur a fresh download on first use. A provider that changes subtitle bytes without changing any reported metadata or the video cannot be distinguished on a cache hit. No live media server or library was used.
