using System.Globalization;
using System.Text.RegularExpressions;

namespace Jellyfin.Plugin.Factrack.Format;

/// <summary>What a video file is, from its path and .nfo files (SPEC Appendix D, steps 1 and 2).</summary>
internal sealed record Identity(
    string Kind, string? Key, Dictionary<string, object> Ids, string Title, int? Year, int? Season, int? Episode, string By);

internal static partial class Identifier
{
    private const RegexOptions AnyCase = RegexOptions.IgnoreCase | RegexOptions.CultureInvariant;
    private const string Junk = " \t\n\r\f\v-[](){}.,";
    private static readonly Dictionary<char, char> _pairs = new() { ['('] = ')', ['['] = ']', ['{'] = '}' };

    public static Identity Identify(string path, string? nfo = null, string? showNfo = null)
    {
        var parts = path.Split(['\\', '/'], StringSplitOptions.RemoveEmptyEntries);
        var stem = parts.Length > 0 ? Extension().Replace(parts[^1], string.Empty) : string.Empty;
        var folders = parts.SkipLast(1).Reverse().ToList(); // nearest first
        var episodeNfo = nfo != null && EpisodeNfo().IsMatch(nfo);
        int? season = null, episode = null;
        var m = SxxExx().Match(stem) is { Success: true } sxx ? sxx : NxNn().Match(stem);
        var numbered = false;
        if (m.Success)
        {
            (season, episode) = (Int(m, 1), Int(m, 2));
        }
        else if (episodeNfo)
        {
            (season, episode) = (Int(NfoSeason().Match(nfo!), 1), Int(NfoEpisode().Match(nfo!), 1));
        }

        var inSeason = folders.Count > 0 && SeasonDir().IsMatch(Tidy(folders[0]));
        if (!m.Success) // a show named by date, or by a number with no season: an episode, though which one isn't known
        {
            m = Dated().Matches(stem).FirstOrDefault(d => inSeason || Tidy(CleanName(stem[..d.Index])).Length > 0) ?? Match.Empty;
            if (!m.Success && Numbered().Match(stem) is { Success: true } n && !(Year().Match(n.Groups[1].Value) is { Success: true } y && y.Length == n.Groups[1].Length)
                && !Year().IsMatch(stem[(n.Index + n.Length)..]) && Tidy(CleanName(Group().Replace(stem[..n.Index], string.Empty))).Length > 0
                && (n.Groups[1].Length > 2 || inSeason || !string.IsNullOrEmpty(showNfo) || Group().IsMatch(stem)))
            {
                m = n;
                numbered = true;
                if (season == null && episode == null)
                {
                    episode = Int(n, 1);
                }
            }
        }

        var ids = new Dictionary<string, object>();
        var by = "tag";
        string title;
        int? year;
        string? key;
        var kind = m.Success || inSeason || episodeNfo ? "episode" : "movie";
        foreach (var text in kind == "movie" ? folders.Take(1).Prepend(stem) : folders.Take(2))
        {
            ids = TagIds(text);
            if (ids.Count > 0)
            {
                break;
            }
        }

        if (ids.Count == 0)
        {
            ids = NfoIds(kind == "movie" ? nfo : showNfo);
            by = ids.Count > 0 ? "nfo" : "name";
        }

        if (kind == "movie")
        {
            (title, year) = TitleYear(stem);
            if ((year == null || title.Length == 0) && folders.Count > 0 && TitleYear(folders[0]) is { Title.Length: > 0 } f && (f.Year != null || title.Length == 0))
            {
                (title, year) = f;
            }

            key = ids.TryGetValue("imdb", out var imdb) ? $"movies/{imdb}" : ids.TryGetValue("tmdb", out var tmdb) ? $"movies/tmdb-{tmdb}" : null;
        }
        else
        {
            var showDir = inSeason && folders.Count > 1 ? folders[1] : folders.Count > 0 && !inSeason ? folders[0] : string.Empty;
            var before = m.Success ? stem[..m.Index] : string.Empty;
            before = Tidy(CleanName(numbered ? Group().Replace(before, string.Empty) : before));
            (title, year) = before.Length > 0 ? TitleYear(before) : (string.Empty, null);
            if (title.Length == 0 && showDir.Length > 0)
            {
                (title, year) = TitleYear(showDir);
            }

            var show = ShowKey(ids);
            key = show != null && season != null && episode != null ? EpisodePath(show, season.Value, episode.Value) : null;
        }

        return new Identity(kind, key, ids, title, year, season, episode, by);
    }

    public static string EpisodePath(string show, int season, int episode) => FormattableString.Invariant($"tv/{show}/s{season:00}e{episode:00}");

    private static string? ShowKey(Dictionary<string, object> ids)
        => ids.TryGetValue("imdb", out var i) ? (string)i : ids.TryGetValue("tmdb", out var t) ? $"tmdb-{t}" : ids.TryGetValue("tvdb", out var v) ? $"tvdb-{v}" : null;

    private static int? Int(Match m, int group) => m.Success ? int.Parse(m.Groups[group].Value, CultureInfo.InvariantCulture) : null;

    private static void AddId(Dictionary<string, object> ids, string kind, string value)
    {
        kind = kind.ToLowerInvariant();
        if (ids.ContainsKey(kind))
        {
            return;
        }

        if (kind == "imdb" && ImdbId().IsMatch(value))
        {
            ids[kind] = value.ToLowerInvariant();
        }
        else if (kind != "imdb" && NumberId().IsMatch(value))
        {
            ids[kind] = long.Parse(value, CultureInfo.InvariantCulture);
        }
    }

    private static Dictionary<string, object> TagIds(string text)
    {
        var ids = new Dictionary<string, object>();
        foreach (Match m in Tag().Matches(text))
        {
            AddId(ids, m.Groups[1].Value, m.Groups[2].Value);
        }

        if (!ids.ContainsKey("imdb") && BareImdb().Match(text) is { Success: true } bare)
        {
            AddId(ids, "imdb", bare.Groups[1].Value);
        }

        return ids;
    }

    private static Dictionary<string, object> NfoIds(string? nfo)
    {
        var ids = new Dictionary<string, object>();
        if (string.IsNullOrEmpty(nfo))
        {
            return ids;
        }

        foreach (var m in NfoUnique().Matches(nfo).Concat(NfoId().Matches(nfo)))
        {
            AddId(ids, m.Groups[1].Value, m.Groups[2].Value.Trim());
        }

        if (!ids.ContainsKey("imdb") && BareImdb().Match(nfo) is { Success: true } bare)
        {
            AddId(ids, "imdb", bare.Groups[1].Value);
        }

        if (!ids.ContainsKey("tmdb") && NfoTmdbUrl().Match(nfo) is { Success: true } url)
        {
            AddId(ids, "tmdb", url.Groups[1].Value);
        }

        return ids;
    }

    private static string CleanName(string s)
    {
        s = Tag().Replace(s, " ");
        return s.Contains(' ', StringComparison.Ordinal) ? s.Replace('_', ' ') : s.Replace('.', ' ').Replace('_', ' ');
    }

    /// <summary>
    /// Spaces, dashes, dots, commas and brackets trimmed from both ends, except a bracket that is part of the name:
    /// "The Office (US)" and "(500) Days of Summer" keep theirs.
    /// </summary>
    private static string Tidy(string s)
    {
        s = Blanks().Replace(s, " ").Trim();
        while (s.Length > 0 && Junk.Contains(s[^1], StringComparison.Ordinal))
        {
            var opener = _pairs.FirstOrDefault(p => p.Value == s[^1]).Key;
            if (opener != default && s.Count(c => c == opener) >= s.Count(c => c == s[^1]))
            {
                break; // a closing bracket that closes one earlier on
            }

            s = s[..^1];
        }

        while (s.Length > 0 && Junk.Contains(s[0], StringComparison.Ordinal))
        {
            if (_pairs.TryGetValue(s[0], out var closer) && s.Count(c => c == closer) >= s.Count(c => c == s[0]))
            {
                break; // an opening bracket that is closed later on
            }

            s = s[1..];
        }

        return s;
    }

    private static (string Title, int? Year) TitleYear(string name)
    {
        var s = CleanName(name);
        var year = Year().Matches(s).LastOrDefault(m => Tidy(s[..m.Index]).Length > 0);
        if (year != null)
        {
            return (Tidy(s[..year.Index]), Int(year, 1));
        }

        var r = Release().Match(s);
        return (Tidy(r.Success ? s[..r.Index] : s), null);
    }

    [GeneratedRegex(@"[\[{](imdb|tmdb|tvdb)(?:id)?[-=](tt[0-9]{7,9}|[0-9]{1,12})[\]}]", AnyCase)]
    private static partial Regex Tag();

    [GeneratedRegex("(?<![a-z0-9])(tt[0-9]{7,9})(?![a-z0-9])", AnyCase)]
    private static partial Regex BareImdb();

    [GeneratedRegex("(?<![a-z0-9])s([0-9]{1,3})[ ._-]?e([0-9]{1,4})", AnyCase)]
    private static partial Regex SxxExx();

    [GeneratedRegex("(?<![a-z0-9])([0-9]{1,2})x([0-9]{2,3})(?![a-z0-9])", AnyCase)]
    private static partial Regex NxNn();

    [GeneratedRegex(@"(?<![a-z0-9])(?:18[89][0-9]|19[0-9][0-9]|20[0-9][0-9])([ ._-])(?:0[1-9]|1[0-2])\1(?:0[1-9]|[12][0-9]|3[01])(?![a-z0-9])", AnyCase)]
    private static partial Regex Dated();

    [GeneratedRegex(@" - ([0-9]{2,4})(?:v[0-9])?(?=$| *[\[(]| +- )", AnyCase)]
    private static partial Regex Numbered();

    [GeneratedRegex(@"^(?:\s*\[[^\]]*\])+")]
    private static partial Regex Group();

    [GeneratedRegex(@"^(?:(?:season|series|staffel|saison|temporada)[ ._-]*[0-9]{1,4}|specials|s[0-9]{1,3})\z", AnyCase)]
    private static partial Regex SeasonDir();

    [GeneratedRegex("(?<![0-9])(18[89][0-9]|19[0-9][0-9]|20[0-9][0-9])(?![0-9]|x[0-9])", AnyCase)]
    private static partial Regex Year();

    [GeneratedRegex(@"(?<![a-z0-9])(2160p|1080p|1080i|720p|576p|480p|4k|uhd|bluray|blu-ray|bdrip|brrip|bdremux|web-dl|webdl|webrip|hdtv|dvdrip|dvd|remux|x264|x265|h264|h265|h\.264|h\.265|hevc|avc|hdr|hdr10|dv|proper|repack|extended|unrated|imax)(?![a-z0-9])", AnyCase)]
    private static partial Regex Release();

    [GeneratedRegex(@"\.[a-z0-9]{2,5}$", AnyCase)]
    private static partial Regex Extension();

    [GeneratedRegex(@"<uniqueid\b[^>]*\btype\s*=\s*[""'](imdb|tmdb|tvdb)[""'][^>]*>\s*([^<\s]+)\s*</uniqueid>", AnyCase)]
    private static partial Regex NfoUnique();

    [GeneratedRegex(@"<(imdb|tmdb|tvdb)id>\s*([^<\s]+)\s*<", AnyCase)]
    private static partial Regex NfoId();

    [GeneratedRegex(@"themoviedb\.org/(?:movie|tv)/([0-9]{1,12})", AnyCase)]
    private static partial Regex NfoTmdbUrl();

    [GeneratedRegex(@"<season>\s*([0-9]{1,4})\s*</season>", AnyCase)]
    private static partial Regex NfoSeason();

    [GeneratedRegex(@"<episode>\s*([0-9]{1,4})\s*</episode>", AnyCase)]
    private static partial Regex NfoEpisode();

    [GeneratedRegex(@"<episodedetails\b", AnyCase)]
    private static partial Regex EpisodeNfo();

    [GeneratedRegex(@"^tt[0-9]{7,9}\z", AnyCase)]
    private static partial Regex ImdbId();

    [GeneratedRegex(@"^[1-9][0-9]{0,11}\z")]
    private static partial Regex NumberId();

    [GeneratedRegex(@"[ \t]+")]
    private static partial Regex Blanks();
}
