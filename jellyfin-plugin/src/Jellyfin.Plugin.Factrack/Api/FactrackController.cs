using Jellyfin.Plugin.Factrack.Library;
using MediaBrowser.Common.Api;
using MediaBrowser.Model.Tasks;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Mvc;

namespace Jellyfin.Plugin.Factrack.Api;

/// <summary>What the settings page shows and does.</summary>
/// <param name="facts">Does the work.</param>
/// <param name="tasks">Runs it.</param>
[ApiController]
[Authorize(Policy = Policies.RequiresElevation)]
[Route("Factrack")]
public class FactrackController(FactsService facts, ITaskManager tasks) : ControllerBase
{
    /// <summary>How many titles have facts, and which need a look.</summary>
    /// <returns>The status.</returns>
    [HttpGet("Status")]
    [Produces("application/json")]
    [ProducesResponseType(StatusCodes.Status200OK)]
    public ActionResult<object> Status()
    {
        var state = facts.Status();
        var task = tasks.ScheduledTasks.FirstOrDefault(t => t.ScheduledTask is FactsTask);
        return Ok(new
        {
            Running = task?.State != TaskState.Idle,
            Progress = task?.CurrentProgress,
            state.Checked,
            state.Problem,
            WithFacts = state.Titles.Values.Count(t => t.Files.Count > 0),
            Waiting = state.Titles.Values.Count(t => t.Waiting && t.Files.Count == 0),
            WithProblems = state.Titles.Values.Count(t => t.Problem != null),
#if NET10_0_OR_GREATER
            Tracks = new[] { "Factrack", "Factrack with dialogue" }
#else
            Tracks = new[] { "Factrack.zxx", "Factrack with dialogue.mis" } // how Jellyfin 10.11 lists them
#endif
        });
    }

    /// <summary>Every title the community has facts for: how many it shows, or why it shows none.</summary>
    /// <returns>The titles, by name.</returns>
    [HttpGet("Titles")]
    [Produces("application/json")]
    [ProducesResponseType(StatusCodes.Status200OK)]
    public ActionResult<object> Titles()
        => Ok(facts.Status().Titles.OrderBy(t => t.Value.Name, StringComparer.OrdinalIgnoreCase)
            .Select(t => new { Id = t.Key.ToString("N"), t.Value.Name, Facts = t.Value.Files.Count > 0 ? t.Value.Facts : 0, t.Value.Problem }));

    /// <summary>Check the library now.</summary>
    /// <returns>Nothing.</returns>
    [HttpPost("Check")]
    [ProducesResponseType(StatusCodes.Status204NoContent)]
    public ActionResult Check()
    {
        tasks.QueueIfNotRunning<FactsTask>();
        return NoContent();
    }
}
