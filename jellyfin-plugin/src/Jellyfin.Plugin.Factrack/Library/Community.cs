using System.Collections.Concurrent;
using System.Diagnostics;
using System.Net;
using System.Net.Http.Headers;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using Jellyfin.Plugin.Factrack.Format;
using MediaBrowser.Common.Configuration;
using MediaBrowser.Common.Net;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.Factrack.Library;

/// <summary>A community repository couldn't be read just now.</summary>
internal sealed class CommunityDownException(string message, Exception? inner = null) : Exception(message, inner);

/// <summary>What every repository lists, read at one moment.</summary>
internal sealed record Catalog(IReadOnlyList<Repository> Repositories)
{
    /// <summary>Gets the repositories that can't be read just now, and why. What was kept of them stands in.</summary>
    public ConcurrentDictionary<string, string> Down { get; } = new();

    /// <summary>Gets a value indicating whether nothing was kept of one that is down: a title that isn't listed may still have facts.</summary>
    public bool Partial { get; init; }

    /// <summary>Gets what to tell people about it, or nothing.</summary>
    public string? Problem => Down.IsEmpty ? null : string.Join(". ", Down.OrderBy(d => d.Key, StringComparer.Ordinal).Select(d => d.Value)) + ". Facts from there stay as they were, and the next check tries again.";
}

/// <summary>One repository: where it is read from now, its commit when it is on GitHub, and the titles it lists.</summary>
internal sealed record Repository(string Name, string Url, string? Commit, IReadOnlySet<string> Paths, IReadOnlyDictionary<string, string> ByTmdb)
{
    /// <summary>Gets or sets how long reading its titles took so far.</summary>
    public TimeSpan Spent { get; set; }

    /// <summary>Gets or sets how many were read.</summary>
    public int Reads { get; set; }
}

/// <summary>
/// Reads community repositories: the index once per run, then only the titles this library has. Everything read is kept
/// on disk, so a run where nothing was published asks GitHub two small questions and downloads nothing.
/// </summary>
public sealed partial class Community
{
    /// <summary>The community's own repository.</summary>
    public const string Default = "cmgfender/factrack";

    private const int MaxIndexBytes = 64 << 20;
    private const int MaxBundleBytes = 16 << 20; // SPEC 12
    private const int MaxNotes = 10_000;
    private static readonly TimeSpan _timeout = TimeSpan.FromSeconds(60);
    private static readonly TimeSpan _patience = TimeSpan.FromMinutes(2); // for all of a slow repository's titles, so the others' never wait hours
    private static readonly TimeSpan _slow = TimeSpan.FromSeconds(3);

    private readonly IHttpClientFactory _http;
    private readonly ILogger<Community> _log;
    private readonly string _folder;
    private readonly ConcurrentDictionary<string, string> _checked = new(); // file -> the commit it is known to match

    /// <summary>Initializes a new instance of the <see cref="Community"/> class.</summary>
    /// <param name="http">Jellyfin's web client.</param>
    /// <param name="paths">Jellyfin's folders.</param>
    /// <param name="log">The log.</param>
    public Community(IHttpClientFactory http, IApplicationPaths paths, ILogger<Community> log)
    {
        _http = http;
        _log = log;
        _folder = Path.Combine(paths.CachePath, "factrack");
    }

    /// <summary>The repositories to read, best first.</summary>
    internal static List<string> Names(PluginConfiguration settings)
    {
        var names = settings.Communities.Select(c => c.Trim()).Where(c => c.Length > 0).Distinct().ToList();
        return names.Count > 0 ? names : [Default];
    }

    /// <summary>
    /// Every repository's list of titles. One that can't be read never holds up the others: the list kept from last time
    /// stands in. Throws when none can be read.
    /// </summary>
    internal async Task<Catalog> ReadCatalog(IEnumerable<string> names, CancellationToken cancel)
    {
        var found = new List<Repository>();
        var down = new Dictionary<string, CommunityDownException>();
        var (live, partial) = (false, false);
        foreach (var name in names)
        {
            try
            {
                found.Add(await ReadIndex(name, cancel).ConfigureAwait(false));
                live = true;
            }
            catch (CommunityDownException e)
            {
                down[name] = e;
                var kept = ReadKept(KeptPath(name, "index.json")).Body is { } body ? Listed(name, string.Empty, null, body) : null;
                partial |= kept == null;
                if (kept != null)
                {
                    found.Add(kept);
                }
            }
        }

        if (!live && down.Count > 0)
        {
            throw down.Values.First();
        }

        var catalog = new Catalog(found) { Partial = partial };
        foreach (var (name, e) in down)
        {
            _log.LogWarning("{Message}. The other sources go on", e.Message);
            catalog.Down[name] = e.Message;
        }

        return catalog;
    }

    private async Task<Repository> ReadIndex(string name, CancellationToken cancel)
    {
        var github = OwnerName().IsMatch(name);
        var commit = github ? await Commit(name, cancel).ConfigureAwait(false) : null;
        // GitHub keeps a branch's files up to 5 minutes; a commit's files never change, so reading by commit is never stale
        var url = github ? $"https://raw.githubusercontent.com/{name}/{commit ?? "dist"}" : name.TrimEnd('/');
        var body = await Read(name, url, "index.json", commit, MaxIndexBytes, cancel).ConfigureAwait(false);
        return (body == null ? null : Listed(name, url, commit, body)) ?? throw new CommunityDownException($"{name} has no list of Factrack titles");
    }

    private static Repository? Listed(string name, string url, string? commit, byte[] body)
    {
        if (Parse(body) is not Dictionary<string, object?> index || index.Str("format")?.StartsWith("factrack-index/0.", StringComparison.Ordinal) != true)
        {
            return null;
        }

        var paths = new HashSet<string>();
        var tmdb = new Dictionary<string, string>();
        foreach (var t in index.Arr("titles").OfType<Dictionary<string, object?>>())
        {
            if (t.Str("path") is { } path && TitlePath().IsMatch(path) && t.Get("notes") is not 0L)
            {
                paths.Add(path);
                if (t.Obj("ids").Get("tmdb") is long id)
                {
                    tmdb.TryAdd(path.StartsWith("tv/", StringComparison.Ordinal) ? $"tv/{id}/{path[(path.LastIndexOf('/') + 1)..]}" : $"movies/{id}", path);
                }
            }
        }

        return new Repository(name, url, commit, paths, tmdb);
    }

    /// <summary>
    /// A title's facts from every repository that lists it, best first, a fingerprint that changes when they do, and
    /// whether one that lists it couldn't be read and nothing of it was kept.
    /// </summary>
    internal async Task<(List<Dictionary<string, object?>> Bundles, string Print, bool Missing)> ReadTitle(Catalog catalog, string path, CancellationToken cancel)
    {
        var bundles = new List<Dictionary<string, object?>>();
        var print = new StringBuilder();
        var missing = false;
        foreach (var repository in catalog.Repositories.Where(r => r.Paths.Contains(path)))
        {
            var file = path + "/bundle.json";
            byte[]? body = null;
            if (!catalog.Down.ContainsKey(repository.Name))
            {
                var started = Stopwatch.GetTimestamp();
                try
                {
                    body = await Read(repository.Name, repository.Url, file, repository.Commit, MaxBundleBytes, cancel).ConfigureAwait(false);
                    if (body == null)
                    {
                        continue;
                    }
                }
                catch (CommunityDownException e)
                {
                    _log.LogWarning("{Message}. What was kept of it is used until the next check", e.Message);
                    catalog.Down[repository.Name] = e.Message;
                }

                repository.Spent += Stopwatch.GetElapsedTime(started);
                repository.Reads++;
                if (repository.Name != Default && repository.Spent > _patience && repository.Spent / repository.Reads > _slow)
                {
                    catalog.Down.TryAdd(repository.Name, $"{repository.Name} answers too slowly");
                }
            }

            body ??= ReadKept(KeptPath(repository.Name, file)).Body;
            if (body == null)
            {
                missing = true;
                continue;
            }

            if (Parse(body) is Dictionary<string, object?> bundle && bundle.Arr("notes").Count <= MaxNotes && Picker.Notes(bundle).Any())
            {
                bundles.Add(bundle);
                print.Append(Convert.ToHexString(SHA256.HashData(body)));
            }
            else
            {
                _log.LogWarning("{Path} in {Repository} isn't a Factrack file, so it was ignored", path, repository.Name);
            }
        }

        return (bundles, print.ToString(), missing);
    }

    [GeneratedRegex(@"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\z")]
    private static partial Regex OwnerName();

    [GeneratedRegex(@"^(movies/(tt|tmdb-)[0-9]{1,12}|tv/(tt|tmdb-|tvdb-)[0-9]{1,12}/s[0-9]{2,}e[0-9]{2,})\z")]
    private static partial Regex TitlePath();

    [GeneratedRegex(@"^[0-9a-f]{40}\z")]
    private static partial Regex Sha();

    private static object? Parse(byte[] body)
    {
        try
        {
            return Json.Parse(body);
        }
        catch (Exception e) when (e is JsonException or InvalidOperationException)
        {
            return null;
        }
    }

    private async Task<string?> Commit(string name, CancellationToken cancel)
    {
        try
        {
            using var request = new HttpRequestMessage(HttpMethod.Get, $"https://api.github.com/repos/{name}/commits/dist");
            request.Headers.Accept.Add(new MediaTypeWithQualityHeaderValue("application/vnd.github.sha"));
            using var limit = CancellationTokenSource.CreateLinkedTokenSource(cancel);
            limit.CancelAfter(_timeout);
            using var answer = await _http.CreateClient(NamedClient.Default).SendAsync(request, limit.Token).ConfigureAwait(false);
            var sha = answer.IsSuccessStatusCode ? (await answer.Content.ReadAsStringAsync(limit.Token).ConfigureAwait(false)).Trim() : string.Empty;
            return Sha().IsMatch(sha) ? sha : null; // rate limited: read the branch instead
        }
        catch (Exception e) when (Failed(e, cancel))
        {
            return null;
        }
    }

    private string KeptPath(string repository, string file)
        => Path.Combine(_folder, Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes($"{repository}\n{file}")))[..32]);

    /// <summary>A repository's file, or null when it has none. Kept on disk with its ETag.</summary>
    private async Task<byte[]?> Read(string repository, string url, string file, string? commit, int most, CancellationToken cancel)
    {
        var kept = KeptPath(repository, file);
        var (body, tag) = ReadKept(kept);
        if (body != null && commit != null && _checked.GetValueOrDefault(kept) == commit)
        {
            return body;
        }

        try
        {
            using var request = new HttpRequestMessage(HttpMethod.Get, $"{url}/{file}");
            if (body != null && EntityTagHeaderValue.TryParse(tag, out var etag))
            {
                request.Headers.IfNoneMatch.Add(etag);
            }

            using var limit = CancellationTokenSource.CreateLinkedTokenSource(cancel);
            limit.CancelAfter(_timeout);
            using var answer = await _http.CreateClient(NamedClient.Default)
                .SendAsync(request, HttpCompletionOption.ResponseHeadersRead, limit.Token).ConfigureAwait(false);
            if (answer.StatusCode == HttpStatusCode.NotFound)
            {
                return null;
            }

            if (answer.StatusCode != HttpStatusCode.NotModified || body == null)
            {
                if (!answer.IsSuccessStatusCode)
                {
                    throw new CommunityDownException($"{repository} answered {(int)answer.StatusCode}");
                }

                body = await ReadBody(answer.Content, most, limit.Token).ConfigureAwait(false)
                    ?? throw new CommunityDownException($"{file} in {repository} is larger than {most >> 20} MB, so it was refused");
                Keep(kept, body, answer.Headers.ETag?.ToString());
            }

            if (commit != null)
            {
                _checked[kept] = commit;
            }

            return body;
        }
        catch (Exception e) when (Failed(e, cancel))
        {
            throw new CommunityDownException($"Couldn't reach {repository}: {e.Message}", e);
        }
    }

    private static bool Failed(Exception e, CancellationToken cancel)
        => e is HttpRequestException or IOException || (e is OperationCanceledException && !cancel.IsCancellationRequested);

    private static async Task<byte[]?> ReadBody(HttpContent content, int most, CancellationToken cancel)
    {
        var stream = await content.ReadAsStreamAsync(cancel).ConfigureAwait(false);
        await using (stream.ConfigureAwait(false))
        {
            using var all = new MemoryStream();
            var buffer = new byte[81920];
            int n;
            while ((n = await stream.ReadAsync(buffer, cancel).ConfigureAwait(false)) > 0)
            {
                if (all.Length + n > most)
                {
                    return null;
                }

                all.Write(buffer, 0, n);
            }

            return all.ToArray();
        }
    }

    private static (byte[]? Body, string? Tag) ReadKept(string path)
    {
        try
        {
            // The body is checked: one that a crash or a bad disk damaged would otherwise be trusted for as long as its tag holds
            var (body, tag) = (File.ReadAllBytes(path), File.ReadAllText(path + ".etag").Split('\n'));
            return tag.Length == 2 && tag[1] == Convert.ToHexString(SHA256.HashData(body)) ? (body, tag[0]) : (null, null);
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            return (null, null);
        }
    }

    private void Keep(string path, byte[] body, string? tag)
    {
        try
        {
            Directory.CreateDirectory(_folder);
            File.Delete(path + ".etag"); // never a new file under an old tag
            File.WriteAllBytes(path, body);
            File.WriteAllText(path + ".etag", $"{tag}\n{Convert.ToHexString(SHA256.HashData(body))}");
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            _log.LogDebug(e, "Couldn't keep {Path}", path); // read again next time
        }
    }
}
