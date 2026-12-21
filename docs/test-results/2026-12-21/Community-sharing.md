# Sharing saved notes, 21 December 2026

## What went wrong

- With two proofs, a batch sent a list of sources. The receiving form reads one source and rejected the whole batch with “Source name is missing.” Both forms now use the first complete eligible proof. Local notes and exports retain every source. A missing proof is called out on the note.
- Sharing an individual note lost fractional seconds. The editor also left out its spoiler flag and could pick a disallowed first source. Both sharing paths now preserve time, the spoiler setting and the correct movie or episode.
- The old draft could outlive an edit. Editing now clears prepared drafts and disables sharing until the change is saved or discarded. A revision check rejects an outdated batch request.
- The title page calls out how many saved notes can be shared and explains when a draft reaches GitHub. Issue templates supply their own labels. A single oversized part offers a copyable Notes field and a shorter link.

## Checks

The original two-source batch failed in the community repository's issue reader. The original single-note link returned 8,000 ms for an 8,125 ms note. Eight corrected drafts passed through the community's form parser, writer and validation rules in temporary directories. They covered single and multiple notes for IMDb and TMDB movies and IMDb and TVDB episodes. Times of 8,125 and 74,009 ms survived, as did the spoiler flag. No issue or contribution was submitted by the tests.

Chrome preserved the full sample URL when redirecting to GitHub sign-in. The authenticated submission screen and live publication were outside this dry run. Six focused tests also check a stale revision, mixed sources, malformed links, local export, two-digit part numbers and preservation of every note across parts.

## Full sharing rehearsal

In a read-only library snapshot, 14 of 42 titles had draft candidates. Two overlong proof quotes caused both individual submissions and a five-note batch to fail validation. The editor now flags quotes over 400 characters and excludes those proofs without rewriting the text. When a second eligible proof exists it can still be used.

All 117 remaining individual drafts and all 23 batches passed the community intake in temporary directories. Batch intake kept 116 notes and skipped one as a possible duplicate. The two distinct notes had similar wording within five minutes. The server now flags that pair by time before submission. Its warning identified exactly the note the receiver skipped. Both remain in the draft for review.

These counts come from local runs of the receiving code with empty title folders. The live repository can have additional matches or later changes.

## Sign-in and contributions in several parts

On a signed-out visit, GitHub redirected a 5,425-character draft to a plain login page. The draft was missing from the return link. Four synthetic drafts between 5,425 and 6,500 characters reproduced the loss. Factrack now budgets 4,000 characters for each link because encoding it again for sign-in makes it longer. Oversized single notes still offer a copyable Notes field. All four shortened links returned the complete draft in the sign-in URL and the login page loaded for each. The requests used fictional data and stopped before authentication.

Two unrelated Japanese notes could be flagged as the same fact because both texts reduced to zero English words. The exact comparison now keeps letters from every script. Sharing compares the full text and the community's word overlap rules across parts. It shows both part numbers when a pair spans two drafts.

Both new checks failed before the change. All eight focused tests passed after it. The community reader processed 36 synthetic notes in 18 parts in forward, reverse and shuffled order with exact times, text, language, category, origin, spoiler flags and proof. Retrying one part and one individual note changed no saved files in any order. The same checks passed with longer proof split into 36 parts.

In a fresh replay of the 42-title snapshot, all 117 individual drafts and 34 shorter parts passed. The longest link had 3,905 characters. Loading the parts in sequence into the same temporary directory exposed a second potential duplicate across parts. Both forward and reverse order retained 115 notes, with two skipped and no invalid title folders. The warnings identified both pairs. In the cross-part case, reversing the order changed which one was kept. The earlier isolated batch check could only detect repeats within each part. No original notes were edited or contributions posted.

The preceding [sharing change](https://github.com/cmgfender/factrack-server/pull/130) also passed 628 tests, 10 subtests, 52 browser checks, the container smoke checks and the [merged image build](https://github.com/cmgfender/factrack-server/actions/runs/50922440949).
