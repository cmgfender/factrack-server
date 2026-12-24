using System.Diagnostics;
using System.Globalization;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Jellyfin.Plugin.Factrack.Format;
using MediaBrowser.Common.Configuration;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.MediaEncoding;
using MediaBrowser.Controller.Session;
using MediaBrowser.Model.Dto;
using MediaBrowser.Model.Entities;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.Factrack.Library;

/// <summary>A copy has dialogue subtitles, but they couldn't be read just now.</summary>
internal sealed class DialogueUnreadableException(string message, Exception? inner) : Exception(message, inner);

/// <summary>Someone is watching: this very title, or anything while what is needed would keep the disk busy for minutes.</summary>
internal sealed class SomeoneWatchingException : Exception;

/// <summary>Finds and reads a copy's own English dialogue subtitles.</summary>
public sealed class DialogueReader
{
    private const int ClearBytes = 64; // a picture that only clears the screen is a few dozen bytes
    private static readonly TimeSpan _probeTime = TimeSpan.FromMinutes(45); // a 70 GB file at a slow array's 50 MB/s takes 25

    private const long LargestFile = 20 << 20;

    private readonly ISubtitleEncoder _subtitles;
    private readonly IMediaEncoder _encoder;
    private readonly ISessionManager _sessions;
    private readonly ILogger<DialogueReader> _log;
    private readonly string _folder;

    /// <summary>Initializes a new instance of the <see cref="DialogueReader"/> class.</summary>
    /// <param name="subtitles">Jellyfin's subtitle reader, which keeps what it takes out of videos.</param>
    /// <param name="encoder">Knows where ffprobe is.</param>
    /// <param name="sessions">Says who is watching.</param>
    /// <param name="paths">Jellyfin's folders.</param>
    /// <param name="log">The log.</param>
    public DialogueReader(ISubtitleEncoder subtitles, IMediaEncoder encoder, ISessionManager sessions, IApplicationPaths paths, ILogger<DialogueReader> log)
    {
        _subtitles = subtitles;
        _encoder = encoder;
        _sessions = sessions;
        _log = log;
        _folder = Path.Combine(paths.CachePath, "factrack");
    }

    /// <summary>Gets a value indicating whether someone is watching or listening to something right now.</summary>
    internal bool SomeoneWatching => _sessions.Sessions.Any(s => s.NowPlayingItem != null && s.PlayState?.IsPaused != true);

    /// <summary>
    /// Does someone have this title open, playing or paused? Jellyfin numbers a video's tracks anew when a file beside it
    /// comes or goes, and a player that asks for sound track 1 again after a skip would then get another one.
    /// </summary>
    internal bool Open(Guid id) => _sessions.Sessions.Any(s => s.NowPlayingItem?.Id == id || (Guid.TryParse(s.PlayState?.MediaSourceId, out var version) && version == id));

    /// <summary>
    /// The tracks that can be the dialogue, best first. The video's own come before files beside it: a file is often
    /// from another release, its times then differ, and the video's own can't.
    /// </summary>
    internal static List<MediaStream> Candidates(MediaSourceInfo source)
        => Tracks(source).Where(s => s.IsTextSubtitleStream && !(s.IsExternal && SubtitleNames.Factrack(s.Path)))
            .OrderBy(s => s.IsExternal).ThenBy(s => SubtitleNames.Rank(s.Language)).ThenBy(s => s.IsHearingImpaired)
            .ThenBy(s => s.IsExternal ? s.Path : string.Empty, StringComparer.Ordinal).ThenBy(s => s.Index).ToList();

    /// <summary>
    /// The video's own picture subtitle tracks that can be the dialogue, best first: 0 for its first subtitle track, 1
    /// for its second. Jellyfin's own numbers don't say where a track is: they move when files beside the video come
    /// and go, and ours do.
    /// </summary>
    internal static List<int> Pictures(MediaSourceInfo source)
    {
        var inside = Inside(source);
        return Tracks(source).Where(s => !s.IsExternal && !s.IsTextSubtitleStream).OrderBy(s => SubtitleNames.Rank(s.Language)).ThenBy(s => s.Index).Select(s => inside.IndexOf(s)).ToList();
    }

    /// <summary>Does placing facts mean reading the whole video?</summary>
    internal static bool Slow(MediaSourceInfo source) => Pictures(source).Count > 0 && Candidates(source).All(s => s.IsExternal);

    /// <summary>What the dialogue depends on: it changes when a subtitle file is added, replaced or removed.</summary>
    internal static string Signature(MediaSourceInfo source)
        => string.Join('|', Candidates(source).Select(s => s.IsExternal ? $"{s.Path}:{Stamp(s.Path)}" : $"{s.Codec}:{s.Language}:{s.Title}"))
            + "|" + string.Join(',', Pictures(source));

    /// <summary>A file's size and time, or nothing when it is gone.</summary>
    internal static string Stamp(string path)
        => File.Exists(path) && (File.ResolveLinkTarget(path, true) as FileInfo ?? new FileInfo(path)) is { Exists: true } f
            ? FormattableString.Invariant($"{f.Length}-{f.LastWriteTimeUtc.Ticks}") : string.Empty;

    /// <summary>The copy's dialogue, empty when it has none, and whether its times could be checked against the video.</summary>
    internal async Task<(IReadOnlyList<DialogueCue> Cues, bool Checked)> Read(BaseItem item, MediaSourceInfo source, CancellationToken cancel)
    {
        Exception? trouble = null;
        foreach (var track in Candidates(source))
        {
            try
            {
                var cues = Subtitles.ReadFile(await Bytes(item, source, track, cancel).ConfigureAwait(false));
                if (cues.Count > 0)
                {
                    return track.IsExternal ? await OnTheVideosClock(cues, track, source, cancel).ConfigureAwait(false) : (cues, true);
                }
            }
            catch (Exception e) when (e is not SomeoneWatchingException && !cancel.IsCancellationRequested)
            {
                _log.LogWarning("Couldn't read subtitle track {Index} of {Path}: {Message}", track.Index, source.Path, e.Message);
                trouble = e;
            }
        }

        return trouble == null ? ([], true) : throw new DialogueUnreadableException("Its subtitles couldn't be read: " + trouble.Message, trouble);
    }

    private static List<MediaStream> Inside(MediaSourceInfo source)
        => (source.MediaStreams ?? []).Where(s => s.Type == MediaStreamType.Subtitle && !s.IsExternal).OrderBy(s => s.Index).ToList();

    private static IEnumerable<MediaStream> Tracks(MediaSourceInfo source)
    {
        var own = Path.GetFileNameWithoutExtension(source.Path);
        return (source.MediaStreams ?? []).Where(s => s.Type == MediaStreamType.Subtitle && !s.IsForced && SubtitleNames.Rank(s.Language) != null
            && !(s.IsExternal && s.Path == null) && !SubtitleNames.Partial($"{s.Title} {(s.IsExternal ? Tail(s.Path, own) : null)}", own));
    }

    private static string Tail(string path, string own)
    {
        var name = Path.GetFileNameWithoutExtension(path);
        return name.StartsWith(own, StringComparison.OrdinalIgnoreCase) ? name[own.Length..] : name;
    }

    private async Task<byte[]> Bytes(BaseItem item, MediaSourceInfo source, MediaStream track, CancellationToken cancel)
    {
        if (track.IsExternal && track.Path.EndsWith(".srt", StringComparison.OrdinalIgnoreCase))
        {
            if (new FileInfo(track.Path).Length > LargestFile)
            {
                throw new InvalidDataException("the file is far too large to be subtitles");
            }

            return await File.ReadAllBytesAsync(track.Path, cancel).ConfigureAwait(false);
        }

        // Through the video's own index when it has a whole one: Jellyfin has to read all of the video, minutes for a large one
        if (!track.IsExternal)
        {
            var inside = Inside(source);
            if (MkvIndex.Lines(source.Path, inside.IndexOf(track), inside.Count, true, cancel) is { } lines
                && MkvIndex.ToSrt(lines, await ClockStart(source.Path, cancel).ConfigureAwait(false)) is { } text)
            {
                return Encoding.UTF8.GetBytes(text);
            }
        }

        var stream = await _subtitles.GetSubtitles(item, source.Id, track.Index, "srt", 0, 0, false, cancel).ConfigureAwait(false);
        await using (stream.ConfigureAwait(false))
        {
            using var all = new MemoryStream();
            await stream.CopyToAsync(all, cancel).ConfigureAwait(false);
            return all.ToArray();
        }
    }

    /// <summary>Where the video's clock starts, in ms. Players count from there.</summary>
    private async Task<long> ClockStart(string video, CancellationToken cancel)
    {
        using var probe = new Process
        {
            StartInfo = new(_encoder.ProbePath) { RedirectStandardOutput = true, UseShellExecute = false, CreateNoWindow = true }
        };
        foreach (var a in new[] { "-v", "error", "-show_entries", "format=start_time", "-of", "csv=p=0", video })
        {
            probe.StartInfo.ArgumentList.Add(a);
        }

        using var limit = CancellationTokenSource.CreateLinkedTokenSource(cancel);
        limit.CancelAfter(TimeSpan.FromMinutes(2));
        probe.Start();
        try
        {
            var said = await probe.StandardOutput.ReadToEndAsync(limit.Token).ConfigureAwait(false);
            await probe.WaitForExitAsync(limit.Token).ConfigureAwait(false);
            return double.TryParse(said.Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out var s) && Math.Abs(s) < 1e9 ? (long)Math.Round(s * 1000) : 0;
        }
        catch (OperationCanceledException)
        {
            probe.Kill(true);
            cancel.ThrowIfCancellationRequested();
            throw new DialogueUnreadableException("The video took too long to answer. The next check tries again.", null);
        }
    }

    /// <summary>
    /// A file's times checked against the picture subtitles inside the video, and moved when they differ. (Text ones
    /// inside the video would have been read instead of the file.)
    /// </summary>
    private async Task<(IReadOnlyList<DialogueCue> Cues, bool Checked)> OnTheVideosClock(List<DialogueCue> cues, MediaStream file, MediaSourceInfo source, CancellationToken cancel)
    {
        IReadOnlyList<long>? video;
        try
        {
            video = (await PictureTimes(source, cancel).ConfigureAwait(false)).FirstOrDefault();
        }
        catch (DialogueUnreadableException e)
        {
            _log.LogWarning("{Path}: {Message} Until then its subtitle file is used as it is", source.Path, e.Message);
            return (cues, false);
        }

        if (video == null)
        {
            return (cues, true);
        }

        var fit = Timing.Fit(cues.Where(c => Subtitles.Spoken(c.Text)).Select(c => c.StartMs), video);
        if (fit == null)
        {
            _log.LogWarning("{File}: its times don't match the video's own subtitles, so facts may come at the wrong moment", file.Path);
            return (cues, true);
        }

        if (fit.Negligible(cues[^1].StartMs))
        {
            return (cues, true);
        }

        _log.LogInformation("{File}: moved {Seconds:0.0} s to match the video", file.Path, fit.MovedBy(0) / 1000);
        return (cues.Select(c => (Cue: c, By: fit.MovedBy(c.StartMs))).Where(c => c.Cue.EndMs + c.By > 0)
            .Select(c => c.Cue with { StartMs = Math.Max(0, (long)(c.Cue.StartMs + c.By)), EndMs = (long)(c.Cue.EndMs + c.By) })
            .Where(c => c.EndMs > c.StartMs).ToList(), true);
    }

    /// <summary>
    /// When each line of the video's own picture subtitles appears, for each such track that can be the dialogue,
    /// best first. Reads the whole video, so the answer is kept.
    /// </summary>
    internal async Task<IReadOnlyList<IReadOnlyList<long>>> PictureTimes(MediaSourceInfo source, CancellationToken cancel)
    {
        var tracks = Pictures(source);
        if (tracks.Count == 0)
        {
            return [];
        }

        // By size and time saved, not by name: a renamed or moved file needn't be read again
        var kept = Path.Combine(_folder, "times-" + Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes($"{Stamp(source.Path)}\n{string.Join(',', tracks)}")))[..32] + ".json");
        try
        {
            return JsonSerializer.Deserialize<List<List<long>>>(await File.ReadAllTextAsync(kept, cancel).ConfigureAwait(false)) ?? [];
        }
        catch (Exception e) when (e is IOException or JsonException or UnauthorizedAccessException)
        {
            // not read yet
        }

        // Through the video's own index when it has a whole one: seconds, so nobody notices
        var indexed = tracks.Select(t => MkvIndex.Lines(source.Path, t, Inside(source).Count, false, cancel)).ToList();
        if (indexed.TrueForAll(l => l != null))
        {
            var start = await ClockStart(source.Path, cancel).ConfigureAwait(false);
            return await Keep(indexed.ConvertAll(l => l!.Where(x => x.Size > ClearBytes).Select(x => x.StartMs - start).Where(ms => ms >= 0).Distinct().Order().ToList())).ConfigureAwait(false);
        }

        if (SomeoneWatching)
        {
            throw new SomeoneWatchingException();
        }

        _log.LogInformation("Checking when the picture subtitles inside {Path} appear. Large files take a few minutes, only the first time", source.Path);
        using var probe = new Process
        {
            StartInfo = new(_encoder.ProbePath) { RedirectStandardOutput = true, UseShellExecute = false, CreateNoWindow = true }
        };
        foreach (var a in new[] { "-v", "error", "-select_streams", "s", "-show_entries", "packet=stream_index,pts_time,size:stream=index:format=start_time", "-of", "csv", source.Path })
        {
            probe.StartInfo.ArgumentList.Add(a);
        }

        using var limit = CancellationTokenSource.CreateLinkedTokenSource(cancel);
        limit.CancelAfter(_probeTime);
        var times = new SortedDictionary<int, SortedSet<long>>(); // every subtitle track in the file, in order
        long zero = 0; // players count from where the file's clock starts: a disc's .m2ts often starts minutes in
        try
        {
            probe.Start();
            try
            {
                probe.PriorityClass = ProcessPriorityClass.BelowNormal; // whatever Jellyfin does for people goes first
            }
            catch (Exception e) when (e is InvalidOperationException or System.ComponentModel.Win32Exception or NotSupportedException)
            {
                _log.LogDebug(e, "The priority stays as it is");
            }

            while (await probe.StandardOutput.ReadLineAsync(limit.Token).ConfigureAwait(false) is { } line)
            {
                var parts = line.Trim().Split(',');
                if (parts.Length == 2 && parts[0] == "format" && Ms(parts[1]) is { } start)
                {
                    zero = start;
                }
                else if (parts.Length >= 2 && parts[0] is "packet" or "stream" && int.TryParse(parts[1], NumberStyles.None, CultureInfo.InvariantCulture, out var index))
                {
                    if (!times.TryGetValue(index, out var track))
                    {
                        times[index] = track = [];
                    }

                    if (parts.Length >= 4 && Ms(parts[2]) is { } at
                        && !(int.TryParse(parts[3], NumberStyles.None, CultureInfo.InvariantCulture, out var size) && size <= ClearBytes)) // only clears the screen
                    {
                        track.Add(at);
                    }
                }
            }

            await probe.WaitForExitAsync(limit.Token).ConfigureAwait(false);
        }
        catch (OperationCanceledException)
        {
            probe.Kill(true);
            cancel.ThrowIfCancellationRequested();
            throw new DialogueUnreadableException("Reading the video took over 45 minutes, so it was stopped. The next check tries again.", null);
        }

        if (probe.ExitCode != 0)
        {
            throw new DialogueUnreadableException("The video couldn't be read to its end. The next check tries again.", null);
        }

        var all = times.Values.ToList();
        return await Keep(tracks.Where(t => t < all.Count).Select(t => all[t].Select(ms => ms - zero).Where(ms => ms >= 0).ToList()).ToList()).ConfigureAwait(false);

        async Task<List<List<long>>> Keep(List<List<long>> found)
        {
            found.RemoveAll(t => t.Count == 0);
            Directory.CreateDirectory(_folder);
            await File.WriteAllTextAsync(kept, JsonSerializer.Serialize(found), cancel).ConfigureAwait(false);
            return found;
        }

        static long? Ms(string seconds)
            => double.TryParse(seconds, NumberStyles.Float, CultureInfo.InvariantCulture, out var s) && Math.Abs(s) < 1e9 ? (long)Math.Round(s * 1000) : null;
    }
}
