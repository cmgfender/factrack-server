# Explicit Plex version selection

December 20, 2026

## Finding

Two multi-version movies returned identical note starts and a positive fit for requests selecting different Plex versions. In one case all 67 starts were within 100 ms of a cue in the first copy and none matched the second. In the other case the counts were 32 and one. Plex also offered both sets of external subtitles for each copy. That player menu is independent of the API.

## Fix and tests

The scan retains the original positions of Plex Media entries, including gaps. Both note routes resolve an explicit version before fitting. A missing file, unsupported slot or incomplete split movie gets a 404. With the parameter omitted, existing clients keep the first available file.

The two-cut request failed in an isolated 0.4.22 container. Both routes passed with the candidate. Switching back and forth changed the first note from 20 to 40 seconds and restored the extra scene only for the longer cut. The tests also cover silent versions, optimized copies, malformed entries, unavailable earlier files, older scan data, multipart films, and invalid indices. All five new cases passed in the isolated replay.

## State writer test

The full suite exposed a separate race in the batch-write test. With a simulated 450 ms disk delay the test read zero records during the write, then all 50 after the atomic replacement. The test now waits for that replacement to complete and still checks exactly one batch, all 50 records and a final explicit flush. The server's write path is unchanged.
