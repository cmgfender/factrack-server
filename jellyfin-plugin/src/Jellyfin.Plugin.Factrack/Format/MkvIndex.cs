using System.Globalization;
using System.IO.Compression;
using System.Text;
using System.Text.RegularExpressions;

namespace Jellyfin.Plugin.Factrack.Format;

/// <summary>
/// Reads a subtitle track of an .mkv through the file's own index (Cues) instead of reading the whole video.
/// <para>
/// mkvmerge and ffmpeg index every subtitle line: where in the file it is, and when it shows. A film's dialogue is then
/// some fifteen hundred small reads, seconds instead of the minutes 40 GB takes. An index may also be partial, and a
/// missing line would never be noticed, so it is only trusted when it holds exactly as many lines as the file says the
/// track has (the NUMBER_OF_FRAMES tag). Anything else, or anything unexpected in the file, is null: the caller reads it
/// all. The same as factrack-server's mkvindex.py.
/// </para>
/// </summary>
internal static partial class MkvIndex
{
    private const ulong Segment = 0x18538067, SeekHead = 0x114D9B74, Info = 0x1549A966, Tracks = 0x1654AE6B, Cluster = 0x1F43B675, Cues = 0x1C53BB6B, Tags = 0x1254C367;
    private const int MaxPart = 64 << 20; // an index or a header bigger than this isn't one
    private const int MaxLines = 50_000;
    private const int MaxLine = 4 << 20; // one subtitle picture
    private const int Head = 4096; // read at each line: holds a whole line of text

    private static readonly HashSet<string> _text = ["S_TEXT/UTF8", "S_TEXT/ASS", "S_TEXT/SSA", "S_ASS", "S_SSA"];
    private static readonly UTF8Encoding _strict = new(false, true);

    /// <summary>
    /// Every line of the video's <paramref name="nth"/> subtitle track (of <paramref name="count"/>), from its index.
    /// Null when that can't be trusted.
    /// </summary>
    public static List<Line>? Lines(string video, int nth, int count, bool text, CancellationToken cancel = default)
    {
        if (!video.EndsWith(".mkv", StringComparison.OrdinalIgnoreCase) && !video.EndsWith(".mk3d", StringComparison.OrdinalIgnoreCase))
        {
            return null;
        }

        try
        {
            // Small reads all over the file: nothing is gained by fetching what follows each one
            using var file = new FileStream(video, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete, 1, FileOptions.RandomAccess);
            return Read(file, nth, count, text, cancel);
        }
        catch (Exception e) when (e is OddException or IOException or UnauthorizedAccessException or InvalidDataException or ArgumentException or OverflowException)
        {
            return null;
        }
    }

    /// <summary>The lines as an .srt, counted from where the file's clock starts. Null when there is nothing in it.</summary>
    public static string? ToSrt(IReadOnlyList<Line> lines, long zero)
    {
        var all = new StringBuilder();
        var n = 0;
        foreach (var line in lines)
        {
            if (line.EndMs is not { } end)
            {
                return null;
            }

            var said = string.Join('\n', LineEnd().Split(line.Text ?? string.Empty).Where(t => !string.IsNullOrWhiteSpace(t)));
            if (said.Length > 0 && end > zero)
            {
                all.Append(CultureInfo.InvariantCulture, $"{++n}\n{Clock(Math.Max(0, line.StartMs - zero))} --> {Clock(end - zero)}\n{said}\n\n");
            }
        }

        return n == 0 ? null : all.ToString();

        static string Clock(long ms) => FormattableString.Invariant($"{ms / 3600000:00}:{ms / 60000 % 60:00}:{ms / 1000 % 60:00},{ms % 1000:000}");
    }

    private static List<Line>? Read(FileStream file, int nth, int count, bool text, CancellationToken cancel)
    {
        var (start, parts) = Parts(file);
        if (parts.Count < 4)
        {
            return null;
        }

        var tracks = SubtitleTracks(parts[Tracks]);
        if (tracks.Count != count || nth < 0 || nth >= count || tracks[nth] is not { } track || (text && !_text.Contains(track.Codec))
            || tracks.Count(t => t?.Number == track.Number) != 1)
        {
            return null;
        }

        var tick = First(parts[Info], 0x2AD7B1) is { } t ? Number(t) : 1_000_000;
        var found = new SortedDictionary<(ulong Cluster, ulong At), (ulong Time, ulong? Lasts)>();
        foreach (var (kind, point) in Children(parts[Cues]))
        {
            if (kind != 0xBB)
            {
                continue;
            }

            ulong? time = null;
            foreach (var (k, v) in Children(point))
            {
                if (k == 0xB3)
                {
                    time = Number(v);
                }
                else if (k == 0xB7)
                {
                    var at = All(v);
                    if (Number(at.GetValueOrDefault(0xF7ul)) == track.Number)
                    {
                        if (time == null || !at.TryGetValue(0xF1, out var cluster) || !at.TryGetValue(0xF0, out var relative))
                        {
                            return null;
                        }

                        found[(Number(cluster), Number(relative))] = (time.Value, at.TryGetValue(0xB2, out var lasts) ? Number(lasts) : null);
                    }
                }
            }
        }

        if (found.Count is 0 or > MaxLines || found.Count != Counts(parts[Tags]).GetValueOrDefault(track.Uid, -1))
        {
            return null;
        }

        var lines = new List<Line>();
        var clusters = new Dictionary<ulong, long>();
        foreach (var ((cluster, relative), (time, lasts)) in found)
        {
            cancel.ThrowIfCancellationRequested();
            if (!clusters.TryGetValue(cluster, out var inside))
            {
                (var kind, inside, _) = Element(file, checked(start + (long)cluster));
                if (kind != Cluster)
                {
                    return null;
                }

                clusters[cluster] = inside;
            }

            var (size, data, shown) = Payload(file, checked(inside + (long)relative), track, text);
            var ends = shown ?? lasts;
            lines.Add(new(Ms(time), ends == null ? null : Ms(checked(time + ends.Value)), size, text ? Plain(data, track.Codec) : null));
        }

        return lines.OrderBy(l => l.StartMs).ToList();

        long Ms(ulong ticks) => checked((long)Math.Round((double)((UInt128)ticks * tick) / 1e6));
    }

    /// <summary>A number of 1 to 8 bytes that says its own length: its value, where it ends, and whether it means "unknown".</summary>
    private static (ulong Value, int End, bool Unknown) Vint(ReadOnlySpan<byte> b, int at, bool keep = false)
    {
        if (at >= b.Length || b[at] == 0)
        {
            throw new OddException();
        }

        var n = System.Numerics.BitOperations.LeadingZeroCount((uint)b[at]) - 23;
        if (at + n > b.Length)
        {
            throw new OddException();
        }

        ulong v = 0;
        foreach (var x in b.Slice(at, n))
        {
            v = (v << 8) | x;
        }

        var all = (1ul << (7 * n)) - 1;
        return (keep ? v : v & all, at + n, (v & all) == all);
    }

    private static IEnumerable<(ulong Kind, ReadOnlyMemory<byte> Content)> Children(ReadOnlyMemory<byte> b)
    {
        for (var at = 0; at < b.Length;)
        {
            (var kind, at, _) = Vint(b.Span, at, true);
            (var size, at, var unknown) = Vint(b.Span, at);
            if (unknown || size > (ulong)(b.Length - at))
            {
                throw new OddException();
            }

            yield return (kind, b.Slice(at, (int)size));
            at += (int)size;
        }
    }

    private static Dictionary<ulong, ReadOnlyMemory<byte>> All(ReadOnlyMemory<byte> b)
    {
        var all = new Dictionary<ulong, ReadOnlyMemory<byte>>();
        foreach (var (kind, content) in Children(b))
        {
            all[kind] = content;
        }

        return all;
    }

    private static ReadOnlyMemory<byte>? First(ReadOnlyMemory<byte> b, ulong kind)
    {
        foreach (var (k, content) in Children(b))
        {
            if (k == kind)
            {
                return content;
            }
        }

        return null;
    }

    private static ulong Number(ReadOnlyMemory<byte> b)
    {
        if (b.Length > 8)
        {
            throw new OddException();
        }

        ulong v = 0;
        foreach (var x in b.Span)
        {
            v = (v << 8) | x;
        }

        return v;
    }

    private static byte[] Bytes(FileStream file, long at, int count)
    {
        var b = new byte[count];
        var n = 0;
        while (n < count && RandomAccess.Read(file.SafeFileHandle, b.AsSpan(n), at + n) is var got and > 0)
        {
            n += got;
        }

        return n == count ? b : b[..n];
    }

    /// <summary>The element at a place in the file: its kind, where its content starts, and its size when it says.</summary>
    private static (ulong Kind, long Start, long? Size) Element(FileStream file, long at)
    {
        var b = Bytes(file, at, 12);
        var (kind, i, _) = Vint(b, 0, true);
        (var size, i, var unknown) = Vint(b, i);
        return (kind, at + i, unknown ? null : (long)size);
    }

    private static byte[] Part(FileStream file, long at, ulong kind)
    {
        var (got, start, size) = Element(file, at);
        if (got != kind || size is null or > MaxPart)
        {
            throw new OddException();
        }

        var b = Bytes(file, start, (int)size.Value);
        return b.Length == size ? b : throw new OddException();
    }

    /// <summary>Where the segment's content starts, and its header, tracks, index and tags.</summary>
    private static (long Start, Dictionary<ulong, byte[]> Parts) Parts(FileStream file)
    {
        var (kind, start, size) = Element(file, 0);
        if (kind != 0x1A45DFA3 || size == null)
        {
            throw new OddException();
        }

        (kind, var first, _) = Element(file, checked(start + size.Value));
        if (kind != Segment)
        {
            throw new OddException();
        }

        var where = new Dictionary<ulong, long>();
        var heads = new List<long>();
        var at = first;
        for (var i = 0; i < 50; i++) // what stands before the video itself
        {
            (kind, start, size) = Element(file, at);
            if (kind == Cluster || size == null)
            {
                break;
            }

            if (kind == SeekHead)
            {
                heads.Add(at);
            }
            else if (!where.TryAdd(kind, at) && kind != 0xEC)
            {
                throw new OddException();
            }

            at = checked(start + size.Value);
            if (where.ContainsKey(Info) && where.ContainsKey(Tracks) && heads.Count > 0)
            {
                break;
            }
        }

        for (var n = 0; n < heads.Count && n <= 4; n++)
        {
            foreach (var (k, seek) in Children(Part(file, heads[n], SeekHead)))
            {
                if (k != 0x4DBB || First(seek, 0x53AB) is not { } target || First(seek, 0x53AC) is not { } position)
                {
                    continue;
                }

                var there = checked(first + (long)Number(position));
                if (Number(target) == SeekHead)
                {
                    heads.Add(there);
                }
                else
                {
                    where.TryAdd(Number(target), there);
                }
            }
        }

        return (first, new[] { Info, Tracks, Cues, Tags }.Where(where.ContainsKey).ToDictionary(k => k, k => Part(file, where[k], k)));
    }

    /// <summary>The subtitle tracks in file order; null for one this can't read.</summary>
    private static List<Track?> SubtitleTracks(ReadOnlyMemory<byte> b)
    {
        var tracks = new List<Track?>();
        foreach (var (kind, entry) in Children(b))
        {
            if (kind != 0xAE)
            {
                continue;
            }

            var got = All(entry);
            if (Number(got.GetValueOrDefault(0x83ul)) != 0x11)
            {
                continue;
            }

            var packed = false;
            byte[] prefix = []; // bytes left out of every line, to put back
            var odd = got.ContainsKey(0x23314F); // a track with a clock of its own
            var encodings = Children(got.GetValueOrDefault(0x6D80ul)).Where(c => c.Kind == 0x6240).ToList();
            foreach (var (_, encoding) in encodings)
            {
                var e = All(encoding);
                var how = All(e.GetValueOrDefault(0x5034ul));
                var algorithm = Number(how.GetValueOrDefault(0x4254ul));
                if (encodings.Count > 1 || Number(e.GetValueOrDefault(0x5033ul)) != 0 || (e.TryGetValue(0x5032, out var scope) && Number(scope) != 1) || algorithm is not (0 or 3))
                {
                    odd = true;
                }
                else if (algorithm == 0)
                {
                    packed = true;
                }
                else
                {
                    prefix = how.GetValueOrDefault(0x4255ul).ToArray();
                }
            }

            tracks.Add(odd ? null : new(Number(got.GetValueOrDefault(0xD7ul)), Number(got.GetValueOrDefault(0x73C5ul)), Encoding.ASCII.GetString(got.GetValueOrDefault(0x86ul).Span).TrimEnd('\0'), packed, prefix));
        }

        return tracks;
    }

    /// <summary>How many lines the file says each track has, by the track's own id.</summary>
    private static Dictionary<ulong, int> Counts(ReadOnlyMemory<byte> b)
    {
        var counts = new Dictionary<ulong, int>();
        foreach (var (kind, tag) in Children(b))
        {
            if (kind != 0x7373)
            {
                continue;
            }

            var ids = Children(First(tag, 0x63C0) ?? default).Where(c => c.Kind == 0x63C5).Select(c => Number(c.Content)).ToList();
            foreach (var (k, simple) in Children(tag))
            {
                if (k == 0x67C8 && First(simple, 0x45A3) is { } name && name.Span.SequenceEqual("NUMBER_OF_FRAMES"u8)
                    && int.TryParse(Encoding.ASCII.GetString((First(simple, 0x4487) ?? default).Span).TrimEnd('\0'), NumberStyles.None, CultureInfo.InvariantCulture, out var n))
                {
                    ids.ForEach(id => counts[id] = n);
                }
            }
        }

        return counts;
    }

    /// <summary>The line at a place in the file: its size, its content when all of it is asked for, and how long it shows.</summary>
    private static (long Size, byte[] Data, ulong? Lasts) Payload(FileStream file, long at, Track track, bool whole)
    {
        var b = Bytes(file, at, Head);
        var (kind, i, _) = Vint(b, 0, true);
        (var length, i, var unknown) = Vint(b, i);
        if (unknown || length > MaxLine || kind is not (0xA0 or 0xA3))
        {
            throw new OddException();
        }

        var size = (int)length;
        ulong? lasts = null;
        if (whole && i + size > b.Length)
        {
            b = Bytes(file, at, i + size);
            if (b.Length < i + size)
            {
                throw new OddException();
            }
        }

        if (kind == 0xA0) // a group: the line, and how long it shows
        {
            var end = i + size;
            if (whole)
            {
                var group = b.AsMemory(i, size);
                lasts = First(group, 0x9B) is { } shows ? Number(shows) : null;
                b = (First(group, 0xA1) ?? throw new OddException()).ToArray();
                (i, size) = (0, b.Length);
            }
            else
            {
                while (true)
                {
                    (kind, i, _) = Vint(b, i, true);
                    (length, i, unknown) = Vint(b, i);
                    if (unknown || length > (ulong)Math.Max(0, end - i))
                    {
                        throw new OddException();
                    }

                    size = (int)length;
                    if (kind == 0xA1)
                    {
                        break;
                    }

                    i += size;
                }
            }
        }

        var (number, j, _) = Vint(b, i);
        if (number != track.Number || j + 3 > b.Length || (b[j + 2] & 0x06) != 0) // another track's, or several lines in one
        {
            throw new OddException();
        }

        j += 3;
        var n = size - (j - i);
        if (n < 0)
        {
            throw new OddException();
        }

        if (!whole)
        {
            return (n + track.Prefix.Length, [], lasts);
        }

        var data = b[j..(i + size)];
        return (n + track.Prefix.Length, [.. track.Prefix, .. track.Packed ? Unpack(data) : data], lasts);
    }

    private static byte[] Unpack(byte[] data)
    {
        using var zlib = new ZLibStream(new MemoryStream(data), CompressionMode.Decompress);
        using var all = new MemoryStream();
        var buffer = new byte[8192];
        int n;
        while ((n = zlib.Read(buffer)) > 0)
        {
            all.Write(buffer, 0, n);
            if (all.Length > MaxLine)
            {
                throw new OddException();
            }
        }

        // .NET says nothing when the data is cut short or damaged: the sum at its end does
        var (one, two) = (1u, 0u);
        foreach (var x in all.GetBuffer().AsSpan(0, (int)all.Length))
        {
            one = (one + x) % 65521;
            two = (two + one) % 65521;
        }

        return data.Length > 4 && System.Buffers.Binary.BinaryPrimitives.ReadUInt32BigEndian(data.AsSpan(data.Length - 4)) == ((two << 16) | one) ? all.ToArray() : throw new OddException();
    }

    private static string Plain(byte[] data, string codec)
    {
        var text = _strict.GetString(data).TrimEnd('\0');
        if (codec == "S_TEXT/UTF8")
        {
            return text;
        }

        var fields = text.Split(',', 9); // ReadOrder, Layer, Style, Name, three margins, Effect, Text
        if (fields.Length != 9)
        {
            throw new OddException();
        }

        text = Drawing().IsMatch(fields[8]) ? string.Empty : Italic().Replace(fields[8], m => m.Groups[1].Value == "1" ? "<i>" : "</i>");
        return Code().Replace(text, string.Empty).Replace("\\N", "\n", StringComparison.Ordinal).Replace("\\n", "\n", StringComparison.Ordinal).Replace("\\h", " ", StringComparison.Ordinal);
    }

    [GeneratedRegex(@"\{[^}]*\\p[1-9]")]
    private static partial Regex Drawing();

    [GeneratedRegex(@"\{[^}]*\\i([01])[^}]*\}")]
    private static partial Regex Italic();

    [GeneratedRegex(@"\{[^}]*\}")]
    private static partial Regex Code();

    [GeneratedRegex("\r\n|[\r\n\u000b\u000c\u001c-\u001e\u0085\u2028\u2029]")]
    private static partial Regex LineEnd();

    /// <summary>One line: when it shows, how large it is in the file, and its words when they were asked for.</summary>
    internal sealed record Line(long StartMs, long? EndMs, long Size, string? Text);

    private sealed record Track(ulong Number, ulong Uid, string Codec, bool Packed, byte[] Prefix);

    /// <summary>Not a file this can read.</summary>
    private sealed class OddException : Exception;
}
