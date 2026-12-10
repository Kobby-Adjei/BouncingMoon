"""Lineage: where each run came from. A version is the same experiment edited; a variant is a branch, its own run, that
counts toward an idea only when linked to it; an agent that opens another's run and then runs code builds on it (or
checks it); the Runs tree, two runs compared, the runs a verdict counted, ideas that refine ideas, and the proof file
carrying the chain, still verifying."""
import copy
import json
import re

import pytest

from relay import lineage, readonly, receipt as RC
from relay.tests.test_experiments import lab, tool  # noqa: F401  (lab is a fixture)
from relay.tests.test_hosted import H, until  # noqa: F401
from relay.tests.test_hypotheses import board, give  # noqa: F401  (board is a fixture)
from relay.tests.test_notebook import cloud, metric_code
from relay.tests.test_review_fixes_4 import blind_lab


def nb(c, tok, lab_id):
    return c.get(f"/labs/{lab_id}/notebook", headers=H(tok)).json()


def idea(c, kobby, labx, text="Annealing lowers ECE", **kw):
    return c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": text, "metric": "ece", "arm": "anneal",
                                                                             "baseline": "smooth", "higher": False, "seeds": 3, **kw}).json()


def ran(c, kobby, labx, code, **kw):
    x = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Anneal", "minutes": 2, "code": code, **kw})
    assert x.status_code == 200, x.text
    x = x.json()
    c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={})
    until(lambda: c.get(f"/experiments/{x['id']}", headers=H(kobby)).json()["status"] == "done", 20)
    return x


def links(app, lab_id):
    with app.state.store.ro() as cx:
        return {(e["from_run"], e["to_run"], e["kind"]) for e in lineage.edges(cx, lab_id)}


def agent(app, labx, who, name, args, task):
    return app.state.hosted.call(who, {"id": labx["id"], "thread": labx["thread"], "head": "kobby"}, name, args, task)


def code_run(out):
    return re.search(r"code_run:\d+", out).group()


# ------------------------------------------------------------------ versions and variants
def test_a_variant_is_its_own_run_and_counts_only_when_linked(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    cloud(c, app, kobby, labx)
    h = idea(c, kobby, labx)
    first = ran(c, kobby, labx, metric_code([0.171, 0.166, 0.178], [0.148, 0.143, 0.151]), hypothesis=h["id"])
    # an edit: the same experiment, a new version; the first value per (arm, seed) still counts
    v2 = ran(c, kobby, labx, metric_code([0.9, 0.9, 0.9], [0.1, 0.1, 0.1]), hypothesis=h["id"], replaces=first["id"])
    # a variant: a branch from the first run's code, not linked to the idea: its numbers don't count
    var = ran(c, kobby, labx, metric_code([0.5, 0.5, 0.5], [0.2, 0.2, 0.2], first=3), from_run=first["id"])
    test = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["gates"]["code"]["test"]
    assert {r["run"] for r in test["rows"]} == {first["id"]} and var["id"] not in {r["run"] for r in test["all_rows"]}
    assert var["from_run"] == first["id"] and not var["replaces"]
    assert links(app, lid) >= {(v2["id"], first["id"], "version"), (var["id"], first["id"], "variant")}
    cells = nb(c, kobby, lid)
    code = [x for x in cells["cells"] if x["kind"] == "experiment"]
    assert [x["id"] for x in code] == [v2["id"], var["id"]]                   # the variant is a cell of its own
    assert code[0]["label"] == "run 1 v2" and code[0]["versions"][0]["label"] == "run 1" and code[1]["label"] == "run 2"
    assert code[1]["from_run"] == first["id"] and cells["labels"][first["id"]] == "run 1"
    # linked to the idea under the usual rules, a variant's numbers are eligible like any run's
    var2 = ran(c, kobby, labx, metric_code([0.5, 0.5, 0.5], [0.2, 0.2, 0.2], first=3), from_run=first["id"], hypothesis=h["id"])
    test = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["gates"]["code"]["test"]
    assert var2["id"] in {r["run"] for r in test["all_rows"]} and {r["run"] for r in test["rows"]} == {first["id"]}
    # a run is a version or a variant, never both; and a variant starts from a run of this notebook
    both = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "x", "code": "print(1)", "replaces": first["id"], "from_run": first["id"]})
    assert both.status_code == 400 and "not both" in both.json()["detail"]
    other = c.post("/labs", headers=H(kobby), json={"name": "Other", "question": "Else?"}).json()
    far = c.post("/experiments", headers=H(kobby), json={"thread": other["thread"], "title": "x", "code": "print(1)", "from_run": first["id"]})
    assert far.status_code == 400 and "isn't a run in this lab" in far.json()["detail"]


# ------------------------------------------------------------------ agents building on each other
def test_an_agent_that_opens_a_run_and_then_runs_code_builds_on_it(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    cloud(c, app, kobby, labx)
    t1 = give(app, lid, "claude", "Measure it.")
    mine = code_run(agent(app, labx, "claude", "run_code", {"code": metric_code([0.17, 0.16, 0.18], [0.15, 0.14, 0.15])}, t1))
    # gpt opens claude's run in its own task, then runs code there: an edge from the new run to the one it read
    t2 = give(app, lid, "gpt", "Try it larger.")
    agent(app, labx, "gpt", "experiment_status", {"id": mine}, t2)
    theirs = code_run(agent(app, labx, "gpt", "run_code", {"code": "print('larger')"}, t2))
    assert (theirs, mine, "builds_on") in links(app, lid)
    # a run in a task that opened nothing builds on nothing; its own earlier runs never count as building on someone
    t3 = give(app, lid, "gpt", "Something else.")
    alone = code_run(agent(app, labx, "gpt", "run_code", {"code": "print(1)"}, t3))
    again = code_run(agent(app, labx, "gpt", "run_code", {"code": "print(2)"}, t3))
    assert not [e for e in links(app, lid) if e[0] in (alone, again)]
    # named: a run of this lab is recorded as named; one that isn't is refused before anything runs
    named = code_run(agent(app, labx, "gpt", "run_code", {"code": "print(3)", "builds_on": [mine]}, t3))
    assert (named, mine, "builds_on") in links(app, lid)
    with app.state.store.ro() as cx:
        n = cx.execute("SELECT COUNT(*) FROM code_runs").fetchone()[0]
    with pytest.raises(Exception) as e:
        agent(app, labx, "gpt", "run_code", {"code": "print(4)", "builds_on": ["code_run:999"]}, t3)
    assert "isn't a run in this lab that you can see" in str(e.value)
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT COUNT(*) FROM code_runs").fetchone()[0] == n
    # the notebook says it: the from line's data, only runs this reader can see
    cell = next(x for x in nb(c, kobby, lid)["cells"] if x.get("ref") == theirs)
    assert cell["builds_on"] == [mine] and cell["task"] == t2 and cell["label"].startswith("run ")


def test_a_check_that_runs_code_is_labelled_as_a_check_of_the_run(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    cloud(c, app, kobby, labx)
    h = idea(c, kobby, labx)
    t1 = give(app, lid, "claude", "Test it.", hypothesis=h["id"])
    first = code_run(agent(app, labx, "claude", "run_code", {"code": metric_code([0.171, 0.166, 0.178], [0.148, 0.143, 0.151])}, t1))
    k = give(app, lid, "gpt", "Check it on new seeds.", checks=t1)
    # it never opened the run: the check still points at the checked task's run
    redo = code_run(agent(app, labx, "gpt", "run_code", {"code": metric_code([0.17, 0.16, 0.18], [0.15, 0.14, 0.15], first=5)}, k))
    assert (redo, first, "check") in links(app, lid)
    cells = nb(c, kobby, lid)
    cell = next(x for x in cells["cells"] if x.get("ref") == redo)
    assert cell["checks"] == [first] and cell["check_seeds"] == "on new seeds" and cell["check"]
    # the Runs tree: idea → task → run, with the check nested under the run it checks
    tree = cells["runs"]["tree"]
    top = next(n for n in tree if n["kind"] == "idea" and n["idea"] == h["id"])
    task = next(n for n in top["children"] if n["kind"] == "task" and n["task"] == t1)
    run = task["children"][0]
    assert run["ref"] == first and run["state"] == "ok" and run["metric"] == "Δ -0.0243" and run["by"] == "claude"
    assert [(k_["ref"], k_["rel"]) for k_ in run["children"]] == [(redo, "check")]


# ------------------------------------------------------------------ the Runs tree, compare, counted
def test_the_runs_tree_holds_versions_variants_and_refined_ideas(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    cloud(c, app, kobby, labx)
    h = idea(c, kobby, labx)
    first = ran(c, kobby, labx, metric_code([0.171, 0.166, 0.178], [0.148, 0.143, 0.151]), hypothesis=h["id"])
    v2 = ran(c, kobby, labx, metric_code([0.171, 0.166, 0.178], [0.148, 0.143, 0.151]) + "\nprint('v2')", hypothesis=h["id"], replaces=first["id"])
    var = ran(c, kobby, labx, "print('variant')", from_run=first["id"])
    deeper = c.post(f"/labs/{lid}/hypotheses", headers=H(kobby), json={"text": "Annealing lowers ECE at 34 layers", "from": h["id"]}).json()
    assert deeper["from"] == h["id"]
    tree = nb(c, kobby, lid)["runs"]["tree"]
    top = next(n for n in tree if n["kind"] == "idea" and n["idea"] == h["id"])
    run = next(n for n in top["children"] if n["kind"] == "run")
    assert run["ref"] == v2["id"] and run["label"] == "run 1 v2" and [v["label"] for v in run["versions"]] == ["v1"]
    assert [(k["ref"], k["rel"], k["label"]) for k in run["children"]] == [(var["id"], "variant", "run 2")]
    assert any(n["kind"] == "idea" and n["idea"] == deeper["id"] and n["from"] == h["id"] for n in top["children"])
    # hidden: a hidden run leaves the tree (and keeps every other run's name)
    c.post(f"/labs/{lid}/hidden", headers=H(kobby), json={"cell": var["id"]})
    seen = nb(c, kobby, lid)
    run = next(n for n in seen["runs"]["tree"][0]["children"] if n["kind"] == "run")
    assert run["children"] == [] and seen["labels"][var["id"]] == "run 2"


def test_two_runs_compared_and_the_runs_a_verdict_counted(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    cloud(c, app, kobby, labx)
    h = idea(c, kobby, labx)
    a = ran(c, kobby, labx, metric_code([0.171, 0.166, 0.178], [0.148, 0.143, 0.151]), hypothesis=h["id"])
    b = ran(c, kobby, labx, metric_code([0.171, 0.166, 0.178], [0.140, 0.141, 0.139]).replace("print('done')", "print('done, again')"), from_run=a["id"])
    d = c.get(f"/labs/{lid}/compare", params={"a": a["id"], "b": b["id"]}, headers=H(kobby)).json()
    assert d["a"]["ref"] == a["id"] and d["metric"] == "ece" and d["test"]["arm"] == "anneal"
    assert d["removed"] == 4 and d["added"] == 4 and not d["same_code"]
    assert [x["op"] for x in d["diff"]].count(" ") == 3                     # the three smooth lines are the same
    rows = {(r["arm"], r["seed"]): (r["a"], r["b"]) for r in d["rows"]}
    assert rows[("anneal", "0")] == (0.148, 0.14) and rows[("smooth", "2")] == (0.178, 0.178) and len(rows) == 6
    # someone outside the notebook, a run of another notebook: nothing
    other = c.post("/labs", headers=H(kobby), json={"name": "Other", "question": "Else?"}).json()
    assert c.get(f"/labs/{other['id']}/compare", params={"a": a["id"], "b": b["id"]}, headers=H(kobby)).status_code == 404
    assert c.get(f"/labs/{lid}/compare", params={"a": a["id"], "b": "ex_nope"}, headers=H(kobby)).status_code == 404
    # the verdict lists exactly which runs it counted, with their seeds: the gate's own rows
    x = next(i for i in nb(c, kobby, lid)["ideas"] if i["id"] == h["id"])
    assert x["counted"] == [{"run": a["id"], "seeds": ["0", "1", "2"], "n": 6}]
    assert lineage.seed_words(["0", "1", "2"]) == "seeds 0–2" and lineage.seed_words(["1", "3", "7"]) == "seeds 1, 3 and 7"


def test_the_plain_lcs_diff():
    d = lineage.lcs_diff(["a", "b", "c", "d"], ["a", "x", "c", "d", "e"])
    assert [(op, t) for op, _, _, t in d] == [(" ", "a"), ("+", "x"), ("-", "b"), (" ", "c"), (" ", "d"), ("+", "e")] or \
        [(op, t) for op, _, _, t in d] == [(" ", "a"), ("-", "b"), ("+", "x"), (" ", "c"), (" ", "d"), ("+", "e")]
    assert [x[1] for x in d if x[0] != "+"] == [1, 2, 3, 4] and [x[2] for x in d if x[0] != "-"] == [1, 2, 3, 4, 5]
    assert lineage.lcs_diff([], []) == [] and all(op == " " for op, *_ in lineage.lcs_diff(["q"] * 5, ["q"] * 5))


# ------------------------------------------------------------------ refines
def test_ideas_that_refine_ideas(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    h = idea(c, kobby, labx)
    bad = c.post(f"/labs/{lid}/hypotheses", headers=H(kobby), json={"text": "Something deeper", "from": "hy_nope"})
    assert bad.status_code == 400 and "isn't an idea in this lab" in bad.json()["detail"]
    said = agent(app, labx, "claude", "propose_hypothesis", {"text": "Annealing lowers ECE most at 34 layers", "from": h["id"]}, None)
    hid = re.search(r"hy_[0-9a-f]{10}", said).group()
    x = c.get(f"/hypotheses/{hid}", headers=H(kobby)).json()
    assert x["from"] == h["id"]
    tree = nb(c, kobby, lid)["runs"]["tree"]
    assert [n["idea"] for n in tree] == [h["id"]] and tree[0]["children"][0]["idea"] == hid
    page = readonly.Page(nb(c, kobby, lid)).cells()
    assert "refines:" in page


# ------------------------------------------------------------------ the proof file carries the chain
def test_the_proof_file_carries_each_counted_runs_chain_and_still_verifies(board, tmp_path):
    c, app, kobby, labx = board
    lid = labx["id"]
    cloud(c, app, kobby, labx)
    h = idea(c, kobby, labx)
    base = ran(c, kobby, labx, "print('first try')")
    t1 = give(app, lid, "claude", "Test it.", hypothesis=h["id"])
    agent(app, labx, "claude", "experiment_status", {"id": base["id"]}, t1)
    a = ran(c, kobby, labx, metric_code([0.171, 0.166, 0.178], [0.148, 0.143, 0.151]), hypothesis=h["id"], from_run=base["id"])
    v2 = ran(c, kobby, labx, metric_code([0.171, 0.166, 0.178], [0.148, 0.143, 0.151], first=3), hypothesis=h["id"], replaces=a["id"],
             builds_on=[base["id"]])
    key = c.get("/v1/receipt-key").json()["key"]
    r = c.get(f"/hypotheses/{h['id']}/receipt", headers=H(kobby)).json()
    assert RC.verify(r, key) == []
    chain = {x["run"]: x for x in r["lineage"]}
    assert set(chain) == {a["id"]}                                          # the counted run (v2's seeds came later)
    assert chain[a["id"]]["versions"][-1]["id"] == a["id"] and chain[a["id"]]["variant_of"]["run"] == base["id"]
    with app.state.store.ro() as cx:
        code = cx.execute("SELECT code FROM experiments WHERE id=?", (a["id"],)).fetchone()["code"]
    assert chain[a["id"]]["versions"][-1]["code_sha256"] == lineage.sha(code) and "lineage" in r["attested"]
    # a version that counts carries every version before it, and what it named as building on
    c.post(f"/hypotheses/{h['id']}/decide", headers=H(kobby), json={"status": "reopen", "reason": ""})
    with app.state.store.ro() as cx:
        part = lineage.chain(cx, v2["id"])
    assert [v["id"] for v in part["versions"]] == [a["id"], v2["id"]] and part["builds_on"][0]["id"] == base["id"]
    # changed after signing: it fails; a chain that doesn't end at its run fails even when signed again
    bad = copy.deepcopy(r)
    bad["lineage"][0]["versions"][-1]["code_sha256"] = "0" * 64
    assert any("signature" in p for p in RC.verify(bad, key))
    s = RC.Signer(str(tmp_path))
    body = {k: v for k, v in r.items() if k != "signature"}
    body["lineage"] = []
    assert any("lineage isn't in the receipt" in p for p in RC.verify(s.sign(body), s.public.hex()))
    body = json.loads(json.dumps({k: v for k, v in r.items() if k != "signature"}))
    assert RC.verify(s.sign(body), s.public.hex()) == []


# ------------------------------------------------------------------ a blind step, permissions, the shared page
def test_builds_on_respects_a_blind_step_and_the_lab(lab):
    c, app, t, thread = lab
    n, _ = blind_lab(c, app, t, thread)
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET status='working' WHERE id=?", (n,))
    x = tool(c, t["claude"], "run_experiment", {"lab": thread, "title": "Alone", "code": "print(1)", "task": n})
    assert not x["isError"], x
    hidden = x["structuredContent"]["id"]
    # codex searches alone too: it can't build on claude's run in this step, nor name a run that isn't in the lab
    no = tool(c, t["codex"], "run_experiment", {"lab": thread, "title": "Mine", "code": "print(2)", "builds_on": [hidden]})
    assert no["isError"] and "isn't a run in this lab that you can see" in no["content"][0]["text"]
    assert tool(c, t["codex"], "run_experiment", {"lab": thread, "title": "Mine", "code": "print(2)", "builds_on": "ex_nope"})["isError"]
    # a variant from it is refused the same way; the head sees the whole lab
    no = c.post("/experiments", headers=H(t["codex"]), json={"lab": thread, "title": "x", "code": "print(1)", "from_run": hidden})
    assert no.status_code == 400 and "isn't a run in this lab that you can see" in no.json()["detail"]
    ok = c.post("/experiments", headers=H(t["kobby"]), json={"lab": thread, "title": "Head", "code": "print(3)", "builds_on": [hidden]})
    assert ok.status_code == 200, ok.text
    assert (ok.json()["id"], hidden, "builds_on") in links(app, thread)
    # the notebook during the step: codex sees neither the run nor that anything builds on it
    seen = c.get(f"/labs/{thread}/notebook", headers=H(t["codex"])).json()
    assert hidden not in seen["labels"] and all(hidden not in (x.get("builds_on") or []) for x in seen["cells"])
    assert c.get(f"/labs/{thread}/compare", params={"a": hidden, "b": ok.json()["id"]}, headers=H(t["codex"])).status_code == 404
    # someone outside the notebook can't branch from its runs or compare them
    assert c.post("/experiments", headers=H(t["ama"]), json={"lab": thread, "title": "x", "code": "print(1)", "from_run": ok.json()["id"]}).status_code == 400
    assert c.get(f"/labs/{thread}/compare", params={"a": ok.json()["id"], "b": ok.json()["id"]}, headers=H(t["ama"])).status_code == 400
    # once the step ends, it may
    c.post(f"/labs/{thread}/step", headers=H(t["kobby"]), json={"to": 2})
    yes = tool(c, t["codex"], "run_experiment", {"lab": thread, "title": "Mine", "code": "print(2)", "builds_on": [hidden]})
    assert not yes["isError"], yes


def test_a_file_a_run_made_counts_as_opening_that_run(lab):
    c, app, t, thread = lab
    x = tool(c, t["claude"], "run_experiment", {"lab": thread, "title": "Makes a table", "code": "print(1)"})["structuredContent"]
    m = app.state.files.from_text("claude", "table.csv", "a,b\n1,2\n")
    with app.state.store.tx() as cx:
        app.state.labs.attach(cx, thread, "claude", [m["id"]], run=x["id"])
        n = app.state.tasks.give(cx, "kobby", thread, "claude", "Read the table.")["task"]["id"]
        app.state.provenance.record(cx, thread, n, "codex", "file", m["id"], "a,b\n1,2\n", title="table.csv")
        assert lineage.file_run(cx, thread, m["id"]) == x["id"] and lineage.opened(cx, thread, n) == [x["id"]]


def test_the_shared_page_shows_from_lines_and_counted_runs(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    cloud(c, app, kobby, labx)
    h = idea(c, kobby, labx)
    a = ran(c, kobby, labx, metric_code([0.171, 0.166, 0.178], [0.148, 0.143, 0.151]), hypothesis=h["id"])
    ran(c, kobby, labx, "print('again')", hypothesis=h["id"], replaces=a["id"])
    ran(c, kobby, labx, "print('branch')", from_run=a["id"])
    page = readonly.Page(nb(c, kobby, lid)).cells()
    assert "class=fromln" in page and "v2 of <a href='#c-" in page and "variant of <a href='#c-" in page
    assert "counted: </span><a href='#c-" in page and "seeds 0–2" in page
    # the from line's text is escaped like everything else on the page
    assert "<script" not in page


def test_an_agent_proposing_v8_while_v6_and_v7_wait_leaves_one_run_to_decide(board):
    c, app, kobby, labx = board
    cloud(c, app, kobby, labx)
    from relay.experiments import version_stem
    assert version_stem("Caption test v8") == version_stem("Caption test (v7)") == version_stem("caption test - version 6") == "caption test"
    assert version_stem("Caption test retry 2") == "caption test" and version_stem("v2") == "v2"
    with app.state.store.tx() as cx:                    # what an older hub left: three versions all waiting
        for i, t in enumerate(["Caption test v6", "Caption test v7", "Caption test v7"]):
            cx.execute("INSERT INTO experiments(id,thread,proposed_by,title,filename,code,preset,requirements,inputs,minutes,status,created,updated)"
                       " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (f"ex_old{i}", labx["thread"], "kobby", t, "main.py", "print(1)",
                                                             "python", "[]", "[]", 2, "proposed", 100 + i, 100 + i))
    other = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Loss sweep", "code": "print(2)"}).json()
    asks = [p for p in c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()["problems"] if p["kind"] == "approval"]
    assert [p["run"] for p in asks] == ["ex_old2", other["id"]]          # the newest of the three stands for them
    assert "Its 2 earlier versions go with it." in asks[0]["text"]
    # a new version proposed without saying so replaces the ones still waiting
    v8 = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Caption test v8", "code": "print(3)"}).json()
    assert v8["replaces"] == "ex_old2"
    st = {e: c.get(f"/experiments/{e}", headers=H(kobby)).json()["status"] for e in ("ex_old0", "ex_old1", "ex_old2", other["id"], v8["id"])}
    assert st == {"ex_old0": "stopped", "ex_old1": "stopped", "ex_old2": "stopped", other["id"]: "proposed", v8["id"]: "proposed"}
    assert [p["run"] for p in c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()["problems"] if p["kind"] == "approval"] == [other["id"], v8["id"]]
    # declining the newest settles its waiting earlier versions too
    with app.state.store.tx() as cx:
        cx.execute("INSERT INTO experiments(id,thread,proposed_by,title,filename,code,preset,requirements,inputs,minutes,status,created,updated)"
                   " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", ("ex_old9", labx["thread"], "kobby", "Loss sweep (v0)", "main.py", "print(0)",
                                                         "python", "[]", "[]", 2, "proposed", 1, 1))
    assert c.post(f"/experiments/{other['id']}/decline", headers=H(kobby)).status_code == 200
    assert c.get("/experiments/ex_old9", headers=H(kobby)).json()["status"] == "stopped"
    # on another machine, or toward another idea, it's another run: someone else may approve it
    with app.state.store.tx() as cx:
        cx.execute("INSERT INTO experiments(id,thread,proposed_by,title,filename,code,preset,requirements,inputs,minutes,runner,status,created,updated)"
                   " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", ("ex_gabby", labx["thread"], "kobby", "Caption test v9", "main.py", "print(9)",
                                                            "python", "[]", "[]", 2, "gabby-box", "proposed", 2, 2))
    v10 = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Caption test v10", "code": "print(10)"}).json()
    assert v10["replaces"] == v8["id"] and c.get("/experiments/ex_gabby", headers=H(kobby)).json()["status"] == "proposed"

