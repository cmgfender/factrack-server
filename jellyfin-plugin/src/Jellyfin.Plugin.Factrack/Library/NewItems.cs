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
    private static readonly TimeSpan _retry = TimeSpan.FromMinutes(15); // when the community can't be reached

    private readonly Dictionary<Guid, DateTime> _waiting = []; // when each last changed: a big scan never holds up the ones it is done with

    private readonly Queue<Guid> _discs = []; // titles that may take minutes: one at a time, after everything quick

    /// <inheritdoc />
    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        library.ItemAdded += Noticed;
        library.ItemUpdated += Noticed;
        library.ItemRemoved += Noticed;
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

            var looked = DateTime.UtcNow;
            var (wait, again) = (_retry, (DateTime?)null);
            while (true)
            {
                await Task.Delay(TimeSpan.FromSeconds(5), stoppingToken).ConfigureAwait(false);

                // A check that couldn't be finished doesn't wait for the next one, but asks less and less often
                if (!facts.Stopped)
                {
                    (wait, again) = (_retry, null);
                }
                else if (DateTime.UtcNow >= (again ??= DateTime.UtcNow + wait))
                {
                    tasks.QueueIfNotRunning<FactsTask>();
                    (wait, again) = (wait * 2, null);
                }

                List<Guid> ready;
                lock (_waiting)
                {
                    ready = _waiting.Where(w => DateTime.UtcNow - w.Value >= _quiet).Select(w => w.Key).ToList();
                    ready.ForEach(id => _waiting.Remove(id));
                }

                var slow = ready.Where(facts.Slow).ToHashSet();
                ready.RemoveAll(slow.Contains);
                foreach (var id in slow.Where(id => !_discs.Contains(id)))
                {
                    _discs.Enqueue(id);
                }

                // Titles that waited until nobody is watching
                if (_discs.Count == 0 && DateTime.UtcNow - looked >= TimeSpan.FromMinutes(1))
                {
                    facts.Resumable().ToList().ForEach(_discs.Enqueue);
                    looked = DateTime.UtcNow;
                }

                if (ready.Count == 0 && _discs.TryDequeue(out var disc))
                {
                    ready.Add(disc);
                }

                if (ready.Count == 0)
                {
                    continue;
                }

                try
                {
                    await facts.RunSome(ready, stoppingToken).ConfigureAwait(false);
                }
                catch (CommunityDownException e)
                {
                    log.LogWarning("{Message}. New titles are tried again in {Minutes} minutes", e.Message, _retry.TotalMinutes);
                    lock (_waiting)
                    {
                        ready.ForEach(id => _waiting.TryAdd(id, DateTime.UtcNow + _retry));
                    }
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
            library.ItemRemoved -= Noticed;
            if (Plugin.Instance is { } running)
            {
                running.ConfigurationChanged -= SettingsChanged;
                running.Uninstalling -= facts.Leave;
            }
        }
    }

    private void SettingsChanged(object? sender, BasePluginConfiguration settings) => tasks.CancelIfRunningAndQueue<FactsTask>(); // from the start: titles that stay the same take no time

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
