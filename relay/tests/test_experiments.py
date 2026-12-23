"""Experiments: an agent proposes code, the machine's person approves, the runner runs it and reports back."""
import pytest
from fastapi.testclient import TestClient

from relay import experiments as X
from relay.hub import create_app

ADMIN = "ex-admin"


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


def tool(c, tok, name, args):
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                             "params": {"name": name, "arguments": args}})
    return r.json()["result"]


@pytest.fixture
def lab(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    claude = c.post("/agents", headers=H(kobby), json={"handle": "claude"}).json()["token"]
    gpu = c.post("/agents", headers=H(kobby), json={"handle": "gpu-box"}).json()["token"]
    c.put("/agents/me/caps", headers=H(gpu), json={"caps": ["experiment"]})
    inv = c.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    thread = c.post("/labs", headers=H(kobby), json={"method": "ready_standard", "name": "Hypothesis", "question": "Does it hold?",
                                                      "members": [{"handle": "claude", "role": "lead"}]}).json()["id"]
    return c, app, {"kobby": kobby, "claude": claude, "gpu": gpu, "ama": ama}, thread


def propose(c, t, thread, **kw):
    res = tool(c, t["claude"], "run_experiment", {"lab": thread, "title": "Mean of 1..10",
                                                  "code": "print(sum(range(1, 11)) / 10)", **kw})
    assert not res["isError"], res["content"][0]["text"]
    return res["structuredContent"]


def test_the_whole_loop(lab):
    c, app, t, thread = lab
    x = propose(c, t, thread, preset="data", requirements=["tabulate"], why="Checks the pipeline works.")
    assert x["status"] == "proposed" and x["id"].startswith("ex_")
    card = [e for e in c.get(f"/labs/{thread}/events", headers=H(t["kobby"])).json()["events"] if e["ref"] == x["id"]]
    assert card and "Waiting for approval" in card[0]["text"]                 # in the lab's activity
    assert c.get(f"/experiments/{x['id']}", headers=H(t["ama"])).status_code == 400   # not in the lab
    nope = c.post(f"/experiments/{x['id']}/approve", headers=H(t["claude"]), json={})
    assert nope.status_code == 400 and "Only a person" in nope.json()["detail"]       # agents never approve
    assert c.post("/runner/claim", headers=H(t["gpu"])).json()["experiment"] is None   # nothing before approval
    ok = c.post(f"/experiments/{x['id']}/approve", headers=H(t["kobby"]), json={}).json()
    assert ok["status"] == "approved" and ok["runner"] == "gpu-box" and ok["approved_by"] == "kobby"
    job = c.post("/runner/claim", headers=H(t["gpu"])).json()["experiment"]
    assert job["id"] == x["id"] and job["code"].startswith("print") and job["image"] == "python:3.12-slim"
    assert "pandas" in job["packages"] and "tabulate" in job["packages"]
    assert c.post(f"/runner/{x['id']}/log", headers=H(t["gpu"]), json={"text": "5.5\n"}).json() == {"stop": False}
    status = tool(c, t["claude"], "experiment_status", {"id": x["id"]})["content"][0]["text"]
    assert "running on gpu-box" in status and "5.5" in status
    art = c.post("/artifacts", params={"name": "result.csv"}, content=b"mean\n5.5\n", headers=H(t["gpu"])).json()["id"]
    done = c.post(f"/runner/{x['id']}/finish", headers=H(t["gpu"]), json={"exit_code": 0, "outputs": [art]}).json()
    assert done["status"] == "done" and len(done["outputs"]) == 1
    told = [e["text"] for e in c.get(f"/labs/{thread}/events", headers=H(t["kobby"])).json()["events"] if e["ref"] == x["id"]][-1]
    assert "Mean of 1..10" in told and "finished in" in told and "1 file came back" in told
    files = c.get(f"/labs/{thread}/files", headers=H(t["kobby"])).json()["files"]
    assert [(f["name"], f["run"]) for f in files] == [("result.csv", x["id"])]          # the run's output is the lab's
    assert "Mean of 1..10" in tool(c, t["claude"], "my_tasks", {})["content"][0]["text"]   # its proposer reads the result
    assert c.post(f"/runner/{x['id']}/log", headers=H(t["gpu"]), json={"text": "late"}).status_code == 400


def test_only_the_machines_person_can_approve(lab):
    c, app, t, thread = lab
    c.post(f"/labs/{thread}/members", headers=H(t["kobby"]), json={"handle": "ama", "role": "member"})
    x = propose(c, t, thread)
    r = c.post(f"/experiments/{x['id']}/approve", headers=H(t["ama"]), json={"runner": "gpu-box"})
    assert r.status_code == 400 and "isn't yours" in r.json()["detail"]
    r = c.post(f"/experiments/{x['id']}/approve", headers=H(t["ama"]), json={})
    assert r.status_code == 400 and "No computer of yours is set up" in r.json()["detail"]


def test_a_runner_must_be_a_runner(lab):
    c, app, t, thread = lab
    res = tool(c, t["claude"], "run_experiment", {"lab": thread, "title": "x", "code": "print(1)", "runner": "claude"})
    assert res["isError"] and "isn't a BouncingMoon runner" in res["content"][0]["text"]
    assert c.post("/runner/claim", headers=H(t["claude"])).status_code == 400


def test_stop_decline_and_a_machine_that_goes_quiet(lab):
    c, app, t, thread = lab
    a = propose(c, t, thread)
    c.post(f"/experiments/{a['id']}/approve", headers=H(t["kobby"]), json={})
    c.post("/runner/claim", headers=H(t["gpu"]))
    stopped = tool(c, t["claude"], "stop_experiment", {"id": a["id"]})
    assert "stopping" in stopped["content"][0]["text"]
    assert c.post(f"/runner/{a['id']}/log", headers=H(t["gpu"]), json={"text": "..."}).json() == {"stop": True}
    end = c.post(f"/runner/{a['id']}/finish", headers=H(t["gpu"]), json={"exit_code": 137}).json()
    assert end["status"] == "stopped"

    b = propose(c, t, thread)
    assert c.post(f"/experiments/{b['id']}/decline", headers=H(t["kobby"])).json()["status"] == "declined"
    again = c.post(f"/experiments/{b['id']}/approve", headers=H(t["kobby"]), json={}).json()       # nothing starts
    assert again["status"] == "declined" and again["said"] == "Nothing to approve: it declined."

    d = propose(c, t, thread)
    c.post(f"/experiments/{d['id']}/approve", headers=H(t["kobby"]), json={})
    c.post("/runner/claim", headers=H(t["gpu"]))
    ex = app.state.experiments
    with ex.hub.store.tx() as conn:
        conn.execute("UPDATE experiments SET last_beat=? WHERE id=?", (ex.hub.now() - X.LOST_AFTER - 5, d["id"]))
    gone = c.get(f"/experiments/{d['id']}", headers=H(t["kobby"])).json()
    assert gone["status"] == "failed" and "stopped answering" in gone["error"]

    e = propose(c, t, thread, minutes=1)
    c.post(f"/experiments/{e['id']}/approve", headers=H(t["kobby"]), json={})
    c.post("/runner/claim", headers=H(t["gpu"]))
    late = c.post(f"/runner/{e['id']}/finish", headers=H(t["gpu"]), json={"exit_code": 124, "error": "Stopped: time limit"}).json()
    assert late["status"] == "timed_out"


def test_bad_proposals_are_refused_with_a_reason(lab):
    c, app, t, thread = lab
    bad = [({"filename": "../x.py"}, "plain name"), ({"filename": "a.sh"}, "plain name"),
           ({"filename": "a.ipynb"}, "notebook's JSON"), ({"preset": "cobol"}, "preset"),
           ({"minutes": 999}, "minutes"), ({"requirements": ["-r /etc/passwd"]}, "Not a package"),
           ({"code": "x" * (X.CODE_MAX + 1)}, "too long"), ({"inputs": ["m_nope"]}, "isn't a file")]
    for extra, said in bad:
        res = tool(c, t["claude"], "run_experiment", {"lab": thread, "title": "x", "code": "print(1)", **extra})
        assert res["isError"] and said in res["content"][0]["text"], (extra, res["content"][0]["text"])
    other = c.post("/labs", headers=H(t["ama"]), json={"name": "Ama's own"}).json()["id"]
    res = tool(c, t["claude"], "run_experiment", {"lab": other, "title": "x", "code": "print(1)"})
    assert res["isError"] and "that you're in" in res["content"][0]["text"]
    nb = '{"cells": [{"cell_type": "code", "source": "print(2)", "metadata": {}, "outputs": [], "execution_count": null}], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}'
    assert propose(c, t, thread, filename="analysis.ipynb", code=nb)["filename"] == "analysis.ipynb"


def test_cloud_log_bursts_under_throttle_still_wake_lab_changed(lab):
    """Two bursts of output < 1.5 s apart: the first wakes /changes at once and the second wakes it once the 1.5 s window ends."""
    import time
    c, app, t, thread = lab
    ex = app.state.experiments
    p = propose(c, t, thread, title="Burst test")
    c.post(f"/experiments/{p['id']}/approve", headers=H(t["kobby"]), json={})
    ex.cloud_start(p["id"])
    wakes = []
    real = ex.hub.lab_changed
    ex.hub.lab_changed = lambda conn, th: (wakes.append((time.monotonic(), th)), real(conn, th))
    try:
        ex.cloud_log(p["id"], "burst 1\n")
        assert len(wakes) == 1
        ex.cloud_log(p["id"], "burst 2\n")
        assert len(wakes) == 1
        deadline = time.monotonic() + 3.0
        while len(wakes) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(wakes) == 2 and wakes[1][1] == wakes[0][1]
        # cloud_finish cancels any pending timer cleanly
        ex.cloud_log(p["id"], "burst 3\n")
        assert p["id"] in ex._news_timers
        ex.cloud_finish(p["id"], 0, None, [])
        assert p["id"] not in ex._news_timers and p["id"] not in ex._last_news
    finally:
        ex.hub.lab_changed = real


def test_a_member_offers_their_computer_and_the_head_sends_runs_to_it(lab):
    c, app, t, thread = lab
    box = c.post("/agents", headers=H(t["kobby"]), json={"handle": "ama-box"}).json()["token"]
    c.put("/agents/me/caps", headers=H(box), json={"caps": ["experiment"]})
    with app.state.store.tx() as db:
        db.execute("UPDATE agents SET person='ama' WHERE handle='ama-box'")
    offer = lambda who, m: c.post(f"/labs/{thread}/machines", headers=H(t[who]), json={"machine": m})
    assert offer("ama", "ama-box").status_code in (400, 404)                         # not in the notebook yet
    c.post(f"/labs/{thread}/members", headers=H(t["kobby"]), json={"handle": "ama", "role": "member"})
    assert offer("ama", "gpu-box").status_code == 400                                 # not hers to offer
    assert offer("ama", "cloud").status_code == 400                                   # no Modal key of her own
    assert offer("ama", "ama-box").status_code == 200
    needs = [p for p in c.get(f"/labs/{thread}", headers=H(t["kobby"])).json()["problems"] if p["kind"] == "offer"]
    assert [p["machine"] for p in needs] == ["ama-box"]                               # the head is asked
    x = propose(c, t, thread)
    early = c.post(f"/experiments/{x['id']}/approve", headers=H(t["kobby"]), json={"runner": "ama-box"})
    assert early.status_code == 400                                                   # not taken up yet: not his to send
    assert c.post(f"/labs/{thread}/machines/ama-box/answer", headers=H(t["ama"]), json={"take": True}).status_code == 400
    lab_ = c.post(f"/labs/{thread}/machines/ama-box/answer", headers=H(t["kobby"]), json={"take": True}).json()
    assert [m["accepted"] is not None for m in lab_["machines"]] == [True]
    ok = c.post(f"/experiments/{x['id']}/approve", headers=H(t["kobby"]), json={"runner": "ama-box"}).json()
    assert ok["status"] == "approved" and ok["runner"] == "ama-box" and ok["lab_files"] is True
    with app.state.store.ro() as db:
        assert db.execute("SELECT sealed_only FROM experiments WHERE id=?", (x["id"],)).fetchone()[0] == 1   # sealed on her computer
    assert c.post("/runner/claim", headers=H(box), json={"docker": True, "release": 99}).json()["experiment"]["id"] == x["id"]
    y = propose(c, t, thread, title="Second")
    assert c.post(f"/experiments/{y['id']}/approve", headers=H(t["ama"]), json={"runner": "ama-box"}).status_code == 400   # the head's call
    c.post(f"/experiments/{y['id']}/approve", headers=H(t["kobby"]), json={"runner": "ama-box"})
    assert c.delete(f"/labs/{thread}/machines/ama-box", headers=H(t["claude"])).status_code == 400
    assert c.delete(f"/labs/{thread}/machines/ama-box", headers=H(t["ama"])).status_code == 200   # she takes it back
    back = c.get(f"/experiments/{y['id']}", headers=H(t["kobby"])).json()
    assert back["status"] == "proposed" and back["runner"] is None                   # waits for an OK again, to go elsewhere
    with app.state.store.ro() as db:
        assert db.execute("SELECT sealed_only FROM experiments WHERE id=?", (y["id"],)).fetchone()[0] == 0   # its seal was for her machine
        assert db.execute("SELECT stop_requested FROM experiments WHERE id=?", (x["id"],)).fetchone()[0] == 1  # the one running there stops
    assert c.post("/runner/claim", headers=H(box), json={"docker": True, "release": 99}).json()["experiment"] is None
    # a computer that said it has no Docker can't take someone else's code, and "cloud" is never a runner's name
    offer("ama", "ama-box"); c.post(f"/labs/{thread}/machines/ama-box/answer", headers=H(t["kobby"]), json={"take": True})
    c.post("/runner/hello", headers=H(box), json={"os": "linux", "docker": False, "release": 99})
    z = c.post(f"/experiments/{y['id']}/approve", headers=H(t["kobby"]), json={"runner": "ama-box"})
    assert z.status_code == 400 and "containers" in z.text
    assert c.post("/agents", headers=H(t["kobby"]), json={"handle": "cloud"}).status_code == 400
    assert c.delete("/agents/ama", headers=H(t["kobby"])).status_code == 200           # she leaves the hub: her offers go with her
    with app.state.store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM lab_machines").fetchone()[0] == 0


def test_a_member_offers_their_own_cloud_and_runs_sent_there_bill_them(lab, monkeypatch):
    c, app, t, thread = lab
    c.post(f"/labs/{thread}/members", headers=H(t["kobby"]), json={"handle": "ama", "role": "member"})
    cloud = app.state.cloud
    monkeypatch.setattr(cloud, "own_token", lambda p: "id:secret" if p == "ama" else None)
    monkeypatch.setattr(app.state.experiments.hub, "on_cloud_run", lambda eid: None)   # started by hand below
    assert c.post(f"/labs/{thread}/machines", headers=H(t["ama"]), json={"machine": "cloud"}).status_code == 200
    c.post(f"/labs/{thread}/machines/cloud:ama/answer", headers=H(t["kobby"]), json={"take": True})
    x = propose(c, t, thread)
    ok = c.post(f"/experiments/{x['id']}/approve", headers=H(t["kobby"]), json={"runner": "cloud:ama"}).json()
    assert ok["runner"] == "cloud" and ok["cloud_by"] == "ama" and ok["lab_files"] is True
    ex = app.state.experiments
    assert ex.cloud_start(x["id"]) is False                                           # only as approved: on her account
    c.delete(f"/labs/{thread}/machines/cloud:ama", headers=H(t["ama"]))                # she takes her cloud back first
    assert ex.cloud_start(x["id"], "ama") is False                                     # so nothing starts on her account
    assert c.get(f"/experiments/{x['id']}", headers=H(t["kobby"])).json()["status"] == "proposed"


def test_a_running_run_says_how_long_it_has_been_quiet(lab):
    """The notebook gets, for a running run, the seconds since its last output (or its start), so a silent run can say
    so; a run that isn't running has none."""
    c, app, t, thread = lab
    x = propose(c, t, thread)
    c.post(f"/experiments/{x['id']}/approve", headers=H(t["kobby"]), json={})
    c.post("/runner/claim", headers=H(t["gpu"]))
    cell = lambda: next(k for k in c.get(f"/labs/{thread}/notebook", headers=H(t["kobby"])).json()["cells"] if k.get("id") == x["id"])
    assert 0 <= cell()["quiet"] <= 5                                        # it just started
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET last_beat=last_beat-300 WHERE id=?", (x["id"],))
    assert 299 <= cell()["quiet"] <= 305
    c.post(f"/runner/{x['id']}/log", headers=H(t["gpu"]), json={"text": "seed 1 done\n"})
    assert cell()["quiet"] <= 5                                             # it printed: quiet starts again
    c.post(f"/runner/{x['id']}/finish", headers=H(t["gpu"]), json={"exit_code": 0, "outputs": []})
    assert cell()["quiet"] is None


def test_approving_a_run_answers_the_question_that_asked_to_run_it(lab):
    # live: the agent asked "Run the rotation test?" and proposed the run; the person approved the run, and the
    # question still said Needs you while it ran
    c, app, t, thread = lab
    n = c.post(f"/labs/{thread}/tasks", headers=H(t["kobby"]), json={"to": "claude", "what": "Test the rotation."}).json()["task"]["id"]
    tool(c, t["claude"], "start_task", {"task": n})
    asked = tool(c, t["claude"], "ask_person", {"task": n, "question": "Run the rotation test? About 5 minutes.",
                                                "options": ["Approve and run", "Not yet"], "blocking": True})
    assert not asked["isError"], asked["content"][0]["text"]
    with app.state.store.tx() as db:            # asked before it, while an older hub let a task keep several open (a question
        lab_id = db.execute("SELECT lab FROM lab_tasks WHERE id=?", (n,)).fetchone()["lab"]     # now always waits: one at a time)
        for i, q in enumerate(("Plot or table?", "Run it in the cloud or locally?")):          # not asking to go ahead: they stay
            db.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,blocking,ask_for) VALUES (?,?,?,?,?,?,0,?)",
                       (n, lab_id, "claude", "ask", q, app.state.talk.hub.now() - 10 + i, "kobby"))
    x = propose(c, t, thread, task=n)
    assert c.get("/me/needs", headers=H(t["kobby"])).json()["count"] >= 2
    turn = c.get("/tasks/mine", headers=H(t["claude"])).json()["cursor"]
    assert c.post(f"/experiments/{x['id']}/approve", headers=H(t["kobby"]), json={}).json()["status"] == "approved"
    cell = next(y for y in c.get(f"/labs/{thread}/notebook", headers=H(t["kobby"])).json()["cells"] if y.get("task") == n and y["kind"] == "task")
    asks = [(y["text"], y["open"]) for y in cell["thread"] if y["kind"] == "ask"]
    assert asks == [("Plot or table?", True), ("Run it in the cloud or locally?", True), ("Run the rotation test? About 5 minutes.", False)]
    assert cell["asking"]["text"] == "Run it in the cloud or locally?"        # what still waits on the person
    said = [y["text"] for y in cell["thread"] if y["kind"] == "answer"]
    assert said == ["Approved: “Mean of 1..10” runs."]
    needs = c.get("/me/needs", headers=H(t["kobby"])).json()["items"]
    assert not any("rotation" in y["text"] for y in needs)
    assert [y["id"] for y in c.get(f"/tasks/mine?after={turn}", headers=H(t["claude"])).json()["tasks"]] == [n]   # it was stopped: it wakes
    # one approved before the hub did this: the start's tidy answers it the same way, once
    with app.state.store.tx() as db:
        db.execute("UPDATE task_notes SET closed=NULL WHERE task=? AND text LIKE 'Run the rotation%'", (n,))
        db.execute("DELETE FROM task_notes WHERE task=? AND kind='answer'", (n,))
    assert app.state.talk.tidy_run_asks() == 1 and app.state.talk.tidy_run_asks() == 0
    cell = next(y for y in c.get(f"/labs/{thread}/notebook", headers=H(t["kobby"])).json()["cells"] if y.get("task") == n and y["kind"] == "task")
    assert [y["open"] for y in cell["thread"] if y["kind"] == "ask"] == [True, True, False]


def test_a_declined_run_answers_its_question_at_the_press_and_never_at_start(lab):
    # the press says No to "Shall I run the test?" (test_run_question_one_need.py); the start's tidy never reads a
    # decline as an answer, so a question reopened since stays open
    c, app, t, thread = lab
    n = c.post(f"/labs/{thread}/tasks", headers=H(t["kobby"]), json={"to": "claude", "what": "Test it."}).json()["task"]["id"]
    tool(c, t["claude"], "start_task", {"task": n})
    tool(c, t["claude"], "ask_person", {"task": n, "question": "Shall I run the test?", "options": ["Approve", "Not yet"]})
    x = propose(c, t, thread, task=n)
    assert c.post(f"/experiments/{x['id']}/decline", headers=H(t["kobby"]), json={}).status_code == 200
    cell = next(y for y in c.get(f"/labs/{thread}/notebook", headers=H(t["kobby"])).json()["cells"] if y.get("task") == n and y["kind"] == "task")
    assert [y["open"] for y in cell["thread"] if y["kind"] == "ask"] == [False]
    assert [y["text"] for y in cell["thread"] if y["kind"] == "answer"] == ["Declined: “Mean of 1..10”."]
    with app.state.store.tx() as db:
        db.execute("UPDATE task_notes SET closed=NULL WHERE task=? AND kind='ask'", (n,))
        db.execute("DELETE FROM task_notes WHERE task=? AND kind='answer'", (n,))
    assert app.state.talk.tidy_run_asks() == 0
    cell = next(y for y in c.get(f"/labs/{thread}/notebook", headers=H(t["kobby"])).json()["cells"] if y.get("task") == n and y["kind"] == "task")
    assert [y["open"] for y in cell["thread"] if y["kind"] == "ask"] == [True]


def test_code_python_cant_read_is_refused_before_anyone_approves(lab):
    """Four GPU runs in one night failed on a syntax error after their packages installed: the hub reads the code
    first, so a broken script never reaches the Approve button."""
    c, app, t, thread = lab
    bad = "def main():\n    x = gen(\n    ) if False else None\n    return x)\n"
    res = tool(c, t["claude"], "run_experiment", {"lab": thread, "title": "Broken", "code": bad})
    words = res["content"][0]["text"]
    assert res["isError"] and "Python can't read this code" in words and "line 4" in words
    assert "Nothing was sent for approval" in words
    with app.state.store.ro() as db:
        assert not db.execute("SELECT 1 FROM experiments WHERE title='Broken'").fetchone()
    nb = '{"cells":[{"cell_type":"markdown","source":"# not code ("},' \
         '{"cell_type":"code","source":["!pip install x\\n","%time y = 1\\n","await f()\\n"]},' \
         '{"cell_type":"code","source":"%%bash\\necho ((("},' \
         '{"cell_type":"code","source":"print(1"}],"metadata":{},"nbformat":4,"nbformat_minor":5}'
    res = tool(c, t["claude"], "run_experiment", {"lab": thread, "title": "Nb", "code": nb, "filename": "a.ipynb"})
    words = res["content"][0]["text"]
    assert res["isError"] and "code cell 3" in words and "every code cell" in words, words   # code cells counted alone
    # Jupyter rewrites IPython's own syntax before Python reads it: none of it is refused (review of #324)
    import json
    for cell in ("files = !ls", "t = %timeit -o f()", "for p in pkgs:\n    !pip install {p}", "msg = ('%s items'\n       % n)",
                 'css = """\nbody\n!important"""', "np.mean?", "    x = 1\n    y = 2", "s = 'a\u2028b'", "\ufeffx = 1"):
        assert X.syntax_problem(json.dumps({"cells": [{"cell_type": "code", "source": cell}]}), "a.ipynb") is None, cell
    assert X.syntax_problem("\ufeffprint(1)\n") is None and X.syntax_problem("return 1\n")
    assert X.syntax_problem("print(1)\n") is None
    assert X.syntax_problem("await f()\n") and X.syntax_problem("x = 1\x00\n")
    assert X.syntax_problem(nb.replace('print(1', 'print(1)'), "a.ipynb") is None


def test_a_cloud_notebooks_ipython_lines_run_instead_of_stopping_it():
    """The cloud runs one Python file: a notebook's cells were joined as plain Python, so its first !pip or %timeit
    line stopped the run (Dec 22). Plain cells are still joined as they are; IPython's lines go through IPython."""
    import importlib.util
    import json
    import os
    import tempfile
    import subprocess
    import sys
    from relay.experiments import notebook_script, packages_missing

    def nb(*cells):
        return json.dumps({"cells": [{"cell_type": "code", "source": c} for c in cells]
                                    + [{"cell_type": "markdown", "source": "# notes"}], "nbformat": 4, "nbformat_minor": 5})

    script, ipy = notebook_script(nb("x = 1", ["y = x + 1\n", "print(y)"]))
    assert not ipy and script == "x = 1\n\ny = x + 1\nprint(y)"           # plain Python: as before, no IPython needed
    assert notebook_script("not json") == ("not json", False)
    for magic in ("!ls", "files = !ls", "%timeit 1", "%%time\n1", "np.mean?", "await f()", "display(1)",
                  "from IPython.display import Image"):
        assert notebook_script(nb("x = 1", magic))[1], magic
    assert not notebook_script(nb("s = '!important %d' % 3", "a = 1 != 2"))[1]   # ! and % inside plain Python
    assert "IPython" not in packages_missing(nb("from IPython.display import display"), "a.ipynb", [], "python", True)

    if importlib.util.find_spec("IPython") is None:
        return
    script, ipy = notebook_script(nb(
        ("%matplotlib inline\n" if importlib.util.find_spec("matplotlib") else "") + "import os\nx = 3\nfiles = !echo a b\nprint('files', files)",
        "%timeit -n1 -r1 sum(range(x))\n!echo shell {x}\n%env BM_T=ok\nprint(os.environ['BM_T'])",
        "%%time\ny = x * 2\nprint('y', y)",
        "import asyncio\nawait asyncio.sleep(0)\nprint('awaited')",
        "def f():\n    return 1 / 0\nf()",
        "print('never')"))
    assert ipy
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "cell.py")
        with open(path, "w") as f:
            f.write(script)
        r = subprocess.run([sys.executable, "-u", path], cwd=d, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    assert r.returncode == 1, r.stderr
    for said in ("files ['a b']", "shell 3", "ok", "y 6", "awaited"):
        assert said in r.stdout, (said, r.stdout)
    assert "never" not in r.stdout
    assert 'File "cell 5", line 3' in r.stderr and "ZeroDivisionError" in r.stderr
    assert "_bm_" not in r.stderr                                          # the runner's own frames are left out

    script, _ = notebook_script(nb("!echo hi", "import sys\nsys.exit(3)", "print('never')"))
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "cell.py")
        with open(path, "w") as f:
            f.write(script)
        r = subprocess.run([sys.executable, "-u", path], cwd=d, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    assert r.returncode == 3 and "never" not in r.stdout                   # sys.exit keeps its code, as in plain Python

    def run(*cells):
        script, ipy = notebook_script(nb(*cells))
        assert ipy
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "cell.py")
            with open(path, "w") as f:
                f.write(script)
            return subprocess.run([sys.executable, "-u", path], cwd=d, capture_output=True, text=True, timeout=120,
                                  stdin=subprocess.DEVNULL)
    for ends, code in (("exit()", 0), ("quit()", 0), ("exit(3)", 3)):      # Python's exit, not IPython's shell-closing one
        r = run("!echo hi", ends, "print('never')")
        assert r.returncode == code and "never" not in r.stdout, (ends, r.stderr)
    r = run("from __future__ import annotations\n!echo hi", "def h(x: Undefined) -> None:\n    pass\nprint('ok')")
    assert r.returncode == 0 and "ok" in r.stdout, r.stderr                  # a __future__ import holds for later cells
    r = run("len?")
    assert r.returncode == 0 and "\x1b[" not in r.stdout                    # no colour codes in the run's log
    if importlib.util.find_spec("matplotlib"):
        r = run("%matplotlib inline\nimport matplotlib.pyplot as plt\nplt.plot([1, 2]); plt.show()\nprint('axes', len(plt.gcf().axes))")
        assert r.returncode == 0 and "axes 1" in r.stdout, r.stderr          # show() doesn't throw the figure away
