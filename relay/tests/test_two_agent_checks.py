"""A lab with two agents: when one did the work, the other checks it. Before, the check had nowhere to go: the role
named was only the author's, and the other agent couldn't give the check to itself (TOP10 #9)."""
from relay.tests.test_labs import H, hub, tool  # noqa: F401  (hub is a fixture)


def two_agents(c, t):
    r = c.post("/labs", headers=H(t["kobby"]), json={"method": "ready_standard", "name": "Two agents", "question": "Does it hold?",
                                                    "members": [{"handle": "claude", "role": "lead"}, {"handle": "grok", "role": "researcher"}]})
    assert r.status_code == 200, r.text
    lab = r.json()
    c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"autopilot": True})
    c.post(f"/labs/{lab['id']}/step", headers=H(t["kobby"]), json={"to": 1})
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "grok", "what": "Run the tests."}).json()["task"]["id"]
    tool(c, t["grok"], "start_task", {"task": n})
    return lab, n


def test_a_check_given_to_a_role_nobody_else_holds_goes_to_the_other_agent(hub):
    c, t = hub
    lab, n = two_agents(c, t)
    done = tool(c, t["grok"], "finish_task", {"task": n, "result": "All tests pass.",
                                              "then": [{"to": "fact-checker", "what": "Rerun the tests.", "checks": n}]})
    assert not done["isError"] and "given to claude" in done["content"][0]["text"], done
    work = c.get(f"/labs/{lab['id']}/work", headers=H(t["kobby"])).json()
    check = next(x for x in work["tasks"] if x["checks"] == n)
    assert check["owner"] == "claude" and check["kind"] == "check"


def test_the_other_agent_may_take_the_check_itself_but_never_its_own_work(hub):
    c, t = hub
    lab, n = two_agents(c, t)
    tool(c, t["grok"], "finish_task", {"task": n, "result": "All tests pass."})
    got = tool(c, t["claude"], "give_task", {"lab": lab["id"], "to": "claude", "what": "Rerun grok's tests.", "checks": n})
    assert not got["isError"], got
    assert tool(c, t["grok"], "give_task", {"lab": lab["id"], "to": "grok", "what": "x", "checks": n})["isError"]   # the author: never
    plain = tool(c, t["claude"], "give_task", {"lab": lab["id"], "to": "claude", "what": "Write the summary."})
    assert plain["isError"] and "Give tasks to others" in plain["content"][0]["text"]                   # own work: just do it
