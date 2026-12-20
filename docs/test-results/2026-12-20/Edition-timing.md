# Timing across editions, 20 December 2026

## What failed

Two library items can share a movie identifier while containing different scenes. The initial merge of community notes used the first local copy’s dialogue. Fitting that result a second time could move surviving notes, but could never restore a discarded scene. A file with no dialogue inherited another copy’s timestamps even though its response reported no fit.

Six regression cases failed on 0.4.15. A synthetic extended cut lost the note at 1:50 in the player, in the editor and in both separate and grouped subtitle exports. A player supplying its own subtitles lost the same scene at 1:10. The copy without dialogue inherited two shifted timestamps and lost the middle note. A separate test confirmed the ready count could say two notes when the extended cut had three.

## What changed

Resolve the original server and community layers for the requested item. Fit with that copy’s dialogue or the subtitles provided by the player. An empty list means the selected copy has no dialogue. Requests for a title list retain the title cache. Each version gets its own merge during publication and display updates.

An injected read failure also exposed an exception outside the per-title error handler. Moving the lookup and fit into that handler allows subsequent titles to finish while marking the failed one for attention.

## Verification

The final focused run passed 164 tests. The 13 edition cases cover library order, a warm title cache, separate and grouped files, publication and rewriting, uploaded subtitles, missing or replaced files, source settings, hidden notes, unchanged editor saves, the status count, a read failure and skipping subtitle reads when there are no notes.

The player endpoint takes a library item ID. If a media server groups several versions under one ID and the player supplies no version information, the endpoint still has only the first accessible file to work with. The per-file subtitle writer and the fit endpoint have enough information to distinguish those versions.
