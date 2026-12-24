using System.Globalization;
using System.Numerics;
using System.Text;
using System.Text.RegularExpressions;

namespace Jellyfin.Plugin.Factrack.Format;

/// <summary>A line of dialogue as read from a file, keeping its italics for the combined track.</summary>
internal sealed record DialogueCue(long StartMs, long EndMs, string Text, IReadOnlyList<string> Lines, IReadOnlyList<string> Styled)
{
    public Cue ToCue() => new(StartMs, EndMs, Text, Lines);
}

/// <summary>Reading subtitles.</summary>
internal static partial class Subtitles
{
    public const long TsZero = 900_000; // the MPEG-TS time (90 kHz) of a stream's start in HLS

    private const int LongestLine = 2000; // no one can read more at once; a damaged or made-up file can hold millions

    private static readonly Dictionary<string, string> _named = new()
    {
        ["amp"] = "&", ["lt"] = "<", ["gt"] = ">", ["quot"] = "\"", ["apos"] = "'", ["nbsp"] = "\u00a0", ["lrm"] = "\u200e", ["rlm"] = "\u200f"
    };

    [GeneratedRegex(@"(?:([0-9]+):)?([0-9]{2}):([0-9]{2})[,.]([0-9]{1,3})")]
    private static partial Regex Time();

    [GeneratedRegex(@"([0-9]+):([0-9]{1,2}):([0-9]{1,2})[,.]([0-9]{1,3})")]
    private static partial Regex LooseTime(); // real files have 00:00:0,500

    [GeneratedRegex(@"<[^>]+>|\{\\[^}]*\}")]
    private static partial Regex Tags();

    [GeneratedRegex(@"<\s*(/?)\s*i\s*>|\{\\i([01])\}", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant)]
    private static partial Regex Italic(); // <i>, </i>, and the {\i1} {\i0} of converted ASS files

    [GeneratedRegex(@"<i>(\s*)</i>")]
    private static partial Regex EmptyItalic();

    [GeneratedRegex("&(amp|lt|gt|quot|apos|nbsp|lrm|rlm);|&#([0-9]+);|&#[xX]([0-9a-fA-F]+);")]
    private static partial Regex Entity();

    [GeneratedRegex(@"\r?\n[" + Text.Ws + @"]*\r?\n")]
    private static partial Regex Blocks();

    [GeneratedRegex(@"\r?\n[ \t\f\v\u00a0\u3000]*\r?\n")]
    private static partial Regex LooseBlocks();

    [GeneratedRegex(@"\r?\n")]
    private static partial Regex LineEnd();

    [GeneratedRegex(@"\r+\n")]
    private static partial Regex WindowsEnd();

    [GeneratedRegex(@"\[[^\]]*\]|\([^)]*\)|[♪#*]|^[A-Z][A-Z .'-]*:")]
    private static partial Regex Sounds();

    [GeneratedRegex("[A-Za-z0-9]")]
    private static partial Regex AsciiWord();

    [GeneratedRegex(@"^[0-9]+\z")]
    private static partial Regex Digits();

    /// <summary>SubRip or WebVTT text as cues, exactly per the spec (6.1).</summary>
    public static List<Cue> Parse(string text, long tsZero = TsZero)
    {
        var cues = new List<Cue>();
        text = text.StartsWith('\ufeff') ? text[1..] : text;
        var vtt = text.StartsWith("WEBVTT", StringComparison.Ordinal);
        var blocks = Blocks().Split(Text.Trim(text));
        var shift = vtt ? TimestampShift(blocks[0], tsZero) : 0;
        foreach (var lines in Pieces(blocks, Text.Trim, Time()))
        {
            var t = lines.FindIndex(l => l.Contains("-->", StringComparison.Ordinal));
            if (t < 0)
            {
                continue;
            }

            var times = lines[t].Split("-->", 2).Select(x => Time().Match(x)).ToList();
            if (times.Any(m => !m.Success || m.Groups[1].Length > 6))
            {
                continue; // not a time, or an hours figure no video has
            }

            var body = lines.Skip(t + 1).Select(l => Tags().Replace(l, string.Empty))
                .Select(l => Text.Trim(vtt ? Entity().Replace(l, Decoded) : l)).Where(l => l.Length > 0).ToList();
            if (body.Count > 0)
            {
                cues.Add(new Cue(Math.Max(0, Ms(times[0]) + shift), Math.Max(0, Ms(times[1]) + shift), string.Join(' ', body), body));
            }
        }

        return cues;
    }

    /// <summary>
    /// A subtitle file as real libraries have them: any text encoding, loose times, lines out of order. Keeps italics.
    /// </summary>
    public static List<DialogueCue> ReadFile(byte[] raw)
    {
        var text = Decode(raw);
        text = text.StartsWith('\ufeff') ? text[1..] : text;
        // Line ends as Windows (CRLF), doubled by a second conversion (CR CR LF) or as classic Mac OS (CR alone)
        text = WindowsEnd().Replace(text, "\n").Replace('\r', '\n');
        text = string.Join('\n', text.Split('\n').Where(l => l.Length <= LongestLine));
        var cues = new List<DialogueCue>();
        foreach (var lines in Pieces(LooseBlocks().Split(text.Trim()), s => s.Trim(), LooseTime()))
        {
            var t = lines.FindIndex(l => Timing(l, LooseTime()));
            if (t < 0)
            {
                continue;
            }

            var times = lines[t].Split("-->", 2).Select(x => LooseTime().Match(x)).ToList();
            var (plain, styled) = Styled(lines.Skip(t + 1));
            if (plain.Count == 0 || plain.Sum(l => l.Length) > LongestLine || times.Any(m => m.Groups[1].Length > 6))
            {
                continue;
            }

            long start = Ms(times[0]), end = Ms(times[1]);
            if (end > start) // a damaged or empty timing must not count as dialogue
            {
                cues.Add(new DialogueCue(start, end, string.Join(' ', plain), plain, styled));
            }
        }

        // In time order: an ad at 0:00:00 at the end of the file must not end up last, where it would pass for the runtime
        return cues.OrderBy(c => c.StartMs).ToList();
    }

    /// <summary>False for lines that are only a sound or music: a disc's own subtitles usually leave those out.</summary>
    public static bool Spoken(string text) => AsciiWord().IsMatch(Sounds().Replace(text, string.Empty));

    private static string Decode(byte[] raw)
    {
        // UTF-32 and UTF-16, with a byte-order mark (Windows subtitle tools write these) or without one (zero bytes
        // give them away). A file cut short is read as far as it goes.
        string From(Encoding e, int skip) => e.GetString(raw, skip, raw.Length - skip).TrimEnd('\ufffd');
        var head = raw.AsSpan(0, Math.Min(raw.Length, 4096));
        if (head.StartsWith(new byte[] { 0xff, 0xfe, 0, 0 }) || head.StartsWith(new byte[] { 0, 0, 0xfe, 0xff }))
        {
            return From(new UTF32Encoding(raw[0] == 0, false), 4);
        }

        if (head.StartsWith(new byte[] { 0xff, 0xfe }) || head.StartsWith(new byte[] { 0xfe, 0xff }))
        {
            return From(new UnicodeEncoding(raw[0] == 0xfe, false), 2);
        }

        if (raw.Length >= 4 && head.Count((byte)0) * 3 > head.Length)
        {
            var triples = 0;
            for (var i = 0; i + 2 < head.Length; i++)
            {
                if (head[i] == 0 && head[i + 1] == 0 && head[i + 2] == 0)
                {
                    triples++;
                    i += 2;
                }
            }

            return triples * 6 > head.Length
                ? From(new UTF32Encoding(!(raw[1] == 0 && raw[2] == 0 && raw[3] == 0), false), 0)
                : From(new UnicodeEncoding(raw[1] != 0, false), 0);
        }

        try
        {
            return new UTF8Encoding(false, true).GetString(raw);
        }
        catch (DecoderFallbackException)
        {
            return CodePagesEncodingProvider.Instance.GetEncoding(1252)!.GetString(raw);
        }
    }

    private static (List<string> Plain, List<string> Styled) Styled(IEnumerable<string> lines)
    {
        // Italics may open on one line and close on a later one; each styled line opens and closes its own.
        var plain = new List<string>();
        var styled = new List<string>();
        var italic = false;
        bool On(Match m) => m.Groups[2].Success ? m.Groups[2].Value == "1" : m.Groups[1].Length == 0;
        foreach (var line in lines)
        {
            var words = Tags().Replace(line, string.Empty).Trim();
            var marks = Italic().Matches(line);
            if (words.Length == 0)
            {
                italic = marks.Count > 0 ? On(marks[^1]) : italic; // a line of tags only can still switch italics
                continue;
            }

            var s = new StringBuilder(italic ? "<i>" : string.Empty);
            var pos = 0;
            foreach (Match m in marks)
            {
                s.Append(Tags().Replace(line[pos..m.Index], string.Empty));
                if (On(m) != italic)
                {
                    italic = !italic;
                    s.Append(italic ? "<i>" : "</i>");
                }

                pos = m.Index + m.Length;
            }

            s.Append(Tags().Replace(line[pos..], string.Empty)).Append(italic ? "</i>" : string.Empty);
            plain.Add(words);
            styled.Add(EmptyItalic().Replace(s.ToString().Trim(), "$1"));
        }

        return (plain, styled);
    }

    private static string Decoded(Match m)
    {
        if (m.Groups[1].Success)
        {
            return _named[m.Groups[1].Value];
        }

        var code = m.Groups[2].Success
            ? BigInteger.Parse(m.Groups[2].Value, CultureInfo.InvariantCulture)
            : BigInteger.Parse("0" + m.Groups[3].Value, NumberStyles.HexNumber, CultureInfo.InvariantCulture);
        return code > 0 && code <= 0x10FFFF && (code < 0xD800 || code > 0xDFFF) ? char.ConvertFromUtf32((int)code) : m.Value;
    }

    /// <summary>The shift an HLS WebVTT segment's X-TIMESTAMP-MAP header gives its cue times.</summary>
    private static long TimestampShift(string header, long tsZero)
    {
        foreach (var line in LineEnd().Split(header).Select(Text.Trim))
        {
            if (!line.StartsWith("X-TIMESTAMP-MAP=", StringComparison.Ordinal))
            {
                continue;
            }

            BigInteger? local = null, ts = null;
            foreach (var part in line["X-TIMESTAMP-MAP=".Length..].Split(','))
            {
                var colon = part.IndexOf(':', StringComparison.Ordinal);
                var k = Text.Trim(colon < 0 ? part : part[..colon]);
                var v = Text.Trim(colon < 0 ? string.Empty : part[(colon + 1)..]);
                if (k == "LOCAL" && Time().Match(v) is { Success: true } t && t.Length == v.Length && t.Groups[1].Length <= 9)
                {
                    local = Ms(t);
                }
                else if (k == "MPEGTS" && Digits().IsMatch(v))
                {
                    ts = BigInteger.Parse(v, CultureInfo.InvariantCulture);
                }
            }

            if (local is { } l && ts is { } m)
            {
                var d = m - tsZero;
                var shift = (d - ((d % 90) + 90) % 90) / 90 - l;
                return shift > Json.MaxExact ? Json.MaxExact : shift < -Json.MaxExact ? -Json.MaxExact : (long)shift;
            }
        }

        return 0;
    }

    private static long Ms(Match m)
    {
        long N(int g) => m.Groups[g].Success ? long.Parse(m.Groups[g].Value, CultureInfo.InvariantCulture) : 0;
        return (((N(1) * 60) + N(2)) * 60 + N(3)) * 1000 + long.Parse(m.Groups[4].Value.PadRight(3, '0'), CultureInfo.InvariantCulture);
    }

    private static bool Timing(string line, Regex time)
        => line.Split("-->", 2) is { Length: 2 } sides && time.IsMatch(sides[0]) && time.IsMatch(sides[1]);

    /// <summary>
    /// Each block's non-empty lines; a block holding a second timing line (a file missing the blank line between two
    /// cues) is cut there, and a cue number on the line before it goes with the new cue.
    /// </summary>
    private static IEnumerable<List<string>> Pieces(string[] blocks, Func<string, string> trim, Regex time)
    {
        foreach (var block in blocks)
        {
            var current = new List<string>();
            var seen = false;
            foreach (var line in LineEnd().Split(block).Where(l => trim(l).Length > 0))
            {
                var timing = Timing(line, time);
                if (seen && timing)
                {
                    var next = new List<string>();
                    if (current.Count > 1 && Digits().IsMatch(trim(current[^1])))
                    {
                        next.Add(current[^1]);
                        current.RemoveAt(current.Count - 1);
                    }

                    yield return current;
                    current = next;
                }

                seen |= timing;
                current.Add(line);
            }

            yield return current;
        }
    }
}
