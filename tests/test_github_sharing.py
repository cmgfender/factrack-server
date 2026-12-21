"""Drafts for the community's single and multiple note forms. No GitHub account required."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import parse_qs, quote, urlsplit

from starlette.testclient import TestClient

from factrack.config import Store
from factrack.importer import SHARE_URL_MAX, export_notes, share_batches, share_note_url, share_proof
from factrack.plex import PlexItem
from factrack.service import Service, same_fact
from factrack.web.app import create_app


def fields(link):
    url = urlsplit(link)
    assert url.scheme == "https" and url.netloc == "github.com" and url.path == "/group/notes/issues/new"
    form = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert "labels" not in form
    return form


class ShareForms(unittest.TestCase):
    def setUp(self):
        self.proof = {"name": "Harbour archive", "url": "https://example.org/ferry?a=1&b=2", "quote": "Three ferries."}
        self.note = {"id": "a", "text": "Fact #1 & a second detail + café", "start_ms": 8125,
                     "duration_ms": 7000, "lang": "en", "category": "location", "spoiler": True,
                     "origin": "human", "reviewed": True, "anchor": {"text": "On the water", "cue_start_ms": 8000},
                     "sources": [{"url": "https://www.imdb.com/title/tt0000007/trivia/", "quote": "omit this"},
                                 self.proof, dict(self.proof, name="Backup proof")]}
        self.bundle = {"format": "factrack-bundle/0.2", "title": "Sample", "ids": {"imdb": "tt0000007"},
                       "reference": {"runtime_ms": 900000}, "notes": [self.note], "official": ["a"]}

    def test_multiple_sources_keep_one_complete_proof_in_both_forms(self):
        q = fields(share_note_url(self.note, self.bundle, "group/notes"))
        self.assertEqual((q["template"], q["time"], q["text"]), ("note.yml", "0:00:08.125", self.note["text"]))
        self.assertEqual(q["spoiler"], "Yes, it gives away something later")
        self.assertEqual(q["url"], self.proof["url"])
        batch = fields(share_batches([self.note], self.bundle, "group/notes")[0])
        entry, = json.loads(batch["notes"])
        self.assertEqual(entry["source"], self.proof)
        self.assertNotIn("sources", entry)
        self.assertEqual(entry["time"], q["time"])
        self.assertTrue(entry["spoiler"])
        self.assertEqual(len(json.loads(export_notes(self.bundle))["notes"][0]["sources"]), 3)

    def test_overlong_quotes_are_kept_locally_and_another_source_can_qualify(self):
        long = dict(self.proof, quote="é" * 401)
        exact = dict(self.proof, quote="é" * 400)
        self.assertIsNone(share_proof(dict(self.note, sources=[long])))
        self.assertEqual(share_proof(dict(self.note, sources=[long, exact])), exact)
        self.assertEqual(len(long["quote"]), 401)

    def test_bad_or_incomplete_proof_cannot_hide_a_later_valid_source(self):
        bad = [dict(self.proof, url="https://[broken"), dict(self.proof, quote=" ")]
        note = dict(self.note, sources=[*bad, self.proof])
        self.assertEqual(fields(share_note_url(note, self.bundle, "group/notes"))["quote"], self.proof["quote"])
        self.assertNotIn("url", fields(share_note_url(dict(note, sources=1), self.bundle, "group/notes")))

    def test_draft_warns_about_similar_facts_without_deleting_either(self):
        a = dict(self.note, text="The harbour lighthouse tower opened before the railway.")
        b = dict(self.note, id="b", text="The harbour lighthouse tower closed after the storm.", start_ms=122500)
        similar = []
        link, = share_batches([b, a], self.bundle, "group/notes", similar=similar)
        self.assertEqual(similar, [{"part": 1, "first": "0:00:08.125", "second": "0:02:02.500"}])
        self.assertEqual([n["text"] for n in json.loads(fields(link)["notes"])], [a["text"], b["text"]])

    def test_sign_in_budget_and_duplicate_across_parts(self):
        # A signed-out visit wraps the whole link in the login page's return_to.
        proof = dict(self.proof, quote="海" * 220)
        a = dict(self.note, sources=[proof], text="The harbour lighthouse tower opened before the railway.")
        b = dict(a, id="b", start_ms=122500, text="The harbour lighthouse tower closed after the storm.")
        similar = []
        links = share_batches([b, a], self.bundle, "group/notes", similar=similar)
        self.assertEqual(len(links), 2)
        self.assertEqual([json.loads(fields(link)["notes"])[0]["text"] for link in links], [a["text"], b["text"]])
        self.assertEqual(similar, [{"first_part": 1, "part": 2, "first": "0:00:08.125", "second": "0:02:02.500"}])
        self.assertLessEqual(SHARE_URL_MAX, 4000)
        for link in links:
            login = "https://github.com/login?return_to=" + quote(link, safe="")
            self.assertLessEqual(len(login), 7000)
            self.assertEqual(parse_qs(urlsplit(login).query)["return_to"], [link])

    def test_distinct_non_latin_notes_are_not_flagged_as_empty_matches(self):
        a = dict(self.note, text="港の灯台は秋に完成した。")
        b = dict(self.note, text="船は冬に到着した。", id="b", start_ms=120000)
        similar = []
        share_batches([a, b], self.bundle, "group/notes", similar=similar)
        self.assertEqual(similar, [])
        self.assertFalse(same_fact(a["text"], b["text"]))
        self.assertFalse(same_fact("港の灯台は2008年に完成。", "船は2008年に到着。"))
        self.assertTrue(same_fact(a["text"], a["text"].rstrip("。")))
        share_batches([a, dict(b, text=a["text"])], self.bundle, "group/notes", similar=similar)
        self.assertEqual(len(similar), 1)

    def test_batch_preserves_every_note_across_two_digit_part_numbers(self):
        notes = [dict(self.note, id=str(i), text="é" * 240 + str(i), start_ms=i * 120000) for i in range(45)]
        links = share_batches(notes[::-1], self.bundle, "group/notes")
        self.assertGreaterEqual(len(links), 10)
        self.assertTrue(all(len(link) <= SHARE_URL_MAX for link in links))
        self.assertEqual([n["text"] for link in links for n in json.loads(fields(link)["notes"])],
                         [n["text"] for n in notes])

    def test_library_match_supplies_the_show_and_episode_and_rejects_an_old_revision(self):
        with TemporaryDirectory() as root:
            store = Store(Path(root))
            store.update_settings(community_enabled=False, community_repo="group/notes", notes_source="community")
            svc = Service(store)
            item = PlexItem("7", "Ferry", 2026, "episode", [], show_tvdb=1234, season=1, episode=2)
            svc.items["7"] = item
            blocked = dict(self.note, id="b", text="A different fact.", start_ms=180000,
                           sources=[dict(self.proof, quote="z" * 401)])
            store.save_track(item.track_key, dict(self.bundle, ids={}, notes=[self.note, blocked], official=["a", "b"]))
            with TestClient(create_app(store, svc, background=False)) as c:
                data = c.get("/api/ui/items/7").json()
                self.assertEqual(data["to_share"], 1)
                self.assertEqual(data["proof_needed"], 1)
                self.assertNotIn("b", data["share_urls"])
                draft = c.get("/api/ui/items/7/share", params={"rev": data["track_rev"]}).json()
                self.assertEqual(draft["notes"], 1)
                for link in (data["share_urls"]["a"], draft["links"][0]):
                    q = fields(link)
                    self.assertEqual((q["imdb"], q["episode"]), ("tvdb-1234", "S01E02"))
                    self.assertNotIn("imdb.com", link)
                self.assertEqual(c.get("/api/ui/items/7/share?rev=stale").status_code, 409)
                self.assertEqual(c.get("/api/ui/items/7/share?note=unknown").json(), {"notes": 0, "links": []})
                store.save_track(item.track_key, dict(self.bundle, title="Revised"))
                self.assertEqual(c.get("/api/ui/items/7/share", params={"rev": data["track_rev"]}).status_code, 409)
            store.flush_state()
