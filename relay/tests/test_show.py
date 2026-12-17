"""Show: an agent attaches a decision, a plan or a result to its task as blocks the app draws. Every block is checked
against a strict shape (plain text, http(s) links or the lab's own ids, size limits); choices are a question whose press
comes back to that task as the answer; a button's action is one of a short allowlist and happens only on the person's
press, under the rules that already hold; blocks show only where their task shows (a blind step, the shared page)."""
import json

import pytest

from relay import show as S
from relay.tests.test_talk import H, cell, give, hub, mcp  # noqa: F401  (hub is a fixture)


def ok(c, tok, args):
    text, bad = mcp(c, tok, "show", args)
    assert not bad, text
    return text


# ------------------------------------------------------------------ the shape
def test_every_block_type_validates_and_bad_ones_say_what_to_fix():
    good = [{"type": "choices", "prompt": "Which audio model?", "options": [{"label": "Approve", "primary": True}, "Pick another"]},
            {"type": "checklist", "title": "Plan", "items": ["Fetch ESC-50 labels", {"text": "Pick 40 clips", "done": True}]},
            {"type": "table", "columns": ["model", "accuracy"], "rows": [["gemini", 0.81], ["gpt-audio", None]]},
            {"type": "compare", "left": {"title": "Gemini", "items": ["hears audio"]}, "right": {"title": "GPT", "items": ["cheaper"]}},
            {"type": "metric", "label": "Accuracy", "value": 81.2, "unit": "%", "delta": 4.1, "delta_label": "vs baseline", "better": "up"},
            {"type": "chart", "kind": "bar", "series": [{"name": "acc", "points": [["dog", 0.9], ["rain", 0.7]]}]}]
    out = S.validate(good)
    assert [b["type"] for b in out] == ["choices", "checklist", "table", "compare", "metric", "chart"]
    assert out[0]["options"][1] == {"label": "Pick another"} and out[1]["items"][0] == {"text": "Fetch ESC-50 labels", "done": False}
    assert S.validate([{"type": "callout", "tone": "note", "text": "Clips under 1 s are dropped."},
                       {"type": "link", "label": "The run", "to": {"kind": "run", "id": "ex_0123456789"}},
                       {"type": "link", "label": "ESC-50", "to": {"kind": "url", "url": "https://github.com/karolpiczak/ESC-50"}},
                       {"type": "chart", "kind": "line", "series": [{"points": [1, 2, 3]}]}])[3]["series"][0]["points"] == [[0, 1], [1, 2], [2, 3]]
    warn = {"type": "callout", "tone": "warning", "text": "The silence check is broken."}
    with pytest.raises(S.ShowError, match="a warning needs a choices block"):       # a warning says what to do about it
        S.validate([warn])
    assert S.validate([warn, {"type": "choices", "prompt": "What now?", "options": [{"label": "Swap it and keep going", "primary": True},
                                                                                   {"label": "Stop and look with me"}]}])
    for options in [
        ["Swap it and keep going", "Stop and look with me"],
        ["Stop and look with me", {"label": "Swap it and keep going", "primary": True}],
        [{"label": "Swap it and keep going", "primary": True}, "Stop and look with me", "Skip the check"],
    ]:
        with pytest.raises(S.ShowError, match="a warning needs a choices block"):
            S.validate([warn, {"type": "choices", "options": options}])
    bad = [
        ([{"type": "html", "text": "x"}], "type is one of"),
        ([{"type": "callout", "text": "<script>alert(1)</script>"}], "no HTML"),
        ([{"type": "callout", "text": "<img src=x onerror=alert(1)>"}], "no HTML"),
        ([{"type": "link", "label": "x", "to": {"kind": "url", "url": "javascript:alert(1)"}}], "http(s)"),
        ([{"type": "link", "label": "x", "to": {"kind": "url", "url": "https://user:pw@evil.test/"}}], "http(s)"),
        ([{"type": "link", "label": "x", "to": {"kind": "file", "id": "../../etc/passwd"}}], "isn't a file id"),
        ([{"type": "choices", "prompt": "Go?", "options": ["Yes"]}], "2 to 4"),
        ([{"type": "choices", "prompt": "Go?", "options": ["A", "B", "C", "D", "E"]}], "2 to 4"),
        ([{"type": "choices", "prompt": "Go?", "options": [{"label": "Yes", "action": {"kind": "delete_lab"}}, "No"]}], "an action is one of"),
        ([{"type": "choices", "prompt": "Go?", "options": [{"label": "Run", "action": {"kind": "approve_run", "ref": "code_run:3"}}, "No"]}], "proposed run"),
        ([{"type": "metric", "label": "x", "value": float("nan")}], "a number"),
        ([{"type": "table", "columns": ["a", "b"], "rows": [[1]]}], "one per column"),
        ([{"type": "checklist", "items": ["x"], "onclick": "y"}], "no field 'onclick'"),
        ([{"type": "callout", "text": "x" * 601}], "at most 600"),
        ([{"type": "callout", "text": "x"}] * 7, "1 to 6"),
        ([{"type": "chart", "kind": "line", "series": [{"points": [["a", 1]]}]}], "x values are numbers"),
        ([{"type": "choices", "prompt": "a", "options": ["x", "y"]}, {"type": "choices", "prompt": "b", "options": ["x", "y"]}], "one choices block"),
    ]
    for blocks, says in bad:
        with pytest.raises(S.ShowError) as e:
            S.validate(blocks)
        assert says in str(e.value), (blocks, str(e.value))
    with pytest.raises(S.ShowError, match="too big"):
        S.validate([{"type": "table", "columns": ["a"] * 6, "rows": [["y" * 120] * 6] * 20}] * 2)


# ------------------------------------------------------------------ choices: a press is the answer to that task
def test_a_choice_comes_back_to_its_task_as_the_answer_never_a_new_task(hub):
    app, c, t, lab = hub
    n = give(c, t, lab)
    mcp(c, t["codex"], "start_task", {"task": n})
    said = ok(c, t["codex"], {"task": n, "blocking": True, "blocks": [
        {"type": "choices", "prompt": "Use OpenRouter's cheapest audio model for 40 ESC-50 clips, up to $1?",
         "options": [{"label": "Approve", "primary": True, "reply": "Approved: go with the cheapest audio model, up to $1."}, "Use Gemini instead"]},
        {"type": "checklist", "title": "Plan", "items": ["Fetch the ESC-50 labels and 40 clips", "List audio models", "Score each clip"]}]})
    assert "Stop now" in said or "waiting" in said.lower()
    x = cell(c, t, lab, n)
    sh = x["shows"][0]
    assert sh["open"] and sh["ask"] and [b["type"] for b in sh["blocks"]] == ["choices", "checklist"]
    tasks_before = len(c.get(f"/labs/{lab['id']}/notebook", headers=H(t["kobby"])).json()["cells"])
    r = c.post(f"/shows/{sh['id']}/choose", headers=H(t["kobby"]), json={"option": 0})
    assert r.status_code == 200 and r.json()["did"] == "answered" and r.json()["task"] == n, r.text
    x = cell(c, t, lab, n)
    assert x["shows"][0]["chosen"] == 0 and not x["shows"][0]["open"] and x["shows"][0]["chosen_by"] == "kobby"
    answer = [m for m in x["thread"] if m["kind"] == "answer"]
    assert answer and answer[-1]["text"] == "Approved: go with the cheapest audio model, up to $1."
    assert len(c.get(f"/labs/{lab['id']}/notebook", headers=H(t["kobby"])).json()["cells"]) == tasks_before   # no new task
    text, _ = mcp(c, t["codex"], "my_tasks", {})
    assert "Approved: go with the cheapest audio model" in text                             # the agent reads it on its task
    again = c.post(f"/shows/{sh['id']}/choose", headers=H(t["kobby"]), json={"option": 1})
    assert again.status_code == 400 and "answered already" in again.json()["detail"]
    assert c.post(f"/shows/{sh['id']}/choose", headers=H(t["kobby"]), json={"option": 7}).status_code == 422


def test_only_the_tasks_own_agent_shows_and_only_on_an_open_task(hub):
    app, c, t, lab = hub
    n = give(c, t, lab)
    text, bad = mcp(c, t["gemini"], "show", {"task": n, "blocks": [{"type": "callout", "text": "Not mine."}]})
    assert bad and "isn't an open task of yours" in text
    text, bad = mcp(c, t["codex"], "show", {"task": n, "blocks": [{"type": "callout", "text": "<b>bold</b>"}]})
    assert bad and "no HTML" in text
    mcp(c, t["codex"], "start_task", {"task": n})
    ok(c, t["codex"], {"task": n, "blocks": [{"type": "metric", "label": "Clips fetched", "value": 40}]})
    mcp(c, t["codex"], "finish_task", {"task": n, "result": "Fetched 40 clips."})
    text, bad = mcp(c, t["codex"], "show", {"task": n, "blocks": [{"type": "callout", "text": "Late."}]})
    assert bad and "isn't an open task" in text
    assert cell(c, t, lab, n)["shows"][0]["blocks"][0]["value"] == 40               # what it showed stays on its cell


# ------------------------------------------------------------------ actions: an allowlist, on the person's press only
def test_an_approve_button_approves_only_on_the_heads_press_under_the_usual_rules(hub):
    app, c, t, lab = hub
    n = give(c, t, lab)
    mcp(c, t["codex"], "start_task", {"task": n})
    x = c.post("/experiments", headers=H(t["codex"]), json={"lab": lab["id"], "title": "Score the clips", "code": "print(1)"}).json()
    assert x["status"] == "proposed"
    text, bad = mcp(c, t["codex"], "show", {"task": n, "blocks": [{"type": "choices", "prompt": "Run it?", "options": [
        {"label": "Approve", "action": {"kind": "approve_run", "ref": "ex_00000000ff"}}, "Not yet"]}]})
    assert bad and "No run ex_00000000ff in this lab" in text                         # only a run proposed here
    ok(c, t["codex"], {"task": n, "blocks": [{"type": "choices", "prompt": "Run “Score the clips” now?", "options": [
        {"label": "Approve this run", "action": {"kind": "approve_run", "ref": x["id"]}}, "Not yet"]}]})
    assert c.get(f"/experiments/{x['id']}", headers=H(t["kobby"])).json()["status"] == "proposed"   # showing it did nothing
    sid = cell(c, t, lab, n)["shows"][0]["id"]
    r = c.post(f"/shows/{sid}/choose", headers=H(t["zed"]), json={"option": 0})       # not a member: refused, nothing approved
    assert r.status_code in (400, 403, 404)
    assert c.get(f"/experiments/{x['id']}", headers=H(t["kobby"])).json()["status"] == "proposed"
    r = c.post(f"/shows/{sid}/choose", headers=H(t["codex"]), json={"option": 0})     # an agent can't press it
    assert r.status_code == 400 and "person" in r.json()["detail"]
    r = c.post(f"/shows/{sid}/choose", headers=H(t["kobby"]), json={"option": 0})       # the usual rules: no machine yet
    assert r.status_code == 400 and "No computer of yours" in r.json()["detail"]
    assert cell(c, t, lab, n)["shows"][0]["open"]                                     # nothing was answered either
    from relay import sandbox
    app.state.cloud.Box = sandbox.LocalBox
    c.post("/cloud/key", headers=H(t["kobby"]), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"runtime": "cloud"})
    r = c.post(f"/shows/{sid}/choose", headers=H(t["kobby"]), json={"option": 0})
    assert r.status_code == 200 and r.json()["action"] == "approve_run" and r.json()["did"] == "approved the run", r.text
    assert c.get(f"/experiments/{x['id']}", headers=H(t["kobby"])).json()["status"] != "proposed"


def test_a_night_or_a_cell_button_only_tells_the_app_what_to_open(hub):
    app, c, t, lab = hub
    n = give(c, t, lab)
    mcp(c, t["codex"], "start_task", {"task": n})
    ok(c, t["codex"], {"task": n, "blocks": [{"type": "choices", "prompt": "Keep going overnight?", "options": [
        {"label": "Run overnight", "action": {"kind": "run_overnight"}}, {"label": "See the result", "action": {"kind": "open_cell", "ref": str(n)}}]}]})
    sid = cell(c, t, lab, n)["shows"][0]["id"]
    r = c.post(f"/shows/{sid}/choose", headers=H(t["kobby"]), json={"option": 0}).json()
    assert r["then"] == "run_overnight" and r["did"] == "answered"
    with app.state.store.ro() as db:                                                  # no night was started by it
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='campaigns'").fetchone() or \
            not db.execute("SELECT 1 FROM campaigns WHERE lab=?", (lab["id"],)).fetchone()


# ------------------------------------------------------------------ where blocks show
def test_blocks_hide_with_their_task_in_a_blind_step_and_the_shared_page_draws_only_the_plain_ones(hub):
    app, c, t, lab = hub
    c.post(f"/labs/{lab['id']}/step", headers=H(t["kobby"]), json={"to": 1})          # a blind step
    n = give(c, t, lab)
    mcp(c, t["codex"], "start_task", {"task": n})
    ok(c, t["codex"], {"task": n, "blocks": [
        {"type": "metric", "label": "Accuracy & <recall>".replace("<", "(").replace(">", ")"), "value": 0.81},
        {"type": "table", "columns": ["clip"], "rows": [["dog & cat \"quoted\""]]},
        {"type": "choices", "prompt": "Go on?", "options": ["Yes", "No"]}]})
    ama = c.get(f"/labs/{lab['id']}/notebook", headers=H(t["ama"])).json()
    assert not any(x.get("task") == n for x in ama["cells"])                          # ama sees neither the task nor its blocks
    assert "Accuracy" not in json.dumps(ama)
    assert len(cell(c, t, lab, n)["shows"][0]["blocks"]) == 3                         # the head sees them all
    from relay import notebook, readonly
    nb = notebook.build(notebook.parts(app), {"handle": "kobby", "role": "human"}, lab["id"], public=True)
    page_cells = [x for x in nb["cells"] if x.get("task") == n]
    assert not page_cells                                                             # blind on the shared page too
    c.post(f"/labs/{lab['id']}/step", headers=H(t["kobby"]), json={"to": 2})          # the step ended: shown
    nb = notebook.build(notebook.parts(app), {"handle": "kobby", "role": "human"}, lab["id"], public=True)
    x = next(x for x in nb["cells"] if x.get("task") == n)
    assert [b["type"] for b in x["shows"][0]["blocks"]] == ["metric", "table"] and "ask" not in x["shows"][0]
    html = readonly.shows_html(x["shows"])
    assert "dog &amp; cat &quot;quoted&quot;" in html and "Go on?" not in html and "<script" not in html


def test_the_tool_is_offered_everywhere_and_briefings_say_when_to_use_it(hub):
    app, c, t, lab = hub
    from relay import cli, connector, hosted
    assert {"show", "ask_person"} <= set(cli.HELPER_TOOLS) and cli.HELPER_RELEASE >= 12
    assert any(x["name"] == "show" for x in connector.TOOLS) and any(x["name"] == "show" for x in hosted.TOOLS)
    names = {x["name"] for x in c.post("/mcp", headers=H(t["codex"]), json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()["result"]["tools"]}
    assert set(cli.HELPER_TOOLS) <= names                                             # every helper tool exists on the hub
    text, _ = mcp(c, t["codex"], "lab", {"lab": lab["id"]})
    assert "use show for decisions (choices), plans (checklist) and results (metric, table, chart)" in text
