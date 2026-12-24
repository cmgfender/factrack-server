using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Jellyfin.Data.Enums;
using Jellyfin.Plugin.Factrack.Format;
using MediaBrowser.Common.Configuration;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Entities.Movies;
using MediaBrowser.Controller.Entities.TV;
using MediaBrowser.Controller.Library;
using MediaBrowser.Controller.Providers;
using MediaBrowser.Model.Dto;
using MediaBrowser.Model.Entities;
using MediaBrowser.Model.IO;
using MediaBrowser.Model.MediaInfo;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.Factrack.Library;

/// <summary>What Factrack did for one title.</summary>
public sealed class TitleState
{
    /// <summary>Gets or sets the title, for people.</summary>
    public string Name { get; set; } = string.Empty;

    /// <summary>Gets or sets a fingerprint of everything the files depend on. The same again means nothing to do.</summary>
    public string Stamp { get; set; } = string.Empty;

    /// <summary>Gets or sets the files written.</summary>
    public List<string> Files { get; set; } = [];

    /// <summary>Gets or sets how many facts the title shows.</summary>
    public int Facts { get; set; }

    /// <summary>Gets or sets a value indicating whether it waits for Jellyfin to look inside the video.</summary>
    public bool Waiting { get; set; }

    /// <summary>Gets or sets a value indicating whether it waits until nobody is watching.</summary>
    public bool Held { get; set; }

    /// <summary>Gets or sets the film or show it can be left alone as.</summary>
    public Guid Group { get; set; }

    /// <summary>Gets or sets the name of that film or show.</summary>
    public string GroupName { get; set; } = string.Empty;

    /// <summary>Gets or sets why there are no facts, or what needs a look.</summary>
    public string? Problem { get; set; }
}

/// <summary>Everything kept between runs.</summary>
public sealed class LibraryState
{
    /// <summary>Gets or sets the titles the community has facts for, by Jellyfin's id.</summary>
    public Dictionary<Guid, TitleState> Titles { get; set; } = [];

    /// <summary>Gets or sets when the whole library was last checked.</summary>
    public DateTime? Checked { get; set; }

    /// <summary>Gets or sets what stopped the last check.</summary>
    public string? Problem { get; set; }
}

/// <summary>Finds the community's facts for the library, fits them to each copy and writes them as subtitle tracks.</summary>
public sealed class FactsService : IDisposable
{
    private const string FormatVersion = "3"; // change it when the files should be written again
    private static readonly TimeSpan _catalogAge = TimeSpan.FromMinutes(10);

    private readonly ILibraryManager _library;
    private readonly ILibraryMonitor _monitor;
    private readonly IProviderManager _providers;
    private readonly IFileSystem _files;
    private readonly Community _community;
    private readonly Sidecars _sidecars;
    private readonly DialogueReader _dialogue;
    private readonly ILogger<FactsService> _log;
    private readonly string _statePath;
    private readonly SemaphoreSlim _turn = new(1, 1);
    private readonly CancellationTokenSource _leaving = new();
    private readonly Lazy<LibraryState> _state;
    private (DateTime At, string Names, Catalog Catalog)? _catalog;

    /// <summary>Initializes a new instance of the <see cref="FactsService"/> class.</summary>
    /// <param name="library">Jellyfin's library.</param>
    /// <param name="monitor">Watches folders for changes.</param>
    /// <param name="providers">Refreshes a title so its new tracks show.</param>
    /// <param name="files">Jellyfin's file system.</param>
    /// <param name="community">The community's facts.</param>
    /// <param name="sidecars">The files written.</param>
    /// <param name="dialogue">Reads dialogue.</param>
    /// <param name="paths">Jellyfin's folders.</param>
    /// <param name="log">The log.</param>
    public FactsService(
        ILibraryManager library,
        ILibraryMonitor monitor,
        IProviderManager providers,
        IFileSystem files,
        Community community,
        Sidecars sidecars,
        DialogueReader dialogue,
        IApplicationPaths paths,
        ILogger<FactsService> log)
    {
        (_library, _monitor, _providers, _files) = (library, monitor, providers, files);
        (_community, _sidecars, _dialogue, _log) = (community, sidecars, dialogue, log);
        _statePath = Path.Combine(paths.DataPath, "factrack", "titles.json");
        _state = new(LoadState);
    }

    private static PluginConfiguration Settings => Plugin.Instance?.Configuration ?? new();

    /// <inheritdoc />
    public void Dispose()
    {
        _turn.Dispose();
        _leaving.Dispose();
    }

    /// <summary>The plugin is being uninstalled: stop, and take away every file it wrote.</summary>
    public void Leave()
    {
        _leaving.Cancel();
        var turn = _turn.Wait(TimeSpan.FromSeconds(20));
        try
        {
            RemoveEverything();
        }
        finally
        {
            SaveState();
            if (turn)
            {
                _turn.Release();
            }
        }
    }

    /// <summary>What was done so far, for the settings page.</summary>
    /// <returns>A copy of the state.</returns>
    public LibraryState Status()
    {
        lock (_state)
        {
            return new() { Titles = new(_state.Value.Titles), Checked = _state.Value.Checked, Problem = _state.Value.Problem };
        }
    }

    /// <summary>Gets a value indicating whether the last check couldn't be finished.</summary>
    public bool Stopped
    {
        get
        {
            lock (_state)
            {
                return _state.Value.Problem != null;
            }
        }
    }

    /// <summary>The films and shows left alone, by name.</summary>
    /// <returns>Their ids and names.</returns>
    public IReadOnlyList<(Guid Id, string Name)> LeftAlone()
        => Settings.SkippedTitles.Select(s => Guid.TryParse(s, out var id) ? _library.GetItemById(id) : null).OfType<BaseItem>()
            .Select(i => (i.Id, i.Name)).OrderBy(i => i.Name, StringComparer.OrdinalIgnoreCase).ToList();

    /// <summary>May giving this title its facts take minutes?</summary>
    /// <param name="id">Its Jellyfin id.</param>
    /// <returns>Whether the whole video may have to be read.</returns>
    public bool Slow(Guid id) => _library.GetItemById(id) is Video video && Slow(video);

    /// <summary>The titles that wait until nobody is watching, once nobody is.</summary>
    /// <returns>Their Jellyfin ids.</returns>
    public IReadOnlyCollection<Guid> Resumable()
    {
        lock (_state)
        {
            var held = _state.Value.Titles.Where(t => t.Value.Held).Select(t => t.Key).ToList();
            return held.Count == 0 || _dialogue.SomeoneWatching ? [] : held;
        }
    }

    /// <summary>Check the whole library.</summary>
    /// <param name="progress">Told how far along it is.</param>
    /// <param name="cancel">Stops it.</param>
    /// <returns>A task.</returns>
    public async Task RunAll(IProgress<double> progress, CancellationToken cancel)
    {
        using var either = CancellationTokenSource.CreateLinkedTokenSource(cancel, _leaving.Token);
        cancel = either.Token;
        await _turn.WaitAsync(cancel).ConfigureAwait(false);
        var turn = true;
        try
        {
            var settings = Settings;
            if (!settings.Enabled)
            {
                RemoveEverything();
                Change(s => (s.Checked, s.Problem) = (DateTime.UtcNow, null));
                return;
            }

            var catalog = await Catalog(settings, true, cancel).ConfigureAwait(false);
            var items = Items(null).Where(i => Wanted(i, settings)).Select(i => (Item: i, Paths: TitlePaths(i, catalog)))
                .Where(t => t.Paths.Any(p => p != null))
                .OrderBy(t => _state.Value.Titles.ContainsKey(t.Item.Id) ? 1 : Slow(t.Item) ? 2 : 0).ToList(); // new ones first, but those that take long last
            var known = _state.Value.Titles.Keys.ToList();
            for (var i = 0; i < items.Count; i++)
            {
                cancel.ThrowIfCancellationRequested();
                // Looked up again: it may have been matched to another title since
                if (_library.GetItemById(items[i].Item.Id) is Video item && TitlePaths(item, catalog) is var paths && paths.Any(p => p != null))
                {
                    await Process(item, paths, catalog, settings, cancel).ConfigureAwait(false);
                }

                progress.Report(100.0 * (i + 1) / items.Count);

                // Titles just added go first: reading a shelf of discs can take a day
                turn = false;
                _turn.Release();
                await _turn.WaitAsync(cancel).ConfigureAwait(false);
                turn = true;
            }

            // Titles that left the library, that the community dropped, or in a library now left alone
            var kept = items.Select(t => t.Item.Id).ToHashSet();
            foreach (var id in known.Where(id => !kept.Contains(id) && _state.Value.Titles.ContainsKey(id) && !Unsure(id, catalog, settings)))
            {
                Withdraw(id);
            }

            Change(s => (s.Checked, s.Problem) = (DateTime.UtcNow, catalog.Problem));
            _log.LogInformation("Facts are ready on {Count} titles", _state.Value.Titles.Values.Count(t => t.Files.Count > 0));
        }
        catch (CommunityDownException e)
        {
            Change(s => s.Problem = e.Message + ". The next check tries again.");
            throw;
        }
        finally
        {
            SaveState();
            if (turn)
            {
                _turn.Release();
            }
        }
    }

    /// <summary>Check a few titles, just added or changed.</summary>
    /// <param name="ids">Their Jellyfin ids.</param>
    /// <param name="cancel">Stops it.</param>
    /// <returns>A task.</returns>
    public async Task RunSome(IReadOnlyCollection<Guid> ids, CancellationToken cancel)
    {
        using var either = CancellationTokenSource.CreateLinkedTokenSource(cancel, _leaving.Token);
        cancel = either.Token;
        await _turn.WaitAsync(cancel).ConfigureAwait(false);
        try
        {
            var settings = Settings;
            if (!settings.Enabled)
            {
                ids.Where(_state.Value.Titles.ContainsKey).ToList().ForEach(Withdraw);
                return;
            }

            foreach (var item in Items(ids).Where(i => !Wanted(i, settings) && _state.Value.Titles.ContainsKey(i.Id)))
            {
                Withdraw(item.Id); // left alone while someone had it open
            }

            var catalog = await Catalog(settings, false, cancel).ConfigureAwait(false);
            foreach (var gone in ids.Where(id => _state.Value.Titles.ContainsKey(id) && _library.GetItemById(id) == null))
            {
                Withdraw(gone); // its video was removed: what was written for it goes too
            }

            foreach (var item in Items(ids).Where(i => Wanted(i, settings)))
            {
                var paths = TitlePaths(item, catalog);
                if (paths.Any(p => p != null))
                {
                    await Process(item, paths, catalog, settings, cancel).ConfigureAwait(false);
                }
                else if (_state.Value.Titles.ContainsKey(item.Id) && !Unsure(item.Id, catalog, settings))
                {
                    Withdraw(item.Id); // matched to another title: its old facts are wrong
                }
            }

            if (catalog.Problem is { } problem)
            {
                Change(s => s.Problem ??= problem); // so the next check comes sooner
            }
        }
        finally
        {
            SaveState();
            _turn.Release();
        }
    }

    /// <summary>Not listed, but a source that can't be read just now may list it: what it has stays.</summary>
    private bool Unsure(Guid id, Catalog catalog, PluginConfiguration settings) => catalog.Partial && _library.GetItemById(id) is Video item && Wanted(item, settings);

    private static List<string?> TitlePaths(Video item, Catalog catalog)
    {
        string? Listed(string kind, IHasProviderIds title, string episode)
        {
            string? Id(MetadataProvider p) => title.GetProviderId(p) is { Length: > 0 } id ? id : null;
            var keys = new[] { Id(MetadataProvider.Imdb), Id(MetadataProvider.Tmdb) is { } t ? "tmdb-" + t : null, kind == "tv" && Id(MetadataProvider.Tvdb) is { } v ? "tvdb-" + v : null };
            return keys.Where(k => k != null).Select(k => $"{kind}/{k}{episode}").FirstOrDefault(p => catalog.Repositories.Any(r => r.Paths.Contains(p)))
                ?? (Id(MetadataProvider.Tmdb) is { } tmdb ? catalog.Repositories.Select(r => r.ByTmdb.GetValueOrDefault($"{kind}/{tmdb}{episode}")).FirstOrDefault(p => p != null) : null);
        }

        string? Named() => Identifier.Identify(item.Path).Key is { } key && catalog.Repositories.Any(r => r.Paths.Contains(key)) ? key : null;
        if (item is not Episode e)
        {
            return [Listed("movies", item, string.Empty) ?? (string.IsNullOrEmpty(item.GetProviderId(MetadataProvider.Imdb)) ? Named() : null)];
        }

        if (e.Series is not { } series || e.ParentIndexNumber is not { } season || e.IndexNumber is not { } first)
        {
            return [Named()];
        }

        var last = Math.Clamp(e.IndexNumberEnd ?? first, first, first + 9);
        var paths = Enumerable.Range(first, last - first + 1)
            .Select(n => Listed("tv", series, FormattableString.Invariant($"/s{season:00}e{n:00}"))).ToList();
        return last == first && paths[0] == null && string.IsNullOrEmpty(series.GetProviderId(MetadataProvider.Imdb)) ? [Named()] : paths;
    }

    private static Dictionary<string, object?> Pick(Dictionary<string, object?> bundle, PluginConfiguration settings)
    {
        var everything = settings.Amount == "everything";
        return Picker.Compile(
            bundle,
            everything ? "all" : "official",
            everything || !Picker.Levels.ContainsKey(settings.Amount) ? "heavy" : settings.Amount,
            string.IsNullOrWhiteSpace(settings.Language) ? Picker.DefaultLang : settings.Language.Trim(),
            settings.Goofs ? null : Picker.CategoryGroups.Keys.Where(g => g != "goofs").ToList(),
            settings.Spoilers);
    }

    /// <summary>
    /// The title's versions, each by the name it has in the library. For a link Jellyfin 10.11 gives the file it leads to
    /// instead, but only looks for subtitles beside the link.
    /// </summary>
    private IEnumerable<MediaSourceInfo> Sources(Video item)
    {
        foreach (var source in item.GetMediaSources(false))
        {
            if (Guid.TryParse(source.Id, out var id) && (id == item.Id ? item : _library.GetItemById(id)) is Video { IsFileProtocol: true } video)
            {
                source.Path = video.Path;
            }

            yield return source;
        }
    }

    private IEnumerable<Video> Items(IReadOnlyCollection<Guid>? ids)
    {
        var query = new InternalItemsQuery { IncludeItemTypes = [BaseItemKind.Movie, BaseItemKind.Episode], IsVirtualItem = false, Recursive = true };
        var items = ids == null ? _library.GetItemList(query) : ids.Select(_library.GetItemById).OfType<BaseItem>();
        // Another version of a film is reached through the film itself
        return items.OfType<Video>().Where(v => v is Movie or Episode && v.ExtraType == null && string.IsNullOrEmpty(v.PrimaryVersionId?.ToString())
            && v.IsFileProtocol && !v.IsShortcut && v.VideoType == VideoType.VideoFile && !string.IsNullOrEmpty(v.Path));
    }

    private bool Wanted(Video item, PluginConfiguration settings)
        => !settings.SkippedTitles.Any(s => Guid.TryParse(s, out var id) && id == Group(item)) && (settings.SkippedLibraries.Length == 0 || !_library.GetCollectionFolders(item)
            .Any(f => settings.SkippedLibraries.Any(s => Guid.TryParse(s, out var id) && id == f.Id)));

    private static bool Slow(Video item) => item.GetMediaSources(false).Any(DialogueReader.Slow);

    private static Guid Group(Video item) => item is Episode { SeriesId: var show } && show != Guid.Empty ? show : item.Id;

    private async Task<Catalog> Catalog(PluginConfiguration settings, bool fresh, CancellationToken cancel)
    {
        var names = Community.Names(settings);
        var key = string.Join('\n', names);
        if (fresh || _catalog is not { } had || had.Names != key || DateTime.UtcNow - had.At > _catalogAge)
        {
            _catalog = had = (DateTime.UtcNow, key, await _community.ReadCatalog(names, cancel).ConfigureAwait(false));
        }

        return had.Catalog;
    }

    private async Task Process(Video item, List<string?> paths, Catalog catalog, PluginConfiguration settings, CancellationToken cancel)
    {
        var before = _state.Value.Titles.GetValueOrDefault(item.Id);
        var unread = false;
        var after = new TitleState { Name = item is Episode e ? $"{e.SeriesName} S{e.ParentIndexNumber:00}E{e.IndexNumber:00}{(e.IndexNumberEnd > e.IndexNumber ? $"-E{e.IndexNumberEnd:00}" : null)}" : item.Name, Files = before?.Files ?? [], Group = Group(item), GroupName = (item as Episode)?.SeriesName ?? item.Name };
        try
        {
            var titles = new List<List<Dictionary<string, object?>>?>();
            var stamp = new StringBuilder(FormatVersion).Append(JsonSerializer.Serialize(
                new { settings.Amount, settings.Language, settings.Spoilers, settings.Goofs, settings.WithDialogue, settings.NextToVideos }));
            foreach (var path in paths)
            {
                if (path == null)
                {
                    titles.Add(null);
                    continue;
                }

                var (bundles, print, missing) = await _community.ReadTitle(catalog, path, cancel).ConfigureAwait(false);
                if (missing && bundles.Count == 0)
                {
                    unread = true; // its only source can't be read just now: what is there stays
                    return;
                }

                titles.Add(bundles.Count > 0 ? bundles : null);
                stamp.Append(path).Append(print);
            }

            // Every version of a title (4K, 1080p...) gets its own fit; a film in several files gets one over them all
            var groups = Sources(item).Where(s => s.Protocol == MediaProtocol.File && s.VideoType is null or VideoType.VideoFile && File.Exists(s.Path))
                .Select(s => new List<VideoFile> { new(s.Id == item.Id.ToString("N") ? item : _library.GetItemById(Guid.Parse(s.Id)) as Video ?? item, s) }).ToList();
            foreach (var part in item.GetAdditionalParts())
            {
                if (groups.Find(g => g[0].Item.Id == item.Id) is { } film && Sources(part).FirstOrDefault(s => s.Id == part.Id.ToString("N")) is { } source)
                {
                    film.Add(new(part, source));
                }
            }

            if (groups.Count == 0 || groups.Any(g => g.Any(f => f.Source.MediaStreams is not { Count: > 0 })))
            {
                // What is there stays. Jellyfin says when it has looked inside
                after.Facts = before?.Facts ?? 0;
                after.Waiting = groups.Count > 0;
                after.Problem = groups.Count == 0 ? "The video can't be reached just now." : null;
                return;
            }

            foreach (var f in groups.SelectMany(g => g).Where(f => !_dialogue.Open(f.Item.Id)))
            {
                // Radarr and Sonarr rename our files with the video, to names they'd keep on the menu under for good
                if (f.Source.MediaStreams.Where(s => s.IsExternal && s.Path != null && SubtitleNames.Renamed(s.Path, f.Source.Path) && _sidecars.Ours(s.Path)).ToList().Count(s => Remove(s.Path)) > 0)
                {
                    Refresh(f.Item.Id);
                }
            }

            foreach (var f in groups.SelectMany(g => g))
            {
                stamp.Append(FormattableString.Invariant($"\n{f.Source.Path}|{DialogueReader.Stamp(f.Source.Path)}|{f.Source.RunTimeTicks}|{DialogueReader.Signature(f.Source)}"));
            }

            after.Stamp = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(stamp.ToString())));
            if (before?.Stamp == after.Stamp && before.Files.All(File.Exists))
            {
                (before.Group, before.GroupName, before.Held) = (after.Group, after.GroupName, false);
                after = before;
                return;
            }

            if (groups.Any(g => g.Any(f => _dialogue.Open(f.Item.Id))))
            {
                throw new SomeoneWatchingException();
            }

            var made = new List<string>();
            foreach (var group in groups)
            {
                await ProcessCopy(group, titles, groups.Count > 1, settings, made, after, cancel).ConfigureAwait(false);
            }

            if (after.Files.Except(made).ToList().Count(Remove) > 0)
            {
                foreach (var f in groups.SelectMany(g => g))
                {
                    Refresh(f.Item.Id); // or the tracks that are gone stay on the menu
                }
            }

            after.Files = made;
            if (after.Problem != null)
            {
                _log.LogInformation("{Title}: {Problem}", after.Name, after.Problem);
            }
        }
        catch (SomeoneWatchingException)
        {
            (after.Held, after.Facts, after.Problem, after.Stamp) = (true, before?.Facts ?? 0, null, string.Empty); // what is there stays
        }
        catch (Exception e2) when (e2 is DialogueUnreadableException or IOException or UnauthorizedAccessException)
        {
            // What is there stays, and the next check tries again
            after.Problem = e2.Message;
            after.Stamp = string.Empty;
            _log.LogWarning("{Title}: {Problem}", after.Name, e2.Message);
        }
        catch (Exception e3) when (e3 is not (OperationCanceledException or CommunityDownException))
        {
            after.Problem = "Something went wrong. Jellyfin's log says what.";
            after.Stamp = string.Empty;
            _log.LogError(e3, "{Title}", after.Name); // one title's trouble never stops the others
        }
        finally
        {
            if (!unread)
            {
                Change(s => s.Titles[item.Id] = after);
            }
        }
    }

    private async Task ProcessCopy(
        List<VideoFile> group, List<List<Dictionary<string, object?>>?> titles, bool versions, PluginConfiguration settings, List<string> made, TitleState state, CancellationToken cancel)
    {
        var copies = new List<Copy>();
        foreach (var f in group)
        {
            var (cues, sure) = await _dialogue.Read(f.Item, f.Source, cancel).ConfigureAwait(false);
            if (!sure)
            {
                state.Stamp = string.Empty; // the next check tries again
            }

            var pictures = cues.Count == 0 && group.Count == 1 && titles.Count == 1 ? await _dialogue.PictureTimes(f.Source, cancel).ConfigureAwait(false) : [];
            copies.Add(new Copy(cues, f.Source.RunTimeTicks / TimeSpan.TicksPerMillisecond, SubtitleNames.Edition(f.Source.Path) ?? (versions ? f.Source.Name : null)) { Pictures = pictures });
        }

        var said = copies[0].Dialogue.Select(c => c.ToCue()).ToList();
        var merged = titles.ConvertAll(bundles => bundles == null ? null : Merger.All(bundles, group.Count == 1 && titles.Count == 1 ? said : null));
        var tracks = merged.ConvertAll(m => m == null ? null : Pick(m, settings));
        if (!tracks.Any(t => t != null && Picker.Notes(t).Any()))
        {
            state.Problem = "The community has no facts for this title with these settings.";
            return;
        }

        var fitted = tracks.Count > 1 ? Placer.Episodes(tracks, copies[0]) is { } both ? [both] : null
            : group.Count > 1 ? Placer.Parts(tracks[0]!, copies)
            : Placer.Film(tracks[0]!, copies[0], merged[0]) is { } one ? [one] : null;
        if (fitted == null)
        {
            state.Problem = copies.Any(c => c.Pictures.Count > 0)
                ? "Its only English subtitles are pictures, and the times they appear don't match these facts closely enough to place them. An English .srt next to the video fixes that."
                : "No English subtitles to time the facts with. Add an .srt next to the video.";
            return;
        }

        if (!fitted.Any(t => Picker.Notes(t).Any()))
        {
            state.Problem = "None of these facts match what is said in this copy. It may be another cut, or its subtitles belong to another film.";
            return;
        }

        state.Facts = Math.Max(state.Facts, fitted.Sum(t => Picker.Notes(t).Count()));
        for (var i = 0; i < fitted.Count; i++)
        {
            if (Picker.Notes(fitted[i]).Any())
            {
                WriteFiles(group[i], fitted[i], copies[i].Dialogue, settings, made, state);
            }
        }
    }

    private void WriteFiles(VideoFile file, Dictionary<string, object?> track, IReadOnlyList<DialogueCue> dialogue, PluginConfiguration settings, List<string> made, TitleState state)
    {
        var name = Path.GetFileNameWithoutExtension(file.Source.Path);
        var beside = Path.GetDirectoryName(file.Source.Path)!;
        if (SubtitleNames.Server.Select(x => Path.Combine(beside, name + x)).Any(p => File.Exists(p) && SubtitleNames.Marked(p) && !_sidecars.Wrote(p)))
        {
            state.Problem = "This title already has facts from a Factrack server or an earlier install, so the plugin leaves it alone. Delete those files to let it take over.";
            state.Stamp = string.Empty; // looked at again each time: the file in the way may be gone
            return;
        }

        var texts = new List<(string Name, string Text)> { (name + SubtitleNames.Facts, Renderer.ToSrt(track)) };
        if (settings.WithDialogue && dialogue.Count > 0)
        {
            // The film's own italics stay. An arrow in a line of dialogue could pass for a timing line in some players
            var cues = dialogue.Select(c => new Cue(c.StartMs, c.EndMs, c.Text, c.Styled.Select(l => l.Replace("-->", "--\u203a", StringComparison.Ordinal)).ToList()));
            texts.Add((name + SubtitleNames.WithDialogue, Renderer.ToCombinedSrt(track, cues)));
        }

        // Jellyfin also reads subtitles kept in its own data folder: the way in when the videos can't be written to
        var inside = file.Item.GetInternalMetadataPath();
        var changed = false;
        foreach (var (fileName, text) in texts)
        {
            var written = Written.NotOurs;
            var path = Path.Combine(beside, fileName);
            try
            {
                written = settings.NextToVideos ? Write(path, text) : Keep();
            }
            catch (PathTooLongException)
            {
                state.Problem = $"The video's name is too long: with \"{fileName[name.Length..]}\" after it, no disk takes it. A shorter name fixes that.";
                continue;
            }
            catch (Exception e) when (settings.NextToVideos && e is IOException or UnauthorizedAccessException)
            {
                _log.LogDebug(e, "Can't write next to {Path}, so its facts are kept in Jellyfin's data folder", file.Source.Path);
                written = Keep();
            }

            if (written is Written.Changed or Written.Same)
            {
                made.Add(path);
                changed |= written == Written.Changed;
            }
            else
            {
                state.Problem = written == Written.Edited
                    ? $"{fileName} was edited by hand, so it is left as it is. Delete it to get Factrack's facts back."
                    : $"{fileName} wasn't written by this plugin, so it is left alone.";
                state.Stamp = string.Empty;
            }

            Written Keep()
            {
                Directory.CreateDirectory(inside);
                path = Path.Combine(inside, fileName);
                return Write(path, text);
            }
        }

        if (changed)
        {
            Refresh(file.Item.Id);
        }
    }

    private Written Write(string path, string text)
    {
        _monitor.ReportFileSystemChangeBeginning(path); // or each file would set off a scan of its folder
        try
        {
            return _sidecars.Write(path, text);
        }
        finally
        {
            _monitor.ReportFileSystemChangeComplete(path, false);
        }
    }

    private bool Remove(string path)
    {
        // A drive that is away has no folder: the file stays known, and goes when the drive is back
        if (!Directory.Exists(Path.GetDirectoryName(path)))
        {
            return false;
        }

        _monitor.ReportFileSystemChangeBeginning(path);
        try
        {
            return _sidecars.Remove(path);
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            _log.LogWarning("Couldn't remove {Path}: {Message}", path, e.Message);
            return false;
        }
        finally
        {
            _monitor.ReportFileSystemChangeComplete(path, false);
        }
    }

    private void Withdraw(Guid id)
    {
        var files = _state.Value.Titles[id].Files;
        if (files.Count > 0 && _dialogue.Open(id) && !_leaving.IsCancellationRequested)
        {
            Change(s => s.Titles[id].Held = true);
            return;
        }

        // A drive that is away: the title stays known. When Jellyfin dropped the title, its folder went with it, and the
        // receipts still say which files are ours should they come back
        if (files.Any(f => !Directory.Exists(Path.GetDirectoryName(f))) && _library.GetItemById(id) != null)
        {
            return;
        }

        var removed = files.Count(Remove);
        Change(s => s.Titles.Remove(id));
        if (removed > 0 && _library.GetItemById(id) != null)
        {
            Refresh(id);
        }
    }

    private void RemoveEverything()
    {
        foreach (var id in _state.Value.Titles.Keys.ToList())
        {
            Withdraw(id);
        }

        var open = _state.Value.Titles.Values.SelectMany(t => t.Files).ToHashSet();
        foreach (var path in _sidecars.Paths.Where(p => !open.Contains(p)))
        {
            Remove(path);
        }
    }

    /// <summary>Have Jellyfin look at the title's subtitle files again, so its tracks are right.</summary>
    private void Refresh(Guid id) => _providers.QueueRefresh(id, new MetadataRefreshOptions(new DirectoryService(_files)), RefreshPriority.Normal);

    private void Change(Action<LibraryState> change)
    {
        lock (_state)
        {
            change(_state.Value);
        }
    }

    private LibraryState LoadState()
    {
        try
        {
            return JsonSerializer.Deserialize<LibraryState>(File.ReadAllText(_statePath)) ?? new();
        }
        catch (Exception e) when (e is IOException or JsonException or UnauthorizedAccessException)
        {
            return new(); // every title is looked at again; the receipts still say which files are ours
        }
    }

    private void SaveState()
    {
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(_statePath)!);
            lock (_state)
            {
                File.WriteAllText(_statePath + ".new", JsonSerializer.Serialize(_state.Value));
                File.Move(_statePath + ".new", _statePath, true);
            }
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        {
            _log.LogWarning("Couldn't save {Path}: {Message}", _statePath, e.Message);
        }
    }

    private sealed record VideoFile(Video Item, MediaSourceInfo Source);
}
