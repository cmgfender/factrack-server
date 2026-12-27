using MediaBrowser.Common.Configuration;
using MediaBrowser.Common.Plugins;
using MediaBrowser.Controller;
using MediaBrowser.Controller.Plugins;
using MediaBrowser.Controller.Subtitles;
using MediaBrowser.Model.Plugins;
using MediaBrowser.Model.Serialization;
using Microsoft.Extensions.DependencyInjection;

namespace Jellyfin.Plugin.Factrack;

public sealed class Settings : BasePluginConfiguration
{
    public string Source { get; set; } = "Off";
    public string Server { get; set; } = "";
    public string Level { get; set; } = "medium";
}

public sealed class Plugin : BasePlugin<Settings>, IHasWebPages
{
    public Plugin(IApplicationPaths paths, IXmlSerializer serializer) : base(paths, serializer)
        => Instance = this;

    internal static Plugin? Instance { get; private set; }
    public override Guid Id => new("4db70a02-4662-46e1-9602-ed8b31d5e9fd");
    public override string Name => "Factrack";
    public override string Description => "Find timed movie and episode facts in the subtitle search.";

    public IEnumerable<PluginPageInfo> GetPages()
    {
        foreach (var ext in new[] { "html", "js" })
            yield return new PluginPageInfo
            {
                Name = ext == "html" ? Name : Name + ".js",
                EmbeddedResourcePath = GetType().Namespace + ".Web.settings." + ext
            };
    }
}

public sealed class Registration : IPluginServiceRegistrator
{
    public void RegisterServices(IServiceCollection services, IServerApplicationHost host)
    {
        services.AddHttpClient("Factrack", client =>
        {
            client.Timeout = TimeSpan.FromSeconds(6);
            client.MaxResponseContentBufferSize = 3 * 1024 * 1024;
            client.DefaultRequestHeaders.UserAgent.ParseAdd("Factrack-Jellyfin/0.1");
        }).ConfigurePrimaryHttpMessageHandler(() => new HttpClientHandler
        {
            AllowAutoRedirect = false,
            UseCookies = false
        });
        services.AddSingleton<ISubtitleProvider, Provider>();
    }
}
