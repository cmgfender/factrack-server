using MediaBrowser.Model.Tasks;

namespace Jellyfin.Plugin.Factrack.Library;

/// <summary>Brings new facts to the whole library, every few hours.</summary>
/// <param name="facts">Does the work.</param>
public class FactsTask(FactsService facts) : IScheduledTask
{
    /// <inheritdoc />
    public string Name => "Add facts to your library";

    /// <inheritdoc />
    public string Key => "FactrackAddFacts";

    /// <inheritdoc />
    public string Description => "Looks for new community facts for your films and episodes, and writes them as subtitle tracks.";

    /// <inheritdoc />
    public string Category => "Factrack";

    /// <inheritdoc />
    public Task ExecuteAsync(IProgress<double> progress, CancellationToken cancellationToken) => facts.RunAll(progress, cancellationToken);

    /// <inheritdoc />
    public IEnumerable<TaskTriggerInfo> GetDefaultTriggers() =>
        [new() { Type = TaskTriggerInfoType.IntervalTrigger, IntervalTicks = TimeSpan.FromHours(6).Ticks }];
}
