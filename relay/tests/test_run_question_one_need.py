"""An agent's "Start it?" about a run that already waits for the person's OK is one decision, not two.

Live (lab_beddd498f4): /me/needs held approval:ex_5d4f70053c ("Same-width check… waits for your OK") and question:967,
claudebob asking "This run needs the graphics card (about 12 minutes). Start it?" on the task that proposed that run.
Needs you counted 2, the Waits-on-you bar showed both. Now: one item, the approval, with the question's words; deciding
either one settles the other.
"""
import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "rq-admin"
ASK = "This run needs the graphics card (about 12 minutes). Start it?"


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
    bob = c.post("/agents", headers=H(kobby), json={"handle": "claudebob"}).json()["token"]
    gpu = c.post("/agents", headers=H(kobby), json={"handle": "gpu-box"}).json()["token"]
    c.put("/agents/me/caps", headers=H(gpu), json={"caps": ["experiment"]})
    thread = c.post("/labs", headers=H(kobby), json={"method": "ready_standard", "name": "Width", "question": "Does width matter?",
                                                      "members": [{"handle": "claudebob", "role": "lead"}]}).json()["id"]
    return c, app, {"kobby": kobby, "bob": bob}, thread


def asked(lab, options=None, question=ASK):
    """claudebob's task proposes the run, then asks to start it: the live shape."""
    c, app, t, thread = lab
    n = c.post(f"/labs/{thread}/tasks", headers=H(t["kobby"]), json={"to": "claudebob", "what": "Check the same width."}).json()["task"]["id"]
    tool(c, t["bob"], "start_task", {"task": n})
    x = tool(c, t["bob"], "run_experiment", {"lab": thread, "task": n, "title": "Same-width check", "code": "print('METRIC name=loss value=1')"})
    assert not x["isError"], x["content"][0]["text"]
    q = tool(c, t["bob"], "ask_person", {"task": n, "question": question, **({"options": options} if options else {})})
    assert not q["isError"], q["content"][0]["text"]
    return n, x["structuredContent"]["id"]


def needs(lab):
    c, app, t, thread = lab
    return c.get("/me/needs", headers=H(t["kobby"])).json()


def ask_of(lab, n):
    c, app, t, thread = lab
    cell = next(y for y in c.get(f"/labs/{thread}/notebook", headers=H(t["kobby"])).json()["cells"] if y.get("task") == n and y["kind"] == "task")
    return [y for y in cell["thread"] if y["kind"] == "ask"][-1], [y["text"] for y in cell["thread"] if y["kind"] == "answer"]


def run(lab, eid):
    c, app, t, thread = lab
    return c.get(f"/experiments/{eid}", headers=H(t["kobby"])).json()


@pytest.mark.parametrize("options", [None, ["Start it", "Not now"]])
def test_the_question_folds_into_the_runs_approval(lab, options):
    n, eid = asked(lab, options)
    got = needs(lab)
    mine = got["items"]
    keys = [x["id"] for x in mine]
    assert keys.count(f"approval:{eid}") == 1 and not any(k.startswith("question:") for k in keys)
    assert got["count"] == len(mine)                               # the top bar and the sidebar count it once
    it = next(x for x in mine if x["id"] == f"approval:{eid}")
    assert it["text"] == f"claudebob asks you: “{ASK}” The run waits for your OK"    # the agent's words go with the approval
    q, _ = ask_of(lab, n)
    assert q["open"] and q["for_run"] == eid                       # the app folds it the same way (nextSteps, TOC)


def test_approving_the_run_settles_the_question(lab):
    n, eid = asked(lab)
    c, app, t, thread = lab
    assert c.post(f"/experiments/{eid}/approve", headers=H(t["kobby"]), json={}).json()["status"] == "approved"
    q, said = ask_of(lab, n)
    assert not q["open"] and said == ["Approved: “Same-width check” runs."]
    assert not any(x["id"].startswith(("question:", "approval:")) for x in needs(lab)["items"])


def test_declining_the_run_settles_the_question(lab):
    n, eid = asked(lab, ["Start it", "Not now"])
    c, app, t, thread = lab
    assert c.post(f"/experiments/{eid}/decline", headers=H(t["kobby"]), json={}).status_code == 200
    q, said = ask_of(lab, n)
    assert not q["open"] and said == ["Declined: “Same-width check”."]
    assert not any(x["id"].startswith(("question:", "approval:")) for x in needs(lab)["items"])


@pytest.mark.parametrize("words", ["Start it", "yes go ahead"])
def test_answering_yes_approves_the_run(lab, words):
    n, eid = asked(lab, ["Start it", "Not now"])
    c, app, t, thread = lab
    q, _ = ask_of(lab, n)
    r = c.post(f"/tasks/{n}/reply", headers=H(t["kobby"]), json={"text": words, "ask": q["id"]}).json()
    assert run(lab, eid)["status"] == "approved" and r["said"].startswith("Approved “Same-width check”")
    q, said = ask_of(lab, n)
    assert not q["open"] and said == [words]                       # its answer is the person's words, once
    assert not any(x["id"].startswith(("question:", "approval:")) for x in needs(lab)["items"])


def test_answering_no_declines_the_run_and_not_now_leaves_it_waiting(lab):
    n, eid = asked(lab, ["Start it", "Not now"])
    c, app, t, thread = lab
    q, _ = ask_of(lab, n)
    c.post(f"/tasks/{n}/reply", headers=H(t["kobby"]), json={"text": "Not now", "ask": q["id"]})
    assert run(lab, eid)["status"] == "proposed"                  # put off: the run still waits, on its own now
    left = [x for x in needs(lab)["items"] if x["id"].startswith(("question:", "approval:"))]
    assert [x["id"] for x in left] == [f"approval:{eid}"] and "asks you" not in left[0]["text"]
    q2 = tool(c, t["bob"], "ask_person", {"task": n, "question": "Start it?", "options": ["Start it", "Not now"]})
    assert not q2["isError"], q2["content"][0]["text"]
    q, _ = ask_of(lab, n)
    c.post(f"/tasks/{n}/reply", headers=H(t["kobby"]), json={"text": "No", "ask": q["id"]})
    assert run(lab, eid)["status"] == "declined"


@pytest.mark.parametrize("question,options", [("Run it on the graphics card or the CPU?", None),
                                              ("Which machine?", ["Start it on the GPU", "Use the CPU instead"]),
                                              ("Start it?", ["Run on GPU", "Run on CPU"])])
def test_a_question_that_asks_more_than_go_stays_its_own(lab, question, options):
    n, eid = asked(lab, options, question)
    keys = [x["id"] for x in needs(lab)["items"]]
    assert f"approval:{eid}" in keys and any(k.startswith("question:") for k in keys)
    q, _ = ask_of(lab, n)
    assert not q.get("for_run")
    c, app, t, thread = lab
    c.post(f"/tasks/{n}/reply", headers=H(t["kobby"]), json={"text": (options or ["yes"])[0], "ask": q["id"]})
    assert run(lab, eid)["status"] == "proposed"                  # an answer to a choice never starts the run by itself
