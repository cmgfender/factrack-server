namespace Jellyfin.Plugin.Factrack.Format;

/// <summary>
/// Times facts to a copy whose only subtitles are pictures (PGS from a Blu-ray, VobSub from a DVD). Their words can't
/// be read, but the file says when each line appears. The facts carry the times of the lines around them, so when
/// nearly all of those times are there, at one speed and one offset, the copy is the same cut and every fact has a
/// place. Anything less is refused: a fact at the wrong moment is worse than none. As the Factrack server does.
/// </summary>
internal static class Pictures
{
    /// <summary>
    /// The track moved to the copy, or null when the times don't clearly match. Every fact of the title is evidence,
    /// shown or not. A fact is placed only where the copy has its lines and those of the facts beside it; the rest are
    /// left out, since a scene there may be cut or added.
    /// </summary>
    public static Dictionary<string, object?>? Fit(
        Dictionary<string, object?> track, Dictionary<string, object?> title, IEnumerable<IReadOnlyList<long>> times, long? lengthMs)
    {
        if (lengthMs is not > 0)
        {
            return null;
        }

        var evidence = Picker.InOrder(Picker.Notes(title));
        var runtime = title.Obj("reference").Get("runtime_ms") is long and > 0 ? title.Obj("reference").Long("runtime_ms") : 0;
        foreach (var starts in times)
        {
            var cues = starts.Select(ms => new Cue(ms, ms + 1500, "\u25a1", [])).ToList();
            if ((Fitter.TimingFit(evidence, cues, Fitter.MaxLeadMs) ?? Fitter.TimingFit(evidence, cues, Fitter.WideLeadMs)) is not { } clock)
            {
                continue;
            }

            // Another film can share a clock by chance. It rarely has the same length too.
            var end = clock.Agreed.Keys.Append(runtime).Max(r => (long)(r * clock.Speed)) + clock.Shift;
            if (lengthMs - end is >= -Cuts.SlackAfterMs and <= Cuts.SlackBeforeMs)
            {
                return Place(track, evidence, clock);
            }
        }

        return null;
    }

    private static Dictionary<string, object?> Place(Dictionary<string, object?> track, List<Dictionary<string, object?>> evidence, Fitter.Clock clock)
    {
        var seen = evidence.Select(n => (At: n.Long("start_ms"), Refs: Refs(n))).Where(s => s.Refs.Count > 0)
            .Select(s => (s.At, Lines: s.Refs.Count, Hits: s.Refs.Count(clock.Agreed.ContainsKey))).ToList();
        var kept = new List<object?>();
        foreach (var n in Picker.InOrder(Picker.Notes(track)))
        {
            // The facts around it count too: after a scene that was added or cut, a line or two still meet by chance
            var start = n.Long("start_ms");
            var near = seen.Where(s => s.At < start).TakeLast(2).Concat(seen.Where(s => s.At == start).Take(1)).Concat(seen.Where(s => s.At > start).Take(2)).ToList();
            var refs = Refs(n);
            var sure = near.Sum(s => s.Hits) * 10 >= near.Sum(s => s.Lines) * 7
                && (refs.Count > 0 ? refs.Count(clock.Agreed.ContainsKey) * 2 >= refs.Count : seen.Count > 0 && seen[0].At < start && start < seen[^1].At);
            if (sure)
            {
                var shift = n.Obj("anchor").Get("cue_start_ms") is long r && clock.Agreed.TryGetValue(r, out var own) ? own : clock.Shift;
                kept.Add(new Dictionary<string, object?>(n)
                {
                    ["start_ms"] = Math.Max(0, (long)(start * clock.Speed) + shift),
                    ["duration_ms"] = Math.Max(1, (long)(n.Long("duration_ms") * clock.Speed))
                });
            }
        }

        return new(track) { ["notes"] = kept };
    }

    private static List<long> Refs(Dictionary<string, object?> note)
        => note.Obj("anchor").Arr("near").Prepend(note.Obj("anchor")).OfType<Dictionary<string, object?>>()
            .Select(l => l.Get("cue_start_ms")).Where(Fitter.CueTime).Select(v => (long)v!).ToList();
}
