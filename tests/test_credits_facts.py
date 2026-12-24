"""Facts over the closing credits come after a copy's last subtitle. Editing any fact of such a title must still work."""
import json

from test_media_sources import _bundle, _video, folder_app

PROOF = [{"name": "A magazine", "url": "https://example.org/a", "quote": "A passage long enough to count as proof."}]


def _title(tmp_path):
    """A film whose facts are the community's, so they're fitted to this copy."""
    media, store, svc, c = folder_app(tmp_path)
    video = _video(media, "Movies/The Shawshank Redemption (1994) {imdb-tt0111161}/The Shawshank Redemption (1994).mkv")
    c.post("/api/ui/folders", json={"folders": [str(media / "Movies")]})
    key = next(iter(svc.items))
    bundle = _bundle()  # its last subtitle ends at 1:12
    credits = dict(bundle["notes"][0], id="credits", start_ms=100_000, text="The credits thank Allen Greene.",
                   anchor={"text": "Nobody stays out here past October.", "cue_start_ms": 70_000})
    bundle.update(notes=[bundle["notes"][0], credits], official=["n1", "credits"],
                  reference={"runtime_ms": 180_000, "edition": None})
    svc.community_bundles = lambda track_key: [bundle]
    svc.publish(key)
    return svc, c, key, video


def test_any_fact_can_be_edited(tmp_path):
    """"note credits starts after the end of the film", for a fact nobody had touched, on a third of the films."""
    svc, c, key, _ = _title(tmp_path)
    page = c.get(f"/api/ui/items/{key}").json()
    track = page["track"]
    assert [n["id"] for n in track["notes"]] == ["n1", "credits"] and track["reference"]["runtime_ms"] == 72_000
    track["notes"][0]["text"] = "The lighthouse is real, and still working."
    r = c.put(f"/api/ui/items/{key}/track", json=track, params={"rev": page["track_rev"]})
    assert r.status_code == 200, r.text
    again = c.get(f"/api/ui/items/{key}").json()["track"]
    assert [n["text"][:30] for n in again["notes"]] == ["The lighthouse is real, and st", "The credits thank Allen Greene"]
    assert c.put(f"/api/ui/items/{key}/track", json=again).status_code == 200  # and again


def test_a_pasted_fact_is_added_beside_them(tmp_path):
    svc, c, key, _ = _title(tmp_path)
    mine = {"id": "mine", "text": "The rock is a set.", "start_ms": 70_500, "duration_ms": 7000, "sources": PROOF}
    r = c.post(f"/api/ui/items/{key}/import", json={"text": json.dumps({"notes": [mine]}), "apply": True})
    assert r.status_code == 200 and r.json()["applied"], r.text


def test_a_time_after_the_film_is_still_refused(tmp_path, monkeypatch):
    svc, c, key, video = _title(tmp_path)
    monkeypatch.setattr("factrack.service.video_duration_ms", lambda v: 175_000)
    track = c.get(f"/api/ui/items/{key}").json()["track"]
    track["notes"][1]["start_ms"] = 170_000  # over the credits: the file is longer than its subtitles
    assert c.put(f"/api/ui/items/{key}/track", json=track).status_code == 200
    track["notes"][1]["start_ms"] = 300_000
    r = c.put(f"/api/ui/items/{key}/track", json=track)
    assert r.status_code == 400 and "after the end of the film" in r.text


def test_a_source_without_a_name_says_so(tmp_path):
    svc, c, key, _ = _title(tmp_path)
    mine = {"text": "The rock is a set.", "start_ms": 70_500, "sources": [dict(PROOF[0], name="")]}
    r = c.post(f"/api/ui/items/{key}/import", json={"text": json.dumps({"notes": [mine]})}).json()
    assert r["problems"][0]["why"].startswith("The source needs a name")
