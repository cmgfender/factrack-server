using System.Globalization;
using System.Text;
using System.Text.RegularExpressions;

namespace Jellyfin.Plugin.Factrack.Format;

/// <summary>Characters, words and widths, counted by code point exactly as the other Factrack libraries do.</summary>
internal static partial class Text
{
    private const string FoldFrom =
        "ςàáâãäåçèéêëìíîïñòóôõöùúûüýÿāăąćĉċčďēĕėęěĝğġģĥĩīĭįĵķĺļľŀńņňŉōŏőŕŗřśŝşšţťũūŭůűųŵŷźżžſơưǎǐǒǔǖǘǚǜǟǡǧǩǫǭǰǵǹǻ" +
        "ȁȃȅȇȉȋȍȏȑȓȕȗșțȟȧȩȫȭȯȱȳ";

    private const string FoldTo =
        "σaaaaaaceeeeiiiinooooouuuuyyaaaccccdeeeeegggghiiiijkllllnnnnooorrrssssttuuuuuuwyzzzsouaiouuuuuaagkoojgnaaaeeiioorruusthaeooooy";

    // Whitespace exactly as JavaScript's \s, so every library trims and collapses the same characters.
    public const string Ws = @"\t\n\x0b\x0c\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff";

    private static readonly Dictionary<char, char> _fold = FoldFrom.Zip(FoldTo).ToDictionary(p => p.First, p => p.Second);

    // Chinese and Japanese write without spaces: each character counts as a word and takes two columns (SPEC 2).
    private static readonly (int From, int To)[] _wide =
    [
        (0x2E80, 0x2FFF), (0x3001, 0x303F), (0x3040, 0x31FF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF),
        (0xF900, 0xFAFF), (0xFE30, 0xFE4F), (0xFF00, 0xFFEF), (0x20000, 0x3FFFF)
    ];

    // Also two columns, but written with spaces between words: Hangul, and emoji.
    private static readonly (int From, int To)[] _double =
    [
        (0x1100, 0x115F), (0xA960, 0xA97F), (0xAC00, 0xD7A3), (0x1F300, 0x1F64F), (0x1F680, 0x1F6FF),
        (0x1F900, 0x1F9FF), (0x1FA70, 0x1FAFF)
    ];

    [GeneratedRegex("[" + Ws + "]+")]
    private static partial Regex WsRun();

    [GeneratedRegex("^[" + Ws + "]+|[" + Ws + @"]+\z")]
    private static partial Regex WsEnds();

    public static string Trim(string s) => WsEnds().Replace(s, string.Empty);

    public static string Clean(string s) => Trim(WsRun().Replace(s, " "));

    /// <summary>The code points of a string, each as a string of its own.</summary>
    public static IEnumerable<string> Points(string s)
    {
        for (var i = 0; i < s.Length; i++)
        {
            if (char.IsHighSurrogate(s[i]) && i + 1 < s.Length && char.IsLowSurrogate(s[i + 1]))
            {
                yield return s.Substring(i++, 2);
            }
            else
            {
                yield return s[i].ToString();
            }
        }
    }

    public static int Code(string point) => point.Length == 2 ? char.ConvertToUtf32(point[0], point[1]) : point[0];

    public static int Length(string s) => Points(s).Count();

    public static bool IsWide(string point)
    {
        var o = Code(point);
        return o >= 0x2E80 && _wide.Any(r => r.From <= o && o <= r.To);
    }

    public static int Columns(string s)
    {
        var n = 0;
        foreach (var p in Points(s))
        {
            var o = Code(p);
            n += o >= 0x1100 && (IsWide(p) || _double.Any(r => r.From <= o && o <= r.To)) ? 2 : 1;
        }

        return n;
    }

    /// <summary>Words of a line for matching: lowercase, accents folded, anything but letters and digits is a space.</summary>
    public static string[] Words(string text)
    {
        var s = new StringBuilder(text.Length + 8);
        foreach (var raw in Points(text))
        {
            // U+0130 is the one letter whose lowercase is two characters: an i, then a dot that isn't a letter
            var p = raw == "\u0130" ? "i\u0307" : Lower(raw);
            foreach (var ch in p.Length == 1 || char.IsSurrogate(p[0]) ? [p] : Points(p))
            {
                var c = ch.Length == 1 && _fold.TryGetValue(ch[0], out var plain) ? plain.ToString() : ch;
                if (!IsAlnum(c))
                {
                    s.Append(' ');
                }
                else if (IsWide(c))
                {
                    s.Append(' ').Append(c).Append(' ');
                }
                else
                {
                    s.Append(c);
                }
            }
        }

        return s.ToString().Split(' ', StringSplitOptions.RemoveEmptyEntries);
    }

    /// <summary>Ids sort by code point, not by UTF-16 unit.</summary>
    public static int Compare(string a, string b)
    {
        for (var i = 0; i < a.Length && i < b.Length; i++)
        {
            if (a[i] != b[i])
            {
                bool sa = char.IsSurrogate(a[i]), sb = char.IsSurrogate(b[i]);
                return sa == sb ? a[i].CompareTo(b[i]) : sa ? 1 : -1;
            }
        }

        return a.Length.CompareTo(b.Length);
    }

    private static string Lower(string p)
        => p.Length == 2 ? new Rune(p[0], p[1]) is var r ? Rune.ToLowerInvariant(r).ToString() : p : char.ToLowerInvariant(p[0]).ToString();

    private static bool IsAlnum(string p)
        => (p.Length == 2 ? CharUnicodeInfo.GetUnicodeCategory(Code(p)) : CharUnicodeInfo.GetUnicodeCategory(p[0])) is
            UnicodeCategory.UppercaseLetter or UnicodeCategory.LowercaseLetter or UnicodeCategory.TitlecaseLetter
            or UnicodeCategory.ModifierLetter or UnicodeCategory.OtherLetter or UnicodeCategory.DecimalDigitNumber
            or UnicodeCategory.LetterNumber or UnicodeCategory.OtherNumber;
}
