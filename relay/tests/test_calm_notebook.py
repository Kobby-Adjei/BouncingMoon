"""The notebook shows research, not plumbing: every cell names its step, the lead's chores (kickoff and wrap-up, marked by
the task's purpose) come marked, and the shared page folds them into one line per step and lists only the research in
its contents, step by step."""
import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "calm-admin"


def H(t):
    return {"Authorization": f"Bearer {t}"}


@pytest.fixture
def nb(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    tok = {h: c.post("/agents", headers=H(kobby), json={"handle": h}).json()["token"] for h in ("lead", "codex")}
    lab = c.post("/labs", headers=H(kobby), json={"name": "Order", "question": "Which sound came first?",
                                                 "members": [{"handle": "lead", "role": "lead"}, {"handle": "codex", "role": "researcher"}]}).json()
    c.put(f"/labs/{lab['id']}", headers=H(kobby), json={"autopilot": True})     # the agents hand work on by themselves (off: test_loop.py)
    S = app.state

    def chore(purpose, what):
        with S.store.tx() as cx:
            n = S.tasks.give(cx, "relay", lab["id"], "lead", what)["task"]["id"]
            cx.execute("UPDATE lab_tasks SET purpose=? WHERE id=?", (purpose, n))
        c.post(f"/tasks/{n}/finish", headers=H(tok["lead"]), json={"result": "Handed out."})
        return n

    k1 = chore("kickoff", "Coordinate step 1, Plan")
    w = c.post(f"/labs/{lab['id']}/tasks", headers=H(tok["lead"]), json={"to": "codex", "what": "Write the plan."}).json()["task"]["id"]
    c.post(f"/tasks/{w}/finish", headers=H(tok["codex"]), json={"result": "The plan is fixed before the test set is opened."})
    u1 = chore("wrapup", "Wrap up step 1, Plan")
    S.labs.move({"handle": "kobby", "role": "human"}, lab["id"], 1)
    k2 = chore("kickoff", "Coordinate step 2, Quick prior-work check")
    c.post(f"/labs/{lab['id']}/notes", headers=H(kobby), json={"text": "## My read\nSo far so good."})
    return c, app, kobby, lab, (k1, w, u1, k2)


def test_cells_name_their_step_and_the_leads_chores_are_marked(nb):
    c, app, kobby, lab, (k1, w, u1, k2) = nb
    cells = c.get(f"/labs/{lab['id']}/notebook", headers=H(kobby)).json()["cells"]
    by = {x.get("task"): x for x in cells if x["kind"] == "task"}
    assert [by[n]["chore"] for n in (k1, w, u1, k2)] == [True, False, True, True]
    assert [by[n]["step"] for n in (k1, w, u1, k2)] == [0, 0, 0, 1]
    note = next(x for x in cells if x["kind"] == "note")
    assert note["step"] == 1                                                    # by when it came in: the notebook was on step 2


def test_the_shared_page_folds_the_chores_and_lists_only_the_research(nb):
    c, app, kobby, lab, _ = nb
    token = c.post(f"/labs/{lab['id']}/share", headers=H(kobby)).json()["url"].rsplit("/l/", 1)[1]
    page = c.get(f"/l/{token}").text
    toc = page[page.index("<div class=toc>"):page.index("Who's in it")]
    assert "Coordinate step" not in toc and "Wrap up step" not in toc               # the contents: research only
    assert "' open><summary><span class=sn>2</span><span class=sname>Quick prior-work check</span><span class=now>now</span>" in toc   # the current step, open
    assert "<details class='tstep'><summary><span class=sn>1</span><span class=sname>Plan</span><span class='mk ok'>✓" in toc   # a past one, shut
    assert "The plan is fixed before the test" in toc                             # what was found, not the ask
    assert page.count("<details class=chorefold>") == 2                            # one line a step, opening to its chores
    assert "lead coordinated this step · 2 tasks" in page and "lead coordinated this step · 1 task <" in page
    assert "Coordinate step 1, Plan" in page                                       # still there, folded
