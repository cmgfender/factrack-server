# Startup and title list performance

## What changed

After a restart the server fetched and fitted hundreds of titles before anyone asked for notes. Finding a representative copy for each title required another pass through the library. The cache could keep the repository bundle, the merged bundle and a reference from the list at the same time.

The server still reads library metadata and resumes interrupted work. The first list request uses saved rows or the repository index where possible and starts the existing full count in the background. The server groups copies once in scan order, packs community and merged notes in memory, and reads list summaries without unpacking every title. Playback still fits the selected file. An index alone cannot guarantee a correct count after fitting a shorter cut.

The dialogue matcher now looks up candidate lines by word. Each accepted long match needs at least three shared word occurrences. One-word and two-word inputs require an exact normalized match. The original similarity test and time window still decide each result. A second distinct matching start remains ambiguous. The pair index is built only when the single cues fail. The cache for normalized lines holds at most 16,384 entries.

## Measurements

Medians from three fresh containers per revision. Each ran with half of one CPU core, a 256 MiB memory limit, no network and temporary files only. The workload used 15,063 synthetic items, 397 catalog entries of 48 notes, and 20 local bundles. The clock for startup covered the scheduled library callback, excluding its five-second timer. The complete run included app initialization, the first list, waiting for background work, four more lists and the local-only list.

| Measurement | 0.4.25 | Updated |
| --- | ---: | ---: |
| Startup callback, CPU seconds | 2.110 | 0.023 |
| Bundles fetched during startup | 397 | 0 |
| Video paths checked for dialogue at startup | 377 | 0 |
| First list, elapsed milliseconds | 106 | 159 |
| Four repeat lists, CPU seconds | 0.116 | 0.062 |
| Complete run, CPU seconds | 2.333 | 0.393 |
| Peak resident memory, MiB | 116.1 | 86.4 |

The first uncached list took 53 ms longer in the synthetic test. All 397 rows matched before and after, including ordering, note counts and rankings. The complete run includes deferred work. A larger synthetic run with 30,000 library records and 2,000 bundles of 60 notes completed at 118.1 MiB peak resident memory. The synthetic files were absent and catalog calls were mocked. Real library size, storage speed, subtitle extraction and upstream response times affect the result. These limits are test conditions, not a minimum hardware specification.

In a separate read-only timing replay, 2,056 notes and 64,958 dialogue cues across 43 copies produced identical full results. Matching used 1.49 CPU seconds on 0.4.25 and 0.36 on the updated code. Peak resident memory for this run dropped from 92.9 to 66.0 MiB. No private media or note data is included here.

## Regression checks

The tests cover startup without bulk fitting, ordered lookup after a new library scan, isolation of cached notes, and summary reads without decompression. An exhaustive search on the same generated lines is the comparison for the matcher, including repeated words, two lines at one timestamp, accents, wide characters, split lines and time-window edges.
