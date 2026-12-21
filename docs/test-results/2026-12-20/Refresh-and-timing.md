# Refresh and subtitle timing checks

## Notes reverting after a refresh

A slow request could finish after Get notes and replace the newer download. A separate race let a slow merge attach the new version to old notes. Both failures were reproduced with a paused request, a completed refresh and a third read.

The server now retires pending work for the affected title on a refresh. Only current results may populate either cache. The index and its metadata update together. Downloads and timing run outside the lock. A request already in progress can finish with its original snapshot. Later readers keep the refreshed result.

Six repetitions covered a delayed download, delayed fit, delayed catalog, changed repositories, an updated listing and an unrelated title. All 36 checks passed.

## Translated lines close together

When two translated cues were 146 ms apart and subtitles had an 800 ms lead-in, the first note could land on the second line. The first pass still requires independent agreement across the movie. Once the clock is established, the server searches near the shifted time and gives each local cue to at most one reference. Missing lines use the confirmed shift.

A seeded comparison passed 12,000 text normalizations, 16,000 dialogue searches and 200 full timing comparisons. The translated test checked 420 positions across three speeds and four offsets. Separate regression cases cover a missing neighbour, partial streams, duplicate cues, changed endings and competing clocks.

## Playback compatibility

An isolated replay compared 43 copies containing 2,056 notes against 64,958 cues. All 43 ordered output hashes matched the previous baseline. Playback data stayed read-only. No exports were regenerated.
