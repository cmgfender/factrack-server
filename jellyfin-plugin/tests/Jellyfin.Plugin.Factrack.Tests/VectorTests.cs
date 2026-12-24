using System.Text;
using Jellyfin.Plugin.Factrack.Format;
using Map = System.Collections.Generic.Dictionary<string, object?>;

namespace Jellyfin.Plugin.Factrack.Tests;

/// <summary>
/// The Factrack format's own test suite: cmgfender/factrack tests/vectors, read from FACTRACK_VECTORS or from a
/// checkout beside this repository. Every result must match exactly: the same millisecond, the same bytes.
/// </summary>
public class VectorTests
{
    private static readonly string _root = Root();

    [Fact]
    public void Compile()
    {
        foreach (var (name, v) in Files("compile"))
        {
            foreach (var (key, want) in v.Obj("expected"))
            {
                var (pick, lang) = (key.Split('.')[0].Split('-'), key.Split('.')[1]);
                Same(want, Picker.Compile(v.Obj("bundle"), pick[0], pick[1], lang), $"{name} {key}");
            }
        }
    }

    [Fact]
    public void CompileOptions()
    {
        foreach (var c in Cases("compile-options.json"))
        {
            var a = c.Obj("args");
            Same(c["expected"], Picker.Compile(c.Obj("bundle"), a.Str("set")!, a.Str("level")!, a.Str("lang")!,
                a.Arr("categories").Cast<string>().ToList(), a.Get("spoilers") is not false), "compile-options");
        }
    }

    [Fact]
    public void Sync()
    {
        foreach (var (name, v) in Files("sync"))
        {
            var (track, report) = Fitter.Sync(v.Obj("track"), Subtitles.Parse(v.Str("dialogue_srt")!));
            Same(v["expected"], new Map { ["track"] = track, ["stats"] = Stats(report) }, name);
        }
    }

    [Fact]
    public void Fit()
    {
        var v = Load("fit.json");
        foreach (var c in v.Arr("sync").Cast<Map>())
        {
            var (track, report) = Fitter.Sync(c.Obj("track"), Cues(c["cues"]), c.Str("edition"), c.Get("duration_ms") as long?);
            Same(c["expected"], new Map { ["track"] = track, ["stats"] = Stats(report) }, c.Str("name")!);
        }

        foreach (var c in v.Arr("merge_bundles").Cast<Map>())
        {
            Same(c["expected"], Merger.Two(c.Obj("own"), c.Obj("community"), Cues(c["cues"])), c.Str("name")!);
        }

        foreach (var c in v.Arr("merge_all").Cast<Map>())
        {
            Same(c["expected"], Merger.All(c.Arr("bundles").Select(b => b as Map), Cues(c["cues"])), c.Str("name")!);
        }

        foreach (var c in v.Arr("fitting_cues").Cast<Map>())
        {
            Same(c["expected"], Fitter.FittingCues(Cues(c["cues"])).ConvertAll(q => FromCue(q, Json.Dict(c.Arr("expected").FirstOrDefault()).ContainsKey("lines"))), c.Str("name")!);
        }

        foreach (var c in v.Arr("combined").Cast<Map>())
        {
            Assert.Equal(c.Str("expected_srt"), Renderer.ToCombinedSrt(c.Obj("track"), Cues(c["cues"])));
        }

        foreach (var c in v.Arr("session").Cast<Map>())
        {
            Same(c["expected"], Session(c, c.Arr("feeds").Select(Cues)), c.Str("name")!);
        }
    }

    [Fact]
    public void Sessions()
    {
        foreach (var (name, v) in Files("session"))
        {
            Same(v["expected"], Session(v, v.Arr("feeds").Select(f => Subtitles.Parse((string)f!, v.Long("ts_zero")))), name);
        }
    }

    [Fact]
    public void Cut()
    {
        foreach (var c in Cases("cut.json"))
        {
            var (track, report) = Cuts.Move(c.Obj("track"), c.Str("edition"), c.Get("duration_ms") as long?);
            Same(c["expected"], new Map { ["track"] = track, ["stats"] = Stats(report) }, c.Str("name")!);
        }
    }

    [Fact]
    public void Merge()
    {
        var v = Load("merge.json");
        List<Cue> Srt(Map c) => c.Str("srt") is { } s ? Subtitles.Parse(s) : [];
        foreach (var c in v.Arr("merge_all").Cast<Map>())
        {
            Same(c["expected"], Merger.All(c.Arr("bundles").Select(b => b as Map), Srt(c)), c.Str("name")!);
        }

        foreach (var c in v.Arr("merge_bundles").Cast<Map>())
        {
            Same(c["expected"], Merger.Two(c.Obj("own"), c.Obj("community"), Srt(c)), c.Str("name")!);
        }
    }

    [Fact]
    public void ParseTimestampMap()
    {
        foreach (var c in Cases("parse-timestamp-map.json"))
        {
            Same(c["expected"], Subtitles.Parse((string)c["text"]!, c.Long("ts_zero")).ConvertAll(q => FromCue(q, true)), (string)c["text"]!);
        }
    }

    [Fact]
    public void Render()
    {
        foreach (var (name, track) in Files("render"))
        {
            var file = Path.Combine(_root, "render", name);
            Assert.Equal(File.ReadAllText(file + ".srt"), Renderer.ToSrt(track));
            Assert.Equal(File.ReadAllText(file + ".vtt"), Renderer.ToVtt(track));
        }
    }

    [Fact]
    public void RenderCombined()
    {
        foreach (var (_, v) in Files("render-combined"))
        {
            var cues = Subtitles.Parse((string)v["dialogue_srt"]!);
            Assert.Equal(v.Get("expected_srt"), Renderer.ToCombinedSrt(v.Obj("track"), cues));
            Assert.Equal(v.Get("expected_srt_no_italic"), Renderer.ToCombinedSrt(v.Obj("track"), cues, italic: false));
        }
    }

    [Fact]
    public void Identify()
    {
        foreach (var c in Cases("identify.json"))
        {
            var i = Identifier.Identify((string)c["path"]!, c.Get("nfo") as string, c.Get("show_nfo") as string);
            Same(c["expected"], new Map
            {
                ["kind"] = i.Kind, ["key"] = i.Key, ["ids"] = i.Ids.ToDictionary(p => p.Key, p => (object?)p.Value), ["title"] = i.Title,
                ["year"] = (long?)i.Year, ["season"] = (long?)i.Season, ["episode"] = (long?)i.Episode, ["by"] = i.By
            }, (string)c["path"]!);
        }
    }

    internal static List<Cue> Cues(object? value)
        => Json.List(value).OfType<Map>().Where(c => c.Get("text") is string && c.Get("start_ms") is long && c.Get("end_ms") is long)
            .Select(c => new Cue(c.Long("start_ms"), c.Long("end_ms"), (string)c["text"]!, c.Arr("lines").OfType<string>().ToList())).ToList();

    internal static Map Stats(FitReport r)
    {
        var stats = new Map
        {
            ["notes"] = (long)r.Notes, ["anchored"] = (long)r.Anchored, ["hidden"] = r.Hidden.ConvertAll(h => (object?)h), ["speed"] = r.Speed
        };
        if (r.TimingMatches is { } t)
        {
            stats["timing_matches"] = (long)t;
        }

        if (r.ByCut)
        {
            stats["edition"] = r.Edition;
        }

        return stats;
    }

    internal static string? Difference(object? want, object? got, string at = "$") => (want, got) switch
    {
        (Map a, Map b) => a.Keys.Union(b.Keys).Select(k => a.ContainsKey(k) && b.ContainsKey(k) ? Difference(a[k], b[k], $"{at}.{k}") : $"{at}.{k} only on one side").FirstOrDefault(d => d != null),
        (List<object?> a, List<object?> b) => a.Count != b.Count ? $"{at}: {a.Count} items, got {b.Count}" : a.Select((x, i) => Difference(x, b[i], $"{at}[{i}]")).FirstOrDefault(d => d != null),
        (long or double, long or double) when Convert.ToDouble(want) == Convert.ToDouble(got) => null,
        _ => Equals(want, got) ? null : $"{at}: {want ?? "null"}, got {got ?? "null"}"
    };

    private static object FromCue(Cue q, bool lines)
    {
        var c = new Map { ["start_ms"] = q.StartMs, ["end_ms"] = q.EndMs, ["text"] = q.Text };
        if (lines)
        {
            c["lines"] = q.Lines.Select(l => (object?)l).ToList();
        }

        return c;
    }

    // SPEC 6.5: everything a player hears so far, fitted again. The plugin always has the whole file, so this lives here.
    private static List<object?> Session(Map v, IEnumerable<List<Cue>> feeds)
    {
        var (edition, duration) = (v.Str("edition"), v.Get("duration_ms") as long?);
        var track = v.Obj("track");
        var before = edition != null || duration != null ? Cuts.Move(track, edition, duration).Track : track;
        var states = new List<object?> { new Map { ["track"] = before, ["fitted"] = false, ["stats"] = null } };
        var heard = new List<Cue>();
        foreach (var feed in feeds)
        {
            heard = heard.Concat(feed.Where(Fitter.CueOk)).DistinctBy(c => (c.StartMs, c.EndMs, c.Text)).OrderBy(c => c.StartMs).ThenBy(c => c.EndMs).ToList();
            if (heard.Count == 0)
            {
                states.Add(states[0]);
                continue;
            }

            var (fitted, report) = Fitter.Sync(track, heard, edition, duration, true);
            fitted["notes"] = Picker.Notes(fitted).Where(n => n.Long("start_ms") <= heard.Max(c => c.EndMs)).Select(n => (object?)n).ToList();
            states.Add(new Map { ["track"] = fitted, ["fitted"] = true, ["stats"] = Stats(report) });
        }

        return states;
    }

    private static void Same(object? want, object? got, string name)
        => Assert.True(Difference(want, got is List<object> l ? l.Select(x => (object?)x).ToList() : got) is null, $"{name}: {Difference(want, got)}");

    private static Map Load(string file) => (Map)Json.Parse(File.ReadAllBytes(Path.Combine(_root, file)))!;

    private static IEnumerable<Map> Cases(string file) => Json.List(Json.Parse(File.ReadAllBytes(Path.Combine(_root, file)))).Cast<Map>();

    private static List<(string Name, Map Vector)> Files(string folder)
    {
        var files = Directory.GetFiles(Path.Combine(_root, folder), "*.json").Order().Select(f => (Path.GetFileNameWithoutExtension(f), Load(Path.Combine(folder, Path.GetFileName(f))))).ToList();
        Assert.NotEmpty(files);
        return files;
    }

    private static string Root()
    {
        if (Environment.GetEnvironmentVariable("FACTRACK_VECTORS") is { Length: > 0 } set)
        {
            return set;
        }

        for (var d = new DirectoryInfo(AppContext.BaseDirectory); d != null; d = d.Parent)
        {
            var beside = Path.Combine(d.FullName, "factrack", "tests", "vectors");
            if (Directory.Exists(beside))
            {
                return beside;
            }
        }

        throw new DirectoryNotFoundException("Clone cmgfender/factrack beside this repository, or set FACTRACK_VECTORS to its tests/vectors.");
    }
}
