"""The watching page links to the guide for the connected server, even behind a proxy."""

from pathlib import Path
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader

from factrack.config import Settings


def test_watch_guide_matches_source():
    root = Path(__file__).resolve().parents[1]
    env = Environment(loader=FileSystemLoader(root / "factrack/web/templates"), autoescape=True)
    watch = env.get_template("watch.html")
    docs = "https://github.com/cmgfender/factrack-server/blob/main/docs/"
    for source in ("plex", "jellyfin", "emby", "files", ""):
        page = watch.render(request=SimpleNamespace(state=SimpleNamespace(nonce="n")), base="/prefix", media_kind=source, settings=Settings(setup_complete=True).public())
        assert 'href="/prefix/#ready"' in page
        if source in ("files", ""):
            assert docs not in page
        else:
            guide = source.upper() + ".md"
            assert page.count(docs) == 1 and f'href="{docs}{guide}"' in page
            assert (root / "docs" / guide).is_file()
