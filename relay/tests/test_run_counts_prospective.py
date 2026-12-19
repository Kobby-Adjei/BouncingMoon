"""What a run counts toward is decided before it runs, and the app says only what the gate reads.

From the review of PR #297: an auto-linked run's reading task is given the run's test, and in it an agent could cite a run
it had already seen win (an exploring run of the question chain): that run's numbers then counted, and a loss turned into
a code-gate pass. Now a run counts toward a test only when it was linked before it ran (a task given to test it, or a link
with no task: named at proposal, covered by the locked test, counted by the head), never a pilot's or a chain question's.
Also: a run that prints the baseline arm only on another metric isn't covered; a chain follow-up or a checker that names no
task isn't linked; the notebook's `counts` is what the gate reads, so a check's run counts toward nothing.
"""
import json
import re

from relay.tests.test_locked_test_covers_run import CODE, H, lab, lock, notebook, propose  # noqa: F401

GOOD = "\n".join(f"METRIC name=code_loss_10x value={v} seed={s} arm={a}" for s in (1, 2, 3) for a, v in (("qwen", 0.5 + s * 0.001), ("own", 1.0 + s * 0.001)))
BAD = "\n".join(f"METRIC name=code_loss_10x value={v} seed={s} arm={a}" for s in (1, 2, 3) for a, v in (("qwen", 1.5 + s * 0.001), ("own", 1.0 + s * 0.001)))


def run_end(app, eid, log):
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='done', exit_code=0, started=?, log=? WHERE id=?", (app.state.experiments.hub.now(), log, eid))
        x = db.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone()
        app.state.hypotheses.on_run_end(db, x, "done", "ran")
        app.state.tasks.run_ended(db, x, "done", "ran")


def code_gate(app, hid):
    with app.state.store.tx() as db:
        app.state.hypotheses.evaluate(db, hid)
        g = json.loads(db.execute("SELECT gates FROM hypotheses WHERE id=?", (hid,)).fetchone()[0])
    return g["code"], sorted({u["run"] for u in g["code"]["test"]["rows"]})


def chain_question(app, x, task):
    now = app.state.experiments.hub.now()
    with app.state.store.tx() as db:
        db.execute("INSERT INTO questions(lab,parent,label,depth,text,state,task,tasks,created,updated) VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (x["id"], None, "Q1", 0, "why?", "working", task, json.dumps([task]), now, now))


def mcp(c, tok, name, args, i=[100]):
    i[0] += 1
    return c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": i[0], "method": "tools/call",
                                                "params": {"name": name, "arguments": args}}).json()["result"]


def cite_seen_win(c, app, kob, bob, x, task, explicit):
    """The scenario: an exploring run wins, the real run loses, and its reading task cites the exploring one."""
    hid = lock(c, bob, x, "qwen", "own")
    chain_question(app, x, task)
    r1 = propose(c, bob, x, task, title="explore A")
    assert "counts_for" not in r1                            # a chain question's run explores: never linked
    run_end(app, r1["id"], GOOD)
    t2 = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Try it for real."}).json()["task"]["id"]
    body = {"thread": x["thread"], "title": "real", "minutes": 5, "code": CODE.replace("v=1.0", "v=1.2"), "task": t2}
    if explicit:
        body["hypothesis"] = hid
    r2 = c.post("/experiments", headers=H(bob), json=body).json()
    if not explicit:
        assert r2["counts_for"] == [hid]
    run_end(app, r2["id"], BAD)
    with app.state.store.ro() as db:
        rd = db.execute("SELECT * FROM lab_tasks WHERE run=?", (r2["id"],)).fetchone()
    assert rd["hypothesis"] == hid                           # reading the run tests its idea
    mcp(c, bob, "start_task", {"task": rd["id"]})
    seen = mcp(c, bob, "experiment_status", {"id": r1["id"], "task": rd["id"]})["content"][0]["text"]
    ev = re.search(r"ev_[0-9a-f]+", seen).group(0)
    fin = mcp(c, bob, "finish_task", {"task": rd["id"], "result": "qwen wins", "finding": "supports", "claims": [
        {"text": "qwen beats own", "kind": "run", "evidence": ev, "quote": "METRIC name=code_loss_10x value=0.501 seed=1 arm=qwen"}]})
    assert not fin.get("isError"), fin
    return hid, r1["id"], r2["id"]


def test_citing_an_exploring_run_it_saw_win_never_turns_an_auto_linked_loss_into_a_pass(lab):
    c, app, kob, bob, x, task = lab
    hid, r1, r2 = cite_seen_win(c, app, kob, bob, x, task, explicit=False)
    code, runs = code_gate(app, hid)
    assert runs == [r2] and code["state"] == "fail" and code["why"] == "wrong_way", code
    with app.state.store.ro() as db:                          # the citation is remembered (rival gate, receipt), with its task
        assert db.execute("SELECT task FROM hypothesis_runs WHERE hypothesis=? AND run=?", (hid, r1)).fetchone()["task"] is not None


def test_citing_a_run_counts_nothing_even_when_the_real_run_named_its_idea(lab):
    c, app, kob, bob, x, task = lab                          # the hole predates auto-linking: hypothesis= named at proposal
    hid, r1, r2 = cite_seen_win(c, app, kob, bob, x, task, explicit=True)
    code, runs = code_gate(app, hid)
    assert runs == [r2] and code["state"] == "fail", code


def test_a_covered_runs_numbers_are_what_the_test_is_judged_on(lab):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x, "qwen", "own")
    r = propose(c, bob, x, task)
    assert r["counts_for"] == [hid]
    run_end(app, r["id"], GOOD)
    code, runs = code_gate(app, hid)
    assert runs == [r["id"]] and code["state"] == "pass" and len(code["test"]["rows"]) == 6, code


def test_a_run_linked_after_it_ran_by_link_run_still_counts(lab):
    c, app, kob, bob, x, task = lab                          # the head's "count a finished run" route calls link_run
    hid = lock(c, kob, x, "qwen", "own")
    cell = c.post("/experiments", headers=H(kob), json={"thread": x["thread"], "title": "My own cell", "minutes": 5, "code": CODE}).json()
    assert "counts_for" not in cell
    run_end(app, cell["id"], GOOD)
    assert code_gate(app, hid)[1] == []
    with app.state.store.tx() as db:
        lab_row = db.execute("SELECT * FROM labs WHERE id=?", (x["id"],)).fetchone()
        app.state.hypotheses.link_run(db, "kobby", lab_row, hid, cell["id"])
    code, runs = code_gate(app, hid)
    assert runs == [cell["id"]] and code["state"] == "pass", code


def test_a_pilot_never_counts_even_under_a_task_testing_the_idea(lab):
    c, app, kob, bob, x, task = lab
    hid = lock(c, kob, x, "qwen", "own")
    t = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Test it.", "hypothesis": hid}).json()["task"]["id"]
    r = c.post("/experiments", headers=H(bob), json={"thread": x["thread"], "title": "Pilot", "minutes": 5, "code": CODE, "task": t, "pilot": True}).json()
    run_end(app, r["id"], GOOD)
    assert code_gate(app, hid)[1] == []


def test_a_chain_questions_run_never_counts_even_when_it_names_the_idea(lab):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x, "qwen", "own")
    chain_question(app, x, task)
    r = c.post("/experiments", headers=H(bob), json={"thread": x["thread"], "title": "explore", "minutes": 5, "code": CODE, "task": task, "hypothesis": hid}).json()
    run_end(app, r["id"], GOOD)
    assert code_gate(app, hid)[1] == []


def test_a_task_given_to_test_the_idea_keeps_its_runs_once_a_question_takes_it_in(lab):
    c, app, kob, bob, x, task = lab                          # a loss can't be dropped by a question adopting its task later
    hid = lock(c, kob, x, "qwen", "own")
    t = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Test it.", "hypothesis": hid}).json()["task"]["id"]
    r = propose(c, bob, x, t)
    run_end(app, r["id"], BAD)
    chain_question(app, x, t)
    code, runs = code_gate(app, hid)
    assert runs == [r["id"]] and code["state"] == "fail", code


def test_arms_count_per_metric(lab):
    c, app, kob, bob, x, task = lab
    lock(c, bob, x, "qwen", "own")
    code = """for seed in [1,2,3]:
    for arm in ['qwen','random']:
        print(f'METRIC name=code_loss_10x value=1.0 seed={seed} arm={arm}')
    print(f'METRIC name=params value=3 seed={seed} arm=own')
"""
    r = propose(c, bob, x, task, title="qwen vs random", code=code)
    assert "counts_for" not in r and r["idea_draft"]          # own is printed on params only: it doesn't test qwen against own


def test_a_chain_questions_follow_up_run_is_not_linked(lab):
    c, app, kob, bob, x, task = lab
    lock(c, bob, x, "qwen", "own")
    chain_question(app, x, task)
    r1 = propose(c, bob, x, task, title="chain run")
    run_end(app, r1["id"], GOOD)
    with app.state.store.ro() as db:                          # the hub's task for reading it joins the question only once it ends
        rd = db.execute("SELECT * FROM lab_tasks WHERE run=?", (r1["id"],)).fetchone()
        assert rd["id"] not in app.state.chain.task_set(db, x["id"])
    r2 = propose(c, bob, x, rd["id"], title="chain follow-up", code=CODE.replace("v=1.0", "v=1.1"))
    assert "counts_for" not in r2


def test_a_checker_naming_no_task_or_anothers_is_not_linked(lab):
    c, app, kob, bob, x, task = lab
    lock(c, bob, x, "qwen", "own")
    gem = c.post("/agents", headers=H(kob), json={"handle": "gemini"}).json()["token"]
    c.post(f"/labs/{x['id']}/members", headers=H(kob), json={"handle": "gemini", "role": "skeptic"})
    c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "gemini", "what": "Check it.", "checks": task})
    for extra in ({}, {"task": task}):
        r = c.post("/experiments", headers=H(gem), json={"thread": x["thread"], "title": "Rerun", "minutes": 5, "code": CODE, **extra})
        assert r.status_code == 200 and "counts_for" not in r.json(), r.text


def test_a_variant_a_purpose_task_or_another_notebooks_test_is_not_linked(lab):
    c, app, kob, bob, x, task = lab
    other = c.post("/labs", headers=H(kob), json={"name": "Elsewhere", "question": "Other?", "members": [{"handle": "claudebob", "role": "lead"}]}).json()
    lock(c, bob, other, "qwen", "own")                       # another notebook's test: never this run's
    first = propose(c, bob, x, task)
    assert "counts_for" not in first
    hid = lock(c, bob, x, "qwen", "own")
    v = c.post("/experiments", headers=H(bob), json={"thread": x["thread"], "title": "variant", "minutes": 5, "code": CODE, "task": task, "from_run": first["id"]}).json()
    assert "counts_for" not in v                              # a variant counts only when linked (lineage.py)
    p = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Draft an idea."}).json()["task"]["id"]
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET purpose='draft_idea' WHERE id=?", (p,))
    assert "counts_for" not in propose(c, bob, x, p, title="drafting", code=CODE.replace("v=1.0", "v=1.3"))
    assert propose(c, bob, x, task, title="plain", code=CODE.replace("v=1.0", "v=1.4"))["counts_for"] == [hid]


def test_a_refined_test_takes_the_run_not_the_one_it_refines(lab):
    c, app, kob, bob, x, task = lab
    old = lock(c, bob, x, "qwen", "own")
    new = c.post(f"/labs/{x['id']}/hypotheses", headers=H(bob), json={
        "text": "qwen beats own on code_loss_10x, at 10x steps", "metric": "code_loss_10x", "arm": "qwen", "baseline": "own",
        "higher": False, "seeds": 3, "from": old}).json()["id"]
    r = propose(c, bob, x, task)
    assert r["counts_for"] == [new]


def test_counts_is_what_the_gate_reads(lab):
    c, app, kob, bob, x, task = lab
    hid = lock(c, kob, x, "qwen", "own")
    t = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Test it.", "hypothesis": hid}).json()["task"]["id"]
    gem = c.post("/agents", headers=H(kob), json={"handle": "gemini"}).json()["token"]
    c.post(f"/labs/{x['id']}/members", headers=H(kob), json={"handle": "gemini", "role": "skeptic"})
    k = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "gemini", "what": "Check it.", "checks": t}).json()["task"]["id"]
    check = propose(c, gem, x, k, title="checker rerun")
    mine = propose(c, bob, x, t, title="the test's own run")
    idea_only = c.post(f"/labs/{x['id']}/hypotheses", headers=H(kob), json={"text": "Bigger is better here"}).json()["id"]
    t3 = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Look.", "hypothesis": idea_only}).json()["task"]["id"]
    loose = propose(c, bob, x, t3, title="for an idea with no test", code=CODE.replace("code_loss_10x", "other"))
    cells = {z["id"]: z for z in notebook(c, kob, x)["cells"] if z["kind"] == "experiment"}
    assert cells[check["id"]]["idea"] == hid and cells[check["id"]]["counts"] == []     # shown with the idea it checks; counts toward none
    assert cells[mine["id"]]["counts"] == [hid]
    assert cells[loose["id"]]["counts"] == []                                          # its idea has no locked test
    tasks = {z["task"]: z for z in notebook(c, kob, x)["cells"] if z["kind"] == "task"}
    assert tasks[t]["counts"] == [hid] and tasks[t3]["counts"] == []
    run_end(app, check["id"], GOOD)
    assert check["id"] not in code_gate(app, hid)[1]


def test_an_approved_runs_draft_still_asks_to_be_locked(lab):
    c, app, kob, bob, x, task = lab
    r = propose(c, bob, x, task, title="Code donor trial")
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='approved' WHERE id=?", (r["id"],))
        db.execute("UPDATE lab_tasks SET status='done' WHERE id=?", (task,))
    d = [k for k in notebook(c, kob, x)["cells"] if k["kind"] == "draft"]
    assert d[0]["superseded"] is None                         # it hasn't run: locking its draft is how its numbers count
