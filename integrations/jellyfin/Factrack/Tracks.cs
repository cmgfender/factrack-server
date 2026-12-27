using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace Jellyfin.Plugin.Factrack;

internal sealed record Target(Guid Id, string? Imdb, int? Season, int? Number, long? RuntimeMs)
{
    public string? Key => Imdb is null || !Regex.IsMatch(Imdb, @"\Att[0-9]{5,12}\z") ? null :
        Season is null ? "movies/" + Imdb :
        FormattableString.Invariant($"tv/{Imdb}/s{Season:00}e{Number:00}");

    public Uri? Address(string source, string server, string level)
    {
        if (source == "Community" && Key != null && level is "light" or "medium" or "heavy")
            return new Uri($"https://raw.githubusercontent.com/cmgfender/factrack/dist/{Key}/official-{level}.en.json");
        if (source != "Server" || Id == Guid.Empty || !Uri.TryCreate(server.Trim(), UriKind.Absolute, out var root)
            || root.Scheme is not ("http" or "https") || root.UserInfo.Length != 0
            || root.Query.Length != 0 || root.Fragment.Length != 0)
            return null;
        return new Uri($"{root.AbsoluteUri.TrimEnd('/')}/api/v1/media/jellyfin/{Id:N}/notes?lang=en");
    }
}

internal sealed record Track(byte[] Data, int Count, bool Fitted)
{
    private static string Stamp(long ms) => FormattableString.Invariant(
        $"{ms / 3600000:00}:{ms / 60000 % 60:00}:{ms / 1000 % 60:00},{ms % 1000:000}");

    private static string? Text(JsonElement el, string name) =>
        el.ValueKind == JsonValueKind.Object && el.TryGetProperty(name, out var v) &&
        v.ValueKind == JsonValueKind.String ? v.GetString() : null;

    private static long? Number(JsonElement el, string name) =>
        el.ValueKind == JsonValueKind.Object && el.TryGetProperty(name, out var v) &&
        v.ValueKind == JsonValueKind.Number && v.TryGetInt64(out var n) ? n : null;

    public static Track? Read(JsonElement root, Target target, bool community)
    {
        if (Text(root, "language") != "en" || !root.TryGetProperty("notes", out var notes)
            || notes.ValueKind != JsonValueKind.Array || notes.GetArrayLength() > 3000)
            return null;
        if (community)
        {
            if (target.Key == null || !root.TryGetProperty("ids", out var ids) || Text(ids, "imdb") != target.Imdb
                || !root.TryGetProperty("selection", out var selection) || Text(selection, "set") != "official")
                return null;
            root.TryGetProperty("episode", out var episode);
            if (target.Season.HasValue
                ? Number(episode, "season") != target.Season || Number(episode, "episode") != target.Number
                : episode.ValueKind is not (JsonValueKind.Undefined or JsonValueKind.Null))
                return null;
            if (target.RuntimeMs is > 0 && root.TryGetProperty("reference", out var reference)
                && Number(reference, "runtime_ms") is long runtime && runtime > 0
                && Math.Abs(runtime - target.RuntimeMs.Value) > Math.Max(90000, runtime / 20))
                return null;
        }
        else
        {
            var key = Text(root, "key");
            if (string.IsNullOrEmpty(key) || (target.Key != null && key != target.Key))
                return null;
        }

        var cues = new List<(long Start, long End, string Body)>();
        foreach (var n in notes.EnumerateArray())
        {
            if (Number(n, "start_ms") is not long start || start < 0 || start >= 86400000 ||
                Number(n, "duration_ms") is not long length || length <= 0 || length > 120000 ||
                Text(n, "text") is not string raw || raw.Length > 2000)
                continue;
            var end = start + length;
            if (target.RuntimeMs is > 0) end = Math.Min(end, target.RuntimeMs.Value);
            var body = Regex.Replace(raw, @"[\s\p{Cc}]+", " ").Trim()
                .Replace('<', '‹').Replace('>', '›').Replace('{', '(').Replace('}', ')').Replace('\\', '/');
            if (end > start && body.Length != 0)
                cues.Add((start, end, body));
        }

        var output = new StringBuilder();
        var count = 0;
        long lastEnd = 0;
        foreach (var cue in cues.OrderBy(c => c.Start))
        {
            if (cue.Start < lastEnd) continue;
            output.Append(++count).Append('\n').Append(Stamp(cue.Start)).Append(" --> ")
                .Append(Stamp(cue.End)).Append("\nⓘ ").Append(cue.Body).Append("\n\n");
            lastEnd = cue.End;
        }
        bool fitted = !community && root.TryGetProperty("fitted_to_file", out var fit) && fit.ValueKind == JsonValueKind.True;
        return count == 0 ? null : new Track(Encoding.UTF8.GetBytes(output.ToString()), count, fitted);
    }
}
