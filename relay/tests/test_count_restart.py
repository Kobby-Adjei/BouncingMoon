"""A test waits for every run it measures that doesn't count yet, through a real restart and the one-time backfill.

From the review of #297 and #298 (Dec 19):
- The start-up pass ran inside Hypotheses() before hub.py wired ideas, so `_left_out` saw nothing and that pass recorded
  the new gate rules. An idea could come out of a restart survived on a cited winner alone, its uncited loser never
  waited for. hub.py now calls start() once ideas is wired. This is tested through a second create_app on the same data
  dir.
- The backfill read a task as it was given (by lineage) and countable read today's Chain.task_set. Under a task whose
  answer closed the notebook's question, the cited winner was backfilled and the losing sibling never held the test back.
  Both now read one rule.
- A task dropped before a run was proposed was still "held" then, so a run that named no task wasn't its agent's one
  open test task's.
- countable says which of a check or the chain kept a run out.

From the fix-check (Dec 19): the backfill linked a cited run on what it recorded, while countable also wanted the word
METRIC in its code. A run whose code calls a script that prints the lines was backfilled, and its uncited losing sibling
never held the test back. countable now reads what a run recorded, as the backfill does, and a judgement made before the
hub is wired fails instead of passing.
"""
import json

from fastapi.testclient import TestClient

from relay.hub import create_app
from relay.hypotheses import BACKFILL_BEFORE, BACKFILL_KEY
from relay.tests.test_backfill_cited_runs import cite, counted_links, first_start, gates
from relay.tests.test_locked_test_covers_run import ADMIN, CODE, H, lab, lock  # noqa: F401
from relay.tests.test_run_counts_prospective import BAD, GOOD, chain_question, run_end


def old(c, app, monkeypatch, tok, x, task, log, code=CODE):
    """A run proposed before #297 (nothing linked it at proposal), then finished."""
    with monkeypatch.context() as m:
        m.setattr(app.state.ideas, "covering", lambda *a, **k: [])
        r = c.post("/experiments", headers=H(tok), json={"thread": x["thread"], "title": "a run", "minutes": 5, "code": code, "task": task})
    assert r.status_code == 200, r.text
    run_end(app, r.json()["id"], log)
    return r.json()["id"]


def test_a_real_restart_holds_a_test_back_for_its_uncited_loser(tmp_path, monkeypatch):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    bob = c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"]
    x = c.post("/labs", headers=H(kob), json={"name": "S", "question": "Q?", "members": [{"handle": "claudebob", "role": "lead"}]}).json()
    task = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Try it."}).json()["task"]["id"]
    hid = lock(c, bob, x, "qwen", "own")
    loser = old(c, app, monkeypatch, bob, x, task, BAD)
    winner = old(c, app, monkeypatch, bob, x, task, GOOD)
    rd = cite(c, kob, bob, x, hid, winner)                     # the winner is cited, and a rival says it holds
    c.post("/agents", headers=H(kob), json={"handle": "gemini"})
    c.post(f"/labs/{x['id']}/members", headers=H(kob), json={"handle": "gemini", "role": "skeptic"})
    st = app.state
    with st.store.tx() as db:
        k = st.tasks.give(db, "kobby", x["id"], "gemini", "Open the run and check it.", checks=rd)["task"]["id"]
        st.provenance.record(db, x["id"], k, "gemini", "run", winner, "opened")
    st.tasks.finish("gemini", k, "Opened it: those are its numbers.", [], "holds")
    with st.store.tx() as db:                                  # as production was before #297
        db.execute("DELETE FROM meta WHERE key IN (?, ?)", (BACKFILL_KEY, BACKFILL_BEFORE))
        db.execute("UPDATE meta SET value='1' WHERE key='gate_rules'")
    app2 = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    assert counted_links(app2, hid) == [winner]
    with app2.state.store.ro() as db:
        status = db.execute("SELECT status FROM hypotheses WHERE id=?", (hid,)).fetchone()["status"]
    code = gates(app2, hid)["code"]
    assert status == "testing" and code["why"] == "uncounted" and loser in code["says"], (status, code)
    from relay import receipt as RC                            # its receipt holds: uncounted is the hub's word, a wait
    c2 = TestClient(app2)
    rc = c2.get(f"/hypotheses/{hid}/receipt", headers=H(kob)).json()
    assert rc["gates"]["code"]["state"] == "waiting" and RC.verify(rc, c2.get("/v1/receipt-key").json()["key"]) == []


def test_a_losing_sibling_under_a_task_that_closed_the_notebooks_question_holds_the_test_back(lab, monkeypatch):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x, "qwen", "own")
    loser = old(c, app, monkeypatch, bob, x, task, BAD)
    winner = old(c, app, monkeypatch, bob, x, task, GOOD)
    now = app.state.experiments.hub.now()
    with app.state.store.tx() as db:                           # the task's answer closed the notebook's own question at its finish
        db.execute("UPDATE lab_tasks SET status='done', finished=? WHERE id=?", (now, task))
        db.execute("INSERT INTO questions(lab,parent,label,depth,text,state,task,tasks,created,updated,done) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (x["id"], None, "Q0", 0, "Do layers transfer?", "answered", task, json.dumps([task]), now, now, now))
    cite(c, kob, bob, x, hid, winner)
    first_start(app)
    assert counted_links(app, hid) == [winner]
    with app.state.store.ro() as db:
        h = db.execute("SELECT * FROM hypotheses WHERE id=?", (hid,)).fetchone()
        lb = db.execute("SELECT * FROM labs WHERE id=?", (x["id"],)).fetchone()
        e = db.execute("SELECT * FROM experiments WHERE id=?", (loser,)).fetchone()
        assert app.state.ideas.countable(db, lb, h, e) is None  # plain as it stood, by the backfill's own rule
    code = gates(app, hid)["code"]
    assert code["why"] == "uncounted" and loser in code["says"], code


def test_a_chain_questions_run_is_said_to_be_the_chains(lab, monkeypatch):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x, "qwen", "own")
    chain_question(app, x, task)
    r = old(c, app, monkeypatch, bob, x, task, GOOD)
    with app.state.store.ro() as db:
        h = db.execute("SELECT * FROM hypotheses WHERE id=?", (hid,)).fetchone()
        lb = db.execute("SELECT * FROM labs WHERE id=?", (x["id"],)).fetchone()
        e = db.execute("SELECT * FROM experiments WHERE id=?", (r,)).fetchone()
        why = app.state.ideas.countable(db, lb, h, e)
    assert why == "That run was for a question of the chain, so it counts toward no test.", why


def test_a_task_dropped_before_the_run_was_proposed_was_not_held_then(lab, monkeypatch):
    from relay.experiments import Experiments
    c, app, kob, bob, x, task = lab
    lock(c, bob, x, "qwen", "own")
    other = lock(c, bob, x, "qwen", "random")
    with app.state.store.tx() as db:                           # taken back: dropped, never finished
        db.execute("UPDATE lab_tasks SET status='dropped', touched=? WHERE id=?", (app.state.experiments.hub.now(), task))
        assert db.execute("SELECT dropped_at FROM lab_tasks WHERE id=?", (task,)).fetchone()["dropped_at"] is not None
    t = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Test it.", "hypothesis": other}).json()["task"]["id"]
    with app.state.store.ro() as db:
        lb = db.execute("SELECT * FROM labs WHERE id=?", (x["id"],)).fetchone()
        s = Experiments._sole_test_task(db, "claudebob", lb, at=app.state.experiments.hub.now())
    assert s is not None and s["id"] == t                      # as the hub decides now: its one open task


SCRIPT = "import subprocess\nsubprocess.run(['python', 'train.py'], check=True)\n"   # train.py prints the METRIC lines


def test_a_run_whose_code_calls_a_script_holds_the_test_back_as_its_cited_sibling_counts(lab, monkeypatch):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x, "qwen", "own")
    loser = old(c, app, monkeypatch, bob, x, task, BAD, code=SCRIPT)
    winner = old(c, app, monkeypatch, bob, x, task, GOOD, code=SCRIPT + "# v2\n")
    cite(c, kob, bob, x, hid, winner)
    first_start(app)
    assert counted_links(app, hid) == [winner]                 # the backfill links on what it recorded
    code = gates(app, hid)["code"]
    assert code["state"] == "waiting" and code["why"] == "uncounted" and loser in code["says"], code
    r = c.post(f"/hypotheses/{hid}/count-run", headers=H(kob), json={"run": loser})
    assert r.status_code == 200 and loser in r.json()["counted"], r.text
    assert gates(app, hid)["code"]["why"] != "uncounted"


def test_a_verdict_worked_out_before_the_hub_is_wired_fails_and_waits_for_the_next_start(lab, monkeypatch):
    import types
    from relay.hypotheses import GATE_RULES, Hypotheses
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x, "qwen", "own")
    loser = old(c, app, monkeypatch, bob, x, task, BAD)
    winner = old(c, app, monkeypatch, bob, x, task, GOOD)
    cite(c, kob, bob, x, hid, winner)
    with app.state.store.tx() as db:                           # the winner counts (as the backfill links it); the loser doesn't
        lb = db.execute("SELECT * FROM labs WHERE id=?", (x["id"],)).fetchone()
        app.state.hypotheses.link_run(db, "kobby", lb, hid, winner, late=True)
        db.execute("UPDATE meta SET value='1' WHERE key='gate_rules'")
    hub = app.state.hypotheses.hub
    blind = types.SimpleNamespace(**{k: v for k, v in vars(hub).items() if k != "ideas"})
    Hypotheses(blind, start=True)                              # as H1 was: nothing it reads through Ideas wired yet
    with app.state.store.ro() as db:
        assert db.execute("SELECT value FROM meta WHERE key='gate_rules'").fetchone()["value"] == "1"   # tried again next start
    assert gates(app, hid)["code"].get("state") != "pass"
    Hypotheses(hub, start=True)
    with app.state.store.ro() as db:
        assert db.execute("SELECT value FROM meta WHERE key='gate_rules'").fetchone()["value"] == GATE_RULES
    code = gates(app, hid)["code"]
    assert code["why"] == "uncounted" and loser in code["says"], code
