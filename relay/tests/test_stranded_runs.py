"""Runs nothing would start (Dec 11): a live notebook's four approved pilots sat on its computer, off for a day, with no
card, while the cloud was ready; they called models, which only the cloud runs; and their agent, finding none of them,
proposed the same pilot again and again. Now a run that calls models never goes to a computer, a run stranded on one
moves to the cloud on autopilot (or one tap of the head's does it), and each agent keeps one pilot waiting."""
import json

from relay.tests.test_autopilot import events, lab, propose  # noqa: F401  (fixture)
from relay.tests.test_hosted import H, until


def biglor(c, app, kobby, x):
    """kobby's computer, in the notebook beside the cloud."""
    tok = c.post("/agents", headers=H(kobby), json={"handle": "biglor"}).json()["token"]
    c.put("/agents/me/caps", headers=H(tok), json={"caps": ["experiment"]})
    c.post("/runner/hello", headers=H(tok), json={"os": "Linux", "cpus": 2, "docker": True, "release": 15})
    assert c.put(f"/labs/{x['id']}", headers=H(kobby), json={"runs_on": ["biglor", "cloud"]}).status_code == 200
    return tok


def off(app, handle="biglor"):
    with app.state.store.tx() as db:
        db.execute("UPDATE agents SET last_seen=? WHERE handle=?", (app.state.experiments.hub.now() - 86400, handle))


def row(app, eid):
    with app.state.store.ro() as db:
        return dict(db.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone())


def on_biglor(c, app, kobby, x, title):
    e = propose(app, x, title=title, runner="biglor")
    got = c.post(f"/experiments/{e['id']}/approve", headers=H(kobby), json={}).json()
    assert got["runner"] == "biglor" and got["status"] == "approved", got
    return e["id"]


def test_with_autopilot_off_a_run_waiting_on_a_computer_that_is_off_says_so_and_one_tap_sends_it_to_the_cloud(lab):
    c, app, kobby, x = lab
    biglor(c, app, kobby, x)
    eid = on_biglor(c, app, kobby, x, "Seeds")
    off(app)
    app.state.watchdog.sweep()
    assert row(app, eid)["runner"] == "biglor"                     # the head said biglor: it waits for them
    probs = c.get(f"/labs/{x['id']}", headers=H(kobby)).json()["problems"]
    card = next(p for p in probs if p["kind"] == "machine")
    assert card["fix"] == "to_cloud" and card["runs"] == [eid]
    assert card["text"] == "1 approved run waits for biglor, which isn't connected."
    out = c.post(f"/labs/{x['id']}/runs/to-cloud", headers=H(kobby)).json()
    assert out["moved"] == [eid] and out["said"] == "1 run went to the cloud"
    assert any("Moved “Seeds” from biglor to the cloud: kobby sent it." in e for e in events(app, x["id"]))
    until(lambda: row(app, eid)["status"] == "done", 20)
    assert not any(p["kind"] == "machine" for p in c.get(f"/labs/{x['id']}", headers=H(kobby)).json()["problems"])


def test_on_autopilot_a_stranded_run_moves_to_the_cloud_by_itself(lab):
    c, app, kobby, x = lab
    biglor(c, app, kobby, x)
    eid = on_biglor(c, app, kobby, x, "Seeds")
    c.put(f"/labs/{x['id']}", headers=H(kobby), json={"autopilot": True})
    app.state.watchdog.sweep()
    assert row(app, eid)["runner"] == "biglor"                     # still connected: it waits its turn there
    off(app)
    app.state.watchdog.sweep()
    assert row(app, eid)["runner"] == "cloud"
    assert any("Moved “Seeds” from biglor to the cloud, on autopilot: biglor isn't connected." in e for e in events(app, x["id"]))
    until(lambda: row(app, eid)["status"] == "done", 20)


def test_a_run_that_calls_models_left_on_a_computer_goes_back_to_wait_for_an_ok(lab):
    c, app, kobby, x = lab
    biglor(c, app, kobby, x)
    eid = on_biglor(c, app, kobby, x, "Pilot")
    with app.state.store.tx() as db:                               # as an older hub left it: models, on biglor
        db.execute("UPDATE experiments SET models=? WHERE id=?", (json.dumps(["claude"]), eid))
    app.state.watchdog.sweep()                                     # biglor is connected: it still can't run model calls
    r = row(app, eid)
    assert r["status"] == "proposed" and r["runner"] is None
    assert any("“Pilot” calls AI models, which only the cloud runs, so it waits for kobby's OK again." in e for e in events(app, x["id"]))


def test_autopilot_never_sends_a_run_that_calls_models_to_a_computer(lab):
    c, app, kobby, x = lab
    biglor(c, app, kobby, x)
    auto = app.state.autopilot
    with app.state.store.ro() as db:
        labr = db.execute("SELECT * FROM labs WHERE id=?", (x["id"],)).fetchone()
        assert auto.target(db, labr, {"runner": None, "models": json.dumps(["claude"]), "preset": "python", "minutes": 5}) == "cloud"


def test_each_agent_keeps_one_pilot_waiting(lab):
    c, app, kobby, x = lab
    first = propose(app, x, title="Pilot run", pilot=True)
    mine = c.post("/experiments", headers=H(kobby), json={"lab": x["id"], "title": "My pilot", "code": "print(2)", "pilot": True}).json()
    again = propose(app, x, title="Picture pilot, fresh copy", code="print(3)", pilot=True)
    assert row(app, first["id"])["status"] == "stopped" and "newer pilot" in row(app, first["id"])["error"]
    assert row(app, again["id"])["status"] == "proposed" and row(app, mine["id"])["status"] == "proposed"   # another's stays
    assert any("“Pilot run” was replaced by claude's newer pilot, “Picture pilot, fresh copy”, before it ran." in e for e in events(app, x["id"]))


def test_of_an_agents_stranded_pilots_only_the_newest_goes_to_the_cloud(lab):
    c, app, kobby, x = lab
    biglor(c, app, kobby, x)
    ids = []
    for i, title in enumerate(("Pilot one", "Pilot two", "Pilot three")):
        e = propose(app, x, title=title, code=f"print({i})", runner="biglor")
        with app.state.store.tx() as db:                           # as the live notebook had them: approved pilots, on biglor
            db.execute("UPDATE experiments SET pilot=1, status='approved', approved_by='kobby', runner='biglor' WHERE id=?", (e["id"],))
        ids.append(e["id"])
    c.put(f"/labs/{x['id']}", headers=H(kobby), json={"autopilot": True})
    off(app)
    app.state.watchdog.sweep()
    assert [row(app, i)["status"] for i in ids[:2]] == ["stopped", "stopped"]
    assert row(app, ids[2])["runner"] == "cloud"
    until(lambda: row(app, ids[2])["status"] == "done", 20)
    assert [row(app, i)["started"] for i in ids[:2]] == [None, None]          # never started


def test_a_newer_pilot_replaces_only_the_same_agents_pilot_for_the_same_task(lab):
    """Dec 14: one agent's pilot for one experiment stopped another experiment's waiting pilot. Pilots are one per agent
    per task: a pilot for another task is another experiment's and stays."""
    c, app, kobby, x = lab
    first = propose(app, x, title="Pilot for the caption test", pilot=True)
    with app.state.store.tx() as db:                               # it belongs to another task (experiment) of claude's
        db.execute("UPDATE experiments SET task=901 WHERE id=?", (first["id"],))
    other = propose(app, x, title="Pilot for the loudness test", code="print(2)", pilot=True)
    assert row(app, first["id"])["status"] == "proposed" and row(app, other["id"])["status"] == "proposed"
    again = propose(app, x, title="Pilot for the loudness test, again", code="print(3)", pilot=True)
    assert row(app, other["id"])["status"] == "stopped" and row(app, first["id"])["status"] == "proposed"
    assert row(app, again["id"])["status"] == "proposed"


def test_a_run_that_asks_for_more_cloud_time_than_is_left_says_so_when_proposed(lab):
    """Dec 13: a 310-minute run waited for its OK and was refused only at Approve: the lab had about 28 minutes left.
    Now the proposer hears it at once, with the minutes left, and the head sees it in Needs you with the raise."""
    c, app, kobby, x = lab
    assert c.put(f"/labs/{x['id']}", headers=H(kobby), json={"cloud_limit": 3}).status_code == 200
    e = propose(app, x, title="Long stage", minutes=5)
    assert e["cloud_minutes_left"] == 3
    assert any("The notebook has 3 cloud minutes left and this asks for 5: it can't start until kobby raises the limit." in t
               for t in events(app, x["id"]))
    with app.state.store.ro() as db:
        r = db.execute("SELECT * FROM labs WHERE id=?", (x["id"],)).fetchone()
        probs = app.state.labs.problems(db, r, app.state.labs.out(db, r, "kobby"), "kobby")
    assert any(p["kind"] == "cloud_limit" and "“Long stage” asks for 5 cloud minutes and the notebook has 3 left. Raise the limit to approve it." in p["text"] for p in probs), probs
    fits = propose(app, x, title="Short stage", code="print(9)", minutes=2)
    assert "cloud_minutes_left" not in fits


def test_a_gpu_run_the_lab_s_computers_cant_take_is_told_about_cloud_time_and_approve_keeps_it_waiting(lab):
    """Codex on #210: a GPU run in a lab whose own computer has no GPU can only go to the cloud, so it hears the cloud
    minutes left too; and Approve refuses a run the cloud can't finish, so it stays in Needs you until the raise."""
    c, app, kobby, x = lab
    t = c.post("/agents", headers=H(kobby), json={"handle": "kobby-pc"}).json()["token"]
    c.put("/agents/me/caps", headers=H(t), json={"caps": ["experiment"]})
    assert c.post("/runner/hello", headers=H(t), json={"os": "Windows", "cpus": 8, "memory_gb": 32, "gpus": [], "docker": False}).status_code == 200
    assert c.put(f"/labs/{x['id']}", headers=H(kobby), json={"runs_on": ["cloud", "kobby-pc"], "cloud_limit": 3}).status_code == 200
    plain = propose(app, x, title="Count words", minutes=5)                 # the PC can take it: nothing to say
    assert "cloud_minutes_left" not in plain
    gpu = propose(app, x, title="Train", code="print(2)", preset="pytorch-gpu", minutes=5)
    assert gpu["cloud_minutes_left"] == 3
    r = c.post(f"/experiments/{gpu['id']}/approve", headers=H(kobby), json={})
    assert r.status_code == 400 and "has 3 cloud minutes left and this asks for 5" in r.text, r.text
    assert row(app, gpu["id"])["status"] == "proposed"
    with app.state.store.ro() as db:
        L = db.execute("SELECT * FROM labs WHERE id=?", (x["id"],)).fetchone()
        probs = app.state.labs.problems(db, L, app.state.labs.out(db, L, "kobby"), "kobby")
    assert [p["run"] for p in probs if p["kind"] == "cloud_limit"] == [gpu["id"]]
    named = propose(app, x, title="Named", code="print(3)", runner="cloud", minutes=5)
    r = c.post(f"/experiments/{named['id']}/approve", headers=H(kobby), json={"runner": "cloud"})
    assert r.status_code == 400 and row(app, named["id"])["status"] == "proposed"
    assert c.put(f"/labs/{x['id']}", headers=H(kobby), json={"cloud_limit": 60}).status_code == 200
    assert c.post(f"/experiments/{named['id']}/approve", headers=H(kobby), json={"runner": "cloud"}).status_code == 200


def test_a_run_that_asks_a_little_more_cloud_time_than_is_left_starts_with_what_is_left_in_one_tap(lab):
    """Dec 23: Approve refused a run with "The notebook has 58 cloud minutes left and this asks for 60: it can't start until
    kobby raises the limit." The person had to have its agent propose it again with a lower cap. Now its approver can start
    it with the 58 minutes left, in one tap; the run's time limit is lowered and what it asked for is kept."""
    c, app, kobby, x = lab
    assert c.put(f"/labs/{x['id']}", headers=H(kobby), json={"cloud_limit": 58}).status_code == 200
    e = propose(app, x, title="Long stage", minutes=60)
    said = "The notebook has 58 cloud minutes left and this asks for 60. It can run with 58 minutes now, or with all 60 once kobby raises the limit."
    assert e["cloud_minutes_left"] == 58 and any(said in t and "Ask for 58 or fewer" not in t for t in events(app, x["id"]))
    with app.state.store.ro() as db:
        L = db.execute("SELECT * FROM labs WHERE id=?", (x["id"],)).fetchone()
        probs = app.state.labs.problems(db, L, app.state.labs.out(db, L, "kobby"), "kobby")
    p = next(p for p in probs if p["kind"] == "cloud_limit")
    assert p["run"] == e["id"] and p["run_with"] == 58 and p["left"] == 58
    assert p["text"] == "“Long stage” asks for 60 cloud minutes and the notebook has 58 left. Run it with 58 minutes, or raise the limit."
    line = next(i["text"] for i in c.get("/me/needs", headers=H(kobby)).json()["items"] if i["kind"] == "limit")
    assert line == "“Long stage” asks for 60 cloud minutes and 58 are left: run it with 58, or raise the limit", line   # not "Used its 58 minutes"
    r = c.post(f"/experiments/{e['id']}/approve", headers=H(kobby), json={})
    assert r.status_code == 400 and said in r.text, r.text
    agent = c.post("/agents", headers=H(kobby), json={"handle": "cc"}).json()["token"]      # an agent can't approve, lower or raise
    assert c.post(f"/experiments/{e['id']}/approve", headers=H(agent), json={"minutes": 58}).status_code == 400
    r = c.post(f"/experiments/{e['id']}/approve", headers=H(kobby), json={"minutes": 61})
    assert r.status_code == 400 and "can only lower a run's time limit" in r.text, r.text
    r = c.post(f"/experiments/{e['id']}/approve", headers=H(kobby), json={"minutes": 59})      # still more than is left: said
    assert r.status_code == 400 and said in r.text, r.text                                     # with what the run asked for
    assert row(app, e["id"])["minutes"] == 60 and row(app, e["id"])["asked_minutes"] is None   # a refused Approve changes nothing
    assert not any("to stop at" in t for t in events(app, x["id"]))
    got = c.post(f"/experiments/{e['id']}/approve", headers=H(kobby), json={"minutes": 58}).json()
    assert got["status"] == "approved" and got["minutes"] == 58 and got["asked_minutes"] == 60, got
    assert any(t == "kobby set “Long stage” to stop at 58 minutes (it asked for 60)." for t in events(app, x["id"]))
    assert not any(p["kind"] == "cloud_limit" for p in c.get(f"/labs/{x['id']}", headers=H(kobby)).json()["problems"])
    until(lambda: row(app, e["id"])["status"] == "done", 20)


def test_far_less_time_than_a_run_asks_for_offers_only_the_raise(lab):
    """28 of 310 minutes would most likely stop at the limit with nothing to show: only the raise is offered (run_with)."""
    from relay.experiments import run_with
    assert run_with(58, 60) == 58 and run_with(28, 310) is None and run_with(4, 6) is None and run_with(5, 6) == 5
    assert run_with(30, 60) == 30 and run_with(29, 60) is None and run_with(None, 60) is None
    c, app, kobby, x = lab
    assert c.put(f"/labs/{x['id']}", headers=H(kobby), json={"cloud_limit": 3}).status_code == 200
    e = propose(app, x, title="Long stage", minutes=5)
    p = next(p for p in c.get(f"/labs/{x['id']}", headers=H(kobby)).json()["problems"] if p["kind"] == "cloud_limit")
    assert p["run_with"] is None and p["text"].endswith("Raise the limit to approve it.")
    line = next(i["text"] for i in c.get("/me/needs", headers=H(kobby)).json()["items"] if i["kind"] == "limit")
    assert line == "“Long stage” asks for 5 cloud minutes and 3 are left: raise the limit to run it", line
    got = c.post(f"/experiments/{e['id']}/approve", headers=H(kobby), json={"minutes": 3})     # the person's own call still goes
    assert got.status_code == 200 and got.json()["minutes"] == 3, got.text
