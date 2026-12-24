namespace Jellyfin.Plugin.Factrack.Format;

/// <summary>One dialogue subtitle.</summary>
internal sealed record Cue(long StartMs, long EndMs, string Text, IReadOnlyList<string> Lines);

/// <summary>What a fit did (SPEC 6.4).</summary>
internal sealed record FitReport(int Notes, int Anchored, List<string> Hidden, double Speed, int? TimingMatches = null)
{
    /// <summary>Gets the name of the cut the notes were moved to, when a cut map moved them.</summary>
    public string? Edition { get; init; }

    /// <summary>Gets a value indicating whether a cut map was asked (its report always names the edition, or null).</summary>
    public bool ByCut { get; init; }

    /// <summary>Gets a value indicating whether the dialogue itself said where the notes go.</summary>
    public bool Placed => Anchored > 0 || TimingMatches > 0;
}

/// <summary>
/// Fits a track to a copy of the film using the copy's own dialogue (SPEC 6). A line-by-line port of the Python
/// reference library: any change to the rules belongs there, in the spec and in the shared vectors first.
/// </summary>
internal static class Fitter
{
    public const long AgreeMs = 1500; // neighbouring shifts this close count as the same shift
    private const long WindowMs = 15 * 60_000; // look for an anchor line this far either side of where it's expected
    private const long JoinGapMs = 1500; // two back-to-back cues this close may be one line split in two
    private const long WrongLineMs = 10_000; // a match this far off from both (agreeing) neighbours is the wrong copy of a line
    private const long BesideMs = 5000; // how far from where its note was matched a line beside it is looked for
    private const long WrongRatio = 4; // ... or, when the neighbours drift apart, this many times further off than that
    private const int NearMinWords = 2; // a one-word near line is never tried
    private const int AnywhereMinWords = 3; // a line looked for in the whole copy needs this many words
    private const int EnoughNotes = 8; // with this many notes to go by, one or two matches among many absences are chance
    private const long BeforeStartMs = 20_000; // a note moved back past a copy's start by this much isn't in it (a trimmed logo is shorter)
    private const long LongCutMs = 20 * 60_000; // few copies lack this much in one go; an incomplete subtitle file does
    private const long OrderSlackMs = 5000; // notes pinned to neighbouring lines may trade places by this much
    private const int LongOdds = 20; // a clock with this many times more subtitles behind it outweighs a line that disagrees
    private const long CueToleranceMs = 150;
    public const long MaxLeadMs = 1000;
    public const long WideLeadMs = 60_000; // a release may open with other logos
    private const long MaxStartsPerRef = 8;

    /// <summary>Same speed; film shown at PAL 25 fps; PAL slowed to film.</summary>
    public static readonly double[] Speeds = [1.0, 24000.0 / 25025, 25025.0 / 24000];

    private enum Hit
    {
        None,
        One,
        Many
    }

    /// <summary>Do two subtitle lines say the same thing? Tolerates splits, small rewordings and punctuation.</summary>
    public static bool Similar(string[] a, string[] b)
    {
        if (a.Length == 0 || b.Length == 0)
        {
            return false;
        }

        var (small, large) = a.Length <= b.Length ? (a, b) : (b, a);
        if (small.Length == large.Length && small.AsSpan().SequenceEqual(large))
        {
            return true;
        }

        if (small.Length < 3)
        {
            return false;
        }

        if (large.AsSpan().IndexOf(small) >= 0)
        {
            return true;
        }

        var common = 0;
        Span<bool> used = large.Length <= 256 ? stackalloc bool[large.Length] : new bool[large.Length];
        foreach (var w in small)
        {
            for (var i = 0; i < large.Length; i++)
            {
                if (!used[i] && large[i] == w)
                {
                    used[i] = true;
                    common++;
                    break;
                }
            }
        }

        return (small.Length >= 4 && common * 10 >= 9 * small.Length) || common * 20 >= 8 * (small.Length + large.Length);
    }

    public static bool CueOk(Cue c)
        => c.Text.Trim().Length > 0 && c.StartMs is >= 0 and <= Json.MaxExact && c.EndMs is >= 0 and <= Json.MaxExact && c.EndMs > c.StartMs;

    /// <summary>Only playable dialogue, in stable time order.</summary>
    public static List<Cue> FittingCues(IEnumerable<Cue>? cues) => (cues ?? []).Where(CueOk).OrderBy(c => c.StartMs).ToList();

    /// <summary>
    /// Fit a compiled track to this copy using its own dialogue. Notes whose scene may be missing from this copy are
    /// hidden, never shown on the wrong scene. When the dialogue says nothing (another language, say), a cut named by
    /// <paramref name="edition"/> or picked out by <paramref name="durationMs"/> still moves the notes. Dialogue that is
    /// still arriving is <paramref name="live"/>: its first line is all there is to go by.
    /// </summary>
    public static (Dictionary<string, object?> Track, FitReport Report) Sync(
        Dictionary<string, object?> track, IEnumerable<Cue>? dialogue, string? edition = null, long? durationMs = null, bool live = false)
    {
        var result = Json.Clone(track);
        var notes = Picker.InOrder(Picker.Notes(result));
        var cues = FittingCues(dialogue);
        Line[][] groups =
        [
            [.. cues.Select(c => new Line(c.StartMs, Text.Words(c.Text)))],
            [.. cues.Zip(cues.Skip(1)).Where(p => p.Second.StartMs - p.First.EndMs <= JoinGapMs)
                .Select(p => new Line(p.First.StartMs, Text.Words(p.First.Text + " " + p.Second.Text)))]
        ];
        var found = new SortedDictionary<int, (long Ref, long At)>(); // note index -> (time in the reference, time in this copy)
        var absent = new HashSet<int>(); // notes with near lines, none of which this copy has: their scene was cut
        var byNear = new HashSet<int>(); // notes matched by one of their near lines rather than their anchor
        var shortHits = new HashSet<int>();
        var anywhere = new HashSet<int>(); // notes matched only by looking through the whole copy
        var ambiguous = new SortedDictionary<int, List<(string[] Words, long Ref)>>();
        long last = 0; // the latest match's offset (copy time minus reference time), in note order
        for (var i = 0; i < notes.Count; i++)
        {
            var hasAnchor = notes[i].Obj("anchor").Str("text") != null;
            var lines = Anchors(notes[i]); // the anchor line, then the lines around it
            var noneSaid = false;
            // Look where the reference has each line; if none is there, where the copy has been running so far; then
            // anywhere in the copy, for lines of 3 words or more.
            foreach (var shift in last != 0 ? new long?[] { 0, last, null } : [0, null])
            {
                noneSaid = true;
                for (var j = 0; j < lines.Count; j++)
                {
                    var (words, refMs) = lines[j];
                    if (shift == null && words.Length < AnywhereMinWords)
                    {
                        continue;
                    }

                    var (kind, at) = Match(words, shift == null ? null : refMs + shift, groups);
                    // With just one fact, a small fragment of a nearby sentence has no independent evidence. Require
                    // most of that line or an exact split.
                    if (kind == Hit.One && notes.Count == 1 && (j > 0 || !hasAnchor) && words.Length >= 6)
                    {
                        var line = groups[0][FirstAt(cues, at)].Words;
                        if (Similar(words, line) && 3 * line.Length <= 2 * words.Length)
                        {
                            kind = Hit.Many;
                        }
                    }

                    if (kind == Hit.Many && found.Count == 0)
                    {
                        if (!ambiguous.TryGetValue(i, out var said))
                        {
                            ambiguous[i] = said = [];
                        }

                        said.Add((words, refMs));
                    }

                    noneSaid &= kind == Hit.None;
                    if (kind == Hit.One)
                    {
                        found[i] = (refMs, at);
                        if (shift == null)
                        {
                            anywhere.Add(i);
                        }

                        if (words.Length < AnywhereMinWords)
                        {
                            shortHits.Add(i);
                        }

                        last = at - refMs;
                        if (j > 0 || !hasAnchor)
                        {
                            byNear.Add(i);
                        }

                        break;
                    }
                }

                if (found.ContainsKey(i) || !noneSaid)
                {
                    break;
                }
            }

            if (lines.Count > 1 && !found.ContainsKey(i) && noneSaid)
            {
                absent.Add(i);
            }
        }

        // Speed: the candidate under which neighbouring matched lines jump least often (a jump is an added or cut
        // scene), then with the smallest overall spread.
        (int Jumps, long Spread, int Index) Fit(double speed)
        {
            var offs = found.Values.Select(f => f.At - (long)(f.Ref * speed)).ToList();
            return (offs.Zip(offs.Skip(1)).Count(p => Math.Abs(p.First - p.Second) > AgreeMs), offs.Max() - offs.Min(), Array.IndexOf(Speeds, speed));
        }

        foreach (var i in Strays(found, anywhere))
        {
            found.Remove(i);
            shortHits.Remove(i);
        }

        // A translation may preserve a name or number but none of the surrounding dialogue. A couple of isolated hits
        // cannot prove that nearly every other scene was cut.
        var few = found.Count <= 2 && found.Count * 4 <= notes.Count;
        var onlyShort = found.Count > 0 && shortHits.Count == found.Count;
        var uncertain = new HashSet<int>(shortHits.Union(absent));
        var timing = cues.Count > 0 && (few || uncertain.Count > 0) ? TimingFit(notes, cues, MaxLeadMs) : null;
        if (cues.Count > 0 && few && timing == null)
        {
            timing = TimingFit(notes, cues, WideLeadMs);
        }

        if (found.Count > 0 && timing != null)
        {
            // Mixed-language copies can retain entire lines as well as names. Require every long line to agree, unless
            // there are only one or two and the clock has far more subtitles behind it. With substantial text
            // evidence, also require a distinct aligned subtitle for each uncertain scene before trusting it.
            var t = timing;
            var conflicts = found.Where(f => Math.Abs(f.Value.At - (long)(f.Value.Ref * t.Speed) - t.Shift) > AgreeMs).Select(f => f.Key).ToHashSet();
            var verified = uncertain.All(i => notes[i].Obj("anchor").Get("cue_start_ms") is long r && CueTime(r) && t.Agreed.ContainsKey(r));
            var against = conflicts.Count(i => !shortHits.Contains(i));
            if (against > 0 && (!few || against * LongOdds > t.Count))
            {
                timing = null;
            }
            else if (!few && ((absent.Count == 0 && conflicts.Count == 0) || !verified))
            {
                timing = null;
            }
        }

        if (found.Count > 0 && timing != null)
        {
            found.Clear();
        }
        else if (onlyShort && absent.Count * 2 >= notes.Count)
        {
            // Preserve a consistent group of short lines on a real alternate cut. Otherwise unrelated names can hide
            // the rest of a partial translation.
            if (found.Count < 3 || Speeds.Min(sp => Fit(sp).Spread) > AgreeMs)
            {
                found.Clear();
            }
        }

        if (found.Count > 0 && timing == null)
        {
            // Only the notes these cues reach say anything
            var end = cues.Max(c => c.EndMs);
            var reached = Enumerable.Range(0, notes.Count).Where(i => notes[i].Long("start_ms") <= end).ToHashSet();
            if (reached.Count >= EnoughNotes)
            {
                // Another film's subtitles, or a translation, share a line or two by chance.
                if (found.Count <= 2 && found.Count * 4 <= reached.Count && absent.Count(reached.Contains) * 2 >= reached.Count)
                {
                    found.Clear();
                }

                // Fewer cues than the track has lines there: forced subtitles, or signs. A line they lack says nothing
                // about the scene, and one or two they have are too few to go by.
                var refs = notes.SelectMany(Anchors).Select(a => a.Ref).Where(ms => cues[0].StartMs <= ms && ms <= end).ToHashSet();
                if (cues.Count < refs.Count)
                {
                    absent.Clear();
                    if (found.Count <= 2)
                    {
                        found.Clear();
                    }
                }
            }
        }

        var speed = found.Count > 0 ? Speeds.MinBy(Fit) : timing?.Speed ?? 1.0;
        var offsets = new SortedDictionary<int, long>();
        foreach (var (i, (refMs, at)) in found)
        {
            offsets[i] = at - (long)(refMs * speed);
        }

        // A match that disagrees with both neighbours, while they agree with each other, found the wrong copy of a
        // repeated line: drop it, and the note borrows its neighbours' shift instead. The first and last matches have
        // a neighbour on one side only; when a near line found them, they are checked against the two next to them.
        var order = offsets.Keys.ToList();
        var triples = new List<(int P, int I, int Q)>();
        for (var k = 1; k + 1 < order.Count; k++)
        {
            triples.Add((order[k - 1], order[k], order[k + 1]));
        }

        if (order.Count >= 3)
        {
            triples.AddRange(new[] { (P: order[1], I: order[0], Q: order[2]), (P: order[^3], I: order[^1], Q: order[^2]) }.Where(t => byNear.Contains(t.I)));
        }

        bool Far((int P, int I, int Q) t)
        {
            var gap = Math.Max(WrongLineMs, WrongRatio * Math.Abs(offsets[t.P] - offsets[t.Q]));
            return Math.Abs(offsets[t.I] - offsets[t.P]) > gap && Math.Abs(offsets[t.I] - offsets[t.Q]) > gap;
        }

        foreach (var i in triples.Where(Far).Select(t => t.I).ToHashSet())
        {
            offsets.Remove(i);
        }

        offsets = Settled(notes, offsets, found, groups, speed);
        var matched = offsets.Keys.ToList();
        if (matched.Count > 0 && timing == null && !live)
        {
            // Another film's subtitles share a "Get out of here!" or three. A few matches out of many notes say nothing
            // about the timing when they are all over the place, are one line, or are two that need another speed to agree.
            var end = cues.Max(c => c.EndMs);
            var reached = notes.Count(n => n.Long("start_ms") <= end);
            var lines = matched.Select(i => found[i]).Distinct().Count();
            var apart = offsets.Values.Max() - offsets.Values.Min() > WrongLineMs;
            var chance = reached >= EnoughNotes && (lines == 1 || (lines == 2 && speed != 1));
            if (matched.Count <= 6 && matched.Count * 4 <= reached && (apart || chance))
            {
                offsets.Clear();
                matched.Clear();
                speed = 1.0;
            }
        }

        var uniform = matched.Count > 0 && offsets.Values.Max() - offsets.Values.Min() <= AgreeMs;
        // Last resort for an otherwise unverified clock. Never override a good match, infer a speed or lend this shift
        // to an unrelated scene.
        if (found.Count == 0 && timing == null)
        {
            foreach (var (i, lines) in ambiguous)
            {
                var shifts = new List<long>();
                foreach (var (words, refMs) in lines)
                {
                    if (OneSplitLine(words, cues, groups[0]) is { } at && Math.Abs(at - refMs) <= WindowMs)
                    {
                        shifts.Add(at - refMs);
                    }
                }

                if (shifts.Count > 0 && shifts.Max() - shifts.Min() <= AgreeMs && notes[i].Long("start_ms") + shifts[0] >= 0)
                {
                    offsets[i] = shifts[0];
                }
            }
        }

        if (cues.Count > 0 && offsets.Count == 0 && timing == null && Cuts.Pick(track, edition, durationMs) is { Map: not null })
        {
            return Cuts.Move(track, edition, durationMs);
        }

        var kept = new List<object?>();
        var placed = new List<Spot>();
        var hidden = new List<string>();
        for (var i = 0; i < notes.Count; i++)
        {
            var n = notes[i];
            long shift;
            string method;
            if (offsets.TryGetValue(i, out var own))
            {
                (shift, method) = (own, "anchor");
            }
            else if (matched.Count > 0 && absent.Contains(i) && !NothingCut(i, matched, offsets))
            {
                hidden.Add((string)n["id"]!); // the copy has the scenes around it, but not a word of this one
                continue;
            }
            else if (matched.Count > 0)
            {
                var k = matched.BinarySearch(i) is var at && at < 0 ? ~at : at;
                method = "neighbour";
                if (k > 0 && k < matched.Count && Math.Abs(offsets[matched[k - 1]] - offsets[matched[k]]) <= AgreeMs)
                {
                    shift = FloorDiv(offsets[matched[k - 1]] + offsets[matched[k]], 2);
                }
                else if ((k == 0 || k == matched.Count) && uniform)
                {
                    shift = offsets[matched[k == 0 ? 0 : k - 1]];
                }
                else
                {
                    hidden.Add((string)n["id"]!); // the shift changes around this note: a scene was added or cut here
                    continue;
                }
            }
            else if (timing != null)
            {
                shift = n.Obj("anchor").Get("cue_start_ms") is long r && timing.Agreed.TryGetValue(r, out var near) ? near : timing.Shift;
                method = "timing";
            }
            else
            {
                (shift, method) = (0, "scaled");
            }

            var reference = (long)(n.Long("start_ms") * speed);
            n["start_ms"] = Math.Max(0, reference + shift);
            n["duration_ms"] = Math.Max(1, (long)(n.Long("duration_ms") * speed));
            n["sync"] = new Dictionary<string, object?> { ["method"] = method };
            kept.Add(n);
            placed.Add(new Spot(reference, reference + shift, method == "anchor"));
        }

        if (matched.Count > 0 && Misplaced(placed) is { Count: > 0 } wrong)
        {
            var gone = wrong.Select(k => (string)((Dictionary<string, object?>)kept[k]!)["id"]!).Concat(hidden).ToHashSet();
            kept.RemoveAll(n => gone.Contains((string)((Dictionary<string, object?>)n!)["id"]!));
            hidden = notes.Select(n => (string)n["id"]!).Where(gone.Contains).ToList();
        }

        result["notes"] = kept;
        if (cues.Count > 0)
        {
            result["reference"] = new Dictionary<string, object?>(result.Obj("reference")) { ["runtime_ms"] = cues.Max(c => c.EndMs) };
            result.Remove("editions"); // its maps start from the reference's clock, which these times no longer are on
        }

        return (result, new FitReport(kept.Count, offsets.Count, hidden, Math.Round(speed, 4), timing?.Count));
    }

    /// <summary>
    /// Which of the placed notes can't be where the fit put them (SPEC 6.3 step 8). An incomplete subtitle file, or one
    /// of the film's second half only, misleads the fit in two ways: notes from before the copy's start pile up at 0,
    /// and a line said twice stands in for one the file no longer has.
    /// </summary>
    private static HashSet<int> Misplaced(List<Spot> placed)
    {
        var wrong = Enumerable.Range(0, placed.Count).Where(k => placed[k].At <= 0 && -placed[k].Shift >= BeforeStartMs).ToHashSet();

        // On either side of a leap back that no ordinary cut makes, the larger part is the copy; but a copy that really
        // lacks a long stretch goes on after it, in order and with several notes at lines of their own.
        var parts = new List<List<int>>();
        for (var k = 0; k < placed.Count; k++)
        {
            if (wrong.Contains(k))
            {
                continue;
            }

            if (parts.Count == 0 || placed[k].Shift - placed[parts[^1][^1]].Shift < -LongCutMs)
            {
                parts.Add([]);
            }

            parts[^1].Add(k);
        }

        var joined = new List<List<int>>();
        foreach (var part in parts)
        {
            var ends = joined.Count > 0 ? joined[^1].Where(k => placed[k].Own).TakeLast(3).Select(k => placed[k].At).Order().ToList() : [];
            var starts = part.Where(k => placed[k].Own).Take(3).Select(k => placed[k].At).Order().ToList();
            if (ends.Count == 3 && starts.Count == 3 && starts[1] > ends[1])
            {
                joined[^1].AddRange(part);
            }
            else
            {
                joined.Add(part);
            }
        }

        var main = joined.MaxBy(p => p.Count) ?? [];
        wrong.UnionWith(joined.Where(p => p != main).SelectMany(p => p));

        // What remains keeps the film's order: the longest run that does stays, and a note clearly on the wrong side of
        // the ones around it goes. Of runs of one length, the one whose shift changes least from note to note.
        var endsAt = new List<long>(); // the lowest time a run of each length can end at
        var byLength = new List<List<int>>(); // the notes that end one, in note order
        var length = new Dictionary<int, int>();
        foreach (var k in main)
        {
            var n = endsAt.FindIndex(e => e > placed[k].At);
            if (n < 0)
            {
                n = endsAt.Count;
                endsAt.Add(0);
                byLength.Add([]);
            }

            (length[k], endsAt[n]) = (n, placed[k].At);
            byLength[n].Add(k);
        }

        // How much the shift changes to a note from the one before it in its run, and that one
        (long Change, int? Before) Earlier(int k) => length[k] == 0 ? (0, null)
            : byLength[length[k] - 1].Where(j => j < k && placed[j].At <= placed[k].At).Select(j => (Math.Abs(placed[k].Shift - placed[j].Shift), (int?)j)).MinBy(x => x.Item1);

        var run = new HashSet<int>();
        for (int? k = byLength.Count > 0 ? byLength[^1].MinBy(k => Earlier(k).Change) : null; k is { } one; k = Earlier(one).Before)
        {
            run.Add(one);
        }

        long? before = null;
        var waiting = new List<int>();
        foreach (var k in main)
        {
            if (run.Contains(k))
            {
                before = placed[k].At;
                wrong.UnionWith(waiting.Where(j => placed[j].At > before + OrderSlackMs));
                waiting.Clear();
            }
            else if (placed[k].At < before - OrderSlackMs)
            {
                wrong.Add(k);
            }
            else
            {
                waiting.Add(k);
            }
        }

        return wrong;
    }

    public static bool CueTime(object? v) => v is long and >= 0 and <= Json.MaxExact;

    public static long FloorDiv(long a, long b) => a / b - (a % b != 0 && (a < 0) != (b < 0) ? 1 : 0);

    /// <summary>The first cue starting at or after a time.</summary>
    private static int FirstAt(List<Cue> cues, long ms) => Bisect(cues.Count, i => cues[i].StartMs < ms);

    /// <summary>The first index a sorted list no longer goes before.</summary>
    private static int Bisect(int count, Func<int, bool> before)
    {
        int lo = 0, hi = count;
        while (lo < hi)
        {
            var mid = (lo + hi) / 2;
            if (before(mid))
            {
                lo = mid + 1;
            }
            else
            {
                hi = mid;
            }
        }

        return lo;
    }

    private static List<(string[] Words, long Ref)> Anchors(Dictionary<string, object?> note)
    {
        var a = note.Obj("anchor");
        var result = new List<(string[], long)>();
        if (a.Str("text") is { } text)
        {
            result.Add((Text.Words(text), CueTime(a.Get("cue_start_ms")) ? a.Long("cue_start_ms") : note.Long("start_ms")));
        }

        // A one-word near line ("No!", "Ryan.") is said all through a film and can only match exactly, so finding it
        // once nearby proves nothing: it is skipped.
        foreach (var x in a.Arr("near").OfType<Dictionary<string, object?>>())
        {
            if (x.Str("text") is { } near && CueTime(x.Get("cue_start_ms")) && Text.Words(near) is { Length: >= NearMinWords } words)
            {
                result.Add((words, x.Long("cue_start_ms")));
            }
        }

        return result;
    }

    /// <summary>
    /// Two releases break the same speech into subtitles differently, so a note's line can turn up as the second half of
    /// a cue, or behind another line in one: matched, but seconds from its words. A match on its own like that, while the
    /// lines beside it or the notes around it agree on another offset, takes theirs.
    /// </summary>
    private static SortedDictionary<int, long> Settled(
        List<Dictionary<string, object?>> notes, SortedDictionary<int, long> offsets, SortedDictionary<int, (long Ref, long At)> found, Line[][] groups, double speed)
    {
        var order = offsets.Keys.ToList();
        var settled = new SortedDictionary<int, long>(offsets);
        for (var k = 0; k < order.Count; k++)
        {
            var (i, own) = (order[k], offsets[order[k]]);
            var lines = Beside(i);
            if (lines.Count(o => Math.Abs(o - own) <= CueToleranceMs) >= 2)
            {
                continue; // a line beside it says the same
            }

            var others = lines.Where(o => Math.Abs(o - own) > 2 * CueToleranceMs).ToList();
            if (others.Count >= 2 && others.Max() - others.Min() <= CueToleranceMs)
            {
                settled[i] = FloorDiv(others.Min() + others.Max(), 2);
                continue;
            }

            List<long> before = Around(i, order.Take(k).Reverse()), after = Around(i, order.Skip(k + 1));
            List<long> near = [.. before.Concat(after).Order()];
            if (near.Count == 0 || near.Any(o => Math.Abs(o - own) <= 2 * CueToleranceMs))
            {
                continue;
            }

            var middle = near[near.Count / 2];
            int Agree(List<long> side) => side.Count(o => Math.Abs(o - middle) <= CueToleranceMs);
            if (Agree(before) >= 1 && Agree(after) >= 1 && Agree(near) >= 3)
            {
                settled[i] = middle;
            }
        }

        return settled;

        List<long> Beside(int i)
        {
            var at = new List<long>();
            foreach (var (words, refMs) in Anchors(notes[i]).DistinctBy(a => a.Ref))
            {
                var start = (long)(refMs * speed);
                foreach (var group in groups)
                {
                    var hits = group.Where(l => Math.Abs(l.StartMs - start - offsets[i]) <= BesideMs && Similar(words, l.Words)).Select(l => l.StartMs).ToList();
                    if (hits.Count > 0)
                    {
                        if (hits.Max() - hits.Min() <= AgreeMs)
                        {
                            at.Add(hits.Min() - start);
                        }

                        break;
                    }
                }
            }

            return at;
        }

        // Two notes on one line are one piece of evidence
        List<long> Around(int i, IEnumerable<int> side)
        {
            var seen = new HashSet<(long, long)> { found[i] };
            return side.Where(j => seen.Add(found[j])).Take(3).Select(j => offsets[j]).ToList();
        }
    }

    /// <summary>
    /// Where this copy says a line, within 15 minutes of <paramref name="expected"/> (anywhere when null): single cues
    /// first, then joined pairs. Said in several places it can't pin a moment. Cues that all start within AgreeMs are
    /// one place, the first of them: a line split over two cues, or a file that has every cue twice.
    /// </summary>
    private static (Hit Kind, long At) Match(string[] words, long? expected, Line[][] groups)
    {
        foreach (var group in groups)
        {
            long first = long.MaxValue, final = long.MinValue;
            foreach (var line in group)
            {
                if ((expected is { } e && Math.Abs(line.StartMs - e) > WindowMs) || !Similar(words, line.Words))
                {
                    continue;
                }

                first = Math.Min(first, line.StartMs);
                final = Math.Max(final, line.StartMs);
                if (final - first > AgreeMs)
                {
                    return (Hit.Many, 0);
                }
            }

            if (final != long.MinValue)
            {
                return (Hit.One, first);
            }
        }

        return (Hit.None, 0);
    }

    /// <summary>Resolve competing fragments only if they form one complete, consecutive line in the whole film.</summary>
    private static long? OneSplitLine(string[] words, List<Cue> cues, Line[] singles)
    {
        if (words.Length < 6 || words.Distinct().Count() < 4)
        {
            return null;
        }

        var hits = new List<long>();
        foreach (var line in singles)
        {
            if (Similar(words, line.Words))
            {
                hits.Add(line.StartMs);
                if (hits.Count > 3)
                {
                    return null;
                }
            }
        }

        if (hits.Count == 0 || hits.Distinct().Count() != hits.Count)
        {
            return null;
        }

        hits.Sort();
        var i = FirstAt(cues, hits[0]);
        var runs = new List<(int From, int Count)>();
        if (hits.Count == 1)
        {
            // A one- or two-word fragment does not count as a match by itself.
            runs.Add((Math.Max(0, i - 1), i + 1 - Math.Max(0, i - 1)));
            runs.Add((i, Math.Min(2, cues.Count - i)));
        }
        else
        {
            if (i + hits.Count > cues.Count || !cues.GetRange(i, hits.Count).Select(c => c.StartMs).SequenceEqual(hits))
            {
                return null;
            }

            runs.Add((i, hits.Count));
        }

        var complete = new List<long>();
        foreach (var (from, count) in runs)
        {
            var run = cues.GetRange(from, count);
            if (run[^1].StartMs - run[0].StartMs > WrongLineMs
                || run.Zip(run.Skip(1)).Any(p => p.Second.StartMs - p.First.EndMs is < 0 or > JoinGapMs))
            {
                continue;
            }

            var fragments = singles.AsSpan(from, count).ToArray().Select(l => l.Words).ToList();
            if (fragments.Any(f => !f.SequenceEqual(fragments[0])) && fragments.SelectMany(f => f).SequenceEqual(words))
            {
                complete.Add(run[0].StartMs);
            }
        }

        return complete.Count == 1 ? complete[0] : null;
    }

    /// <summary>Use sorted (offset, reference time) votes to find a common subtitle lead-in.</summary>
    private static (long Shift, Dictionary<long, long> Agreed) ClockAlignment(double speed, List<(long Delta, long Ref)> votes)
    {
        if (votes.Count == 0)
        {
            return (0, []);
        }

        // Slide a 300 ms window over the offsets, counting each reference once. Prefer the tighter group on a tie.
        var counts = new Dictionary<long, int>();
        var left = 0;
        (int Count, long Tight) best = (0, 0);
        long center = 0;
        foreach (var (delta, refMs) in votes)
        {
            counts[refMs] = counts.GetValueOrDefault(refMs) + 1;
            while (delta - votes[left].Delta > 2 * CueToleranceMs)
            {
                var old = votes[left++].Ref;
                if (--counts[old] == 0)
                {
                    counts.Remove(old);
                }
            }

            var low = votes[left].Delta;
            (int Count, long Tight) rank = (counts.Count, low - delta);
            if (rank.CompareTo(best) > 0)
            {
                best = rank;
                center = FloorDiv(low + delta, 2);
            }
        }

        Dictionary<long, (long Distance, long Delta)> Nearest(long target)
        {
            var hits = new Dictionary<long, (long, long)>();
            for (var i = Bisect(votes.Count, k => votes[k].Delta < target - CueToleranceMs);
                 i < votes.Count && votes[i].Delta <= target + CueToleranceMs; i++)
            {
                var choice = (Math.Abs(votes[i].Delta - target), votes[i].Delta);
                if (!hits.TryGetValue(votes[i].Ref, out var had) || choice.CompareTo(had) < 0)
                {
                    hits[votes[i].Ref] = choice;
                }
            }

            return hits;
        }

        // Match again around the median so closely spaced lines keep their own cues. If two references claim one cue,
        // give it to the closest one.
        var rough = Nearest(center).Values.Select(v => v.Delta).Order().ToList();
        var shift = rough[rough.Count / 2];
        var aligned = new Dictionary<long, (long Distance, long Ref, long Delta)>();
        foreach (var (refMs, (distance, delta)) in Nearest(shift))
        {
            var at = (long)(refMs * speed) + delta;
            var choice = (distance, refMs, delta);
            if (!aligned.TryGetValue(at, out var had) || choice.CompareTo(had) < 0)
            {
                aligned[at] = choice;
            }
        }

        return (shift, aligned.Values.ToDictionary(a => a.Ref, a => a.Delta));
    }

    /// <summary>
    /// Translated dialogue can keep the same cue boundaries. Require a clear, widely supported clock before changing
    /// speed or applying a small offset. Never infer speed from end credits.
    /// </summary>
    internal static Clock? TimingFit(List<Dictionary<string, object?>> notes, List<Cue> cues, long maxLead)
    {
        var anchors = notes.ConvertAll(n => n.Obj("anchor"));
        var refs = anchors.SelectMany(a => a.Arr("near").Prepend(a)).OfType<Dictionary<string, object?>>()
            .Select(l => l.Get("cue_start_ms")).Where(CueTime).Select(v => (long)v!).ToHashSet();
        var starts = cues.Select(c => c.StartMs).Distinct().Order().ToList();
        if (refs.Count < 8 || starts.Count < 8)
        {
            return null;
        }

        (Clock Clock, int Rival) Score(double speed)
        {
            // The nearest cue before correcting the lead-in may belong to a different line. Consider all plausible
            // starts, but bound the work for unusually dense feeds.
            var votes = new List<(long Delta, long Ref)>();
            foreach (var r in refs)
            {
                var b = (long)(r * speed);
                var lo = Bisect(starts.Count, i => starts[i] < b - maxLead);
                var hi = Bisect(starts.Count, i => starts[i] <= b + maxLead);
                if (hi - lo <= MaxStartsPerRef * (maxLead / MaxLeadMs))
                {
                    for (var i = lo; i < hi; i++)
                    {
                        votes.Add((starts[i] - b, r));
                    }
                }
            }

            votes.Sort();
            var (shift, agreed) = ClockAlignment(speed, votes);
            var rival = ClockAlignment(speed, votes.Where(v => Math.Abs(v.Delta - shift) > CueToleranceMs).ToList()).Agreed.Count;
            return (new Clock(speed, shift, agreed, agreed.Count), rival);
        }

        var scores = Speeds.Select(Score).OrderByDescending(s => s.Clock.Count).ToList();
        var (clock, rival) = scores[0];
        if (clock.Count < 8 || clock.Count * 4 < refs.Count * 3 || clock.Count < 2 * Math.Max(rival, scores[1].Clock.Count))
        {
            return null;
        }

        var primary = anchors.Select(a => a.Get("cue_start_ms")).Where(CueTime).Select(v => (long)v!).Distinct().Order().ToList();
        var spread = primary.Where(clock.Agreed.ContainsKey).ToList();
        if (spread.Count < 3 || spread.Count * 4 < primary.Count * 3 || spread[^1] - spread[0] < 120_000)
        {
            return null;
        }

        if ((spread[^1] - spread[0]) * 5 < (primary[^1] - primary[0]) * 4)
        {
            return null; // a partial subtitle feed or a changed cut cannot establish the missing end
        }

        // One chance match at the far end of an edit can pass the span test. Check at least half the primary lines in
        // each outer quarter when there are enough to distinguish a changed scene from one missing line.
        var quarter = (primary.Count + 3) / 4;
        return quarter >= 3 && (primary.Take(quarter).Count(clock.Agreed.ContainsKey) * 2 < quarter
                || primary.TakeLast(quarter).Count(clock.Agreed.ContainsKey) * 2 < quarter)
            ? null
            : clock;
    }

    /// <summary>
    /// Do the two matches before note i and the two after it share one shift? Then no time was lost between them: the
    /// scene is there and only its words are missing (a foreign language the subtitles leave untranslated).
    /// </summary>
    private static bool NothingCut(int i, List<int> matched, SortedDictionary<int, long> offsets)
    {
        var k = Bisect(matched.Count, m => matched[m] < i);
        if (k < 2 || k > matched.Count - 2)
        {
            return false;
        }

        var near = matched.GetRange(k - 2, 4).ConvertAll(j => offsets[j]);
        return near.Max() - near.Min() <= AgreeMs;
    }

    /// <summary>
    /// Matches found only by looking through the whole copy that the matches around them don't bear out: a line said
    /// again elsewhere.
    /// </summary>
    private static List<int> Strays(SortedDictionary<int, (long Ref, long At)> found, HashSet<int> anywhere)
    {
        var order = found.Keys.ToList();
        var usual = order.Where(i => !anywhere.Contains(i)).ToList();
        var strays = new List<int>();
        for (var k = 0; k < order.Count; k++)
        {
            var i = order[k];
            if (!anywhere.Contains(i) || order.Count < 2)
            {
                continue;
            }

            var (refMs, at) = found[i];
            // The next match on either side that isn't this same line has to run at about the same offset
            var sides = new[] { order.Take(k).Reverse(), order.Skip(k + 1) }
                .Select(side => side.Select(j => found[j]).Where(f => f != (refMs, at)).Take(1)).SelectMany(s => s).ToList();
            if (!sides.Any(s => Speeds.Any(sp => Math.Abs(at - (long)(refMs * sp) - (s.At - (long)(s.Ref * sp))) <= WrongLineMs)))
            {
                strays.Add(i);
                continue;
            }

            // and most of the three ordinary matches on each side have to come in the same order in both
            var p = Bisect(usual.Count, m => usual[m] < i);
            var near = usual.Skip(Math.Max(0, p - 3)).Take(p + 3 - Math.Max(0, p - 3)).Select(j => found[j]).ToList();
            if (2 * near.Count(n => (n.Ref < refMs) != (n.At < at) && n.Ref != refMs && n.At != at && Math.Abs(n.At - at) > WrongLineMs) > near.Count)
            {
                strays.Add(i);
            }
        }

        return strays;
    }

    private readonly record struct Line(long StartMs, string[] Words);

    /// <summary>A placed note: its time in the reference at this copy's speed, in this copy, and whether a line of its own put it there.</summary>
    private readonly record struct Spot(long Ref, long At, bool Own)
    {
        public long Shift => At - Ref;
    }

    internal sealed record Clock(double Speed, long Shift, Dictionary<long, long> Agreed, int Count);
}
