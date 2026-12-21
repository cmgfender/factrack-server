"""A long line split over several captions can look like repeated dialogue."""
import copy
import unittest

from factrack import client


class SplitDialogue(unittest.TestCase):
    def setUp(self):
        self.note = {"id": "rig", "text": "A fact", "start_ms": 3_281_172, "duration_ms": 10_800,
                     "anchor": {"cue_start_ms": 3_281_172, "text": "That was exciting",
                                "near": [{"cue_start_ms": 3_295_960,
                                          "text": "Look over there! The ferry arrived, the ferry arrived!"}]}}
        self.track = {"notes": [self.note], "reference": {"runtime_ms": 8_160_000}}
        self.cues = [
            {"start_ms": 3_484_695, "end_ms": 3_485_779, "text": "Look over there."},
            {"start_ms": 3_485_946, "end_ms": 3_487_072, "text": "The ferry arrived."},
            {"start_ms": 3_487_239, "end_ms": 3_488_740, "text": "The ferry arrived."},
        ]

    def test_one_complete_line_over_three_captions_survives_two_fits(self):
        original = copy.deepcopy(self.track)
        own = {"reference": {"runtime_ms": 7_805_886}, "notes": []}
        merged = client.merge_bundles(own, self.track, self.cues)
        for track in (self.track, merged):
            fitted, stats = client.sync(track, self.cues)
            self.assertEqual(stats["anchored"], 1)
            self.assertEqual(fitted["notes"][0]["start_ms"], 3_469_907)
        self.assertEqual(self.track, original)

    def test_one_line_over_two_captions_with_an_index(self):
        cues = [self.cues[0], dict(self.cues[1], text="THE FERRY ARRIVED! The ferry arrived.")]
        cues += [dict(self.cues[0], start_ms=i * 2000, end_ms=i * 2000 + 1200,
                      text="Nobody saw the boat") for i in range(100)]
        fitted, stats = client.sync(self.track, cues)
        self.assertEqual(stats["anchored"], 1)
        self.assertEqual(fitted["notes"][0]["start_ms"], 3_469_907)

    def test_other_scenes_gaps_duplicates_and_reordered_words_stay_ambiguous(self):
        first, middle, last = self.cues
        repeat = [dict(c, start_ms=c["start_ms"] + 60_000, end_ms=c["end_ms"] + 60_000) for c in self.cues]
        for cues in (self.cues + repeat, self.cues + repeat[:1], self.cues[1:],
                     [first, middle, repeat[-1]], [first, first, middle, last],
                     [dict(first, text="There, look over!"), middle, last],
                     [first, dict(middle, text="Someone else"), last]):
            with self.subTest(cues=cues):
                fitted, stats = client.sync(self.track, cues)
                self.assertEqual(stats["anchored"], 0)
                self.assertEqual(fitted["notes"][0]["start_ms"], self.note["start_ms"])

    def test_one_fragment_cannot_move_a_lone_fact(self):
        first, middle, _ = self.cues
        repeated = dict(middle, text="The ferry arrived! The ferry arrived!")
        for cues in ([repeated], [dict(first, text="There, look over"), repeated],
                     [dict(first, text="Nobody said that"), repeated]):
            with self.subTest(cues=cues):
                fitted, stats = client.sync(self.track, cues)
                self.assertEqual(stats["anchored"], 0)
                self.assertEqual(fitted["notes"][0]["start_ms"], self.note["start_ms"])

    def test_an_exact_two_word_lead_in_is_not_lost_to_the_longer_fragment(self):
        self.note["anchor"]["near"][0]["text"] = "Hold on, the ferry is leaving"
        cues = [dict(self.cues[0], text="Hold on!"), dict(self.cues[1], text="The ferry is leaving.")]
        fitted, stats = client.sync(self.track, cues)
        self.assertEqual(stats["anchored"], 1)
        self.assertEqual(fitted["notes"][0]["start_ms"], 3_469_907)

    def test_just_the_same_phrase_twice_is_still_ambiguous(self):
        self.note["anchor"]["near"][0]["text"] = "The ferry is leaving! The ferry is leaving!"
        cues = [dict(c, text="The ferry is leaving!") for c in self.cues[:2]]
        fitted, stats = client.sync(self.track, cues)
        self.assertEqual(stats["anchored"], 0)
        self.assertEqual(fitted["notes"][0]["start_ms"], self.note["start_ms"])

    def test_split_match_cannot_retime_a_different_scene(self):
        other = dict(self.note, id="next", start_ms=5_100_000, anchor={"text": "An unrelated sentence"})
        fitted, stats = client.sync({"notes": [self.note, other]}, self.cues)
        self.assertEqual([n["start_ms"] for n in fitted["notes"]], [3_469_907, 5_100_000])
        self.assertEqual(stats["anchored"], 1)
        self.assertEqual(stats["speed"], 1)

    def test_single_subtitle_match_still_wins_over_a_split_line(self):
        a = self.note["anchor"]
        a["near"].append({"cue_start_ms": 3_291_000, "text": "Where is the dock?"})
        line = {"start_ms": 3_478_981, "end_ms": 3_480_001, "text": "Where is the dock?"}
        fitted, stats = client.sync(self.track, [line, *self.cues])
        self.assertEqual(stats["anchored"], 1)
        self.assertEqual(fitted["notes"][0]["start_ms"], self.note["start_ms"] + 187_981)

    def test_distinct_complete_lines_proposing_different_shifts_cannot_decide(self):
        self.note["anchor"]["near"].append({"cue_start_ms": 3_300_000, "text": "Come on board. The tide is high."})
        other = [{"start_ms": 3_600_000, "end_ms": 3_601_000, "text": "Come on board."},
                 {"start_ms": 3_601_100, "end_ms": 3_602_100, "text": "The tide is high."}]
        fitted, stats = client.sync(self.track, self.cues + other)
        self.assertEqual(stats["anchored"], 0)
        self.assertEqual(fitted["notes"][0]["start_ms"], self.note["start_ms"])
