# Finding community notes on the first visit

## What changed

The Library used to show a small quality medal from one community. Titles without a grade could look identical to titles with no listing. Setup showed the first six alphabetical results. Both screens now compare title IDs against the enabled catalogs. Library titles load independently, and opening the page does not request individual tracks or start jobs.

Library counts use movies and individual episodes in the current library and search. Community matches count a row once even if multiple communities list it. Available to add includes listed entries with no track yet, excluding known subtitle failures. Ready to watch counts prepared tracks, including local tracks without a community match. Counts can overlap. Each community's own note count is separate from the number selected for the local track.

## Checks

- Compared repeated lookups against a separate intersection of a 15,065-entry library snapshot and a 436-entry public catalog. Confirmed one index read with no individual title requests and no queue entries. Repeated the comparison after changing the controls.
- Covered overlapping communities, no grade, absent counts, duplicate sources, hidden addresses, a saved list after an outage, unavailable and disabled sources, an empty library, duplicate copies and prioritizing setup suggestions.
- Held the catalog response open while loading all local titles. Withdrew a listing before a community-only request and checked that neither provider generation nor gap filling ran.
- Walked through setup, search, filtering, canceling a provider request, movie and episode matches, individual source selection and the mobile layout. The 360-pixel test caught the first action below the screen. Additional phone filters now expand on demand. A status message keeps the last request visible when it leaves the selected results.
