namespace Jellyfin.Plugin.Factrack.Format;

/// <summary>A cut of the film a track's notes can be moved to. The reference cut has no map.</summary>
internal sealed record Cut(string? Edition, long? RuntimeMs, List<(long From, long To, long Shift)>? Map);

/// <summary>Moving a track to another cut without dialogue (SPEC 6.7).</summary>
internal static class Cuts
{
    public const long ShortMs = 2000; // a note cut shorter than this can't be read
    private const long SlackBeforeMs = 900_000; // a copy runs up to 15 minutes past its last line (end credits)
    private const long SlackAfterMs = 60_000; // and never ends much before it
    private static readonly HashSet<string> _filler = ["cut", "edition", "version", "the", "s"];

    /// <summary>The reference first, then each well-formed entry of editions.</summary>
    public static List<Cut> Of(Dictionary<string, object?> track)
    {
        var r = track.Obj("reference");
        var cuts = new List<Cut> { new(r.Get("edition") as string, Json.IsInt(r.Get("runtime_ms"), 1) ? r.Long("runtime_ms") : null, null) };
        foreach (var e in track.Arr("editions").OfType<Dictionary<string, object?>>())
        {
            if (e.Str("edition") is { } name && Json.IsInt(e.Get("runtime_ms"), 1) && Map(e.Get("map")) is { } map)
            {
                cuts.Add(new Cut(name, e.Long("runtime_ms"), map));
            }
        }

        return cuts;
    }

    /// <summary>Which cut a copy is, from its edition name or else its running time; null when neither tells.</summary>
    public static Cut? Pick(Dictionary<string, object?> track, string? edition, long? durationMs = null)
    {
        var cuts = Of(track);
        var key = Key(edition);
        if (key.Count > 0)
        {
            var named = cuts.Where(c => Key(c.Edition) is { Count: > 0 } k && (k.IsSubsetOf(key) || key.IsSubsetOf(k))).ToList();
            if (named.Count == 1)
            {
                return named[0];
            }
        }

        if (durationMs is >= 1)
        {
            var fits = cuts.Where(c => durationMs - SlackBeforeMs <= c.RuntimeMs && c.RuntimeMs <= durationMs + SlackAfterMs).ToList();
            if (fits.Count == 1)
            {
                return fits[0];
            }
        }

        return null;
    }

    /// <summary>The track on the cut being played. Notes in scenes that cut doesn't have are hidden.</summary>
    public static (Dictionary<string, object?> Track, FitReport Report) Move(Dictionary<string, object?> track, string? edition, long? durationMs = null)
    {
        var result = Json.Clone(track);
        var cut = Pick(track, edition, durationMs);
        if (cut?.Map is not { } map)
        {
            return (result, new FitReport(Picker.Notes(result).Count(), 0, [], 1) { ByCut = true, Edition = cut?.Edition });
        }

        var kept = new List<Dictionary<string, object?>>();
        var hidden = new List<string>();
        foreach (var n in Picker.InOrder(Picker.Notes(result)))
        {
            var start = n.Long("start_ms");
            var k = map.FindIndex(r => r.From <= start && start < r.To);
            if (k < 0)
            {
                hidden.Add((string)n["id"]!);
                continue;
            }

            // The note's scene ends where its range does, unless the next range carries straight on (same shift)
            var (_, end, shift) = map[k];
            while (k + 1 < map.Count && map[k + 1].From == end && map[k + 1].Shift == shift)
            {
                end = map[++k].To;
            }

            var room = end - start;
            if (room < Math.Min(n.Long("duration_ms"), ShortMs)) // the scene changes before it could be read
            {
                hidden.Add((string)n["id"]!);
                continue;
            }

            n["start_ms"] = start + shift;
            n["duration_ms"] = Math.Min(n.Long("duration_ms"), room);
            n["sync"] = new Dictionary<string, object?> { ["method"] = "edition" };
            kept.Add(n);
        }

        result["notes"] = Picker.InOrder(kept).ConvertAll(n => (object?)n);
        result["reference"] = new Dictionary<string, object?> { ["runtime_ms"] = cut.RuntimeMs, ["edition"] = cut.Edition };
        result.Remove("editions");
        return (result, new FitReport(kept.Count, 0, hidden, 1) { ByCut = true, Edition = cut.Edition });
    }

    /// <summary>The words that name a cut: "Director's Cut", "Directors cut" and "director" all give "director".</summary>
    private static HashSet<string> Key(string? name)
        => (name == null ? [] : Text.Words(name)).Select(w => Text.Length(w) > 3 && w.EndsWith('s') ? w[..^1] : w).Where(w => !_filler.Contains(w)).ToHashSet();

    private static List<(long From, long To, long Shift)>? Map(object? value)
    {
        if (value is not List<object?> { Count: > 0 } ranges)
        {
            return null;
        }

        var map = new List<(long, long, long)>();
        long end = 0;
        foreach (var r in ranges)
        {
            if (r is not List<object?> { Count: 3 } x || !Json.IsInt(x[0], 0) || !Json.IsInt(x[1], 0) || !Json.IsInt(x[2], -(1L << 53)))
            {
                return null;
            }

            long a = (long)x[0]!, b = (long)x[1]!, s = (long)x[2]!;
            if (a < end || b <= a || a + s < 0)
            {
                return null;
            }

            map.Add((a, b, s));
            end = b;
        }

        return map;
    }
}
