"""What holds a notebook up, each with the one thing that fixes it: a limit reached, a run waiting for an OK, a helper's
computer that isn't listening, a stuck task. Named by their own words, never by a number."""
from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "unstick-admin"


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


def setup(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    inv = c.post("/helpers/invite", headers=H(kobby), json={"name": "codex-mac", "app": "codex"}).json()
    codex = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    c.put("/agents/me/listener", headers=H(codex), json={"app": "codex", "machine": "Mac"})
    c.put("/agents/codex-mac/profile", headers=H(kobby), json={"name": "Stats checker"})
    lab = c.post("/labs", headers=H(kobby), json={"name": "Sound order", "question": "Can models tell which sound came first?",
                                                  "members": [{"handle": "codex-mac", "role": "researcher"}]}).json()
    return app, c, kobby, codex, lab


def problems(c, kobby, lab):
    return c.get(f"/labs/{lab['id']}", headers=H(kobby)).json()["problems"]


def test_a_stuck_task_is_named_by_what_it_asks_and_its_agent_by_its_name(tmp_path):
    app, c, kobby, codex, lab = setup(tmp_path)
    t = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "codex-mac", "what": "Find the two benchmarks that test sound order in audio models"}).json()
    n = t["task"]["id"]
    with app.state.tasks.hub.store.tx() as conn:
        conn.execute("UPDATE lab_tasks SET status='stuck', result='No access to the clips.' WHERE id=?", (n,))
    stuck = next(p for p in problems(c, kobby, lab) if p["kind"] == "stuck")
    assert stuck["text"] == "Stats checker stopped on “Find the two benchmarks that test sound order…”: No access to the clips."
    assert stuck["task"] == n and f"task {n}" not in stuck["text"]
    # sent back, it's the agent's again: the one-click retry
    assert c.post(f"/tasks/{n}/back", headers=H(kobby), json={"note": "Try again"}).json()["status"] == "waiting"


def test_a_helper_whose_computer_isnt_listening_says_so(tmp_path):
    app, c, kobby, codex, lab = setup(tmp_path)
    c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "codex-mac", "what": "Write the seed-spread analysis"})
    assert not any(p["kind"] == "asleep" for p in problems(c, kobby, lab))          # listening: it picks the task up itself
    with app.state.tasks.hub.store.tx() as conn:
        conn.execute("UPDATE agents SET listener_seen=listener_seen-3600 WHERE handle='codex-mac'")
    p = next(p for p in problems(c, kobby, lab) if p["kind"] == "asleep")
    assert p["fix"] == "start_helper" and p["app"] == "codex" and p["who"] == "codex-mac"
    assert p["text"] == "Stats checker has “Write the seed-spread analysis” waiting, but its computer isn't listening."


def test_a_run_waiting_for_an_ok_and_the_limits_each_say_what_fixes_them(tmp_path):
    app, c, kobby, codex, lab = setup(tmp_path)
    gpu = c.post("/agents", headers=H(kobby), json={"handle": "kobby-gpu"}).json()["token"]
    c.put("/agents/me/caps", headers=H(gpu), json={"caps": ["experiment"]})
    c.put(f"/labs/{lab['id']}", headers=H(kobby), json={"runtime": "kobby-gpu"})
    run = c.post("/experiments", headers=H(kobby), json={"lab": lab["id"], "title": "Short first vs mixed order", "runner": "kobby-gpu",
                                                         "code": "print(1)"}).json()
    ok = next(p for p in problems(c, kobby, lab) if p["kind"] == "approval")
    assert ok == {"kind": "approval", "who": "kobby", "run": run["id"], "fix": "approve", "by": "kobby", "at": run["created"],   # since it was proposed
                  "text": "“Short first vs mixed order” waits for kobby's OK to run."}
    c.post(f"/experiments/{run['id']}/decline", headers=H(kobby))
    assert not any(p["kind"] == "approval" for p in problems(c, kobby, lab))
    # the money limit, said with both numbers; raised through the lab's own settings, it's gone
    c.put(f"/labs/{lab['id']}", headers=H(kobby), json={"budget": 1})
    t = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "codex-mac", "what": "Anything"}).json()["task"]["id"]
    with app.state.tasks.hub.store.tx() as conn:
        conn.execute("UPDATE lab_tasks SET cost=1.5 WHERE id=?", (t,))
    b = next(p for p in problems(c, kobby, lab) if p["kind"] == "budget")
    assert b["fix"] == "budget" and b["text"].startswith("$1.50 of $1.00 spent: the lab reached its limit.")
    c.put(f"/labs/{lab['id']}", headers=H(kobby), json={"budget": 5})
    assert not any(p["kind"] == "budget" for p in problems(c, kobby, lab))
    # cloud time: a lab that used all its minutes
    c.put(f"/labs/{lab['id']}", headers=H(kobby), json={"cloud_limit": 0})
    with app.state.tasks.hub.store.tx() as conn:                     # code runs in the cloud (its token is a separate notice)
        conn.execute("UPDATE labs SET runtime='cloud' WHERE id=?", (lab["id"],))
    p = next(p for p in problems(c, kobby, lab) if p["kind"] == "cloud_limit")
    assert p["fix"] == "cloud_limit" and p["text"] == "The lab used its 0 minutes of cloud time. Code waits until it's raised."
    c.put(f"/labs/{lab['id']}", headers=H(kobby), json={"cloud_limit": 600})
    assert not any(p["kind"] == "cloud_limit" for p in problems(c, kobby, lab))
