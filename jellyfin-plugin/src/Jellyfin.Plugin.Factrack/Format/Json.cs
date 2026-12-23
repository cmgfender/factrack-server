using System.Text.Json;

namespace Jellyfin.Plugin.Factrack.Format;

/// <summary>
/// Factrack files as plain objects: a dictionary, a list, a string, a bool, a long, a double or null. Files come from
/// anywhere and are read tolerantly (SPEC 11.1): a field of the wrong type counts as missing, it is never an error.
/// </summary>
internal static class Json
{
    public const long MaxExact = (1L << 53) - 1;

    private static readonly JsonDocumentOptions _options = new() { MaxDepth = 64 };

    public static object? Parse(ReadOnlyMemory<byte> utf8)
    {
        using var doc = JsonDocument.Parse(utf8, _options);
        return Read(doc.RootElement);
    }

    public static object? Parse(string text)
    {
        using var doc = JsonDocument.Parse(text, _options);
        return Read(doc.RootElement);
    }

    public static object? Read(JsonElement e)
    {
        switch (e.ValueKind)
        {
            case JsonValueKind.Object:
                var map = new Dictionary<string, object?>();
                foreach (var p in e.EnumerateObject())
                {
                    map[p.Name] = Read(p.Value);
                }

                return map;
            case JsonValueKind.Array:
                var list = new List<object?>(e.GetArrayLength());
                foreach (var x in e.EnumerateArray())
                {
                    list.Add(Read(x));
                }

                return list;
            case JsonValueKind.String:
                return e.GetString();
            case JsonValueKind.True:
                return true;
            case JsonValueKind.False:
                return false;
            case JsonValueKind.Number:
                if (e.TryGetInt64(out var whole))
                {
                    return whole;
                }

                // JSON has one kind of number, so 1000.0 is the whole number 1000 (SPEC 11.1)
                var d = e.GetDouble();
                return Math.Abs(d) <= MaxExact && Math.Floor(d) == d ? (long)d : d;
            default:
                return null;
        }
    }

    public static object? Clone(object? v) => v switch
    {
        Dictionary<string, object?> d => Clone(d),
        List<object?> l => l.ConvertAll(Clone),
        _ => v
    };

    public static Dictionary<string, object?> Clone(Dictionary<string, object?> d)
    {
        var copy = new Dictionary<string, object?>(d.Count);
        foreach (var (k, v) in d)
        {
            copy[k] = Clone(v);
        }

        return copy;
    }

    public static Dictionary<string, object?> Dict(object? v) => v as Dictionary<string, object?> ?? [];

    public static List<object?> List(object? v) => v as List<object?> ?? [];

    public static object? Get(this Dictionary<string, object?> d, string key) => d.GetValueOrDefault(key);

    public static Dictionary<string, object?> Obj(this Dictionary<string, object?> d, string key) => Dict(d.Get(key));

    public static List<object?> Arr(this Dictionary<string, object?> d, string key) => List(d.Get(key));

    /// <summary>The string there, or null when it is missing, empty or not a string.</summary>
    public static string? Str(this Dictionary<string, object?> d, string key) => d.Get(key) is string { Length: > 0 } s ? s : null;

    public static bool True(this Dictionary<string, object?> d, string key) => d.Get(key) is true;

    public static bool IsInt(object? v, long least) => v is long n && n >= least;

    public static long Long(this Dictionary<string, object?> d, string key) => (long)d[key]!;
}
