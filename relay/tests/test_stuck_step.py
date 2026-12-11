"""A step that can't move on says so, with who to give its wrap-up to; that task can be given to another agent like any
other; an agent stuck again and again reads as one row, not one per task."""
from relay.tests.test_hosted import H, SCRIPT, lab  # noqa: F401  (lab is a fixture)


def make(c, kobby):
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-ant-real-secret-123"})
    for n in ("glm", "kimi"):
        assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": n}).status_code == 200
    return c.post("/labs", headers=H(kobby), json={"name": "Stuck", "question": "Q?", "method": "ready_standard",
                                                   "members": [{"handle": "glm", "role": "lead"}, {"handle": "kimi", "role": "researcher"}]}).json()


def stuck(app, lab_id, owner, what, why, purpose=None):
    hub = app.state
    with hub.store.tx() as cx:
        n = hub.tasks.give(cx, "relay", lab_id, owner, what)["task"]["id"]
        cx.execute("UPDATE lab_tasks SET status='stuck', result=?, purpose=? WHERE id=?", (why, purpose, n))
        cx.execute("DELETE FROM lab_tasks WHERE lab=? AND id!=? AND purpose='kickoff'", (lab_id, n))   # the step's own start, out of the way
    return n


def probs(c, kobby, lab_id):
    return c.get(f"/labs/{lab_id}", headers=H(kobby)).json()["problems"]


def test_a_step_whose_wrap_up_is_stuck_says_so_and_goes_to_another_agent(lab):
    c, app, kobby = lab
    SCRIPT["glm"] = SCRIPT["kimi"] = []
    lx = make(c, kobby)
    n = stuck(app, lx["id"], "glm", "Wrap up step 1, Plan", "Your model server says the account is out of credit.", "wrapup")
    ps = probs(c, kobby, lx["id"])
    row = next(p for p in ps if p["kind"] == "step_stuck")
    assert row["task"] == n and row["who"] == "glm" and row["to"] == "kimi" and row["fix"] == "reassign"
    assert row["text"].startswith("Step 1, Plan, hasn't moved for") and "glm can't wrap it up: Your model server says" in row["text"]
    assert not any(p["kind"] == "stuck" and p.get("task") == n for p in ps)          # said once, as the step's row

    r = c.post(f"/tasks/{n}/reassign", headers=H(kobby), json={"to": "kimi"})
    assert r.status_code == 200, r.text
    with app.state.store.ro() as cx:
        new = cx.execute("SELECT owner, purpose FROM lab_tasks WHERE id=?", (r.json()["task"]["id"],)).fetchone()
    assert (new["owner"], new["purpose"]) == ("kimi", "wrapup")
    assert not any(p["kind"] == "step_stuck" for p in probs(c, kobby, lx["id"]))


def test_an_agent_stuck_again_and_again_is_one_row(lab):
    c, app, kobby = lab
    SCRIPT["glm"] = SCRIPT["kimi"] = []
    lx = make(c, kobby)
    ids = [stuck(app, lx["id"], "kimi", f"Check task {i}", "The lab will not record this verdict while the original task is unfinished.")
           for i in range(4)]
    ps = probs(c, kobby, lx["id"])
    rep = [p for p in ps if p["kind"] == "repeat"]
    assert len(rep) == 1 and rep[0]["who"] == "kimi" and rep[0]["tasks"] == ids and rep[0]["task"] == ids[-1]
    assert rep[0]["text"].startswith("kimi is stuck on 4 tasks here") and "“Check task 3”: The lab will not record" in rep[0]["text"]
    assert not any(p["kind"] == "stuck" and p["who"] == "kimi" for p in ps)
    assert all("_why" not in p for p in ps)
    # two are not a pattern
    with app.state.store.tx() as cx:
        cx.execute(f"UPDATE lab_tasks SET status='dropped' WHERE id IN ({ids[0]},{ids[1]})")
    ps = probs(c, kobby, lx["id"])
    assert not any(p["kind"] == "repeat" for p in ps) and sum(p["kind"] == "stuck" and p["who"] == "kimi" for p in ps) == 2
