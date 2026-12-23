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

    private readonly Dictionary<Guid, DateTime> _waiting = []; // when each last changed: a big scan never holds up the ones it is done with

    /// <inheritdoc />
    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        library.ItemAdded += Noticed;
        library.ItemUpdated += Noticed;
        if (Plugin.Instance is { } plugin)
        {
            plugin.ConfigurationChanged += SettingsChanged;
            plugin.Uninstalling += facts.Leave;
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
                    ready = _waiting.Where(w => DateTime.UtcNow - w.Value >= _quiet).Select(w => w.Key).ToList();
                    ready.ForEach(id => _waiting.Remove(id));
                }

                if (ready.Count == 0)
                {
                    continue;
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
                running.Uninstalling -= facts.Leave;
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
                _waiting[change.Item.Id] = DateTime.UtcNow;
            }
        }
    }
}
