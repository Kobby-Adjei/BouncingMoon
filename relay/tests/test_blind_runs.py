"""A blind step ("Search alone") hides the others' runs everywhere the notebook already does: the lab's search (web and
MCP), experiment_status (MCP and hosted), the experiment routes and the files their runs made. The head sees them all,
a check of the work opens its run, and once the step ends everyone sees them."""
import json

from relay.tests.test_experiments import H, lab, tool  # noqa: F401  (lab is a fixture)
from relay.tests.test_review_fixes_4 import member


def blind_run(c, t, thread, outputs=False):
    """Step 2 (Search alone) is blind. claude, working its own task there, runs an experiment on gpu-box that finishes
    (with a file, when asked). codex is a member working in the same step."""
    member(c, t, "codex")
    c.post(f"/labs/{thread}/members", headers=H(t["kobby"]), json={"handle": "codex", "role": "researcher"})
    assert c.post(f"/labs/{thread}/step", headers=H(t["kobby"]), json={"to": 1}).status_code == 200
    assert c.get(f"/labs/{thread}", headers=H(t["kobby"])).json()["current"].get("blind")
    n = c.post(f"/labs/{thread}/tasks", headers=H(t["kobby"]), json={"to": "claude", "what": "Search alone."}).json()["task"]["id"]
    tool(c, t["claude"], "start_task", {"task": n})
    res = tool(c, t["claude"], "run_experiment", {"lab": thread, "task": n, "title": "Quokka sweep",
                                                  "code": "print('QUOKKA_SECRET 0.141')"})
    assert not res["isError"], res["content"][0]["text"]
    ex = res["structuredContent"]["id"]
    c.post(f"/experiments/{ex}/approve", headers=H(t["kobby"]), json={})
    assert c.post("/runner/claim", headers=H(t["gpu"])).json()["experiment"]["id"] == ex
    c.post(f"/runner/{ex}/log", headers=H(t["gpu"]), json={"text": "QUOKKA_SECRET value=0.141\n"})
    outs = [c.post("/artifacts", params={"name": "quokka_result.csv"}, content=b"QUOKKA_OUT\n0.141\n",
                   headers=H(t["gpu"])).json()["id"]] if outputs else []
    assert c.post(f"/runner/{ex}/finish", headers=H(t["gpu"]), json={"exit_code": 0, "outputs": outs}).json()["status"] == "done"
    return n, ex


def own_task(c, t, thread, who="codex"):
    k = c.post(f"/labs/{thread}/tasks", headers=H(t["kobby"]), json={"to": who, "what": "Search alone too."}).json()["task"]["id"]
    tool(c, t[who], "start_task", {"task": k})
    return k


def test_a_blind_run_stays_out_of_the_others_search(lab):
    c, app, t, thread = lab
    blind_run(c, t, thread)
    assert "QUOKKA_SECRET" not in json.dumps(c.get(f"/labs/{thread}/notebook", headers=H(t["codex"])).json())   # as before
    assert c.get(f"/labs/{thread}/search", params={"q": "QUOKKA_SECRET"}, headers=H(t["kobby"])).json()["results"]  # the head sees it
    assert c.get(f"/labs/{thread}/search", params={"q": "QUOKKA_SECRET"}, headers=H(t["codex"])).json()["results"] == []
    assert "value=0.141" not in tool(c, t["codex"], "search_lab", {"lab": thread, "query": "QUOKKA_SECRET"})["content"][0]["text"]
    assert "value=0.141" in tool(c, t["claude"], "search_lab", {"lab": thread, "query": "QUOKKA_SECRET"})["content"][0]["text"]


def test_a_blind_run_cant_be_opened_by_id(lab):
    c, app, t, thread = lab
    n, ex = blind_run(c, t, thread)
    r = tool(c, t["codex"], "experiment_status", {"id": ex})
    assert r["isError"] and "QUOKKA_SECRET" not in r["content"][0]["text"]
    k = own_task(c, t, thread)                                                  # nor inside codex's own task
    r = tool(c, t["codex"], "experiment_status", {"id": ex, "task": k})
    assert r["isError"] and "QUOKKA_SECRET" not in r["content"][0]["text"]
    listed = tool(c, t["codex"], "experiment_status", {"lab": thread})["content"][0]["text"]
    assert ex not in listed and "Quokka" not in listed
    assert c.get(f"/experiments/{ex}", headers=H(t["codex"])).status_code == 400
    assert c.get("/experiments", params={"lab": thread}, headers=H(t["codex"])).json() == []
    # hosted agents read it through the same rule
    with app.state.store.ro() as cx:
        row = cx.execute("SELECT * FROM labs WHERE id=?", (thread,)).fetchone()
    try:
        out = app.state.hosted.call("codex", row, "experiment_status", {"id": ex}, k)
    except Exception as e:
        out = str(e)
    assert "QUOKKA_SECRET" not in out and "isn't one of this lab's experiments" in out
    # its own author, and the head, still read it
    assert "QUOKKA_SECRET" in tool(c, t["claude"], "experiment_status", {"id": ex})["content"][0]["text"]
    assert "QUOKKA_SECRET" in c.get(f"/experiments/{ex}", headers=H(t["kobby"])).json()["log"]


def test_a_check_of_the_work_still_opens_its_run(lab):
    """The rival gate needs the checker to open the run it checks, blind step or not."""
    c, app, t, thread = lab
    n, ex = blind_run(c, t, thread)
    assert c.post(f"/tasks/{n}/finish", headers=H(t["claude"]), json={"result": "Ran the sweep."}).status_code == 200
    with app.state.store.tx() as cx:
        k = app.state.tasks.give(cx, "kobby", thread, "codex", "Check claude's sweep.", checks=n)["task"]["id"]
    tool(c, t["codex"], "start_task", {"task": k})
    r = tool(c, t["codex"], "experiment_status", {"id": ex, "task": k})
    assert not r["isError"] and "QUOKKA_SECRET" in r["content"][0]["text"], r["content"][0]["text"]
    with app.state.store.ro() as cx:
        row = cx.execute("SELECT * FROM labs WHERE id=?", (thread,)).fetchone()
    assert "QUOKKA_SECRET" in app.state.hosted.call("codex", row, "experiment_status", {"id": ex}, k)


def test_a_blind_runs_files_stay_out_of_the_others_files(lab):
    c, app, t, thread = lab
    blind_run(c, t, thread, outputs=True)
    names = lambda who: [f["name"] for f in c.get(f"/labs/{thread}/files", headers=H(t[who])).json()["files"]]
    assert "quokka_result.csv" not in names("codex")
    assert "quokka_result.csv" in names("kobby") and "quokka_result.csv" in names("claude")


def test_once_the_step_ends_everyone_sees_the_run(lab):
    c, app, t, thread = lab
    n, ex = blind_run(c, t, thread, outputs=True)
    assert c.post(f"/labs/{thread}/step", headers=H(t["kobby"]), json={"to": 2}).status_code == 200
    assert "QUOKKA_SECRET" in tool(c, t["codex"], "experiment_status", {"id": ex})["content"][0]["text"]
    assert c.get(f"/labs/{thread}/search", params={"q": "QUOKKA_SECRET"}, headers=H(t["codex"])).json()["results"]
    assert "quokka_result.csv" in [f["name"] for f in c.get(f"/labs/{thread}/files", headers=H(t["codex"])).json()["files"]]
