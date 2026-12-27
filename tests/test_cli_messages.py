"""The command line says what is wrong with a file in one line, never a Python traceback."""
import json

import pytest

from factrack import cli
from factrack.validate import validate_file

NOTE = {"id": "n1", "start_ms": 60_000, "duration_ms": 5000, "text": "A fact about this scene.", "lang": "en"}
TRACK = {"format": "factrack/0.2", "title": {"name": "Film"}, "notes": [NOTE]}
SRT = "1\n00:00:01,000 --> 00:00:03,000\nHello there.\n\n"


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "track.json").write_text(json.dumps(TRACK), encoding="utf-8")
    (tmp_path / "subs.srt").write_text(SRT, encoding="utf-8")
    (tmp_path / "empty.srt").write_text("", encoding="utf-8")
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    (tmp_path / "list.json").write_text("[]", encoding="utf-8")
    (tmp_path / "other.json").write_text('{"tier": "gold"}', encoding="utf-8")
    (tmp_path / "binary.json").write_bytes(b"\xff\xfe\x00")
    (tmp_path / "deep.json").write_text("[" * 100_000, encoding="utf-8")
    (tmp_path / "folder").mkdir()
    return tmp_path


@pytest.mark.parametrize("args, says", [
    (["render", "nope.json", "out.srt"], "No such file or directory: nope.json"),
    (["render", "broken.json", "out.srt"], "Not valid JSON"),
    (["render", "list.json", "out.srt"], "isn't a Factrack track"),
    (["render", "other.json", "out.srt"], "isn't a Factrack track"),
    (["render", "binary.json", "out.srt"], "isn't text in UTF-8"),
    (["render", "deep.json", "out.srt"], "nested too deep"),
    (["render", "track.json", "folder"], "is a folder"),
    (["render", "track.json", "missing/out.srt"], "doesn't exist"),
    (["sync", "track.json", "out.srt", "--subs", "nope.srt"], "No such file or directory: nope.srt"),
    (["sync", "track.json", "out.srt", "--subs", "empty.srt"], "No subtitle cues found in empty.srt"),
    (["sync", "track.json", "out.srt", "--video", "nope.mkv"], "nope.mkv couldn't be read"),
    (["sync", "list.json", "out.srt", "--subs", "subs.srt"], "isn't a Factrack track"),
    (["generate", "--subs", "nope.srt"], "No such file or directory: nope.srt"),
])
def test_a_problem_with_a_file_is_one_line(files, capsys, args, says):
    assert cli.main(args) == 1
    err = capsys.readouterr().err
    assert says in err and err.startswith(f"factrack {args[0]}: ") and err.count("\n") == 1
    assert not (files / "out.srt").exists()  # and nothing empty or half-made is left behind


def test_the_files_still_work(files, capsys):
    assert cli.main(["render", "track.json", "out.srt"]) == 0
    assert "A fact about this scene." in (files / "out.srt").read_text(encoding="utf-8")
    assert cli.main(["sync", "track.json", "synced.srt", "--subs", "subs.srt"]) == 0
    assert "A fact about this scene." in (files / "synced.srt").read_text(encoding="utf-8")


@pytest.mark.parametrize("name, says", [("nope.json", "can't be read"), ("folder", "can't be read"),
                                        ("list.json", "must hold one JSON object"),
                                        ("binary.json", "not a text file in UTF-8"), ("broken.json", "not valid JSON")])
def test_validate_names_the_problem(files, capsys, name, says):
    assert any(says in problem for problem in validate_file(files / name))
    assert cli.main(["validate", name]) == 1
    assert says in capsys.readouterr().out


def test_wikipedia_or_the_ai_not_answering_is_one_line(files, capsys, monkeypatch):
    """Wikidata limits how often it's asked: that was a page of Python."""
    import httpx

    def busy(*a, **k):
        raise httpx.HTTPStatusError("429", request=httpx.Request("GET", "https://w"), response=httpx.Response(429))
    monkeypatch.setattr(cli, "fetch_wikipedia", busy)
    args = ["generate", "--subs", "subs.srt", "--imdb", "tt1", "--title", "T"]
    assert cli.main(args) == 1
    err = capsys.readouterr().err
    assert "Wikipedia couldn't be read just now" in err and err.count("\n") == 1

    (files / "article.txt").write_text("An article about the film.")
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "FACTRACK_API_KEY", "FACTRACK_PROVIDER", "FACTRACK_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cli, "generate_notes", lambda *a, **k: (_ for _ in ()).throw(
        TypeError("Could not resolve authentication method. Expected one of api_key or auth_token to be set.")))
    assert cli.main([*args, "--source", "article.txt"]) == 1  # another text was given: it goes on without Wikipedia
    err = capsys.readouterr().err
    assert "Set ANTHROPIC_API_KEY first" in err and err.count("\n") == 1


FOUND = {"cue": 1, "quote": "Hello there.", "text": "The greeting was made up on the day.", "source": "S1",
         "evidence": "The greeting in this scene was improvised on the day of the shoot."}


@pytest.fixture
def make(files, monkeypatch, capsys):
    """factrack generate, with an AI that answers `notes`."""
    (files / "text.txt").write_text(FOUND["evidence"], encoding="utf-8")
    asked = []

    def run(notes, *args):
        class Model:
            model = "test"

            def complete(self, system, user):
                asked.append(user)
                return json.dumps({"notes": notes})
        monkeypatch.setattr(cli.llm_mod, "from_env", lambda *a: Model())
        code = cli.main(["generate", "--no-wikipedia", "--source", "text.txt", "--title", "Film", "--no-verify", *args])
        return code, capsys.readouterr(), len(asked)
    return run


def test_generate_writes_the_facts_beside_the_subtitles(files, make):
    (files / "Film.en.srt").write_text(SRT, encoding="utf-8")
    for _ in range(2):  # its own file from an earlier time is replaced
        code, said, _ = make([FOUND], "--subs", "Film.en.srt")
        assert code == 0 and "Accepted 1 note, rejected 0." in said.out
    assert "ⓘ The greeting was made up on the day." in (files / "Film.zxx.srt").read_text(encoding="utf-8")
    assert (files / "Film.en.srt").read_text(encoding="utf-8") == SRT


@pytest.mark.parametrize("args, says", [
    (["generate", "--subs", "Film.en.srt", "--lang", "en"], "write over Film.en.srt"),   # the file it reads
    (["generate", "--subs", "Film.en.srt", "--lang", "fr"], "isn't one of Factrack's"),  # someone's French subtitles
    (["sync", "track.json", "Film.en.srt", "--subs", "Film.en.srt"], "write over Film.en.srt"),
])
def test_the_command_line_never_replaces_the_films_own_subtitles(files, make, capsys, args, says):
    """`factrack generate --lang en` put the facts in place of the English subtitles it had just read."""
    for lang in ("en", "fr"):
        (files / f"Film.{lang}.srt").write_text(SRT, encoding="utf-8")
    if args[0] == "generate":
        code, said, asked = make([FOUND], *args[1:])
        assert asked == 0  # said before the AI is paid for
    else:
        code, said = cli.main(args), capsys.readouterr()
    assert code == 1 and says in said.err and said.err.count("\n") == 1
    assert all((files / f"Film.{lang}.srt").read_text(encoding="utf-8") == SRT for lang in ("en", "fr"))


def test_nothing_accepted_writes_no_empty_track(files, make):
    """An empty subtitle file is a track in the player that never shows anything."""
    (files / "Film.en.srt").write_text(SRT, encoding="utf-8")
    code, said, _ = make([dict(FOUND, evidence="Words that are in no source at all, whatever it is.")], "--subs", "Film.en.srt")
    assert code == 1 and "no track was written" in said.out and "REJECTED" in (files / "film.report.txt").read_text(encoding="utf-8")
    assert not (files / "Film.zxx.srt").exists() and not (files / "film.factrack.json").exists()
