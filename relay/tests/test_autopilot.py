"""Autopilot: the head's one switch. On, agents run code, get their models and start the runs they propose without
asking, inside the notebook's caps and autopilot's limits (GPU minutes a day, the longest run, the internet); past a
limit or a cap it asks; every step is said in the activity, and spending past half and 90% of the budget is a
notification. Off is the approvals as they were."""
import time

import pytest
from fastapi.testclient import TestClient

from relay import sandbox
from relay.experiments import ExperimentIn
from relay.hub import create_app
from relay.tests.test_hosted import ADMIN, H, SCRIPT, SEEN, FakeChat, until
from relay.tests.test_needs import World


@pytest.fixture
def lab(tmp_path):
    SCRIPT.clear(); SEEN.clear()
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False,
                     hosted_chats={p: FakeChat for p in ("claude", "openai", "gemini", "grok")}, cloud_box=sandbox.LocalBox)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-ant-real-secret-123"})
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude", "model": "auto"})
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    x = c.post("/labs", headers=H(kobby), json={"name": "Order", "question": "Does short-first help?",
                                               "members": [{"handle": "claude", "role": "researcher"}]}).json()
    assert c.put(f"/labs/{x['id']}", headers=H(kobby), json={"runtime": "cloud"}).status_code == 200
    return c, app, kobby, x


def events(app, lab_id):
    with app.state.store.ro() as db:
        return [r["text"] for r in db.execute("SELECT text FROM lab_events WHERE lab=? ORDER BY id", (lab_id,))]


def propose(app, x, **kw):
    return app.state.experiments.propose("claude", ExperimentIn(lab=x["id"], **{"title": "Seeds", "code": "print(1)", "minutes": 5, **kw}))


def test_only_the_head_turns_it_on_and_off_is_the_default(lab):
    c, app, kobby, x = lab
    assert x["autopilot"] is False and c.get(f"/labs/{x['id']}", headers=H(kobby)).json()["autopilot"] is False
    inv = c.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    c.post(f"/labs/{x['id']}/members", headers=H(kobby), json={"handle": "ama", "role": "member"})
    assert c.put(f"/labs/{x['id']}", headers=H(ama), json={"autopilot": True}).status_code == 400      # head only
    got = c.put(f"/labs/{x['id']}", headers=H(kobby), json={"autopilot": True}).json()
    assert got["autopilot"] is True
    assert any(e.startswith("kobby turned autopilot on: agents run code, pick models and start their runs") for e in events(app, x["id"]))
    assert c.put(f"/labs/{x['id']}", headers=H(kobby), json={"autopilot": False}).json()["autopilot"] is False
    assert any(e.startswith("kobby turned autopilot off") for e in events(app, x["id"]))


def test_off_a_run_waits_and_on_it_starts_and_is_logged(lab):
    c, app, kobby, x = lab
    assert propose(app, x)["status"] == "proposed"                                     # off: today's approvals
    waiting = propose(app, x, title="Waited")
    c.put(f"/labs/{x['id']}", headers=H(kobby), json={"autopilot": True})            # what already waits and fits goes now
    with app.state.store.ro() as db:
        assert db.execute("SELECT status FROM experiments WHERE id=?", (waiting["id"],)).fetchone()["status"] != "proposed"
    e = propose(app, x, title="Follow-up", from_run=waiting["id"])                   # a follow-up run, too
    assert e["status"] in ("approved", "running", "done") and e["approved_by"] == "kobby"
    said = events(app, x["id"])
    assert any(t.startswith("Ran on autopilot: “Follow-up”, up to 5 min, no internet, on cloud.") for t in said)
    assert any(t.startswith("Ran on autopilot: “Waited”") for t in said)
    until(lambda: app.state.experiments.get({"handle": "kobby", "role": "human"}, e["id"])["status"] == "done")


def test_past_a_limit_and_a_person_still_ask(lab):
    c, app, kobby, x = lab
    c.put(f"/labs/{x['id']}", headers=H(kobby), json={"autopilot": True})
    gpu = propose(app, x, title="Train", preset="pytorch-gpu", minutes=70)
    net = propose(app, x, title="Download", network=True)
    long_ = propose(app, x, title="Sweep", minutes=150)
    mine = c.post("/experiments", headers=H(kobby), json={"lab": x["id"], "title": "Mine", "code": "print(1)"}).json()
    assert [r["status"] for r in (gpu, net, long_, mine)] == ["proposed"] * 4
    said = " ".join(events(app, x["id"]))
    assert "Autopilot left “Train” for kobby: it needs 70 GPU minutes, and 60 of its 60 a day are left." in said
    assert "Autopilot left “Download” for kobby: it needs the internet, and autopilot keeps runs offline." in said
    assert "Autopilot left “Sweep” for kobby: it asks for 150 min, and autopilot starts runs up to 2 h." in said
    assert "Autopilot left “Mine”" not in said                                       # a person's own run is theirs to run


def test_the_caps_still_hold(lab):
    c, app, kobby, x = lab
    c.put(f"/labs/{x['id']}", headers=H(kobby), json={"autopilot": True, "cloud_limit": 4})
    assert propose(app, x, minutes=5)["status"] == "proposed"                          # past the cloud minutes
    assert "could run past the notebook's 4 cloud minutes" in " ".join(events(app, x["id"]))
    c.put(f"/labs/{x['id']}", headers=H(kobby), json={"cloud_limit": 300, "budget": 1})
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "gemini", "key": "AIza-real-secret-0001"})
    code = 'import bm\nprint(bm.model("gemini", "gemini-3-flash-preview", [{"role": "user", "content": ["hi"]}])["text"])\n'
    over = propose(app, x, title="Ask", code=code, model_cap=2)
    assert over["status"] == "proposed"                                               # its model cap could pass the budget
    assert "its $2.00 model cap could go past the notebook's $1.00 budget." in " ".join(events(app, x["id"]))


def test_agents_run_code_on_autopilot_even_with_quick_checks_off(lab):
    c, app, kobby, x = lab
    c.put(f"/labs/{x['id']}", headers=H(kobby), json={"cloud_rule": False})
    rt = c.get(f"/labs/{x['id']}", headers=H(kobby)).json()["runtime"]
    assert rt["rule"] is False
    c.put(f"/labs/{x['id']}", headers=H(kobby), json={"autopilot": True})
    assert c.get(f"/labs/{x['id']}", headers=H(kobby)).json()["runtime"]["rule"] is True


def test_agents_are_told_in_their_card(lab):
    c, app, kobby, x = lab
    card = lambda: _card(app, x)
    assert "Autopilot is on" not in card() and "every run_experiment waits for the head's OK" in card()
    c.put(f"/labs/{x['id']}", headers=H(kobby), json={"autopilot": True})
    assert "Autopilot is on: for work you were given, submit runs; they start without approval within the caps" in card()
    assert "When the person only asked or wondered, answer first" in card()
    assert "60 GPU minutes in any 24 hours (60 left now), runs up to 2 h each, no internet" in card()


def _card(app, x):
    with app.state.store.ro() as db:
        return app.state.labs.capabilities(db, db.execute("SELECT * FROM labs WHERE id=?", (x["id"],)).fetchone())


def test_a_tasks_model_goes_ahead_on_autopilot_within_the_budget(lab):
    c, app, kobby, x = lab
    c.put(f"/labs/{x['id']}", headers=H(kobby), json={"autopilot": True})
    SCRIPT["claude"] = [{"text": "Done.", "calls": [("t1", "finish_task", {"result": "Done."})]}]
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Find papers."}).json()["task"]["id"]
    t = until(lambda: (lambda t: t if t["status"] == "done" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert t["model_pick"]["approved_by"] == "auto"
    assert any(e.startswith(f"On autopilot: task {n} for claude runs on Claude Opus 5.5") for e in events(app, x["id"]))
    # with the budget spent, autopilot approves no model (and the budget's own limit stops hosted agents)
    assert app.state.chooser.autopilot(x["id"]) is True
    c.put(f"/labs/{x['id']}", headers=H(kobby), json={"budget": 0})
    assert app.state.chooser.autopilot(x["id"]) is False


def test_spending_past_half_and_90_percent_tells_the_head_once_each(tmp_path):
    w = World(tmp_path)
    w.phone("kobby")
    lid, k = w.lab["id"], w.t["kobby"]
    w.c.put(f"/labs/{lid}", headers=H(k), json={"budget": 10})
    n = w.give("kobby", "claude", "Find prior work.")

    def spend(v):
        with w.app.state.store.tx() as db:
            db.execute("UPDATE lab_tasks SET cost=? WHERE id=?", (v, n))
        w.app.state.needs.dirty(lid)
    spend(6)
    assert w.flush() == {}                                                     # off autopilot: no spending notifications
    w.c.put(f"/labs/{lid}", headers=H(k), json={"autopilot": True})
    got = w.flush()
    assert [m["body"] for m in got["kobby"]] == ["Autopilot has spent $6 of its $10 AI budget (50%)"]
    spend(7); assert w.flush() == {}                                           # still past half: said once
    spend(9.2)
    assert [m["body"] for m in w.flush()["kobby"]] == ["Autopilot has spent $9.20 of its $10 AI budget (90%)"]
    assert w.c.get("/me/needs", headers=H(k)).json()["count"] == 0             # nothing to do: not in the "need you" count
    # the person's own choice is kept
    w.c.put(f"/labs/{lid}", headers=H(k), json={"budget": 100})
    w.c.put("/me/prefs", headers=H(k), json={"notify": {"kinds": {"spend": False}}})
    spend(60)
    assert w.flush() == {}


def test_let_it_download_lets_one_run_of_that_task_use_the_internet(lab):
    """A task stuck because what it needs is online: Try again changes nothing, so the card's button is Let it download.
    The head's tap reopens the task with how; its owner's next internet run starts without asking, autopilot off; the
    one after that asks again, and so does any other task's."""
    from relay.narrate import stuck_card
    c, app, kobby, x = lab
    c.post("/agents", headers=H(kobby), json={"handle": "cc"})                       # a connected agent: nothing runs it but this test
    c.post(f"/labs/{x['id']}/members", headers=H(kobby), json={"handle": "cc", "role": "researcher"})
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "Verify the marked targets"}).json()["task"]["id"]
    other = c.post(f"/labs/{x['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "Something else"}).json()["task"]["id"]
    why = "I couldn't verify the photo targets, because the photo and depth archives can't reach the lab (cloud runs have no internet)."
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET status='stuck', result=? WHERE id=?", (why, n))
    card = stuck_card({"kind": "task", "status": "stuck", "result": why})
    assert card["action"] == "net" and card["alt"] == "reply" and "Let one run download it" in card["todo"]
    assert stuck_card({"kind": "task", "status": "stuck", "result": "URLError: <urlopen error [Errno -3] Temporary failure in name resolution>"})["action"] == "net"
    assert stuck_card({"kind": "task", "status": "stuck", "result": "I need the photo researcher's marked pixels."})["action"] == "carry"

    inv = c.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    c.post(f"/labs/{x['id']}/members", headers=H(kobby), json={"handle": "ama", "role": "member"})
    assert c.post(f"/tasks/{n}/internet", headers=H(ama)).status_code == 400            # the head's call
    got = c.post(f"/tasks/{n}/internet", headers=H(kobby))
    assert got.status_code == 200 and got.json()["said"] == "cc can download now"
    with app.state.store.ro() as db:
        t = db.execute("SELECT status, net_ok FROM lab_tasks WHERE id=?", (n,)).fetchone()
        note = db.execute("SELECT text FROM task_notes WHERE task=? ORDER BY id DESC", (n,)).fetchone()["text"]
    assert t["status"] in ("waiting", "working") and t["net_ok"] == 1 and "network set to true" in note

    run = lambda task, title: app.state.experiments.propose("cc", ExperimentIn(lab=x["id"], title=title, code="print(1)", minutes=5, network=True, task=task))
    elsewhere = run(other, "Not this one")
    assert elsewhere["status"] == "proposed"                                           # another task's run still asks
    first = run(n, "Download the archives")
    assert first["status"] in ("approved", "running", "done") and first["approved_by"] == "kobby"
    with app.state.store.ro() as db:
        assert db.execute("SELECT sealed_only FROM experiments WHERE id=?", (first["id"],)).fetchone()["sealed_only"] == 0
        assert db.execute("SELECT net_ok FROM lab_tasks WHERE id=?", (n,)).fetchone()["net_ok"] == 0
    assert any(e.startswith("Started “Download the archives” with internet") for e in events(app, x["id"]))
    assert run(n, "And again")["status"] == "proposed"                                 # once
    # Let them download: the hub picks every task stuck on the internet at the tap, never a list the page held
    m = c.post(f"/labs/{x['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "Fetch the other archive"}).json()["task"]["id"]
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET status='stuck', result=? WHERE id IN (?, ?)", (why, m, other))
    assert c.post(f"/labs/{x['id']}/internet", headers=H(ama)).status_code == 400
    got = c.post(f"/labs/{x['id']}/internet", headers=H(kobby)).json()
    assert sorted(got["tasks"]) == sorted([m, other]) and got["said"] == "2 tasks can download now"
    assert c.post(f"/labs/{x['id']}/internet", headers=H(kobby)).status_code == 400       # none stuck now: a second tap changes nothing
    with app.state.store.tx() as db:                                                   # the head's own computer runs the notebook now
        db.execute("UPDATE labs SET runtime='kobby-laptop' WHERE id=?", (x["id"],))
    assert c.post(f"/tasks/{n}/internet", headers=H(kobby)).status_code == 400           # online only in a fresh cloud machine
