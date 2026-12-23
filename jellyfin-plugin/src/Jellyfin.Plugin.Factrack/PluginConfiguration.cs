using MediaBrowser.Model.Plugins;

namespace Jellyfin.Plugin.Factrack;

/// <summary>The plugin's settings.</summary>
public class PluginConfiguration : BasePluginConfiguration
{
    /// <summary>Gets or sets a value indicating whether facts are added. Off removes every file Factrack wrote.</summary>
    public bool Enabled { get; set; } = true;

    /// <summary>Gets or sets how many facts to show: light, medium, heavy or everything.</summary>
    public string Amount { get; set; } = "medium";

    /// <summary>Gets or sets the language of the facts.</summary>
    public string Language { get; set; } = "en";

    /// <summary>Gets or sets a value indicating whether facts that give away something later are shown.</summary>
    public bool Spoilers { get; set; } // off until someone asks for them, as on the Factrack server

    /// <summary>Gets or sets a value indicating whether goofs are shown.</summary>
    public bool Goofs { get; set; } = true;

    /// <summary>Gets or sets a value indicating whether a second track has the dialogue and the facts together.</summary>
    public bool WithDialogue { get; set; } = true;

    /// <summary>Gets or sets a value indicating whether the files go next to the videos, or else in Jellyfin's own data folder.</summary>
    public bool NextToVideos { get; set; } = true;

    /// <summary>Gets or sets the ids of the libraries to leave alone.</summary>
    public string[] SkippedLibraries { get; set; } = [];

    /// <summary>Gets or sets the ids of the films and shows to leave alone.</summary>
    public string[] SkippedTitles { get; set; } = [];

    /// <summary>Gets or sets where facts come from, best first: a GitHub repository (owner/name) or a web address.</summary>
    public string[] Communities { get; set; } = [];
}
