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
        S.validate([{"type": "table", "columns": ["a"] * 6, "rows": [["y" * 120] * 6] * 20}] * 4)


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


# ------------------------------------------------------------------ pictures: a run's own file, a heatmap, a scatter
def png(w=4, h=3) -> bytes:
    import struct
    import zlib
    chunk = lambda k, d: struct.pack(">I", len(d)) + k + d + struct.pack(">I", zlib.crc32(k + d) & 0xffffffff)
    raw = b"".join(b"\0" + bytes([(x * 60 + y * 40) % 256 for x in range(w)]) for y in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def lab_file(c, t, lab_id, name, data, who="kobby"):
    art = c.post("/artifacts", params={"name": name}, content=data, headers=H(t[who])).json()["id"]
    r = c.post(f"/labs/{lab_id}/files", headers=H(t[who]), json={"artifact": art})
    assert r.status_code == 200, r.text
    return next(f["id"] for f in c.get(f"/labs/{lab_id}/files", headers=H(t[who])).json()["files"] if f["name"] == name)


def heat(n_rows=10, n_cols=24, pair=True):
    vals = [[round((r * 7 + k * 3) % 11 / 10, 2) for k in range(n_cols)] for r in range(n_rows)]
    return {"type": "heatmap", "title": "Unit activity for 10 words, layer 6", "rows": [f"w{r}" for r in range(n_rows)],
            "x_label": "units 1–24", "name": "Model A (seed 1)", "values": vals,
            **({"pair": {"name": "Model B (seed 2), reordered", "values": [list(reversed(r)) for r in vals]}} if pair else {}),
            "caption": "Match between the two: 0.81."}


def scat(n=14, before=True):
    pts = [{"label": f"word{i}", "x": i / n, "y": (i * 7 % n) / n, "x2": i / n + 0.02, "y2": (i * 7 % n) / n - 0.02} for i in range(n)]
    return {"type": "scatter", "title": "Word map, layer 6", "name": "Model A", "name2": "Model B, reordered", "points": pts,
            **({"before": {"label": "Before", "points": [{**p, "x2": 1 - p["x"], "y2": p["y"] / 2} for p in pts]}, "after_label": "After reordering"} if before else {}),
            "caption": "Average gap between a word's two places: 0.12 after reordering, 0.94 before."}


def test_heatmap_and_scatter_shapes_are_numbers_only_with_size_limits():
    out = S.validate([heat(), scat()])
    assert out[0]["pair"]["values"][0][0] == out[0]["values"][0][-1] and out[1]["before"]["label"] == "Before"
    assert S.validate([heat(64, 64, pair=False)])[0]["rows"][63] == "w63"                       # one 64 x 64 grid fits
    assert S.validate([{"type": "heatmap", "rows": ["a"], "values": [[1, None]]}])[0]["values"] == [[1, None]]
    assert S.validate([{"type": "scatter", "points": [{"x": 1, "y": 2}]}])[0]["points"] == [{"label": None, "x": 1, "y": 2}]
    assert "heatmap" in S.DESCRIPTION and "scatter" in S.DESCRIPTION and "picture" in S.DESCRIPTION
    assert {"picture", "heatmap", "scatter"} <= set(S.ARGS["properties"]["blocks"]["items"]["properties"]["type"]["enum"])
    bad = [
        ([{"type": "scatter", "points": [{"x": -1e308, "y": 0}, {"x": 1e308, "y": 1}]}], "at most 1e15"),
        ([{"type": "heatmap", "rows": ["a", "b"], "values": [[1, 2], [3]]}], "every row as long"),
        ([{"type": "heatmap", "rows": ["a"], "values": [[1, 2]], "pair": {"values": [[1]]}}], "the same shape as values"),
        ([{"type": "heatmap", "rows": ["a", "b"], "values": [[1]]}], "one list per row label"),
        ([{"type": "heatmap", "rows": ["a"], "values": [["<b>1</b>"]]}], "a number"),
        ([{"type": "heatmap", "rows": ["a"], "values": [[float("inf")]]}], "a number"),
        ([{"type": "heatmap", "rows": ["a"], "values": [[None]]}], "at least one number"),
        ([{"type": "heatmap", "rows": ["a"], "columns": ["x", "y"], "values": [[1]]}], "exactly 1"),
        ([heat(65, 2, pair=False)], "1 to 64"),
        ([heat(2, 65, pair=False)], "1 to 64 numbers"),
        ([heat(64, 64)], "at most 4096 squares"),
        ([{"type": "heatmap", "rows": ["<script>x</script>"], "values": [[1]]}], "no HTML"),
        ([{"type": "heatmap", "rows": ["a"], "values": [[1]], "color": "red"}], "no field 'color'"),
        ([{"type": "scatter", "points": [{"x": 1, "y": 2, "x2": 1, "y2": 2}, {"x": 1, "y": 2}]}], "x2 and y2 on every point or on none"),
        ([{"type": "scatter", "points": [{"x": 1}]}], "y is required"),
        ([{"type": "scatter", "points": [{"x": "1", "y": 2}]}], "a number"),
        ([{"type": "scatter", "points": [{"x": 1, "y": 2}], "name2": "B"}], "names the second set"),
        ([{"type": "scatter", "points": [{"x": 1, "y": 2, "x2": 1, "y2": 1}], "before": {"points": [{"x": 1, "y": 2}]}}], "x2 and y2 on every point"),
        ([{"type": "scatter", "points": [{"x": i, "y": i} for i in range(201)]}], "1 to 200"),
        ([{"type": "scatter", "points": [{"x": 1, "y": 2, "label": "<img src=x>"}]}], "no HTML"),
        ([{"type": "picture", "file": "https://evil.test/a.png", "title": "x"}], "never a URL"),
        ([{"type": "picture", "file": "//evil.test/a.png", "title": "x"}], "never a URL"),
        ([{"type": "picture", "file": "data:image/png;base64,AAAA", "title": "x"}], "never a URL"),
        ([{"type": "picture", "file": "../../etc/passwd", "title": "x"}], "never a URL"),
        ([{"type": "picture", "file": "a.png", "title": "x", "src": "https://evil.test/a.png"}], "no field 'src'"),
        ([{"type": "picture", "file": "a.png"}], "title is required"),
    ]
    for blocks, says in bad:
        with pytest.raises(S.ShowError) as e:
            S.validate(blocks)
        assert says in str(e.value), (blocks, str(e.value))


def test_a_picture_is_one_of_the_labs_own_image_files(hub):
    app, c, t, lab = hub
    n = give(c, t, lab)
    mcp(c, t["codex"], "start_task", {"task": n})
    mid = lab_file(c, t, lab["id"], "layer6.png", png())
    with app.state.store.tx() as db:                        # as a run's output: the run that made it
        db.execute("UPDATE lab_files SET run='ex_0123456789' WHERE file=?", (mid,))
    ok(c, t["codex"], {"task": n, "blocks": [
        {"type": "picture", "file": "out/layer6.png", "title": "Layer 6 before and after reordering", "caption": "Stripes line up."},
        {"type": "picture", "file": mid, "title": "The same, by its id"}, heat(), scat()]})
    blocks = cell(c, t, lab, n)["shows"][0]["blocks"]
    assert [b["type"] for b in blocks] == ["picture", "picture", "heatmap", "scatter"]
    assert blocks[0]["file"] == mid == blocks[1]["file"] and blocks[0]["name"] == "layer6.png" and blocks[0]["run"] == "ex_0123456789" and blocks[0]["at"]
    assert "Picture: Layer 6 before and after reordering (the lab's file layer6.png)" in app.state.show.text(blocks)
    # refused: a file that isn't a picture, another lab's picture, a name the lab doesn't have, a removed file
    doc = lab_file(c, t, lab["id"], "notes.svg", b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>")
    other = c.post("/labs", headers=H(t["kobby"]), json={"name": "Other", "question": "Another question?"}).json()["id"]
    theirs = lab_file(c, t, other, "secret.png", png(5, 5))
    for f, says in ((doc, "isn't a picture the app can draw"), ("notes.svg", "isn't a picture the app can draw"),
                    (theirs, "no file"), ("secret.png", "no file"), ("nothing.png", "no file")):
        text, bad = mcp(c, t["codex"], "show", {"task": n, "blocks": [{"type": "picture", "file": f, "title": "x"}]})
        assert bad and says in text, (f, text)
    gone = lab_file(c, t, lab["id"], "gone.png", png(2, 2))
    with app.state.store.tx() as db:
        db.execute("UPDATE media SET revoked=1 WHERE id=?", (gone,))
    text, bad = mcp(c, t["codex"], "show", {"task": n, "blocks": [{"type": "picture", "file": gone, "title": "x"}]})
    assert bad and "no file" in text
    big = lab_file(c, t, lab["id"], "big.png", png(3, 3))     # every viewer downloads it: over 8 MB is refused
    S.PICTURE_MAX, keep = 50, S.PICTURE_MAX
    try:
        text, bad = mcp(c, t["codex"], "show", {"task": n, "blocks": [{"type": "picture", "file": big, "title": "x"}]})
    finally:
        S.PICTURE_MAX = keep
    assert bad and "Save a smaller figure" in text, text
    # the shared page draws all three, from numbers and a link scoped to the page; nothing an agent wrote is markup
    from relay import notebook, readonly
    nb = notebook.build(notebook.parts(app), {"handle": "kobby", "role": "human"}, lab["id"], public=True)
    x = next(x for x in nb["cells"] if x.get("task") == n)
    page = type("P", (), {"nb": {"files": {mid: {"name": "layer6.png", "page": "/m/tok/original"}}}, "labels": {}, "to": lambda self, r, t=None: t or r})()
    html = readonly.shows_html(x["shows"], page)
    assert "<img class=sb-img src='/m/tok/original'" in html and html.count("<rect") == 480 and "sb-scatter" in html
    assert "“w0”" in html and "Model B, reordered" in html and "<script" not in html and "quiet" in html


def test_the_tool_tells_agents_how_to_show_pictures(hub):
    app, c, t, lab = hub
    tools = c.post("/mcp", headers=H(t["codex"]), json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()["result"]["tools"]
    show = next(x for x in tools if x["name"] == "show")
    assert "{type: picture, file, title, caption?}" in show["description"] and "type: heatmap" in show["description"]
    assert "picture" in show["inputSchema"]["properties"]["blocks"]["items"]["properties"]["type"]["enum"]
    text, _ = mcp(c, t["codex"], "lab", {"lab": lab["id"]})
    assert "a run's picture (picture), a grid of numbers (heatmap) or points on a plane (scatter)" in text



def test_a_start_button_is_answered_by_a_press_on_exactly_its_run(hub):
    """The lab's hanging buttons: an agent asks "Start it on the T4?" with a button that starts run A, and the person
    starts A from its own cell, or declines it there. That press answers the question, and its agent goes on. Only a
    press on that run does: approving another run leaves it, and a run that ended some other way leaves it too (the
    person still answers it), but its button can't start anything, and it doesn't hold the agent from asking again."""
    app, c, t, lab = hub
    from relay import sandbox
    app.state.cloud.Box = sandbox.LocalBox
    c.post("/cloud/key", headers=H(t["kobby"]), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"runtime": "cloud"})

    def run(n, title):
        return c.post("/experiments", headers=H(t["codex"]), json={"lab": lab["id"], "task": n, "title": title, "code": "print(1)"}).json()["id"]

    def asked(title, prompt, n=None):
        if n is None:
            n = give(c, t, lab)
            mcp(c, t["codex"], "start_task", {"task": n})
        eid = run(n, title)
        ok(c, t["codex"], {"task": n, "blocks": [{"type": "choices", "prompt": prompt, "options": [
            {"label": "Start on the T4", "reply": "start it, then compare with the baseline", "action": {"kind": "approve_run", "ref": eid}},
            "Not yet"]}]})
        return n, eid

    def last(n, kind="ask"):
        return [q for q in cell(c, t, lab, n)["thread"] if q["kind"] == kind][-1]

    # started from the run's own cell: answered, its button reads as pressed (wording the old rule didn't know)
    n, eid = asked("Score the clips", "Your earlier yes didn't start it: GPU runs need this button. Start it on the T4?")
    assert c.post(f"/experiments/{eid}/approve", headers=H(t["kobby"]), json={}).status_code == 200
    k = cell(c, t, lab, n)
    assert not k["shows"][0]["open"] and not last(n)["open"] and "Approved" in last(n, "answer")["text"]
    assert k["shows"][0]["chosen"] == 0 and k["shows"][0]["chosen_by"] == "kobby"
    # declined from its cell: answered with that
    n, eid = asked("Score the clips again", "Run this one too?")
    assert c.post(f"/experiments/{eid}/decline", headers=H(t["kobby"])).status_code == 200
    assert not last(n)["open"] and last(n, "answer")["text"].startswith("Declined")
    # its own button: the button's words are the answer, not a stock line
    n, eid = asked("Score the rest", "Start it?")
    sid = cell(c, t, lab, n)["shows"][0]["id"]
    r = c.post(f"/shows/{sid}/choose", headers=H(t["kobby"]), json={"option": 0})
    assert r.status_code == 200 and r.json()["did"] == "approved the run", r.text
    assert last(n, "answer")["text"] == "start it, then compare with the baseline" and not last(n)["open"]
    # approving another run of the same task leaves a question about run A
    n, a = asked("Score set A", "Start set A?")
    b = run(n, "Score set B")
    assert c.post(f"/experiments/{b}/approve", headers=H(t["kobby"]), json={}).status_code == 200
    assert last(n)["open"] and cell(c, t, lab, n)["shows"][0]["open"]
    # a question asked after the press isn't answered by it, even naming that run (at start, tidy looks again)
    m, cid = asked("Score set C", "Start set C?")
    with app.state.store.tx() as db:
        db.execute("UPDATE task_notes SET at=at+100 WHERE task=? AND kind='ask'", (m,))
    assert c.post(f"/experiments/{cid}/approve", headers=H(t["kobby"]), json={}).status_code == 200
    app.state.talk.tidy_run_asks()
    assert last(m)["open"]
    # a button for a run that already ran is refused when shown: it could never start anything
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='failed' WHERE id=?", (cid,))
    text, bad = mcp(c, t["codex"], "show", {"task": m, "blocks": [{"type": "choices", "prompt": "Start it again?", "options": [
        {"label": "Start", "action": {"kind": "approve_run", "ref": cid}}, "Not yet"]}]})
    assert bad and "is failed, not waiting for an OK" in text and "propose the new run" in text, text
    # A ended another way: the question stays for the person, and the agent may ask again
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='failed' WHERE id=?", (a,))
    assert last(n)["open"]
    text, bad = mcp(c, t["codex"], "show", {"task": n, "question": "Set A failed. Start the fixed one?", "blocking": True, "blocks": [
        {"type": "choices", "prompt": "Set A failed. Start the fixed one?", "options": ["Yes", "Not yet"]}]})
    assert not bad, text
