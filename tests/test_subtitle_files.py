"""The subtitle files written next to videos: other cuts without dialogue, films split into parts, UTF-16 dialogue,
the film's own italics in the dialogue + trivia track, and saying so when the media app didn't refresh."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock
import unittest

import httpx

from factrack import service as service_mod
from factrack.config import Store
from factrack.media import edition_name, stacked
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


class SubtitleFiles(unittest.TestCase):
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

    def test_other_cut_without_dialogue_uses_the_cut_map(self):
        video = self.root / "Sample (2026) {edition-Theatrical}.mkv"
        video.touch()
        with mock.patch.object(service_mod, "video_duration_ms", return_value=2_400_000):
            path, stats = self.service.write_sidecar(video, self.bundle)
        self.assertEqual(self.times(path), [60_000, 700_000, 1_300_000, 1_900_000])  # n1's scene isn't in this cut
        self.assertEqual(stats["hidden"], ["n1"])
        self.assertEqual(stats["edition"], "Theatrical")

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
        self.assertIn("next scan", state["message"])


if __name__ == "__main__":
    unittest.main()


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
            svc.rerender_all = lambda: calls.append(1) or 3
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
            with mock.patch.object(service_mod.threading, "Thread") as thread:
                again._upgrade_subtitles()
            thread.assert_not_called()
            store.flush_state()

    def test_fresh_install_just_notes_the_format(self):
        with TemporaryDirectory() as folder:
            store = Store(Path(folder) / "config")
            svc = Service(store)
            with mock.patch.object(service_mod.threading, "Thread") as thread:
                svc._upgrade_subtitles()
            thread.assert_not_called()
            self.assertEqual((store.root / "subtitle-format").read_text().strip(), Service.SUBTITLE_FORMAT)
            store.flush_state()
