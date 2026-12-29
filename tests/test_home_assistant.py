"""The Home Assistant integration's own arithmetic (integrations/home-assistant). Home Assistant itself isn't needed."""

import importlib.util
import json
from pathlib import Path

HERE = Path(__file__).parent.parent / "integrations/home-assistant/custom_components/factrack"
spec = importlib.util.spec_from_file_location("ha_facts", HERE / "facts.py")
facts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(facts)

NOTES = [{"id": "a", "start_ms": 10_000, "duration_ms": 8_000, "text": "A"}, {"id": "b", "start_ms": 60_000, "duration_ms": 5_000, "text": "B"},
         {"id": "odd", "start_ms": "soon", "duration_ms": 5}, {"id": "none", "start_ms": 5, "duration_ms": 0}]


def test_the_fact_on_screen_is_the_one_the_spec_says():
    at = lambda ms: (facts.on_screen(NOTES, ms) or {}).get("id")  # noqa: E731
    assert [at(9_999), at(10_000), at(17_999), at(18_000), at(60_000), at(65_000)] == [None, "a", "a", None, "b", None]
    assert facts.next_change_ms(NOTES, 0) == 10_000 and facts.next_change_ms(NOTES, 12_000) == 6_000
    assert facts.next_change_ms(NOTES, 65_000) is None and facts.coming(NOTES, 20_000)["id"] == "b" and facts.coming(NOTES, 70_000) is None


def test_the_position_moves_on_only_while_it_plays():
    assert facts.position({"state": "playing", "position_ms": 1000, "rate": 2.0}, 1.5) == 4000
    assert facts.position({"state": "playing", "position_ms": 1000, "rate": None}, 1.5) == 2500
    assert facts.position({"state": "paused", "position_ms": 1000, "rate": 1.0}, 99) == 1000


def test_which_of_several_players_is_shown():
    sessions = [{"id": "1", "state": "paused", "age_ms": 0}, {"id": "2", "state": "playing", "age_ms": 900},
                {"id": "3", "state": "playing", "age_ms": 100}, {"id": "4", "state": "stopped"}, "junk"]
    assert facts.pick(sessions)["id"] == "3" and facts.pick([]) is None and facts.pick(sessions[:1])["id"] == "1"


def test_every_entity_and_message_has_its_words():
    words = json.loads((HERE / "translations/en.json").read_text())
    code = "".join(p.read_text() for p in HERE.glob("*.py"))
    for key in words["entity"]["sensor"]:
        assert f'"{key}"' in code, key
    for key in (*words["config"]["error"], *words["config"]["abort"]):
        assert key in code or key in ("already_configured", "reauth_successful"), key
    assert json.loads((HERE / "manifest.json").read_text())["domain"] == "factrack"
