using System.Security.Cryptography;
using System.Text;
using MediaBrowser.Common.Configuration;

namespace Jellyfin.Plugin.Factrack.Library;

/// <summary>What became of a file Factrack wanted to write.</summary>
internal enum Written
{
    /// <summary>It holds the new text now.</summary>
    Changed,

    /// <summary>It already did.</summary>
    Same,

    /// <summary>Factrack wrote it and someone changed it since: theirs now.</summary>
    Edited,

    /// <summary>Someone else's file has that name.</summary>
    NotOurs
}

/// <summary>
/// The subtitle files Factrack wrote, each with a receipt of its exact content. Only a file that still matches its
/// receipt is ever replaced or removed, so a file made or edited by anyone else is never touched.
/// </summary>
public sealed class Sidecars
{
    private static readonly TimeSpan _remembered = TimeSpan.FromDays(30);

    private readonly string _folder;
    private readonly Lazy<HashSet<string>> _gone; // digests of what we wrote and someone took away or renamed
    private readonly Lazy<Dictionary<string, HashSet<string>>> _receipts; // path -> digests of what we wrote there

    /// <summary>Initializes a new instance of the <see cref="Sidecars"/> class.</summary>
    /// <param name="paths">Jellyfin's folders.</param>
    public Sidecars(IApplicationPaths paths)
        : this(Path.Combine(paths.DataPath, "factrack", "receipts")) // not the plugin's folder: that goes when it is removed
    {
    }

    internal Sidecars(string folder)
    {
        _folder = folder;
        _receipts = new(Load);
        _gone = new(LoadGone);
    }

    /// <summary>Every place a file was written and not removed again.</summary>
    internal IReadOnlyCollection<string> Paths => _receipts.Value.Keys.ToList();

    /// <summary>Did Factrack write a file there, even if someone edited it since?</summary>
    internal bool Wrote(string path) => _receipts.Value.ContainsKey(path) || Ours(path);

    internal bool Ours(string path)
    {
        try
        {
            var file = new FileInfo(path);
            if (!file.Exists || file.LinkTarget != null)
            {
                return false;
            }

            var digest = Digest(File.ReadAllBytes(path));
            // These exact bytes under another name are ours too: the file moved here with its video
            return _receipts.Value.TryGetValue(path, out var here) ? here.Contains(digest) : _receipts.Value.Values.Any(r => r.Count == 1 && r.Contains(digest)) || _gone.Value.Contains(digest);
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            return false;
        }
    }

    internal Written Write(string path, string text)
    {
        var bytes = Encoding.UTF8.GetBytes(text);
        var digest = Digest(bytes);
        var file = new FileInfo(path);
        if (file.Exists || file.LinkTarget != null)
        {
            var known = _receipts.Value.ContainsKey(path);
            var emptied = file.LinkTarget == null && file.Length == 0 && !known; // nothing in it to protect
            if (!emptied && !Ours(path))
            {
                return known && file.LinkTarget == null ? Written.Edited : Written.NotOurs;
            }

            var before = Digest(File.ReadAllBytes(path));
            if (before == digest)
            {
                Receipt(path, digest);
                return Written.Same;
            }

            Replace(path, bytes, before, digest); // either is ours meanwhile, so a crash never orphans the file
        }
        else
        {
            Replace(path, bytes, digest);
        }

        Receipt(path, digest);
        return Written.Changed;
    }

    /// <summary>Remove a file if it is still exactly as Factrack wrote it.</summary>
    internal bool Remove(string path)
    {
        var ours = Ours(path);
        if (ours)
        {
            File.Delete(path);
        }

        if (ours || !File.Exists(path))
        {
            if (!ours && _receipts.Value.TryGetValue(path, out var had))
            {
                Remember(had); // renamed with its video, perhaps: still ours under the new name
            }

            File.Delete(Temporary(path));
            Forget(path);
        }

        return ours;
    }

    /// <summary>Always the same name for a file, so what a killed Jellyfin leaves half written goes with the next write.</summary>
    private string Temporary(string path) => Path.Combine(Path.GetDirectoryName(path)!, $".factrack-{Digest(Encoding.UTF8.GetBytes(_folder + '\n' + path))[..24]}.tmp");

    /// <summary>On the disk itself before anything counts on it: after a power cut a file may otherwise be there but empty.</summary>
    private static void Save(string path, byte[] bytes)
    {
        File.Delete(path); // and never through a link someone put there
        using var file = new FileStream(path, FileMode.CreateNew, FileAccess.Write);
        file.Write(bytes);
        file.Flush(true);
    }

    /// <summary>A whole file at once, never half of one: a full disk or a crash leaves what was there.</summary>
    private void Replace(string path, byte[] bytes, params string[] ours)
    {
        var temporary = Temporary(path);
        var had = _receipts.Value.ContainsKey(path);
        try
        {
            Save(temporary, bytes);
            Receipt(path, ours);
            File.Move(temporary, path, ours.Length > 1); // a file that just appeared there is not replaced
        }
        catch
        {
            if (!had && ours.Length == 1)
            {
                Forget(path);
            }

            throw;
        }
        finally
        {
            File.Delete(temporary);
        }
    }

    private void Forget(string path)
    {
        if (_receipts.Value.Remove(path))
        {
            File.Delete(ReceiptPath(path));
        }
    }

    private static string Digest(byte[] bytes) => Convert.ToHexString(SHA256.HashData(bytes));

    private string ReceiptPath(string path) => Path.Combine(_folder, Digest(Encoding.UTF8.GetBytes(path)));

    private void Receipt(string path, params string[] digests)
    {
        if (_receipts.Value.TryGetValue(path, out var had) && had.SetEquals(digests))
        {
            return;
        }

        Directory.CreateDirectory(_folder);
        var receipt = ReceiptPath(path);
        Save(receipt + ".new", Encoding.UTF8.GetBytes(string.Join('\n', digests.Prepend(path))));
        File.Move(receipt + ".new", receipt, true);
        _receipts.Value[path] = [.. digests];
    }

    private void Remember(IEnumerable<string> digests)
    {
        Directory.CreateDirectory(_folder + "-gone");
        foreach (var digest in digests.Where(_gone.Value.Add))
        {
            File.WriteAllBytes(Path.Combine(_folder + "-gone", digest), []);
        }
    }

    private HashSet<string> LoadGone()
    {
        var gone = new HashSet<string>();
        if (Directory.Exists(_folder + "-gone"))
        {
            foreach (var file in new DirectoryInfo(_folder + "-gone").EnumerateFiles())
            {
                if (DateTime.UtcNow - file.LastWriteTimeUtc < _remembered)
                {
                    gone.Add(file.Name);
                }
                else
                {
                    file.Delete();
                }
            }
        }

        return gone;
    }

    private Dictionary<string, HashSet<string>> Load()
    {
        var all = new Dictionary<string, HashSet<string>>();
        if (Directory.Exists(_folder))
        {
            foreach (var receipt in Directory.EnumerateFiles(_folder).Where(f => !f.EndsWith(".new", StringComparison.Ordinal)))
            {
                string[] lines;
                try
                {
                    lines = File.ReadAllText(receipt).Split('\n');
                }
                catch (Exception e) when (e is IOException or UnauthorizedAccessException)
                {
                    continue; // that one file is left alone; the rest go on
                }

                if (lines.Length > 1)
                {
                    all[string.Join('\n', lines.TakeWhile(l => !IsDigest(l)))] = [.. lines.Where(IsDigest)];
                }
            }
        }

        return all;

        static bool IsDigest(string line) => line.Length == 64 && line.All(char.IsAsciiHexDigitUpper);
    }
}
