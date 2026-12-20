# Media folder version selection, 20 December 2026

A folder player could select the second file for video and subtitles while the notes endpoint still timed the first file. An isolated container with two synthetic cuts returned the extended stream and matching subtitle for `version=1`. Its first note still appeared at 20 seconds instead of 40, and the extended scene was missing.

The three endpoints now use the same ordered list of accessible files and the same bounds for a requested version. The default stays on the first file. A request for a missing track still uses the existing error handling.

The regression test requests video bytes, follows the returned subtitle URL, and checks both the first note's timestamp and the presence of the extra scene. It repeats for the default, second version, upper and lower bounds and a return to the first version. The test uses synthetic data only.
