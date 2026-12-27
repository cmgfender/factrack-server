"""Answers from AI models that aren't quite what was asked for, and AI that isn't there."""
import json
import random
import time

import httpx
import pytest

from factrack import llm
from factrack.generate import contains_fuzzy, generate_notes
from factrack.service import NONE_PROVED, showing
from factrack.sources import Source
from factrack.srt import Cue

SAID = "The film was shot at a real lighthouse on the Maine coast in 1993."
CUES = [Cue(1, 60_000, 62_000, "Welcome to the lighthouse, keeper.")]
NOTE = {"cue": 1, "quote": "Welcome to the lighthouse", "text": "That lighthouse is real, and stands in Maine.",
        "source": "S1", "evidence": SAID}
GOOD, NOTES = json.dumps({"notes": [NOTE]}), json.dumps([NOTE], indent=1)
YES = [{"id": "n01", "supported": True, "reason": "ok"}]


class Says:
    model = "local"

    def __init__(self, *replies):
        self.replies = list(replies)

    def complete(self, system, user):
        return self.replies.pop(0)


def write(*replies):
    source = [Source("S1", "Wikipedia", "https://en.wikipedia.org/wiki/X", SAID + " The map was painted by hand.")]
    return generate_notes(Says(*replies), "Film", CUES, source, log=lambda *_: None)


@pytest.mark.parametrize("reply", [
    '<think>\nThey want {"notes": [...]}, so {let me} see.\n</think>\n\n' + GOOD,
    'So I should {begin}.</think>' + GOOD,
    f"Here you go:\n```json\n{NOTES}\n```\nLet me know {{if}} you want more.",
    GOOD + "\nThat's {all} of them.",
    GOOD.replace("}]", "},]"),
    GOOD.replace("is real, and", "is real,\nand"),
], ids=["reasoning first", "reasoning without its opening tag", "bare list", "words after", "comma too many", "line break"])
def test_an_answer_in_a_slightly_different_shape_is_read(reply):
    """Local models (DeepSeek, Qwen) print their reasoning first: the whole answer was turned down as unreadable."""
    kept, dropped = write(reply, "<think>{each}</think>" + json.dumps(YES))
    assert [n.text for n in kept] == [NOTE["text"]] and dropped == []


def test_half_an_emoji_in_one_note_does_not_lose_the_others():
    kept, _ = write(json.dumps({"notes": [dict(NOTE, text="Real \ud83d and\x00 in\nMaine.")]}), json.dumps({"results": YES}))
    assert kept[0].text == "Real and in Maine."
    kept[0].text.encode("utf-8")


def test_a_long_made_up_passage_is_checked_quickly():
    """Every character was compared with every other: a passage of 8,000 took 5 seconds, longer on a small machine."""
    rng = random.Random(1)
    words = ["".join(rng.choice("abcdefghij") for _ in range(6)) for _ in range(400)]
    source, made_up = (" ".join(rng.choice(words) for _ in range(n)) for n in (10_000, 1_200))
    began = time.process_time()
    assert not contains_fuzzy(source, made_up, 0.95)
    assert time.process_time() - began < 0.5


def test_a_nearly_exact_passage_still_counts():
    passage = "the map prop was painted by the director's sister in one long night"
    text = f"Before that, {passage} before the shoot."
    assert contains_fuzzy(text, "X" + passage, 0.95) and contains_fuzzy(text, passage[:-1] + "x", 0.95)
    assert not contains_fuzzy(text, passage[:30] + "xx" + passage[30:], 0.95)
    assert contains_fuzzy("abcdef", "abczzz", 0.5) and not contains_fuzzy("abcdef", "abzzzz", 0.5)


@pytest.mark.parametrize("error, start", [
    (httpx.ReadTimeout("timed out"), "The AI took too long to answer"),
    (httpx.ConnectTimeout("timed out"), "Couldn't reach the AI"),
    (httpx.ConnectError("[Errno 111] Connection refused"), "Couldn't reach the AI"),
    (httpx.RemoteProtocolError("peer closed connection"), "Couldn't reach the AI"),
    (RuntimeError("The model declined this request."), "The model declined"),
])
def test_an_ai_that_is_not_there_is_said_in_words(error, start):
    said = llm.explain(error)
    assert said.startswith(start) and type(error).__name__ not in said


def test_a_switched_off_ai_computer_is_noticed_soon(monkeypatch):
    asked = {}
    monkeypatch.setattr(httpx, "post", lambda *a, **k: asked.update(k) or httpx.Response(
        200, json={"choices": [{"message": {"content": "OK"}}]}))
    assert llm.OpenAICompatibleLLM(model="m", base_url="http://10.0.0.9:11434/v1").complete("s", "u") == "OK"
    assert asked["timeout"].connect <= 15 and asked["timeout"].read == 600


def test_a_title_the_ai_found_nothing_for_says_so():
    assert showing(0, 0, "medium", "generated", 0) == NONE_PROVED
    assert showing(0, 4, "medium", "generated", 0).startswith("Showing 0 of 4")


@pytest.mark.parametrize("status, starts", [(400, "The provider turned the request down (error 400)"),
                                            (422, "The provider turned the request down (error 422)"),
                                            (408, "The AI took too long to answer")])
def test_a_refused_request_is_said_in_words(status, starts):
    """The page said "ProviderError: Bad Request"."""
    said = llm.explain(llm.ProviderError(status, "", "context length exceeded"))
    assert said.startswith(starts) and "context length exceeded" in said and "ProviderError" not in said
