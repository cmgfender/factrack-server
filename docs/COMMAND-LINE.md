# Work with tracks from the command line

[Factrack Server](../README.md) / Command line · [API](API.md) · [Web interface](FIRST-RUN.md)

Use the CLI to inspect a track, turn it into a subtitle file, or time it to another copy. For an always-on library, use the [container installation](INSTALL.md). You can run the first example without a movie, a server or a provider key.

## Install in a virtual environment

Use Git and Python 3.10 or newer. These steps use a POSIX shell and a fresh directory. Install FFmpeg as well if you plan to extract embedded subtitles with `--video`.

```bash
git clone --depth 1 --branch v0.7.0 https://github.com/cmgfender/factrack-server.git
cd factrack-server
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e . -c constraints.txt
factrack --help
```

## Render a sample without a key

From the repository root, copy the sample bundle out of a test case and render it to a new output directory.

```bash
mkdir -p out
python - <<'PY'
import json
from pathlib import Path

case = Path("tests/vectors/shared/compile/01-levels-and-languages.json")
bundle = json.loads(case.read_text(encoding="utf-8"))["bundle"]
Path("out/Example.json").write_text(json.dumps(bundle), encoding="utf-8")
PY
factrack render out/Example.json out/Example.zxx.srt --level medium --lang en
head -n 4 out/Example.zxx.srt
```

The first example fact starts at `00:01:00,000` and ends at `00:01:08,000`. The test bundle is fictional. Use a real bundle from **More → Download all facts** on a title for actual playback.

## Fit a track to another copy

Use the real title’s bundle as `Movie.json` and that copy’s full dialogue as `Movie.en.srt`. Choose a fresh output filename. Keep the original dialogue and generated trivia separate.

```bash
factrack sync Movie.json out/Movie.zxx.srt --subs Movie.en.srt
```

Read the **Matched** count. A file can be written even when zero dialogue lines matched. Check the movie, cut and subtitle language before using that output. Test several scenes, including one late in the movie. To read subtitles from a video, replace `--subs Movie.en.srt` with `--video Movie.mkv`.

## Generate a draft from dialogue

This step is optional and can incur provider charges. CLI generation runs independently of the web server’s budget controls. Configure a [provider](#providers) in this shell first. Use your own full subtitle file for the stated movie. Replace the path, ID and title together for another film.

```bash
factrack generate \
  --subs "The Shawshank Redemption (1994).en.srt" \
  --imdb tt0111161 --title "The Shawshank Redemption" \
  --out ./out --max-notes 10
```

Inspect `out/tt0111161.report.txt` for accepted and rejected facts. When facts pass, the same directory contains `tt0111161.factrack.json` and `The Shawshank Redemption (1994).zxx.srt`. If none pass, inspect the report before trying again. No empty track is created.

```bash
factrack validate out/tt0111161.factrack.json
```

Review what each source actually says and check the times before copying the subtitle beside the movie. Avoid overwriting your own files.

### Extra sources

Save an article or interview you are allowed to use as plain text. Its optional first line can be `URL: https://example.org/interview`. Supply one `--source FILE` per source. `--no-wikipedia` uses your supplied material only. The community does not accept IMDb or other trivia sites as proof.

## Providers

Set credentials privately in the environment. Never put real keys in a tutorial, shared shell history, screenshot or issue. The web interface has its own [provider settings](LIBRARY.md#try-optional-generation).

| Provider | Configuration for `factrack generate` |
| --- | --- |
| Claude | `FACTRACK_PROVIDER=anthropic` is the CLI default. Set `ANTHROPIC_API_KEY`. Optional `FACTRACK_MODEL` and `FACTRACK_EFFORT`. |
| Gemini | `FACTRACK_PROVIDER=gemini` and `GEMINI_API_KEY`. Optional `FACTRACK_MODEL`. |
| OpenAI-compatible | `FACTRACK_PROVIDER=openai`. Use `FACTRACK_API_KEY` or `OPENAI_API_KEY`. For a custom endpoint set `FACTRACK_BASE_URL` and `FACTRACK_MODEL`. |
| Ollama | `FACTRACK_PROVIDER=ollama` and `FACTRACK_MODEL` set to an installed model. The default endpoint is `http://localhost:11434/v1`. Set `FACTRACK_BASE_URL` if it runs elsewhere. |

An existing `FACTRACK_API_KEY` can override a provider-specific key. Use a clean shell when changing providers. The server can substitute known retired models. Check the log and update your saved model if you see a replacement warning.

## Options

- `factrack generate --help` lists provider, model, source and output options. `--max-notes 20` sets a target maximum and `--min-gap 60` requests at least 60 seconds between facts. `--no-verify` skips the second verification pass.
- **Language matters.** For `generate`, `--lang zxx` sets the subtitle filename code. For `render` and `sync`, `--lang en` selects English notes from a bundle.
- `render` and `sync` take a bundle, title directory or playable track. Use `--set official` or `--set all` and `--level light`, `medium` or `heavy` when selecting from a bundle.
- `factrack serve --config ./data --port 8642` starts the web interface. Use separate test storage when a production instance already exists.
