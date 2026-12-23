using System.Globalization;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using Jellyfin.Plugin.Factrack.Library;
using MediaBrowser.Common;
using MediaBrowser.Common.Api;
using MediaBrowser.Model.Tasks;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Mvc;

namespace Jellyfin.Plugin.Factrack.Api;

/// <summary>What the settings page shows and does.</summary>
/// <param name="facts">Does the work.</param>
/// <param name="tasks">Runs it.</param>
/// <param name="jellyfin">Knows its own version.</param>
[ApiController]
[Authorize(Policy = Policies.RequiresElevation)]
[Route("Factrack")]
public class FactrackController(FactsService facts, ITaskManager tasks, IApplicationHost jellyfin) : ControllerBase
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
            Held = state.Titles.Values.Count(t => t.Held),
            WithProblems = state.Titles.Values.Count(t => t.Problem != null),
#if NET10_0_OR_GREATER
            Tracks = new[] { "Factrack", "Factrack with dialogue" }
#else
            Tracks = new[] { "Factrack.zxx", "Factrack with dialogue.mis" } // how Jellyfin 10.11 lists them
#endif
        });
    }

    /// <summary>Every title the community has facts for: how many it shows, or why it shows none.</summary>
    /// <returns>The titles by name, and the films and shows left alone.</returns>
    [HttpGet("Titles")]
    [Produces("application/json")]
    [ProducesResponseType(StatusCodes.Status200OK)]
    public ActionResult<object> Titles()
        => Ok(new
        {
            Titles = facts.Status().Titles.OrderBy(t => t.Value.Name, StringComparer.OrdinalIgnoreCase).Select(t => new
            {
                Id = t.Key.ToString("N"),
                t.Value.Name,
                Facts = t.Value.Files.Count > 0 ? t.Value.Facts : 0,
                t.Value.Problem,
                Group = t.Value.Group.ToString("N"),
                t.Value.GroupName
            }),
            LeftAlone = facts.LeftAlone().Select(t => new { Id = t.Id.ToString("N"), t.Name })
        });

    /// <summary>Leave a film or show alone, which takes its facts away, or give it facts again.</summary>
    /// <param name="id">The film or show.</param>
    /// <param name="alone">Whether to leave it alone.</param>
    /// <returns>Nothing.</returns>
    [HttpPost("Titles/{id}/LeaveAlone")]
    [ProducesResponseType(StatusCodes.Status204NoContent)]
    [ProducesResponseType(StatusCodes.Status503ServiceUnavailable)]
    public ActionResult LeaveAlone([FromRoute] Guid id, [FromQuery] bool alone = true)
    {
        if (Plugin.Instance is not { } plugin)
        {
            return StatusCode(StatusCodes.Status503ServiceUnavailable);
        }

        var others = plugin.Configuration.SkippedTitles.Where(s => !Guid.TryParse(s, out var other) || other != id);
        plugin.Configuration.SkippedTitles = (alone ? others.Append(id.ToString("N")) : others).ToArray();
        plugin.UpdateConfiguration(plugin.Configuration); // saves it, and starts a check
        return NoContent();
    }

    /// <summary>What helps to find a bug, with no title, file or address in it.</summary>
    /// <returns>Plain text.</returns>
    [HttpGet("Report")]
    [Produces("text/plain")]
    [ProducesResponseType(StatusCodes.Status200OK)]
    public ContentResult Report()
    {
        var state = facts.Status();
        var titles = state.Titles.Values;
        var c = Plugin.Instance?.Configuration ?? new();
        var text = new StringBuilder()
            .AppendLine(CultureInfo.InvariantCulture, $"Factrack {Plugin.Instance?.Version} on Jellyfin {jellyfin.ApplicationVersionString}, {RuntimeInformation.OSDescription} ({RuntimeInformation.OSArchitecture})")
            .AppendLine(CultureInfo.InvariantCulture, $"On: {c.Enabled}. Amount: {c.Amount}. Language: {c.Language}. With dialogue: {c.WithDialogue}. Spoilers: {c.Spoilers}. Goofs: {c.Goofs}. Next to videos: {c.NextToVideos}")
            .AppendLine(CultureInfo.InvariantCulture, $"Own sources: {c.Communities.Length}. Libraries left alone: {c.SkippedLibraries.Length}. Titles left alone: {c.SkippedTitles.Length}")
            .AppendLine(CultureInfo.InvariantCulture, $"Last checked: {state.Checked:u}. Titles: {titles.Count}. With facts: {titles.Count(t => t.Files.Count > 0)}. Waiting for Jellyfin: {titles.Count(t => t.Waiting)}. Waiting until nobody watches: {titles.Count(t => t.Held)}");
        if (state.Problem != null)
        {
            text.AppendLine("Last check: " + Anonymous(state.Problem));
        }

        foreach (var why in titles.Where(t => t.Problem != null).GroupBy(t => Anonymous(t.Problem!)).OrderByDescending(g => g.Count()))
        {
            text.AppendLine(CultureInfo.InvariantCulture, $"{why.Count()} x {why.Key}");
        }

        return Content(text.ToString(), "text/plain; charset=utf-8");
    }

    internal static string Anonymous(string problem)
        => Regex.Replace(Regex.Replace(Regex.Replace(problem, @"^.+\.srt (?=was)", "A file "), @"https?://\S+", "(address)"), @"'[^\r\n]*[\\/][^\r\n]*'|(?<!\S)(/|[A-Za-z]:\\|\\\\)[^\r\n]*", "(path)");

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
