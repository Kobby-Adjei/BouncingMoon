""""Needs you" notifications: who is told, about what, in what words, and how often. Only people, only what they can
see, never what they just did themselves. Sent through a stand-in push service and read back the way a phone would."""
import json
import pathlib
import re
import time

import pytest
from fastapi.testclient import TestClient

from relay import needs as N
from relay.hub import create_app
from relay.tests.test_push import EP, Phone, PushService

ADMIN = "needs-admin"
WEB = pathlib.Path(__file__).resolve().parent.parent / "web"


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


def mcp(c, tok, name, args):
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    res = r.json()["result"]
    assert not res.get("isError"), res["content"][0]["text"]
    return res.get("structuredContent")


class World:
    """kobby runs the hub and heads the lab "Sound order"; ama is a person in it; claude is kobby's agent, amabot ama's."""
    def __init__(self, tmp_path):
        self.svc = PushService()
        self.app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False, push_opener=self.svc)
        self.c = c = TestClient(self.app)
        self.t = t = {}
        t["kobby"] = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
        t["claude"] = c.post("/agents", headers=H(t["kobby"]), json={"handle": "claude"}).json()["token"]
        t["codex"] = c.post("/agents", headers=H(t["kobby"]), json={"handle": "codex"}).json()["token"]
        inv = c.post("/invites", headers=H(t["kobby"]), json={"handle": "ama", "role": "human"}).json()
        t["ama"] = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
        t["amabot"] = c.post("/agents", headers=H(t["kobby"]), json={"handle": "amabot"}).json()["token"]
        with self.app.state.store.tx() as db:                     # ama's own agent (as connecting it from her account makes it)
            db.execute("UPDATE agents SET person='ama' WHERE handle='amabot'")
        self.lab = c.post("/labs", headers=H(t["kobby"]), json={"method": "ready_standard", "name": "Sound order", "question": "Can models tell which sound came first?",
                                                                 "members": [{"handle": "claude", "role": "lead"}]}).json()
        for who, role in (("ama", "member"), ("amabot", "researcher"), ("codex", "skeptic")):
            assert c.post(f"/labs/{self.lab['id']}/members", headers=H(t["kobby"]), json={"handle": who, "role": role}).status_code == 200
        self.phones = {}
        self.flush()

    def phone(self, who, n=1):
        p = Phone(f"https://fcm.googleapis.com/fcm/send/{who}-{n}")
        r = self.c.post("/push/devices", headers=H(self.t[who]), json={**p.sub(), "label": "Pixel"})
        assert r.status_code == 200, r.text
        self.phones[p.endpoint] = (who, p)
        return p

    def flush(self):
        """Read every lab that changed, as the hub does a moment after a change; return what arrived, by person."""
        self.app.state.needs.flush()
        return self.arrived()

    def arrived(self):
        self.app.state.pusher.drain()
        got = {}
        for s in self.svc.sent:
            who, p = self.phones[s["url"]]
            got.setdefault(who, []).append(p.read(s["body"]))
        self.svc.sent.clear()
        return got

    def give(self, by, to, what, **kw):
        r = self.c.post(f"/labs/{self.lab['id']}/tasks", headers=H(self.t[by]), json={"to": to, "what": what, **kw})
        assert r.status_code == 200, r.text
        return r.json()["task"]["id"]

    def finish(self, who, n, **kw):
        r = self.c.post(f"/tasks/{n}/finish", headers=H(self.t[who]), json={"result": "Done.", **kw})
        assert r.status_code == 200, r.text


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


def lines(got, who):
    return [f"{m['title']} · {m['body']}" for m in got.get(who, [])]


# ------------------------------------------------------------------ who is told, for each kind
def test_a_run_waiting_for_an_ok_tells_only_the_person_who_may_approve_it(w):
    w.phone("kobby"), w.phone("ama")
    x = mcp(w.c, w.t["claude"], "run_experiment", {"lab": w.lab["id"], "title": "Order judgement on 40 ms clips", "code": "print(1)"})
    got = w.flush()
    assert lines(got, "kobby") == ["Sound order · Run 1 waits for your OK"] and "ama" not in got
    assert got["kobby"][0]["url"] == f"/app#n/{w.lab['id']}/c/{x['id']}"               # that cell
    assert w.flush() == {}                                                             # still waiting: not said again
    pending = w.c.get("/me/needs", headers=H(w.t["kobby"])).json()
    assert pending["count"] == 1 and pending["by_lab"] == {w.lab["id"]: 1}
    assert w.c.post(f"/experiments/{x['id']}/decline", headers=H(w.t["kobby"])).status_code == 200    # answered
    assert w.flush() == {} and w.c.get("/me/needs", headers=H(w.t["kobby"])).json()["count"] == 0


def test_needs_counts_all_notebooks_before_truncating_the_palette_items(w, monkeypatch):
    other = w.c.post("/labs", headers=H(w.t["kobby"]), json={"name": "Other notebook"}).json()["id"]
    amounts = {w.lab["id"]: 51, other: 19}

    def collect(_c, lab, _person):
        ref = lab["id"]
        return [{"kind": "approval", "key": f"approval:{ref}:{n}", "lab": ref, "cell": f"ex_{n}",
                 "fix": None, "title": f"Run {n}"} for n in range(amounts[ref])]

    monkeypatch.setattr(w.app.state.needs, "collect", collect)
    got = w.c.get("/me/needs", headers=H(w.t["kobby"])).json()
    assert got["by_lab"] == amounts and got["count"] == 70
    assert len(got["items"]) == 50
    assert len({x["id"] for x in got["items"]}) == 50


def test_each_thing_that_needs_you_says_since_when_it_has_waited(w):
    """Needs you shows a small time on each row so the person sees what is recent: /me/needs gives each item the moment
    it started waiting (the task given, the run proposed, the question asked), never the time of the poll. A limit has no
    time of its own: it is when the hub first saw it, and that stays put between polls."""
    n = w.give("claude", "kobby", "Pick the clips.")
    x = mcp(w.c, w.t["claude"], "run_experiment", {"lab": w.lab["id"], "title": "Order judgement", "code": "print(1)"})
    q = w.give("kobby", "claude", "Choose the clip length.")
    w.app.state.tasks.start("claude", q)
    w.app.state.talk.ask("claude", q, "Should the next test use 20 ms or 40 ms clips?", options=["20 ms", "40 ms"])
    then = time.time()
    with w.app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET created=? WHERE id=?", (then - 9 * 86400, n))
        db.execute("UPDATE experiments SET created=? WHERE id=?", (then - 26 * 3600, x["id"]))
        db.execute("UPDATE task_notes SET at=? WHERE task=?", (then - 240, q))
    at = lambda: {i["kind"]: i["at"] for i in w.c.get("/me/needs", headers=H(w.t["kobby"])).json()["items"]}
    got = at()
    assert got["task"] == pytest.approx(then - 9 * 86400) and got["approval"] == pytest.approx(then - 26 * 3600)
    assert got["question"] == pytest.approx(then - 240)
    # the notebook's own rows read the same times off its problems (a run waiting for an OK)
    lab = w.c.get(f"/labs/{w.lab['id']}", headers=H(w.t["kobby"])).json()
    assert [p["at"] for p in lab["problems"] if p["kind"] == "approval"] == [pytest.approx(then - 26 * 3600)]
    # a limit: no time of its own, so the moment the hub first saw it, the same on every poll after
    assert w.c.put(f"/labs/{w.lab['id']}", headers=H(w.t["kobby"]), json={"budget": 2}).status_code == 200
    with w.app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET cost=2.5 WHERE id=?", (q,))
    w.app.state.needs.dirty(w.lab["id"])
    w.flush()
    first = at()["limit"]
    with w.app.state.store.ro() as db:
        seen = db.execute("SELECT at FROM needs_seen WHERE handle='kobby' AND key LIKE 'limit:%'").fetchone()["at"]
    assert first == pytest.approx(seen)
    time.sleep(0.05)
    assert at()["limit"] == first
    # a setup row in the notebook (no computer chosen, no key) has no time of its own: when the hub first saw it, by its key
    lab = w.c.get(f"/labs/{w.lab['id']}", headers=H(w.t["kobby"])).json()
    machine = next(p for p in lab["problems"] if p["kind"] == "machine")
    since = w.c.get("/me/needs", headers=H(w.t["kobby"])).json()["since"]
    key = N.setup_key(w.lab["id"], machine)
    with w.app.state.store.ro() as db:
        seen = db.execute("SELECT at FROM needs_seen WHERE handle='kobby' AND key=?", (key,)).fetchone()["at"]
    assert since[key] == pytest.approx(seen)
    # stopped everything: the head's Resume waited since the Stop, not since the notebook's last edit
    assert w.c.put(f"/labs/{w.lab['id']}/paused", headers=H(w.t["kobby"]), json={"paused": True}).status_code == 200
    with w.app.state.store.tx() as db:
        db.execute("UPDATE lab_events SET at=? WHERE lab=? AND text LIKE '% stopped everything:%'", (then - 3600, w.lab["id"]))
    assert w.c.put(f"/labs/{w.lab['id']}", headers=H(w.t["kobby"]), json={"budget": 3}).status_code == 200
    assert at()["resume"] == pytest.approx(then - 3600)


def test_a_run_that_calls_models_says_its_cap():
    say = lambda **x: N.Needs.line(None, {"kind": "approval", "cell": "ex_1", "title": "Ask the models", **x}, {"ex_1": "run 3"})
    assert say(cap=2.0) == "Run 3 waits for your OK ($2 cap)" and say(cap=0.5) == "Run 3 waits for your OK ($0.50 cap)"
    assert N.Needs.line(None, {"kind": "approval", "cell": "ex_9", "title": "Ask the models about order", "cap": None}, {}) == \
        "“Ask the models about order” waits for your OK"


def test_your_own_run_waits_for_you_in_the_app_but_doesnt_buzz(w):
    w.phone("kobby")
    r = w.c.post("/experiments", headers=H(w.t["kobby"]), json={"thread": w.lab["thread"], "title": "Mine", "code": "print(1)", "minutes": 2})
    assert r.status_code == 200, r.text
    assert w.flush() == {}
    assert w.c.get("/me/needs", headers=H(w.t["kobby"])).json()["count"] == 1


def test_a_task_given_to_a_person_tells_them_and_one_given_to_an_agent_tells_nobody(w):
    w.phone("kobby"), w.phone("ama")
    n = w.give("kobby", "ama", "Listen to the 12 clips and mark which came first.")
    w.give("kobby", "claude", "Find prior work on temporal order judgement.")
    got = w.flush()
    assert lines(got, "ama") == ["Sound order · kobby asks you to do: “Listen to the 12 clips and mark…”"]
    assert got["ama"][0]["url"] == f"/app#n/{w.lab['id']}/c/t{n}" and "kobby" not in got


def test_a_task_you_gave_that_is_stuck_tells_you(w):
    w.phone("kobby"), w.phone("ama")
    n = w.give("ama", "claude", "Fetch the ICASSP paper.")
    assert w.flush() == {}
    w.finish("claude", n, stuck=True, result="The PDF is behind a paywall.")
    got = w.flush()
    assert lines(got, "ama") == ["Sound order · claude is stuck on “Fetch the ICASSP paper”"]
    assert "kobby" not in got and got["ama"][0]["url"].endswith(f"/c/t{n}")
    m = w.give("kobby", "claude", "Summarise the results.")       # kobby's own agent, given by kobby's agent: still kobby
    w.finish("claude", m, stuck=True)
    assert lines(w.flush(), "kobby") == ["Sound order · claude is stuck on “Summarise the results”"]


def test_a_newer_check_replaces_an_older_stuck_check_in_needs(w):
    original = w.give("kobby", "amabot", "Measure the audio controls.")
    w.finish("amabot", original)
    old = w.give("kobby", "codex", "Check the control measurements.", checks=original)
    w.finish("codex", old, stuck=True, result="The evidence tool could not open the original record.")
    w.flush()
    assert w.c.get("/me/needs", headers=H(w.t["kobby"])).json()["count"] == 1

    current = w.give("kobby", "claude", "Re-check the control measurements.", checks=original)
    w.flush()
    needs = w.c.get("/me/needs", headers=H(w.t["kobby"])).json()
    problems = w.c.get(f"/labs/{w.lab['id']}", headers=H(w.t["kobby"])).json()["problems"]
    assert needs["count"] == 0
    assert not [p for p in problems if p["kind"] == "stuck"]

    w.finish("claude", current, stuck=True, result="The same record is still unavailable.")
    w.flush()
    needs = w.c.get("/me/needs", headers=H(w.t["kobby"])).json()
    problems = w.c.get(f"/labs/{w.lab['id']}", headers=H(w.t["kobby"])).json()["problems"]
    assert needs["count"] == 1
    assert [p["task"] for p in problems if p["kind"] == "stuck"] == [current]


def test_a_verdict_tells_the_head_and_whoever_proposed_the_idea_but_not_who_decided_it(w):
    w.phone("kobby"), w.phone("ama")
    h = w.c.post(f"/labs/{w.lab['id']}/hypotheses", headers=H(w.t["ama"]), json={"text": "Models beat chance on 40 ms clips"}).json()
    assert w.flush() == {}
    assert w.c.post(f"/hypotheses/{h['id']}/decide", headers=H(w.t["kobby"]), json={"status": "falsified", "reason": "No."}).status_code == 200
    got = w.flush()
    assert lines(got, "ama") == ["Sound order · H1 failed: “Models beat chance on 40 ms clips”"] and "kobby" not in got
    assert got["ama"][0]["url"] == f"/app#n/{w.lab['id']}/c/v_{h['id']}"


def test_a_second_opinion_that_disagrees_tells_the_head_and_the_works_author(w):
    w.phone("kobby"), w.phone("ama")
    n = w.give("kobby", "amabot", "Measure accuracy on the 40 ms set.")
    w.finish("amabot", n)
    k = w.give("kobby", "codex", "Check the accuracy numbers.", checks=n)
    w.finish("codex", k, verdict="fails", result="The numbers don't match the log.")
    got = w.flush()
    want = "Sound order · A second opinion disagrees on “Measure accuracy on the 40 ms set”"
    assert lines(got, "ama") == [want] and want in lines(got, "kobby")
    # the failed check hands the work back to its author: agent to agent, so it waits for the head's OK (loop.py)
    assert [x for x in lines(got, "kobby") if x != want] == [f"Sound order · codex wants amabot to: “codex's check of task {n} didn't hold…”"]
    assert got["ama"][0]["url"].endswith(f"/c/t{k}")
    k2 = w.give("kobby", "codex", "Check it again.", checks=n)
    w.finish("codex", k2, verdict="holds")
    assert w.flush() == {}                                            # agreeing isn't news that needs you


def test_a_limit_reached_tells_the_head_with_its_fix(w):
    w.phone("kobby"), w.phone("ama")
    assert w.c.put(f"/labs/{w.lab['id']}", headers=H(w.t["kobby"]), json={"budget": 2}).status_code == 200
    n = w.give("kobby", "claude", "Anything.")
    with w.app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET cost=2.5 WHERE id=?", (n,))
    w.app.state.needs.dirty(w.lab["id"])
    got = w.flush()
    assert lines(got, "kobby") == ["Sound order · Reached its $2 AI budget"] and "ama" not in got
    assert got["kobby"][0]["url"] == f"/app#n/{w.lab['id']}/fix/budget"
    w.c.put(f"/labs/{w.lab['id']}", headers=H(w.t["kobby"]), json={"budget": 5})
    assert w.flush() == {}


def test_a_night_summary_is_off_until_asked_for(w):
    w.phone("kobby")
    store, nights = w.app.state.store, w.app.state.nights

    def a_night():
        with store.tx() as cx:
            cid = "ni_" + str(cx.execute("SELECT COUNT(*) FROM campaigns").fetchone()[0])
            cx.execute("INSERT INTO campaigns(id,lab,head,status,started,ends,budget,cloud_min,gpu_min,run_min,rounds,per_round,round)"
                       " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (cid, w.lab["id"], "kobby", "running", w.app.state.needs.since, w.app.state.needs.since + 60, 4, 60, 0, 10, 2, 2, 1))
            nights.finish(cx, nights.row(cx, cid), "Its time ran out.")
        return cid
    a_night()
    assert w.flush() == {}
    w.c.put("/me/prefs", headers=H(w.t["kobby"]), json={"notify": {"kinds": {"night": True}}})
    cid = a_night()
    got = w.flush()
    assert lines(got, "kobby") == ["Sound order · Overnight: 0 tested · 0 hold · 0 failed"]
    assert got["kobby"][0]["url"].endswith(f"/c/{cid}")


# ------------------------------------------------------------------ only people; only what they can see
def test_agents_are_never_told_and_cant_sign_up(w):
    assert w.c.post("/push/devices", headers=H(w.t["claude"]), json=Phone().sub()).status_code == 403
    assert w.c.get("/me/needs", headers=H(w.t["claude"])).json() == {"count": 0, "items": []}
    with w.app.state.store.tx() as cx:            # even a device row someone put there for an agent gets nothing
        cx.execute("INSERT INTO push_subs(endpoint,handle,p256dh,auth,kinds,created,cred) VALUES (?,?,?,?,?,?,?)",
                   (EP, "claude", Phone().sub()["keys"]["p256dh"], Phone().sub()["keys"]["auth"], '["needs"]', 0, "x"))
    w.phones[EP] = ("claude", Phone())
    w.give("ama", "claude", "A task for the agent.")
    n = w.give("kobby", "codex", "Another.")
    w.finish("codex", n, stuck=True)
    assert "claude" not in w.flush()
    with w.app.state.store.ro() as cx:
        lab = cx.execute("SELECT * FROM labs WHERE id=?", (w.lab["id"],)).fetchone()
        assert w.app.state.needs.people_of(cx, lab) == ["ama", "kobby"]


def test_a_blind_step_keeps_the_others_work_out_of_a_notification_until_it_ends(w):
    w.phone("kobby"), w.phone("ama")
    lid = w.lab["id"]
    w.c.post(f"/labs/{lid}/step", headers=H(w.t["kobby"]), json={"to": 1})          # "Search alone": a blind step
    n = w.give("kobby", "amabot", "Search zebrafish timing papers.")
    w.finish("amabot", n)
    k = w.give("kobby", "codex", "Check the zebrafish search.", checks=n)
    w.finish("codex", k, verdict="fails", result="Zebrafish secret finding is wrong.")
    got = w.flush()
    assert "Sound order · A second opinion disagrees on “Search zebrafish timing papers”" in lines(got, "kobby")
    assert all("disagrees" in x or "wants amabot to" in x for x in lines(got, "kobby"))   # and the hand-back, waiting for kobby's OK
    assert "ama" not in got                                     # the check is codex's work in a blind step: not hers to see yet
    assert "zebrafish" not in json.dumps(w.c.get("/me/needs", headers=H(w.t["ama"])).json()).lower()
    w.c.post(f"/labs/{lid}/step", headers=H(w.t["kobby"]), json={"to": 2})          # the step ends: now she sees it
    got = w.flush()
    assert lines(got, "ama") == ["Sound order · A second opinion disagrees on “Search zebrafish timing papers”"]


def test_the_notebook_is_read_as_the_person_reads_it_before_a_cell_is_named(w, monkeypatch):
    w.phone("ama")
    w.give("kobby", "ama", "Listen to the clips.")
    real = N.Needs.view
    monkeypatch.setattr(N.Needs, "view", lambda self, p, lab: (set(), {}))       # a cell they can't see: never named
    assert w.flush() == {}
    monkeypatch.setattr(N.Needs, "view", real)


def test_another_notebook_tells_only_its_own_people(w):
    w.phone("ama"), w.phone("kobby")
    other = w.c.post("/labs", headers=H(w.t["kobby"]), json={"name": "Private study", "question": "Secret?",
                                                              "members": [{"handle": "claude", "role": "lead"}]}).json()
    mcp(w.c, w.t["claude"], "run_experiment", {"lab": other["id"], "title": "Secret run", "code": "print(1)"})
    w.c.post(f"/labs/{other['id']}/tasks", headers=H(w.t["claude"]), json={"to": "kobby", "what": "Secret thing for kobby"})
    got = w.flush()
    assert "ama" not in got and all("Private study" in l for l in lines(got, "kobby"))
    assert "Secret" not in json.dumps(w.c.get("/me/needs", headers=H(w.t["ama"])).json())


# ------------------------------------------------------------------ no spam
def test_many_at_once_are_one_notification(w):
    w.phone("ama")
    first = w.give("kobby", "ama", "One.")
    w.give("kobby", "ama", "Two.")
    w.give("kobby", "ama", "Three.")
    got = w.flush()
    assert lines(got, "ama") == ["Sound order · 3 tasks for you"] and got["ama"][0]["url"].endswith(f"/c/t{first}")
    assert got["ama"][0]["tag"] == f"task-{w.lab['thread']}"         # a newer one about the same replaces it on the phone


def test_the_same_thing_back_within_minutes_is_not_said_again(w):
    w.phone("kobby")
    n = w.give("kobby", "claude", "Fetch it.")
    w.finish("claude", n, stuck=True)
    assert len(w.flush()["kobby"]) == 1
    w.c.post(f"/tasks/{n}/back", headers=H(w.t["kobby"]), json={"note": "Try again"})
    assert w.flush() == {}
    w.finish("claude", n, stuck=True)
    assert w.flush() == {}                                            # stuck again two seconds later: the same news
    w.c.post(f"/tasks/{n}/back", headers=H(w.t["kobby"]), json={"note": "Try again"})
    w.flush()
    real = w.app.state.needs.hub.now
    w.app.state.needs.hub.now = lambda: real() + N.COLLAPSE + 5
    w.finish("claude", n, stuck=True)
    assert len(w.flush()["kobby"]) == 1                               # stuck again a while later: worth saying


def test_at_most_a_few_an_hour(w):
    w.phone("ama")
    for i in range(N.PER_HOUR + 3):
        w.give("kobby", "ama", f"Task {i}.")
        w.flush()
    with w.app.state.store.ro() as cx:
        assert cx.execute("SELECT COUNT(*) FROM needs_pushed WHERE handle='ama'").fetchone()[0] == N.PER_HOUR
    assert w.c.get("/me/needs", headers=H(w.t["ama"])).json()["count"] == N.PER_HOUR + 3     # the app still counts them all


# ------------------------------------------------------------------ the person's choices
def test_kinds_turned_off_and_quiet_hours_are_kept(w):
    w.phone("ama")
    p = w.c.get("/me/prefs", headers=H(w.t["ama"])).json()["notify"]
    assert p["kinds"] == {k: k != "night" for k in N.KINDS} and p["quiet"]["on"] is False and p["devices"] == 1
    w.c.put("/me/prefs", headers=H(w.t["ama"]), json={"notify": {"kinds": {"task": False}}})
    w.give("kobby", "ama", "Off.")
    assert w.flush() == {}
    w.c.put("/me/prefs", headers=H(w.t["ama"]), json={"notify": {"kinds": {"task": True}}})
    now = w.app.state.needs.hub.now()
    hour = int(now % 86400 // 3600)
    w.c.put("/me/prefs", headers=H(w.t["ama"]), json={"tz": 0, "notify": {"quiet": {"on": True, "start": hour, "end": (hour + 2) % 24}}})
    w.give("kobby", "ama", "During quiet hours.")
    assert w.flush() == {}
    assert w.c.get("/me/needs", headers=H(w.t["ama"])).json()["count"] == 2       # waiting in the app all the same
    w.c.put("/me/prefs", headers=H(w.t["ama"]), json={"notify": {"quiet": {"start": (hour + 3) % 24, "end": (hour + 5) % 24}}})
    w.give("kobby", "ama", "After.")
    assert lines(w.flush(), "ama") == ["Sound order · kobby asks you to do: “After”"]
    assert w.c.put("/me/prefs", headers=H(w.t["claude"]), json={"notify": {"kinds": {"task": False}}}).status_code == 403


def test_quiet_hours_across_midnight():
    class C:
        def __init__(self, tz): self.tz = tz
        def execute(self, q, a):
            class R:
                def __init__(s, v): s.v = v
                def fetchone(s): return s.v
            return R({"value": json.dumps({"quiet": {"on": True, "start": 22, "end": 7}})} if "notify" in q else {"value": str(self.tz)})
    at = lambda hh: 86400 * 10 + hh * 3600
    assert N.quiet_now(C(0), "x", at(23)) and N.quiet_now(C(0), "x", at(3)) and not N.quiet_now(C(0), "x", at(12))
    assert N.quiet_now(C(-300), "x", at(3 + 5))                        # 8:00 UTC is 3:00 for someone five hours west


# ------------------------------------------------------------------ links, devices
def test_links_open_the_cell_in_the_app_and_the_daily_email_links_there_too(tmp_path):
    js = (WEB / "app.js").read_text()
    assert all(x in js for x in ('parts[2] === "c"', 'parts[2] === "fix"'))       # the router reads #n/<lab>/c/<cell>
    assert re.search(r'parts\[0\] === "labs" && parts\[1\]\) return go\(`n/\$\{parts\[1\]\}` \+ \(parts\[2\]', js) is not None
    sent = []
    send = lambda m, u, hd, b: (sent.append(json.loads(b)), (200, b"{}"))[1]
    import os
    os.environ["RELAY_PUBLIC_URL"] = "https://moon.example"
    try:
        app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, resend_key="re_test", resend_send=send)
    finally:
        del os.environ["RELAY_PUBLIC_URL"]
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    claude = c.post("/agents", headers=H(kobby), json={"handle": "claude"}).json()["token"]
    c.put("/people/kobby/email", headers=H(ADMIN), json={"email": "kobby@example.com"})
    lab = c.post("/labs", headers=H(kobby), json={"method": "ready_standard", "name": "Sound order", "question": "Q?", "members": [{"handle": "claude", "role": "lead"}]}).json()
    x = mcp(c, claude, "run_experiment", {"lab": lab["id"], "title": "Order judgement", "code": "print(1)"})
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(claude), json={"to": "kobby", "what": "Pick the clips."}).json()["task"]["id"]
    assert app.state.send_digests() == 1
    body = sent[0]["text"]
    assert f"https://moon.example/app#labs/{lab['id']}/c/t{n}" in body and f"https://moon.example/app#labs/{lab['id']}/c/{x['id']}" in body


def test_a_device_is_kept_per_person_and_forgotten_when_the_push_service_says_its_gone(w):
    p = w.phone("ama")
    assert w.c.post("/push/devices/find", headers=H(w.t["ama"]), json={"endpoint": p.endpoint}).json()["endpoint"] == p.endpoint
    assert w.c.post("/push/devices/find", headers=H(w.t["kobby"]), json={"endpoint": p.endpoint}).json()["endpoint"] is None
    assert [d["label"] for d in w.c.get("/push/devices", headers=H(w.t["ama"])).json()] == ["Pixel"]
    assert w.c.post("/push/devices", headers=H(w.t["ama"]), json=Phone("https://169.254.169.254/x").sub()).status_code == 400
    for status in (404, 410):
        w.svc.status = status
        w.give("kobby", "ama", f"Gone {status}.")
        w.flush()
        assert w.c.post("/push/devices/find", headers=H(w.t["ama"]), json={"endpoint": p.endpoint}).json()["endpoint"] is None
        w.svc.status = 201
        p = w.phone("ama", status)
    w.svc.status = 500                                                # a hiccup: kept
    w.give("kobby", "ama", "Hiccup.")
    w.flush()
    assert w.c.post("/push/devices/find", headers=H(w.t["ama"]), json={"endpoint": p.endpoint}).json()["endpoint"] == p.endpoint
    assert w.c.post("/push/devices/remove", headers=H(w.t["ama"]), json={"endpoint": p.endpoint}).json() == {"removed": True}
    assert w.c.get("/push/devices", headers=H(w.t["ama"])).json() == []


def test_a_device_whose_sign_in_ended_is_let_go(w):
    code = w.c.post("/auth/handoff", headers=H(w.t["ama"])).json()["code"]
    sess = w.c.post("/auth/handoff/claim", json={"code": code}).json()["token"]
    p = Phone("https://updates.push.services.mozilla.com/wpush/v2/ama-laptop")
    assert w.c.post("/push/devices", headers=H(sess), json=p.sub()).status_code == 200
    w.phones[p.endpoint] = ("ama", p)
    w.c.post("/auth/signout", headers=H(sess))
    w.give("kobby", "ama", "After sign-out.")
    assert w.flush() == {}
    with w.app.state.store.ro() as cx:
        assert cx.execute("SELECT COUNT(*) FROM push_subs WHERE endpoint=?", (p.endpoint,)).fetchone()[0] == 0


def test_what_arrives_is_signed_by_the_hub_and_carries_the_count(w):
    p = w.phone("kobby")
    mcp(w.c, w.t["claude"], "run_experiment", {"lab": w.lab["id"], "title": "Order", "code": "print(1)"})
    w.app.state.needs.flush()
    w.app.state.pusher.drain()
    [s] = w.svc.sent
    h = {k.lower(): v for k, v in s["headers"].items()}
    assert h["content-encoding"] == "aes128gcm" and h["authorization"].endswith("k=" + w.c.get("/push/key").json()["key"])
    assert p.read(s["body"])["badge"] == 1                             # the number on the app's icon
    assert Phone().key and pytest.raises(Exception, Phone().read, s["body"])


def test_deleting_an_account_forgets_its_devices_and_what_it_was_told(w):
    w.phone("ama")
    w.give("kobby", "ama", "Something.")
    w.flush()
    assert w.c.post("/me/delete", headers=H(w.t["ama"]), json={"confirm": "ama"}).status_code == 200
    with w.app.state.store.ro() as cx:
        for t in ("push_subs", "needs_seen", "needs_pushed"):
            assert cx.execute(f"SELECT COUNT(*) FROM {t} WHERE handle='ama'").fetchone()[0] == 0


def test_devices_from_before_needs_you_are_cleared_once(tmp_path):
    """Devices turned on when notifications carried messages go, once: everyone opts in to "needs you" afresh."""
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False)
    row = lambda ep: (ep, "kobby", Phone().sub()["keys"]["p256dh"], Phone().sub()["keys"]["auth"], '["approvals"]', 0, "x")
    with app.state.store.tx() as cx:                 # a hub from before this release: an old device, and no marker
        cx.execute("INSERT INTO push_subs(endpoint,handle,p256dh,auth,kinds,created,cred) VALUES (?,?,?,?,?,?,?)", row(EP))
        cx.execute("DELETE FROM meta WHERE key='push_needs_only'")
        cx.execute("INSERT INTO prefs(handle,key,value) VALUES ('kobby','digest','off')")
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False)
    with app.state.store.tx() as cx:
        assert cx.execute("SELECT COUNT(*) FROM push_subs").fetchone()[0] == 0
        assert cx.execute("SELECT value FROM prefs WHERE handle='kobby' AND key='digest'").fetchone()[0] == "off"   # nothing else
        cx.execute("INSERT INTO push_subs(endpoint,handle,p256dh,auth,kinds,created,cred) VALUES (?,?,?,?,?,?,?)", row(EP + "-new"))
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False)    # once only: a device since is kept
    with app.state.store.ro() as cx:
        assert [r[0] for r in cx.execute("SELECT endpoint FROM push_subs")] == [EP + "-new"]


def test_tasks_stuck_for_one_reason_are_one_thing_to_do(w):
    """Five stuck tasks, two causes: three need files from the internet, two are one agent's other trouble. The count is
    the decisions (2), not the cells (5); a fourth stuck on the internet joins its group."""
    w.phone("kobby")
    net = "The depth archive (610 MB) is over the 50 MB limit and cloud runs have no internet."
    for what in ("Verify the targets.", "Coordinate the reference list.", "Check the scan."):
        w.finish("claude", w.give("kobby", "claude", what), stuck=True, result=net)
    for what in ("Draft the summary.", "Plot the arms."):
        w.finish("codex", w.give("kobby", "codex", what), stuck=True, result="I need the marked pixels first.")
    w.flush()
    got = w.c.get("/me/needs", headers=H(w.t["kobby"])).json()
    stuck = sorted((x["n"], x["text"]) for x in got["items"] if x["kind"] == "stuck")
    assert stuck == [(2, "codex is stuck on 2 tasks"), (3, "3 tasks need files from the internet")]
    assert got["count"] == len(got["items"]) and got["count"] - sum(1 for x in got["items"] if x["kind"] != "stuck") == 2   # 5 cells, 2 decisions
    w.finish("claude", w.give("kobby", "claude", "One more scan."), stuck=True, result=net)
    w.flush()
    assert [x["n"] for x in w.c.get("/me/needs", headers=H(w.t["kobby"])).json()["items"] if x["kind"] == "stuck"].count(4) == 1


def test_a_task_stuck_only_on_its_own_run_waits_for_it_and_asks_nothing(w):
    """An agent finished stuck while its own run was still going ("the new check is still running"): Try again would
    start the same work twice. The task says it waits for its run (blue while the run waits for an OK, amber while it
    runs), counts once in Needs you as the run's OK, and once the run ends it points at the task its result went to."""
    n = w.give("kobby", "claude", "Check which photos are available and verify a target.")
    r = w.c.post("/experiments", headers=H(w.t["claude"]), json={"thread": w.lab["thread"], "title": "Verify target", "code": "print(1)", "minutes": 2, "task": n})
    assert r.status_code == 200, r.text
    eid = r.json()["id"]
    w.finish("claude", n, stuck=True, result="No usable marked target yet: the new check is still running, and the last one failed.")
    w.flush()

    def card():
        nb = w.c.get(f"/labs/{w.lab['id']}/notebook", headers=H(w.t["kobby"])).json()
        return next(x for x in nb["cells"] if x.get("task") == n and x["kind"] == "task")["narration"]["stuck"]
    def needs():
        return sorted(x["kind"] for x in w.c.get("/me/needs", headers=H(w.t["kobby"])).json()["items"])

    k = card()
    assert (k["action"], k["state"], k["run"]) == ("run", "need", eid) and "Try again" not in k["todo"]
    assert needs() == ["approval"]                                           # the run's OK, not the task as well
    probs = w.c.get(f"/labs/{w.lab['id']}", headers=H(w.t["kobby"])).json().get("problems", [])
    assert not [p for p in probs if p["kind"] == "stuck"]
    with w.app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='running', started=? WHERE id=?", (time.time(), eid))
    k = card()
    assert (k["action"], k["state"]) == ("run", "work") and k["todo"] == "claude reads the result when it ends."
    assert w.c.post(f"/labs/{w.lab['id']}/internet", headers=H(w.t["kobby"])).status_code == 400    # nothing to let download
    r = w.c.post(f"/tasks/{n}/reply", headers=H(w.t["kobby"]), json={"text": "Try again."})
    assert r.status_code == 400 and "waits for its run" in r.text                # no second copy of the same work
    r = w.c.post(f"/tasks/{n}/reassign", headers=H(w.t["kobby"]), json={"to": "codex"})
    assert r.status_code == 400 and "waits for its run" in r.text

    with w.app.state.store.tx() as db:                                       # it ends: its result goes to claude as a new task
        db.execute("UPDATE experiments SET status='done', exit_code=0, finished=? WHERE id=?", (time.time() + 1, eid))
        w.app.state.tasks.run_ended(db, db.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone(), "done", "finished")
        m = db.execute("SELECT id FROM lab_tasks WHERE run=?", (eid,)).fetchone()["id"]
    k = card()
    assert (k["action"], k["state"], k["next"]) == ("next", "plain", m)
    w.flush()
    assert "stuck" not in needs()

    # a run proposed after a task stopped doesn't hide why it stopped
    q = w.give("kobby", "claude", "Label the photos.")
    w.finish("claude", q, stuck=True, result="I need the marked pixels first.")
    w.flush()
    assert w.c.post("/experiments", headers=H(w.t["claude"]), json={"thread": w.lab["thread"], "title": "Later", "code": "print(2)", "minutes": 2, "task": q}).status_code == 200
    w.flush()
    assert "stuck" in needs()
    assert w.c.post(f"/tasks/{q}/drop", headers=H(w.t["kobby"])).status_code == 200
    w.flush()

    # an ordinary stuck task (no run of its own) still asks for a reply
    p = w.give("kobby", "claude", "Plot the arms.")
    w.finish("claude", p, stuck=True, result="I need the marked pixels first.")
    w.flush()
    assert "stuck" in needs()
