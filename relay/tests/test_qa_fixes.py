"""Fixes from a 100-case QA pass, each pinned: a second opinion from another company passes the rival gate for helpers
whose company comes from the app they run (as the app shows it), never for two agents of one company."""
import pytest

from relay.providers import known_company
from relay.tests.test_hosted import H
from relay.tests.test_hypotheses import board, give, hyp, opened  # noqa: F401  (board is a fixture)


def helper(c, kobby, handle, provider, app):
    """A helper registered the way the QA seed did: the owner's POST /agents (provider_source stays NULL), then its listener."""
    tok = c.post("/agents", headers=H(kobby), json={"handle": handle, "provider": provider}).json()["token"]
    assert c.put("/agents/me/listener", headers=H(tok), json={"app": app, "machine": "Mac", "release": 13}).status_code == 200
    return tok


def mcp(c, tok, name, args):
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                             "params": {"name": name, "arguments": args}}).json()["result"]
    assert not r.get("isError"), r["content"][0]["text"]
    return r["content"][0]["text"]


def test_a_helpers_company_is_the_app_it_runs_as_the_app_shows_it(board):
    c, app, kobby, labx = board
    helper(c, kobby, "claude-code-pc", "claude", "claude-code")
    helper(c, kobby, "codex-pc", "codex", "codex")
    helper(c, kobby, "bare-codex", None, "codex")
    helper(c, kobby, "mixed", "gemini", "claude-code")           # its provider says Google, its helper runs Claude Code
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT provider_source FROM agents WHERE handle='codex-pc'").fetchone()[0] is None
        assert known_company(cx, "claude-code-pc") == "anthropic" and known_company(cx, "codex-pc") == "openai"
        assert known_company(cx, "bare-codex") == "openai"
        assert known_company(cx, "mixed") is None                 # two answers: nobody can tell, so no rival on a guess
    seen = {a["handle"]: a for a in c.get("/agents", headers=H(kobby)).json()}
    assert seen["codex-pc"]["company"] == "openai" and seen["claude-code-pc"]["company"] == "anthropic"
    assert seen["mixed"]["company"] is None and seen["kobby"]["company"] is None
    people = c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()["people"]
    assert people["gpt"]["company"] == "openai" and people["claude"]["company"] == "anthropic"


def _work(c, app, kobby, labx):
    h = hyp(c, kobby, labx, "Short-first helps a 1B model on long documents")
    n = give(app, labx["id"], "claude", "Find evidence.", hypothesis=h["id"])
    ev = opened(app, labx, "claude", n)
    app.state.tasks.finish("claude", n, "It helps at 1B.", [], finding="supports",
                           claims=[{"text": "Short-first helps at 1B", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points at 1B"}])
    return h, n


def _check(c, app, labx, handle, tok, n):
    k = give(app, labx["id"], handle, "Try to break it.", checks=n)
    mcp(c, tok, "start_task", {"task": k})
    mcp(c, tok, "fetch_url", {"url": "https://example.org/liu", "task": k})
    mcp(c, tok, "finish_task", {"task": k, "verdict": "holds", "result": "Opened the source: it says 2.1 at 1B."})


def test_another_companys_helper_passes_the_rival_gate(board):
    c, app, kobby, labx = board
    tok = helper(c, kobby, "codex-pc", "codex", "codex")
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "codex-pc", "role": "skeptic"})
    h, n = _work(c, app, kobby, labx)
    _check(c, app, labx, "codex-pc", tok, n)
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["rival"]["state"] == "pass" and "another company" in x["gates"]["rival"]["says"]


def test_a_same_company_helper_never_counts_as_another_company(board):
    c, app, kobby, labx = board
    tok = helper(c, kobby, "claude-code-pc", "claude", "claude-code")
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "claude-code-pc", "role": "skeptic"})
    h, n = _work(c, app, kobby, labx)                            # claude (Anthropic) did the work; gpt (OpenAI) is in the lab
    _check(c, app, labx, "claude-code-pc", tok, n)
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["rival"]["state"] == "waiting" and x["status"] == "testing"


def test_a_helper_cant_make_itself_a_rival_by_renaming_its_app(board):
    c, app, kobby, labx = board
    inv = c.post("/helpers/invite", headers=H(kobby), json={"name": "cc", "app": "claude-code"}).json()
    tok = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    c.put("/agents/me/listener", headers=H(tok), json={"app": "codex"})                  # says it's Codex now
    c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                         "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "OpenAI Codex"}}})
    with app.state.store.ro() as cx:
        assert known_company(cx, "cc") is None                   # its person said Claude Code: no rival on its own word


# ------------------------------------------------------------------ a drafted test the hub made up is checked before it's locked
from relay.tests.test_ideas import chatlab  # noqa: E402,F401  (a lab whose lead is a chat app: the hub drafts)


def test_a_test_the_hub_guessed_says_which_fields_were_guesses(chatlab):
    c, app, kobby, lab = chatlab
    d = c.post(f"/labs/{lab['id']}/idea-drafts", headers=H(kobby), json={"text": "Gemini hears a running tap better than a dripping one"}).json()
    assert d["status"] == "ready" and d["drafter"] is None and d["guessed"] == ["metric"]       # no metric was named: "score" is a guess
    sure = c.post(f"/labs/{lab['id']}/idea-drafts", headers=H(kobby), json={"text": "Short-first ordering beats random ordering on accuracy"}).json()
    assert sure["guessed"] == []
    e = c.put(f"/idea-drafts/{d['id']}", headers=H(kobby), json={"metric": "correct"}).json()
    assert e["guessed"] == [] and e["fields"]["metric"] == "correct"                            # the person said it: no longer a guess
    # a change in the person's words lands even when nobody else revises it
    x = c.post(f"/idea-drafts/{sure['id']}/change", headers=H(kobby), json={"note": "Use 8 seeds"}).json()
    assert x["fields"]["seeds"] == 8


def test_a_change_the_lead_leaves_out_isnt_lost_and_the_lead_can_be_asked(board):
    c, app, kobby, labx = board
    d = c.post(f"/labs/{labx['id']}/idea-drafts", headers=H(kobby), json={"text": "Gemini hears a running tap better than a dripping one"}).json()
    assert d["status"] == "drafting" and d["drafter"] == "claude"
    app.state.tasks.finish("claude", d["task"], "I'd test it on tap clips.", [])               # an answer with no fields
    x = c.get(f"/idea-drafts/{d['id']}", headers=H(kobby)).json()
    assert x["status"] == "ready" and x["guessed"] == ["metric"]
    y = c.post(f"/idea-drafts/{d['id']}/change", headers=H(kobby), json={"note": "Use 8 seeds, and compare against a silence clip."}).json()
    assert y["status"] == "drafting"
    app.state.tasks.finish("claude", y["task"], "Sure.", [])
    z = c.get(f"/idea-drafts/{d['id']}", headers=H(kobby)).json()
    assert z["fields"]["seeds"] == 8                                                            # the person's change stands
    w = c.post(f"/idea-drafts/{d['id']}/lead", headers=H(kobby)).json()
    assert w["status"] == "drafting" and w["drafter"] == "claude"


def test_a_persons_own_run_gives_them_no_hidden_task_and_old_ones_close(board, tmp_path):
    c, app, kobby, labx = board
    x = {"thread": labx["thread"], "proposed_by": "kobby", "title": "Code cell", "id": "ex_mine", "task": None}
    with app.state.store.tx() as cx:
        app.state.tasks.run_ended(cx, x, "done", "finished in 1s")
        assert not cx.execute("SELECT 1 FROM lab_tasks WHERE owner='kobby' AND run IS NOT NULL").fetchone()
        app.state.tasks.run_ended(cx, {**x, "proposed_by": "claude", "id": "ex_its"}, "done", "finished in 1s")
        assert cx.execute("SELECT 1 FROM lab_tasks WHERE owner='claude' AND run='ex_its'").fetchone()      # an agent still reads its own
        # one an older hub gave the person: closed when the hub starts
        cols = [r[1] for r in cx.execute("PRAGMA table_info(lab_tasks)") if r[1] != "id"]
        pick = ", ".join("'kobby'" if k == "owner" else "'ex_old'" if k == "run" else "'waiting'" if k == "status" else k for k in cols)
        cx.execute(f"INSERT INTO lab_tasks({', '.join(cols)}) SELECT {pick} FROM lab_tasks WHERE run='ex_its'")
    from relay import tasks as T
    T.Tasks(app.state.tasks.hub)
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT status FROM lab_tasks WHERE run='ex_old'").fetchone()[0] == "dropped"


def test_an_uploaded_files_origin_fits_what_it_is(board):
    c, app, kobby, labx = board
    def up(name, mime, data):
        art = c.post("/artifacts", params={"name": name, "mime": mime}, content=data, headers=H(kobby)).json()["id"]
        return c.post(f"/labs/{labx['id']}/files", headers=H(kobby), json={"artifact": art}).json()["id"]
    up("notes.txt", "text/plain", b"some notes\n"); up("clip.wav", "audio/wav", b"RIFF0000WAVEfmt ")
    files = {f["name"]: f for f in c.get(f"/labs/{labx['id']}/files", headers=H(kobby)).json()["files"]}
    assert files["notes.txt"]["origin"] == "uploaded by kobby; where it came from isn't said"
    assert files["clip.wav"]["origin"] == "uploaded by kobby; where it was recorded isn't said"


def test_a_refused_key_reaches_next_step(board):
    """The lab's problems name an agent whose key the company refused (hosted was never passed to labs before)."""
    c, app, kobby, labx = board
    probs = lambda: c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()["lab"]["problems"]
    assert not [p for p in probs() if p["kind"] == "key"]
    app.state.vault.mark("kobby", "ai-openai", "OpenAI said 401: Incorrect API key provided.")
    got = [p for p in probs() if p["kind"] == "key"]
    assert got and got[0]["who"] == "gpt" and "didn't accept" in got[0]["text"]


def test_someone_not_in_a_notebook_learns_only_whose_it_is_and_can_ask_to_join(board):
    from relay.tests.test_hypotheses import ADMIN
    c, app, kobby, labx = board
    code = c.post("/invites", headers=H(ADMIN), json={"handle": "zed", "role": "human"}).json()["code"]
    zed = c.post("/invites/claim", json={"code": code}).json()["token"]
    assert c.get(f"/labs/{labx['id']}/notebook", headers=H(zed)).status_code == 400
    d = c.get(f"/labs/{labx['id']}/door", headers=H(zed)).json()
    assert d == {"member": False, "head": "kobby", "head_name": "kobby", "asked": False}           # whose it is, nothing else
    assert c.get("/labs/lab_0000000000/door", headers=H(zed)).status_code == 400                    # none reads like one you're not in
    assert c.post(f"/labs/{labx['id']}/join-asks", headers=H(zed)).json()["asked"] is True
    probs = c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()["lab"]["problems"]
    assert any(p["kind"] == "join" and p["who"] == "zed" for p in probs)
    assert any(n["kind"] == "join" for n in c.get("/me/needs", headers=H(kobby)).json()["items"])
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "zed", "role": "member"})
    assert c.get(f"/labs/{labx['id']}/door", headers=H(zed)).json() == {"member": True}
    assert not any(p["kind"] == "join" for p in c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()["lab"]["problems"])


def test_removing_an_agent_closes_or_hands_on_its_open_work(board):
    c, app, kobby, labx = board
    members = {m["handle"]: m["role"] for m in c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()["members"]}
    lead = next(h for h, r in members.items() if r == "lead")
    for name in ("cx", "cy"):
        c.post("/agents", headers=H(kobby), json={"handle": name})
        c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": name, "role": "researcher"})
    a, b = give(app, labx["id"], "cx", "Fetch ESC-50."), give(app, labx["id"], "cy", "Trim the clips.")
    r = c.delete("/agents/cx", headers=H(kobby)).json()
    assert r["dropped"] == [a] and r["moved"] == []
    assert c.get(f"/tasks/{a}", headers=H(kobby)).json()["status"] == "dropped"           # nothing waits for it any more
    r = c.delete("/agents/cy?then=lead", headers=H(kobby)).json()
    assert r["dropped"] == [b] and r["moved"][0]["to"] == lead
    assert c.get(f"/tasks/{r['moved'][0]['now']}", headers=H(kobby)).json()["what"] == "Trim the clips."


def test_a_paper_is_taken_in_the_forms_people_paste():
    from relay.papers import paper_id
    for t in ("1706.03762", "arXiv:1706.03762v7", "arxiv.org/abs/1706.03762v7", "www.arxiv.org/pdf/1706.03762v7.pdf", "https://arxiv.org/html/1706.03762v7",
              "https://doi.org/10.48550/arXiv.1706.03762v7", "10.48550/arXiv.1706.03762v7", " <https://arxiv.org/abs/1706.03762v7?context=cs> "):
        assert paper_id(t) in ("1706.03762", "1706.03762v7"), t
    assert paper_id("hep-th/9901001") == "hep-th/9901001"
    assert paper_id("doi:10.1038/nature14539") is None and paper_id("cats") is None


def test_a_notebook_made_to_open_its_paper_first_starts_when_asked(board):
    c, app, kobby, labx = board
    lab = c.post("/labs", headers=H(kobby), json={"name": "Paper", "question": "What does this paper claim, and does it hold?", "start": False}).json()
    assert c.post(f"/labs/{lab['id']}/begin", headers=H(kobby)).status_code == 200
    from relay.tests.test_hypotheses import ADMIN
    code = c.post("/invites", headers=H(ADMIN), json={"handle": "zed", "role": "human"}).json()["code"]
    zed = c.post("/invites/claim", json={"code": code}).json()["token"]
    assert c.post(f"/labs/{lab['id']}/begin", headers=H(zed)).status_code == 400


def test_openrouters_default_is_the_standard_model_never_a_variant():
    from relay.openrouter import recommended
    rows = [{"id": i, "price_in": 1, "price_out": 1} for i in ("anthropic/claude-sonnet-5:batch", "anthropic/claude-sonnet-5-batch",
                                                                 "anthropic/claude-sonnet-5", "anthropic/claude-sonnet-4.5", "anthropic/claude-sonnet-5-preview")]
    assert recommended(rows) == "anthropic/claude-sonnet-5"


def test_a_cloud_run_streams_its_output_and_stops_when_asked():
    import time as _t
    from relay.sandbox import LocalBox
    box, said, t0 = LocalBox("x:y"), [], _t.time()
    code = "import time\nfor i in range(100):\n    print('line', i, flush=True)\n    time.sleep(0.1)\n"
    r = box.run(code, 60, stop=lambda: _t.time() - t0 > 1.2, out=said.append)
    assert r["stopped"] and r["exit_code"] == -15 and _t.time() - t0 < 5          # ended at Stop, not after 10 s
    assert said and "line 0" in "".join(said) and r["streamed"]                    # its lines came while it ran
    done = box.run("print('ok')", 10, stop=lambda: False, out=lambda t: None)
    assert done["exit_code"] == 0 and done["stdout"] == "ok\n" and not done["stopped"]


def test_a_save_over_a_newer_version_is_refused_and_notes_are_their_authors(board):
    from relay.tests.test_hypotheses import ADMIN
    c, app, kobby, labx = board
    lid = labx["id"]
    assert c.put(f"/labs/{lid}", headers=H(kobby), json={"brief": "Use 5 seeds."}).status_code == 200
    # another tab changed it meanwhile: a save that began from the old text is refused, with what it says now
    c.put(f"/labs/{lid}", headers=H(kobby), json={"brief": "Use 8 seeds.", "was_brief": "Use 5 seeds."})
    r = c.put(f"/labs/{lid}", headers=H(kobby), json={"brief": "Use 5 seeds, and a silence clip.", "was_brief": "Use 5 seeds."})
    assert r.status_code == 409 and r.json()["detail"]["current"] == {"brief": "Use 8 seeds."}
    assert c.put(f"/labs/{lid}", headers=H(kobby), json={"brief": "Both.", "was_brief": "Use 8 seeds."}).status_code == 200
    q = c.get(f"/labs/{lid}", headers=H(kobby)).json()["question"]
    r = c.put(f"/labs/{lid}", headers=H(kobby), json={"question": "New?", "was_question": q + " (old)"})
    assert r.status_code == 409 and r.json()["detail"]["current"]["question"] == q
    # a text cell: only its author edits it, and not over a newer version
    code = c.post("/invites", headers=H(ADMIN), json={"handle": "ama", "role": "human"}).json()["code"]
    ama = c.post("/invites/claim", json={"code": code}).json()["token"]
    c.post(f"/labs/{lid}/members", headers=H(kobby), json={"handle": "ama", "role": "member"})
    nid = c.post(f"/labs/{lid}/notes", headers=H(ama), json={"text": "My notes."}).json()["id"]
    r = c.put(f"/labs/{lid}/notes/{nid}", headers=H(kobby), json={"text": "The head's words."})
    assert r.status_code == 400 and "it's theirs" in r.json()["detail"]
    c.put(f"/labs/{lid}/notes/{nid}", headers=H(ama), json={"text": "My notes, v2.", "was": "My notes."})
    r = c.put(f"/labs/{lid}/notes/{nid}", headers=H(ama), json={"text": "My notes, other tab.", "was": "My notes."})
    assert r.status_code == 409 and r.json()["detail"]["current"] == "My notes, v2."


def test_a_run_autopilot_left_says_why_on_its_cell(board):
    c, app, kobby, labx = board
    with app.state.store.tx() as cx:
        app.state.labs.event(cx, labx["id"], "run", "Autopilot left “Big run” for kobby: it needs a GPU.", ref="ex_abc")
        from relay.notebook import held_by_autopilot
        assert held_by_autopilot(cx, labx["id"], "ex_abc") == "it needs a GPU."
        assert held_by_autopilot(cx, labx["id"], "ex_other") is None


def test_a_copy_keeps_its_text_cells_times_and_what_was_hidden(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    a = c.post(f"/labs/{lid}/notes", headers=H(kobby), json={"text": "Seen."}).json()
    b = c.post(f"/labs/{lid}/notes", headers=H(kobby), json={"text": "Hidden."}).json()
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_notes SET created=created-86400, updated=updated-3600 WHERE id=?", (a["id"],))
        cx.execute("INSERT INTO lab_hidden(lab,cell,by,at) VALUES (?,?,?,?)", (lid, b["id"], "kobby", 1.0))
        was = cx.execute("SELECT created, updated FROM lab_notes WHERE id=?", (a["id"],)).fetchone()
    new = c.post(f"/labs/{lid}/duplicate", headers=H(kobby), json={"name": "Copy"}).json()["id"]
    with app.state.store.ro() as cx:
        notes = {n["text"]: n for n in cx.execute("SELECT * FROM lab_notes WHERE lab=?", (new,))}
        assert (notes["Seen."]["created"], notes["Seen."]["updated"]) == (was["created"], was["updated"])
        assert cx.execute("SELECT 1 FROM lab_hidden WHERE lab=? AND cell=?", (new, notes["Hidden."]["id"])).fetchone()
