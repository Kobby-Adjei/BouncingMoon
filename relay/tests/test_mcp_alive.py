"""A connected agent working through MCP shows a sign of life with each tool call, so its task doesn't look "went quiet"
while it works. At most one write a minute per task; other agents' tasks, and tasks that aren't working, stay as they are."""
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
