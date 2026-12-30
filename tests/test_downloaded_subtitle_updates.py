"""Downloaded subtitle tracks can move, change, or disappear between scans."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from factrack.config import Store
from factrack.jellyfin import KINDS
from factrack.media import NoSubtitles
from factrack.plex import PlexItem, plex_subtitle_streams
from factrack.service import Service


def track(index, **fields):
    return {"streamType": 3, "key": f"/library/streams/{index}", "codec": "srt",
            "languageCode": "eng", "id": index, **fields}


def subs(name):
    return f"1\n00:00:01,000 --> 00:00:02,000\n{name}\n"


class SubtitleUpdates(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.video = self.root / "Film.mkv"
        self.video.write_bytes(b"first copy")
        self.store = Store(self.root / "config")
        self.downloads = []
        self.word, self.file, self.status = "First", "Film.en.srt", 200
        self.streams = [track(3)]
        self.media = [{"Part": [{"file": str(self.video), "Stream": self.streams}]}]
        self.alternate_only = False
        self.service = Service(self.store, plex_transport=httpx.MockTransport(self.request),
                               media_transport=httpx.MockTransport(self.request))
        self.store.update_settings(plex_url="http://plex.example", plex_token="test",
                                   jellyfin_url="http://jf.example", emby_url="http://emby.example")
        probe = patch("factrack.media.reference_stream", return_value=None)
        self.addCleanup(probe.stop)
        probe.start()

    def request(self, req):
        path = req.url.path
        if path == "/library/metadata/7":
            return httpx.Response(200, json={"MediaContainer": {"Metadata": [{"Media": self.media}]}})
        if path.endswith("/Items/7"):
            stream = {"Type": "Subtitle", "IsExternal": True, "Language": "eng", "Codec": "srt",
                      "Index": 3, "Path": self.file}
            sources = [{"Id": "first", "Path": "/movies/first.mkv", "MediaStreams": [stream]}]
            if not self.alternate_only or "AlternateMediaSources" in req.url.params["Fields"].split(","):
                sources.append({"Id": "second", "Path": str(self.video), "MediaStreams": [stream]})
            return httpx.Response(200, json={"Id": "7", "MediaSources": sources})
        if path.endswith("/Items"):  # Jellyfin checks the library path of alternate versions
            return httpx.Response(200, json={"Items": [{"Id": "second", "Path": str(self.video)}]})
        self.assertTrue(path.startswith(("/library/streams/", "/Videos/")), path)
        self.downloads.append(path)
        return httpx.Response(self.status if path.endswith("/3") else 200, text=subs(self.word))

    def read(self, kind):
        if kind == "plex":
            cues, _ = self.service.plex_dialogue(self.video, "7")
        else:
            item = PlexItem(kind + "-7", "Film", 2020, "movie", [str(self.video)], source=kind)
            cues, _ = self.service.server_dialogue(self.video, item)
        return cues[0].text

    def test_replacement_at_same_path_cannot_reuse_old_dialogue(self):
        for kind in ("plex", *KINDS):
            with self.subTest(kind=kind):
                self.word = "First"
                self.assertEqual(self.read(kind), "First")
                self.word = "Longer"
                self.video.write_bytes(self.video.read_bytes() + b" replacement")
                self.assertEqual(self.read(kind), "Longer")
                self.assertEqual(self.read(kind), "Longer")
        self.assertEqual(len(self.downloads), 6)

    def test_mid_download_replacement_is_not_applied_to_new_copy(self):
        def replace_video(req):
            response = self.request(req)
            if req.url.path == "/library/streams/3":
                self.video.write_bytes(b"new cut while fetching")
            return response

        self.service.plex_transport = httpx.MockTransport(replace_video)
        with self.assertRaisesRegex(NoSubtitles, "video changed"):
            self.read("plex")
        self.service.plex_transport = httpx.MockTransport(self.request)
        self.word = "New"
        self.assertEqual(self.read("plex"), "New")
        self.assertEqual(self.downloads, ["/library/streams/3"] * 2)

    def test_reused_index_with_different_subtitle_path(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.file, self.word = "Film.en.srt", "First"
                self.assertEqual(self.read(kind), "First")
                self.file, self.word = "Film.en.revised.srt", "Revision"
                self.assertEqual(self.read(kind), "Revision")

    def test_emby_detail_requests_the_other_cuts(self):
        self.alternate_only = True
        self.assertEqual(self.read("emby"), "First")
        self.assertEqual(self.downloads, ["/Videos/7/second/Subtitles/3/Stream.srt"])

    def test_plex_rechecks_display_labels_and_filenames(self):
        self.streams[:] = [track(1, title="English", displayTitle="English (Commentary)"),
                           track(2, title="English", extendedDisplayTitle="English forced"),
                           track(3, title="English", file=r"C:\Movies\Film.Factrack.en.srt"),
                           track(4, title="English", file="/movies/Film.en.forced.srt"),
                           track(5, title="English", displayTitle="Full subtitles")]
        self.assertEqual(self.read("plex"), "First")
        self.assertEqual(self.downloads, ["/library/streams/5"])

    def test_plex_disappeared_stream_tries_only_the_same_copy(self):
        self.media.insert(0, {"Part": [{"file": "/other.mkv", "Stream": [track(1)]}]})
        self.streams.append(track(4))
        self.status = 410
        self.assertEqual(self.read("plex"), "First")
        self.assertEqual(self.downloads, ["/library/streams/3", "/library/streams/4"])

    def test_plex_outage_does_not_start_more_downloads(self):
        self.streams.append(track(4))
        self.status = 503
        px = self.service.plex()
        with patch.object(self.service, "plex", return_value=px), self.assertRaises(httpx.HTTPStatusError):
            self.read("plex")
        self.assertTrue(px.client.is_closed)
        self.assertEqual(self.downloads, ["/library/streams/3"])

    def test_plex_malformed_entries_do_not_hide_a_good_track(self):
        meta = {"Media": [None, {"Part": [True, {"Stream": [None, track(1, key=42), track(2)]}]}]}
        self.assertEqual([s["key"] for s in plex_subtitle_streams(meta)], ["/library/streams/2"])

    def test_plex_replaced_file_at_same_stream_key(self):
        self.streams[0]["file"] = "First.en.srt"
        self.assertEqual(self.read("plex"), "First")
        self.word = "New"
        self.streams[0]["file"] = "New.en.srt"
        self.assertEqual(self.read("plex"), "New")
