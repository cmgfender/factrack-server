using Jellyfin.Plugin.Factrack;
using System.Text;
using System.Text.Json;

var id = Guid.NewGuid();
var movie = new Target(id, "tt0111161", null, null, 1000000);
var ep = new Target(id, "tt0052520", 1, 8, null);
var count = 0;
void Check(bool condition, string name)
{
    if (!condition) throw new Exception(name);
    count++;
}
Check(movie.Address("Off", "", "light") == null, "off");
Check(movie.Address("Server", "https://host.test/ft/", "medium")?.PathAndQuery ==
    $"/ft/api/v1/media/jellyfin/{id:N}/notes?lang=en", "proxy");
foreach (var bad in new[] { "file:///tmp/data", "", "host", "https://a:b@host", "https://a?a", "https://a#b" })
    Check(movie.Address("Server", bad, "medium") == null, "bad address");
Check(ep.Address("Community", "", "heavy")?.AbsolutePath.EndsWith("tv/tt0052520/s01e08/official-heavy.en.json") == true, "episode");
Check((movie with { Imdb = null }).Address("Community", "", "light") == null, "missing id");
Check((movie with { Imdb = "../bad" }).Key == null, "bad id");
Check(movie.Address("Community", "", "../") == null, "invalid level");

var input = new {
    ids = new { imdb = movie.Imdb }, language = "en", selection = new { set = "official" },
    reference = new { runtime_ms = 1000000 },
    notes = new[] {
        new { start_ms = 999000, duration_ms = 5000, text = "End" },
        new { start_ms = 5123, duration_ms = 2000, text = "A\n\n<b>fact</b> {braces}" },
        new { start_ms = 6000, duration_ms = 5000, text = "Overlap" },
        new { start_ms = -1, duration_ms = 5000, text = "Bad" },
        new { start_ms = 1100000, duration_ms = 5000, text = "Late" }
    }
};
var tree = JsonSerializer.SerializeToElement(input);
var track = Track.Read(tree, movie, true)!;
Check(track.Count == 2 && !track.Fitted, "overlap and bad times");
var srt = Encoding.UTF8.GetString(track.Data);
Check(srt.StartsWith("1\n00:00:05,123 --> 00:00:07,123\nⓘ A ‹b›fact‹/b› (braces)\n\n2\n"), "safe text and sort");
Check(srt.Contains("00:16:40,000"), "runtime clamp");
Check(Track.Read(tree, ep, true) == null, "wrong id");
Check(Track.Read(tree, movie with {Season = 1, Number = 2}, true) == null, "wrong type");
Check(Track.Read(tree, movie with {RuntimeMs = 500000}, true) == null, "different cut");
Check(Track.Read(tree, movie, false) == null, "missing server key");
Check(Track.Read(JsonSerializer.SerializeToElement(new { key=movie.Key, fitted_to_file=true, input.language, input.notes }), movie, false)?.Fitted == true, "fitted");
Check(Track.Read(JsonSerializer.SerializeToElement(new { key="movies/tt2222222", input.language, input.notes }), movie, false) == null, "server mismatch");
Check(Track.Read(JsonSerializer.SerializeToElement(new { key=movie.Key, language="de", input.notes }), movie, false) == null, "wrong language");
Console.WriteLine($"PASS {count} track checks");
