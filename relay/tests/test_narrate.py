"""Narration: each step of the work carries a line before it runs and a line after, the notebook shows them first, a
failure says why in plain words and what happens next, the plan comes from the notebook's real records, and "what have
you got so far?" reaches the lead with where things stand."""
import json
import re

import pytest
from fastapi.testclient import TestClient

from relay import narrate, sandbox
from relay.hub import create_app

ADMIN = "narrate-admin-token-1234567890"
H = lambda t: {"Authorization": f"Bearer {t}"}


def call(c, tok, name, args):
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                             "params": {"name": name, "arguments": args}}).json()["result"]
    assert not r.get("isError"), r["content"][0]["text"]
    return r


@pytest.fixture
def lab(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False, cloud_box=sandbox.LocalBox)
    c = TestClient(app)
    head = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    toks = {}
    for handle, provider in (("claude-lead", "claude"), ("codex-res", "openai")):
        toks[handle] = c.post("/agents", headers=H(head), json={"handle": handle}).json()["token"]
        c.put(f"/agents/{handle}/provider", headers=H(head), json={"provider": provider})
    c.post("/cloud/key", headers=H(head), json={"token_id": "ak-1", "token_secret": "as-2"})
    x = c.post("/labs", headers=H(head), json={"name": "Tap", "question": "Can models hear tap water?",
                                               "members": [{"handle": "claude-lead", "role": "lead"}, {"handle": "codex-res", "role": "researcher"}]}).json()
    c.put(f"/labs/{x['id']}", headers=H(head), json={"runtime": "cloud", "cloud_rule": True})
    return c, app, head, toks, x


def notebook(c, head, x):
    return c.get(f"/labs/{x['id']}/notebook", headers=H(head)).json()


def test_lines_are_kept_given_or_worked_out_and_a_failure_says_why_and_whats_next(lab):
    c, app, head, toks, x = lab
    lead, res = toks["claude-lead"], toks["codex-res"]
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "claude-lead", "what": "Get the clips ready."}).json()["task"]["id"]
    call(c, lead, "start_task", {"task": n})
    # the lead hands work on, saying why in one line
    r = call(c, lead, "give_task", {"lab": x["id"], "to": "codex-res", "what": "Check every clip in data/ is usable: duration, silence.",
                                    "say": "Asking codex to check the clips are usable"})
    k = r["structuredContent"]["id"]
    # a run that fails: a file it needs isn't there
    call(c, lead, "run_code", {"task": n, "code": "# split the audio into clips\nopen('data/21070.wav','rb')",
                               "say": "First we get the audio and split it"})
    # the next run, and what it showed, said by the agent
    call(c, lead, "run_code", {"task": n, "code": "print('METRIC name=n value=38 seed=1 arm=a')", "say": "Trying again with the clips included"})
    call(c, lead, "narrate", {"task": n, "say": "38 are fine; 2 are mostly silence, swapping them"})
    call(c, lead, "finish_task", {"task": n, "result": "The clips are ready: 38 usable.\nNext: the pilot.", "say": "The clips are ready"})

    nb = notebook(c, head, x)
    cells = {v["id"]: v for v in nb["cells"]}
    t = cells[f"t{n}"]["narration"]
    assert t["outcome"] == "The clips are ready" and t["outcome_given"] and t["state"] == "ok"
    assert t["intent"] == "Get the clips ready." and not t["intent_given"] and "intent_by" not in t   # the person's own words, when no agent said
    given = cells[f"t{k}"]["narration"]
    assert given["intent"] == "Asking codex to check the clips are usable" and given["intent_given"]
    assert given["intent_by"] == "claude-lead" and cells[f"t{k}"]["by"] == "codex-res"    # said by the lead as it handed it on, not by codex
    assert given["outcome"] == "Waits for your OK to start" and given["state"] == "need"     # agent to agent: it waits for kobby (loop.py)
    runs = [v for v in nb["cells"] if v["kind"] == "run"]
    bad, good = runs
    assert bad["narration"]["intent"] == "First we get the audio and split it" and bad["narration"]["state"] == "fail"
    assert bad["narration"]["outcome"] == "Failed: data/21070.wav isn't on the run machine (FileNotFoundError)"
    assert bad["narration"]["next"] == "Next: trying again with the clips included"
    assert good["narration"]["outcome"] == "38 are fine; 2 are mostly silence, swapping them" and good["narration"]["outcome_given"]
    # codex's task, OK'd by kobby, done with no line of its own: its result's first line stands in
    assert c.post(f"/tasks/{k}/ok", headers=H(head), json={}).status_code == 200
    call(c, res, "start_task", {"task": k})
    call(c, res, "finish_task", {"task": k, "result": "**2 clips are mostly silent.**\n- clip 7\n- clip 19"})
    nb = notebook(c, head, x)
    assert {v["id"]: v for v in nb["cells"]}[f"t{k}"]["narration"]["outcome"] == "2 clips are mostly silent."


def test_lines_worked_out_from_the_record():
    assert narrate.fallback({"kind": "run", "exit_code": 0, "seconds": 4.2}) == "Done in 4 s"
    assert narrate.fallback({"kind": "experiment", "status": "done", "exit_code": 0, "seconds": 75}) == "Done in 1 min"
    assert narrate.fallback({"kind": "experiment", "status": "timed_out", "minutes": 10}) == "Stopped at its 10-minute limit"
    assert narrate.fallback({"kind": "experiment", "status": "proposed"}) == "Waits for an OK to run"
    assert narrate.fallback({"kind": "task", "status": "stuck", "result": "Rate-limited twice.\nmore"}) == "Stuck: Rate-limited twice."
    assert narrate.fallback({"kind": "task", "status": "waiting"}) == "Waiting to start"
    tb = ("Traceback (most recent call last):\n  File \"/tmp/x/main.py\", line 3, in <module>\n"
          "FileNotFoundError: [Errno 2] No such file or directory: '/work/data/21070.wav'\n")
    assert narrate.cause(tb) == "data/21070.wav isn't on the run machine (FileNotFoundError)"
    assert narrate.cause("Traceback (most recent call last):\nModuleNotFoundError: No module named 'torchaudio'") == \
        "the package torchaudio isn't installed (ModuleNotFoundError)"
    assert narrate.cause("Traceback (most recent call last):\nValueError: bad shape (3,) vs (4,)") == "ValueError: bad shape (3,) vs (4,)"
    assert narrate.cause("", "Killed: out of memory") == "Killed: out of memory"
    # while a run goes: only real numbers
    live = {"kind": "experiment", "status": "running", "pilot": True, "seconds": 61, "minutes": 10, "models": ["gemini"], "model_cap": 2,
            "model_calls": {"calls": 3, "cost": 0.04}}
    assert narrate.progress(live) == "Pilot running · 1 min of 10 min · 3 model calls · $0.04 of $2.00"
    # silent for two minutes or more: it says so, in the same line
    assert narrate.progress({**live, "quiet": 119}) == "Pilot running · 1 min of 10 min · 3 model calls · $0.04 of $2.00"
    assert narrate.progress({**live, "seconds": 400, "quiet": 190}) == "Pilot running · 7 min of 10 min · quiet for 3 min · 3 model calls · $0.04 of $2.00"
    assert narrate.line("  ## **Found** it\n now ") == "Found it now" and len(narrate.line("w " * 400)) <= narrate.SAY_MAX


def test_the_plan_is_the_notebooks_steps_with_the_real_work_in_this_one(lab):
    c, app, head, toks, x = lab
    lead = toks["claude-lead"]
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "claude-lead", "what": "Run the pilot."}).json()["task"]["id"]
    call(c, lead, "start_task", {"task": n})
    call(c, lead, "run_code", {"task": n, "code": "raise SystemExit(open('data/missing.wav'))", "say": "Running the pilot on 6 clips"})
    q = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "codex-res", "what": "Fetch ESC-50."}).json()["task"]["id"]
    nb = notebook(c, head, x)
    p = nb["plan"]
    steps = p["steps"]
    assert [s["state"] for s in steps][:2] == ["current", "next"] and steps[0]["name"] == nb["lab"]["steps"][0]["name"]
    items = {i["cell"]: i for i in steps[0]["items"]}
    assert items[f"t{n}"]["state"] == "work" and items[f"t{q}"]["state"] == "plain"
    run = next(i for i in steps[0]["items"] if i["kind"] == "run")
    assert run["state"] == "fail" and run["text"] == "Running the pilot on 6 clips"
    assert run["why"] == "Failed: data/missing.wav isn't on the run machine (FileNotFoundError)"
    assert run["next"] == "claude-lead is still on it"                                # the task's agent is still working on it
    every = {v["id"] for v in nb["cells"]}
    assert all(i["cell"] in every or i["kind"] == "idea" for i in steps[0]["items"])   # every step names a real record
    # the lab moves on: the first step is done, with what was in it counted
    c.post(f"/labs/{x['id']}/step", headers=H(head), json={"to": 1})
    p = notebook(c, head, x)["plan"]
    assert p["steps"][0]["state"] == "done" and p["steps"][0]["count"] >= 1 and p["steps"][1]["state"] == "current"


def test_what_have_you_got_so_far_reaches_the_lead_with_where_things_stand(lab):
    c, app, head, toks, x = lab
    lead = toks["claude-lead"]
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "claude-lead", "what": "Run the pilot."}).json()["task"]["id"]
    call(c, lead, "start_task", {"task": n})
    call(c, lead, "run_code", {"task": n, "code": "open('data/21070.wav')", "say": "Running the pilot"})
    call(c, lead, "ask_person", {"task": n, "question": "Use the 38 good clips?", "options": ["Yes", "No"]})
    from relay.talk import status_question
    for t in ("what have you got so far?", "What've you got", "what do we know so far", "Catch me up"):
        assert status_question(t), t
    m = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "claude-lead", "what": "what have you got so far?"}).json()["task"]["id"]
    brief = c.get(f"/tasks/{m}", headers=H(head)).json()["brief"]
    assert "Where the notebook stands, from its records:" in brief and "- Plan: step 1 of" in brief
    assert "Failed:\n- Running the pilot: Failed: data/21070.wav isn't on the run machine (FileNotFoundError)" in brief
    assert "Needs kobby:" in brief and "like a colleague catching them up" in brief
    assert "asks where the notebook stands" in brief                                  # the open items still go with it


def test_the_catch_up_tells_the_lead_only_what_it_may_see_in_a_blind_step(lab):
    """The summary goes to the agent asked, so in a blind step it leaves out what the others found, as the agent's own
    reads of the notebook do (labs.blind_hidden), even though the head who asked sees it all."""
    c, app, head, toks, _ = lab
    x = c.post("/labs", headers=H(head), json={"method": "ready_standard", "name": "Blind", "question": "Q?",
                                               "members": [{"handle": "claude-lead", "role": "lead"}, {"handle": "codex-res", "role": "researcher"}]}).json()
    c.post(f"/labs/{x['id']}/step", headers=H(head), json={"to": 1})                  # "Search alone": a blind step
    k = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "codex-res", "what": "Find papers."}).json()["task"]["id"]
    call(c, toks["codex-res"], "start_task", {"task": k})
    call(c, toks["codex-res"], "finish_task", {"task": k, "result": "Rain is louder than taps in Zarnow 2021."})
    assert "Zarnow" in json.dumps(notebook(c, head, x))                                  # the head sees it
    m = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "claude-lead", "what": "what have you got so far?"}).json()["task"]["id"]
    brief = c.get(f"/tasks/{m}", headers=H(head)).json()["brief"]
    assert "Where the notebook stands" in brief and "Zarnow" not in brief


def test_agents_are_told_to_narrate_and_every_tool_that_starts_work_takes_a_line(lab):
    c, app, head, toks, x = lab
    from relay import connector, hosted
    from relay.research import TOOLS as R
    mcp = {t["name"]: t for t in connector.TOOLS}
    host = {t["name"]: t for t in hosted.TOOLS}
    for name in narrate.SAY_TOOLS:
        assert "say" in mcp[name]["inputSchema"]["properties"], name
        assert "say" in (host[name]["schema"] if name in host else next(t for t in R if t["name"] == name)["schema"])["properties"], name
    assert "say" in mcp["finish_task"]["inputSchema"]["properties"] and "say" in host["finish_task"]["schema"]["properties"]
    assert "narrate" in mcp and "narrate" in host
    brief = c.get(f"/labs/{x['id']}/brief", headers=H(toks["claude-lead"]))
    text = brief.json().get("briefing", "") if brief.status_code == 200 else app.state.labs.briefing("claude-lead", x["id"])
    assert narrate.RULE in text


def test_an_agent_the_hub_runs_narrates_the_same_way(tmp_path):
    """A hosted agent's say on run_code and give_task, narrate after a run, and finish_task's line: kept like an MCP agent's."""
    from relay.tests import test_hosted as T
    T.SCRIPT.clear(); T.SEEN.clear()
    app = create_app(data_dir=str(tmp_path), admin_token=T.ADMIN, file_threads=False,
                     hosted_chats={"claude": T.FakeChat}, cloud_box=sandbox.LocalBox)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(T.ADMIN), json={"handle": "kobby"}).json()["token"]
    labx = T.setup(c, kobby)
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-123", "token_secret": "as-456"})
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"})
    T.SCRIPT["claude"] = [
        {"calls": [("a", "run_code", {"code": "print(len([1,2,3]))", "say": "Counting the clips"})]},
        {"calls": [("b", "narrate", {"say": "3 clips, all there"})]},
        {"calls": [("f", "finish_task", {"result": "Three clips.\nNext: the pilot.", "say": "We have 3 clips"})]},
    ]
    n = T.give(c, kobby, labx, "Count the clips.")["task"]["id"]
    T.until(lambda: c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "done")
    assert "Narrate as you go" in T.SEEN["claude"]["system"]
    nb = c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()
    run = next(v for v in nb["cells"] if v["kind"] == "run")
    assert run["narration"]["intent"] == "Counting the clips" and run["narration"]["outcome"] == "3 clips, all there"
    t = next(v for v in nb["cells"] if v["id"] == f"t{n}")
    assert t["narration"]["outcome"] == "We have 3 clips" and t["narration"]["outcome_given"]


def test_a_task_stopped_at_the_spending_limit_says_what_happened_what_to_do_and_has_one_button(lab):
    """Kobby's card: "Stuck. Stopped: the lab reached its spending limit ($5.00). It stopped at the limit, which is now
    $10. Reply to try again." Three statements and only Reply. Now: what happened, what to do, and Try again (with
    Change budget), amber because it paused at a limit."""
    c, app, head, toks, x = lab
    res = toks["codex-res"]
    k = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "codex-res", "what": "Find papers on tap water sounds."}).json()["task"]["id"]
    call(c, res, "start_task", {"task": k})
    call(c, res, "finish_task", {"task": k, "stuck": True, "result": "Stopped: the lab reached its spending limit ($5.00)."})
    with app.state.store.tx() as db:                      # it spent the $5; the head has since raised the limit to $10
        db.execute("UPDATE lab_tasks SET cost=5 WHERE id=?", (k,))
        db.execute("UPDATE labs SET budget=10 WHERE id=?", (x["id"],))
    cell = next(v for v in notebook(c, head, x)["cells"] if v.get("task") == k)
    n = cell["narration"]
    assert n["state"] == "paused"
    assert n["outcome"] == "Paused: this notebook spent its $5 budget."
    assert n["next"] == "The budget is now $10, so $5 is left."
    assert n["stuck"]["action"] == "keep" and n["stuck"]["limit"] == "budget"
    assert "Stuck" not in n["outcome"] and "Reply to try again" not in n["outcome"] + n["next"]
    nb = notebook(c, head, x)
    assert nb["blocked"]["headline"] == "Keep going" and nb["blocked"]["tasks"] == [cell["id"]]     # raised since: it only carries on
    # still at the limit: the way out is worked out, and it leads
    with app.state.store.tx() as db:
        db.execute("UPDATE labs SET budget=5 WHERE id=?", (x["id"],))
    n = next(v for v in notebook(c, head, x)["cells"] if v.get("task") == k)["narration"]
    assert n["next"] == "$5 of $5 is spent: add to the budget and it carries on."
    # the plan and the catch-up say it the same way
    nb = notebook(c, head, x)
    item = next(i for s in nb["plan"]["steps"] if s.get("items") for i in s["items"] if i["cell"] == cell["id"])
    assert item["state"] == "paused" and item["why"] == "Paused: this notebook spent its $5 budget."
    assert "Paused at a limit:" in narrate.catch_up(nb, "kobby")


@pytest.mark.parametrize("result,state,what,action", [
    ("Stopped: the lab reached its spending limit ($5.00).", "paused", "Paused: this notebook spent its $5 budget.", "keep"),
    ("kobby has no OpenAI key in Keys any more, so codex-res can't run.", "fail", "Stopped: there's no OpenAI key in Keys.", "keys"),
    ("OpenAI didn't accept kobby's key, so codex-res couldn't run. Replace it in Keys, then run this again.", "fail", "Stopped: OpenAI didn't accept the key.", "keys"),
    ("OpenAI says the account is out of credit or over its limit. Check billing at platform.openai.com, then run this again.", "paused",
     "Paused: the model provider's account is out of credit.", "retry"),
    ("Stopped: tonight's overnight run reached its AI budget.", "paused", "Paused: tonight's overnight run spent its AI budget.", "retry"),
    ("Stopped before it finished.", "fail", "Stopped before it finished.", "retry"),
    ("Stopped after 40 steps without finishing.", "fail", "Stopped: 40 steps without finishing.", "reply"),
    ("codex-res couldn't run: connection reset", "fail", "Failed: codex-res couldn't run: connection reset", "retry"),
    ("The paper is behind a paywall I can't open.", "need", "The paper is behind a paywall I can't open.", "carry"),   # no question: Carry on
])
def test_every_stuck_reason_reads_the_same_way(result, state, what, action):
    card = narrate.stuck_card({"kind": "task", "status": "stuck", "result": result}, {"budget": 5, "spent": 1})
    assert (card["state"], card["what"], card["action"]) == (state, what, action)
    assert card["todo"] and card["todo"].endswith(".") and len(card["todo"]) < 90       # one sentence on what to do
    assert narrate.state_of({"kind": "task", "status": "stuck", "result": result}) == state


def test_stuck_data_check_names_the_missing_tool_and_reassignment_action():
    result = "The hub requires me to open one data check record, but my runtime blocks the inspect_data tool."
    card = narrate.stuck_card({"kind": "check", "status": "stuck", "result": result})
    assert card["what"] == "Stuck: this checker can't open the data."
    assert card["todo"] == "Give it to a checker whose runtime has inspect_data enabled."
    assert card["action"] == "assign" and card["alt"] is None
    assert "Use inspect_data" in card["prompt"] and "finish the task" in card["prompt"]


@pytest.mark.parametrize("result", [
    "The saved measurements support all four claims, but Relay still requires the original combined audio check.",
    "All four audio claims are supported by the measurements. Relay still blocks the verdict.",
])
def test_stuck_audio_verdict_says_to_open_the_original_combined_audio(result):
    card = narrate.stuck_card({"kind": "check", "status": "stuck", "result": result})
    assert card["what"] == "Stuck: Relay needs an opened data-check record, not just measurements."
    assert card["todo"] == "Ask it to open the original combined audio with inspect_data, then give the verdict."
    assert card["action"] == "inspect" and card["alt"] is None
    assert "original combined audio" in card["prompt"] and "Saved measurements alone don't count." in card["prompt"]


def test_a_limit_line_without_a_real_amount_is_an_ordinary_failure_not_a_crash():
    x = {"kind": "task", "status": "stuck", "result": "Stopped: the lab reached its spending limit ($.)."}
    assert narrate.limit_of(x["result"]) is None
    card = narrate.stuck_card(x, {"budget": 5, "spent": 5})
    assert card["state"] == "need" and card["action"] == "carry"


def test_an_ask_after_a_long_code_cell_is_what_the_plan_says_needs_you(lab):
    """However long the code before it, a question waiting on the person is a need, with its words, at the top."""
    c, app, head, toks, x = lab
    lead = toks["claude-lead"]
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "claude-lead", "what": "Run the pilot."}).json()["task"]["id"]
    call(c, lead, "start_task", {"task": n})
    call(c, lead, "run_code", {"task": n, "code": "\n".join(f"x_{i} = {i}" for i in range(300)), "say": "Running the pilot"})
    call(c, lead, "ask_person", {"task": n, "question": "Use the 4 good clips?", "options": ["Yes, use the 4", "Find replacements first"]})
    nb = notebook(c, head, x)
    cell = next(v for v in nb["cells"] if v.get("task") == n and v["kind"] == "task")
    assert cell["narration"]["state"] == "need"
    item = next(i for s in nb["plan"]["steps"] if s.get("items") for i in s["items"] if i["cell"] == cell["id"])
    assert item["state"] == "need" and item["why"] == "Use the 4 good clips?" and item["waits_on"] == "kobby"


def test_held_at_the_budget_the_way_out_leads_and_one_tap_adds_it_and_carries_on(lab):
    """Kobby: "the ease to relief or decision should be evident and simple". Held at its $5 budget with a pilot waiting,
    the notebook recommends a number from real spend (the agent's thinking, the runs, the pilot's cap) as one button;
    pressing it raises the budget to that and the paused task carries on by itself, with no "try again" typed."""
    c, app, head, toks, x = lab
    res, lead = toks["codex-res"], toks["claude-lead"]
    c.put(f"/labs/{x['id']}", headers=H(head), json={"budget": 5})
    k = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "codex-res", "what": "Find papers on tap water sounds."}).json()["task"]["id"]
    call(c, res, "start_task", {"task": k})
    call(c, res, "finish_task", {"task": k, "stuck": True, "result": "Stopped: the lab reached its spending limit ($5.00)."})
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "claude-lead", "what": "Run the pilot."}).json()["task"]["id"]
    call(c, lead, "start_task", {"task": n})
    call(c, lead, "run_experiment", {"lab": x["id"], "title": "Pilot", "pilot": True, "task": n, "minutes": 5, "models": ["gemini"], "model_cap": 1,
                                     "code": "print('METRIC name=acc value=0.7 seed=1 arm=a')"})
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET cost=4.55 WHERE id=?", (k,))
        db.execute("UPDATE lab_tasks SET cost=0.45 WHERE id=?", (n,))
    b = notebook(c, head, x)["blocked"]
    assert b["limit"] == "budget" and b["was"] == 5 and b["to"] == int(b["to"]) and b["to"] > 5      # whole dollars, above the limit
    assert b["headline"] == f"Add ${b['to'] - 5} and keep going"
    assert "codex-res used $4.55 thinking" in b["detail"] and "claude-lead used $0.45 thinking" in b["detail"] and "“Pilot”" in b["detail"]
    other = notebook(c, res, x)["blocked"]                                               # who spent what is the head's to see
    assert other["to"] == b["to"] and "thinking" not in (other["detail"] or "") and "$5 of $5 is spent." in other["detail"]
    r = c.post(f"/labs/{x['id']}/keep-going", headers=H(head), json={"limit": "budget", "was": b["was"], "to": b["to"]})
    assert r.status_code == 200, r.text
    assert r.json()["said"] == f"Budget ${b['to']} · continuing" and r.json()["resumed"] == [k]
    nb = notebook(c, head, x)
    assert nb["lab"]["budget"] == b["to"] and nb["blocked"] is None
    assert next(v for v in nb["cells"] if v.get("task") == k)["status"] != "stuck"              # it carries on by itself
    # a button from before the change does nothing
    again = c.post(f"/labs/{x['id']}/keep-going", headers=H(head), json={"limit": "budget", "was": 5, "to": 20})
    assert again.status_code == 400 and "changed since" in again.json()["detail"]
    assert c.post(f"/labs/{x['id']}/keep-going", headers=H(res), json={"limit": "budget", "was": b["to"], "to": 30}).status_code == 403


def test_where_the_money_went_is_for_the_head_each_agents_thinking_and_the_runs(lab):
    c, app, head, toks, x = lab
    c.put(f"/labs/{x['id']}", headers=H(head), json={"budget": 10})
    k = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "codex-res", "what": "Find papers."}).json()["task"]["id"]
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "claude-lead", "what": "Plan it."}).json()["task"]["id"]
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET cost=4.55 WHERE id=?", (k,))
        db.execute("UPDATE lab_tasks SET cost=0.25 WHERE id=?", (n,))
    got = c.get(f"/labs/{x['id']}/spend", headers=H(head)).json()
    assert got["budget"] == 10 and abs(got["spent"] - 4.8) < 1e-9
    assert got["agents"] == [{"handle": "codex-res", "spent": 4.55}, {"handle": "claude-lead", "spent": 0.25}] and got["runs"] == 0
    assert c.get(f"/labs/{x['id']}/spend", headers=H(toks["codex-res"])).status_code == 403          # its head only


def test_every_charge_is_a_line_and_cloud_time_is_an_estimate_at_list_price(lab):
    from relay.sandbox import per_second
    c, app, head, toks, x = lab
    k = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "codex-res", "what": "Find papers."}).json()["task"]["id"]
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET cost=0.5, tokens_in=1200, tokens_out=80 WHERE id=?", (k,))
        thread = db.execute("SELECT thread FROM labs WHERE id=?", (x["id"],)).fetchone()["thread"]
        db.execute("INSERT INTO code_runs(task, lab, by, code, seconds, created) VALUES (?,?,?,?,?,?)", (k, x["id"], "codex-res", "print(1)", 60.0, 100.0))
        for eid, preset, runner in (("ex_gpu", "pytorch-gpu", "cloud"), ("ex_own", "python", "lab-4090")):
            db.execute("INSERT INTO experiments(id, thread, proposed_by, title, filename, code, preset, minutes, runner, status, started, finished,"
                       " created, updated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (eid, thread, "codex-res", f"Run {eid}", "a.py", "", preset, 10, runner,
                                                                                  "done", 200.0, 320.0, 150.0, 320.0))
    got = c.get(f"/labs/{x['id']}/spend", headers=H(head)).json()
    rows = {(w["kind"], w.get("where")): w for w in got["rows"]}
    assert rows[("model", None)]["cost"] == 0.5 and not rows[("model", None)]["est"] and rows[("model", None)]["tokens_in"] == 1200
    cell = rows[("cell", None)]
    assert cell["est"] and cell["run"].startswith("code_run:") and abs(cell["cost"] - round(60 * per_second(), 4)) < 1e-9
    assert rows[("run", "gpu")]["seconds"] == 120 and abs(rows[("run", "gpu")]["cost"] - round(120 * per_second(True), 4)) < 1e-9
    assert rows[("run", "own")]["cost"] == 0 and not rows[("run", "own")]["est"]           # a computer of the head's costs nothing here
    assert got["cloud"]["seconds"] == 60 and got["gpu"]["seconds"] == 120 and got["own"]["seconds"] == 120
    assert [w["time"] for w in got["rows"]] == sorted((w["time"] for w in got["rows"]), reverse=True)   # newest first


def test_taking_an_agent_out_hands_its_open_tasks_and_role_to_the_one_the_head_picks(lab):
    c, app, head, toks, x = lab
    c.post("/agents", headers=H(head), json={"handle": "gemini-sk"})
    c.post(f"/labs/{x['id']}/members", headers=H(head), json={"handle": "gemini-sk", "role": "skeptic"})
    c.post("/agents", headers=H(head), json={"handle": "spare"})
    c.post(f"/labs/{x['id']}/members", headers=H(head), json={"handle": "spare", "role": "member"})
    k = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "gemini-sk", "what": "Attack the claim."}).json()["task"]["id"]
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET status='working', started=1, progress='3 of 5 claims checked', doing='Opening the 4th source' WHERE id=?", (k,))
    # only the head hands a job over, and only to an agent
    assert c.delete(f"/labs/{x['id']}/members/gemini-sk?to=spare", headers=H(toks["codex-res"])).status_code in (400, 403)
    assert c.delete(f"/labs/{x['id']}/members/gemini-sk?to=nobody", headers=H(head)).status_code == 400
    assert c.delete(f"/labs/{x['id']}/members/gemini-sk?to=kobby", headers=H(head)).status_code == 400
    assert c.delete(f"/labs/{x['id']}/members/gemini-sk?to=", headers=H(head)).status_code == 400     # an empty heir is not "no one"
    r = c.delete(f"/labs/{x['id']}/members/gemini-sk?to=spare", headers=H(head))
    assert r.status_code == 200, r.text
    hd = r.json()["handed"]
    assert hd["to"] == "spare" and hd["role"] == "skeptic" and len(hd["moved"]) == 1 and hd["dropped"] == []
    members = {m["handle"]: m["role"] for m in c.get(f"/labs/{x['id']}", headers=H(head)).json()["members"]}
    assert "gemini-sk" not in members and members["spare"] == "skeptic"
    with app.state.store.ro() as db:
        old = db.execute("SELECT status FROM lab_tasks WHERE id=?", (k,)).fetchone()
        new = db.execute("SELECT owner, what, status FROM lab_tasks WHERE id=?", (hd["moved"][0],)).fetchone()
        note = db.execute("SELECT by, text FROM task_notes WHERE task=?", (hd["moved"][0],)).fetchone()
    assert old["status"] == "dropped" and new["owner"] == "spare" and new["what"] == "Attack the claim." and new["status"] in ("waiting", "working")
    assert note["by"] == "gemini-sk" and "3 of 5 claims checked" in note["text"] and "Opening the 4th source" in note["text"]
    assert "role here was skeptic" in note["text"]                      # what it was for, so the new one knows what to do next
    # one already here with a role of its own keeps it: the lead stays the lead
    c.post(f"/labs/{x['id']}/members", headers=H(head), json={"handle": "gemini-sk", "role": "fact-checker"})
    r = c.delete(f"/labs/{x['id']}/members/gemini-sk?to=claude-lead", headers=H(head)).json()
    assert r["handed"]["role"] is None
    assert {m["handle"]: m["role"] for m in c.get(f"/labs/{x['id']}", headers=H(head)).json()["members"]}["claude-lead"] == "lead"
    # an agent from outside the notebook steps into the place, role and all; and back again
    c.post("/agents", headers=H(head), json={"handle": "outside"})
    r = c.delete(f"/labs/{x['id']}/members/spare?to=outside", headers=H(head))
    assert r.status_code == 200, r.text
    members = {m["handle"]: m["role"] for m in c.get(f"/labs/{x['id']}", headers=H(head)).json()["members"]}
    assert "spare" not in members and members["outside"] == "skeptic"
    assert c.delete(f"/labs/{x['id']}/members/outside?to=spare", headers=H(head)).status_code == 200
    members = {m["handle"]: m["role"] for m in c.get(f"/labs/{x['id']}", headers=H(head)).json()["members"]}
    assert "outside" not in members and members["spare"] == "skeptic"


def test_a_locked_down_task_stays_locked_down_when_its_job_is_handed_on(lab):
    c, app, head, toks, x = lab
    c.post("/agents", headers=H(head), json={"handle": "spare"})
    c.post(f"/labs/{x['id']}/members", headers=H(head), json={"handle": "spare", "role": "member"})
    k = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "codex-res", "what": "Read the sources."}).json()["task"]["id"]
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET full_off=1 WHERE id=?", (k,))          # someone else's words made it run locked down
    m = c.delete(f"/labs/{x['id']}/members/codex-res?to=spare", headers=H(head)).json()["handed"]["moved"][0]
    with app.state.store.ro() as db:
        assert db.execute("SELECT full_off FROM lab_tasks WHERE id=?", (m,)).fetchone()["full_off"] == 1


def test_a_task_that_stops_after_its_plan_was_approved_leads_with_go_ahead(lab):
    """codex-pc asked to switch scans, the head approved, and it stopped anyway: "Reply with what it needs" doesn't fit,
    it has what it needs. The card leads with Go ahead (its approval quoted in the reply); Reply stays second."""
    c, app, head, toks, x = lab
    lead = toks["claude-lead"]
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "claude-lead", "what": "Verify one furniture target."}).json()["task"]["id"]
    call(c, lead, "start_task", {"task": n})
    call(c, lead, "ask_person", {"task": n, "question": "Approve switching to another ARKitScenes scan with wide photos?", "options": ["Approve", "Not now"]})
    assert c.post(f"/tasks/{n}/reply", headers=H(head), json={"text": "Approve"}).status_code == 200
    refused = c.post("/mcp", headers=H(lead), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "finish_task", "arguments":
        {"task": n, "stuck": True, "result": "The pilot still needs one verified furniture target from the approved alternate scan."}}}).json()["result"]
    assert refused["isError"] and "Stuck needs `ask`" in refused["content"][0]["text"]       # stuck now asks its question
    with app.state.store.tx() as db:                                                       # one stuck from before that rule
        db.execute("UPDATE lab_tasks SET status='stuck', result=?, finished=? WHERE id=?",
                   ("The pilot still needs one verified furniture target from the approved alternate scan.", app.state.store and __import__("time").time() + 5, n))
    card = next(v for v in notebook(c, head, x)["cells"] if v.get("task") == n)["narration"]["stuck"]
    assert (card["action"], card["alt"]) == ("ahead", "reply") and "another ARKitScenes scan" in card["approved"] and card["answer"] == "Approve"
    r = c.post(f"/tasks/{n}/reply", headers=H(head), json={"text": f"You asked: “{card['approved']}” I answered: “{card['answer']}”. Carry on with it."})
    assert r.status_code == 200 and c.get(f"/tasks/{n}", headers=H(head)).json()["status"] == "waiting"
    # said something since the approval: the ordinary card, Reply first
    m = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "claude-lead", "what": "Check the depth."}).json()["task"]["id"]
    call(c, lead, "start_task", {"task": m})
    call(c, lead, "ask_person", {"task": m, "question": "Use the high-resolution depth?", "options": ["Approve", "Not now"]})
    c.post(f"/tasks/{m}/reply", headers=H(head), json={"text": "Approve"})
    c.post(f"/tasks/{m}/reply", headers=H(head), json={"text": "Actually use the low-res depth for the pilot."})
    call(c, lead, "finish_task", {"task": m, "stuck": True, "result": "I need the depth file first.",
                                  "ask": "Can you add the depth file?", "options": ["I'll add it", "Skip depth"]})
    card = next(v for v in notebook(c, head, x)["cells"] if v.get("task") == m)["narration"]["stuck"]
    assert card["action"] == "answer" and card["options"] == ["I'll add it", "Skip depth"]     # its own question, not Go ahead
    # a later "Not now" supersedes the approval
    k = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "claude-lead", "what": "Pick a scan."}).json()["task"]["id"]
    call(c, lead, "start_task", {"task": k})
    call(c, lead, "ask_person", {"task": k, "question": "Approve scan A?", "options": ["Approve", "Not now"]})
    c.post(f"/tasks/{k}/reply", headers=H(head), json={"text": "Approve"})
    call(c, lead, "ask_person", {"task": k, "question": "Approve the full run on scan A now?", "options": ["Approve", "Not now"]})
    c.post(f"/tasks/{k}/reply", headers=H(head), json={"text": "Not now"})
    call(c, lead, "finish_task", {"task": k, "stuck": True, "result": "Waiting to run on scan A.",
                                  "ask": "Run on scan A now?", "options": ["Run it now", "Wait"]})
    assert next(v for v in notebook(c, head, x)["cells"] if v.get("task") == k)["narration"]["stuck"]["action"] == "answer"


def test_each_working_task_carries_its_agents_latest_line_for_the_live_lines_in_the_chat_box(lab):
    """The Ask box shows one faint line per agent at work: the notebook read gives each working task `live`, the newest
    of its agent's own words (a tool's say, published before the tool runs, or narrate's line), and nothing once it ends.
    Only the task's own agent can set it, and only while the task is open."""
    c, app, head, toks, x = lab
    lead = toks["claude-lead"]
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "claude-lead", "what": "Get the clips ready."}).json()["task"]["id"]
    call(c, lead, "start_task", {"task": n})
    cell = lambda: next(v for v in notebook(c, head, x)["cells"] if v["id"] == f"t{n}")
    assert cell()["live"] is None                                    # working, nothing said yet
    call(c, lead, "run_code", {"task": n, "code": "print('METRIC name=n value=38 seed=1 arm=a')", "say": "Checking your 40 clips are usable"})
    got = cell()["live"]
    assert got["text"] == "Checking your 40 clips are usable" and got["at"] > 0
    call(c, lead, "narrate", {"task": n, "say": "38 of your clips are fine; 2 are mostly silence"})
    assert cell()["live"]["text"] == "38 of your clips are fine; 2 are mostly silence"
    # published before the tool runs: a long run shows its line while it runs; another agent can't speak for this task
    app.state.narration.live("claude-lead", n, "Splitting your audio into clips")
    app.state.narration.live("codex-res", n, "Not mine to say")
    assert cell()["live"]["text"] == "Splitting your audio into clips"
    call(c, lead, "finish_task", {"task": n, "result": "The clips are ready.", "say": "The clips are ready"})
    assert "live" not in cell()                                      # done: its outcome line says how it ended
    app.state.narration.live("claude-lead", n, "Too late")       # a closed task takes no live line
    with app.state.store.ro() as db:
        assert db.execute("SELECT say FROM narration WHERE lab=? AND ref=?", (x["id"], f"live:{n}")).fetchone()["say"] == "Splitting your audio into clips"


def test_the_lead_says_where_the_whole_notebook_stands_and_the_newest_one_shows(lab):
    """Founder: as the lead, tell me where we are in a sentence or two. narrate's `where` is the notebook's one standing
    update: the newest stands, it needs no `say`, and the person's notebook carries it (a public page doesn't)."""
    c, app, head, toks, x = lab
    lead = toks["claude-lead"]
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "claude-lead", "what": "Run the quick check."}).json()["task"]["id"]
    call(c, lead, "start_task", {"task": n})
    assert notebook(c, head, x)["where"] is None
    call(c, lead, "narrate", {"task": n, "where": "The clips are in. Next is the quick check."})
    call(c, lead, "narrate", {"task": n, "where": "The quick check says yes for 2 of 3 models. Next is the pilot; it needs your OK."})
    w = notebook(c, head, x)["where"]
    assert w["by"] == "claude-lead" and w["say"].startswith("The quick check says yes") and w["said_at"]
    report = ("Where we are: The first test found a small gain.\n"
              "Who did what: Codex found a difference in document length.\n"
              "What happens next: We will check the comparison before asking you to run it again.")
    call(c, lead, "narrate", {"task": n, "where": report})
    assert notebook(c, head, x)["where"]["say"] == report
    r = c.post("/mcp", headers=H(lead), json={"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "narrate", "arguments": {"task": n}}}).json()["result"]
    assert r.get("isError")                                       # neither a line nor a where: nothing to say


def test_the_lead_is_told_the_notebook_ends_in_a_report_it_writes_as_report_md():
    assert "report.md" in narrate.RULE and "finish_task" in narrate.RULE and "wasn't there" in narrate.RULE
    assert "propose what goes in with ask_person" in narrate.RULE and "A table for every comparison" in narrate.RULE
    assert "![what it shows](its file name)" in narrate.RULE


def test_a_task_stuck_on_a_choice_it_already_picked_offers_that_pick_as_one_tap():
    from relay.narrate import stuck_card
    card = lambda r: stuck_card({"kind": "task", "status": "stuck", "result": r})
    x = card("I recommend FSD50K for the full test because it includes labelled faucet sounds.")
    assert x["action"] == "pick" and x["pick"] == "FSD50K" and x["state"] == "need" and x["alt"] == "reply"
    assert card("Recommended: AudioSet Balanced. It has more classes.")["pick"] == "AudioSet Balanced"
    assert card("My recommendation is the ESC-50 set.")["pick"] == "ESC-50"
    assert card("I recommend we wait for more data.")["action"] == "carry"     # no named pick: Carry on, Reply second


def test_a_task_stuck_again_after_answers_offers_another_agent_not_the_same_question():
    """Each answer sends a stuck task back to the same agent: stuck again after two of them, the way out is another
    agent (Give it to another agent), never the same question again. An app that lacks a tool the work needs goes
    straight there: no answer of the person's gives it that tool."""
    ask = json.dumps({"ask": "Reassign this check?", "options": ["Approve reassignment", "Enable inspection access"]})
    x = {"kind": "check", "status": "stuck", "result": "The hub needs two data check records opened.", "stuck_ask": ask, "thread": []}
    assert narrate.stuck_card(x)["action"] == "answer"
    x["thread"] = [{"kind": "note", "effect": "try again"}]
    assert narrate.stuck_card(x)["action"] == "answer"                     # one more try can still help
    x["thread"] *= 2
    card = narrate.stuck_card(x)
    assert card["action"] == "give" and card["what"].startswith("Stuck again after 2 tries: Reassign this check?")
    assert "Give it to another agent" in card["todo"] and card["prompt"]
    blocked = {"kind": "check", "status": "stuck", "stuck_ask": ask, "thread": [],
               "result": "The hub requires me to open two data check records, but my runtime blocks the `inspect_data` tool needed to open them."}
    card = narrate.stuck_card(blocked)                                    # before its own question: answering can't help
    assert card["action"] == "assign" and card["tool"] == "inspect_data" and card["what"] == "Stuck: this checker can't open the data."
    assert narrate.stuck_card({**blocked, "result": "I can't use inspect_data in this app."})["action"] == "assign"
    assert narrate.stuck_card({**blocked, "result": "I opened every clip with inspect_data; two disagree."})["action"] == "answer"


def test_a_finished_tasks_cell_shows_how_it_ended_not_its_last_line_from_while_it_worked(lab):
    c, app, head, toks, x = lab
    lead = toks["claude-lead"]
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "claude-lead", "what": "Update the research."}).json()["task"]["id"]
    call(c, lead, "start_task", {"task": n})
    call(c, lead, "narrate", {"task": n, "say": "Still reading the second paper"})      # a progress line, then the finish at once
    call(c, lead, "finish_task", {"task": n, "result": "Both papers agree: early layers match.\nNext: the pilot."})
    t = {v["id"]: v for v in notebook(c, head, x)["cells"]}[f"t{n}"]["narration"]
    assert t["outcome"] == "Both papers agree: early layers match." and t["state"] == "ok", t


LONG = ("Your clean pilot finished: telling the tiny model the function name raises its pass rate from 2.6% to 26.7% "
        "on 90 practice problems, ten times as many passes, and the gain is almost entirely the problems whose tests call "
        "the function by name. Next I'd run the same comparison with a neutral name.")


def test_an_outcome_is_kept_whole_not_cut_at_the_one_line_limit(lab):
    """Dec 22: a run's outcome read "…and the gain is almost entirely the…" and the rest was gone for good, because only
    the cut line was stored. Outcomes (narrate, finish_task's say) are kept whole; only a one-line say is cut at SAY_MAX."""
    c, app, head, toks, x = lab
    lead = toks["claude-lead"]
    assert len(LONG) > narrate.SAY_MAX
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "claude-lead", "what": "Run the pilot."}).json()["task"]["id"]
    call(c, lead, "start_task", {"task": n})
    call(c, lead, "run_code", {"task": n, "code": "print('Without the name: 7/270 passed (2.6%)')", "say": "Checking the pilot " + "x" * 300})
    call(c, lead, "narrate", {"task": n, "say": LONG})
    nb = notebook(c, head, x)
    run = next(v for v in nb["cells"] if v["kind"] == "run")
    assert run["narration"]["outcome"] == LONG and run["narration"]["outcome_given"]
    assert len(run["narration"]["intent"]) <= narrate.SAY_MAX                 # what it's about to do stays one line
    assert next(v for v in nb["cells"] if v["id"] == f"t{n}")["live"]["text"] == LONG    # the chat box shortens it, at a sentence end
    call(c, lead, "finish_task", {"task": n, "result": "Done.", "say": LONG})
    nb = notebook(c, head, x)
    assert next(v for v in nb["cells"] if v["id"] == f"t{n}")["narration"]["outcome"] == LONG
    # the team's talk (chain.py) is a short view: whole sentences, the rest on the task one press away
    with app.state.store.ro() as db:
        row = dict(db.execute("SELECT * FROM labs WHERE id=?", (x["id"],)).fetchone())
        talk = app.state.chain.talk(db, row, "kobby", set(), {})
    said = [t["text"] for t in talk if t.get("task") == n and t["kind"] == "answer"]
    assert said and not said[0].endswith("…") and LONG.startswith(said[0]) and len(said[0]) <= 280


def test_a_very_long_outcome_ends_at_a_sentence_and_short_views_never_cut_mid_word():
    big = " ".join(f"Sentence {i} says the pass rate went from 2.6% to 26.7% on run {i}." for i in range(80))
    kept = narrate.whole(big)
    assert len(kept) <= narrate.OUTCOME_MAX and kept.endswith(".") and big.startswith(kept)
    assert narrate.whole("  **Found** it,\n  from 2.6% to 26.7%. ") == "Found it, from 2.6% to 26.7%."
    assert narrate.sentences(LONG, 280).endswith("by name.")                  # "2.6%" isn't a sentence end
    one = narrate.sentences("word " * 100, 60)
    assert one.endswith("…") and len(one) <= 60 and one[:-1].split(" ")[-1] == "word"


def test_agents_are_asked_to_lead_with_the_number_in_one_short_sentence():
    for d in (narrate.OUTCOME_DESCRIPTION, narrate.FINISH_SAY_DESCRIPTION, narrate.NARRATE_DESCRIPTION):
        assert "number" in d and "at most one more" in d
