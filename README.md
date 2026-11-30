# factrack-server

Generates [Factrack](https://github.com/cmgfender/factrack) trivia tracks for your movies and shows: short, sourced
notes that pop up at the right moment, like AMC's Story Notes. Output is a `.factrack.json` track plus a subtitle
file that any player (Plex, Plezy, Infuse...) can show.

This is the proof of concept: a command-line tool. The Unraid app comes later.

## How it works

1. Reads the movie's own subtitle file. That's the timeline notes get pinned to.
2. Gathers sources: the Wikipedia article (found exactly via the IMDb ID) plus any text files you add.
3. Asks an AI for notes. Every note must quote a subtitle line and copy its evidence word for word from a source.
4. Code throws out any note whose quote isn't in the subtitles or whose evidence isn't in the source.
5. A second AI pass fact-checks each note against its evidence and drops anything unsupported.
6. Writes the track, a trivia `.srt` next to your video, and a report of what was kept and dropped and why.

## Try it

```bash
pip install git+https://github.com/cmgfender/factrack-server
export ANTHROPIC_API_KEY=...   # or see "Other AI providers"

factrack generate \
  --subs "/mnt/user/media/Movies/The Shawshank Redemption (1994)/The Shawshank Redemption (1994).en.srt" \
  --imdb tt0111161 --title "The Shawshank Redemption"
```

This writes `The Shawshank Redemption (1994).zxx.srt` next to the video. In Plex, refresh the movie's metadata, then
pick the extra subtitle track (it shows under the `zxx` code, "No linguistic content" or similar depending on the app).
Read `tt0111161.report.txt` to see every note, its evidence, and what was rejected.

Use `--out ./out` to write somewhere else while testing.

### Extra sources (e.g. IMDb trivia)

Save any page's text to a `.txt` file and pass it with `--source`. An optional first line `URL: https://...` records
where it came from. For IMDb, open the title's trivia page in your browser, copy the text into `imdb-trivia.txt`,
and run with `--source imdb-trivia.txt`. (factrack doesn't scrape IMDb itself; their terms don't allow it.)
Notes are always rewritten in the AI's own words, never copied.

## Other AI providers

| Provider | Settings |
| --- | --- |
| Claude (default) | `ANTHROPIC_API_KEY`; optional `FACTRACK_MODEL` (default `claude-opus-5-5`), `FACTRACK_EFFORT` |
| Any OpenAI-compatible API (OpenAI, OpenRouter, LM Studio, vLLM) | `FACTRACK_PROVIDER=openai`, `FACTRACK_BASE_URL`, `FACTRACK_MODEL`, `FACTRACK_API_KEY` |
| Ollama | `FACTRACK_PROVIDER=ollama`, `FACTRACK_MODEL=llama3.1:70b`, optional `FACTRACK_BASE_URL=http://unraid:11434/v1` |

Local models invent more facts and are worse at copying evidence exactly, so expect more rejected notes.

## Options

`factrack generate --help` lists everything. Useful ones: `--max-notes 20`, `--min-gap 60` (seconds between notes),
`--no-verify` (skip the fact-check pass), `--lang zxx` (subtitle language code), `--source FILE` (repeatable).

## Development

```bash
pip install -e '.[dev]' && pytest
```

Tests run offline with a fake model.
