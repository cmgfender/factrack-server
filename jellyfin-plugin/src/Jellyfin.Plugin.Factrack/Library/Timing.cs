namespace Jellyfin.Plugin.Factrack.Library;

/// <summary>
/// A subtitle file next to a video is often from another release: the same words at other times. The video's own
/// subtitles show when each line really appears, even when they are pictures nothing here can read, so the file's
/// times are checked against them and moved to match. As the Factrack server does.
/// </summary>
internal sealed class Timing
{
    private const long WindowMs = 300; // a file line and a video line this close together are the same line
    private const long SearchMs = 5 * 60_000; // the largest difference looked for
    private const double MinShare = 0.15; // at least this share of the file's lines must meet a video line ...
    private const double OverChance = 2.0; // ... and at least this many times as many as would by chance
    private const double StandsOut = 8.0; // and the difference they agree on must stand this far above the others
    private const long SegmentMs = 3 * 60_000; // the difference may change slowly: it is measured every few minutes
    private const long DriftMs = 4_000; // how far from the straight line it may wander
    private const double IgnoreMs = 400; // closer than this everywhere: leave the file as it is

    private Timing(double shift, double rate, List<(long At, long Left)> points)
    {
        Shift = shift;
        Rate = rate;
        Points = points;
    }

    public double Shift { get; }

    public double Rate { get; }

    public List<(long At, long Left)> Points { get; }

    /// <summary>How to move the file's times to the video's, or null when they can't be lined up.</summary>
    public static Timing? Fit(IEnumerable<long> fileTimes, IEnumerable<long> videoTimes)
    {
        List<long> file = [.. fileTimes.Order()], video = [.. videoTimes.Order()];
        if (file.Count < 20 || video.Count < 20)
        {
            return null;
        }

        var bins = new Dictionary<long, int>();
        foreach (var c in file) // every difference between a file line and a nearby video line; the true one repeats
        {
            foreach (var r in Between(video, c - SearchMs, c + SearchMs))
            {
                var bin = Format.Fitter.FloorDiv(r - c, 200);
                bins[bin] = bins.GetValueOrDefault(bin) + 1;
            }
        }

        if (bins.Count == 0)
        {
            return null;
        }

        var best = bins.Keys.MaxBy(k => bins[k] + bins.GetValueOrDefault(k - 1) + bins.GetValueOrDefault(k + 1));
        double shift = (best * 200) + 100, rate = 1;
        foreach (var window in new[] { 2000, 1000 }) // a straight line through the matches, tighter each time
        {
            double s = shift, k = rate;
            var pairs = Pairs(file, video, c => s + (k * c), window);
            if (pairs.Count < 10)
            {
                return null;
            }

            double mx = pairs.Sum(p => (double)p.File) / pairs.Count, my = pairs.Sum(p => (double)p.Video) / pairs.Count;
            var spread = pairs.Sum(p => (p.File - mx) * (p.File - mx));
            rate = spread > 0 ? pairs.Sum(p => (p.File - mx) * (p.Video - my)) / spread : 1;
            if (rate is <= 0.9 or >= 1.1) // 25 vs 23.976 fps is 4%; anything further is not the same title
            {
                return null;
            }

            shift = my - (rate * mx);
        }

        // Then what is left over every few minutes, so a difference that drifts or jumps is followed
        var points = new List<(long, long)>();
        for (long start = 0; start <= file[^1]; start += SegmentMs)
        {
            var left = file.Where(c => start <= c && c < start + SegmentMs).Select(c => shift + (rate * c))
                .SelectMany(want => Between(video, want - DriftMs, want + DriftMs).Select(r => r - want)).ToList();
            var near = new Dictionary<long, int>();
            foreach (var x in left)
            {
                var bin = (long)Math.Floor(x / 100);
                near[bin] = near.GetValueOrDefault(bin) + 1;
            }

            if (near.Count == 0)
            {
                continue;
            }

            var top = near.Keys.MaxBy(k => Enumerable.Range(-2, 5).Sum(j => near.GetValueOrDefault(k + j)));
            var close = left.Where(x => Math.Abs(x - ((top * 100) + 50)) <= 300).Order().ToList();
            if (close.Count >= 5)
            {
                var middle = close.Count % 2 == 1 ? close[close.Count / 2] : (close[(close.Count / 2) - 1] + close[close.Count / 2]) / 2;
                points.Add((start + (SegmentMs / 2), (long)Math.Round(middle)));
            }
        }

        var fit = new Timing(Math.Round(shift, 1), rate, points.Count > 0 ? points : [(0, 0)]);
        var matched = (double)Pairs(file, video, c => c + fit.MovedBy(c), WindowMs).Count / file.Count;
        var chance = Math.Min(1.0, 2.0 * WindowMs * video.Count / Math.Max(1, video[^1] - video[0]));
        // How far the straight line's matches stand above chance: unrelated files reach about 4, a real pair far more
        var expected = file.Count * chance;
        var onLine = Pairs(file, video, c => shift + (rate * c), WindowMs).Count;
        return matched < Math.Max(MinShare, OverChance * chance) || (onLine - expected) / Math.Sqrt(Math.Max(1.0, expected * (1 - chance))) < StandsOut
            ? null
            : fit;
    }

    /// <summary>The difference to add to a time in the file.</summary>
    public double MovedBy(double t)
    {
        var line = Shift + ((Rate - 1) * t);
        if (t <= Points[0].At)
        {
            return line + Points[0].Left;
        }

        for (var i = 1; i < Points.Count; i++)
        {
            var (from, to) = (Points[i - 1], Points[i]);
            if (t <= to.At)
            {
                return line + from.Left + ((to.Left - from.Left) * (t - from.At) / (to.At - from.At));
            }
        }

        return line + Points[^1].Left;
    }

    /// <summary>Is the file close enough everywhere to use as it is?</summary>
    public bool Negligible(long lastMs) => Points.Select(p => (double)p.At).Append(0).Append(lastMs).All(t => Math.Abs(MovedBy(t)) < IgnoreMs);

    private static List<(long File, long Video)> Pairs(List<long> file, List<long> video, Func<long, double> at, long window)
    {
        var pairs = new List<(long, long)>();
        foreach (var c in file)
        {
            var want = at(c);
            var i = First(video, want);
            var near = i == 0 ? video[0] : i == video.Count || Math.Abs(video[i - 1] - want) <= Math.Abs(video[i] - want) ? video[i - 1] : video[i];
            if (Math.Abs(near - want) <= window)
            {
                pairs.Add((c, near));
            }
        }

        return pairs;
    }

    private static IEnumerable<long> Between(List<long> sorted, double from, double to)
    {
        for (var i = First(sorted, from); i < sorted.Count && sorted[i] <= to; i++)
        {
            yield return sorted[i];
        }
    }

    private static int First(List<long> sorted, double from)
    {
        int lo = 0, hi = sorted.Count;
        while (lo < hi)
        {
            var mid = (lo + hi) / 2;
            (lo, hi) = sorted[mid] < from ? (mid + 1, hi) : (lo, mid);
        }

        return lo;
    }
}
