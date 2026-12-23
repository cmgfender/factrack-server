using System.Collections.Concurrent;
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
internal sealed record Catalog(IReadOnlyList<Repository> Repositories);

/// <summary>One repository: where it is read from now, its commit when it is on GitHub, and the titles it lists.</summary>
internal sealed record Repository(string Name, string Url, string? Commit, IReadOnlySet<string> Paths, IReadOnlyDictionary<string, string> ByTmdb);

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

    /// <summary>Every repository's list of titles. Throws when one can't be read: a title would seem to have lost its facts.</summary>
    internal async Task<Catalog> ReadCatalog(IEnumerable<string> names, CancellationToken cancel)
    {
        var found = new List<Repository>();
        foreach (var name in names)
        {
            var github = OwnerName().IsMatch(name);
            var commit = github ? await Commit(name, cancel).ConfigureAwait(false) : null;
            // GitHub keeps a branch's files up to 5 minutes; a commit's files never change, so reading by commit is never stale
            var url = github ? $"https://raw.githubusercontent.com/{name}/{commit ?? "dist"}" : name.TrimEnd('/');
            var body = await Read(name, url, "index.json", commit, MaxIndexBytes, cancel).ConfigureAwait(false);
            if (body == null || Parse(body) is not Dictionary<string, object?> index || index.Str("format")?.StartsWith("factrack-index/0.", StringComparison.Ordinal) != true)
            {
                throw new CommunityDownException($"{name} has no list of Factrack titles");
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

            found.Add(new Repository(name, url, commit, paths, tmdb));
        }

        return new Catalog(found);
    }

    /// <summary>
    /// A title's facts from every repository that lists it, best first, and a fingerprint that changes when they do.
    /// </summary>
    internal async Task<(List<Dictionary<string, object?>> Bundles, string Print)> ReadTitle(Catalog catalog, string path, CancellationToken cancel)
    {
        var bundles = new List<Dictionary<string, object?>>();
        var print = new StringBuilder();
        foreach (var repository in catalog.Repositories.Where(r => r.Paths.Contains(path)))
        {
            var body = await Read(repository.Name, repository.Url, path + "/bundle.json", repository.Commit, MaxBundleBytes, cancel).ConfigureAwait(false);
            if (body == null)
            {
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

        return (bundles, print.ToString());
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

    /// <summary>A repository's file, or null when it has none. Kept on disk with its ETag.</summary>
    private async Task<byte[]?> Read(string repository, string url, string file, string? commit, int most, CancellationToken cancel)
    {
        var kept = Path.Combine(_folder, Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes($"{repository}\n{file}")))[..32]);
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
            if (tag != null)
            {
                File.WriteAllBytes(path, body);
                File.WriteAllText(path + ".etag", $"{tag}\n{Convert.ToHexString(SHA256.HashData(body))}");
            }
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            _log.LogDebug(e, "Couldn't keep {Path}", path); // read again next time
        }
    }
}
