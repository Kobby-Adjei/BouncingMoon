"""A helper is woken only for a task its agent can start, and what the agent then reads agrees: /tasks/mine (what the
helper polls), my_tasks (text and list) and start_task follow one rule (tasks.not_now). A task held for the head's OK is
never handed to the helper. And the head's Approve on a finished task whose result asks them to OK the work it handed on
OKs that work: it doesn't send the finished task back and wake its agent for work it already did."""
import re

from relay.tests.test_helpers_in_labs import helper, hub  # noqa: F401  (hub is a fixture)
from relay.tests.test_hosted import H


def mcp(c, tok, name, args=None, model=None):
    h = {**H(tok), "Accept": "application/json, text/event-stream"}
    if model:
        h["X-Relay-Model"] = model
    r = c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                         "params": {"name": name, "arguments": args or {}}}).json()["result"]
    return r["content"][0]["text"], r.get("structuredContent") or {}, r["isError"]


def woken(c, tok):
    return [t["id"] for t in c.get("/tasks/mine", params={"after": 0, "wait": 0}, headers=H(tok)).json()["tasks"]]


def agree(c, tok, model="default"):
    """Every view says the same: what wakes the helper is what my_tasks lists to do, and start_task takes it; the rest
    my_tasks lists as not yet, and start_task refuses."""
    text, data, _ = mcp(c, tok, "my_tasks", model=model)
    listed = [t["id"] for t in data.get("tasks", [])]
    lines = [re.match(r"- Task (\d+) from [\w-]+(, not yet)?", l) for l in text.split("\n")]
    to_do = [int(m.group(1)) for m in lines if m and not m.group(2)]
    not_yet = [int(m.group(1)) for m in lines if m and m.group(2)]
    assert sorted(woken(c, tok)) == sorted(listed) == sorted(to_do), (woken(c, tok), listed, to_do, text)
    for n in not_yet:
        assert mcp(c, tok, "start_task", {"task": n}, model=model)[2], f"task {n} is not yet, but start_task took it"
    return listed, not_yet


def lab_of(c, kobby, members):
    return c.post("/labs", headers=H(kobby), json={"name": "Taps", "question": "Can models hear tap water?",
                                                   "members": members}).json()


def test_a_held_task_never_wakes_the_helper_and_my_tasks_agrees(hub):
    c, app, kobby = hub
    cc, cx = helper(c, kobby, "cc", "claude-code"), helper(c, kobby, "cx", "codex")
    lab = lab_of(c, kobby, [{"handle": "cc", "role": "lead"}, {"handle": "cx", "role": "researcher"}])
    _, data, err = mcp(c, cx, "give_task", {"lab": lab["id"], "to": "cc", "what": "Read the clips list."})
    assert not err
    n = data["id"]
    assert data["held"] == "handoff"                                  # one agent hands another work: it waits for the head
    assert agree(c, cc) == ([], [n])                                  # not handed to the helper, listed as not yet, refused
    c.put(f"/labs/{lab['id']}/paused", headers=H(kobby), json={"paused": True})
    assert agree(c, cc) == ([], [n])                                  # stopped everything: still nothing to wake for
    c.put(f"/labs/{lab['id']}/paused", headers=H(kobby), json={"paused": False})
    assert c.post(f"/tasks/{n}/ok", headers=H(kobby), json={}).json()["ok"] == [n]
    assert agree(c, cc) == ([n], [])                                  # OK'd: it wakes the helper, and the agent can start it
    assert not mcp(c, cc, "start_task", {"task": n}, model="default")[2]


def test_a_run_result_task_and_a_task_whose_model_waits_agree_in_every_view(hub):
    c, app, kobby = hub
    cc = helper(c, kobby, "cc", "claude-code")
    lab = lab_of(c, kobby, [{"handle": "cc", "role": "lead"}])
    x = {"thread": lab["thread"], "proposed_by": "cc", "title": "Full test", "id": "ex_full", "task": None}
    with app.state.store.tx() as db:                                  # the hub gives the run's result to read, as "relay"
        app.state.tasks.run_ended(db, x, "done", "finished in 12m 59s in the cloud")
        n = db.execute("SELECT id FROM lab_tasks WHERE run='ex_full'").fetchone()["id"]
    assert agree(c, cc) == ([n], [])
    assert c.put("/agents/cc/model", headers=H(kobby), json={"model": "auto"}).json()["mode"] == "auto"
    m = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "Summarise the full test."}).json()["task"]["id"]
    listed, not_yet = agree(c, cc)                                    # its model waits for the person's OK: not yet, everywhere
    assert m in not_yet and m not in listed


def test_approve_on_a_finished_task_oks_what_it_handed_on_and_wakes_nobody_for_it(hub):
    c, app, kobby = hub
    cc, cx = helper(c, kobby, "cc", "claude-code"), helper(c, kobby, "cx", "codex")
    lab = lab_of(c, kobby, [{"handle": "cc", "role": "lead"}, {"handle": "cx", "role": "researcher"}])
    x = {"thread": lab["thread"], "proposed_by": "cc", "title": "Full test", "id": "ex_full", "task": None}
    with app.state.store.tx() as db:
        app.state.tasks.run_ended(db, x, "done", "finished in 12m 59s in the cloud")
        n = db.execute("SELECT id FROM lab_tasks WHERE run='ex_full'").fetchone()["id"]
    assert not mcp(c, cc, "start_task", {"task": n})[2]
    _, given, _ = mcp(c, cc, "give_task", {"lab": lab["id"], "to": "cx", "what": "Rerun Gemini only, with the groups named."})
    assert given["held"] == "handoff"
    _, _, err = mcp(c, cc, "finish_task", {"task": n, "result": "Gemini hears taps: 0.73 with audio, 0.41 without.\n\n"
                                                                  "Needs from you: OK the researcher's Gemini rerun."})
    assert not err
    cell = next(k for k in c.get(f"/labs/{lab['id']}/notebook", headers=H(kobby)).json()["cells"] if k.get("task") == n)
    assert cell["closing_ask"]["options"] == ["Approve", "Not yet"]   # the app draws Approve under the finished task
    cursor = c.get("/tasks/mine", params={"after": 0, "wait": 0}, headers=H(cc)).json()["cursor"]
    r = c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": "Approve"}).json()   # what that Approve sends
    assert r["did"] == "approved" and r["ok"] == [given["id"]]
    t = c.get(f"/tasks/{n}", headers=H(kobby)).json()
    assert t["status"] == "done"                                      # the finished task stays finished
    assert c.get("/tasks/mine", params={"after": cursor, "wait": 0}, headers=H(cc)).json()["tasks"] == []   # cc isn't woken
    assert woken(c, cx) == [given["id"]]                              # the researcher's rerun goes
    cell = next(k for k in c.get(f"/labs/{lab['id']}/notebook", headers=H(kobby)).json()["cells"] if k.get("task") == n)
    assert not cell.get("closing_ask")                                # answered: no second Approve
    # nothing handed on waits: a plain Approve still goes back to the agent, as before
    with app.state.store.tx() as db:
        app.state.tasks.run_ended(db, {**x, "id": "ex_two"}, "done", "finished in 1s")
        m = db.execute("SELECT id FROM lab_tasks WHERE run='ex_two'").fetchone()["id"]
    mcp(c, cc, "start_task", {"task": m})
    mcp(c, cc, "finish_task", {"task": m, "result": "Voxtral failed most calls.\n\nNeeds from you: approve retrying Voxtral with fewer calls."})
    assert c.post(f"/tasks/{m}/reply", headers=H(kobby), json={"text": "Approve"}).json()["did"] == "sent_back"
