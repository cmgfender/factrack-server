using Jellyfin.Plugin.Factrack.Format;

namespace Jellyfin.Plugin.Factrack.Tests;

/// <summary>
/// data/subtitles.mkv is made by mkvmerge, for factrack-server's own tests: a black picture for two minutes and four
/// subtitle tracks (SubRip, SubRip packed with zlib, ASS, Blu-ray pictures), 40 lines each.
/// </summary>
public sealed class MkvIndexTests : IDisposable
{
    private static readonly string _film = Path.Combine(AppContext.BaseDirectory, "data", "subtitles.mkv");
    private readonly string _folder = Directory.CreateTempSubdirectory("factrack").FullName;

    public void Dispose() => Directory.Delete(_folder, true);

    [Fact]
    public void EveryLineHasItsTimeAndWords()
    {
        foreach (var nth in new[] { 0, 1 })
        {
            var got = MkvIndex.Lines(_film, nth, 4, true)!;
            Assert.Equal(Enumerable.Range(0, 40).Select(i => (1000L + (3000 * i), (long?)(2500 + (3000 * i)))), got.Select(l => (l.StartMs, l.EndMs)));
            Assert.Equal("<i>O\u00f9 est-il?</i> 0", got[0].Text);
            Assert.StartsWith("1\n00:00:01,000 --> 00:00:02,500\n<i>O\u00f9 est-il?</i> 0\n\n2\n00:00:04,000 --> 00:00:05,500\nTwo\nlines 1\n\n", MkvIndex.ToSrt(got, 0), StringComparison.Ordinal);
        }

        var ass = MkvIndex.Lines(_film, 2, 4, true)!;
        Assert.Equal("<i>Up</i> here 2", ass[2].Text);
        Assert.Empty(ass[4].Text!); // a drawing has no words
        Assert.Equal(Enumerable.Range(0, 40).Select(i => 2000L + (3000 * i)), MkvIndex.Lines(_film, 3, 4, false)!.Where(l => l.Size > 64).Select(l => l.StartMs));
    }

    [Fact]
    public void WhatCantBeTrustedIsLeftAlone()
    {
        Assert.Null(MkvIndex.Lines(_film, 0, 3, true)); // Jellyfin knows of another number of tracks
        Assert.Null(MkvIndex.Lines(_film, 4, 4, true));
        Assert.Null(MkvIndex.Lines(_film, 3, 4, true)); // pictures have no words
        Assert.Null(MkvIndex.Lines(Path.Combine(_folder, "gone.mkv"), 0, 1, true));

        var good = File.ReadAllBytes(_film);
        var chance = new Random(7);
        var bad = Path.Combine(_folder, "bad.mkv");
        for (var i = 0; i < 400; i++)
        {
            var bytes = i % 4 == 0 ? good[..chance.Next(good.Length)] : (byte[])good.Clone();
            for (var n = 0; i % 4 != 0 && n < new[] { 1, 3, 30 }[i % 3]; n++)
            {
                bytes[chance.Next(bytes.Length)] = (byte)chance.Next(256);
            }

            File.WriteAllBytes(bad, bytes);
            for (var n = 0; n < 4; n++)
            {
                // Never throws, never hangs, never too few. (A picture is two lines: it shows, then clears)
                Assert.True(MkvIndex.Lines(bad, n, 4, n < 3) is not { } lines || lines.Count == (n < 3 ? 40 : 80));
            }
        }
    }
}
