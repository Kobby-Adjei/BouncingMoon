"""The one-time backfill of cited runs (hypotheses.backfill_cited_runs), and what a test says about cited runs that don't count.

From the Dec 19 dry run of PR #297 on a copy of production: GATE_RULES 2 counts a run only when it was linked before it
ran, so seven honest ideas lost their numbers. Each run was proposed seconds after its test was locked, under the agent's
own plain task, before it ran, and then cited by the task testing the idea (hy_8b0d61e786, Surgical weights, went from
survived back to testing). On the first start under the new rules the hub links those runs, once, using only facts fixed
when each run was proposed. A run made under another idea's task, a pilot, a chain question's run, one that ran before the test
was locked, and one under a check stay uncounted, so a run seen first and cited after can't come back this way. A run
linked already to another idea's test is linked to this one too only as the proposal-time link would have done it: this
test locked before the run started, and its code measuring it (ideas.measures).

Also from the dry run: a test whose own task's run prints none of its arms says so (not "wasn't linked"), and a cited run
that ran before the test was locked is said to have run before it.
"""
import json
import re

from relay.hypotheses import BACKFILL_BEFORE, BACKFILL_KEY, GATE_RULES, Hypotheses
from relay.tests.test_locked_test_covers_run import CODE, H, lab, lock, propose  # noqa: F401
from relay.tests.test_run_counts_prospective import GOOD, chain_question, code_gate, mcp, run_end

COMPUTED = "import json\nfor a in json.load(open('a.json')): print(a)\n"     # prints the arms it reads: nothing links it at proposal


def ran(c, app, tok, x, task, code=COMPUTED, log=GOOD, **extra):
    r = c.post("/experiments", headers=H(tok), json={"thread": x["thread"], "title": "a run", "minutes": 5, "code": code, "task": task, **extra})
    assert r.status_code == 200, r.text
    run_end(app, r.json()["id"], log)
    return r.json()


def cite(c, kob, bob, x, hid, run):
    """The task testing the idea cites the run: what happened in production before GATE_RULES 2."""
    t = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Test it.", "hypothesis": hid}).json()["task"]["id"]
    mcp(c, bob, "start_task", {"task": t})
    ev = re.search(r"ev_[0-9a-f]+", mcp(c, bob, "experiment_status", {"id": run, "task": t})["content"][0]["text"]).group(0)
    fin = mcp(c, bob, "finish_task", {"task": t, "result": "qwen wins", "finding": "supports", "claims": [
        {"text": "qwen beats own", "kind": "run", "evidence": ev, "quote": "METRIC name=code_loss_10x value=0.501 seed=1 arm=qwen"}]})
    assert not fin.get("isError"), fin
    return t


def first_start(app, stale=True):
    """The hub's first start under the new rules: the backfill hasn't run (and, as in production, the stored gate rules
    are the old ones). A new Hypotheses is what a start builds."""
    with app.state.store.tx() as db:
        db.execute("DELETE FROM meta WHERE key IN (?, ?)", (BACKFILL_KEY, BACKFILL_BEFORE))
        if stale:
            db.execute("UPDATE meta SET value='1' WHERE key='gate_rules'")
    return Hypotheses(app.state.hypotheses.hub, start=True)


def counted_links(app, hid):
    with app.state.store.ro() as db:
        return sorted(r["run"] for r in db.execute("SELECT run FROM hypothesis_runs WHERE hypothesis=? AND task IS NULL", (hid,)))


def gates(app, hid):
    with app.state.store.ro() as db:
        return json.loads(db.execute("SELECT gates FROM hypotheses WHERE id=?", (hid,)).fetchone()[0])


def test_an_honest_run_cited_by_its_ideas_task_is_linked_once_on_the_first_start(lab, capsys):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x, "qwen", "own")
    r = ran(c, app, bob, x, task)                              # proposed after the lock, under bob's own plain task
    cite(c, kob, bob, x, hid, r["id"])
    code, runs = code_gate(app, hid)
    assert runs == [] and code["why"] == "uncounted" and r["id"] in code["says"], code   # it waits for it (ideas.countable)
    first_start(app)
    assert "backfill: linked 1 cited run to the tests of 1 idea, once" in capsys.readouterr().out
    assert counted_links(app, hid) == [r["id"]]
    g = gates(app, hid)["code"]                                # the start-up pass worked it out with the run's numbers
    assert g["state"] == "pass" and sorted({u["run"] for u in g["test"]["rows"]}) == [r["id"]], g
    with app.state.store.ro() as db:
        assert db.execute("SELECT value FROM meta WHERE key=?", (BACKFILL_KEY,)).fetchone()["value"] == "1"
        assert db.execute("SELECT value FROM meta WHERE key='gate_rules'").fetchone()["value"] == GATE_RULES


def test_the_backfill_runs_once(lab):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x, "qwen", "own")
    r = ran(c, app, bob, x, task)
    cite(c, kob, bob, x, hid, r["id"])
    first_start(app, stale=False)                              # the rules were current: the idea is still worked out
    assert counted_links(app, hid) == [r["id"]] and gates(app, hid)["code"]["state"] == "pass"
    Hypotheses(app.state.hypotheses.hub, start=True)                       # a second start adds nothing
    assert counted_links(app, hid) == [r["id"]]
    with app.state.store.tx() as db:                           # and a citation made since is never backfilled
        db.execute("DELETE FROM hypothesis_runs WHERE hypothesis=? AND task IS NULL", (hid,))
    Hypotheses(app.state.hypotheses.hub, start=True)
    assert counted_links(app, hid) == []


def test_a_run_made_for_another_idea_is_not_linked(lab):
    c, app, kob, bob, x, task = lab                            # hy_4d2cc95acd: its cited run was another idea's task's
    hid, other = lock(c, bob, x, "qwen", "own"), lock(c, bob, x, "qwen", "random")
    t2 = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Test the other.", "hypothesis": other}).json()["task"]["id"]
    r = ran(c, app, bob, x, t2)
    cite(c, kob, bob, x, hid, r["id"])
    first_start(app)
    assert counted_links(app, hid) == [] and gates(app, hid)["code"]["state"] == "waiting"


def test_a_run_linked_to_another_idea_is_linked_too_when_this_test_was_locked_first_and_its_code_measures_it(lab):
    c, app, kob, bob, x, task = lab                            # hy_bb0de510dd: the person's lock of the run's draft linked it first
    hid, other = lock(c, bob, x, "qwen", "own"), lock(c, bob, x, "qwen", "random")
    r = ran(c, app, bob, x, task, code=CODE, hypothesis=other)  # named the other test; its code prints qwen and own too
    cite(c, kob, bob, x, hid, r["id"])
    first_start(app)
    assert counted_links(app, hid) == [r["id"]] and counted_links(app, other) == [r["id"]]
    assert gates(app, hid)["code"]["state"] == "pass"


def test_a_run_linked_to_another_idea_is_not_linked_when_this_test_was_locked_after_it_started(lab):
    c, app, kob, bob, x, task = lab
    other = lock(c, bob, x, "qwen", "random")
    r = ran(c, app, bob, x, task, code=CODE, hypothesis=other)
    hid = lock(c, bob, x, "qwen", "own")                       # locked once the run had run
    cite(c, kob, bob, x, hid, r["id"])
    first_start(app)
    assert counted_links(app, hid) == [] and counted_links(app, other) == [r["id"]]


def test_a_run_linked_to_another_idea_is_not_linked_when_its_code_doesnt_measure_this_test(lab):
    c, app, kob, bob, x, task = lab
    hid, other = lock(c, bob, x, "qwen", "base"), lock(c, bob, x, "qwen", "random")
    r = ran(c, app, bob, x, task, code=CODE, hypothesis=other)  # its code never prints the arm "base"
    cite(c, kob, bob, x, hid, r["id"])
    first_start(app)
    assert counted_links(app, hid) == [] and counted_links(app, other) == [r["id"]]


def test_a_pilot_is_not_linked(lab):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x, "qwen", "own")
    r = ran(c, app, bob, x, task, pilot=True)
    cite(c, kob, bob, x, hid, r["id"])
    first_start(app)
    assert counted_links(app, hid) == []


def test_a_chain_questions_run_is_not_linked_nor_its_follow_up(lab):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x, "qwen", "own")
    chain_question(app, x, task)                               # bob's task works on a question of the chain: its runs explore
    r = ran(c, app, bob, x, task)
    with app.state.store.ro() as db:                           # the hub's task reading that run came from the question's work
        rd = db.execute("SELECT id FROM lab_tasks WHERE run=?", (r["id"],)).fetchone()["id"]
    r2 = ran(c, app, bob, x, rd)
    cite(c, kob, bob, x, hid, r["id"])
    cite(c, kob, bob, x, hid, r2["id"])
    first_start(app)
    assert counted_links(app, hid) == []


def test_a_plain_task_whose_answer_closed_the_notebooks_question_still_counts(lab):
    c, app, kob, bob, x, task = lab                            # it joined the chain at its finish, after its run: by lineage, plain
    hid = lock(c, bob, x, "qwen", "own")
    r = ran(c, app, bob, x, task)
    now = app.state.experiments.hub.now()
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET status='done', finished=? WHERE id=?", (now, task))
        db.execute("INSERT INTO questions(lab,parent,label,depth,text,state,task,tasks,created,updated,done) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (x["id"], None, "Q0", 0, "Do layers transfer?", "answered", task, json.dumps([task]), now, now, now))
    cite(c, kob, bob, x, hid, r["id"])
    first_start(app)
    assert counted_links(app, hid) == [r["id"]]


def test_a_run_that_ran_before_the_test_was_locked_is_not_linked_and_is_said_so(lab):
    c, app, kob, bob, x, task = lab                            # hy_c4e95b3035
    r = ran(c, app, bob, x, task)
    hid = lock(c, bob, x, "qwen", "own")
    cite(c, kob, bob, x, hid, r["id"])
    first_start(app)
    assert counted_links(app, hid) == []
    code = gates(app, hid)["code"]
    assert code["why"] == "ran_before" and f"{r['id']} is cited, but it ran before the test was locked" in code["says"], code
    assert "not linked" not in code["says"], code


def test_a_run_under_a_check_is_not_linked(lab):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x, "qwen", "own")
    gem = c.post("/agents", headers=H(kob), json={"handle": "gemini"}).json()["token"]
    c.post(f"/labs/{x['id']}/members", headers=H(kob), json={"handle": "gemini", "role": "skeptic"})
    k = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "gemini", "what": "Check it.", "checks": task}).json()["task"]["id"]
    r = ran(c, app, gem, x, k)
    cite(c, kob, bob, x, hid, r["id"])
    first_start(app)
    assert counted_links(app, hid) == []


def test_a_run_proposed_after_a_refining_idea_existed_is_not_linked(lab):
    c, app, kob, bob, x, task = lab
    hid, newer = lock(c, bob, x, "qwen", "own"), lock(c, bob, x, "qwen", "random")
    with app.state.store.tx() as db:
        db.execute("UPDATE hypotheses SET from_idea=? WHERE id=?", (hid, newer))
    r = ran(c, app, bob, x, task)
    cite(c, kob, bob, x, hid, r["id"])
    first_start(app)
    assert counted_links(app, hid) == []


def test_a_test_whose_own_tasks_run_prints_none_of_its_arms_says_so(lab):
    c, app, kob, bob, x, task = lab                            # hy_73324c531e: its arms are "arm" and "name"
    hid = lock(c, bob, x, "arm", "name")
    t = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Test it.", "hypothesis": hid}).json()["task"]["id"]
    r = ran(c, app, bob, x, t)
    mcp(c, bob, "start_task", {"task": t})
    ev = re.search(r"ev_[0-9a-f]+", mcp(c, bob, "experiment_status", {"id": r["id"], "task": t})["content"][0]["text"]).group(0)
    mcp(c, bob, "finish_task", {"task": t, "result": "ran it", "finding": "supports", "claims": [
        {"text": "it ran", "kind": "run", "evidence": ev, "quote": "METRIC name=code_loss_10x value=0.501 seed=1 arm=qwen"}]})
    code, runs = code_gate(app, hid)
    assert runs == [] and code["why"] == "not_run" and "no METRIC code_loss_10x lines for" in code["says"], code
    assert "not linked" not in code["says"], code


ONLY = lambda arm, base: "\n".join(f"METRIC name=code_loss_10x value={base + s * 0.001} seed={s} arm={arm}" for s in (1, 2, 3))


def test_runs_that_each_print_one_side_of_the_test_are_not_linked(lab):
    c, app, kob, bob, x, task = lab                            # hy_1260a1f9e1: three cited runs, none printing both arms
    hid = lock(c, bob, x, "qwen", "own")
    base, win = ran(c, app, bob, x, task, log=ONLY("own", 1.0)), ran(c, app, bob, x, task, log=ONLY("qwen", 0.5))
    for r, quote in ((base, ONLY("own", 1.0)), (win, ONLY("qwen", 0.5))):
        t = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Test it.", "hypothesis": hid}).json()["task"]["id"]
        mcp(c, bob, "start_task", {"task": t})
        ev = re.search(r"ev_[0-9a-f]+", mcp(c, bob, "experiment_status", {"id": r["id"], "task": t})["content"][0]["text"]).group(0)
        mcp(c, bob, "finish_task", {"task": t, "result": "ok", "finding": "supports", "claims": [
            {"text": "numbers", "kind": "run", "evidence": ev, "quote": quote.splitlines()[0]}]})
    first_start(app)
    assert counted_links(app, hid) == []


def test_a_real_restart_backfills_after_the_hub_is_wired_and_the_receipt_says_how(tmp_path):
    """Through a second create_app on the same data dir, as production starts: first_start() builds a Hypotheses alone."""
    from fastapi.testclient import TestClient
    from relay import receipt as RC
    from relay.hub import create_app
    from relay.tests.test_locked_test_covers_run import ADMIN
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    bob = c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"]
    x = c.post("/labs", headers=H(kob), json={"name": "S", "question": "Q?", "members": [{"handle": "claudebob", "role": "lead"}]}).json()
    task = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Try it."}).json()["task"]["id"]
    hid = lock(c, bob, x, "qwen", "own")
    r = ran(c, app, bob, x, task)
    cite(c, kob, bob, x, hid, r["id"])
    with app.state.store.tx() as db:                           # as production was before GATE_RULES 2 shipped
        db.execute("DELETE FROM meta WHERE key IN (?, ?)", (BACKFILL_KEY, BACKFILL_BEFORE))
        db.execute("UPDATE meta SET value='1' WHERE key='gate_rules'")
        db.execute("UPDATE hypothesis_runs SET how=NULL")
    app2 = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    with app2.state.store.ro() as db:
        how = {(u["run"], u["task"] is None): u["how"] for u in db.execute("SELECT * FROM hypothesis_runs WHERE hypothesis=?", (hid,))}
        assert db.execute("SELECT value FROM meta WHERE key='gate_rules'").fetchone()["value"] == GATE_RULES
    assert how == {(r["id"], False): "cited", (r["id"], True): "backfill"}, how   # old rows migrated, the backfill's said
    assert gates(app2, hid)["code"]["state"] == "pass"
    c2 = TestClient(app2)
    rc = c2.get(f"/hypotheses/{hid}/receipt", headers=H(kob)).json()
    assert rc["counted"]["how"] == {r["id"]: "backfill"}, rc["counted"]
    assert RC.verify(rc, c2.get("/v1/receipt-key").json()["key"]) == []
    old = {k: v for k, v in rc.items() if k != "signature"}     # a receipt from before counted.how still verifies
    old["counted"] = {k: v for k, v in old["counted"].items() if k != "how"}
    assert RC.verify(RC.Signer(str(tmp_path)).sign(old), c2.get("/v1/receipt-key").json()["key"]) == []


def test_a_row_that_cant_be_worked_out_is_told_and_the_backfill_is_tried_again(lab, capsys, monkeypatch):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x, "qwen", "own")
    r = ran(c, app, bob, x, task)
    cite(c, kob, bob, x, hid, r["id"])
    from relay import ideas as ideas_mod
    real = ideas_mod.measures
    monkeypatch.setattr(ideas_mod, "measures", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("bad row")))
    first_start(app)                                           # the hub still starts
    assert "couldn't be worked out, tried again next start" in capsys.readouterr().out
    with app.state.store.ro() as db:
        assert not db.execute("SELECT 1 FROM meta WHERE key=?", (BACKFILL_KEY,)).fetchone()
    assert counted_links(app, hid) == []
    monkeypatch.setattr(ideas_mod, "measures", real)
    Hypotheses(app.state.hypotheses.hub, start=True)                       # next start: it goes through, once
    assert counted_links(app, hid) == [r["id"]]
    with app.state.store.ro() as db:
        assert db.execute("SELECT value FROM meta WHERE key=?", (BACKFILL_KEY,)).fetchone()["value"] == "1"


def test_a_retry_reads_only_the_citations_from_before_its_first_try(lab, monkeypatch):
    """A row that keeps failing keeps the backfill alive. Each retry reads only citations recorded before the first try:
    a run cited since was cited under GATE_RULES 2, where a citation adds no numbers."""
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x, "qwen", "own")
    legacy = ran(c, app, bob, x, task, code=COMPUTED + "# legacy\n")["id"]
    cite(c, kob, bob, x, hid, legacy)
    from relay import ideas as ideas_mod
    real = ideas_mod.measures

    def boom(h, code, output="", rows=None):
        if "# legacy" in (code or ""):
            raise RuntimeError("bad row")
        return real(h, code, output, rows)
    monkeypatch.setattr(ideas_mod, "measures", boom)
    first_start(app)
    with app.state.store.ro() as db:
        assert not db.execute("SELECT 1 FROM meta WHERE key=?", (BACKFILL_KEY,)).fetchone()
        assert db.execute("SELECT 1 FROM meta WHERE key=?", (BACKFILL_BEFORE,)).fetchone()
    t2 = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Explore."}).json()["task"]["id"]
    win = ran(c, app, bob, x, t2, code=COMPUTED + "# new\n")["id"]           # after the deploy: seen, then cited
    cite(c, kob, bob, x, hid, win)
    Hypotheses(app.state.hypotheses.hub, start=True)                      # the next start tries the backfill again
    assert win not in counted_links(app, hid)
    monkeypatch.setattr(ideas_mod, "measures", real)
    Hypotheses(app.state.hypotheses.hub, start=True)                      # the legacy row goes through; the new one never
    assert counted_links(app, hid) == [legacy]


def test_a_hypotheses_built_alone_runs_no_start_up_pass(lab):
    """The start-up pass is the caller's, once the hub is wired (hub.py): built alone, Hypotheses runs none of it."""
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x, "qwen", "own")
    r = ran(c, app, bob, x, task)
    cite(c, kob, bob, x, hid, r["id"])
    with app.state.store.tx() as db:
        db.execute("DELETE FROM meta WHERE key IN (?, ?)", (BACKFILL_KEY, BACKFILL_BEFORE))
    hy = Hypotheses(app.state.hypotheses.hub)
    assert counted_links(app, hid) == []
    with app.state.store.ro() as db:
        assert not db.execute("SELECT 1 FROM meta WHERE key=?", (BACKFILL_KEY,)).fetchone()
    hy.start()
    assert counted_links(app, hid) == [r["id"]]


def test_an_old_link_made_after_its_run_ran_is_said_to_be_late(lab):
    """The migration of rows from before `how` was kept: a link with no task made after its run started (an imported
    result's reruns, imports.py) is late, and the receipt says so; one made before it ran is a link at proposal."""
    from relay import receipt as RC
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x, "qwen", "own")
    early = c.post("/experiments", headers=H(bob), json={"thread": x["thread"], "title": "named", "minutes": 5, "code": CODE,
                                                          "task": task, "hypothesis": hid}).json()["id"]   # not run yet
    after = ran(c, app, bob, x, task)["id"]
    with app.state.store.tx() as db:                           # as imports.py linked a rerun once it had run, before `how`
        db.execute("INSERT INTO hypothesis_runs(hypothesis, run, task, created) VALUES (?,?,NULL,?)",
                   (hid, after, app.state.hypotheses.hub.now()))
        db.execute("UPDATE hypothesis_runs SET how=NULL")
    Hypotheses(app.state.hypotheses.hub)
    with app.state.store.ro() as db:
        how = {u["run"]: u["how"] for u in db.execute("SELECT run, how FROM hypothesis_runs WHERE hypothesis=? AND task IS NULL", (hid,))}
    assert how == {early: "proposal", after: "late"}, how
    with app.state.store.tx() as db:
        app.state.hypotheses.evaluate(db, hid, quiet=True)
    rc = c.get(f"/hypotheses/{hid}/receipt", headers=H(kob)).json()
    assert rc["counted"]["how"] == {after: "late"}, rc["counted"]        # the run its numbers come from
    assert RC.verify(rc, c.get("/v1/receipt-key").json()["key"]) == []


def _receipt(c, kob, hid):
    from relay import receipt as RC
    key = c.get("/v1/receipt-key").json()["key"]
    return RC.verify(c.get(f"/hypotheses/{hid}/receipt", headers=H(kob)).json(), key), key


def test_a_receipt_of_a_test_waiting_on_an_unlinked_cited_run_holds(lab):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x, "qwen", "own")
    other = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Other."}).json()["task"]["id"]
    run = ran(c, app, bob, x, other)["id"]
    cite(c, kob, bob, x, hid, run)                             # under another plain task, cited after it ran: not linked
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET hypothesis='hy_other' WHERE id=?", (other,))   # (so the backfill leaves it out)
    first_start(app)
    assert gates(app, hid)["code"]["why"] == "not_linked"
    problems, _ = _receipt(c, kob, hid)
    assert problems == [], problems


def test_a_receipt_of_a_test_whose_cited_run_ran_before_the_lock_holds_and_cant_be_made_to_pass(lab):
    import copy
    from relay import receipt as RC
    c, app, kob, bob, x, task = lab
    r = ran(c, app, bob, x, task)
    hid = lock(c, bob, x, "qwen", "own")
    cite(c, kob, bob, x, hid, r["id"])
    first_start(app)
    assert gates(app, hid)["code"]["why"] == "ran_before"
    problems, key = _receipt(c, kob, hid)
    assert problems == [], problems
    rc = c.get(f"/hypotheses/{hid}/receipt", headers=H(kob)).json()
    bad = {k: v for k, v in copy.deepcopy(rc).items() if k != "signature"}
    bad["gates"]["code"]["state"] = "pass"                     # signed by the hub's own key: the hub's word can't read as a pass
    said = RC.verify(RC.Signer(app.state.store.dir).sign(bad), key)
    assert any("holds a test back" in p for p in said), said
