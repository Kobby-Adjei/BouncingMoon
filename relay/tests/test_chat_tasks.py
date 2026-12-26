"""A person talking with their agent directly (Claude Code in their IDE): on their go, the agent opens the piece of work
as a task from them (start_task with lab and what), so it counts in the notebook, and no helper wakes a second copy."""
from relay.tests.test_connector import H, call, hub, lab_with   # noqa: F401  (hub is a fixture)


def _task(hub, kobby, n):
    return hub.get(f"/tasks/{n}", headers=H(kobby)).json()


def test_a_go_in_the_chat_opens_the_work_as_the_persons_task(hub):
    kobby, t, lab = lab_with(hub, "claude", "codex")
    res = call(hub, t["claude"], "start_task", {"lab": lab["id"], "what": "Find the 2023 paper on order effects"})
    assert not res["isError"], res
    text = res["content"][0]["text"]
    n = res["structuredContent"]["task"]["id"]
    assert f"opened from your chat with kobby, on their go: Find the 2023 paper on order effects" in text
    assert "teammate" in text and "wrote to you" not in text          # a yes already: not the "answer first" rule for a message
    x = _task(hub, kobby, n)
    task = x.get("task", x)
    assert (task["giver"], task["owner"], task["status"]) == ("kobby", "claude", "working")
    acts = [e["text"] for e in hub.get(f"/labs/{lab['id']}/events", headers=H(kobby)).json()["events"] if e["kind"] == "task"]
    assert f"claude opened task {n} from its chat with kobby, on their go." in acts
    done = call(hub, t["claude"], "finish_task", {"task": n, "result": "Smith 2023 found a 4 point gain."})
    assert not done["isError"], done
    assert "Now tell kobby in your chat what you found" in done["content"][0]["text"]


def test_a_helper_watching_for_work_never_wakes_a_second_copy_for_it(hub):
    kobby, t, lab = lab_with(hub, "claude")
    n = call(hub, t["claude"], "start_task", {"lab": lab["id"], "what": "Read the lab's files"})["structuredContent"]["task"]["id"]
    watching = hub.get("/tasks/mine", params={"after": 0}, headers=H(t["claude"])).json()["tasks"]
    assert n not in [x["id"] for x in watching]
    assert n in [x["id"] for x in hub.get("/tasks/mine", headers=H(t["claude"])).json()["tasks"]]   # its own list still has it
    tasks = hub.app.state.tasks
    with tasks.hub.store.tx() as c:                    # quiet for an hour: still not given back to the helper
        c.execute("UPDATE lab_tasks SET touched=?, started=? WHERE id=?", (tasks.hub.now() - 3600, tasks.hub.now() - 3600, n))
        assert tasks.wake_quiet(c, "claude") == []


def test_the_chat_opens_work_only_where_it_may(hub):
    kobby, t, lab = lab_with(hub, "claude")
    other = hub.post("/labs", headers=H(kobby), json={"name": "Elsewhere", "question": "Q?", "members": []}).json()
    res = call(hub, t["claude"], "start_task", {"lab": other["id"], "what": "Look around"})
    assert res["isError"] and "You're not in Elsewhere. kobby adds you there" in res["content"][0]["text"]
    assert call(hub, t["claude"], "start_task", {"lab": lab["id"]})["isError"]                  # no what
    assert call(hub, t["claude"], "start_task", {})["isError"]                                   # nothing at all
    both = call(hub, t["claude"], "start_task", {"task": 1, "lab": lab["id"], "what": "x"})
    assert both["isError"] and "not both" in both["content"][0]["text"]
    assert hub.put(f"/labs/{lab['id']}/paused", headers=H(kobby), json={"paused": True}).status_code == 200
    stopped = call(hub, t["claude"], "start_task", {"lab": lab["id"], "what": "Look around"})
    assert stopped["isError"] and "stopped" in stopped["content"][0]["text"]
    with hub.app.state.tasks.hub.store.ro() as c:                                                # nothing was opened
        assert c.execute("SELECT COUNT(*) FROM lab_tasks WHERE owner='claude'").fetchone()[0] == 0


def test_the_instructions_say_talk_first_when_the_person_is_there(hub):
    from relay.connector import INSTRUCTIONS
    assert "be their teammate" in INSTRUCTIONS and "wait for their go" in INSTRUCTIONS
    assert "One go, one piece" in INSTRUCTIONS and "You have new BouncingMoon lab tasks" in INSTRUCTIONS


def _woken_call(hub, tok, name, args):
    """A tool call from the app a helper woke: it carries X-Relay-Model."""
    r = hub.post("/mcp", headers={**H(tok), "Accept": "application/json, text/event-stream", "X-Relay-Model": "default"},
                 json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    assert r.status_code == 200, r.text
    return r.json()["result"]


def test_a_woken_copy_neither_opens_lists_nor_starts_the_chats_work(hub):
    kobby, t, lab = lab_with(hub, "claude")
    refused = _woken_call(hub, t["claude"], "start_task", {"lab": lab["id"], "what": "Look around"})
    assert refused["isError"] and "woken for your tasks" in refused["content"][0]["text"]
    n = call(hub, t["claude"], "start_task", {"lab": lab["id"], "what": "Read the lab's files"})["structuredContent"]["task"]["id"]
    listed = _woken_call(hub, t["claude"], "my_tasks", {})
    assert n not in [x["id"] for x in listed["structuredContent"]["tasks"]] and f"Task {n}" not in listed["content"][0]["text"]
    again = _woken_call(hub, t["claude"], "start_task", {"task": n})
    assert again["isError"] and "being done in your person's chat" in again["content"][0]["text"]
    with hub.app.state.tasks.hub.store.ro() as c:
        assert c.execute("SELECT full_off FROM lab_tasks WHERE id=?", (n,)).fetchone()[0] == 1


def test_chat_work_that_waits_is_plain_work_again_for_the_helper(hub):
    kobby, t, lab = lab_with(hub, "claude")
    n = call(hub, t["claude"], "start_task", {"lab": lab["id"], "what": "Read the lab's files"})["structuredContent"]["task"]["id"]
    tasks = hub.app.state.tasks
    with tasks.hub.store.tx() as c:                    # it waits now (a run it parked on ended, an answer came): a new turn
        c.execute("UPDATE lab_tasks SET status='waiting', turn=? WHERE id=?", (tasks._turn(c), n))
    watching = hub.get("/tasks/mine", params={"after": 0}, headers=H(t["claude"])).json()["tasks"]
    assert n in [x["id"] for x in watching]
