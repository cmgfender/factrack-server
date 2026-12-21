# Sharing saved notes, 21 December 2026

## What went wrong

- With two proofs, a batch sent a list of sources. The receiving form reads one source and rejected the whole batch with “Source name is missing.” Both forms now use the first complete eligible proof. Local notes and exports retain every source. A missing proof is called out on the note.
- Sharing an individual note lost fractional seconds. The editor also left out its spoiler flag and could pick a disallowed first source. Both sharing paths now preserve time, the spoiler setting and the correct movie or episode.
- The old draft could outlive an edit. Editing now clears prepared drafts and disables sharing until the change is saved or discarded. A revision check rejects an outdated batch request.
- The title page calls out how many saved notes can be shared and explains when a draft reaches GitHub. Issue templates supply their own labels. A single oversized part offers a copyable Notes field and a shorter link.

## Checks

The original two-source batch failed in the community repository's issue reader. The original single-note link returned 8,000 ms for an 8,125 ms note. Eight corrected drafts passed through the community's form parser, writer and validation rules in temporary directories. They covered single and multiple notes for IMDb and TMDB movies and IMDb and TVDB episodes. Times of 8,125 and 74,009 ms survived, as did the spoiler flag. No issue or contribution was submitted by the tests.

Chrome preserved the full sample URL when redirecting to GitHub sign-in. The authenticated submission screen and live publication were outside this dry run. Four focused tests also check a stale revision, mixed sources, malformed links, local export, two-digit part numbers and preservation of every note across parts.
