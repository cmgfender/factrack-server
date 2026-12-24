namespace Jellyfin.Plugin.Factrack.Format;

/// <summary>
/// A last look at where a fit put the facts, before a file is written: the ways a broken subtitle file misleads it. A
/// fact at the wrong moment is worse than one that isn't shown. The same as the server's placing.py: change both together.
/// </summary>
internal static class Placing
{
    private const long BeforeStartMs = 20_000; // a fact this much before the copy's first moment isn't in it (a trimmed logo is shorter)
    private const long SlackMs = 5000; // facts pinned to neighbouring lines may trade places by this much
    private const long ApartMs = 10_000; // one shift for the whole copy: releases drift by a few seconds, no more
    private const long LostMs = 20 * 60_000; // no edition loses this much in one go; an incomplete subtitle file does

    /// <summary>What the fit made of a copy's dialogue, without what can't be right.</summary>
    public static (Dictionary<string, object?> Track, FitReport Report) Checked(
        Dictionary<string, object?> track, (Dictionary<string, object?> Track, FitReport Report) fit)
    {
        var placed = Placed(track, fit.Track, fit.Report.Speed);
        if (AnotherFilms(Picker.Notes(track).Count(), placed, fit.Report))
        {
            return (track, new FitReport(Picker.Notes(track).Count(), 0, [], 1));
        }

        var wrong = fit.Report.Anchored > 0 ? Misplaced(placed) : [];
        if (wrong.Count == 0)
        {
            return fit;
        }

        var notes = Picker.Notes(fit.Track).Where(n => !wrong.Contains(n.Str("id")!)).Select(n => (object?)n).ToList();
        return (new(fit.Track) { ["notes"] = notes }, fit.Report with { Notes = notes.Count, Hidden = [.. fit.Report.Hidden, .. wrong] });
    }

    /// <summary>
    /// The few lines that matched are all over the place: another film's or episode's subtitles share a "Get out of
    /// here!" or three with this one. They say nothing about its timing.
    /// </summary>
    private static bool AnotherFilms(int total, List<Spot> placed, FitReport report)
    {
        if (report.Anchored is < 1 or > 6 || report.Anchored * 4 > total || report.TimingMatches > 0)
        {
            return false;
        }

        // One line out of many is chance, and it moved every fact
        return report.Anchored == 1 ? total >= 8 : placed.Count > 0 && placed.Max(p => p.At - p.Was) - placed.Min(p => p.At - p.Was) > ApartMs;
    }

    /// <summary>
    /// The facts that can't be where the fit put them. A copy may lose scenes or gain advertisements, and what remains
    /// keeps its order: a fact that jumped to before its neighbours was pinned to a chance repeat of its line, most
    /// often past the end of an incomplete subtitle file. And a fact from before the copy begins (its second half, or a
    /// recording started late) was piled up at 0:00 with the others.
    /// </summary>
    private static HashSet<string> Misplaced(List<Spot> placed)
    {
        var wrong = placed.Where(p => p.At <= 0 && p.Was >= BeforeStartMs).Select(p => p.Id).ToHashSet();

        // Past the end of an incomplete file, a chance repeat of a late line pulled the facts around it back an hour or
        // more. On either side of such a leap, the larger part is the copy.
        var parts = new List<List<Spot>> { new() };
        foreach (var p in placed.Where(p => !wrong.Contains(p.Id)))
        {
            if (parts[^1].Count > 0 && p.At - p.Was - (parts[^1][^1].At - parts[^1][^1].Was) < -LostMs)
            {
                parts.Add([]);
            }

            parts[^1].Add(p);
        }

        var copy = parts.MaxBy(p => p.Count)!;
        wrong.UnionWith(parts.Where(p => p != copy).SelectMany(p => p).Select(p => p.Id));

        // The longest run that keeps its order (patience sorting); whatever isn't in it moved against it
        var ends = new List<long>();
        var last = new List<int>();
        var back = new int[copy.Count];
        for (var i = 0; i < copy.Count; i++)
        {
            var k = After(ends, copy[i].At);
            back[i] = k > 0 ? last[k - 1] : -1;
            if (k == ends.Count)
            {
                ends.Add(copy[i].At);
                last.Add(i);
            }
            else
            {
                (ends[k], last[k]) = (copy[i].At, i);
            }
        }

        var order = new List<int>();
        for (var i = last.Count > 0 ? last[^1] : -1; i >= 0; i = back[i])
        {
            order.Add(i);
        }

        order.Reverse();
        var next = 0;
        for (var i = 0; i < copy.Count; i++)
        {
            if (next < order.Count && order[next] == i)
            {
                next++;
            }
            else if ((next > 0 && copy[i].At < copy[order[next - 1]].At - SlackMs) || (next < order.Count && copy[i].At > copy[order[next]].At + SlackMs))
            {
                wrong.Add(copy[i].Id);
            }
        }

        return wrong;
    }

    /// <summary>Every fact that was placed, in the film's order: its time in the reference and in this copy.</summary>
    private static List<Spot> Placed(Dictionary<string, object?> track, Dictionary<string, object?> fitted, double speed)
    {
        var was = new Dictionary<string, long>();
        foreach (var n in Picker.Notes(track))
        {
            was[n.Str("id")!] = n.Long("start_ms");
        }

        return Picker.Notes(fitted).Where(n => was.ContainsKey(n.Str("id")!))
            .Select(n => new Spot(n.Str("id")!, (long)(was[n.Str("id")!] * speed), n.Long("start_ms"))).OrderBy(p => p.Was).ThenBy(p => p.At).ToList();
    }

    /// <summary>Where a time goes in a sorted list, after any that are the same.</summary>
    private static int After(List<long> sorted, long value)
    {
        var (low, high) = (0, sorted.Count);
        while (low < high)
        {
            var middle = (low + high) / 2;
            (low, high) = value < sorted[middle] ? (low, middle) : (middle + 1, high);
        }

        return low;
    }

    private sealed record Spot(string Id, long Was, long At);
}
