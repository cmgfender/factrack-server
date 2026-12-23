namespace Jellyfin.Plugin.Factrack.Format;

/// <summary>Several repositories' notes for one title, as one (SPEC 7).</summary>
internal static class Merger
{
    /// <summary>
    /// Each bundle adds the notes the ones before it don't have, and its ranking follows theirs. When they were timed
    /// on different copies every bundle is fitted to this copy's dialogue first; without dialogue, only bundles timed
    /// on the same copy as the first one add notes.
    /// </summary>
    public static Dictionary<string, object?>? All(IEnumerable<Dictionary<string, object?>?> given, IEnumerable<Cue>? dialogue)
    {
        var bundles = given.Where(b => b is { Count: > 0 }).Select(b => b!).ToList();
        if (bundles.Count == 0)
        {
            return null;
        }

        var cues = Fitter.FittingCues(dialogue);
        if (cues.Count == 0 || bundles.All(b => SameCopy(b, bundles[0])))
        {
            return bundles.Skip(1).Aggregate(Json.Clone(bundles[0]), (all, b) => Two(all, b, cues));
        }

        var merged = Json.Clone(bundles[0]);
        foreach (var k in new[] { "notes", "official", "rejected", "editions" })
        {
            merged.Remove(k);
        }

        merged["notes"] = new List<object?>();
        merged["official"] = new List<object?>();
        merged["reference"] = new Dictionary<string, object?>(merged.Obj("reference")) { ["runtime_ms"] = cues.Max(c => c.EndMs) };
        merged = bundles.Aggregate(merged, (all, b) => Two(all, b, cues));
        return merged.Arr("notes").Count > 0 ? merged : Json.Clone(bundles[0]);
    }

    public static Dictionary<string, object?> Two(Dictionary<string, object?> own, Dictionary<string, object?> other, IEnumerable<Cue>? dialogue)
    {
        var result = Json.Clone(own);
        var have = Picker.Notes(result).Select(n => (string)n["id"]!).ToHashSet();
        var extra = Picker.Notes(other).Where(n => have.Add((string)n["id"]!)).Select(Json.Clone).ToList();
        if (extra.Count > 0 && !SameCopy(own, other))
        {
            var cues = Fitter.FittingCues(dialogue);
            extra = cues.Count == 0 ? [] : OnThisCopy(other, extra, cues);
        }

        List<object?> notes = [.. result.Arr("notes"), .. extra];
        result["notes"] = notes;
        var ids = notes.Where(Picker.Usable).Select(n => (string)Json.Dict(n)["id"]!).ToHashSet();
        result["official"] = result.Arr("official").Concat(other.Arr("official")).OfType<string>().Where(ids.Contains).Distinct()
            .Select(i => (object?)i).ToList();
        return result;
    }

    private static List<Dictionary<string, object?>> OnThisCopy(Dictionary<string, object?> bundle, List<Dictionary<string, object?>> extra, List<Cue> cues)
    {
        var before = extra.ToDictionary(n => (string)n["id"]!, n => n.Long("start_ms"));
        var (fitted, report) = Fitter.Sync(new(bundle) { ["notes"] = extra.ConvertAll(n => (object?)n) }, cues);
        // Another fit reads these anchors: move every line onto the same clock as its note.
        var scale = Fitter.Speeds.MinBy(sp => Math.Abs(sp - report.Speed));
        var moved = new List<Dictionary<string, object?>>();
        foreach (var n in Picker.Notes(fitted))
        {
            n.Remove("sync");
            var by = n.Long("start_ms") - (long)(before[(string)n["id"]!] * scale);
            var anchor = n.Obj("anchor");
            foreach (var line in anchor.Arr("near").Prepend(anchor).OfType<Dictionary<string, object?>>())
            {
                if (line.Get("cue_start_ms") is long at and >= -(1L << 53))
                {
                    line["cue_start_ms"] = Math.Max(0, (Fitter.CueTime(at) ? (long)(at * scale) : at) + by);
                }
            }

            moved.Add(n);
        }

        return moved;
    }

    private static bool SameCopy(Dictionary<string, object?> a, Dictionary<string, object?> b)
        => Equals(a.Obj("reference").Get("runtime_ms"), b.Obj("reference").Get("runtime_ms"));
}
