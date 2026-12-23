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
            Titles = state.Titles.Values.Where(t => t.Problem != null).OrderBy(t => t.Name, StringComparer.OrdinalIgnoreCase)
                .Take(200).Select(t => new { t.Name, t.Problem })
        });
    }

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
