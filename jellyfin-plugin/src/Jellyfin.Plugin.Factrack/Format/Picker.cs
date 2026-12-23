namespace Jellyfin.Plugin.Factrack.Format;

/// <summary>Which of a title's notes to show (SPEC 4 and 5).</summary>
internal static class Picker
{
    public const string DefaultLang = "en";

    /// <summary>Least time between two notes' starts.</summary>
    public static readonly Dictionary<string, long> Levels = new() { ["light"] = 12 * 60_000, ["medium"] = 5 * 60_000, ["heavy"] = 20_000 };

    public static readonly Dictionary<string, string[]> CategoryGroups = new()
    {
        ["trivia"] = ["production", "cast", "music", "location", "adaptation", "history", "reception"],
        ["goofs"] = ["continuity", "factual-error", "crew-visible", "anachronism", "revealing-mistake"],
        ["details"] = ["easter-egg", "reference", "quote"],
        ["other"] = ["other"]
    };

    private static readonly string[] _titleFields = ["title", "ids", "episode", "reference", "editions", "license"];
    private static readonly HashSet<string> _notCompiled = ["lang", "translations", "author", "format"];

    /// <summary>Can a reader use this note at all? Anything else is skipped, never an error.</summary>
    public static bool Usable(object? note)
        => note is Dictionary<string, object?> n && n.Str("id") != null && Json.IsInt(n.Get("start_ms"), 0)
            && Json.IsInt(n.Get("duration_ms"), 1) && n.Str("text") != null;

    /// <summary>The usable notes of a bundle or track, in the file's order.</summary>
    public static IEnumerable<Dictionary<string, object?>> Notes(Dictionary<string, object?>? doc)
        => doc == null ? [] : doc.Arr("notes").Where(Usable).Cast<Dictionary<string, object?>>();

    public static List<Dictionary<string, object?>> InOrder(IEnumerable<Dictionary<string, object?>> notes)
        => notes.OrderBy(n => n.Long("start_ms")).ThenBy(n => (string)n["id"]!, Comparer<string>.Create(Text.Compare)).ToList();

    public static List<string> ExpandCategories(IEnumerable<string> names)
    {
        var all = new SortedSet<string>(StringComparer.Ordinal);
        foreach (var name in names)
        {
            if (CategoryGroups.TryGetValue(name, out var group))
            {
                all.UnionWith(group);
            }
            else if (CategoryGroups.Values.Any(g => g.Contains(name)))
            {
                all.Add(name);
            }
            else
            {
                throw new ArgumentException($"unknown category '{name}'");
            }
        }

        return [.. all];
    }

    /// <summary>Candidates, best first. official: the master's order. all: the master, then every other note.</summary>
    public static List<Dictionary<string, object?>> Ranked(Dictionary<string, object?> bundle, string set)
    {
        var byId = new Dictionary<string, Dictionary<string, object?>>();
        foreach (var n in Notes(bundle))
        {
            byId.TryAdd((string)n["id"]!, n); // the first note with an id wins
        }

        var official = new List<Dictionary<string, object?>>();
        var listed = new HashSet<string>();
        foreach (var i in bundle.Arr("official"))
        {
            if (i is string id && byId.TryGetValue(id, out var n) && listed.Add(id))
            {
                official.Add(n);
            }
        }

        if (set == "official")
        {
            return official;
        }

        return [.. official, .. InOrder(byId.Values.Where(n => !listed.Contains((string)n["id"]!)))
            .OrderBy(n => n.True("reviewed") ? 0 : 1).ThenBy(n => n.Get("origin") is "human" ? 0 : 1)];
    }

    public static Dictionary<string, object?> Compile(
        Dictionary<string, object?> bundle,
        string set = "official",
        string level = "medium",
        string lang = DefaultLang,
        IReadOnlyCollection<string>? categories = null,
        bool spoilers = true)
    {
        var wanted = categories is { Count: > 0 } ? ExpandCategories(categories) : null;
        if (set == "official" && Ranked(bundle, "official").Count == 0)
        {
            set = "all"; // nobody has checked and ranked this title's notes yet: show them all rather than none
        }

        var gap = Levels[level];
        var chosen = new List<Dictionary<string, object?>>();
        foreach (var note in Ranked(bundle, set))
        {
            if ((wanted != null && !wanted.Contains(note.Str("category") ?? "other")) || (!spoilers && note.True("spoiler")))
            {
                continue;
            }

            var words = NoteText(note, lang);
            if (words == null)
            {
                continue;
            }

            long s = note.Long("start_ms"), e = s + note.Long("duration_ms");
            if (chosen.Any(c => Math.Abs(s - c.Long("start_ms")) < gap
                    || (s < c.Long("start_ms") + c.Long("duration_ms") && c.Long("start_ms") < e)))
            {
                continue;
            }

            var kept = new Dictionary<string, object?>();
            foreach (var (k, v) in note)
            {
                if (!_notCompiled.Contains(k))
                {
                    kept[k] = Json.Clone(v);
                }
            }

            foreach (var (k, v) in words)
            {
                kept[k] = v;
            }

            chosen.Add(kept);
        }

        var track = new Dictionary<string, object?> { ["format"] = "factrack/0.2" };
        foreach (var k in _titleFields.Where(bundle.ContainsKey))
        {
            track[k] = Json.Clone(bundle[k]);
        }

        var selection = new Dictionary<string, object?> { ["set"] = set, ["level"] = level };
        if (wanted != null)
        {
            selection["categories"] = wanted.ConvertAll(c => (object?)c);
        }

        if (!spoilers)
        {
            selection["spoilers"] = false;
        }

        track["language"] = lang;
        track["selection"] = selection;
        track["notes"] = InOrder(chosen).ConvertAll(n => (object?)n);
        return track;
    }

    /// <summary>Written by AI (or not said) and not reviewed: shown with a label (SPEC 5).</summary>
    public static bool Unchecked(Dictionary<string, object?> note)
        => (note.Get("origin") is string o ? o : "ai") != "human" && !note.True("reviewed");

    private static Dictionary<string, object?>? NoteText(Dictionary<string, object?> note, string lang)
    {
        var own = note.Str("lang") ?? DefaultLang;
        if (own == lang)
        {
            return new() { ["text"] = note["text"], ["origin"] = note.Str("origin") ?? "ai", ["reviewed"] = note.True("reviewed") };
        }

        var tr = note.Obj("translations").Obj(lang);
        return tr.Str("text") == null
            ? null
            : new() { ["text"] = tr["text"], ["origin"] = tr.Str("origin") ?? "ai", ["reviewed"] = tr.True("reviewed"), ["translated_from"] = own };
    }
}
