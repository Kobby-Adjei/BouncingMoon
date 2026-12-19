"""The review of PR #77 (agent names, one-click fixes): a removed agent's connections end with it and its name is never
anyone else's; a blind step's work stays out of the problem list; names can't pass for someone else's; the one-click
fixes do exactly what they show, on the notebook they were drawn for; older helpers still work."""
import os
import re

from fastapi.testclient import TestClient

from relay.hub import create_app, name_key
from relay.tests.test_oauth import connect, mcp

ADMIN = "pr77-admin"
WEB = os.path.join(os.path.dirname(__file__), "..", "web")


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


def setup(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    inv = c.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    return app, c, kobby, ama


def helper(c, person, name, app="codex"):
    inv = c.post("/helpers/invite", headers=H(person), json={"name": name, "app": app}).json()
    assert "code" in inv, inv
    return c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]


def db(app):
    return app.state.tasks.hub.store


# ------------------------------------------------------------------ 1. a removed agent's way in ends with it
def test_removing_an_agent_ends_its_app_connections_and_its_name_is_never_reused(tmp_path):
    app, c, kobby, ama = setup(tmp_path)
    tokens, cid = connect(c, ama, new_agent="ama-claude")
    assert mcp(c, tokens["access_token"]).status_code == 200
    assert c.delete("/agents/ama-claude", headers=H(ama)).json() == {"removed": "ama-claude", "dropped": [], "moved": []}
    with db(app).ro() as conn:
        assert not conn.execute("SELECT 1 FROM oauth_tokens WHERE handle='ama-claude'").fetchone()
    # its name can't come back as a person, an agent, a helper or an app's new agent
    assert c.post("/people", headers=H(kobby), json={"handle": "ama-claude", "email": "x@example.com"}).status_code == 409
    assert c.post("/agents", headers=H(kobby), json={"handle": "ama-claude"}).status_code == 409
    assert c.post("/helpers/invite", headers=H(ama), json={"name": "ama-claude", "app": "codex"}).status_code == 409
    assert c.get("/agents/me", headers=H(tokens["access_token"])).status_code == 401
    r = c.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": cid})
    assert r.status_code == 400


def test_a_token_opens_only_the_agent_it_was_given_to(tmp_path):
    """Even if a token row outlived its agent and the name came back (an old hub, a restore), it opens nothing: it's older
    than the agent its name now belongs to."""
    app, c, kobby, ama = setup(tmp_path)
    tokens, cid = connect(c, ama, new_agent="ama-claude")
    with db(app).tx() as conn:                     # the old way a removal left things: the agent gone, its tokens kept
        saved = [dict(r) for r in conn.execute("SELECT * FROM oauth_tokens WHERE handle='ama-claude'")]
        conn.execute("DELETE FROM agents WHERE handle='ama-claude'")
    assert c.post("/people", headers=H(kobby), json={"handle": "ama-claude", "email": "y@example.com"}).status_code == 200
    with db(app).tx() as conn:
        assert conn.execute("SELECT COUNT(*) FROM oauth_tokens WHERE handle='ama-claude'").fetchone()[0] == len(saved)
    assert c.get("/agents/me", headers=H(tokens["access_token"])).status_code == 401
    r = c.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": cid})
    assert r.status_code == 400


# ------------------------------------------------------------------ 2. a blind step stays blind in the problem list
def test_the_problem_list_keeps_a_blind_steps_work_out_of_sight(tmp_path):
    app, c, kobby, ama = setup(tmp_path)
    helper(c, kobby, "codex-mac")
    lab = c.post("/labs", headers=H(kobby), json={"method": "ready_standard", "name": "Blind", "question": "Q?",
                                                  "members": [{"handle": "codex-mac", "role": "researcher"},
                                                              {"handle": "ama", "role": "researcher"}]}).json()
    lid = lab["id"]
    assert c.post(f"/labs/{lid}/step", headers=H(kobby), json={"to": 1}).status_code == 200        # Search alone
    n = c.post(f"/labs/{lid}/tasks", headers=H(kobby), json={"to": "codex-mac", "what": "Secret lead in Liu 2024 table three"}).json()["task"]["id"]
    with db(app).tx() as conn:
        conn.execute("UPDATE lab_tasks SET status='stuck', result='Liu 2024 has no table three.' WHERE id=?", (n,))
    head = c.get(f"/labs/{lid}", headers=H(kobby)).json()["problems"]
    assert any(p.get("task") == n and "Secret lead" in p["text"] for p in head)                    # the head sees the lab
    seen = c.get(f"/labs/{lid}", headers=H(ama)).json()
    assert not any(p.get("task") == n or "Secret" in p["text"] or "Liu" in p["text"] for p in seen["problems"])
    nb = c.get(f"/labs/{lid}/notebook", headers=H(ama)).json()
    assert not any(p.get("task") == n for p in nb["lab"]["problems"])
    assert not any(x.get("task") == n for x in nb["cells"])                                        # as the notebook does
    # the step over, it's everyone's again
    c.post(f"/labs/{lid}/step", headers=H(kobby), json={"to": 2})
    with db(app).tx() as conn:
        conn.execute("UPDATE lab_tasks SET step=2 WHERE id=?", (n,))
    assert any(p.get("task") == n for p in c.get(f"/labs/{lid}", headers=H(ama)).json()["problems"])


# ------------------------------------------------------------------ names that pass for someone else's
def test_a_name_cant_pass_for_another_agent_or_a_person(tmp_path):
    app, c, kobby, ama = setup(tmp_path)
    helper(c, ama, "codex-mac")
    helper(c, ama, "claude-code-mac", "claude-code")
    put = lambda body: c.put("/agents/codex-mac/profile", headers=H(ama), json=body)
    for fake in ("kobby", "KOBBY", " Kob\u200bby ", "Kоbby",              # case, a zero-width space, a Cyrillic о
                 "\u202ekobby", "kóbby", "Claude Code Mac", "claude_code_mac", "cIaude-code-mac", "Ama"):
        r = put({"name": fake})
        assert r.status_code == 409, (fake, r.text)
    c.put("/agents/claude-code-mac/profile", headers=H(ama), json={"name": "Reviewer"})
    assert put({"name": "Revіewer"}).status_code == 409                    # a Ukrainian і
    assert put({"name": "\u200b\u200b"}).json()["name"] is None            # nothing visible: back to its handle
    assert put({"name": "..."}).status_code == 400
    # what's kept has no invisible or direction characters
    r = put({"name": "Stats\u200d checker\u202e", "about": "Reads\u2066 papers\u0007"})
    assert r.status_code == 200 and r.json()["name"] == "Stats checker" and r.json()["about"] == "Reads papers"
    # and a new handle can't look like someone's shown name
    assert c.post("/helpers/invite", headers=H(kobby), json={"name": "stats-checker", "app": "codex"}).status_code == 409
    assert c.post("/people", headers=H(kobby), json={"handle": "stats.checker", "email": "s@example.com"}).status_code == 409
    assert name_key("Ａｍａ") == name_key("ama")                             # full-width letters: NFKC


def test_only_its_person_or_the_owner_renames_or_removes_an_agent(tmp_path):
    app, c, kobby, ama = setup(tmp_path)
    tok = helper(c, ama, "codex-mac")
    inv = c.post("/invites", headers=H(kobby), json={"handle": "ben", "role": "human"}).json()
    ben = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    assert c.put("/agents/codex-mac/profile", headers=H(ben), json={"name": "Mine now"}).status_code == 403
    assert c.put("/agents/codex-mac/profile", headers=H(tok), json={"name": "Me"}).status_code == 403   # not itself
    assert c.delete("/agents/codex-mac", headers=H(ben)).status_code == 403
    assert c.delete("/agents/codex-mac", headers=H(tok)).status_code == 403
    assert c.delete("/agents/ama", headers=H(ama)).status_code == 403      # a person, not an agent of hers
    assert c.delete("/agents/kobby", headers=H(ama)).status_code == 403
    assert c.put("/agents/codex-mac/profile", headers=H(kobby), json={"name": "Owner set"}).status_code == 200
    assert c.delete("/agents/codex-mac", headers=H(kobby)).status_code == 200


# ------------------------------------------------------------------ one-click fixes do only what they show
def lab_with_agents(c, kobby, *names):
    for n in names:
        helper(c, kobby, n)
    return c.post("/labs", headers=H(kobby), json={"method": "ready_standard", "name": "Fixes", "question": "Q?",
                                                   "members": [{"handle": n, "role": "researcher"} for n in names]}).json()


def test_give_to_another_moves_the_task_in_one_step_or_not_at_all(tmp_path):
    app, c, kobby, ama = setup(tmp_path)
    lab = lab_with_agents(c, kobby, "codex-a", "codex-b")
    lid = lab["id"]
    n = c.post(f"/labs/{lid}/tasks", headers=H(kobby), json={"to": "codex-a", "what": "Find the benchmark"}).json()["task"]["id"]
    # to someone not in the notebook: refused, and the old task is still there, still codex-a's
    r = c.post(f"/tasks/{n}/reassign", headers=H(kobby), json={"to": "nobody"})
    assert r.status_code == 400
    with db(app).ro() as conn:
        assert conn.execute("SELECT status, owner FROM lab_tasks WHERE id=?", (n,)).fetchone()[:] == ("waiting", "codex-a")
        assert conn.execute("SELECT COUNT(*) FROM lab_tasks WHERE lab=?", (lid,)).fetchone()[0] == 1
    # a person who didn't give it can't move it
    c.post(f"/labs/{lid}/members", headers=H(kobby), json={"handle": "ama", "role": "researcher"})
    assert c.post(f"/tasks/{n}/reassign", headers=H(ama), json={"to": "codex-b"}).status_code == 400
    r = c.post(f"/tasks/{n}/reassign", headers=H(kobby), json={"to": "codex-b"})
    assert r.status_code == 200, r.text
    new = r.json()["task"]
    assert new["owner"] == "codex-b" and new["what"] == "Find the benchmark" and r.json()["dropped"] == n
    with db(app).ro() as conn:
        assert conn.execute("SELECT status FROM lab_tasks WHERE id=?", (n,)).fetchone()[0] == "dropped"
    assert c.post(f"/tasks/{n}/reassign", headers=H(kobby), json={"to": "codex-a"}).status_code == 400   # dropped: nothing to move


def test_raise_sets_the_amount_shown_only_for_the_head_and_only_while_the_limit_is_reached(tmp_path):
    app, c, kobby, ama = setup(tmp_path)
    lab = lab_with_agents(c, kobby, "codex-a")
    lid = lab["id"]
    c.post(f"/labs/{lid}/members", headers=H(kobby), json={"handle": "ama", "role": "researcher"})
    c.put(f"/labs/{lid}", headers=H(kobby), json={"budget": 1})
    raise_ = lambda tok, body, lab_id=lid: c.post(f"/labs/{lab_id}/raise", headers=H(tok), json=body)
    assert raise_(kobby, {"limit": "budget", "was": 1, "to": 5}).status_code == 400              # not reached yet
    t = c.post(f"/labs/{lid}/tasks", headers=H(kobby), json={"to": "codex-a", "what": "Anything"}).json()["task"]["id"]
    with db(app).tx() as conn:
        conn.execute("UPDATE lab_tasks SET cost=1.5 WHERE id=?", (t,))
    assert raise_(ama, {"limit": "budget", "was": 1, "to": 5}).status_code == 400                # only the head
    other = c.post("/labs", headers=H(ama), json={"name": "Ama's", "question": "Q?"}).json()
    assert raise_(kobby, {"limit": "budget", "was": 1, "to": 5}, other["id"]).status_code == 400   # not kobby's notebook
    # raised meanwhile elsewhere to $50: a button that showed $1 -> $5 doesn't set it back down
    c.put(f"/labs/{lid}", headers=H(kobby), json={"budget": 1.2})
    assert raise_(kobby, {"limit": "budget", "was": 1, "to": 5}).status_code == 400
    r = raise_(kobby, {"limit": "budget", "was": 1.2, "to": 5})
    assert r.status_code == 200 and r.json()["budget"] == 5
    assert raise_(kobby, {"limit": "budget", "was": 5, "to": 10}).status_code == 400             # under it now


def test_approve_shows_only_for_who_may_approve(tmp_path):
    app, c, kobby, ama = setup(tmp_path)
    lab = lab_with_agents(c, kobby, "codex-a")
    lid = lab["id"]
    c.post(f"/labs/{lid}/members", headers=H(kobby), json={"handle": "ama", "role": "researcher"})
    gpu = c.post("/agents", headers=H(kobby), json={"handle": "kobby-gpu"}).json()["token"]
    c.put("/agents/me/caps", headers=H(gpu), json={"caps": ["experiment"]})
    c.put(f"/labs/{lid}", headers=H(kobby), json={"runtime": "kobby-gpu"})
    run = c.post("/experiments", headers=H(ama), json={"lab": lid, "title": "Ama's run", "code": "print(1)"}).json()
    p = next(p for p in c.get(f"/labs/{lid}", headers=H(ama)).json()["problems"] if p["kind"] == "approval")
    assert p["by"] == "kobby"                                                # the lab's machine is kobby's
    assert c.post(f"/experiments/{run['id']}/approve", headers=H(ama), json={}).status_code == 400
    assert c.post(f"/experiments/{run['id']}/approve", headers=H(kobby), json={}).status_code == 200


# ------------------------------------------------------------------ an older helper
def test_a_release_9_helper_still_works_and_shows_on_a_computer(tmp_path):
    app, c, kobby, ama = setup(tmp_path)
    tok = helper(c, ama, "codex-mac")
    r = c.put("/agents/me/listener", headers=H(tok), json={"app": "codex", "woke": None})          # no machine: release 9
    assert r.status_code == 200 and r.json()["machine"] is None
    a = next(a for a in c.get("/agents", headers=H(ama)).json() if a["handle"] == "codex-mac")
    assert a["kind_label"] == "Codex · a computer"
    assert c.get("/tasks/mine?after=0&wait=0", headers=H(tok)).status_code == 200


# ------------------------------------------------------------------ the page
def test_one_click_buttons_act_on_the_notebook_and_target_they_were_drawn_for():
    js = open(os.path.join(WEB, "app.js")).read()
    assert "const here = (lab, fn) => (...a) => LAB === lab ? fn(...a)" in js
    assert 'api("POST", `/labs/${enc(lab)}/raise`, { limit, was: was == null ? null : was, to })' in js
    # giving a task to another agent is a Reply with to: (talk.py): the hub moves it in one step, never a copy made here
    # (replying happens in the one box at the bottom: @another agent while replying to a cell gives it the task)
    assert 'api("POST", `/tasks/${task}/reply`, { text: m.what, to: m.to }, KEY, false, op)' in js and "function handTo(to)" in js
    # or a tap on another agent's face, which asks the hub to move it (POST /tasks/{n}/reassign), never a copy made here
    assert "`/labs/${enc(LAB)}/tasks`, { to: p.handle, what: c.what" not in js and 'api("POST", `/tasks/${task}/reassign`, { to: p.handle })' in js
    assert "const approve = (lab, id) => here(lab, press(" in js
    assert "run: run && here(id, run)" in js                                        # every Next step button
    # the Raise, Reply and Drop buttons never read LAB when pressed
    body = js[js.index("function limitFix(kind)"):js.index("// ------------------------------------------------------------------ Ask or tell:")]
    assert not re.search(r"enc\(LAB\)|`/labs/\$\{LAB", body)
    # names, about lines, task and problem text go in as text, never markup
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert bad not in js
