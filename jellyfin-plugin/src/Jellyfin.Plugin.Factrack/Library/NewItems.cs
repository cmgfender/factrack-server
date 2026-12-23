using MediaBrowser.Controller.Entities.Movies;
using MediaBrowser.Controller.Entities.TV;
using MediaBrowser.Controller.Library;
using MediaBrowser.Model.Plugins;
using MediaBrowser.Model.Tasks;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.Factrack.Library;

/// <summary>
/// Gives titles their facts soon after they are added or changed, and checks the whole library the first time and
/// whenever the settings change.
/// </summary>
/// <param name="library">Says what was added.</param>
/// <param name="tasks">Runs the check of the whole library.</param>
/// <param name="facts">Does the work.</param>
/// <param name="log">The log.</param>
public sealed class NewItems(ILibraryManager library, ITaskManager tasks, FactsService facts, ILogger<NewItems> log) : BackgroundService
{
    private static readonly TimeSpan _quiet = TimeSpan.FromSeconds(30); // a new title changes several times while Jellyfin looks it up
    private static readonly TimeSpan _longest = TimeSpan.FromMinutes(10); // but a big scan never holds the first ones up for long

    private readonly HashSet<Guid> _waiting = [];
    private DateTime _first;
    private DateTime _last;

    /// <inheritdoc />
    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        library.ItemAdded += Noticed;
        library.ItemUpdated += Noticed;
        if (Plugin.Instance is { } plugin)
        {
            plugin.ConfigurationChanged += SettingsChanged;
        }

        try
        {
            await Task.Delay(_quiet, stoppingToken).ConfigureAwait(false);
            if (facts.Status().Checked == null)
            {
                tasks.QueueIfNotRunning<FactsTask>();
            }

            while (true)
            {
                await Task.Delay(TimeSpan.FromSeconds(5), stoppingToken).ConfigureAwait(false);
                List<Guid> ready;
                lock (_waiting)
                {
                    if (_waiting.Count == 0 || (DateTime.UtcNow - _last < _quiet && DateTime.UtcNow - _first < _longest))
                    {
                        continue;
                    }

                    ready = [.. _waiting];
                    _waiting.Clear();
                }

                try
                {
                    await facts.RunSome(ready, stoppingToken).ConfigureAwait(false);
                }
                catch (Exception e) when (e is not OperationCanceledException)
                {
                    log.LogWarning("New titles have to wait for the next check: {Message}", e.Message);
                }
            }
        }
        catch (OperationCanceledException)
        {
            // Jellyfin is stopping
        }
        finally
        {
            library.ItemAdded -= Noticed;
            library.ItemUpdated -= Noticed;
            if (Plugin.Instance is { } running)
            {
                running.ConfigurationChanged -= SettingsChanged;
            }
        }
    }

    private void SettingsChanged(object? sender, BasePluginConfiguration settings) => tasks.QueueScheduledTask<FactsTask>();

    private void Noticed(object? sender, ItemChangeEventArgs change)
    {
        if (change.Item is Movie or Episode)
        {
            lock (_waiting)
            {
                _last = DateTime.UtcNow;
                _first = _waiting.Count == 0 ? _last : _first;
                _waiting.Add(change.Item.Id);
            }
        }
    }
}
