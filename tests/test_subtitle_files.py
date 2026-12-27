"""The subtitle files written next to videos: other cuts without dialogue, films split into parts, UTF-16 dialogue,
the film's own italics in the dialogue + trivia track, and saying so when the media app didn't refresh."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock
import unittest

import httpx

from factrack import service as service_mod
from factrack.config import Store
from factrack.media import edition_name, sidecar_candidates, stacked, unplaced_parts, viewer_subtitles
from factrack.plex import PlexItem
from factrack.service import Service
from factrack.srt import parse_srt, read_srt


def note(nid, start_s, line):
    return {"id": nid, "text": f"A fact about {nid}", "lang": "en", "anchor": {"text": line, "cue_start_ms": start_s * 1000},
            "start_ms": start_s * 1000, "duration_ms": 6000, "origin": "human", "reviewed": True}


LINES = ["Clouds are very high today", "The ferry comes in at noon", "Light the lamp before dark",
         "Nobody keeps the tower now", "We sail at first light tomorrow"]


def srt(cues):
    return "\n".join(f"{i}\n{fmt(s)} --> {fmt(e)}\n{t}\n" for i, (s, e, t) in enumerate(cues, 1))


def fmt(ms):
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


class _Sample(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = Store(self.root / "config")
        self.addCleanup(self.store.flush_state)
        self.store.update_settings(community_enabled=False, sub_combined=True, notes_level="heavy")
        self.service = Service(self.store)
        self.bundle = {"format": "factrack-bundle/0.2", "title": "Sample", "ids": {"imdb": "tt1234567"},
                       "reference": {"runtime_ms": 3_000_000, "edition": "Extended"},
                       "editions": [{"edition": "Theatrical", "runtime_ms": 2_400_000,
                                     "map": [[0, 600_000, 0], [1_200_000, 3_000_000, -600_000]]}],
                       "official": [f"n{i}" for i in range(5)],
                       "notes": [note(f"n{i}", s, LINES[i]) for i, s in enumerate((60, 700, 1300, 1900, 2500))]}

    def times(self, path):
        return [c.start_ms for c in read_srt(path)]


class SubtitleFiles(_Sample):
    def test_other_cut_without_dialogue_uses_the_cut_map(self):
        video = self.root / "Sample (2026) {edition-Theatrical}.mkv"
        video.touch()
        with mock.patch.object(service_mod, "video_duration_ms", return_value=2_400_000):
            path, stats = self.service.write_sidecar(video, self.bundle)
        self.assertEqual(self.times(path), [60_000, 700_000, 1_300_000, 1_900_000])  # n1's scene isn't in this cut
        self.assertEqual(stats["hidden"], ["n1"])
        self.assertEqual(stats["edition"], "Theatrical")

    def test_note_on_another_cut_ends_with_its_scene(self):
        video = self.root / "Sample (2026) {edition-Theatrical}.mkv"
        video.touch()
        for start_s, ends in ((596, [600_000]), (599, [])):  # 4 s left before the cut: shortened; 1 s: left out
            bundle = dict(self.bundle, official=["n0", "late"], notes=[self.bundle["notes"][0], note("late", start_s, LINES[1])])
            with mock.patch.object(service_mod, "video_duration_ms", return_value=2_400_000):
                path, stats = self.service.write_sidecar(video, bundle)
            self.assertEqual([c.end_ms for c in read_srt(path)][1:], ends)
            self.assertEqual(stats["hidden"], [] if ends else ["late"])

    def test_reference_cut_without_dialogue_stays_as_written(self):
        video = self.root / "Sample (2026).mkv"
        video.touch()
        with mock.patch.object(service_mod, "video_duration_ms", return_value=3_000_000):
            path, _ = self.service.write_sidecar(video, self.bundle)
        self.assertEqual(self.times(path), [60_000, 700_000, 1_300_000, 1_900_000, 2_500_000])

    def test_plex_edition_title_picks_the_cut(self):
        video = self.root / "Sample.mkv"
        video.touch()
        self.service.items["r"] = PlexItem("r", "Sample", 2026, "movie", [str(video)], imdb="tt1234567",
                                           extra={"edition": "Theatrical Cut"})
        with mock.patch.object(service_mod, "video_duration_ms", return_value=None):
            _, stats = self.service.write_sidecar(video, self.bundle, rating_key="r")
        self.assertEqual(stats["edition"], "Theatrical")

    def test_film_in_two_parts_is_fitted_as_one(self):
        one, two = self.root / "Sample (2026) - pt1.mkv", self.root / "Sample (2026) - pt2.mkv"
        one.touch(), two.touch()
        # The parts' own subtitles, each on its own clock; part one is 1,000 s long.
        (self.root / "Sample (2026) - pt1.en.srt").write_text(srt(
            [(60_000, 62_000, LINES[0]), (700_000, 702_000, LINES[1])]), encoding="utf-8")
        (self.root / "Sample (2026) - pt2.en.srt").write_text(srt(
            [(300_000, 302_000, LINES[2]), (900_000, 902_000, LINES[3]), (1_500_000, 1_502_000, LINES[4])]),
            encoding="utf-8")
        lengths = {one: 1_000_000, two: 2_000_000}
        with mock.patch.object(service_mod, "video_duration_ms", side_effect=lambda v: lengths[v]):
            self.service.write_sidecars([one, two], self.bundle, None, None)
        self.assertEqual(self.times(self.root / "Sample (2026) - pt1.zxx.srt"), [60_000, 700_000])
        self.assertEqual(self.times(self.root / "Sample (2026) - pt2.zxx.srt"), [300_000, 900_000, 1_500_000])

    def test_parts_grouping(self):
        p = Path("/m")
        self.assertEqual(stacked([p / "A - pt2.mkv", p / "A - pt1.mkv", p / "A 4K.mkv"]),
                         [[p / "A - pt1.mkv", p / "A - pt2.mkv"], [p / "A 4K.mkv"]])
        self.assertEqual(stacked([p / "Deathly Hallows Part 2.mkv"]), [[p / "Deathly Hallows Part 2.mkv"]])
        self.assertEqual(stacked([p / "A cd1.avi", p / "A cd1.mkv"]), [[p / "A cd1.avi"], [p / "A cd1.mkv"]])
        self.assertEqual(edition_name(p / "Blade Runner (1982) {edition-Final Cut}.mkv"), "Final Cut")
        self.assertIsNone(edition_name(p / "Blade Runner (1982).mkv"))

    def test_utf16_dialogue_is_read(self):
        text = srt([(1000, 2000, "Café au lait"), (3000, 4000, "Second line")])
        for enc in ("utf-16", "utf-16-le", "utf-16-be"):
            path = self.root / f"x.{enc}.srt"
            path.write_bytes(text.encode(enc))
            self.assertEqual([c.text for c in read_srt(path)], ["Café au lait", "Second line"], enc)

    def test_dialogue_italics_kept_in_combined_track_with_trivia_under_it(self):
        video = self.root / "Sample (2026).mkv"
        video.touch()
        (self.root / "Sample (2026).en.srt").write_text(srt(
            [(59_000, 63_000, "<i>" + LINES[0] + "</i>"), (700_000, 702_000, LINES[1])]), encoding="utf-8")
        self.service.write_sidecar(video, self.bundle)
        cues = parse_srt((self.root / "Sample (2026).mis.srt").read_text(encoding="utf-8"))
        both = next(c for c in cues if len(c.lines) == 2)
        self.assertEqual(both.styled, ("<i>" + LINES[0] + "</i>", "<i>ⓘ A fact about n0</i>"))

    def test_refresh_failure_is_said(self):
        video = self.root / "Sample (2026).mkv"
        video.touch()
        item = PlexItem("r", "Sample", 2026, "movie", [str(video)], imdb="tt1234567")
        self.service.items["r"] = item
        self.store.save_track(item.track_key, self.bundle)
        with mock.patch.object(Service, "plex", side_effect=httpx.ConnectError("down")), \
                mock.patch.object(service_mod, "video_duration_ms", return_value=None):
            state = self.service.publish("r")
        self.assertIn("asks again by itself", state["message"])


class DoubleEpisode(unittest.TestCase):
    """Plex lists a file holding two episodes (S01E01-E02) as two episodes of the same file: its subtitle files must
    hold both episodes' notes, each at its own time, whichever episode was sent last."""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = Store(self.root / "config")
        self.addCleanup(self.store.flush_state)
        self.store.update_settings(community_enabled=False, sub_combined=True, notes_level="heavy")
        self.service = Service(self.store)
        self.video = self.root / "Show - S01E01-E02.mkv"
        self.video.touch()
        for n in (1, 2):
            item = PlexItem(f"e{n}", f"Part {n}", 2026, "episode", [str(self.video)], show_imdb="tt7654321", season=1,
                            episode=n, source="files")
            self.service.items[f"e{n}"] = item
            self.store.save_track(item.track_key, {
                "format": "factrack-bundle/0.2", "title": f"Part {n}", "reference": {"runtime_ms": 1_300_000},
                "official": ["a", "b"],
                "notes": [note("a", 100, LINES[2 * n - 2]), note("b", 700, LINES[2 * n - 1])]})

    def times(self):
        return [c.start_ms for c in read_srt(self.root / "Show - S01E01-E02.zxx.srt")]

    def test_without_dialogue_episodes_follow_each_other(self):
        self.store.set_state("e1", status="ready")
        self.service.publish("e2")
        self.assertEqual(self.times(), [100_000, 700_000, 1_400_000, 2_000_000])
        self.service.publish("e1")
        self.assertEqual(self.times(), [100_000, 700_000, 1_400_000, 2_000_000])

    def test_with_dialogue_each_episode_is_fitted(self):
        (self.root / "Show - S01E01-E02.en.srt").write_text(srt(
            [(102_000, 104_000, LINES[0]), (702_000, 704_000, LINES[1]),
             (1_405_000, 1_407_000, LINES[2]), (2_005_000, 2_007_000, LINES[3])]), encoding="utf-8")
        self.store.set_state("e2", status="ready")
        self.service.publish("e1")
        self.assertEqual(self.times(), [102_000, 702_000, 1_405_000, 2_005_000])

    def test_episode_waiting_for_review_is_left_out(self):
        self.store.set_state("e2", status="review")
        self.service.publish("e1")
        self.assertEqual(self.times(), [100_000, 700_000])


class Upgrade(unittest.TestCase):
    def test_files_written_again_once_after_an_update(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            store = Store(root / "config")
            store.update_settings(community_enabled=False)
            svc = Service(store)
            calls = []
            svc.rerender_all = lambda deferred=None: calls.append(1) or 3
            (store.root / "sidecars").mkdir()
            started = []
            with mock.patch.object(service_mod.threading, "Thread",
                                   side_effect=lambda target, **kw: started.append(target) or mock.Mock()):
                svc._upgrade_subtitles()
                svc._upgrade_subtitles()  # once per start
            self.assertEqual(len(started), 1)
            started[0]()
            self.assertEqual(calls, [1])
            self.assertEqual((store.root / "subtitle-format").read_text().strip(), Service.SUBTITLE_FORMAT)
            again = Service(store)
            again.rerender_all = lambda deferred=None: calls.append(2) or 0
            started.clear()
            with mock.patch.object(service_mod.threading, "Thread",
                                   side_effect=lambda target, **kw: started.append(target) or mock.Mock()):
                again._upgrade_subtitles()
            started[0]()
            self.assertEqual(calls, [1])  # already this version's files: not written again
            store.flush_state()

    def test_fresh_install_just_notes_the_format(self):
        with TemporaryDirectory() as folder:
            store = Store(Path(folder) / "config")
            svc = Service(store)
            calls, started = [], []
            svc.rerender_all = lambda deferred=None: calls.append(1) or 0
            with mock.patch.object(service_mod.threading, "Thread",
                                   side_effect=lambda target, **kw: started.append(target) or mock.Mock()):
                svc._upgrade_subtitles()
            self.assertFalse((store.root / "subtitle-format").exists())  # nothing on the scan itself
            started[0]()
            self.assertEqual(calls, [])
            self.assertEqual((store.root / "subtitle-format").read_text().strip(), Service.SUBTITLE_FORMAT)
            store.flush_state()


# Written by server 0.3.2 (same subtitle rendering as 0.4.0), before files had receipts: trivia above the dialogue.
def _old_note(nid, start_s, line, duration_ms=6000):
    return dict(note(nid, start_s, line), text=f"A fact about {nid} that runs long enough to need a second line on screen",
                duration_ms=duration_ms)


OLD_BUNDLE = {"format": "factrack-bundle/0.2", "title": "Sample", "ids": {"imdb": "tt1234567"},
              "reference": {"runtime_ms": 3_000_000}, "official": ["a", "b", "c"],
              "notes": [_old_note("a", 60, "Clouds are very high today", 9000),
                        _old_note("b", 64, "The ferry comes in at noon"),
                        _old_note("c", 700, "Light the lamp before dark")]}
OLD_DIALOGUE = '1\n00:01:00,000 --> 00:01:02,000\nClouds are very high today\n\n2\n00:01:04,000 --> 00:01:06,500\nThe ferry comes in at noon\n\n3\n00:11:40,000 --> 00:11:43,000\nLight the lamp before dark\n'
OLD_ZXX = '1\n00:01:00,000 --> 00:01:09,000\nⓘ A fact about a that runs long enough to\nneed a second line on screen\n\n2\n00:11:40,000 --> 00:11:46,000\nⓘ A fact about c that runs long enough to\nneed a second line on screen\n'
OLD_MIS = '1\n00:01:00,000 --> 00:01:02,000\n<i>ⓘ A fact about a that runs long enough to</i>\n<i>need a second line on screen</i>\nClouds are very high today\n\n2\n00:01:02,000 --> 00:01:04,000\n<i>ⓘ A fact about a that runs long enough to</i>\n<i>need a second line on screen</i>\n\n3\n00:01:04,000 --> 00:01:06,500\n<i>ⓘ A fact about a that runs long enough to</i>\n<i>need a second line on screen</i>\nThe ferry comes in at noon\n\n4\n00:01:06,500 --> 00:01:09,000\n<i>ⓘ A fact about a that runs long enough to</i>\n<i>need a second line on screen</i>\n\n5\n00:11:40,000 --> 00:11:43,000\n<i>ⓘ A fact about c that runs long enough to</i>\n<i>need a second line on screen</i>\nLight the lamp before dark\n\n6\n00:11:43,000 --> 00:11:46,000\n<i>ⓘ A fact about c that runs long enough to</i>\n<i>need a second line on screen</i>\n'


class LegacyRenders(unittest.TestCase):
    def test_old_files_recognised_as_0_4_0_wrote_them(self):
        # 0.4.0 counted Korean as one column, so a line of 36 Hangul syllables stayed on one line
        from factrack.render import legacy_to_srt
        from factrack.client import to_srt
        track = {"notes": [{"id": "k", "text": "가" * 25 + " " + "나" * 10, "lang": "ko", "start_ms": 1000,
                            "duration_ms": 8000, "origin": "human", "reviewed": True}]}
        self.assertEqual(legacy_to_srt(track, "").splitlines()[2:], ["가" * 25 + " " + "나" * 10])
        self.assertEqual(to_srt(track, "").splitlines()[2:4], ["가" * 25, "나" * 10])


class UpgradeFromOldFiles(unittest.TestCase):
    """Files an older server wrote before it kept receipts are recognised and replaced after updating, never
    refused as someone else's; a file someone edited since is still left alone."""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = Store(self.root / "config")
        self.addCleanup(self.store.flush_state)
        self.store.update_settings(community_enabled=False, sub_combined=True, notes_level="heavy")
        self.service = Service(self.store)
        self.video = self.root / "Sample.mkv"
        self.video.touch()
        (self.root / "Sample.en.srt").write_text(OLD_DIALOGUE, encoding="utf-8")

    def test_old_files_are_replaced(self):
        (self.root / "Sample.zxx.srt").write_text(OLD_ZXX, encoding="utf-8")
        (self.root / "Sample.mis.srt").write_text(OLD_MIS, encoding="utf-8")
        self.service.write_sidecars([self.video], OLD_BUNDLE, None, vars(self.store.settings))
        mis = (self.root / "Sample.mis.srt").read_text(encoding="utf-8")
        self.assertNotEqual(mis, OLD_MIS)
        first = parse_srt(mis)[0]
        self.assertEqual(first.lines[0], "Clouds are very high today")  # the dialogue first now, trivia under it

    def test_edited_old_file_is_left_alone(self):
        (self.root / "Sample.zxx.srt").write_text(OLD_ZXX, encoding="utf-8")
        (self.root / "Sample.mis.srt").write_text(OLD_MIS.replace("Clouds", "Cloudz"), encoding="utf-8")
        with self.assertRaises(FileExistsError):
            self.service.write_sidecars([self.video], OLD_BUNDLE, None, vars(self.store.settings))


class FilmParts(_Sample):
    """A film split into files (pt1, pt2): one film's notes, each in the part it falls in, whether or not the parts
    can be measured; the AI and the review pages see the whole film's dialogue."""

    def setUp(self):
        super().setUp()
        self.one, self.two = self.root / "Sample (2026) - pt1.mkv", self.root / "Sample (2026) - pt2.mkv"
        self.one.touch(), self.two.touch()
        self.service.items["r"] = PlexItem("r", "Sample", 2026, "movie", [str(self.one), str(self.two)],
                                           imdb="tt1234567", source="files")

    def subs(self, one=True, two=True):
        if one:
            (self.root / "Sample (2026) - pt1.en.srt").write_text(srt(
                [(60_000, 62_000, LINES[0]), (700_000, 702_000, LINES[1])]), encoding="utf-8")
        if two:
            (self.root / "Sample (2026) - pt2.en.srt").write_text(srt(
                [(300_000, 302_000, LINES[2]), (900_000, 902_000, LINES[3]), (1_500_000, 1_502_000, LINES[4])]),
                encoding="utf-8")

    def parts(self):
        return (self.times(self.root / "Sample (2026) - pt1.zxx.srt"),
                self.times(self.root / "Sample (2026) - pt2.zxx.srt"))

    def test_whole_film_dialogue_from_the_first_part(self):
        self.subs()
        lengths = {self.one: 1_000_000, self.two: 2_000_000}
        with mock.patch.object(service_mod, "video_duration_ms", side_effect=lambda v: lengths[v]):
            cues, where = self.service.dialogue(self.one, "r")
            own = self.service.dialogue(self.two, "r")[0]
        self.assertEqual([c.start_ms for c in cues], [60_000, 700_000, 1_300_000, 1_900_000, 2_500_000])
        self.assertEqual([c.index for c in cues], [1, 2, 3, 4, 5])  # one number per line of the whole film
        self.assertIn("all 2 parts", where)
        self.assertEqual([c.start_ms for c in own], [300_000, 900_000, 1_500_000])

    def test_status_counts_the_notes_written(self):
        self.subs()
        lengths = {self.one: 1_000_000, self.two: 2_000_000}
        with mock.patch.object(service_mod, "video_duration_ms", side_effect=lambda v: lengths[v]):
            _, stats = self.service.write_sidecars([self.one, self.two], self.bundle, "r", None)
        self.assertEqual(self.parts(), ([60_000, 700_000], [300_000, 900_000, 1_500_000]))
        self.assertEqual(stats["notes"], 5)

    def test_lengths_from_the_media_app_when_a_file_cant_be_measured(self):
        self.subs()
        self.service.items["r"].extra["lengths"] = {str(self.one): 1_000_000, str(self.two): 2_000_000}
        with mock.patch.object(service_mod, "video_duration_ms", return_value=None):
            self.service.write_sidecars([self.one, self.two], self.bundle, "r", None)
        self.assertEqual(self.parts(), ([60_000, 700_000], [300_000, 900_000, 1_500_000]))

    def test_unmeasured_parts_placed_by_their_dialogue(self):
        self.subs()
        with mock.patch.object(service_mod, "video_duration_ms", return_value=None):
            self.service.write_sidecars([self.one, self.two], self.bundle, "r", None)
        self.assertEqual(self.parts(), ([60_000, 700_000], [300_000, 900_000, 1_500_000]))

    def test_a_part_that_cant_be_placed_gets_no_notes(self):
        self.subs(one=False)  # part one: no length, no dialogue; part two can't be placed after it
        with mock.patch.object(service_mod, "video_duration_ms", return_value=None):
            _, stats = self.service.write_sidecars([self.one, self.two], self.bundle, "r", None)
        self.assertEqual(self.parts()[1], [])  # never part one's notes
        self.assertEqual(len(self.parts()[0]), 5)

    def test_parts_of_another_cut_follow_the_media_app_edition(self):
        self.service.items["r"].extra["edition"] = "Theatrical Cut"
        lengths = {self.one: 1_000_000, self.two: 1_400_000}
        with mock.patch.object(service_mod, "video_duration_ms", side_effect=lambda v: lengths[v]):
            _, stats = self.service.write_sidecars([self.one, self.two], self.bundle, "r", None)
        # n1's scene isn't in this cut; n2 moves up into part one, n3 and n4 into part two
        self.assertEqual(self.parts(), ([60_000, 700_000], [300_000, 900_000]))
        self.assertEqual(stats["edition"], "Theatrical")
        self.assertEqual(stats["hidden"], ["n1"])

    def test_a_part_after_a_missing_part_gets_no_notes(self):
        cd1, cd3 = self.root / "S - cd1.mkv", self.root / "S - cd3.mkv"
        cd1.touch(), cd3.touch()
        with mock.patch.object(service_mod, "video_duration_ms", return_value=1_000_000):
            self.service.write_sidecars([cd1, cd3], self.bundle, None, None)
        self.assertEqual(self.times(self.root / "S - cd3.zxx.srt"), [])  # where cd3 starts in the film is unknown
        self.assertEqual(len(self.times(self.root / "S - cd1.zxx.srt")), 5)

    def test_parts_run_from_one_without_gaps(self):
        p = Path("/m")
        self.assertEqual(stacked([p / "A cd1.mkv", p / "A cd2.mkv", p / "A cd4.mkv"]),
                         [[p / "A cd1.mkv", p / "A cd2.mkv"], [p / "A cd4.mkv"]])
        self.assertEqual(unplaced_parts([p / "A cd1.mkv", p / "A cd2.mkv", p / "A cd4.mkv"]), {p / "A cd4.mkv"})
        self.assertEqual(unplaced_parts([p / "A DVD5.mkv", p / "A DVD9.mkv"]), set())  # versions, not parts
        self.assertEqual(unplaced_parts([p / "Deathly Hallows Part 2.mkv"]), set())


class DialogueFiles(unittest.TestCase):
    """Which files count as the film's dialogue, and reading them whatever their encoding."""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def names(self, video, skip=None):
        return [p.name for p in sidecar_candidates(video, skip=skip)]

    def test_damaged_utf16_is_read_not_crashed_on(self):
        text = srt([(1000, 2000, "Hello there."), (3000, 4000, "General Kenobi.")])
        for name, data in (("le", b"\xff\xfe" + text.encode("utf-16-le")), ("be", b"\xfe\xff" + text.encode("utf-16-be")),
                           ("u32", text.encode("utf-32")), ("nobom", text.encode("utf-16-le"))):
            path = self.root / f"{name}.srt"
            path.write_bytes(data[:-1])  # the last byte cut off (an interrupted copy)
            self.assertEqual([c.text for c in read_srt(path)], ["Hello there.", "General Kenobi."], name)

    def test_every_kind_of_line_end_is_read(self):
        """CR alone (classic Mac OS tools) read as one long line, and the title was marked as having no subtitles."""
        text = srt([(1000, 2000, "Hello there.\nSecond line"), (3000, 4000, "General Kenobi.")])
        for name, end in (("lf", "\n"), ("crlf", "\r\n"), ("cr", "\r"), ("crcrlf", "\r\r\n")):
            path = self.root / f"{name}.srt"
            path.write_bytes(text.replace("\n", end).encode("utf-8"))
            self.assertEqual([c.lines for c in read_srt(path)], [("Hello there.", "Second line"), ("General Kenobi.",)], name)

    def test_forced_subtitles_are_never_the_dialogue(self):
        video = self.root / "Film.mkv"
        video.touch()
        for name in ("Film.en.forced.srt", "Film.en-forced.srt", "Film.English (Forced).srt", "Film.foreign.srt"):
            (self.root / name).write_text(srt([(1000, 2000, "Hola")]), encoding="utf-8")
        self.assertEqual(self.names(video), [])
        (self.root / "Film.en.srt").write_text(srt([(1000, 2000, "Hello")]), encoding="utf-8")
        self.assertEqual(self.names(video), ["Film.en.srt"])

    def test_an_extension_in_capitals_is_still_a_subtitle(self):
        """Movie.en.SRT (common from Windows tools) is read by Plex, Jellyfin and Emby, but a glob on Linux matches
        case exactly: the title was marked No subtitles."""
        video = self.root / "Film.mkv"
        video.touch()
        (self.root / "Film.en.SRT").write_text(srt([(1000, 2000, "Hello")]), encoding="utf-8")
        (self.root / "Subs").mkdir()
        (self.root / "Subs" / "English.Srt").write_text(srt([(1000, 2000, "Hello")]), encoding="utf-8")
        self.assertEqual(self.names(video), ["Film.en.SRT", "English.Srt"])
        self.assertEqual([v["format"] for v in viewer_subtitles(video)], ["srt", "srt"])

    def test_a_commentary_track_is_never_the_dialogue(self):
        """Its text is someone talking over the film, not the film: notes anchored to it land in the wrong places."""
        video = self.root / "Film.mkv"
        video.touch()
        (self.root / "Film.en.commentary.srt").write_text(srt([(1000, 2000, "We shot this in Malta.")]), encoding="utf-8")
        (self.root / "Subs").mkdir()
        (self.root / "Subs" / "5_English Commentary.srt").write_text(srt([(1000, 2000, "Malta.")]), encoding="utf-8")
        self.assertEqual(self.names(video), [])
        (self.root / "Film.en.srt").write_text(srt([(1000, 2000, "Hello")]), encoding="utf-8")
        self.assertEqual(self.names(video), ["Film.en.srt"])

    def test_signs_and_songs_tracks_are_never_the_dialogue(self):
        """Most anime releases carry a "Signs & Songs" track beside the full subtitles: only the signs on screen and
        the words sung. It sorted first ("signs" before "srt"), so notes were lined up with a handful of lines and the
        dialogue + trivia track showed hardly any dialogue. Lyrics, karaoke and foreign-parts tracks are the same."""
        import json
        from factrack import media
        from factrack.jellyfin import MediaServer
        from factrack.plex import plex_subtitle_streams
        video = self.root / "Film.mkv"
        video.touch()
        for name in ("Film.en.signs.srt", "Film.en.signs & songs.srt", "Film.eng.songs.srt", "Film.en.lyrics.srt"):
            (self.root / name).write_text(srt([(1000, 2000, "SUNNY HILL BAKERY")]), encoding="utf-8")
        (self.root / "Subs").mkdir()
        (self.root / "Subs" / "3_English Signs-Songs.srt").write_text(srt([(1000, 2000, "SUNNY")]), encoding="utf-8")
        self.assertEqual(self.names(video), [])
        (self.root / "Film.en.srt").write_text(srt([(1000, 2000, "Hello")]), encoding="utf-8")
        (self.root / "Subs" / "2_English Full (with Songs).srt").write_text(srt([(1000, 2000, "Hi")]), encoding="utf-8")
        self.assertEqual(self.names(video), ["Film.en.srt", "2_English Full (with Songs).srt"])
        # the film Signs (2002): its name is not a kind of track
        signs = self.root / "Signs (2002).mkv"
        signs.touch()
        (self.root / "Subs" / "Signs (2002).en.srt").write_text(srt([(1000, 2000, "Hi")]), encoding="utf-8")
        self.assertIn("Signs (2002).en.srt", self.names(signs))

        def probe(*a, **k):
            return mock.Mock(returncode=0, stdout=json.dumps({"streams": [
                {"index": 2, "codec_name": "ass", "tags": {"language": "eng", "title": "Signs & Songs"}},
                {"index": 3, "codec_name": "subrip", "tags": {"language": "eng", "title": "Foreign Parts Only"}},
                {"index": 4, "codec_name": "subrip", "tags": {"language": "eng"}, "disposition": {"lyrics": 1}},
                {"index": 5, "codec_name": "ass", "tags": {"language": "eng", "title": "Full Subtitles"}}]}))
        with mock.patch.object(media.shutil, "which", return_value="/usr/bin/ffprobe"), \
                mock.patch.object(media.subprocess, "run", probe):
            self.assertEqual([s["index"] for s in media.embedded_text_streams(video)], [5])
            self.assertEqual(media.reference_stream(video)["index"], 5)
        plex = {"Media": [{"Part": [{"file": "/m/Film.mkv", "Stream": [
            {"streamType": 3, "key": "/library/streams/7", "codec": "srt", "languageCode": "eng", "title": "Signs"},
            {"streamType": 3, "key": "/library/streams/8", "codec": "srt", "languageCode": "eng", "title": "English"}]}]}]}
        self.assertEqual([s["key"] for s in plex_subtitle_streams(plex)], ["/library/streams/8"])
        film = {"title": "Signs", "Media": [{"Part": [{"file": "/m/Signs (2002).mkv", "Stream": [
            {"streamType": 3, "key": "/library/streams/9", "codec": "srt", "languageCode": "eng",
             "title": "Signs.2002.1080p.BluRay"}]}]}]}
        self.assertEqual([s["key"] for s in plex_subtitle_streams(film)], ["/library/streams/9"])
        jelly = {"Id": "a", "MediaSources": [{"Id": "b", "MediaStreams": [
            {"Type": "Subtitle", "IsExternal": True, "Index": 2, "Codec": "srt", "Language": "eng", "Title": "Songs"},
            {"Type": "Subtitle", "IsExternal": True, "Index": 3, "Codec": "srt", "Language": "eng"}]}]}
        server = MediaServer("jellyfin", "http://jf")
        self.assertEqual([s["id"] for s in server.subtitle_streams(jelly)], ["b-3"])

    def test_a_macs_hidden_files_are_not_videos_or_subtitles(self):
        """A Mac copying to a network share or an exFAT drive leaves "._Film.mkv" beside each video and
        "._2_English.srt" beside each subtitle. The first made the Subs folder look shared by two videos, so the film's
        own subtitles were nobody's: no dialogue to line notes up with, nothing in a player's subtitle list."""
        video = self.root / "Film.mkv"
        video.touch()
        (self.root / "._Film.mkv").write_bytes(b"\x00\x05\x16\x07Mac OS X")
        (self.root / "Subs").mkdir()
        (self.root / "Subs" / "2_English.srt").write_text(srt([(1000, 2000, "Hello")]), encoding="utf-8")
        (self.root / "Subs" / "._2_English.srt").write_bytes(b"\x00\x05\x16\x07Mac OS X")
        self.assertEqual(self.names(video), ["2_English.srt"])
        self.assertEqual([f["path"].name for f in viewer_subtitles(video)], ["2_English.srt"])

    def test_another_title_with_the_same_start_is_not_this_ones(self):
        video = self.root / "Alien.mkv"
        video.touch()
        (self.root / "Alien.Resurrection.en.srt").write_text(srt([(1000, 2000, "Hi")]), encoding="utf-8")
        self.assertEqual(self.names(video), [])
        (self.root / "Alien.en.sdh.srt").write_text(srt([(1000, 2000, "Hi")]), encoding="utf-8")
        self.assertEqual(self.names(video), ["Alien.en.sdh.srt"])

    def test_files_the_server_wrote_are_never_the_dialogue(self):
        video = self.root / "Film.mkv"
        video.touch()
        own = self.root / "Film.eng.srt"  # the dialogue + trivia track, set to the code "eng"
        own.write_text(srt([(1000, 2000, "Hello")]), encoding="utf-8")
        self.assertEqual(self.names(video), ["Film.eng.srt"])
        self.assertEqual(self.names(video, skip=lambda p: p.name == own.name), [])

    def test_one_folder_named_two_ways_is_read_once(self):
        # On macOS and Windows "Subs" and "subs" are one folder; a link stands in for that here
        import os
        video = self.root / "Film.mkv"
        video.touch()
        (self.root / "Subs").mkdir()
        (self.root / "Subs" / "English.srt").write_text(srt([(1000, 2000, "Hello")]), encoding="utf-8")
        if not (self.root / "subs").exists():  # a case-insensitive disk already answers to both names
            os.symlink(self.root / "Subs", self.root / "subs")
        # as on macOS, the path keeps the name it was given ("subs"), so only the file system knows it's "Subs"
        with mock.patch.object(Path, "resolve", lambda self, strict=False: self.absolute()):
            self.assertEqual(self.names(video), ["English.srt"])
            self.assertEqual([f["path"].name for f in viewer_subtitles(video)], ["English.srt"])

    def test_bad_port_in_an_address_is_refused(self):
        from fastapi import HTTPException
        from factrack.web.app import _check_settings
        for url in ("http://plex:abc", "http://plex:99999", "http://plex:0"):
            with self.assertRaises(HTTPException, msg=url) as got:
                _check_settings({"plex_url": url}, None)
            self.assertEqual(got.exception.status_code, 400)
        _check_settings({"plex_url": "http://192.168.1.10:32400"}, None)


class PlaybackCuts(_Sample):
    """Live notes and subtitle files must put the same facts in the same scenes."""

    def prepare(self, names, **extra):
        from starlette.testclient import TestClient
        from factrack.web.app import create_app

        videos = [self.root / name for name in names]
        for v in videos:
            v.touch()
        item = PlexItem("7", "Sample", 2026, "movie", list(map(str, videos)), imdb="tt1234567", extra=extra)
        self.service.items["7"] = item
        self.store.update_settings(plex_url="http://plex.test", plex_token="test")
        self.store.save_track(item.track_key, self.bundle)
        self.client = TestClient(create_app(self.store, self.service, background=False))
        self.addCleanup(self.client.close)
        missing = mock.patch.object(self.service, "file_dialogue", side_effect=service_mod.NoSubtitles("none"))
        missing.start()
        self.addCleanup(missing.stop)
        return videos

    def playback(self, route="/api/v1/plex/7/notes"):
        response = self.client.get(route)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_selected_cut_agrees_with_subtitles_without_changing_the_reference(self):
        names = ["Sample {edition-Theatrical}.mkv", "Sample {edition-Extended}.mkv"]
        short, _ = self.prepare(names, plex_versions=[[str(self.root / n)] for n in names])
        with mock.patch.object(service_mod, "video_duration_ms", return_value=None) as probe:
            path, _ = self.service.write_sidecar(short, self.bundle, rating_key="7")
            for route in ("/api/v1/plex/7/notes", "/api/v1/media/plex/7/notes"):
                for version in ("", "?version=0"):
                    data = self.playback(route + version)
                    self.assertEqual([n["id"] for n in data["notes"]], ["n0", "n2", "n3", "n4"])
                    self.assertEqual([n["start_ms"] for n in data["notes"]], self.times(path))
                    self.assertEqual(data["sync"]["hidden"], ["n1"])
                    self.assertFalse(data["fitted_to_file"])  # a cut map isn't a dialogue match
                ref = self.playback(route + "?version=1")
                self.assertEqual([n["start_ms"] for n in ref["notes"]], [n["start_ms"] for n in self.bundle["notes"]])
            probe.assert_not_called()

    def test_runtime_only_when_the_whole_cut_is_unambiguous(self):
        video, = self.prepare(["Sample.mkv"])
        with mock.patch.object(service_mod, "video_duration_ms", return_value=2_400_000) as probe:
            self.assertEqual(self.playback()["sync"]["hidden"], ["n1"])
            self.assertEqual(self.playback()["sync"]["hidden"], ["n1"])
            probe.assert_called_once_with(video)
        video.write_bytes(b"replaced")
        with mock.patch.object(service_mod, "video_duration_ms", return_value=3_000_000):
            self.assertEqual(self.playback()["sync"]["hidden"], [])  # both runtimes plausible

    def test_plex_names_a_missing_part_even_when_the_filenames_do_not(self):
        names = ["First.mkv", "Last.mkv"]
        first, last = self.prepare(names, plex_versions=[[str(self.root / n) for n in names]])
        last.unlink()
        with mock.patch.object(service_mod, "video_duration_ms", return_value=2_400_000):
            self.assertEqual(self.playback()["sync"]["hidden"], [])
            _, stats = self.service.write_sidecar(first, self.bundle, rating_key="7")
            self.assertEqual(stats["hidden"], [])
            self.assertEqual(self.client.get("/api/v1/plex/7/notes?version=0").status_code, 404)

    def test_explicit_dialogue_wins_over_the_edition_name(self):
        self.prepare(["Sample {edition-Theatrical}.mkv"])
        cues = parse_srt(srt([(n["start_ms"], n["start_ms"] + 1500, line)
                              for n, line in zip(self.bundle["notes"], LINES)]))
        with mock.patch.object(self.service, "file_dialogue", return_value=(cues, "dialogue")):
            data = self.playback()
            self.assertTrue(data["fitted_to_file"])
            self.assertEqual([n["start_ms"] for n in data["notes"]], [n["start_ms"] for n in self.bundle["notes"]])

    def test_no_cut_maps_need_no_duration_probe(self):
        self.bundle.pop("editions")
        video, = self.prepare(["Sample.mkv"])
        with mock.patch.object(service_mod, "video_duration_ms", return_value=None) as probe:
            path, _ = self.service.write_sidecar(video, self.bundle, rating_key="7")
            self.assertEqual([n["start_ms"] for n in self.playback()["notes"]], self.times(path))
            probe.assert_not_called()

    def test_split_movie_needs_every_runtime_to_identify_a_cut(self):
        parts = self.prepare(["Sample - pt1.mkv", "Sample - pt2.mkv"])
        lengths = self.service.items["7"].extra["lengths"] = {str(parts[0]): 2_400_000}
        with mock.patch.object(service_mod, "video_duration_ms", return_value=None):
            _, stats = self.service.write_parts(parts, self.bundle, "7", None)
            self.assertEqual(stats["hidden"], [])  # pt1 alone looks like the short cut
            self.assertEqual(self.playback()["sync"]["hidden"], [])
            lengths.update({str(parts[0]): 1_000_000, str(parts[1]): 1_400_000})
            _, stats = self.service.write_parts(parts, self.bundle, "7", None)
            self.assertEqual(stats["hidden"], ["n1"])
            self.assertEqual(self.playback()["sync"]["hidden"], ["n1"])


if __name__ == "__main__":
    unittest.main()
