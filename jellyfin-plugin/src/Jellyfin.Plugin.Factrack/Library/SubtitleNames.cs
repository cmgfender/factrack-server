using System.Text.RegularExpressions;

namespace Jellyfin.Plugin.Factrack.Library;

/// <summary>What the names of subtitle tracks and files say.</summary>
internal static partial class SubtitleNames
{
    public const string Facts = ".Factrack.zxx.srt";
    public const string WithDialogue = ".Subtitles + Factrack.mis.srt"; // after the facts by name: Jellyfin may start the first by itself

    /// <summary>The ends of the names a Factrack server gives its files, now and before.</summary>
    public static readonly string[] Server = [".zxx.srt", ".mis.srt", Facts, WithDialogue, ".Factrack with dialogue.mis.srt"];

    private static readonly HashSet<string> _partial = ["forced", "foreign", "commentary", "commentaries", "trivia"];
    private static readonly HashSet<string> _someLines = ["signs", "sign", "songs", "song", "lyrics", "karaoke"];
    private static readonly HashSet<string> _whole = ["full", "dialogue", "dialog"];

    /// <summary>
    /// A track that isn't the film's dialogue: forced (only the foreign bits), a commentary, signs and songs, lyrics or
    /// karaoke. Words of the video's own name don't count: a subtitle named after the film Signs is its dialogue.
    /// </summary>
    public static bool Partial(string name, string own)
    {
        var words = NotLetters().Split(name.ToLowerInvariant()).Except(NotLetters().Split(own.ToLowerInvariant())).ToHashSet();
        return words.Overlaps(_partial) || (words.Overlaps(_someLines) && !words.Overlaps(_whole));
    }

    /// <summary>0 for English, 1 when it doesn't say, null for any other language.</summary>
    public static int? Rank(string? language) => language?.ToLowerInvariant() switch
    {
        null or "" or "und" => 1,
        "en" or "eng" or "english" => 0,
        var l when l.StartsWith("en-", StringComparison.Ordinal) || l.StartsWith("en_", StringComparison.Ordinal) => 0,
        _ => null
    };

    /// <summary>The cut a file says it is, from its name or its folder's: {edition-Director's Cut}.</summary>
    public static string? Edition(string video)
        => new[] { Path.GetFileNameWithoutExtension(video), Path.GetFileName(Path.GetDirectoryName(video)) ?? string.Empty }
            .Select(n => EditionTag().Match(n)).Where(m => m.Success).Select(m => m.Groups[1].Value.Trim()).FirstOrDefault(e => e.Length > 0);

    /// <summary>One of Factrack's own tracks, from this plugin, a Factrack server or a player.</summary>
    public static bool Factrack(string path)
    {
        var tags = Path.GetFileName(path).ToLowerInvariant().Split('.');
        return tags.Contains("zxx") || tags.Contains("mis") || tags.Any(t => t is "factrack" or "subtitles + factrack") || Marked(path);
    }

    /// <summary>
    /// The name Radarr or Sonarr leave one of Factrack's files with when they rename its video: without the language
    /// codes, which they don't know, and sometimes with a number. Any other name is one its owner chose.
    /// </summary>
    public static bool Renamed(string path, string video)
    {
        var (name, own) = (Path.GetFileName(path), Path.GetFileNameWithoutExtension(video));
        return name.StartsWith(own, StringComparison.Ordinal) && RenamedEnd().IsMatch(name[own.Length..]);
    }

    /// <summary>Does the file carry Factrack's mark?</summary>
    public static bool Marked(string path)
    {
        try
        {
            using var stream = File.OpenRead(path);
            var head = new byte[65536];
            return head.AsSpan(0, stream.ReadAtLeast(head, head.Length, false)).IndexOf("ⓘ"u8) >= 0;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            return false;
        }
    }

    [GeneratedRegex(@"^\.(Factrack|Subtitles \+ Factrack|Factrack with dialogue)(\.[0-9]+)?\.srt\z")]
    private static partial Regex RenamedEnd();

    [GeneratedRegex("[^a-z]+")]
    private static partial Regex NotLetters();

    [GeneratedRegex(@"\{edition-([^}]+)\}", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant)]
    private static partial Regex EditionTag();
}
