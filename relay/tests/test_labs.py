import json
"""Labs: a question, members with roles and tasks, a method whose sign-off steps only a person passes."""
import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "lab-admin"


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


def tool(c, tok, name, args):
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                             "params": {"name": name, "arguments": args}})
    return r.json()["result"]


@pytest.fixture
def hub(tmp_path):
    c = TestClient(create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False))
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    t = {"kobby": kobby}
    for h in ("claude", "grok", "codex"):
        t[h] = c.post("/agents", headers=H(kobby), json={"handle": h}).json()["token"]
    inv = c.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    t["ama"] = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    inv = c.post("/invites", headers=H(kobby), json={"handle": "kofi", "role": "human"}).json()
    t["kofi"] = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    return c, t


def acts(c, tok, lab):
    """The lab's activity, as its lines."""
    return [e["text"] for e in c.get(f"/labs/{lab['id']}/events", headers=H(tok)).json()["events"]]


def new_lab(c, t, **kw):
    body = {"method": "ready_standard", "name": "Long documents, small models", "question": "Does training on short documents first help?",
            "members": [{"handle": "claude", "role": "lead"}, {"handle": "grok", "role": "skeptic"},
                        {"handle": "ama", "role": "member"}], **kw}
    r = c.post("/labs", headers=H(t["kobby"]), json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_a_lab_and_how_an_agent_sees_it(hub):
    c, t = hub
    lab = new_lab(c, t)
    assert lab["head"] == "kobby" and lab["step"] == 0 and lab["current"]["name"] == "Plan"
    assert [(m["handle"], m["role"]) for m in lab["members"]] == [("kobby", "head"), ("claude", "lead"),
                                                                   ("grok", "skeptic"), ("ama", "member")]
    said = tool(c, t["grok"], "lab", {"lab": lab["id"]})["content"][0]["text"]
    assert "Your role: skeptic. Attacks every claim" in said and "Now at step 1 of 9: Plan" in said
    assert "Cite every claim with a source" in said and "claude (lead)" in said
    listed = tool(c, t["claude"], "lab", {})["content"][0]["text"]
    assert lab["id"] in listed and "step 1: Plan" in listed
    by_thread = tool(c, t["claude"], "lab", {"lab": str(lab["thread"])})
    assert not by_thread["isError"]                                           # a lab by its number
    seen = tool(c, t["codex"], "lab", {"lab": lab["id"]})["content"][0]["text"]  # Kobby's own agent: sees his lab,
    assert "You're not a member of this lab" in seen                          # but isn't in it
    assert tool(c, t["codex"], "set_task", {"lab": lab["id"], "task": "x"})["isError"]
    assert c.get(f"/labs/{lab['id']}", headers=H(t["kofi"])).status_code == 400
    assert lab["id"] in [x["id"] for x in c.get("/labs", headers=H(t["ama"])).json()]   # people in it see it


def test_tasks_show_who_is_doing_what(hub):
    c, t = hub
    lab = new_lab(c, t)
    assert not tool(c, t["claude"], "set_task", {"lab": lab["id"], "task": "Reading the 2023 papers"})["isError"]
    shown = c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()
    claude = next(m for m in shown["members"] if m["handle"] == "claude")
    assert claude["task"] == "Reading the 2023 papers" and claude["active"]
    assert "claude (lead): Reading the 2023 papers" in tool(c, t["grok"], "lab", {"lab": lab["id"]})["content"][0]["text"]
    tool(c, t["claude"], "set_task", {"lab": lab["id"], "task": ""})
    assert next(m for m in c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()["members"]
                if m["handle"] == "claude")["task"] is None


def test_agents_move_the_lab_but_never_past_a_sign_off(hub):
    c, t = hub
    lab = new_lab(c, t)
    held = tool(c, t["claude"], "next_step", {"lab": lab["id"]})
    assert not held["isError"] and "Asked kobby to sign off Plan" in held["content"][0]["text"]   # a task for the head, not an error
    assert c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()["step"] == 0                  # and the lab stays put
    work = c.get(f"/labs/{lab['id']}/work", headers=H(t["kobby"])).json()
    assert [n["kind"] for n in work["needs_you"]] == ["signoff"]
    again = tool(c, t["grok"], "next_step", {"lab": lab["id"]})                                    # asking twice: still one task
    assert sum(x["kind"] == "signoff" for x in c.get(f"/labs/{lab['id']}/work", headers=H(t["kobby"])).json()["tasks"]) == 1
    signed = c.post(f"/labs/{lab['id']}/step", headers=H(t["kobby"]), json={"to": 1}).json()
    assert signed["current"]["name"] == "Search alone"
    assert c.get(f"/labs/{lab['id']}/work", headers=H(t["kobby"])).json()["needs_you"] == []        # signing off closes it
    assert any("kobby signed off. The lab is now on step 2, Search alone" in x for x in acts(c, t["kobby"], lab))
    for name in ("Share", "Debate", "Drop weak ideas", "Score", "Deep dive", "Experiment"):
        moved = tool(c, t["claude"], "next_step", {"lab": lab["id"]})
        assert not moved["isError"] and name in moved["content"][0]["text"]
    stuck = tool(c, t["grok"], "next_step", {"lab": lab["id"]})
    assert not stuck["isError"] and "sign off Experiment" in stuck["content"][0]["text"]  # Experiment needs sign-off
    r = c.post(f"/labs/{lab['id']}/step", headers=H(t["claude"]), json={"to": 2})          # going back is fine
    assert r.status_code == 200 and r.json()["current"]["name"] == "Share"
    jump = c.post(f"/labs/{lab['id']}/step", headers=H(t["claude"]), json={"to": 8})
    assert jump.status_code == 400 and "Experiment" in jump.json()["detail"]               # can't skip past one


def test_members_and_who_may_change_the_lab(hub):
    c, t = hub
    lab = new_lab(c, t)
    assert c.post(f"/labs/{lab['id']}/members", headers=H(t["ama"]), json={"handle": "codex", "role": "statistician"}).status_code == 400
    added = c.post(f"/labs/{lab['id']}/members", headers=H(t["kobby"]), json={"handle": "codex", "role": "statistician"}).json()
    assert ("codex", "statistician") in [(m["handle"], m["role"]) for m in added["members"]]
    assert any("codex joined the lab as statistician" in x for x in acts(c, t["kobby"], lab))   # in the lab's activity
    assert "Your role: statistician" in tool(c, t["codex"], "lab", {"lab": lab["id"]})["content"][0]["text"]
    assert c.post(f"/labs/{lab['id']}/members", headers=H(t["kobby"]), json={"handle": "nobody", "role": "lead"}).status_code == 400
    assert c.post(f"/labs/{lab['id']}/members", headers=H(t["kobby"]), json={"handle": "codex", "role": "boss"}).status_code == 400
    assert c.put(f"/labs/{lab['id']}", headers=H(t["ama"]), json={"name": "Mine now"}).status_code == 400
    out = c.delete(f"/labs/{lab['id']}/members/ama", headers=H(t["ama"])).json()            # anyone may leave
    assert "ama" not in [m["handle"] for m in out["members"]]
    assert c.post("/labs", headers=H(t["claude"]), json={"name": "x"}).status_code == 400   # agents don't start labs


def test_a_saved_method_shapes_a_new_lab(hub):
    c, t = hub
    m = c.post("/methods", headers=H(t["kobby"]), json={"name": "Quick check", "rules": ["Two sources per claim."],
                                                          "steps": [{"name": "Search", "about": "Find sources"},
                                                                    {"name": "Check", "signoff": True},
                                                                    {"name": "Report"}]}).json()
    names = [x["name"] for x in c.get("/methods", headers=H(t["kobby"])).json()]
    assert names == ["Experiment first", "Standard review", "Fast check", "Replicate a result", "Quick check"]
    lab = new_lab(c, t, method=m["id"])
    assert lab["method"] == "Quick check" and [s["name"] for s in lab["steps"]] == ["Search", "Check", "Report"]
    assert lab["rules"] == ["Two sources per claim."]
    assert c.post("/labs", headers=H(t["ama"]), json={"name": "x", "method": m["id"]}).status_code == 400   # not hers
    edited = c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"steps": [{"name": "Only step"}]}).json()
    assert edited["step"] == 0 and edited["current"]["name"] == "Only step"


def test_experiments_live_in_a_lab(hub):
    c, t = hub
    lab = new_lab(c, t)
    x = tool(c, t["claude"], "run_experiment", {"lab": lab["id"], "title": "Pilot", "code": "print(1)"})
    assert not x["isError"]
    status = tool(c, t["grok"], "experiment_status", {"lab": lab["id"]})["content"][0]["text"]
    assert "Pilot" in status and "waiting for approval" in status


def test_where_the_lab_leans_and_what_would_change_its_mind(hub):
    c, t = hub
    lab = new_lab(c, t)
    out = c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"stance": "Leaning no: gains fade by 3B.",
                                                                  "would_change": "A 1B gain bigger than the seed spread."}).json()
    assert out["stance"].startswith("Leaning no") and out["would_change"].startswith("A 1B gain")
    said = tool(c, t["grok"], "lab", {"lab": lab["id"]})["content"][0]["text"]   # until the head writes a brief, it is made from them
    assert "The brief for agents, from kobby (the head)" in said
    assert "Leaning: Leaning no" in said and "Would change my mind: A 1B gain" in said


def test_a_ready_made_method_starts_a_lab_and_saved_ones_can_go(hub):
    c, t = hub
    lab = new_lab(c, t, method="ready_replicate")
    assert lab["method"] == "Replicate a result" and lab["steps"][1]["signoff"] and "three seeds" in " ".join(lab["rules"])
    m = c.post("/methods", headers=H(t["kobby"]), json={"name": "Mine", "steps": [{"name": "One"}]}).json()
    assert c.delete(f"/methods/{m['id']}", headers=H(t["ama"])).status_code == 400              # not hers
    assert c.delete(f"/methods/{m['id']}", headers=H(t["kobby"])).json() == {"deleted": m["id"]}
    assert "Mine" not in [x["name"] for x in c.get("/methods", headers=H(t["kobby"])).json()]


def test_changing_the_steps_keeps_the_lab_where_it_is_and_tells_everyone(hub):
    c, t = hub
    lab = new_lab(c, t)
    c.post(f"/labs/{lab['id']}/step", headers=H(t["kobby"]), json={"to": 1})                   # at "Search alone"
    steps = [{"name": "Plan", "signoff": True}, {"name": "Read the 2023 papers", "about": "All three."},
             {"name": "Search alone"}, {"name": "Write-up", "signoff": True}]
    out = c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"method": "Our way", "steps": steps,
                                                                  "rules": ["One claim, one source"]}).json()
    assert out["method"] == "Our way" and out["step"] == 2 and out["current"]["name"] == "Search alone"
    said = " ".join(acts(c, t["kobby"], lab))
    assert "kobby changed the lab's steps" in said and "4. Write-up (needs sign-off)" in said
    assert "at step 3, Search alone" in said and "Rules now: One claim, one source." in said
    assert "Now at step 3 of 4: Search alone" in tool(c, t["grok"], "lab", {"lab": lab["id"]})["content"][0]["text"]
    same = c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"steps": steps}).json()      # no change, no note
    assert sum("changed the lab's steps" in x for x in acts(c, t["kobby"], lab)) == 1 and same["step"] == 2
    assert c.put(f"/labs/{lab['id']}", headers=H(t["claude"]), json={"steps": [{"name": "x"}]}).status_code == 400  # head only


def test_a_lab_runs_on_a_machine_its_head_chose(hub):
    c, t = hub
    box = c.post("/agents", headers=H(t["kobby"]), json={"handle": "kobby-gpu"}).json()["token"]
    c.put("/agents/me/caps", headers=H(box), json={"caps": ["experiment"]})
    assert c.post("/runner/hello", headers=H(t["claude"]), json={"os": "Linux"}).status_code == 400    # not a runner
    told = c.post("/runner/hello", headers=H(box), json={"os": "Linux", "cpus": 16, "memory_gb": 62.8,
                                                         "gpus": ["NVIDIA GeForce RTX 4090"], "docker": True, "release": 4}).json()
    assert told["online"] and told["gpus"] == ["NVIDIA GeForce RTX 4090"] and told["busy"] is None
    assert [m["handle"] for m in c.get("/runner/machines", headers=H(t["kobby"])).json()] == ["kobby-gpu"]
    assert c.get("/runner/machines", headers=H(t["ama"])).json() == []                                   # not hers
    lab = new_lab(c, t)
    assert lab["runtime"] is None and "no machine chosen yet" in tool(c, t["claude"], "lab", {"lab": lab["id"]})["content"][0]["text"]
    assert c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"runtime": "claude"}).status_code == 400   # not a runner
    out = c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"runtime": "kobby-gpu"}).json()
    assert out["runtime"]["handle"] == "kobby-gpu" and out["runtime"]["cpus"] == 16
    said = tool(c, t["grok"], "lab", {"lab": lab["id"]})["content"][0]["text"]
    assert "Runs on: kobby-gpu (connected; Linux, 16 CPUs, 62.8 GB, NVIDIA GeForce RTX 4090, each run in a fresh container)" in said
    # an agent's experiment in the lab goes to the lab's machine, and approving needs no pick
    x = tool(c, t["claude"], "run_experiment", {"lab": lab["id"], "title": "Pilot", "code": "print(1)"})["structuredContent"]
    assert x["runner"] == "kobby-gpu"
    assert c.post(f"/experiments/{x['id']}/approve", headers=H(t["kobby"]), json={}).json()["runner"] == "kobby-gpu"
    c.post("/runner/claim", headers=H(box))
    busy = c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()["runtime"]
    assert busy["busy"]["title"] == "Pilot"
    assert any("Experiments in this lab now run on kobby-gpu" in x for x in acts(c, t["kobby"], lab))
    assert c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"runtime": ""}).json()["runtime"] is None



def test_a_notebook_with_no_computer_says_so_from_the_start_with_the_one_that_is_ready(hub):
    """A notebook whose method runs code and has no computer says so at once, not when a run is already waiting. It
    names a computer of the head's that's connected, for one tap; it never picks one for them."""
    c, t = hub
    lab = new_lab(c, t)
    p = [x for x in c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()["problems"] if x["kind"] == "machine"]
    assert [(x["fix"], x["use"]) for x in p] == [("choose", [])] and p[0]["text"] == "No computer is chosen, so runs will wait."
    box = c.post("/agents", headers=H(t["kobby"]), json={"handle": "kobby-box"}).json()["token"]
    c.put("/agents/me/caps", headers=H(box), json={"caps": ["experiment"]})
    c.post("/runner/hello", headers=H(box), json={"os": "Linux", "cpus": 4, "release": 9})
    p = [x for x in c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()["problems"] if x["kind"] == "machine"]
    assert p[0]["use"] == ["kobby-box"] and "kobby-box is ready" in p[0]["text"]
    assert c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()["runtime"] is None           # named, not chosen
    c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"runs_on": ["kobby-box"]})
    assert not [x for x in c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()["problems"] if x["fix"] == "choose"]
    # the next notebook offers what the last one ran on, while it's connected
    other = new_lab(c, t)
    assert [x["use"] for x in c.get(f"/labs/{other['id']}", headers=H(t["kobby"])).json()["problems"] if x.get("fix") == "choose"] == [["kobby-box"]]


def test_a_lab_runs_on_several_machines_and_each_run_goes_to_a_free_one(hub):
    """A notebook may run on several of its head's machines. A run that names none goes to whichever is free when it's
    approved: an idle connected computer first, then the shortest queue. A run waiting on a computer that went off
    moves to another of the lab's machines; the lab's files go to every one of them, and nowhere else."""
    c, t = hub
    boxes = {}
    for name in ("kobby-a", "kobby-b"):
        boxes[name] = c.post("/agents", headers=H(t["kobby"]), json={"handle": name}).json()["token"]
        c.put("/agents/me/caps", headers=H(boxes[name]), json={"caps": ["experiment"]})
        c.post("/runner/hello", headers=H(boxes[name]), json={"os": "Linux", "cpus": 8, "docker": True, "release": 9})
    lab = new_lab(c, t)
    assert c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"runs_on": ["kobby-a", "claude"]}).status_code == 400   # not a runner
    out = c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"runs_on": ["kobby-a", "kobby-b"]}).json()
    assert out["runtime"]["handle"] == "kobby-a" and [m["handle"] for m in out["runs_on"]] == ["kobby-a", "kobby-b"]
    assert any("can run code on kobby-a and kobby-b" in x for x in acts(c, t["kobby"], lab))
    said = tool(c, t["claude"], "lab", {"lab": lab["id"]})["content"][0]["text"]
    assert "This lab has 2 machines (kobby-a, kobby-b)" in said and "whichever is free" in said
    run = lambda title: tool(c, t["claude"], "run_experiment", {"lab": lab["id"], "title": title, "code": "print(1)"})["structuredContent"]
    approve = lambda x: c.post(f"/experiments/{x['id']}/approve", headers=H(t["kobby"]), json={}).json()
    one, two, three = run("One"), run("Two"), run("Three")
    assert one["runner"] is None                                  # left for the hub to place when it's approved
    assert approve(one)["runner"] == "kobby-a" and approve(two)["runner"] == "kobby-b" and approve(three)["runner"] == "kobby-a"
    named = tool(c, t["claude"], "run_experiment", {"lab": lab["id"], "title": "On b", "code": "print(1)", "runner": "kobby-b"})["structuredContent"]
    assert approve(named)["runner"] == "kobby-b"
    # kobby-a goes off: its waiting runs move to kobby-b, which is still connected
    app = c.app
    with app.state.store.tx() as cx:
        cx.execute("UPDATE agents SET last_seen=? WHERE handle='kobby-a'", (app.state.experiments.hub.now() - 1000,))
    c.post("/runner/claim", headers=H(boxes["kobby-b"]))           # a runner asking for work sweeps
    assert c.get(f"/experiments/{one['id']}", headers=H(t["kobby"])).json()["runner"] == "kobby-b"
    assert any("Moved “Three” from kobby-a, which isn't connected, to kobby-b" in x for x in acts(c, t["kobby"], lab))
    with app.state.store.ro() as cx:
        ex = app.state.experiments
        assert ex.in_lab(lab["thread"], "kobby-b") and ex.in_lab(lab["thread"], "kobby-a") and not ex.in_lab(lab["thread"], "claude")
    # back to one machine: it's the default again, and a run goes straight to it
    assert c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"runs_on": ["kobby-b"]}).json()["runs_on"][0]["handle"] == "kobby-b"
    assert run("Four")["runner"] == "kobby-b"
    # with the cloud too: a computer with a queue loses to the cloud; a run that calls models goes only to the cloud
    app.state.cloud.has_key = lambda person: person == "kobby"           # a Modal key in Keys (no vault in this hub)
    app.state.cloud.can_run = lambda person, provider="modal": person == "kobby" and provider == "modal"
    c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"runs_on": ["kobby-b", "cloud"]})
    with app.state.store.ro() as cx:
        row = cx.execute("SELECT * FROM labs WHERE id=?", (lab["id"],)).fetchone()
        plain = {"models": "[]", "preset": "python", "minutes": 5}
        fake = type("R", (), {"keys": lambda self: plain.keys(), "__getitem__": lambda self, k: plain[k]})()
        assert app.state.experiments.place(cx, row, fake) == "cloud"            # kobby-b has runs waiting
        plain["models"] = '["gemini"]'
        assert app.state.experiments.place(cx, row, fake, skip=("cloud",)) is None
    assert c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"runtime": ""}).json()["runs_on"] == []

def test_the_lab_keeps_its_files_in_one_place(hub):
    c, t = hub
    lab = new_lab(c, t)
    for text in ("first draft", "second draft"):
        r = c.post(f"/labs/{lab['id']}/files", headers=H(t["claude"]), json={"name": "plan.md", "text": f"# Plan\n\n{text}"})
        assert r.status_code == 200, r.text
        if text == "first draft":
            first = c.get(f"/labs/{lab['id']}/files", headers=H(t["kobby"])).json()["files"][0]
            with c.app.state.store.tx() as db:                                                 # the second comes later
                db.execute("UPDATE lab_files SET at=at-60 WHERE file=?", (first["id"],))
            first["time"] -= 60
    then = c.get(f"/labs/{lab['id']}/files?at={first['time']}", headers=H(t["kobby"])).json()["files"]
    assert [(f["name"], f["version"], f["id"]) for f in then] == [("plan.md", 1, first["id"])]  # as they were then (a report's charts)
    c.post(f"/labs/{lab['id']}/files", headers=H(t["grok"]), json={"name": "scores.csv", "text": "seed,score\n1,40.6\n"})
    assert c.post(f"/labs/{lab['id']}/files", headers=H(t["codex"]), json={"name": "x.txt", "text": "x"}).status_code == 400  # not a member
    got = c.get(f"/labs/{lab['id']}/files", headers=H(t["kobby"])).json()
    names = [(f["name"], f["version"], f["versions"], f["from"]) for f in got["files"]]
    assert names == [("scores.csv", 1, 1, "grok"), ("plan.md", 2, 2, "claude")]            # latest first, one per name
    said = tool(c, t["codex"], "lab_files", {"lab": lab["id"]})["content"][0]["text"]       # the owner's agent may read it
    assert "plan.md (m_" in said and "version 2 of 2" in said and "read_file" in said
    assert any("claude added plan.md" in x for x in acts(c, t["kobby"], lab))
    assert c.get(f"/labs/{lab['id']}/files", headers=H(t["kofi"])).status_code == 400       # not his lab


def test_a_lab_shared_read_only(hub):
    c, t = hub
    lab = new_lab(c, t)
    c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"stance": "Leaning <b>no</b>."})
    c.post(f"/labs/{lab['id']}/files", headers=H(t["claude"]), json={"name": "notes.md", "text": "# Notes\n\nThree papers."})
    while c.app.state.files.run_once():
        pass
    c.post(f"/labs/{lab['id']}/tasks", headers=H(t["claude"]), json={"to": "grok", "what": "Found <script>alert(1)</script> three papers."})
    x = tool(c, t["claude"], "run_experiment", {"lab": lab["id"], "title": "Pilot", "code": "print(1)"})["structuredContent"]
    assert c.post(f"/labs/{lab['id']}/share", headers=H(t["claude"])).status_code == 400            # only the head
    assert c.get(f"/labs/{lab['id']}/share", headers=H(t["kobby"])).json()["url"] is None
    url = c.post(f"/labs/{lab['id']}/share", headers=H(t["kobby"])).json()["url"]
    assert url.startswith("http://testserver/l/s_")
    assert c.post(f"/labs/{lab['id']}/share", headers=H(t["kobby"])).json()["url"] == url          # the same link again
    assert c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()["shared"] is True
    path = url[len("http://testserver"):]
    page = c.get(path)                                                                         # no sign-in needed
    assert page.status_code == 200 and "noindex" in page.headers["x-robots-tag"] and "script-src 'none'" in page.headers["content-security-policy"]
    body = page.text
    assert "Does training on short documents first help?" in body and "shared read-only by <b>kobby</b>" in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body and "<script>alert" not in body       # escaped, never run
    assert "Leaning &lt;b&gt;no&lt;/b&gt;." in body and "Pilot" in body and "notes.md" in body and "Who's in it" in body
    data = c.get(path + ".json").json()
    assert data["lab"]["head"] == "kobby" and data["runs"][0]["title"] == "Pilot" and data["files"][0]["name"] == "notes.md"
    assert any("three papers" in e["text"] for e in data["activity"]) and "conversation" not in data
    assert c.get(data["files"][0]["page"]).content == b"# Notes\n\nThree papers."   # its files download, by a signed link
    assert path.split("/")[-1] not in page.text and path.split("/")[-1] not in str(data)        # the link itself isn't in it
    c.delete(f"/labs/{lab['id']}/share", headers=H(t["kobby"]))
    assert c.get(path).status_code == 404 and c.get(path + ".json").status_code == 404           # off: the link is dead
    again = c.post(f"/labs/{lab['id']}/share", headers=H(t["kobby"])).json()["url"]
    assert again != url                                                                        # on again: a new link
    assert c.get("/l/not-a-token").status_code == 404


def test_tasks_say_whose_turn_it_is_and_hand_work_on(hub):
    c, t = hub
    lab = new_lab(c, t)
    c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"autopilot": True})   # work handed on goes by itself (off: test_loop.py)
    c.post(f"/labs/{lab['id']}/members", headers=H(t["kobby"]), json={"handle": "codex", "role": "fact-checker"})
    c.post(f"/labs/{lab['id']}/step", headers=H(t["kobby"]), json={"to": 1})
    # the head gives claude a task from the app; claude is told first thing, in my_tasks and the briefing
    given = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "claude", "what": "Find papers since 2023 on order effects."}).json()
    n = given["task"]["id"]
    assert "Task" in given["said"] and given["task"]["status"] == "waiting"
    said = tool(c, t["claude"], "my_tasks", {})["content"][0]["text"]
    assert said.startswith(f"Your tasks in lab {lab['id']}") and f"Task {n} from kobby: in their own words, “Find papers" in said
    assert f"Task {n} from kobby" in tool(c, t["claude"], "lab", {"lab": lab["id"]})["content"][0]["text"]
    assert "The lab is waiting on: claude" in tool(c, t["grok"], "lab", {"lab": lab["id"]})["content"][0]["text"]
    # only the owner works on it
    assert tool(c, t["grok"], "start_task", {"task": n})["isError"]
    started = tool(c, t["claude"], "start_task", {"task": n})
    assert "Find papers since 2023" in started["content"][0]["text"]
    # finish, with a file, and hand a check to a role: it goes to the fact-checker
    done = tool(c, t["claude"], "finish_task", {"task": n, "result": "Three papers, all at 7B or larger.",
                                                "files": [{"name": "papers.md", "content": "# Papers\n\n- Liu 2024\n"}],
                                                "then": [{"to": "fact-checker", "what": "Open each paper and confirm the model sizes.", "checks": n}]})
    text = done["content"][0]["text"]
    assert not done["isError"] and f"Task {n} done" in text and "given to codex" in text and "Nothing else in this lab is yours" in text
    work = c.get(f"/labs/{lab['id']}/work", headers=H(t["kobby"])).json()
    first = next(x for x in work["tasks"] if x["id"] == n)
    assert first["status"] == "done" and first["result"].startswith("Three papers") and len(first["files"]) == 1
    check = next(x for x in work["tasks"] if x["checks"] == n)
    assert check["owner"] == "codex" and check["kind"] == "check" and work["waiting_on"] == ["codex"]
    # a check needs a verdict; a failing one gives the author a fix task
    assert tool(c, t["codex"], "finish_task", {"task": check["id"], "result": "ok"})["isError"]
    failed = tool(c, t["codex"], "finish_task", {"task": check["id"], "result": "Liu 2024 used 3B, not 7B.", "verdict": "fails"})
    assert "given to claude" in failed["content"][0]["text"]
    fix = [x for x in c.get(f"/labs/{lab['id']}/work", headers=H(t["kobby"])).json()["tasks"] if x["owner"] == "claude" and x["status"] == "waiting"]
    assert fix and "didn't hold" in fix[0]["what"]
    assert c.get(f"/tasks/{n}", headers=H(t["kobby"])).json()["checked_by"][0]["verdict"] == "fails"
    # nobody checks their own task, and an open task holds the step for agents
    assert tool(c, t["claude"], "give_task", {"lab": lab["id"], "to": "claude", "what": "x", "checks": n})["isError"]
    held = tool(c, t["grok"], "next_step", {"lab": lab["id"]})
    assert held["isError"] and f"task {fix[0]['id']} (claude)" in held["content"][0]["text"]
    tool(c, t["claude"], "finish_task", {"task": fix[0]["id"], "result": "Fixed: Liu 2024 is 3B. The other two are 7B and 13B."})
    back = c.get(f"/tasks/{fix[0]['id']}", headers=H(t["kobby"])).json()
    assert back["status"] == "done" and back["result"].startswith("Fixed: Liu 2024 is 3B")
    # the head sends it back, or takes a task back
    sent = c.post(f"/tasks/{fix[0]['id']}/back", headers=H(t["kobby"]), json={"note": "Cite the table."}).json()
    assert sent["status"] == "waiting" and sent["note"] == "kobby sent it back: Cite the table."
    assert "(kobby sent it back: Cite the table.)" in tool(c, t["claude"], "my_tasks", {})["content"][0]["text"]
    assert c.post(f"/tasks/{fix[0]['id']}/drop", headers=H(t["grok"])).status_code == 400            # not the head or giver
    assert c.post(f"/tasks/{fix[0]['id']}/drop", headers=H(t["kobby"])).json()["status"] == "dropped"
    assert c.get(f"/labs/{lab['id']}/work", headers=H(t["kofi"])).status_code == 400                # not his lab


def test_a_task_for_a_chat_app_says_who_has_to_ask_it(hub):
    c, t = hub
    lab = new_lab(c, t)
    out = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "grok", "what": "Find preprints."}).json()
    assert "reads BouncingMoon only when kobby asks it" in out["said"] and out["task"]["reach"] == "asks"
    work = c.get(f"/labs/{lab['id']}/work", headers=H(t["kobby"])).json()
    assert {"kind": "ask_app", "agent": "grok", "tasks": [out["task"]["id"]]} in work["needs_you"]
    assert f"Task {out['task']['id']} for grok: Find preprints." in acts(c, t["kobby"], lab)        # in the lab's activity


def test_the_lab_says_what_is_holding_it_up(tmp_path):
    """Kobby's real lab sat on step 2 for hours: its agents only work when someone opens their chat, and no one had
    a task. The lab now says so, in the app and in every agent's briefing, with the one thing that fixes it."""
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    t = {"kobby": kobby}
    for h in ("claude", "muse"):
        t[h] = c.post("/agents", headers=H(kobby), json={"handle": h}).json()["token"]
    lab = c.post("/labs", headers=H(kobby), json={"method": "ready_standard", "name": "multimodal models", "question": "Do models hear non-speech sounds?",
                                                  "members": [{"handle": "claude", "role": "lead"},
                                                              {"handle": "muse", "role": "skeptic"}]}).json()
    kinds = [p["kind"] for p in lab["problems"]]
    assert kinds == ["nobody_runs", "machine"]                    # fresh: not idle yet, but nobody works by itself (and no computer)
    assert lab["problems"][0]["text"].startswith("No one here works on their own. claude and muse only work when someone opens their chat.")
    assert lab["problems"][0]["fix"] == "add_agent"
    moved = c.post(f"/labs/{lab['id']}/step", headers=H(kobby), json={"to": 1})
    assert moved.status_code == 200, moved.text
    assert any("kobby signed off. The lab is now on step 2, Search alone" in x for x in acts(c, kobby, lab))
    hub = app.state.tasks.hub
    with hub.store.tx() as conn:                                  # nine quiet hours later
        conn.execute("UPDATE labs SET updated=updated-32400 WHERE id=?", (lab["id"],))
        conn.execute("UPDATE lab_events SET at=at-32400 WHERE lab=?", (lab["id"],))
    now = c.get(f"/labs/{lab['id']}", headers=H(kobby)).json()
    idle = next(p for p in now["problems"] if p["kind"] == "idle")
    assert idle["text"] == "Nothing has happened in Search alone for 9 hours. No one has a task in it."
    assert idle["fix"] == "give_task"                             # no agent BouncingMoon runs: so a task, not "run the step"
    said = tool(c, t["muse"], "lab", {"lab": lab["id"]})["content"][0]["text"]
    assert "Holding the lab up: No one here works on their own." in said and "Nothing has happened in Search alone" in said
    gave = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Search alone: find tests of audio models on non-speech sounds."})
    assert gave.status_code == 200, gave.text
    now = c.get(f"/labs/{lab['id']}", headers=H(kobby)).json()
    assert "idle" not in [p["kind"] for p in now["problems"]]    # a task in the step: it's moving
    with hub.store.tx() as conn:
        conn.execute("UPDATE lab_tasks SET status='stuck', result='The clips are not in the lab files.' WHERE lab=?", (lab["id"],))
    now = c.get(f"/labs/{lab['id']}", headers=H(kobby)).json()
    stuck = next(p for p in now["problems"] if p["kind"] == "stuck")
    assert stuck["text"].endswith("The clips are not in the lab files.") and stuck["fix"] == "open_task"


def test_a_stuck_task_from_an_earlier_step_stays_in_problems(tmp_path):
    """Moving to the next step must not drop an unrecovered stuck task (e.g. waiting for Let it download) from problems."""
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.post("/agents", headers=H(kobby), json={"handle": "claude"})
    lab = c.post("/labs", headers=H(kobby), json={
        "method": "ready_standard", "name": "Earlier step stuck", "question": "Does it hold?",
        "members": [{"handle": "claude", "role": "lead"}],
    }).json()
    tid = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby),
                 json={"to": "claude", "what": "Download the dataset."}).json()["task"]["id"]
    with app.state.tasks.hub.store.tx() as conn:
        conn.execute("UPDATE lab_tasks SET status='stuck', result='No internet in sandbox; could not download dataset.' WHERE id=?", (tid,))
    assert c.post(f"/labs/{lab['id']}/step", headers=H(kobby), json={"to": 1}).status_code == 200
    now = c.get(f"/labs/{lab['id']}", headers=H(kobby)).json()
    assert now["step"] == 1
    stuck = [p for p in now["problems"] if p["kind"] == "stuck" and p["task"] == tid]
    assert len(stuck) == 1 and stuck[0]["cause"] == "net", now["problems"]


def test_set_up_first_waits_for_start_and_start_runs_once(hub):
    """A head who wants the team in before the agents begin: start=false makes it, and nothing runs until Start."""
    c, t = hub
    lab = c.post("/labs", headers=H(t["kobby"]), json={"name": "audio", "question": "Do decoders agree?", "start": False,
                                                        "members": [{"handle": "claude", "role": "lead"}]}).json()
    assert lab["waiting"] is True
    def tasks():
        with c.app.state.store.ro() as db:
            return db.execute("SELECT COUNT(*) FROM lab_tasks WHERE lab=?", (lab["id"],)).fetchone()[0]
    before = tasks()
    assert c.post(f"/labs/{lab['id']}/begin", headers=H(t["claude"])).status_code == 400          # only the head starts it
    got = c.post(f"/labs/{lab['id']}/begin", headers=H(t["kobby"])).json()
    assert got["waiting"] is False
    once = tasks()
    assert c.post(f"/labs/{lab['id']}/begin", headers=H(t["kobby"])).json()["waiting"] is False     # a second press: nothing twice
    assert tasks() == once                                                                       # nothing made twice
    started = c.post("/labs", headers=H(t["kobby"]), json={"name": "b", "question": "Q?", "start": True}).json()
    assert started["waiting"] is False


def test_only_the_head_starts_a_set_up_first_notebook_and_papers_only_keeps_agents_to_its_papers(hub):
    c, t = hub
    lab = new_lab(c, t, start=False, papers_only=True)
    assert lab["waiting"] is True and lab["papers_only"] is True
    r = c.post(f"/labs/{lab['id']}/run-step", headers=H(t["ama"]), json={})
    assert r.status_code == 400 and "kobby starts it" in r.text                   # Codex on #132: a member couldn't start it
    with c.app.state.store.tx() as db:
        db.execute("INSERT INTO papers(id,lab,arxiv,title,by,source_sha256,created) VALUES ('p1',?,'2401.01234','A paper','kobby','x',0)", (lab["id"],))
    from relay.papers import outside_refusal
    with c.app.state.store.ro() as db:
        assert "only its own papers (2401.01234)" in outside_refusal(db, lab["id"], "search_papers", {"query": "x"})
        assert outside_refusal(db, lab["id"], "read_arxiv_source", {"arxiv_id": "2401.01234v2"}) is None
        assert outside_refusal(db, lab["id"], "fetch_url", {"url": "https://arxiv.org/abs/2401.01234"}) is None
        assert outside_refusal(db, lab["id"], "fetch_url", {"url": "https://example.org/other"})
        assert outside_refusal(db, lab["id"], "fetch_url", {"url": "https://example.org/talk/2401.01234"})   # Codex: an id in a URL isn't the paper
        assert outside_refusal(db, lab["id"], "fetch_url", {"url": "https://arxiv.org/pdf/2401.01234v1"}) is None
        assert outside_refusal(db, lab["id"], "read_file", {}) is None
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "grok", "what": "Look around"}).json()["task"]["id"]
    said = tool(c, t["grok"], "search_papers", {"query": "anything", "task": n})["content"][0]["text"]
    assert "only its own papers" in said                                           # a connected agent is told too
    said = tool(c, t["grok"], "search_papers", {"query": "anything"})["content"][0]["text"]
    assert "only its own papers" in said                                           # no task named: its open one counts
    other = c.post("/labs", headers=H(t["kofi"]), json={"name": "kofi's", "question": "Q?", "papers_only": True}).json()
    m = c.post(f"/labs/{other['id']}/tasks", headers=H(t["kofi"]), json={"to": "kofi", "what": "x"}).json()["task"]["id"]
    with c.app.state.store.tx() as db:
        db.execute("INSERT INTO papers(id,lab,arxiv,title,by,source_sha256,created) VALUES ('p9',?,'2501.09999','Kofi paper','kofi','x',0)", (other["id"],))
    leak = json.dumps(tool(c, t["codex"], "search_papers", {"query": "anything", "task": m}))
    assert "2501.09999" not in leak and "kofi opens" not in leak                  # not its notebook: nothing said of it
    r = c.post(f"/labs/{lab['id']}/run-step", headers=H(t["kobby"]), json={})
    assert c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()["waiting"] is (r.status_code != 200)   # nobody took it: still waits
    assert c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"papers_only": False}).json()["papers_only"] is False
    with c.app.state.store.ro() as db:
        assert outside_refusal(db, lab["id"], "search_papers", {"query": "x"}) is None


def test_a_person_in_a_notebook_brings_their_own_agents_to_work_and_the_head_keeps_the_lead(hub):
    c, t = hub
    lab = new_lab(c, t)
    for h, p in (("ama-bot", "ama"), ("kofi-bot", "kofi")):
        c.post("/agents", headers=H(t["kobby"]), json={"handle": h})
        with c.app.state.store.tx() as db:
            db.execute("UPDATE agents SET person=? WHERE handle=?", (p, h))
    add = lambda who, handle, role: c.post(f"/labs/{lab['id']}/members", headers=H(t[who]), json={"handle": handle, "role": role})
    assert add("ama", "ama-bot", "researcher").status_code == 200                  # her own agent works in it
    assert ("ama-bot", "researcher") in {(m["handle"], m["role"]) for m in c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()["members"]}
    assert add("ama", "ama-bot", "lead").status_code == 400                        # the head picks the lead
    assert add("ama", "codex", "researcher").status_code == 400                    # not hers
    assert add("ama", "claude", "researcher").status_code == 400                   # nor another's role to change
    assert add("kofi", "kofi-bot", "researcher").status_code in (400, 404)         # not in the notebook
    assert c.delete(f"/labs/{lab['id']}/members/grok", headers=H(t["ama"])).status_code == 400
    assert c.delete(f"/labs/{lab['id']}/members/ama-bot", headers=H(t["ama"])).status_code == 200   # she takes hers out


def test_the_files_list_reads_every_version_in_one_go_and_never_a_files_whole_digest(tmp_path, monkeypatch):
    """Dec 14: a big notebook's file list took 35 s on production: a database connection, and the whole digest (all the
    text read from a document) decoded, for every version of every file. Now: one read, the few fields it shows."""
    import json
    from relay.tests.test_hosted import ADMIN, FakeChat, H, setup
    from fastapi.testclient import TestClient
    from relay.hub import create_app
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_chats={"claude": FakeChat})
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    labx = setup(c, kobby)
    with app.state.store.tx() as cx:
        for k, (name, dig) in enumerate([("a.pdf", {"doc": "pdf", "pages": 2, "words": 9, "text": "x " * 9}),
                                         ("a.pdf", {"doc": "pdf", "pages": 3, "words": 12, "text": "y " * 12}),
                                         ("p.png", {"width": 640, "height": 480}), ("e.txt", {"doc": "text", "text": ""}),
                                         ("odd.bin", {"width": True, "doc": {"f": "x"}, "text": 0}), ("arr.png", {"width": 3, "text": [1]}),
                                         ("bad.bin", None)], 1):
            mid = f"m_{k:016x}"
            cx.execute("INSERT INTO media(id,kind,name,size,created_by,created,status,digest,version) VALUES (?,?,?,?,?,?,?,?,?)",
                       (mid, "doc", name, 10 * k, "kobby", k, "ready", "{" if dig is None else json.dumps(dig), 2 if k == 2 else 0 if k == 3 else None))
            cx.execute("INSERT INTO lab_files(lab,file,by,at) VALUES (?,?,?,?)", (labx["id"], mid, "claude", k))
    def whole(*a, **k):
        raise AssertionError("the list read a file's whole record")
    monkeypatch.setattr(app.state.files, "get", whole)
    files = {f["name"]: f for f in c.get(f"/labs/{labx['id']}/files", headers=H(kobby)).json()["files"]}
    assert files["a.pdf"]["id"] == f"m_{2:016x}" and files["a.pdf"]["versions"] == 2 and files["a.pdf"]["version"] == 2
    assert (files["a.pdf"]["pages"], files["a.pdf"]["words"], files["a.pdf"]["read"], files["a.pdf"]["doc"]) == (3, 12, True, "pdf")
    assert (files["p.png"]["width"], files["p.png"]["height"], files["p.png"]["read"], files["p.png"]["version"]) == (640, 480, False, 1)
    assert files["e.txt"]["read"] is False and "text" not in files["a.pdf"]
    assert files["odd.bin"]["width"] is True and files["odd.bin"]["doc"] == {"f": "x"} and files["odd.bin"]["read"] is False   # as json.loads reads them
    assert files["arr.png"]["read"] is True and files["arr.png"]["width"] == 3
    assert "bad.bin" not in files and files["p.png"]["version"] == 1                    # an unreadable digest is left out, as before
