using System.Globalization;
using Jellyfin.Plugin.Factrack.Library;
using MediaBrowser.Common.Configuration;
using MediaBrowser.Common.Plugins;
using MediaBrowser.Controller;
using MediaBrowser.Controller.Plugins;
using MediaBrowser.Model.Plugins;
using MediaBrowser.Model.Serialization;
using Microsoft.Extensions.DependencyInjection;

namespace Jellyfin.Plugin.Factrack;

/// <summary>Community facts as subtitle tracks, from inside Jellyfin.</summary>
public class Plugin : BasePlugin<PluginConfiguration>, IHasWebPages
{
    /// <summary>Initializes a new instance of the <see cref="Plugin"/> class.</summary>
    /// <param name="paths">Jellyfin's folders.</param>
    /// <param name="xml">Reads and writes the settings.</param>
    public Plugin(IApplicationPaths paths, IXmlSerializer xml)
        : base(paths, xml)
    {
        Instance = this;
    }

    /// <summary>Gets the running plugin.</summary>
    public static Plugin? Instance { get; private set; }

    /// <summary>Raised when someone uninstalls the plugin, while it still runs. An update doesn't raise it.</summary>
    internal event Action? Uninstalling;

    /// <inheritdoc />
    public override string Name => "Factrack";

    /// <inheritdoc />
    public override Guid Id => new("7c3f0a52-5a0e-4d0b-9a63-1f1f6d8f2b7e");

    /// <inheritdoc />
    public override string Description => "Facts about the film or episode you're watching, at the moment they matter, as a subtitle track.";

    /// <inheritdoc />
    public override void OnUninstalling()
    {
        Uninstalling?.Invoke();
        base.OnUninstalling();
    }

    /// <inheritdoc />
    public IEnumerable<PluginPageInfo> GetPages() =>
    [
        new() { Name = Name, EmbeddedResourcePath = string.Format(CultureInfo.InvariantCulture, "{0}.Configuration.configPage.html", GetType().Namespace) }
    ];
}

/// <summary>Tells Jellyfin about the plugin's parts.</summary>
public class PluginServiceRegistrator : IPluginServiceRegistrator
{
    /// <inheritdoc />
    public void RegisterServices(IServiceCollection serviceCollection, IServerApplicationHost applicationHost)
    {
        serviceCollection.AddSingleton<Community>();
        serviceCollection.AddSingleton<Sidecars>();
        serviceCollection.AddSingleton<DialogueReader>();
        serviceCollection.AddSingleton<FactsService>();
        serviceCollection.AddHostedService<NewItems>();
    }
}
