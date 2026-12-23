"""A person's own Claude on their notebooks (person_mcp.py): a key shown once and kept only as a hash, read or act, revoked
at will; it reads what waits on whom and acts through the web buttons' own routes, as that person and nobody else, and
each act is in the notebook's history as theirs, via Claude. The key opens /mcp/person and nothing else."""
import hashlib

import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "pm-admin"
H = lambda t: {"Authorization": f"Bearer {t}"}


@pytest.fixture
def hub(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False, needs_threads=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    lead = c.post("/agents", headers=H(kob), json={"handle": "lead-bot"}).json()["token"]
    check = c.post("/agents", headers=H(kob), json={"handle": "check-bot"}).json()["token"]
    box = c.post("/agents", headers=H(kob), json={"handle": "kobby-box"}).json()["token"]      # kobby's computer: runs go there
    c.put("/agents/me/caps", headers=H(box), json={"caps": ["experiment"]})
    c.post("/runner/hello", headers=H(box), json={"os": "Linux", "cpus": 4, "gpus": ["NVIDIA A100"], "release": 9})
    people = {}
    for p in ("ann", "bea"):
        inv = c.post("/invites", headers=H(kob), json={"handle": p, "role": "human"}).json()
        people[p] = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    x = c.post("/labs", headers=H(kob), json={"name": "Weights", "question": "Which layer?",
                                             "members": [{"handle": "lead-bot", "role": "lead"}, {"handle": "check-bot", "role": "skeptic"}]}).json()
    c.put(f"/labs/{x['id']}", headers=H(kob), json={"runtime": "kobby-box"})
    assert c.post(f"/labs/{x['id']}/members", headers=H(kob), json={"handle": "ann", "role": "member"}).status_code == 200
    # a GPU run waiting for kobby's Approve, and a task stuck on the hub's own error: lab_875cf53698 on Dec 17
    t1 = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "lead-bot", "what": "Re-run the coding test on a GPU"}).json()["task"]["id"]
    c.post(f"/tasks/{t1}/start", headers=H(lead))
    run = c.post("/experiments", headers=H(lead), json={"lab": x["id"], "title": "GPU rerun", "minutes": 5, "code": "print(1)",
                                                         "why": "It needs the GPU for the larger model.", "task": t1}).json()
    assert run["status"] == "proposed" and run["runner"] == "kobby-box"
    t2 = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "check-bot", "what": "Check the numbers"}).json()["task"]["id"]
    c.post(f"/tasks/{t2}/start", headers=H(check))
    c.post(f"/tasks/{t2}/finish", headers=H(check), json={"stuck": True, "result": "BouncingMoon hit an error running this. Try again; "
                                                                                    "if it happens again, give it to another agent."})
    return c, app, {"kobby": kob, "lead": lead, **people}, x, run["id"], t1, t2


def key(c, tok, scope="act"):
    r = c.post("/me/claude-keys", headers=H(tok), json={"scope": scope})
    assert r.status_code == 200, r.text
    return r.json()


def rpc(c, k, method, params=None):
    return c.post("/mcp/person", headers=H(k), json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})


def call(c, k, name, args=None):
    r = rpc(c, k, "tools/call", {"name": name, "arguments": args or {}})
    assert r.status_code == 200, r.text
    res = r.json()["result"]
    return res, res["content"][0]["text"]


def yes(c, k, name, args=None):
    """An act that reads back first: the sentence, then the call again with confirm=true. Returns the act's (res, text);
    a refusal at the read-back comes back as it is."""
    res, text = call(c, k, name, args)
    if res["isError"]:
        return res, text
    assert text.startswith("Read this to the person and wait for a yes: ") and res["structuredContent"]["needs_confirm"], text
    return call(c, k, name, {**(args or {}), "confirm": True})


def events(c, kob, x):
    return c.get(f"/labs/{x['id']}/events", headers=H(kob)).json()["events"]


def status_of(app, eid):
    with app.state.store.ro() as cx:
        return cx.execute("SELECT status FROM experiments WHERE id=?", (eid,)).fetchone()["status"]


def test_a_key_is_shown_once_kept_only_as_its_hash_and_revoked_for_good(hub):
    c, app, t, x, eid, t1, t2 = hub
    made = key(c, t["kobby"], "read")
    assert made["key"].startswith("rly_pk_") and made["scope"] == "read" and made["url"].endswith("/mcp/person")
    listed = c.get("/me/claude-keys", headers=H(t["kobby"])).json()["keys"]
    assert [k["id"] for k in listed] == [made["id"]] and all("key" not in k and "token_hash" not in k for k in listed)
    with app.state.store.ro() as cx:
        row = dict(cx.execute("SELECT * FROM person_keys WHERE id=?", (made["id"],)).fetchone())
    assert row["token_hash"] == hashlib.sha256(made["key"].encode()).hexdigest()
    assert made["key"] not in repr(row)                                        # the key itself is kept nowhere
    assert rpc(c, made["key"], "tools/list").status_code == 200
    assert c.delete(f"/me/claude-keys/{made['id']}", headers=H(t["ann"])).status_code == 404    # not hers to revoke
    assert c.delete(f"/me/claude-keys/{made['id']}", headers=H(t["kobby"])).status_code == 200
    r = rpc(c, made["key"], "tools/list")
    assert r.status_code == 401 and "doesn't work any more" in r.json()["detail"]
    assert c.get("/me/claude-keys", headers=H(t["kobby"])).json()["keys"] == []
    # only a person makes one: not an agent, not the admin token
    assert c.post("/me/claude-keys", headers=H(t["lead"]), json={"scope": "read"}).status_code == 403
    assert c.post("/me/claude-keys", headers=H(ADMIN), json={"scope": "read"}).status_code == 403
    assert c.post("/me/claude-keys", headers=H(t["kobby"]), json={"scope": "admin"}).status_code == 422


def test_the_key_opens_only_its_own_endpoint(hub):
    c, app, t, x, eid, t1, t2 = hub
    k = key(c, t["kobby"])["key"]
    for method, path in (("GET", "/labs"), ("GET", f"/labs/{x['id']}"), ("POST", f"/experiments/{eid}/approve"),
                         ("GET", "/me/claude-keys"), ("POST", "/me/claude-keys"), ("GET", "/backup/status"), ("GET", "/tasks/mine")):
        assert c.request(method, path, headers=H(k), json={}).status_code == 401, path
    assert c.post("/mcp", headers=H(k), json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 401
    # and the endpoint takes nothing but a person's key: not an agent's key, a session's or the admin token
    for other in (t["lead"], t["kobby"], ADMIN, "rly_pk_made-up"):
        assert rpc(c, other, "tools/list").status_code == 401
    assert status_of(app, eid) == "proposed"


def test_tools_differ_by_scope_and_a_read_key_cant_act(hub):
    c, app, t, x, eid, t1, t2 = hub
    read, act = key(c, t["kobby"], "read")["key"], key(c, t["kobby"], "act")["key"]
    init = rpc(c, read, "initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "claude-code"}}).json()["result"]
    assert init["protocolVersion"] == "2025-06-18" and "needs_me" in init["instructions"]
    names = lambda k: {tl["name"]: tl for tl in rpc(c, k, "tools/list").json()["result"]["tools"]}
    r, a = names(read), names(act)
    assert set(r) == {"needs_me", "my_notebooks", "notebook_status", "task", "run", "agents", "whats_happening", "notebooks",
                      "results", "ideas", "cell", "search_notebook", "files", "read_file"}
    assert set(a) - set(r) == {"approve_run", "decline_run", "retry_task", "give_task_to", "drop_task", "go_ahead", "answer",
                               "sign_off", "pause_notebook", "resume_notebook", "ask_notebook", "note_task", "create_notebook",
                               "stop_run", "edit_question", "set_run_rules", "add_agent", "remove_agent", "set_autopilot"}
    assert all(tl["annotations"]["readOnlyHint"] for tl in r.values())
    assert all(a[n]["annotations"]["destructiveHint"] and not a[n]["annotations"]["readOnlyHint"] for n in set(a) - set(r))
    res, text = call(c, read, "approve_run", {"run": eid})
    assert res["isError"] and "can only read" in text
    res, text = call(c, read, "drop_task", {"task": t2})
    assert res["isError"]
    assert status_of(app, eid) == "proposed"
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT status FROM lab_tasks WHERE id=?", (t2,)).fetchone()["status"] == "stuck"


def test_the_reads_say_what_the_notebook_waits_on_and_why_work_is_stuck(hub):
    c, app, t, x, eid, t1, t2 = hub
    k = key(c, t["kobby"], "read")["key"]
    _, needs = call(c, k, "needs_me")
    assert "“GPU rerun” waits for your OK" in needs and f"(run {eid})" in needs and "check-bot is stuck on “Check the numbers”" in needs
    res, mine = call(c, k, "my_notebooks")
    assert f"Weights ({x['id']})" in mine and "waiting on you (2)" in mine
    assert res["structuredContent"]["notebooks"][0]["id"] == x["id"]
    res, text = call(c, k, "notebook_status", {"lab": "Weights"})             # by name, as a person says it
    assert "Waiting on you:" in text and f"“GPU rerun” waits for your OK [run {eid}] → approve_run or decline_run" in text
    assert (f"lead-bot, task {t1} “Re-run the coding test on a GPU”: working (it reads BouncingMoon only when you ask it); "
            f"its run “GPU rerun” ({eid}) waits for your OK") in text
    assert f"Task {t2} by check-bot “Check the numbers”: Failed: BouncingMoon hit an error running this." in text
    assert "What to do: Try again. If it fails again, give it to another agent." in text
    assert res["structuredContent"]["waiting_on"][0]["owner"] == "lead-bot"
    _, task = call(c, k, "task", {"task": t2})
    assert "check-bot · stuck" in task and "Why it stopped: Failed: BouncingMoon hit an error running this." in task
    _, run = call(c, k, "run", {"run": eid})
    assert "GPU rerun" in run and "waits for your OK" in run and "It needs the GPU" in run
    res, ags = call(c, k, "agents")
    assert "lead-bot" in ags and "works only when you open its chat" in ags
    assert {a["handle"] for a in res["structuredContent"]["agents"]} >= {"lead-bot", "check-bot"}


def test_a_person_cant_see_or_act_on_a_notebook_they_arent_in(hub):
    c, app, t, x, eid, t1, t2 = hub
    k = key(c, t["bea"])["key"]
    _, mine = call(c, k, "my_notebooks")
    assert "not in any notebook" in mine and "Weights" not in mine
    assert call(c, k, "needs_me")[1] == "Nothing waits on you right now."
    for name, args in (("notebook_status", {"lab": x["id"]}), ("notebook_status", {"lab": "Weights"}), ("task", {"task": t2}),
                       ("run", {"run": eid}), ("approve_run", {"run": eid}), ("decline_run", {"run": eid}),
                       ("drop_task", {"task": t2}), ("retry_task", {"task": t2}), ("pause_notebook", {"lab": x["id"]}),
                       ("answer", {"task": t2, "answer": "Yes"}), ("give_task_to", {"task": t2, "to": "lead-bot"})):
        res, text = call(c, k, name, args)
        assert res["isError"], (name, text)
        assert "Check the numbers" not in text and "GPU rerun" not in text and "Which layer" not in text, (name, text)
    assert status_of(app, eid) == "proposed" and not any("bea" in (e["by"] or "") for e in events(c, t["kobby"], x))


def test_approve_run_is_only_for_the_runs_approver_and_is_recorded_via_claude(hub):
    c, app, t, x, eid, t1, t2 = hub
    ann = key(c, t["ann"])["key"]                       # a member, not who approves a run on kobby's computer
    res, text = yes(c, ann, "approve_run", {"run": eid})
    assert res["isError"] and status_of(app, eid) == "proposed"
    k = key(c, t["kobby"])["key"]
    res, text = yes(c, k, "approve_run", {"run": eid})
    assert not res["isError"], text
    assert status_of(app, eid) == "approved"
    line = [e for e in events(c, t["kobby"], x) if e["kind"] == "run" and e["ref"] == eid][-1]
    assert line["by"] == "kobby" and line["text"].startswith("kobby approved “GPU rerun”") and line["text"].endswith("(via Claude)")


def test_each_act_calls_the_web_buttons_route_and_is_recorded_as_the_person_via_claude(hub):
    c, app, t, x, eid, t1, t2 = hub
    k = key(c, t["kobby"])["key"]

    def since(n):
        return [e for e in events(c, t["kobby"], x)[n:] if e["by"] == "kobby"]

    n = len(events(c, t["kobby"], x))
    res, text = yes(c, k, "retry_task", {"task": t2, "note": "Use the cached numbers."})
    assert not res["isError"], text
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT status FROM lab_tasks WHERE id=?", (t2,)).fetchone()["status"] in ("waiting", "working")
    assert since(n) and all(e["text"].endswith("(via Claude)") for e in since(n))
    res, text = yes(c, k, "retry_task", {"task": t2})                    # not stuck any more: nothing to try again
    assert res["isError"] and "isn't stuck" in text

    n = len(events(c, t["kobby"], x))
    res, text = yes(c, k, "decline_run", {"run": eid})
    assert not res["isError"] and status_of(app, eid) == "declined"
    assert any(e["text"] == "kobby declined “GPU rerun”. (via Claude)" for e in since(n))

    for name, on in (("pause_notebook", True), ("resume_notebook", False)):
        n = len(events(c, t["kobby"], x))
        res, text = yes(c, k, name, {"lab": x["id"]})
        assert not res["isError"], text
        assert c.get(f"/labs/{x['id']}", headers=H(t["kobby"])).json()["paused"] is on
        assert since(n) and since(n)[-1]["text"].endswith("(via Claude)")

    n = len(events(c, t["kobby"], x))
    res, text = yes(c, k, "give_task_to", {"task": t2, "to": "lead-bot"})
    assert not res["isError"], text
    assert any("given to lead-bot" in e["text"] and e["text"].endswith("(via Claude)") for e in since(n))

    n = len(events(c, t["kobby"], x))
    res, text = yes(c, k, "drop_task", {"task": t1})
    assert not res["isError"], text
    assert any(e["text"].startswith(f"Task {t1} taken back") and e["text"].endswith("(via Claude)") for e in since(n))
    # what the person does in the app itself carries no such mark
    t3 = c.post(f"/labs/{x['id']}/tasks", headers=H(t["kobby"]), json={"to": "check-bot", "what": "Look again"}).json()["task"]["id"]
    assert not events(c, t["kobby"], x)[-1]["text"].endswith("(via Claude)")
    # another person's act in the same notebook keeps its own words: the mark is only on the acting person's lines
    assert c.post(f"/tasks/{t3}/drop", headers=H(t["kobby"])).status_code == 200
    assert not events(c, t["kobby"], x)[-1]["text"].endswith("(via Claude)")


def test_answer_sign_off_and_go_ahead_press_the_same_buttons(hub):
    c, app, t, x, eid, t1, t2 = hub
    k = key(c, t["kobby"])["key"]
    # an agent's question with options: the answer goes back as kobby's, to that question
    got = c.post("/mcp", headers=H(t["lead"]), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "ask_person", "arguments": {"task": t1, "question": "Which model size?", "options": ["Small", "Large"]}}}).json()
    assert not got["result"]["isError"], got
    _, text = call(c, k, "task", {"task": t1})
    assert "Which model size?" in text
    res, text = call(c, k, "answer", {"task": t1, "answer": "large"})
    assert not res["isError"], text
    with app.state.store.ro() as cx:
        q = cx.execute("SELECT * FROM task_notes WHERE task=? AND kind='ask'", (t1,)).fetchone()
        assert q["closed"] is not None
    assert any(e["by"] == "kobby" and "Large" in e["text"] and e["text"].endswith("(via Claude)") for e in events(c, t["kobby"], x))
    # nothing waits for a sign-off yet: said plainly
    res, text = yes(c, k, "sign_off", {"lab": x["id"]})
    assert res["isError"] and "Nothing in Weights waits for your sign-off." == text
    # the lead finishes the plan step: a sign-off for the head; signing it off moves the notebook on
    with app.state.store.tx() as cx:
        app.state.tasks.give(cx, "relay", x["id"], "kobby", "Sign off Plan. lead-bot's summary: test the layer.", kind="signoff")
    res, text = yes(c, k, "sign_off", {"lab": x["id"]})
    assert not res["isError"], text
    assert c.get(f"/labs/{x['id']}", headers=H(t["kobby"])).json()["step"] == 1
    assert any(e["kind"] == "step" and e["text"].endswith("(via Claude)") for e in events(c, t["kobby"], x))
    # go_ahead on a task that isn't held answers as the Go button does
    res, text = yes(c, k, "go_ahead", {"task": t1})
    assert "isn't waiting for an OK" in text or res["isError"]
    # only the head says what goes ahead
    ann = key(c, t["ann"])["key"]
    res, text = yes(c, ann, "pause_notebook", {"lab": x["id"]})
    assert res["isError"] and "head" in text


def test_a_person_deleted_takes_their_keys_with_them(hub):
    c, app, t, x, eid, t1, t2 = hub
    k = key(c, t["bea"])["key"]
    assert c.post("/me/delete", headers=H(t["bea"]), json={"confirm": "bea"}).status_code == 200
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT COUNT(*) FROM person_keys WHERE handle='bea'").fetchone()[0] == 0
    assert rpc(c, k, "tools/list").status_code == 401


def test_a_batch_counts_every_call_toward_the_limit(hub):
    from relay import person_mcp
    c, app, t, x, eid, t1, t2 = hub
    k = key(c, t["kobby"], "read")["key"]
    msg = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    over = c.post("/mcp/person", json=[msg] * (person_mcp.MAX_BATCH + 1), headers=H(k))
    assert over.status_code == 400
    spent = 1                                    # the refused request still counted once
    while spent + person_mcp.MAX_BATCH <= person_mcp.CALLS_PER_MINUTE:
        r = c.post("/mcp/person", json=[msg] * person_mcp.MAX_BATCH, headers=H(k))
        assert r.status_code == 200
        spent += person_mcp.MAX_BATCH
    r = c.post("/mcp/person", json=[msg] * person_mcp.MAX_BATCH, headers=H(k))
    assert r.status_code == 429


def test_ask_notebook_starts_work_for_the_lead_as_the_chat_box_does(hub):
    c, app, t, x, eid, t1, t2 = hub
    read, act = key(c, t["kobby"], "read")["key"], key(c, t["kobby"])["key"]
    res, text = call(c, read, "ask_notebook", {"lab": x["id"], "what": "Find prior papers on model stitching."})
    assert res["isError"] and "can only read" in text
    res, text = call(c, act, "ask_notebook", {"lab": x["id"], "what": "Find prior papers on model stitching."})
    assert not res["isError"] and text.startswith("Asked lead-bot: task "), text
    n = int(text.rsplit(" ", 1)[1].rstrip("."))
    task = c.get(f"/tasks/{n}", headers=H(t["kobby"])).json()
    assert task["owner"] == "lead-bot" and "model stitching" in task["what"] and task["giver"] == "kobby"
    res, text = call(c, act, "ask_notebook", {"lab": x["id"], "what": "Check the numbers again.", "to": "check-bot"})
    assert not res["isError"] and text.startswith("Asked check-bot"), text
    res, text = call(c, act, "ask_notebook", {"lab": x["id"], "what": "Can you look at the plot?", "to": "ann"})
    assert not res["isError"] and text == "Left a note for ann.", text
    assert not any(r["owner"] == "ann" for r in c.get("/tasks/mine", headers=H(t["ann"])).json().get("tasks", []))
    # bea isn't in the notebook: her Claude can't ask it anything
    res, text = call(c, key(c, t["bea"])["key"], "ask_notebook", {"lab": x["id"], "what": "hello"})
    assert res["isError"]


def agent_call(c, tok, name, args):
    """A connected agent's own tool call (/mcp): what it reads at the end of the result."""
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    assert r.status_code == 200, r.text
    return r.json()["result"]["content"][0]["text"]


def test_note_task_reaches_the_working_agent_mid_task_as_a_reply_on_its_cell_does(hub):
    c, app, t, x, eid, t1, t2 = hub
    k = key(c, t["kobby"])["key"]
    with app.state.store.ro() as cx:
        tasks_before = cx.execute("SELECT COUNT(*) FROM lab_tasks").fetchone()[0]
    n = len(events(c, t["kobby"], x))
    res, text = call(c, k, "note_task", {"task": t1, "text": "Change of plan: use 5 seeds, not 3."})
    assert not res["isError"], text
    assert text.startswith("Sent to lead-bot.") and res["structuredContent"]["did"] == "note"
    with app.state.store.ro() as cx:                     # a note on the task under way, not new work
        assert cx.execute("SELECT COUNT(*) FROM lab_tasks").fetchone()[0] == tasks_before
        assert cx.execute("SELECT status FROM lab_tasks WHERE id=?", (t1,)).fetchone()["status"] == "working"
    # lead-bot (a connected agent) gets it at the end of its next tool result, once
    got = agent_call(c, t["lead"], "search_lab", {"lab": x["id"], "query": "seeds"})
    assert f"Note from kobby on task {t1}: Change of plan: use 5 seeds, not 3." in got, got
    assert "Note from kobby" not in agent_call(c, t["lead"], "search_lab", {"lab": x["id"], "query": "seeds"})
    mine = [e for e in events(c, t["kobby"], x)[n:] if e["by"] == "kobby"]
    assert mine and all(e["text"].endswith("(via Claude)") for e in mine)
    # on a stuck task, as the cell's reply does: it tries again, with the note
    res, text = call(c, k, "note_task", {"task": t2, "text": "Use the cached numbers."})
    assert not res["isError"], text
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT status FROM lab_tasks WHERE id=?", (t2,)).fetchone()["status"] in ("waiting", "working")
    with app.state.store.tx() as cx:                     # a sign-off is given with sign_off, not as a note
        s = app.state.tasks.give(cx, "relay", x["id"], "kobby", "Sign off Plan.", kind="signoff")["task"]["id"]
    res, text = call(c, k, "note_task", {"task": s, "text": "Looks fine."})
    assert res["isError"] and "sign_off" in text, text
    res, text = call(c, k, "note_task", {"task": t1, "text": "   "})
    assert res["isError"] and "what to tell" in text
    res, text = call(c, k, "note_task", {"task": t1, "text": "x" * 2001})
    assert res["isError"] and "2000 characters" in text


def test_note_task_is_only_for_who_may_reply_on_the_task(hub):
    c, app, t, x, eid, t1, t2 = hub
    with app.state.store.ro() as cx:
        before = cx.execute("SELECT COUNT(*) FROM task_notes WHERE task=?", (t1,)).fetchone()[0]
    # bea isn't in the notebook; ann is, but she neither heads it, gave the task, nor runs lead-bot
    res, text = call(c, key(c, t["bea"])["key"], "note_task", {"task": t1, "text": "Stop and use 10 seeds."})
    assert res["isError"] and "that you're in" in text, text
    res, text = call(c, key(c, t["ann"])["key"], "note_task", {"task": t1, "text": "Stop and use 10 seeds."})
    assert res["isError"] and "Only the lab's head, whoever gave the task, or the agent's person" in text, text
    res, text = call(c, key(c, t["kobby"], "read")["key"], "note_task", {"task": t1, "text": "Use 10 seeds."})
    assert res["isError"] and "can only read" in text
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT COUNT(*) FROM task_notes WHERE task=?", (t1,)).fetchone()[0] == before
    assert "Note from" not in agent_call(c, t["lead"], "search_lab", {"lab": x["id"], "query": "seeds"})


def test_approve_run_can_lower_a_runs_time_limit_never_raise_it(hub):
    """approve_run's minutes is the app's Run with N min: a lower time limit than the run asked for, kept with what it
    asked; more than it asked is refused and changes nothing."""
    c, app, t, x, eid, t1, t2 = hub
    k = key(c, t["kobby"])["key"]
    res, text = yes(c, k, "approve_run", {"run": eid, "minutes": 9})
    assert res["isError"] and "can only lower a run's time limit" in text and status_of(app, eid) == "proposed", text
    res, text = yes(c, k, "approve_run", {"run": eid, "minutes": 3})
    assert not res["isError"] and "with a 3-minute limit" in text, text
    with app.state.store.ro() as cx:
        r = cx.execute("SELECT status, minutes, asked_minutes FROM experiments WHERE id=?", (eid,)).fetchone()
    assert (r["status"], r["minutes"], r["asked_minutes"]) == ("approved", 3, 5)
    assert any(e["text"].startswith("kobby set “GPU rerun” to stop at 3 minutes (it asked for 5).") for e in events(c, t["kobby"], x))


# ------------------------------------------------------------------ words that would press a button read back first
READ = "Read this to the person and wait for a yes: "


def test_a_note_an_answer_or_an_ask_that_would_approve_reads_back_first_and_plain_notes_go_at_once(hub):
    """"Go ahead" on a task whose run waits for this person's OK is that OK in the app (talk.py): through Claude it reads
    back first, like approve_run. A plain note still goes in one step."""
    c, app, t, x, eid, t1, t2 = hub
    k = key(c, t["kobby"])["key"]
    for name, args in (("note_task", {"task": t1, "text": "go ahead"}), ("ask_notebook", {"lab": x["id"], "what": "approve it"}),
                       ("answer", {"task": t1, "answer": "yes"})):
        res, text = call(c, k, name, args)
        assert not res["isError"] and text.startswith(READ) and res["structuredContent"]["needs_confirm"], (name, text)
        assert "approve the run “GPU rerun” from lead-bot, up to 5 minutes on kobby-box" in text, (name, text)
        assert status_of(app, eid) == "proposed", name
    res, text = call(c, k, "note_task", {"task": t1, "text": "Try layer 6 as well, please."})
    assert not res["isError"] and not text.startswith(READ) and status_of(app, eid) == "proposed", text
    res, text = call(c, k, "note_task", {"task": t1, "text": "go ahead", "confirm": True})
    assert not res["isError"] and not text.startswith(READ), text
    assert status_of(app, eid) != "proposed"
    # nothing waits now: the same words are a plain note
    res, text = call(c, k, "note_task", {"task": t1, "text": "go ahead"})
    assert not res["isError"] and not text.startswith(READ), text


def test_an_answer_whose_button_approves_a_run_reads_back_first(hub):
    c, app, t, x, eid, t1, t2 = hub
    k = key(c, t["kobby"])["key"]
    agent_call(c, t["lead"], "show", {"task": t1, "blocks": [{"type": "choices", "prompt": "Start it on your box?", "options": [
        {"label": "Start on the box", "action": {"kind": "approve_run", "ref": eid}}, "Not yet"]}]})
    res, text = call(c, k, "answer", {"task": t1, "answer": "Start on the box"})
    assert text.startswith(READ) and f"Answering “Start on the box” on task {t1} approves the run “GPU rerun” from lead-bot" in text, text
    assert status_of(app, eid) == "proposed"
    res, text = call(c, k, "answer", {"task": t1, "answer": "Start on the box", "confirm": True})
    assert not res["isError"] and not text.startswith(READ), text
    assert status_of(app, eid) == "approved"


def test_a_read_back_and_its_yes_in_one_batch_do_nothing(hub):
    c, app, t, x, eid, t1, t2 = hub
    k = key(c, t["kobby"])["key"]
    msgs = [{"jsonrpc": "2.0", "id": i, "method": "tools/call",
             "params": {"name": "decline_run", "arguments": {"run": eid, **({"confirm": True} if i else {})}}} for i in (0, 1)]
    r = c.post("/mcp/person", headers=H(k), json=msgs)
    assert r.status_code == 200 and all(m["result"]["content"][0]["text"].startswith(READ) for m in r.json()), r.text
    assert status_of(app, eid) == "proposed"
    res, text = call(c, k, "decline_run", {"run": eid, "confirm": True})      # a later request: the yes counts
    assert not res["isError"] and status_of(app, eid) == "declined", text


def test_a_yes_faster_than_the_sentence_can_be_said_does_nothing(hub, monkeypatch):
    import relay.person_mcp as PM
    c, app, t, x, eid, t1, t2 = hub
    k = key(c, t["kobby"])["key"]
    clock = [100.0]
    monkeypatch.setattr(PM, "YES_AFTER", 2.0)
    monkeypatch.setattr(PM, "_clock", lambda: clock[0])
    assert call(c, k, "decline_run", {"run": eid})[1].startswith(READ)
    clock[0] = 101.0
    assert call(c, k, "decline_run", {"run": eid, "confirm": True})[1].startswith(READ)
    clock[0] = 102.5                                       # 2.5 s after it was first read back: a person's yes
    res, text = call(c, k, "decline_run", {"run": eid, "confirm": True})
    assert not res["isError"] and not text.startswith(READ) and status_of(app, eid) == "declined", text


def test_a_yes_to_a_sentence_that_no_longer_holds_reads_the_new_one_back(hub):
    """remove_agent said "it has no open work"; the agent got a task since: the yes gets the new sentence, nothing done."""
    c, app, t, x, eid, t1, t2 = hub
    kob = t["kobby"]
    k = key(c, kob)["key"]
    c.post(f"/tasks/{t2}/drop", headers=H(kob))
    first = call(c, k, "remove_agent", {"lab": x["id"], "agent": "check-bot"})[1]
    assert first.startswith(READ), first
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "check-bot", "what": "Check the seeds again"}).json()["task"]["id"]
    res, text = call(c, k, "remove_agent", {"lab": x["id"], "agent": "check-bot", "confirm": True})
    assert text.startswith(READ) and text != first, text
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT status FROM lab_tasks WHERE id=?", (n,)).fetchone()["status"] != "dropped"
    assert "check-bot" in {m["handle"] for m in c.get(f"/labs/{x['id']}", headers=H(kob)).json()["members"]}
    res, text = call(c, k, "remove_agent", {"lab": x["id"], "agent": "check-bot", "confirm": True})   # yes to the new sentence
    assert not res["isError"] and not text.startswith(READ), text
    assert "check-bot" not in {m["handle"] for m in c.get(f"/labs/{x['id']}", headers=H(kob)).json()["members"]}


def test_give_task_to_names_a_member_and_a_task_is_a_number_not_true(hub):
    c, app, t, x, eid, t1, t2 = hub
    k = key(c, t["kobby"])["key"]
    res, text = call(c, k, "give_task_to", {"task": t2, "to": "bea"})
    assert res["isError"] and text == "bea isn't in Weights. Add them first, or give the task to one of its members.", text
    res, text = call(c, k, "give_task_to", {"task": True, "to": "lead-bot"})
    assert res["isError"] and text.startswith("task: the task's number"), text
    assert call(c, k, "give_task_to", {"task": t2, "to": "lead-bot"})[1].startswith(READ)


def test_no_odd_input_breaks_a_tool(hub):
    c, app, t, x, eid, t1, t2 = hub
    k = key(c, t["kobby"])["key"]
    ann = key(c, t["ann"])["key"]
    cases = [(k, "cell", {"lab": x["id"], "cell": "t999"}), (k, "cell", {"lab": x["id"], "cell": str(t1)}),
             (k, "cell", {"lab": x["id"], "cell": "nope"}), (k, "read_file", {"file": "zzz"}),
             (k, "whats_happening", {"lab": "nope"}), (k, "results", {"lab": x["id"], "count": "x"}),
             (k, "set_run_rules", {"lab": x["id"], "rules": "abc"}), (k, "create_notebook", {"question": "Why?", "agents": ["ann"]}),
             (k, "create_notebook", {"question": "Why is it?", "agents": [5]}),
             (k, "add_agent", {"lab": x["id"], "agent": "kobby-box", "role": "boss"}),
             (k, "remove_agent", {"lab": x["id"], "agent": "nobody"}), (k, "search_notebook", {"lab": x["id"], "query": "layer"}),
             (k, "files", {"lab": x["id"]}), (k, "ideas", {"lab": x["id"]}), (k, "run", {"run": eid}),
             (k, "stop_run", {"run": "ex_nope"}), (k, "give_task_to", {"task": True, "to": "x"}),
             (k, "note_task", {"task": t1, "text": None}), (k, "note_task", {"task": "one", "text": "go ahead"}),
             (k, "answer", {"task": 9999, "answer": "yes"}), (k, "answer", {"task": t2, "answer": ["yes"]}),
             (k, "ask_notebook", {"lab": "nope", "what": "go ahead"}), (k, "ask_notebook", {"lab": x["id"], "what": 5}),
             (ann, "note_task", {"task": t1, "text": "go ahead"}), (ann, "ask_notebook", {"lab": x["id"], "what": "approve it"}),
             (ann, "edit_question", {"lab": x["id"], "question": "New question?"}),
             (ann, "add_agent", {"lab": x["id"], "agent": "lead-bot"}), (ann, "remove_agent", {"lab": x["id"], "agent": "lead-bot"}),
             (k, "approve_run", {"run": eid, "minutes": 2, "confirm": "true"}), (k, "whats_happening", {}), (k, "notebooks", {}),
             (k, "sign_off", {"lab": [1]}), (k, "set_autopilot", {"lab": x["id"], "on": "yes"})]
    for tok, name, args in cases:
        r = rpc(c, tok, "tools/call", {"name": name, "arguments": args})
        assert r.status_code == 200 and "result" in r.json(), (name, args, r.text[:300])
    assert status_of(app, eid) == "proposed"               # ann's "go ahead" isn't the approver's OK: nothing pressed
