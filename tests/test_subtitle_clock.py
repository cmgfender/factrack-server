"""Different subtitle languages, independent credit rolls and real frame rate conversions."""
import copy

import pytest

from factrack import client

MARKS = [112900, 210213, 456010, 728003, 818980, 1255484, 1600074, 2094014, 3345813, 5537892, 7643901, 8391020]


def sample(speed=1., offset=-354):
    notes, cues = [], []
    for i, ref in enumerate(MARKS):
        notes.append({"id": str(i), "text": "A fact", "start_ms": ref, "duration_ms": 7100,
                      "anchor": {"cue_start_ms": ref, "text": "A reference in English"}})
        at = int(ref * speed) + offset
        cues.append({"start_ms": at, "end_ms": at + 2100, "text": "ترجمة الفيلم"})
    cues.append({"start_ms": 9115158, "end_ms": 9116158, "text": "Credits"})
    return {"reference": {"runtime_ms": 8665810}, "notes": notes}, cues


@pytest.mark.parametrize("speed", client.SPEEDS)
def test_translated_cues_survive_merge_then_fit(speed):
    track, cues = sample(speed)
    saved = copy.deepcopy(track)
    own = {"reference": {"runtime_ms": cues[-1]["end_ms"]}, "notes": []}
    fitted, stats = client.sync(track, cues)
    assert stats["anchored"] == 0 and stats["timing_matches"] == len(MARKS)
    assert stats["speed"] == round(speed, 4)
    merged = client.merge_bundles(own, track, cues)
    second, stats = client.sync(merged, cues)
    for output in [fitted, merged, second]:
        assert [n["start_ms"] for n in output["notes"]] == [c["start_ms"] for c in cues[:-1]]
        assert output["notes"][5]["duration_ms"] == int(7100 * speed)
    assert stats["speed"] == 1 and track == saved


@pytest.mark.parametrize("ratio", [25025/24000, 24000/25025])
def test_last_subtitle_does_not_prove_a_speed_change(ratio):
    track, cues = sample()
    cues[-1]["end_ms"] = int(track["reference"]["runtime_ms"] * ratio)
    for sparse in [[], cues[:2] + cues[-1:], [cues[0]] * 30 + cues[-1:]]:
        fitted, stats = client.sync(track, sparse)
        assert not stats.get("timing_matches") and stats["speed"] == 1
        assert [n["start_ms"] for n in fitted["notes"]] == MARKS


def test_ambiguous_clocks_or_a_single_scene_cannot_retime_the_movie():
    track, cues = sample(1)
    ambiguous = cues[:-1] + sample(25025/24000)[1]
    for group in [ambiguous, cues]:
        if group is cues:
            track["notes"][0]["anchor"]["near"] = [n["anchor"] for n in track["notes"][1:]]
            track["notes"] = track["notes"][:1]
        _, stats = client.sync(track, group)
        assert not stats.get("timing_matches") and stats["speed"] == 1


def test_distant_outlier_cannot_move_a_note_to_another_scene():
    track, cues = sample()
    cues[3]["start_ms"] += 1700
    track["notes"][5]["start_ms"] += 200   # the note intentionally follows its line
    fitted, stats = client.sync(track, cues)
    assert stats["timing_matches"] == len(MARKS) - 1
    assert fitted["notes"][3]["start_ms"] == MARKS[3] - 354
    assert fitted["notes"][5]["start_ms"] == 1255330


@pytest.mark.parametrize("number", [1, 2, 3, 4])
@pytest.mark.parametrize("complete", [True, False])
def test_isolated_names_in_a_translation_do_not_hide_the_other_scenes(number, complete):
    track, cues = sample()
    for i, n in enumerate(track["notes"]):
        n["anchor"]["near"] = [{"cue_start_ms": n["start_ms"], "text": "An English sentence"}]
        if i < number:
            # These names turn up once each, in unrelated scenes.
            n["anchor"]["text"] = cues[i + 1]["text"] = "Name" + str(i)
    fitted, stats = client.sync(track, cues if complete else cues[:4])
    assert not stats["hidden"] and not stats["anchored"]
    expected = -354 if complete else 0
    assert [n["start_ms"] for n in fitted["notes"]] == [ref + expected for ref in MARKS]


def test_partial_stream_changed_ending_and_duplicate_feeds():
    track, cues = sample(25025 / 24000)
    session = client.Session(track)
    for part in (cues[:9], cues[:9], cues[9:]):
        session.add_cues(part)
        if len(session.cues) == 9:
            assert session.stats["speed"] == 1
        else:
            assert session.stats["speed"] == 1.0427
    assert len(session.cues) == len(cues)
    assert [n["start_ms"] for n in session.track["notes"]] == [c["start_ms"] for c in cues[:-1]]
    for c in cues[9:]:
        c["start_ms"] += 42000
        c["end_ms"] += 42000
    assert client.sync(track, cues)[1]["speed"] == 1


def test_noisy_timestamps_cannot_create_accidental_support():
    track, cues = sample()
    for n in track["notes"]:
        n["anchor"]["near"] = [{"text": "not a timestamp", "cue_start_ms": t}
                               for t in [None, False, -1, 10**500, [], "900"]]
    fitted, stats = client.sync(track, list(reversed(cues)) + cues + [None, {}, ""])
    assert stats["timing_matches"] == len(MARKS)
    assert fitted["notes"][5]["start_ms"] == 1255130


def test_credits_lengths_never_change_the_clock():
    track, cues = sample()
    for length in [1, 300, 7200, 181000, 450348, 1200000]:
        cues[-1]["end_ms"] = track["reference"]["runtime_ms"] + length
        cues[-1]["start_ms"] = cues[-1]["end_ms"] - 1000
        assert client.sync(track, cues)[0]["notes"][5]["start_ms"] == 1255130


def test_a_real_dialogue_match_still_handles_an_added_scene():
    track, cues = sample()
    for i, (n, c) in enumerate(zip(track["notes"], cues)):
        n["anchor"]["text"] = c["text"] = f"Distinct phrase number {i}"
        if i >= 10:
            c["start_ms"] += 50000
            c["end_ms"] += 50000
    fitted, stats = client.sync(track, cues)
    assert stats["anchored"] == len(MARKS) and not stats.get("timing_matches")
    assert [n["start_ms"] for n in fitted["notes"]] == [c["start_ms"] for c in cues[:-1]]


@pytest.mark.parametrize("speed", client.SPEEDS)
@pytest.mark.parametrize("shift", [-800, 999])
@pytest.mark.parametrize("missing", [False, True])
def test_close_translated_cues_use_the_confirmed_lead_in(speed, shift, missing):
    track, cues = sample(speed, shift)
    # Two overlapping lines are only 140 ms apart. The second line may be missing.
    second = track["notes"][5]["start_ms"] + 140
    track["notes"][6]["start_ms"] = track["notes"][6]["anchor"]["cue_start_ms"] = second
    cues[6]["start_ms"] = int(second * speed) + shift
    cues[6]["end_ms"] = cues[6]["start_ms"] + 2100
    expected = [c["start_ms"] for c in cues[:-1]]
    if missing:
        del cues[6]
    fitted, stats = client.sync(track, cues)
    assert [n["start_ms"] for n in fitted["notes"]] == expected
    assert stats["timing_matches"] == len(MARKS) - missing


@pytest.mark.parametrize("speed", client.SPEEDS[1:])
@pytest.mark.parametrize("near_only", [False, True])
def test_speed_conversion_preserves_an_intentional_delay_through_a_second_fit(speed, near_only):
    track, _ = sample()
    cues = []
    for i, n in enumerate(track["notes"]):
        base = n["start_ms"]
        n["start_ms"] += 6800
        spoken = f"Actor{i} enters room{i} carrying prop{i}"
        n["anchor"]["text"] = spoken
        if near_only:
            spoken = f"Voice{i} asks person{i} about place{i}"
            n["anchor"]["near"] = [{"text": spoken, "cue_start_ms": base + 2300}]
            base += 2300
        at = int(base * speed) - 354
        cues.append(dict(text=spoken, start_ms=at, end_ms=at + 2100))
    before = copy.deepcopy(track)
    own = {"reference": {"runtime_ms": cues[-1]["end_ms"]}, "notes": []}
    fitted, stats = client.sync(track, cues)
    merged = client.merge_bundles(own, track, cues)
    final, second = client.sync(merged, cues)
    assert stats["anchored"] == len(MARKS) and second["speed"] == 1
    for output in (fitted, merged, final):
        assert [n["start_ms"] for n in output["notes"]] == [int((x + 6800) * speed) - 354 for x in MARKS]
        assert all(n["duration_ms"] == int(7100 * speed) for n in output["notes"])
    assert track == before


def test_invalid_segments_do_not_start_a_session_or_restore_a_cut_scene():
    track, cues = sample()
    session = client.Session(track)
    invalid = [None, {}, *[dict(c, end_ms=c["start_ms"]) for c in cues]]
    session.add_cues(invalid)
    assert not session.cues and not session.fitted and session.track == track
    own = {"reference": {"runtime_ms": 125000}, "notes": []}
    assert not client.merge_bundles(own, track, invalid)["notes"]
    session.add_cues(cues)
    assert session.fitted and session.stats["timing_matches"] == len(MARKS)


def test_three_consistent_short_lines_still_mark_a_real_cut():
    track, cues = sample()
    for i, n in enumerate(track["notes"]):
        n["anchor"]["near"] = [{"cue_start_ms": n["start_ms"], "text": "An English sentence"}]
        if i < 3:
            n["anchor"]["text"] = cues[i]["text"] = "Name" + str(i)
    fitted, stats = client.sync(track, cues[:3])
    assert stats["anchored"] == 3
    assert [n["start_ms"] for n in fitted["notes"]] == [ref - 354 for ref in MARKS[:3]]


@pytest.mark.parametrize("speed", client.SPEEDS)
def test_translated_dialogue_with_both_names_and_intact_lines(speed):
    track, cues = sample(speed, 940)
    for i, n in enumerate(track["notes"]):
        line = n["anchor"]
        line["near"] = [{"cue_start_ms": n["start_ms"], "text": "A missing sentence"}]
        n["start_ms"] += 6800
        if i < 3:
            line["text"] = cues[i + 1]["text"] = f"Name{i}"
        if i >= 9:
            line["text"] = cues[i]["text"] = f"Actor{i} enters room{i} carrying prop{i}"
    saved = copy.deepcopy(track)
    fitted, stats = client.sync(track, cues)
    assert stats["timing_matches"] == len(MARKS)
    own = {"reference": {"runtime_ms": cues[-1]["end_ms"]}, "notes": []}
    merged = client.merge_bundles(own, track, cues)
    second, _ = client.sync(merged, cues)
    for output in [fitted, merged, second]:
        assert [n["start_ms"] for n in output["notes"]] == [int((ref + 6800) * speed) + 940 for ref in MARKS]
    assert track == saved
    track["notes"][1]["anchor"]["cue_start_ms"] = []
    assert not client.sync(track, cues)[1].get("timing_matches")


@pytest.mark.parametrize("speed", client.SPEEDS)
@pytest.mark.parametrize("shift", [-940, 940])
def test_translated_lines_with_a_neighbour_closer_to_the_original_time(speed, shift):
    track, cues = sample(speed, shift)
    for n in track["notes"]:
        n["start_ms"] += 6800
    for i in range(7):
        # Brief dialogue beside the correct line, before it on late tracks and after it on early ones.
        cues[i]["end_ms"] = cues[i]["start_ms"] + 700
        delta = (60 + i * 74) * (-1 if shift > 0 else 1)
        at = int(MARKS[i] * speed) + delta
        cues.append({"start_ms": at, "end_ms": at + 700, "text": "Más diálogo"})
    saved = copy.deepcopy(track)
    direct, stats = client.sync(track, cues)
    assert stats["timing_matches"] == len(MARKS)
    own = {"reference": {"runtime_ms": 9116158}, "notes": []}
    merged = client.merge_bundles(own, track, cues[::-1])
    second, _ = client.sync(merged, cues)
    stream = client.Session(track).add_cues(cues[:9]).add_cues(cues[6:]).add_cues(cues[::-1])
    assert stream.stats == stats and stream.track == direct
    for output in (direct, merged, second):
        assert [n["start_ms"] for n in output["notes"]] == [int((ref + 6800) * speed) + shift for ref in MARKS]
        assert all(n["duration_ms"] == int(7100 * speed) for n in output["notes"])
    assert track == saved


@pytest.mark.parametrize("speed", client.SPEEDS)
def test_two_equally_supported_lead_ins_cannot_prove_a_clock(speed):
    track, cues = sample(speed, 940)
    other = sample(speed, -230)[1]
    fitted, stats = client.sync(track, cues + other + other[::-1])
    assert not stats.get("timing_matches")
    assert [n["start_ms"] for n in fitted["notes"]] == MARKS


@pytest.mark.parametrize("changed_start", [False, True])
def test_one_coincidental_line_cannot_prove_a_changed_start_or_end(changed_start):
    speed = client.SPEEDS[1]
    track, cues = sample(speed)
    # A 26 second edit affects the outer quarter of the film. A different line
    # happens to fall at the original time of the very first or last anchor.
    changed = range(3) if changed_start else range(9, 12)
    for i, note in enumerate(track["notes"]):
        ref = (i + 1) * 90_000
        note["start_ms"] = note["anchor"]["cue_start_ms"] = ref
        at = int(ref * speed) - 354
        cues[i].update(start_ms=at, end_ms=at + 1800)
        if i == (0 if changed_start else 11):
            cues.append(dict(cues[i], text="Una frase diferente"))
        if i in changed:
            cues[i].update(start_ms=at + 26000, end_ms=at + 27800)
    fitted, stats = client.sync(track, cues)
    assert not stats.get("timing_matches")
    assert fitted["notes"][-1]["start_ms"] == track["notes"][-1]["start_ms"]


def test_extremely_dense_starts_do_not_prove_a_speed_change():
    track, cues = sample(client.SPEEDS[1], 0)
    dense = [dict(c, start_ms=c["start_ms"] + d) for c in cues[:-1] for d in range(-100, 101, 20)]
    fitted, stats = client.sync(track, dense)
    assert not stats.get("timing_matches")
    assert [n["start_ms"] for n in fitted["notes"]] == MARKS
