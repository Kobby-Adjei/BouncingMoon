"""A connected agent working through MCP shows a sign of life with each tool call, so its task doesn't look "went quiet"
while it works. At most one write a minute per task; other agents' tasks, and tasks that aren't working, stay as they are."""
import json

from relay.tests.test_experiments import H, lab, tool  # noqa: F401


def _working(c, app, t, thread, what="Read the lab."):
    n = c.post(f"/labs/{thread}/tasks", headers=H(t["kobby"]), json={"to": "claude", "what": what}).json()["task"]["id"]
    tool(c, t["claude"], "start_task", {"task": n})
    return n


def _touched(app, n):
    with app.state.store.ro() as cx:
        return cx.execute("SELECT touched FROM lab_tasks WHERE id=?", (n,)).fetchone()["touched"]


def _set(app, n, touched):
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET touched=? WHERE id=?", (touched, n))


def test_tool_calls_keep_a_working_task_from_going_quiet(lab):
    c, app, t, thread = lab
    n = _working(c, app, t, thread)
    now = app.state.tasks.hub.now()
    _set(app, n, now - 1500)                                    # 25 minutes with nothing: it shows as quiet
    assert c.get(f"/tasks/{n}", headers=H(t["kobby"])).json()["quiet"]
    assert any(p["kind"] == "quiet" and p["task"] == n for p in c.get(f"/labs/{thread}", headers=H(t["kobby"])).json()["problems"])
    tool(c, t["claude"], "search_lab", {"lab": thread, "query": "anything"})     # no task named: its working task counts
    assert _touched(app, n) >= now
    assert not c.get(f"/tasks/{n}", headers=H(t["kobby"])).json()["quiet"]
    assert not any(p["kind"] == "quiet" for p in c.get(f"/labs/{thread}", headers=H(t["kobby"])).json()["problems"])


def test_at_most_one_write_a_minute(lab):
    c, app, t, thread = lab
    n = _working(c, app, t, thread)
    recent = app.state.tasks.hub.now() - 30
    _set(app, n, recent)
    tool(c, t["claude"], "lab", {"lab": thread})
    assert _touched(app, n) == recent                           # touched 30 s ago: no write
    _set(app, n, recent - 60)
    tool(c, t["claude"], "lab", {"lab": thread})
    assert _touched(app, n) > recent


def test_only_the_callers_working_task_named(lab):
    c, app, t, thread = lab
    a = _working(c, app, t, thread, "First.")
    b = _working(c, app, t, thread, "Second.")
    other = c.post(f"/labs/{thread}/tasks", headers=H(t["kobby"]), json={"to": "claude", "what": "Not started."}).json()["task"]["id"]
    for n in (a, b, other):
        _set(app, n, 1.0)
    tool(c, t["claude"], "search_lab", {"lab": thread, "query": "x", "task": a})
    assert _touched(app, a) > 1 and _touched(app, b) == 1.0     # it named task a: only a
    assert _touched(app, other) == 1.0                          # waiting, not working: left alone
    tool(c, t["gpu"], "my_tasks", {})                           # another agent's call never touches claude's tasks
    assert _touched(app, b) == 1.0


# ---------------------------------------------------------------- only the task the call is about
from relay.tests.test_full_claude_code import hub, labs, mcp  # noqa: E402,F401  (hub and labs are fixtures)


def test_a_call_about_another_lab_or_no_lab_leaves_a_task_alone(lab):
    c, app, t, thread = lab
    other = c.post("/labs", headers=H(t["kobby"]), json={"method": "ready_standard", "name": "Other", "question": "Q?",
                                                          "members": [{"handle": "claude", "role": "lead"}]}).json()["id"]
    b = _working(c, app, t, other, "Elsewhere.")
    _set(app, b, 1.0)
    tool(c, t["claude"], "search_lab", {"lab": thread, "query": "anything"})    # about the first lab
    tool(c, t["claude"], "my_tasks", {})                                        # about no lab and no task
    assert _touched(app, b) == 1.0
    tool(c, t["claude"], "lab", {"lab": other})                                 # about its own lab: alive
    assert _touched(app, b) > 1


def _full_task(labs):
    (c, kobby, ama, zed, cc), mine, shared, t = labs
    c.put("/agents/ama-cc/full", headers=H(ama), json={"on": True})
    full_in = {"X-Relay-Mode": "full", "X-Relay-Lab": mine}
    n = t["mine_by_ama"]
    assert not mcp(c, cc, "start_task", {"task": n}, **full_in)["isError"]
    _set(c.app, n, 1.0)
    return c, cc, n, mine, shared, full_in


def test_a_call_the_wakes_scope_refuses_is_no_sign_of_life(labs):
    c, cc, n, mine, shared, full_in = _full_task(labs)
    r = mcp(c, cc, "lab", {"lab": shared, "task": n}, **full_in)               # its own task named, another notebook asked for
    assert r["isError"] and _touched(c.app, n) == 1.0
    r = mcp(c, cc, "lab", {"lab": mine, "task": n}, **{"X-Relay-Mode": "locked"})   # a locked wake naming the full task
    assert r["isError"] and _touched(c.app, n) == 1.0
    assert not mcp(c, cc, "lab", {"lab": mine}, **{"X-Relay-Mode": "locked"})["isError"]   # its lab, the other mode's task
    assert _touched(c.app, n) == 1.0
    assert not mcp(c, cc, "lab", {"lab": mine}, **full_in)["isError"]          # its own wake, its own notebook: alive
    assert _touched(c.app, n) > 1


def test_asking_to_open_a_page_is_a_sign_of_life(labs):
    c, cc, n, mine, shared, full_in = _full_task(labs)
    page = {"tool_name": "Bash", "input": {"command": "ls"}, "tool_use_id": "toolu_1"}
    r = mcp(c, cc, "permission", page, **{"X-Relay-Mode": "locked"})           # not a full wake: nothing
    assert json.loads(r["content"][0]["text"])["behavior"] == "deny" and _touched(c.app, n) == 1.0
    r = mcp(c, cc, "permission", page, **full_in)                               # refused, but it's working on its task
    assert json.loads(r["content"][0]["text"])["behavior"] == "deny" and _touched(c.app, n) > 1


def test_polling_a_run_by_its_id_keeps_its_labs_task_alive(lab):
    from relay.tests.test_experiments import propose
    c, app, t, thread = lab
    n = _working(c, app, t, thread)
    x = propose(c, t, thread)                                                   # a run in this lab
    other = c.post("/labs", headers=H(t["kobby"]), json={"method": "ready_standard", "name": "Other", "question": "Q?",
                                                          "members": [{"handle": "claude", "role": "lead"}]}).json()["id"]
    b = _working(c, app, t, other, "Elsewhere.")
    _set(app, n, 1.0)
    _set(app, b, 1.0)
    r = tool(c, t["claude"], "experiment_status", {"id": x["id"]})            # the documented poll: id only
    assert not r["isError"], r
    assert _touched(app, n) > 1 and _touched(app, b) == 1.0                    # its run's lab only
