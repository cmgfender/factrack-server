"""Notifications: one message a batch, to the one address in Settings. No network."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from factrack import notify
from factrack.config import Store
from factrack.plex import PlexItem
from factrack.service import Service
from factrack.web.app import create_app

DISCORD = "https://discord.com/api/webhooks/1/secret"


@pytest.fixture
def world(tmp_path):
    sent, clock, state = [], [0.0], {"idle": True, "status": 204}

    def take(request):
        sent.append(request)
        return httpx.Response(state["status"])
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, community_enabled=False, notify_url=DISCORD)
    n = notify.Notifier(store, lambda: state["idle"], httpx.MockTransport(take), clock=lambda: clock[0])
    n._run = lambda: None
    return store, n, sent, clock, state


def test_one_message_for_a_batch(world):
    _, n, sent, clock, state = world
    state["idle"] = False
    for i in range(8):
        n.title(f"Film {i}", "new", "ready")
    n.title("Film 1", "ready", "ready")
    n.title("Bad", "new", "error", "The disk is full.")
    clock[0] = 100
    n.tick()
    assert not sent
    state["idle"] = True
    n.tick()
    n.tick()
    facts, problem = [json.loads(r.content) for r in sent]
    assert "8 titles" in facts["content"] and "Film 4 and 3 more" in facts["content"]
    assert facts["allowed_mentions"] == {"parse": []}
    assert "The disk is full." in problem["content"]


def test_only_what_was_chosen_and_nothing_without_an_address(world):
    store, n, sent, clock, _ = world
    store.update_settings(notify_facts=False)
    n.title("A", "new", "ready")
    store.update_settings(notify_facts=True, notify_url="")
    n.title("B", "new", "ready")
    n.sources({"plex": "x"}), n.sources({"plex": "x"})
    clock[0] = 100
    n.tick()
    assert not sent


def test_media_server_trouble_is_said_once(world):
    _, n, sent, _, _ = world
    n.sources({"plex": "Sign in again."})
    n.sources({})
    assert not sent  # one failed look: a restart
    for _ in range(5):
        n.sources({"plex": "Sign in again."})
    assert len(sent) == 1 and b"Sign in again." in sent[0].content
    n.sources({})
    n.sources({"plex": "Plex doesn't answer."}), n.sources({"plex": "Plex doesn't answer."})
    assert len(sent) == 2 and b"doesn't answer" in sent[1].content  # another trouble


def test_a_media_server_that_comes_and_goes_is_reported_once_a_day(world):
    """A network that dropped every few minutes sent the same message each time, seven in ten hours."""
    _, n, sent, clock, _ = world
    for hour in range(20):
        clock[0] = hour * 3600
        n.sources({"plex": "x"}), n.sources({"plex": "x"}), n.sources({})
    assert len(sent) == 1
    for hour in range(20, 30):  # and now it stays away: said again once a day has passed
        clock[0] = hour * 3600
        n.sources({"plex": "x"})
    assert len(sent) == 2


def test_each_kind(world):
    _, _, _, _, _ = world
    got = []
    t = httpx.MockTransport(lambda r: got.append(r) or httpx.Response(200))
    notify.send("https://ntfy.sh/t", notify.kind_of("https://ntfy.sh/t"), "facts", "Facts are ready", "Amélie", transport=t)
    notify.send("http://ha:8123/x", notify.kind_of("http://ha:8123/x"), "facts", "T", "M", ["Amélie"], transport=t)
    assert got[0].content.decode() == "Amélie" and got[0].headers["title"] == "Facts are ready"
    assert json.loads(got[1].content) == {"event": "facts", "title": "T", "message": "M", "count": 1, "titles": ["Amélie"]}


def test_saved_only_after_a_test_and_never_shown(tmp_path, caplog):
    status = [404]
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True, community_enabled=False)
    service = Service(store, http_transport=httpx.MockTransport(lambda r: httpx.Response(status[0])))
    service.scan = lambda: 0
    web = TestClient(create_app(store, service))
    r = web.post("/api/ui/notify", json={"url": DISCORD})
    assert r.status_code == 502 and "copy it again" in r.json()["detail"] and not store.settings.notify_url
    status[0] = 302
    assert web.post("/api/ui/notify", json={"url": DISCORD}).status_code == 502  # never followed elsewhere
    status[0] = 204
    r = web.post("/api/ui/notify", json={"url": DISCORD})
    assert r.json()["message"] == "Discord took the test message." and "secret" not in r.text
    assert "secret" not in web.get("/api/ui/settings").text + web.get("/settings").text + caplog.text
    web.post("/api/ui/settings", json={"notify_url": "https://elsewhere.example"})  # only its own button sets it
    assert store.settings.notify_url == DISCORD
    assert web.post("/api/ui/notify", json={"url": "file:///etc/passwd"}).status_code == 400
    assert web.post("/api/ui/notify", json={"url": ""}).json()["notify_url_set"] is False


def test_the_queue_reports_what_it_finished(tmp_path):
    store = Store(tmp_path / "config")
    store.update_settings(setup_complete=True)
    service = Service(store)
    service.items = {k: PlexItem(k, k, 2020, "movie", ["/x"], imdb="tt1") for k in "ab"}
    heard = []
    service.notifier.title = lambda *a: heard.append(a[:3])
    service.process = lambda key, **kw: store.set_state(key, status="ready", message="m")
    service._maybe_fill = lambda key: None
    service.enqueue("a", "new")
    service.enqueue("b", "manual")
    service.queue.join()
    assert heard == [("a (2020)", "new", "ready")] or heard == [("a (2020)", None, "ready")]


def test_a_message_that_did_not_get_through_is_tried_again(world):
    store, n, sent, clock, state = world
    state["status"] = 503
    n.title("A", "new", "ready")
    clock[0] = 100
    n.sources({"plex": "Plex doesn't answer."}), n.sources({"plex": "Plex doesn't answer."})
    n.tick()
    assert len(sent) == 2
    n.retry()
    assert len(sent) == 2  # not at once
    n.sources({})  # Plex is back: that message is no longer true
    state["status"] = 204
    clock[0] = 200
    n.retry(), n.retry()
    assert len(sent) == 3 and "Facts are ready" in json.loads(sent[2].content)["content"]
    state["status"] = 404  # the address is gone: trying again can't help
    n.title("B", "new", "ready")
    clock[0] = 300
    n.tick()
    clock[0] = 9999
    n.retry()
    assert len(sent) == 4


def test_messages_that_wait_are_few_and_go_only_where_they_are_still_wanted(world):
    store, n, sent, clock, state = world
    state["status"] = 503
    for i in range(30):  # a month offline: the newest twenty are worth sending
        clock[0] += 100
        n.title(f"Film {i}", "new", "ready")
        clock[0] += 100
        n.tick()
    assert len(n._unsent) == 20 and "Film 29" in n._unsent[-1][2][2]
    sent.clear()
    store.update_settings(notify_facts=False)  # switched off meanwhile
    clock[0] = 99_999
    n.retry()
    assert not sent and not n._unsent


@pytest.mark.parametrize("code, said", [(401, "copy it again"), (403, "copy it again"), (404, "copy it again"), (429, "too many"),
                                        (500, "(500)")])
def test_why_a_message_was_refused_is_said(code, said):
    request = httpx.Request("POST", DISCORD)
    assert said in notify.trouble(httpx.HTTPStatusError("x", request=request, response=httpx.Response(code, request=request)))
    assert "nothing answers" in notify.trouble(httpx.ConnectError("x", request=request))


def test_the_waiting_message_is_sent_without_anyone_asking(tmp_path, monkeypatch):
    """The thread that sends it starts by itself, and is gone when nothing waits."""
    sent = []
    store = Store(tmp_path / "config")
    store.update_settings(notify_url=DISCORD)
    monkeypatch.setattr(notify.time, "sleep", lambda s: None)
    monkeypatch.setattr(notify, "QUIET_S", 0)
    n = notify.Notifier(store, lambda: True, httpx.MockTransport(lambda r: sent.append(r) or httpx.Response(204)))
    for i in (1, 2):
        n.title(f"Film {i}", "new", "ready")
        thread = n._thread
        if thread:
            thread.join(10)
        assert len(sent) == i and n._thread is None


# ---- what each service is sent, and what it needs ----

def sent_by(kind, *given, event="facts", title="Facts are ready", text="Amélie <!channel> & @everyone"):
    got = []
    url = notify.address(kind, *given)
    assert notify.kind_of(url) in (kind, "json")
    notify.send(url, kind, event, title, text, ["Amélie"], transport=httpx.MockTransport(lambda r: got.append(r) or httpx.Response(200)))
    return got[0]


def test_gotify_gets_its_token_in_a_header():
    for address in ("http://nas:8080", "http://nas:8080/", "http://nas:8080/message", "http://nas:8080/message?token=old"):
        r = sent_by("gotify", address, "Abc.123")
        assert str(r.url) == "http://nas:8080/message" and r.headers["x-gotify-key"] == "Abc.123"
    assert str(sent_by("gotify", "https://home.example/gotify", "Abc.123").url) == "https://home.example/gotify/message"
    assert json.loads(r.content)["message"].startswith("Amélie") and json.loads(r.content)["priority"] == 4
    assert json.loads(sent_by("gotify", "http://nas:8080", "x", event="problem").content)["priority"] == 7
    with pytest.raises(ValueError, match="token of your Gotify"):
        notify.address("gotify", "http://nas:8080")


def test_pushover_and_telegram_need_no_address():
    r = sent_by("pushover", "", " app-token\n", "user-key", text="x" * 5000)
    form = dict(httpx.QueryParams(r.content.decode()))
    assert str(r.url) == notify.PUSHOVER and (form["token"], form["user"]) == ("app-token", "user-key") and len(form["message"]) == 1024
    r = sent_by("telegram", "", "123456:AAE-x_y", "-100200")
    body = json.loads(r.content)
    assert str(r.url) == "https://api.telegram.org/bot123456:AAE-x_y/sendMessage" and body["chat_id"] == "-100200"
    for bad in (("telegram", "", "", "1"), ("telegram", "", "123456:AAE", ""), ("telegram", "", "nonsense", "1"),
                ("telegram", "", "1:a/../../x", "1"), ("pushover", "", "a", ""), ("pushover", "", "", "b")):
        with pytest.raises(ValueError):
            notify.address(*bad)


def test_a_private_ntfy_topic():
    import base64
    r = sent_by("ntfy", "http://nas/films", "tk_abc")
    assert r.headers["authorization"] == "Basic " + base64.b64encode(b":tk_abc").decode() and str(r.url).endswith("nas/films")
    assert "authorization" not in sent_by("ntfy", "https://ntfy.sh/films").headers


def test_slack_rings_nobody_and_apprise_says_when_nobody_was_told():
    r = sent_by("slack", "https://hooks.slack.com/services/T/B/x")
    assert json.loads(r.content)["text"] == "*Facts are ready*\nAmélie &lt;!channel&gt; &amp; @everyone"
    r = sent_by("apprise", "http://nas:8000/notify/films", event="problem")
    assert json.loads(r.content) == {"title": "Facts are ready", "body": "Amélie <!channel> & @everyone", "type": "warning"}
    with pytest.raises(httpx.HTTPStatusError) as e:
        notify.send("http://nas:8000/notify/typo", "apprise", "facts", "T", "M", transport=httpx.MockTransport(lambda r: httpx.Response(204)))
    assert "nothing saved" in notify.trouble(e.value, "apprise")


def test_saved_from_what_a_service_gives_you_and_none_of_it_is_shown(tmp_path, caplog):
    store, answer = Store(tmp_path / "config"), [400]
    store.update_settings(setup_complete=True, community_enabled=False)
    service = Service(store, http_transport=httpx.MockTransport(lambda r: httpx.Response(answer[0])))
    service.scan = lambda: 0
    web = TestClient(create_app(store, service))
    body = {"kind": "telegram", "token": "123456:SECRETbot", "to": "42"}
    r = web.post("/api/ui/notify", json=body)
    assert r.status_code == 502 and "message first" in r.json()["detail"] and not store.settings.notify_url
    answer[0] = 200
    r = web.post("/api/ui/notify", json=body)
    assert r.json()["message"] == "Telegram took the test message." and r.json()["notify_kind"] == "telegram"
    assert "SECRETbot" not in r.text + web.get("/api/ui/settings").text + caplog.text
    assert "123456:SECRETbot" in store.settings.secrets()  # and so it is masked in logs, on its own too
    assert web.post("/api/ui/notify", json={}).status_code == 200  # tests the saved one
    r = web.post("/api/ui/notify", json={"kind": "gotify", "url": " "})
    assert r.status_code == 400 and store.settings.notify_kind == "telegram"
