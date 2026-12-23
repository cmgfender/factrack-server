using System.Text;
using System.Text.RegularExpressions;

namespace Jellyfin.Plugin.Factrack.Format;

/// <summary>Tracks as subtitle files (SPEC 8).</summary>
internal static partial class Renderer
{
    public const string DefaultPrefix = "ⓘ ";
    private const string UncheckedLabel = "AI, not checked"; // SPEC 5: on every AI-written note no person has checked
    private const int LineWidth = 42;
    private const int LinesPerPage = 2;
    private const int MinWidth = 21; // the narrowest width a note is re-wrapped at to fill its pages evenly
    private const char Nbsp = '\u00a0';

    // A line may not start with closing punctuation, or end with opening punctuation (kinsoku shori).
    private const string NoStart = "、。，．・：；？！ー）」』】〕〉》〙〗｝］〟’”ゝゞヽヾぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮヵヶ";
    private const string NoEnd = "（「『【〔〈《〘〖｛［〝‘“";

    [GeneratedRegex("[\u0000-\u0008\u000e-\u001f\u007f-\u009f]")]
    private static partial Regex Controls();

    public static string ToSrt(Dictionary<string, object?> track, string prefix = DefaultPrefix)
        => string.Join('\n', NotePages(track, prefix).Select((p, i) => $"{i + 1}\n{Clock(p.Start)} --> {Clock(p.End)}\n{string.Join('\n', p.Lines)}\n"));

    public static string ToVtt(Dictionary<string, object?> track, string prefix = DefaultPrefix)
        => string.Join('\n', NotePages(track, prefix).Select((p, i) =>
            $"{i + 1}\n{Clock(p.Start, '.')} --> {Clock(p.End, '.')}\n{string.Join('\n', p.Lines).Replace("&", "&amp;", StringComparison.Ordinal)}\n").Prepend("WEBVTT\n"));

    /// <summary>One track with the copy's dialogue and the notes under it, never overlapping (SPEC 8.2).</summary>
    public static string ToCombinedSrt(Dictionary<string, object?> track, IEnumerable<Cue> dialogue, string prefix = DefaultPrefix, bool italic = true)
    {
        var events = NotePages(track, prefix).Select(p => (p.Start, p.End, Note: true, Lines: (IReadOnlyList<string>)p.Lines))
            .Concat(dialogue.Where(Fitter.CueOk).Select(c => (Start: c.StartMs, End: c.EndMs, Note: false, Lines: c.Lines.Count > 0 ? c.Lines : [c.Text]))).ToList();
        // Visit each boundary once. An end at t precedes a start at t.
        var edges = events.SelectMany((e, i) => new[] { (At: e.Start, Opens: true, Index: i), (At: e.End, Opens: false, Index: i) }).Where(x => events[x.Index].Start < events[x.Index].End).Order().ToList();
        var visible = new SortedSet<int>();
        var slices = new List<(long From, long To, string Body)>();
        for (var j = 0; j < edges.Count; j++)
        {
            var (a, opens, i) = edges[j];
            _ = opens ? visible.Add(i) : visible.Remove(i);
            if (visible.Count == 0 || j + 1 == edges.Count || edges[j + 1].At == a)
            {
                continue;
            }

            // the notes last, at the bottom: they stay put while dialogue comes and goes
            var body = string.Join('\n', visible.Where(k => !events[k].Note).SelectMany(k => events[k].Lines)
                .Concat(visible.Where(k => events[k].Note).SelectMany(k => events[k].Lines).Select(l => italic ? $"<i>{l}</i>" : l)));
            if (slices.Count > 0 && slices[^1].To == a && slices[^1].Body == body)
            {
                slices[^1] = (slices[^1].From, edges[j + 1].At, body);
            }
            else
            {
                slices.Add((a, edges[j + 1].At, body));
            }
        }

        return string.Join('\n', slices.Select((s, i) => $"{i + 1}\n{Clock(s.From)} --> {Clock(s.To)}\n{s.Body}\n"));
    }

    private static string Clock(long ms, char point = ',')
        => FormattableString.Invariant($"{ms / 3_600_000:00}:{ms / 60_000 % 60:00}:{ms / 1000 % 60:00}{point}{ms % 1000:000}");

    /// <summary>
    /// Text as it is shown: no control characters, single spaces, and characters players read as markup (&lt;i&gt;,
    /// {\an8}) as lookalikes, so a note can never restyle or move the subtitles.
    /// </summary>
    private static string Plain(string s)
        => Text.Clean(Controls().Replace(s, string.Empty)).Replace('<', '\u2039').Replace('>', '\u203a').Replace('{', '(').Replace('}', ')');

    private static List<(long Start, long End, List<string> Lines)> NotePages(Dictionary<string, object?> track, string prefix)
    {
        var pages = new List<(long, long, List<string>)>();
        var notes = Picker.InOrder(Picker.Notes(track));
        for (var k = 0; k < notes.Count; k++)
        {
            long start = notes[k].Long("start_ms"), full = notes[k].Long("duration_ms");
            // A note ends where the next one starts (a copy that cut a scene can bring two notes closer than they last).
            var duration = k + 1 == notes.Count ? full : Math.Min(full, notes[k + 1].Long("start_ms") - start);
            if (duration < Math.Min(full, Cuts.ShortMs))
            {
                continue; // cut too short to read: the next note takes over
            }

            // A prefix that ends in a space is joined to the first word by a no-break space (written as a space), so
            // it never sits alone at the end of a line.
            var body = Plain((string)notes[k]["text"]!);
            var lead = Text.Clean(prefix);
            var join = lead.Length > 0 && body.Length > 0 && Text.Trim(prefix[^1..]).Length == 0;
            var text = lead + (join ? Nbsp : string.Empty) + body;
            if (Picker.Unchecked(notes[k]))
            {
                text = Text.Trim(text + " (" + UncheckedLabel.Replace(' ', Nbsp) + ")"); // never split across two lines
            }

            var split = Pages(text);
            if (join)
            {
                var at = split[0][0].IndexOf(Nbsp, StringComparison.Ordinal);
                split[0][0] = at < 0 ? split[0][0] : split[0][0][..at] + " " + split[0][0][(at + 1)..];
            }

            var sizes = split.ConvertAll(p => (long)p.Sum(Text.Length));
            long total = Math.Max(1, sizes.Sum()), read = 0;
            for (var i = 0; i < split.Count; i++)
            {
                var from = start + (duration * read / total);
                read += sizes[i];
                var to = i == split.Count - 1 ? start + duration : start + (duration * read / total);
                if (to > from)
                {
                    pages.Add((from, to, split[i]));
                }
            }
        }

        return pages;
    }

    private static List<List<string>> Pages(string text)
    {
        var best = Wrap(text, LineWidth);
        if (best.Count <= 1)
        {
            return [best.Count == 1 ? best : [string.Empty]];
        }

        var target = LinesPerPage * ((best.Count + LinesPerPage - 1) / LinesPerPage);
        for (var width = LineWidth; width >= MinWidth; width--) // never narrower: one very long word can't squeeze the rest
        {
            var lines = Wrap(text, width);
            if (lines.Count > target)
            {
                break;
            }

            best = lines; // until an even wrap: the narrowest with as many lines, so no lone last word
            if (lines.Count == target)
            {
                break;
            }
        }

        return best.Chunk(LinesPerPage).Select(p => p.ToList()).ToList();
    }

    private static List<string> Wrap(string text, int width)
    {
        var lines = new List<string>();
        var line = string.Empty;
        foreach (var (sep, piece) in Units(text))
        {
            if (line.Length == 0)
            {
                line = piece;
            }
            else if (Text.Columns(line) + sep.Length + Text.Columns(piece) <= width)
            {
                line += sep + piece;
            }
            else
            {
                lines.Add(line);
                line = piece;
            }
        }

        if (line.Length > 0)
        {
            lines.Add(line);
        }

        return lines;
    }

    /// <summary>
    /// (separator, piece) pairs a line may break between: at spaces, and beside each wide character except where
    /// kinsoku forbids or beside a no-break space.
    /// </summary>
    private static IEnumerable<(string Sep, string Piece)> Units(string text)
    {
        foreach (var word in text.Split(' '))
        {
            var piece = new StringBuilder();
            string sep = " ", prev = string.Empty;
            foreach (var ch in Text.Points(word))
            {
                if (piece.Length > 0 && (Text.IsWide(ch) || Text.IsWide(prev)) && !NoStart.Contains(ch, StringComparison.Ordinal)
                    && !NoEnd.Contains(prev, StringComparison.Ordinal) && ch[0] != Nbsp && prev[0] != Nbsp)
                {
                    yield return (sep, piece.ToString());
                    piece.Clear();
                    sep = string.Empty;
                }

                piece.Append(ch);
                prev = ch;
            }

            yield return (sep, piece.ToString());
        }
    }
}
