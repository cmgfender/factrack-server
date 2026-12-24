using System.Net;
using System.Net.Http.Headers;
using System.Reflection;
using System.Text;
using Jellyfin.Plugin.Factrack.Format;
using Jellyfin.Plugin.Factrack.Library;
using MediaBrowser.Common.Configuration;
using MediaBrowser.Model.Dto;
using MediaBrowser.Model.Entities;
using Microsoft.Extensions.Logging.Abstractions;
using Map = System.Collections.Generic.Dictionary<string, object?>;

namespace Jellyfin.Plugin.Factrack.Tests;

public sealed class LibraryTests : IDisposable
{
    private readonly string _folder = Directory.CreateTempSubdirectory("factrack").FullName;

    public void Dispose() => Directory.Delete(_folder, true);

    [Fact]
    public void OnlyFilesStillAsWrittenAreReplacedOrRemoved()
    {
        var files = Files();
        var path = At("Film.Factrack.zxx.srt");
        Assert.Equal(Written.Changed, files.Write(path, "one"));
        Assert.Equal(Written.Same, files.Write(path, "one"));
        Assert.Equal(Written.Changed, Files().Write(path, "two")); // after a restart too
        File.AppendAllText(path, " and mine");
        Assert.Equal(Written.Edited, Files().Write(path, "three"));
        Assert.False(Files().Remove(path));
        Assert.Equal("two and mine", File.ReadAllText(path));

        var theirs = At("Other.Factrack.zxx.srt");
        File.WriteAllText(theirs, "theirs");
        Assert.Equal(Written.NotOurs, files.Write(theirs, "one"));
        Assert.False(files.Remove(theirs));
        Assert.Equal("theirs", File.ReadAllText(theirs));
        Assert.Empty(Directory.GetFiles(_folder, ".*")); // nothing half written stays behind
    }

    [Fact]
    public void WhatAKilledJellyfinLeftHalfWrittenGoesWithTheNextWrite()
    {
        var path = At("Film.Factrack.zxx.srt");
        var held = Path.Combine(_folder, "held");
        File.WriteAllText(held, "someone's");
        string? temporary = null;
        using (var watcher = new FileSystemWatcher(_folder, ".factrack-*") { EnableRaisingEvents = true })
        {
            using var seen = new ManualResetEventSlim();
            watcher.Created += (_, e) => (temporary, _) = (e.FullPath, Set());
            Files().Write(path, "one");
            Assert.True(seen.Wait(TimeSpan.FromSeconds(10)));
            bool Set()
            {
                seen.Set();
                return true;
            }
        }

        File.CreateSymbolicLink(temporary!, held); // worse than half a file: one that leads elsewhere
        Assert.Equal(Written.Changed, Files().Write(path, "two"));
        Assert.Equal("two", File.ReadAllText(path));
        Assert.Equal("someone's", File.ReadAllText(held));
        Assert.Empty(Directory.GetFiles(_folder, ".*"));

        File.WriteAllText(temporary!, "hal");
        Assert.True(Files().Remove(path));
        Assert.Empty(Directory.GetFiles(_folder, ".*"));
    }

    [Fact]
    public void ADamagedReceiptOnlyCostsItsOwnFile()
    {
        var (a, b) = (At("A.srt"), At("B.srt"));
        Files().Write(a, "a");
        var receipt = Directory.GetFiles(At("receipts")).Single();
        Files().Write(b, "b");
        File.WriteAllText(receipt, string.Empty);
        Assert.Equal(Written.NotOurs, Files().Write(a, "new"));
        Assert.Equal(Written.Changed, Files().Write(b, "new"));
        Assert.Equal("a", File.ReadAllText(a));
    }

    [Fact]
    public void ALinkIsNeverFollowed()
    {
        var real = At("real.srt");
        File.WriteAllText(real, "theirs");
        File.CreateSymbolicLink(At("Film.Factrack.zxx.srt"), real);
        Assert.Equal(Written.NotOurs, Files().Write(At("Film.Factrack.zxx.srt"), "one"));
        Assert.Equal("theirs", File.ReadAllText(real));
    }

    [Fact]
    public void AFileThatMovedWithItsVideoIsStillOurs()
    {
        Files().Write(At("Film.Factrack.zxx.srt"), "one");
        Directory.CreateDirectory(At("new"));
        File.Move(At("Film.Factrack.zxx.srt"), At("new/Film.Factrack.zxx.srt"));
        Assert.Equal(Written.Changed, Files().Write(At("new/Film.Factrack.zxx.srt"), "two"));
        Assert.True(Files().Remove(At("new/Film.Factrack.zxx.srt")));
    }

    [Fact]
    public void AFileRadarrRenamedWithItsVideoIsStillOurs()
    {
        var (was, now) = (At("Film.Factrack.zxx.srt"), At("Film (1999).Factrack.srt"));
        Files().Write(was, "one");
        File.Move(was, now);
        Assert.False(Files().Remove(was)); // Jellyfin noticed that the old video is gone
        Assert.Empty(Files().Paths);
        Assert.True(Files().Remove(now));
        Assert.False(File.Exists(now));
        File.WriteAllText(now, "theirs");
        Assert.False(Files().Remove(now));
    }

    [Theory]
    [InlineData("Film.Factrack.srt", true)]
    [InlineData("Film.Subtitles + Factrack.1.srt", true)]
    [InlineData("Film.Factrack.zxx.srt", false)] // the name we give
    [InlineData("Film.srt", false)]
    [InlineData("Film.en.srt", false)]
    [InlineData("Film 2.Factrack.srt", false)] // another video's
    public void OnlyNamesARenameLeavesAreClearedAway(string name, bool renamed)
        => Assert.Equal(renamed, SubtitleNames.Renamed("/m/" + name, "/m/Film.mkv"));

    [Fact]
    public void AnotherFilmsSubtitlesMoveNoFacts()
    {
        var film = Film(16);
        var others = Enumerable.Range(0, 200).Select(i => Said((i * 6000) + 1000, $"Something else entirely, part {i * 7} of the {(char)('a' + (i % 26))}{(char)('a' + (i % 23))}{(char)('a' + (i % 19))} story")).ToList();
        others.Add(Said(900_000, Line("charlie", 2))); // one line both films have
        var placed = Placer.Film(film, new Copy(others.OrderBy(c => c.StartMs).ToList(), null, null));
        Assert.Equal(Starts(film), Starts(placed!));
    }

    [Fact]
    public void SubtitlesOfTheSecondHalfPileNothingUpAtTheStart()
    {
        var film = Film(20);
        var half = Enumerable.Range(10, 10).Select(i => Said((i * 60_000L) + 29_000 - 600_000, Line("charlie", i))).ToList();
        Assert.Equal(Starts(film).Skip(10).Select(s => s - 600_000), Starts(Placer.Film(film, new Copy(half, null, null))!));
    }

    [Fact]
    public void ARemovedFileIsForgotten()
    {
        var files = Files();
        files.Write(At("Film.Factrack.zxx.srt"), "one");
        Assert.True(files.Remove(At("Film.Factrack.zxx.srt")));
        Assert.Empty(Files().Paths);
    }

    [Theory]
    [InlineData("English", "Film", false)]
    [InlineData("English Forced", "Film", true)]
    [InlineData("Director's commentary", "Film", true)]
    [InlineData("Signs & Songs", "Film", true)]
    [InlineData("Full dialogue, songs", "Film", false)]
    [InlineData("Signs English", "Signs (2002)", false)]
    public void TracksThatArentTheDialogueAreKnownByName(string name, string video, bool partial)
        => Assert.Equal(partial, SubtitleNames.Partial(name, video));

    [Fact]
    public void TheVideosOwnDialogueComesFirst()
    {
        var source = new MediaSourceInfo
        {
            Path = At("Film.mkv"),
            MediaStreams =
            [
                Track(0, "eng", At("Film.eng.srt")), Track(1, "zxx", At("Film.Factrack.zxx.srt")), Track(2, "ger", null), Track(3, null, null),
                Track(4, "eng", null, forced: true), Track(5, "eng", null), Track(6, "eng", null, codec: "hdmv_pgs_subtitle")
            ]
        };
        Assert.Equal([5, 3, 0], DialogueReader.Candidates(source).Select(s => s.Index));
    }

    [Fact]
    public void AFilmInTwoPartsKeepsEveryFactAtItsMoment()
    {
        var film = Film(20);
        var whole = Said(film);
        List<Copy> parts =
        [
            new(whole.Where(c => c.StartMs < 600_000).ToList(), 600_000, null),
            new(whole.Where(c => c.StartMs >= 600_000).Select(c => c with { StartMs = c.StartMs - 600_000, EndMs = c.EndMs - 600_000 }).ToList(), 700_000, null)
        ];
        var pieces = Placer.Parts(film, parts)!;
        long[] all = [.. Starts(pieces[0]), .. Starts(pieces[1]).Select(s => s + 600_000)];
        Assert.Equal(Starts(film), all);
        Assert.All(Starts(pieces[1]), s => Assert.InRange(s, 0, 700_000));
    }

    [Fact]
    public void TwoEpisodesInOneFileEachGetTheirFacts()
    {
        Map first = Film(10, "alpha"), second = Film(10, "bravo");
        const long Gap = 1_234_000; // where the second really starts, a little after the first one's listed end
        var said = Said(first).Concat(Said(second).Select(c => c with { StartMs = c.StartMs + Gap, EndMs = c.EndMs + Gap })).ToList();
        var both = Placer.Episodes([first, second], new(said, 2_500_000, null))!;
        Assert.Equal([.. Starts(first), .. Starts(second).Select(s => s + Gap)], Starts(both));
        Assert.Equal(20, Picker.Notes(both).Select(n => n["id"]).Distinct().Count());
        Assert.Equal(Starts(second).Select(s => s + Gap), Starts(Placer.Episodes([null, second], new(said, 2_500_000, null))!));
    }

    [Fact]
    public void AFileOfJunkDoesNotKeepTheServerBusy()
    {
        const string Good = "1\n00:00:01,000 --> 00:00:02,000\nHello\n\n";
        foreach (var junk in new[] { "<", "{\\", "[", "[\n" })
        {
            var text = Good + "2\n00:00:03,000 --> 00:00:04,000\n" + string.Concat(Enumerable.Repeat(junk, 500_000));
            var watch = System.Diagnostics.Stopwatch.StartNew();
            var cues = Subtitles.ReadFile(System.Text.Encoding.UTF8.GetBytes(text));
            Assert.Equal("Hello", Assert.Single(cues, c => Subtitles.Spoken(c.Text)).Text);
            Assert.True(watch.Elapsed < TimeSpan.FromSeconds(10), junk);
        }
    }

    [Fact]
    public void WithoutDialogueNothingIsGuessed()
    {
        Assert.Null(Placer.Film(Film(5), new([], 1_200_000, null)));
        Assert.Null(Placer.Episodes([Film(5)], new([], 1_200_000, null)));
    }

    [Fact]
    public void PictureSubtitlesPlaceFactsByWhenTheyAppear()
    {
        var film = Film(20);
        foreach (var (n, i) in Picker.Notes(film).Select((n, i) => (n, i)))
        {
            n["start_ms"] = n.Long("start_ms") + (i * 7919 % 25_000); // people don't speak on the minute
            n.Obj("anchor")["cue_start_ms"] = n.Long("start_ms") - 1000;
        }

        var lines = Picker.Notes(film).Select(n => n.Obj("anchor").Long("cue_start_ms")).ToList();
        Copy Rip(IEnumerable<long> times, long? length = 1_207_000) => new([], length, null) { Pictures = [times.ToList()] };

        Assert.Equal(Starts(film).Select(s => s + 7000), Starts(Placer.Film(film, Rip(lines.Select(t => t + 7000)))!));

        // Few facts shown, all of them evidence
        var few = new Map(film) { ["notes"] = film.Arr("notes").Take(3).ToList() };
        Assert.Null(Placer.Film(few, Rip(lines)));
        Assert.Equal(Starts(few), Starts(Placer.Film(few, Rip(lines), film)!));

        // Another film, another length, a length nobody knows, a scene cut out of the middle: refused
        Assert.Null(Placer.Film(film, Rip(lines.Select((t, i) => t + (i * 104_729 % 50_000)))));
        Assert.Null(Placer.Film(film, Rip(lines, 4_000_000)));
        Assert.Null(Placer.Film(film, Rip(lines, null)));
        Assert.Null(Placer.Film(film, Rip(lines.Where(t => t is < 600_000 or > 840_000).Select(t => t < 600_000 ? t : t - 240_000))));

        // Only the ending differs: only its facts are left out
        Assert.Equal(Starts(film).Take(17), Starts(Placer.Film(film, Rip(lines.Select((t, i) => i < 18 ? t : t + 90_000), 1_290_000))!));
    }

    [Fact]
    public void OnlyAVideoWithoutTextSubtitlesIsReadWhole()
    {
        MediaStream pictures = Track(2, "eng", null, codec: "hdmv_pgs_subtitle"), german = Track(1, "ger", null, codec: "hdmv_pgs_subtitle");
        Assert.True(DialogueReader.Slow(new() { Path = At("Film.mkv"), MediaStreams = [german, pictures] }));
        Assert.Equal([1], DialogueReader.Pictures(new() { Path = At("Film.mkv"), MediaStreams = [german, pictures] }));

        // Files beside the video take the first numbers, and the tracks inside move up: still the same track
        MediaSourceInfo beside = new() { Path = At("Film.mkv"), MediaStreams = [Track(0, "zxx", At("Film.Factrack.zxx.srt")), Track(3, "ger", null, codec: "hdmv_pgs_subtitle"), Track(4, "eng", null, codec: "hdmv_pgs_subtitle")] };
        Assert.Equal([1], DialogueReader.Pictures(beside));
        Assert.Equal(DialogueReader.Signature(new() { Path = At("Film.mkv"), MediaStreams = [german, pictures] }), DialogueReader.Signature(beside));
        Assert.False(DialogueReader.Slow(new() { Path = At("Film.mkv"), MediaStreams = [german] }));
        Assert.False(DialogueReader.Slow(new() { Path = At("Film.mkv"), MediaStreams = [pictures, Track(3, "eng", null)] }));
    }

    [Fact]
    public void AFileFromAnotherReleaseIsMovedToTheVideosTimes()
    {
        var random = new Random(1);
        List<long> video = [];
        for (long t = 30_000; t < 5_400_000; t += random.Next(1500, 9000))
        {
            video.Add(t);
        }

        var fit = Timing.Fit(video.Select(t => t - 7000), video)!; // 7 seconds early
        Assert.All(video, t => Assert.InRange(t - 7000 + fit.MovedBy(t - 7000) - t, -60, 60));
        List<long> other = [];
        for (long t = 10_000; t < 5_400_000; t += random.Next(1500, 9000))
        {
            other.Add(t);
        }

        Assert.Null(Timing.Fit(other, video));
    }

    [Fact]
    public async Task TheCommunityIsReadOnceAndKept()
    {
        var web = new Web();
        web.Files["api.github.com/repos/a/b/commits/dist"] = new string('a', 40);
        web.Files[$"raw.githubusercontent.com/a/b/{new string('a', 40)}/index.json"] =
            """{"format":"factrack-index/0.2","titles":[{"path":"movies/tt1","ids":{"tmdb":9},"notes":1},{"path":"../../etc","notes":1},{"path":"movies/tt2","notes":0}]}""";
        web.Files[$"raw.githubusercontent.com/a/b/{new string('a', 40)}/movies/tt1/bundle.json"] = Encoding.UTF8.GetString(System.Text.Json.JsonSerializer.SerializeToUtf8Bytes(Film(2)));
        var community = new Community(web, Paths(), NullLogger<Community>.Instance);
        var catalog = await community.ReadCatalog(["a/b"], default);
        Assert.Equal(["movies/tt1"], catalog.Repositories[0].Paths);
        Assert.Equal("movies/tt1", catalog.Repositories[0].ByTmdb["movies/9"]);
        var (bundles, print, _) = await community.ReadTitle(catalog, "movies/tt1", default);
        Assert.Equal(2, Picker.Notes(Assert.Single(bundles)).Count());

        web.Asked.Clear();
        Assert.Equal(print, (await community.ReadTitle(await community.ReadCatalog(["a/b"], default), "movies/tt1", default)).Print);
        Assert.Equal(["api.github.com/repos/a/b/commits/dist"], web.Asked); // same commit: nothing else to ask

        web.Down = true;
        await Assert.ThrowsAsync<CommunityDownException>(() => new Community(web, Paths(), NullLogger<Community>.Instance).ReadCatalog(["a/b"], default));
    }

    [Fact]
    public async Task ABrokenSourceNeverHoldsUpTheOthers()
    {
        static string Index(params string[] paths) => $$"""{"format":"factrack-index/0.2","titles":[{{string.Join(',', paths.Select(p => $$"""{"path":"{{p}}","notes":1}"""))}}]}""";
        static string Bundle(int facts) => Encoding.UTF8.GetString(System.Text.Json.JsonSerializer.SerializeToUtf8Bytes(Film(facts)));
        const string Main = "https://main.example", Friend = "https://friend.example";
        var web = new Web();
        web.Files["main.example/index.json"] = Index("movies/tt1", "movies/tt2");
        web.Files["main.example/movies/tt1/bundle.json"] = Bundle(2);
        web.Files["main.example/movies/tt2/bundle.json"] = Bundle(2);
        web.Files["friend.example/index.json"] = Index("movies/tt1", "movies/tt3", "movies/tt4");
        web.Files["friend.example/movies/tt1/bundle.json"] = Bundle(3);
        web.Files["friend.example/movies/tt3/bundle.json"] = Bundle(3);
        Community New() => new(web, Paths(), NullLogger<Community>.Instance);

        // Never read before: the main one goes on, and nobody takes the friend's titles for gone
        web.Broken.Add("friend.example");
        var catalog = await New().ReadCatalog([Main, Friend], default);
        Assert.True(catalog.Partial);
        Assert.Contains(Friend, catalog.Problem, StringComparison.Ordinal);
        Assert.Single((await New().ReadTitle(catalog, "movies/tt1", default)).Bundles);

        web.Broken.Clear();
        var community = New();
        catalog = await community.ReadCatalog([Main, Friend], default);
        Assert.Null(catalog.Problem);
        var before = await community.ReadTitle(catalog, "movies/tt1", default);
        Assert.Equal(2, before.Bundles.Count);
        await community.ReadTitle(catalog, "movies/tt3", default);

        // Gone for good: what was kept stands in, the main one's news still arrives, and the friend is asked only once
        web.Files.Keys.Where(k => k.StartsWith("friend", StringComparison.Ordinal)).ToList().ForEach(k => web.Files.Remove(k));
        catalog = await New().ReadCatalog([Main, Friend], default);
        Assert.False(catalog.Partial);
        web.Asked.Clear();
        Assert.Equal(before.Print, (await New().ReadTitle(catalog, "movies/tt1", default)).Print);
        Assert.Single((await New().ReadTitle(catalog, "movies/tt3", default)).Bundles);
        Assert.True((await New().ReadTitle(catalog, "movies/tt4", default)).Missing); // listed, never read
        web.Files["main.example/movies/tt1/bundle.json"] = Bundle(4);
        Assert.NotEqual(before.Print, (await New().ReadTitle(catalog, "movies/tt1", default)).Print);
        Assert.DoesNotContain(web.Asked, a => a.StartsWith("friend", StringComparison.Ordinal));

        // Failing halfway through a check is no different
        catalog = await New().ReadCatalog([Main], default);
        web.Broken.Add("main.example");
        web.Asked.Clear();
        Assert.Single((await New().ReadTitle(catalog, "movies/tt1", default)).Bundles);
        Assert.True((await New().ReadTitle(catalog, "movies/tt2", default)).Missing);
        Assert.Single(web.Asked);
        Assert.Contains(Main, catalog.Problem, StringComparison.Ordinal);
        await Assert.ThrowsAsync<CommunityDownException>(() => New().ReadCatalog([Main, Friend], default)); // none left
    }

    [Fact]
    public async Task AnAddressThatIsntACommunityIsAnErrorNotAnEmptyOne()
    {
        var web = new Web();
        await Assert.ThrowsAsync<CommunityDownException>(() => new Community(web, Paths(), NullLogger<Community>.Instance).ReadCatalog(["https://example.org/facts/"], default));
        Assert.Equal(["example.org/facts/index.json"], web.Asked);
    }

    private static MediaStream Track(int index, string? language, string? path, bool forced = false, string codec = "subrip")
        => new() { Type = MediaStreamType.Subtitle, Index = index, Language = language, Path = path, IsExternal = path != null, IsForced = forced, Codec = codec };

    private static DialogueCue Said(long at, string text) => new(at, at + 2500, text, [text], [text]);

    private static List<long> Starts(Map track) => Picker.Notes(track).Select(n => n.Long("start_ms")).ToList();

    /// <summary>A title with a fact a minute, each beside a line of dialogue of its own.</summary>
    private static Map Film(int facts, string word = "charlie") => new()
    {
        ["format"] = "factrack/0.2",
        ["title"] = "Film",
        ["reference"] = new Map { ["runtime_ms"] = 1_200_000L },
        ["official"] = Enumerable.Range(0, facts).Select(i => (object?)$"n{i}").ToList(),
        ["notes"] = Enumerable.Range(0, facts).Select(i => (object?)new Map
        {
            ["id"] = $"n{i}", ["start_ms"] = (i * 60_000L) + 30_000, ["duration_ms"] = 6000L, ["text"] = $"Fact number {i}.", ["reviewed"] = true,
            ["anchor"] = new Map { ["text"] = Line(word, i), ["cue_start_ms"] = (i * 60_000L) + 29_000 }
        }).ToList()
    };

    private static string Line(string word, int i) => $"The {word} {(char)('a' + i)}{(char)('k' + (i % 9))}ing {word}s went to town number {i * 37}";

    private static List<DialogueCue> Said(Map film) => Picker.Notes(film).Select(n => n.Obj("anchor"))
        .Select(a => new DialogueCue(a.Long("cue_start_ms"), a.Long("cue_start_ms") + 2500, a.Str("text")!, [a.Str("text")!], [a.Str("text")!])).ToList();

    private string At(string name) => Path.Combine(_folder, name);

    private Sidecars Files() => new(At("receipts"));

    private IApplicationPaths Paths()
    {
        var paths = DispatchProxy.Create<IApplicationPaths, FakePaths>();
        ((FakePaths)(object)paths).Folder = _folder;
        return paths;
    }

    public class FakePaths : DispatchProxy
    {
        public string Folder { get; set; } = string.Empty;

        protected override object? Invoke(MethodInfo? targetMethod, object?[]? args) => Folder;
    }

    private sealed class Web : HttpMessageHandler, IHttpClientFactory
    {
        public Dictionary<string, string> Files { get; } = [];

        public List<string> Asked { get; } = [];

        public bool Down { get; set; }

        public HashSet<string> Broken { get; } = [];

        public HttpClient CreateClient(string name) => new(this, false);

        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
        {
            var url = request.RequestUri!.Host + request.RequestUri.AbsolutePath;
            Asked.Add(url);
            if (Down || Broken.Contains(request.RequestUri.Host))
            {
                throw new HttpRequestException("no internet");
            }

            var answer = new HttpResponseMessage(Files.ContainsKey(url) ? HttpStatusCode.OK : HttpStatusCode.NotFound) { Content = new StringContent(Files.GetValueOrDefault(url, string.Empty)) };
            answer.Headers.ETag = new EntityTagHeaderValue("\"1\"");
            return Task.FromResult(answer);
        }
    }

    [Theory]
    [InlineData("My Film.Factrack.zxx.srt was edited by hand, so it is left as it is.", "A file was edited by hand, so it is left as it is.")]
    [InlineData("Access to the path '/films/My Film/My Film.srt' is denied.", "Access to the path (path) is denied.")]
    [InlineData(@"Can't read D:\Films\My Film.mkv", "Can't read (path)")]
    [InlineData("https://facts.example/x?key=1 didn't answer", "(address) didn't answer")]
    [InlineData("No English subtitles to time the facts with. Add an .srt next to the video.", "No English subtitles to time the facts with. Add an .srt next to the video.")]
    public void ABugReportNamesNoFiles(string problem, string shown) => Assert.Equal(shown, Api.FactrackController.Anonymous(problem));

    [Fact]
    public void ALinkIsAsNewAsTheFileItLeadsTo()
    {
        File.WriteAllText(At("real.mkv"), "one");
        File.CreateSymbolicLink(At("link.mkv"), At("real.mkv"));
        Assert.Equal(DialogueReader.Stamp(At("real.mkv")), DialogueReader.Stamp(At("link.mkv")));
        File.Delete(At("real.mkv"));
        Assert.Empty(DialogueReader.Stamp(At("link.mkv")));
    }
}
