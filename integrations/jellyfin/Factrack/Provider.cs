using System.Text.Json;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Entities.TV;
using MediaBrowser.Controller.Library;
using MediaBrowser.Controller.Providers;
using MediaBrowser.Controller.Subtitles;
using MediaBrowser.Model.Providers;
using Microsoft.Extensions.Caching.Memory;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.Factrack;

public sealed class Provider(ILibraryManager library, IHttpClientFactory factory, ILogger<Provider> log)
    : ISubtitleProvider, IDisposable
{
    // Jellyfin gives GetSubtitles an opaque result id. Never accept a URL or path from that id.
    private readonly MemoryCache results = new(new MemoryCacheOptions { SizeLimit = 16 * 1024 * 1024 });
    private sealed record Hit(Track Track, string Source, string Server, string Level);
    public string Name => "Factrack";
    public IEnumerable<VideoContentType> SupportedMediaTypes => [VideoContentType.Movie, VideoContentType.Episode];

    private static async Task<HttpResponseMessage> Lookup(HttpClient client, Uri url, CancellationToken token)
    {
        // Retry a transient service or transport failure once within the same time budget.
        try
        {
            var response = await client.GetAsync(url, token).ConfigureAwait(false);
            if ((int)response.StatusCode < 500) return response;
            response.Dispose();
        }
        catch (HttpRequestException e) when (e.HttpRequestError is HttpRequestError.ConnectionError
            or HttpRequestError.NameResolutionError or HttpRequestError.ResponseEnded)
        {
        }
        await Task.Delay(300, token).ConfigureAwait(false);
        return await client.GetAsync(url, token).ConfigureAwait(false);
    }

    public async Task<IEnumerable<RemoteSubtitleInfo>> Search(SubtitleSearchRequest request, CancellationToken cancellationToken)
    {
        var config = Plugin.Instance?.Configuration;
        if (config == null || config.Source is not ("Community" or "Server") ||
            request.IsAutomated || request.IsPerfectMatch || string.IsNullOrWhiteSpace(request.MediaPath) ||
            request.Language?.ToLowerInvariant() is not ("eng" or "en" or "zxx"))
            return [];

        if (library.FindByPath(request.MediaPath, false) is not Video video || video.IsStacked) return [];
        // A manual search is also how people find dialogue. Avoid adding another copy of our own track.
        if (video.GetMediaStreams().Any(stream => stream.IsExternal &&
            stream.Path?.EndsWith(".factrack.zxx.srt", StringComparison.OrdinalIgnoreCase) == true))
            return [];
        if (video is Episode ep && (ep.ParentIndexNumber is null or < 0 || ep.IndexNumber is null or < 0 ||
            (ep.IndexNumberEnd.HasValue && ep.IndexNumberEnd != ep.IndexNumber))) return [];
        var episode = video as Episode;
        var ids = episode == null ? video.ProviderIds : episode.Series?.ProviderIds;
        var imdb = ids?.FirstOrDefault(p => p.Key.Equals("Imdb", StringComparison.OrdinalIgnoreCase)).Value;
        var target = new Target(video.Id, imdb, episode?.ParentIndexNumber, episode?.IndexNumber,
            request.RuntimeTicks / TimeSpan.TicksPerMillisecond);
        var source = config.Source;
        var server = config.Server;
        var level = config.Level;
        var url = target.Address(source, server, level);
        if (url == null) return [];
        try
        {
            using var client = factory.CreateClient(Name);
            using var timeout = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
            timeout.CancelAfter(TimeSpan.FromSeconds(7));
            using var response = await Lookup(client, url, timeout.Token).ConfigureAwait(false);
            if (response.StatusCode == System.Net.HttpStatusCode.NotFound) return [];
            response.EnsureSuccessStatusCode();
            using var document = JsonDocument.Parse(await response.Content.ReadAsByteArrayAsync(cancellationToken).ConfigureAwait(false));
            var track = Track.Read(document.RootElement, target, source == "Community");
            if (track == null) return [];
            var id = Guid.NewGuid().ToString("N");
            results.Set(id, new Hit(track, source, server, level), new MemoryCacheEntryOptions
            {
                AbsoluteExpirationRelativeToNow = TimeSpan.FromMinutes(10),
                Size = track.Data.Length + 1024
            });
            var timing = track.Fitted ? "Fitted to your copy" : "Timing may vary by edition";
            return [new RemoteSubtitleInfo
            {
                ProviderName = Name, Id = id, ThreeLetterISOLanguageName = "eng", Format = "srt",
                Name = $"Factrack trivia only · {source} · {track.Count} {(track.Count == 1 ? "fact" : "facts")}",
                Author = "Factrack", Comment = timing, IsHashMatch = false, Forced = false, HearingImpaired = false
            }];
        }
        catch (Exception e) when (e is HttpRequestException or JsonException or IOException ||
                                   (e is OperationCanceledException && !cancellationToken.IsCancellationRequested))
        {
            var reason = e is HttpRequestException http ? http.StatusCode?.ToString() ?? http.HttpRequestError.ToString() : e.GetType().Name;
            log.LogWarning("Factrack {Source} lookup failed ({Reason}). Try again later.", source, reason);
            return [];
        }
    }

    public Task<SubtitleResponse> GetSubtitles(string id, CancellationToken cancellationToken)
    {
        cancellationToken.ThrowIfCancellationRequested();
        var config = Plugin.Instance?.Configuration;
        if (!results.TryGetValue<Hit>(id, out var hit) || hit == null || hit.Source != config?.Source ||
            hit.Server != config.Server || hit.Level != config.Level)
            throw new FileNotFoundException("Factrack search expired. Search again to refresh the results.");
        return Task.FromResult(new SubtitleResponse
        {
            Language = "Factrack.zxx", Format = "srt", Stream = new MemoryStream(hit.Track.Data, writable: false)
        });
    }

    public void Dispose() => results.Dispose();
}
