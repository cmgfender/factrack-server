using System.Diagnostics;
using System.Globalization;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Jellyfin.Plugin.Factrack.Format;
using MediaBrowser.Common.Configuration;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.MediaEncoding;
using MediaBrowser.Model.Dto;
using MediaBrowser.Model.Entities;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.Factrack.Library;

/// <summary>A copy has dialogue subtitles, but they couldn't be read just now.</summary>
internal sealed class DialogueUnreadableException(string message, Exception? inner) : Exception(message, inner);

/// <summary>Finds and reads a copy's own English dialogue subtitles.</summary>
public sealed class DialogueReader
{
    private static readonly TimeSpan _probeTime = TimeSpan.FromMinutes(45); // a 70 GB file at a slow array's 50 MB/s takes 25

    private readonly ISubtitleEncoder _subtitles;
    private readonly IMediaEncoder _encoder;
    private readonly ILogger<DialogueReader> _log;
    private readonly string _folder;

    /// <summary>Initializes a new instance of the <see cref="DialogueReader"/> class.</summary>
    /// <param name="subtitles">Jellyfin's subtitle reader, which keeps what it takes out of videos.</param>
    /// <param name="encoder">Knows where ffprobe is.</param>
    /// <param name="paths">Jellyfin's folders.</param>
    /// <param name="log">The log.</param>
    public DialogueReader(ISubtitleEncoder subtitles, IMediaEncoder encoder, IApplicationPaths paths, ILogger<DialogueReader> log)
    {
        _subtitles = subtitles;
        _encoder = encoder;
        _log = log;
        _folder = Path.Combine(paths.CachePath, "factrack");
    }

    /// <summary>
    /// The tracks that can be the dialogue, best first. The video's own come before files beside it: a file is often
    /// from another release, its times then differ, and the video's own can't.
    /// </summary>
    internal static List<MediaStream> Candidates(MediaSourceInfo source)
        => Tracks(source).Where(s => s.IsTextSubtitleStream && !(s.IsExternal && SubtitleNames.Factrack(s.Path)))
            .OrderBy(s => s.IsExternal).ThenBy(s => SubtitleNames.Rank(s.Language)).ThenBy(s => s.IsHearingImpaired)
            .ThenBy(s => s.IsExternal ? s.Path : string.Empty, StringComparer.Ordinal).ThenBy(s => s.Index).ToList();

    /// <summary>What the dialogue depends on: it changes when a subtitle file is added, replaced or removed.</summary>
    internal static string Signature(MediaSourceInfo source)
        => string.Join('|', Candidates(source).Select(s => s.IsExternal ? $"{s.Path}:{Stamp(s.Path)}" : $"{s.Codec}:{s.Language}:{s.Title}"));

    /// <summary>A file's size and time, or nothing when it is gone.</summary>
    internal static string Stamp(string path)
        => new FileInfo(path) is { Exists: true } f ? FormattableString.Invariant($"{f.Length}-{f.LastWriteTimeUtc.Ticks}") : string.Empty;

    /// <summary>The copy's dialogue; empty when it has none.</summary>
    internal async Task<IReadOnlyList<DialogueCue>> Read(BaseItem item, MediaSourceInfo source, CancellationToken cancel)
    {
        Exception? trouble = null;
        foreach (var track in Candidates(source))
        {
            try
            {
                var cues = Subtitles.ReadFile(await Bytes(item, source, track, cancel).ConfigureAwait(false));
                if (cues.Count > 0)
                {
                    return track.IsExternal ? await OnTheVideosClock(cues, track, source, cancel).ConfigureAwait(false) : cues;
                }
            }
            catch (Exception e) when (!cancel.IsCancellationRequested)
            {
                _log.LogWarning("Couldn't read subtitle track {Index} of {Path}: {Message}", track.Index, source.Path, e.Message);
                trouble = e;
            }
        }

        return trouble == null ? [] : throw new DialogueUnreadableException("Its subtitles couldn't be read: " + trouble.Message, trouble);
    }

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
            return await File.ReadAllBytesAsync(track.Path, cancel).ConfigureAwait(false);
        }

        var stream = await _subtitles.GetSubtitles(item, source.Id, track.Index, "srt", 0, 0, false, cancel).ConfigureAwait(false);
        await using (stream.ConfigureAwait(false))
        {
            using var all = new MemoryStream();
            await stream.CopyToAsync(all, cancel).ConfigureAwait(false);
            return all.ToArray();
        }
    }

    /// <summary>
    /// A file's times checked against the picture subtitles inside the video, and moved when they differ. (Text ones
    /// inside the video would have been read instead of the file.)
    /// </summary>
    private async Task<IReadOnlyList<DialogueCue>> OnTheVideosClock(List<DialogueCue> cues, MediaStream file, MediaSourceInfo source, CancellationToken cancel)
    {
        var pictures = Tracks(source).Where(s => !s.IsExternal && !s.IsTextSubtitleStream).OrderBy(s => SubtitleNames.Rank(s.Language)).ThenBy(s => s.Index).FirstOrDefault();
        if (pictures == null || await LineTimes(source.Path, pictures.Index, cancel).ConfigureAwait(false) is not { Count: > 0 } video)
        {
            return cues;
        }

        var fit = Timing.Fit(cues.Where(c => Subtitles.Spoken(c.Text)).Select(c => c.StartMs), video);
        if (fit == null)
        {
            _log.LogWarning("{File}: its times don't match the video's own subtitles, so facts may come at the wrong moment", file.Path);
            return cues;
        }

        if (fit.Negligible(cues[^1].StartMs))
        {
            return cues;
        }

        _log.LogInformation("{File}: moved {Seconds:0.0} s to match the video", file.Path, fit.MovedBy(0) / 1000);
        return cues.Select(c => (Cue: c, By: fit.MovedBy(c.StartMs))).Where(c => c.Cue.EndMs + c.By > 0)
            .Select(c => c.Cue with { StartMs = Math.Max(0, (long)(c.Cue.StartMs + c.By)), EndMs = (long)(c.Cue.EndMs + c.By) })
            .Where(c => c.EndMs > c.StartMs).ToList();
    }

    /// <summary>When each picture subtitle appears. Reads the whole video, so the answer is kept.</summary>
    private async Task<List<long>> LineTimes(string video, int index, CancellationToken cancel)
    {
        var kept = Path.Combine(_folder, "times-" + Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes($"{video}\n{Stamp(video)}\n{index}")))[..32] + ".json");
        try
        {
            return JsonSerializer.Deserialize<List<long>>(await File.ReadAllTextAsync(kept, cancel).ConfigureAwait(false)) ?? [];
        }
        catch (Exception e) when (e is IOException or JsonException or UnauthorizedAccessException)
        {
            // not read yet
        }

        _log.LogInformation("Checking when the picture subtitles inside {Path} appear. Large files take a few minutes, only the first time", video);
        using var probe = new Process
        {
            StartInfo = new(_encoder.ProbePath) { RedirectStandardOutput = true, UseShellExecute = false, CreateNoWindow = true }
        };
        foreach (var a in new[] { "-v", "error", "-select_streams", index.ToString(CultureInfo.InvariantCulture), "-show_entries", "packet=pts_time,size", "-of", "csv=p=0", video })
        {
            probe.StartInfo.ArgumentList.Add(a);
        }

        using var limit = CancellationTokenSource.CreateLinkedTokenSource(cancel);
        limit.CancelAfter(_probeTime);
        var times = new List<long>();
        try
        {
            probe.Start();
            while (await probe.StandardOutput.ReadLineAsync(limit.Token).ConfigureAwait(false) is { } line)
            {
                var parts = line.Trim().Split(',');
                // a picture that only clears the screen is a few dozen bytes
                if (double.TryParse(parts[0], NumberStyles.Float, CultureInfo.InvariantCulture, out var s) && Math.Abs(s) < 1e9
                    && !(parts.Length > 1 && int.TryParse(parts[1], NumberStyles.None, CultureInfo.InvariantCulture, out var size) && size <= 64))
                {
                    times.Add((long)Math.Round(s * 1000));
                }
            }

            await probe.WaitForExitAsync(limit.Token).ConfigureAwait(false);
        }
        catch (OperationCanceledException)
        {
            probe.Kill(true);
            cancel.ThrowIfCancellationRequested();
            throw new TimeoutException("reading the video took over 45 minutes");
        }

        if (probe.ExitCode != 0)
        {
            return [];
        }

        times.Sort();
        Directory.CreateDirectory(_folder);
        await File.WriteAllTextAsync(kept, JsonSerializer.Serialize(times), cancel).ConfigureAwait(false);
        return times;
    }
}
