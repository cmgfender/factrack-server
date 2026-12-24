using Jellyfin.Plugin.Factrack.Format;

namespace Jellyfin.Plugin.Factrack.Library;

/// <summary>One video file and what is known about it.</summary>
internal sealed record Copy(IReadOnlyList<DialogueCue> Dialogue, long? LengthMs, string? Edition)
{
    /// <summary>Without readable dialogue: when each line of its picture subtitles appears, for each such track.</summary>
    public IReadOnlyList<IReadOnlyList<long>> Pictures { get; init; } = [];
}

/// <summary>Puts a title's facts at their moments in one copy of it. Null means there is nothing to place them by.</summary>
internal static class Placer
{
    public static Dictionary<string, object?>? Film(Dictionary<string, object?> track, Copy copy, Dictionary<string, object?>? title = null)
    {
        if (copy.Dialogue.Count > 0)
        {
            var (fitted, report) = Placing.Checked(track, Fitter.Sync(track, copy.Dialogue.Select(c => c.ToCue())));
            if (report.Placed || Cuts.Of(track).Count == 1)
            {
                return fitted;
            }

            // Another language's subtitles, or another film's: which cut this copy is still helps
            return Cuts.Pick(track, copy.Edition, copy.LengthMs) is { Map: not null } ? Cuts.Move(track, copy.Edition, copy.LengthMs).Track : fitted;
        }

        if (Format.Pictures.Fit(track, title ?? track, copy.Pictures, copy.LengthMs) is { } placed)
        {
            return placed;
        }

        // Without either only a track that maps the very edition this copy says it is can be placed
        return Cuts.Of(track).Count > 1 && Cuts.Pick(track, copy.Edition) != null ? Cuts.Move(track, copy.Edition).Track : null;
    }

    /// <summary>
    /// A film in several files: fitted once to the whole film (the parts' dialogue end to end), then each part gets the
    /// facts that fall in it, on its own clock. When a part can't be measured, those after it get none.
    /// </summary>
    public static List<Dictionary<string, object?>>? Parts(Dictionary<string, object?> track, IReadOnlyList<Copy> parts)
    {
        var empty = new Dictionary<string, object?>(track) { ["notes"] = new List<object?>() };
        if (parts.Any(p => p.LengthMs is null or <= 0))
        {
            return Film(track, parts[0] with { LengthMs = null }) is { } only ? [only, .. parts.Skip(1).Select(_ => empty)] : null;
        }

        var whole = new List<DialogueCue>();
        long at = 0;
        foreach (var part in parts)
        {
            var from = at;
            whole.AddRange(part.Dialogue.Select(c => c with { StartMs = c.StartMs + from, EndMs = c.EndMs + from }));
            at += part.LengthMs!.Value;
        }

        if (Film(track, new Copy(whole, at, parts[0].Edition)) is not { } fitted)
        {
            return null;
        }

        var pieces = new List<Dictionary<string, object?>>();
        at = 0;
        for (var i = 0; i < parts.Count; i++)
        {
            long from = at, to = i == parts.Count - 1 ? long.MaxValue : at + parts[i].LengthMs!.Value;
            pieces.Add(new(fitted)
            {
                ["notes"] = Picker.Notes(fitted).Where(n => from <= n.Long("start_ms") && n.Long("start_ms") < to)
                    .Select(n => (object?)new Dictionary<string, object?>(n) { ["start_ms"] = n.Long("start_ms") - from }).ToList()
            });
            at = to;
        }

        return pieces;
    }

    /// <summary>
    /// One file, several episodes: each episode's facts start after the episodes before it (their running times) and
    /// are then fitted to the file's own dialogue. An episode nobody has facts for is null.
    /// </summary>
    public static Dictionary<string, object?>? Episodes(IReadOnlyList<Dictionary<string, object?>?> tracks, Copy copy)
    {
        if (copy.Dialogue.Count == 0)
        {
            return null;
        }

        var cues = copy.Dialogue.Select(c => c.ToCue()).ToList();
        Dictionary<string, object?>? first = null;
        var notes = new List<Dictionary<string, object?>>();
        long at = 0;
        for (var i = 0; i < tracks.Count; i++)
        {
            if (tracks[i] is not { } track)
            {
                continue; // the ones after it are still found by their own lines
            }

            first ??= track;
            var moved = Json.Clone(track);
            moved.Remove("editions");
            foreach (var n in Picker.Notes(moved))
            {
                n["start_ms"] = n.Long("start_ms") + at;
                var anchor = n.Obj("anchor");
                foreach (var line in anchor.Arr("near").Prepend(anchor).OfType<Dictionary<string, object?>>())
                {
                    if (line.Get("cue_start_ms") is long ms)
                    {
                        line["cue_start_ms"] = ms + at;
                    }
                }
            }

            foreach (var n in Picker.Notes(Placing.Checked(moved, Fitter.Sync(moved, cues)).Track))
            {
                notes.Add(new(n) { ["id"] = FormattableString.Invariant($"{i:000}/{n["id"]}") });
            }

            at += track.Obj("reference").Get("runtime_ms") is long and > 0 ? track.Obj("reference").Long("runtime_ms") : 0;
        }

        return first == null ? null : new(first) { ["notes"] = Picker.InOrder(notes).ConvertAll(n => (object?)n) };
    }
}
