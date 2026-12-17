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
    to_do = [int(m.group(1)) for m in re.finditer(r"^- Task (\d+) from ", text, re.M)]
    not_yet = [int(n) for m in re.finditer(r"tasks? ([\d, ]+) can't start yet", text) for n in m.group(1).split(", ")]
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


def read_task(app, lab, cc_run):
    with app.state.store.tx() as db:                                  # the hub gives the run's result to read, as "relay"
        app.state.tasks.run_ended(db, {"thread": lab["thread"], "proposed_by": "cc", "title": "Run", "id": cc_run, "task": None},
                                  "done", "finished in 12m 59s in the cloud")
        return db.execute("SELECT id FROM lab_tasks WHERE run=?", (cc_run,)).fetchone()["id"]


def cell_of(c, kobby, lab, n):
    return next(k for k in c.get(f"/labs/{lab['id']}/notebook", headers=H(kobby)).json()["cells"] if k.get("task") == n)


def test_approve_oks_exactly_what_that_task_handed_on_and_never_reopens_it(hub):
    c, app, kobby = hub
    cc, cx = helper(c, kobby, "cc", "claude-code"), helper(c, kobby, "cx", "codex")
    lab = lab_of(c, kobby, [{"handle": "cc", "role": "lead"}, {"handle": "cx", "role": "researcher"}])
    n1, n2 = read_task(app, lab, "ex_full"), read_task(app, lab, "ex_voxtral")
    assert not mcp(c, cc, "start_task", {"task": n1})[2] and not mcp(c, cc, "start_task", {"task": n2})[2]   # two at once
    _, h1, _ = mcp(c, cc, "give_task", {"lab": lab["id"], "to": "cx", "what": "Rerun Gemini only.", "task": n1})
    _, h2, _ = mcp(c, cc, "give_task", {"lab": lab["id"], "to": "cx", "what": "Retry Voxtral with fewer calls.", "task": n2})
    assert h1["held"] == h2["held"] == "handoff"
    mcp(c, cc, "finish_task", {"task": n1, "result": "Gemini hears taps: 0.73 with audio, 0.41 without.\n\n"
                                                     "Needs from you: OK the researcher's Gemini rerun."})
    ask = cell_of(c, kobby, lab, n1)["closing_ask"]
    assert ask["options"] == ["Approve", "Not yet"] and ask["handoffs"] == [h1["id"]]     # the hub names what Approve OKs
    cursor = c.get("/tasks/mine", params={"after": 0, "wait": 0}, headers=H(cc)).json()["cursor"]
    bad = c.post(f"/tasks/{n1}/reply", headers=H(kobby), json={"text": "Approve", "ok": [h2["id"]]})
    assert bad.status_code == 400 and "wasn't handed on from" in bad.text                 # another task's hand-off: refused
    r = c.post(f"/tasks/{n1}/reply", headers=H(kobby), json={"text": "Approve", "ok": ask["handoffs"]}).json()
    assert r["did"] == "approved" and r["ok"] == [h1["id"]]
    assert c.get(f"/tasks/{h2['id']}", headers=H(kobby)).json()["held"] == "handoff"     # the concurrent task's hand-off waits
    assert c.get(f"/tasks/{n1}", headers=H(kobby)).json()["status"] == "done"              # the finished task stays finished
    assert c.get("/tasks/mine", params={"after": cursor, "wait": 0}, headers=H(cc)).json()["tasks"] == []   # cc isn't woken
    assert woken(c, cx) == [h1["id"]]                                                   # the rerun goes
    assert not cell_of(c, kobby, lab, n1).get("closing_ask")                            # answered: no second Approve
    # a double click (or a retry): said, never sent back
    for body in ({"text": "Approve", "ok": ask["handoffs"]}, {"text": "Approve"}):
        again = c.post(f"/tasks/{n1}/reply", headers=H(kobby), json=body).json()
        assert again["did"] == "approved" and again["ok"] == [] and again["said"] == "Already approved."
    assert c.get(f"/tasks/{n1}", headers=H(kobby)).json()["status"] == "done"
    assert c.get("/tasks/mine", params={"after": cursor, "wait": 0}, headers=H(cc)).json()["tasks"] == []


def test_approve_on_work_already_okd_elsewhere_answers_the_ask_so_it_stops_coming_back(hub):
    """Dec 12: the head pressed Approve on one finished task 16 times. What it handed on had been OK'd on its own cell,
    so each press said "Already approved." and kept nothing: the ask came back on every refresh."""
    c, app, kobby = hub
    cc, cx = helper(c, kobby, "cc", "claude-code"), helper(c, kobby, "cx", "codex")
    lab = lab_of(c, kobby, [{"handle": "cc", "role": "lead"}, {"handle": "cx", "role": "researcher"}])
    n = read_task(app, lab, "ex_full")
    mcp(c, cc, "start_task", {"task": n})
    _, h, _ = mcp(c, cc, "give_task", {"lab": lab["id"], "to": "cx", "what": "Rerun Gemini only.", "task": n})
    mcp(c, cc, "finish_task", {"task": n, "result": "Gemini hears taps.\n\nNeeds from you: approve the paid Gemini run."})
    assert c.post(f"/tasks/{h['id']}/ok", headers=H(kobby), json={}).status_code == 200          # OK'd on the hand-off's own cell
    ask = cell_of(c, kobby, lab, n)["closing_ask"]
    assert ask and ask["handoffs"] == []                                                # the words still ask
    r = c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": "Approve"}).json()
    assert r["did"] == "approved" and r["ok"] == [] and r["said"] == "Already approved."
    assert not cell_of(c, kobby, lab, n).get("closing_ask")                             # answered: it doesn't come back
    assert c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "done"


def test_approve_while_everything_is_stopped_says_resume_first_and_reopens_nothing(hub):
    c, app, kobby = hub
    cc, cx = helper(c, kobby, "cc", "claude-code"), helper(c, kobby, "cx", "codex")
    lab = lab_of(c, kobby, [{"handle": "cc", "role": "lead"}, {"handle": "cx", "role": "researcher"}])
    n = read_task(app, lab, "ex_full")
    mcp(c, cc, "start_task", {"task": n})
    mcp(c, cc, "finish_task", {"task": n, "result": "Gemini hears taps.\n\nNeeds from you: OK the researcher's rerun.",
                               "then": [{"to": "cx", "what": "Rerun Gemini only."}]})        # handed on with its finish
    h = cell_of(c, kobby, lab, n)["closing_ask"]["handoffs"]
    assert len(h) == 1
    c.put(f"/labs/{lab['id']}/paused", headers=H(kobby), json={"paused": True})
    r = c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": "Approve", "ok": h})
    assert r.status_code == 400 and "Everything is stopped: Resume first" in r.text
    assert c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "done" and woken(c, cc) == [] and woken(c, cx) == []
    c.put(f"/labs/{lab['id']}/paused", headers=H(kobby), json={"paused": False})
    assert c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": "Approve", "ok": h}).json()["ok"] == h
    assert woken(c, cx) == h and woken(c, cc) == []


def test_approve_with_nothing_handed_on_still_goes_back_to_the_agent(hub):
    c, app, kobby = hub
    cc = helper(c, kobby, "cc", "claude-code")
    lab = lab_of(c, kobby, [{"handle": "cc", "role": "lead"}])
    m = read_task(app, lab, "ex_two")
    mcp(c, cc, "start_task", {"task": m})
    mcp(c, cc, "finish_task", {"task": m, "result": "Voxtral failed most calls.\n\nNeeds from you: approve retrying Voxtral with fewer calls."})
    assert cell_of(c, kobby, lab, m)["closing_ask"]["handoffs"] == []
    assert c.post(f"/tasks/{m}/reply", headers=H(kobby), json={"text": "Approve"}).json()["did"] == "sent_back"


def test_a_paused_notebooks_tasks_are_one_line_and_no_brief(hub):
    """An agent woken for work elsewhere reported the same paused task every wake (81 wakes): a lab with nothing to start
    is one line in my_tasks, without its brief, and the agent is told not to mention it."""
    c, app, kobby = hub
    tok = helper(c, kobby, "cc", "claude-code")
    paused_lab = lab_of(c, kobby, [{"handle": "cc", "role": "lead"}])
    c.put(f"/labs/{paused_lab['id']}", headers=H(kobby), json={"brief": "BRIEF-OF-THE-PAUSED-LAB"})
    n = c.post(f"/labs/{paused_lab['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "Count the taps."}).json()["task"]["id"]
    assert c.put(f"/labs/{paused_lab['id']}/paused", headers=H(kobby), json={"paused": True}).status_code == 200
    text, data, _ = mcp(c, tok, "my_tasks")
    assert f"task {n} can't start yet. Leave it and don't mention it" in text
    assert "BRIEF-OF-THE-PAUSED-LAB" not in text and f"Task {n} from" not in text
    assert data.get("tasks", []) == []
