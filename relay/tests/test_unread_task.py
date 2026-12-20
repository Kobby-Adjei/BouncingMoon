"""A task its helper woke the app for, and the app never read, is offered again, and then the head sees it (Dec 19,
lab_beddd498f4, task 1379). kobby gave claudebob (the helper myclaudecode, Claude Code on his Mac) a plug audit from the
notebook's Ask box. The helper's poll handed it out and woke Claude Code, whose my_tasks said nothing was its own: the
helper's sign-in command (headersHelper) didn't answer in time on a busy Mac, so Claude Code connected with another
BouncingMoon sign-in it had stored for the same address, and read that agent's empty list. The helper counted the wake
as done, the task stayed unread and nothing offered it again; the notebook showed claudebob idle.

Not the hub's one rule (not_now): with these exact words, full mode on for the agent and a locked-down wake on its plan's
model, every view lists the task alike. Now: the helper's idle poll offers again a task its last wake never read (up to
UNREAD_WAKES_MAX times), then the head's Needs you says so with the faces to give it to; and a wake that names its agent
in the address (/mcp?as=…) is refused when it is signed in as anyone else."""
import time

from relay.tasks import BEFORE_RUN, UNREAD_WAKES_MAX, says_wait_for_run
from relay.tests.test_helpers_in_labs import helper, hub  # noqa: F401  (hub is a fixture)
from relay.tests.test_hosted import H
from relay.tests.test_wake_agrees import agree, mcp

ASK_1379 = ("next one is a plug audit, no training. codex thinks the way back might be the bug: bout was fitted on states "
            "but gets the change blk(x)-x, and bout(0) may already push pythia. use the size-fixed translate-only fits from "
            "the last run, same split, 5 seeds, arms qwen, own, random. 1) sanity: ... 4) strengths -0.1, -0.05, 0, 0.05, "
            "0.1, 0.25, picked on the pick set, scored on all characters (bits per char), not matched words only. no locked "
            "test needed, this is a diagnostic. ill read the code before i approve")


def setup(c, app, kobby):
    cc = helper(c, kobby, "cc", "claude-code")
    other = helper(c, kobby, "kobby-cc", "claude-code")            # another sign-in of his, on the same app
    lab = c.post("/labs", headers=H(kobby), json={"name": "Stitch", "question": "Does a stitched layer help Pythia?",
                                                  "members": [{"handle": "cc", "role": "lead"}]}).json()
    assert c.put("/agents/cc/full", headers=H(kobby), json={"on": True}).json()["full"] is True
    return cc, other, lab


def ask(c, kobby, lab):
    got = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": ASK_1379}).json()
    return got["task"]["id"]


def poll(c, tok, after, idle=True):
    """The helper's poll: idle (a wait) once its app has ended; wait=0 while the app runs."""
    got = c.get("/tasks/mine", params={"after": after, "wait": 0.05 if idle else 0}, headers=H(tok)).json()
    return {t["id"]: t["turn"] for t in got["tasks"]}, got["cursor"]


def woke(c, tok):
    c.put("/agents/me/listener", headers=H(tok), json={"app": "claude-code", "woke": time.time()})


def needs(c, kobby, lab):
    return [p for p in c.get(f"/labs/{lab['id']}", headers=H(kobby)).json()["problems"] if p.get("cause") == "unread"]


def test_the_plug_audit_words_are_one_task_to_do_in_every_view(hub):
    c, app, kobby = hub
    cc, _, lab = setup(c, app, kobby)
    assert not says_wait_for_run(ASK_1379), "“from the last run” and “before i approve” don't say to wait for a run"
    assert BEFORE_RUN.search(ASK_1379)                              # "read the code": only a proposed run waits on it, and none does
    n = ask(c, kobby, lab)
    with app.state.store.ro() as db:
        r = db.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
        assert r["run"] is None and not db.execute("SELECT 1 FROM task_waits WHERE task=?", (n,)).fetchone()
        assert app.state.tasks.full_ok(db, r)                       # marked full; this computer didn't allow it: one locked-down wake
    assert agree(c, cc, model="default") == ([n], [])               # what woke the helper, my_tasks and start_task agree


def test_a_wake_that_never_read_its_task_offers_it_again_then_the_head_sees_it(hub):
    c, app, kobby = hub
    cc, other, lab = setup(c, app, kobby)
    n = ask(c, kobby, lab)
    got, cursor = poll(c, cc, 0)
    assert list(got) == [n]
    turn = got[n]
    for i in range(UNREAD_WAKES_MAX):
        woke(c, cc)                                                 # the helper wakes Claude Code for it ...
        assert poll(c, cc, turn, idle=False)[0] == {}               # (its look while the app runs changes nothing)
        text, data, _ = mcp(c, other, "my_tasks")                   # ... which reads as another sign-in: nothing of cc's
        assert data.get("tasks", []) == [] and "Nothing is yours now" in text
        got, _ = poll(c, cc, turn)                                  # the app ended: its next idle poll offers the task again
        assert list(got) == [n] and got[n] > turn, f"wake {i + 1}: the unread task wasn't offered again"
        turn = got[n]
        assert not needs(c, kobby, lab)                             # still trying by itself: nothing for the head yet
    woke(c, cc)
    assert poll(c, cc, turn)[0] == {}                               # tried enough: no wake after wake
    p = needs(c, kobby, lab)
    assert len(p) == 1 and p[0]["task"] == n and p[0]["kind"] == "quiet" and p[0]["fix"] == "open_task"
    assert "was woken for" in p[0]["text"] and f"{UNREAD_WAKES_MAX + 1} times and never read it" in p[0]["text"]
    with app.state.store.ro() as db:                                # the notebook's activity says each try, then that kobby decides
        said = [e["text"] for e in db.execute("SELECT text FROM lab_events WHERE lab=? AND ref=? ORDER BY id", (lab["id"], str(n)))]
    assert sum("never read it, so BouncingMoon woke it again" in t for t in said) == UNREAD_WAKES_MAX
    assert f"{UNREAD_WAKES_MAX + 1} times and never read it. kobby decides who does it." in said[-1]
    # the head replies: a new turn; the app signed in as cc reads it, and the card is gone
    assert c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": "go ahead with the plug audit"}).status_code == 200
    got, _ = poll(c, cc, turn, idle=False)
    assert list(got) == [n]
    text, data, _ = mcp(c, cc, "my_tasks", model="default")
    assert [t["id"] for t in data["tasks"]] == [n] and f"Task {n} from kobby" in text
    assert not needs(c, kobby, lab)


def test_a_task_the_app_read_is_never_offered_again(hub):
    c, app, kobby = hub
    cc, _, lab = setup(c, app, kobby)
    n = ask(c, kobby, lab)
    got, _ = poll(c, cc, 0)
    woke(c, cc)
    mcp(c, cc, "my_tasks", model="default")                         # read, and left for later (a question, say)
    assert poll(c, cc, got[n])[0] == {}
    with app.state.store.ro() as db:
        assert db.execute("SELECT unread_wakes FROM lab_tasks WHERE id=?", (n,)).fetchone()[0] == 0


def test_a_task_that_cant_start_is_not_offered_again(hub):
    c, app, kobby = hub
    cc, _, lab = setup(c, app, kobby)
    n = ask(c, kobby, lab)
    got, _ = poll(c, cc, 0)
    woke(c, cc)
    c.put(f"/labs/{lab['id']}/paused", headers=H(kobby), json={"paused": True})
    assert poll(c, cc, got[n])[0] == {}                             # stopped: it waits for Go, and my_tasks says so
    text, _, _ = mcp(c, cc, "my_tasks", model="default")
    assert f"task {n} can't start yet" in text


def test_a_wake_that_names_its_agent_refuses_another_sign_in(hub):
    c, app, kobby = hub
    cc, other, lab = setup(c, app, kobby)
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "my_tasks", "arguments": {}}}
    head = {"Accept": "application/json, text/event-stream"}
    r = c.post("/mcp?as=cc", headers={**H(other), **head}, json=body)
    assert r.status_code == 403 and "for @cc, but it is signed in to BouncingMoon as @kobby-cc" in r.json()["error"]["message"]
    assert c.post("/mcp?as=cc", headers={**H(cc), **head}, json=body).status_code == 200
    assert c.post("/mcp", headers={**H(other), **head}, json=body).status_code == 200      # a person's own app: as before


def row(app, n):
    with app.state.store.ro() as db:
        return dict(db.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone())


def said_on(app, lab, n):
    with app.state.store.ro() as db:
        return [e["text"] for e in db.execute("SELECT text FROM lab_events WHERE lab=? AND ref=? ORDER BY id", (lab["id"], str(n)))]


def test_a_check_that_waited_for_its_work_is_woken_when_the_work_finishes(hub):
    """The helper leaves a check of unfinished work out of its poll; meanwhile it wakes its app for a later task, so its
    cursor passes the check's turn. The work's finish gives the check a new turn: it comes on the next poll, as a first
    wake (before, it never came; and the unread rule would have said a wake that never happened went unread)."""
    c, app, kobby = hub
    cc = helper(c, kobby, "cc", "claude-code")
    cx = helper(c, kobby, "cx", "codex")
    lab = c.post("/labs", headers=H(kobby), json={"name": "Stitch", "question": "Does a stitched layer help Pythia?", "members": [
        {"handle": "cc", "role": "lead"}, {"handle": "cx", "role": "member"}]}).json()
    woke(c, cc)
    w = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "cx", "what": "do the work"}).json()["task"]["id"]
    given = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "check it", "checks": w}).json()
    k = given["task"]["id"]
    assert given["said"].endswith(f"It waits for task {w} by cx to finish: cc starts once it does.")   # not "it can start now"
    got, cur = poll(c, cc, 0)
    assert k not in got                                             # it waits for the work, at no cost
    later = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "another thing"}).json()["task"]["id"]
    got, cur = poll(c, cc, cur)
    assert list(got) == [later] and cur > row(app, k)["turn"]       # the cursor is past the check's turn now
    woke(c, cc)
    mcp(c, cc, "my_tasks", model="default")
    assert not mcp(c, cx, "start_task", {"task": w})[2]
    assert not mcp(c, cx, "finish_task", {"task": w, "result": "Done: wrote it up."})[2]
    assert row(app, k)["turn"] > cur                                # the finish made it cc's turn, past the cursor
    got, _ = poll(c, cc, cur, idle=False)                           # even a look while the app runs sees it
    assert list(got) == [k]
    got, _ = poll(c, cc, cur)
    assert list(got) == [k]
    assert not any("never read it" in t for t in said_on(app, lab, k)) and row(app, k)["unread_wakes"] == 0


def test_a_task_no_wake_was_handed_gets_a_new_turn_and_nothing_is_counted(hub):
    """At or below the cursor but never handed out at its turn (it couldn't start then, say): it gets a new turn, and
    nothing says the app was woken for it."""
    c, app, kobby = hub
    cc, _, lab = setup(c, app, kobby)
    n = ask(c, kobby, lab)
    woke(c, cc)
    t = row(app, n)["turn"]
    assert row(app, n)["offered"] is None
    got, _ = poll(c, cc, t)                                         # its cursor is at the task's turn, which no poll handed out
    assert list(got) == [n] and got[n] > t
    assert row(app, n)["offered"] == got[n] and row(app, n)["unread_wakes"] == 0
    assert not any("never read it" in x for x in said_on(app, lab, n))
    woke(c, cc)                                                     # handed out and woken for this time: unread now counts
    got2, _ = poll(c, cc, got[n])
    assert list(got2) == [n] and row(app, n)["unread_wakes"] == 1
    assert sum("never read it" in x for x in said_on(app, lab, n)) == 1


def test_a_cursor_above_every_turn_counts_no_unread_wake(hub):
    """A helper's saved cursor from another database (above every turn this hub gave): nothing it was handed is here."""
    c, app, kobby = hub
    cc, _, lab = setup(c, app, kobby)
    n = ask(c, kobby, lab)
    poll(c, cc, 0)
    woke(c, cc)
    before = row(app, n)
    assert poll(c, cc, 10 ** 6)[0] == {}
    after = row(app, n)
    assert after["unread_wakes"] == 0 and after["turn"] == before["turn"]
    assert not any("never read it" in x for x in said_on(app, lab, n)) and not needs(c, kobby, lab)


def test_the_heads_reply_clears_the_card_and_the_unread_count_starts_again(hub):
    c, app, kobby = hub
    cc, _, lab = setup(c, app, kobby)
    n = ask(c, kobby, lab)
    got, _ = poll(c, cc, 0)
    turn = got[n]
    for _ in range(UNREAD_WAKES_MAX):
        woke(c, cc)
        got, _ = poll(c, cc, turn)
        turn = got[n]
    woke(c, cc)
    assert poll(c, cc, turn)[0] == {} and needs(c, kobby, lab)      # given up: the head sees it
    assert c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": "go"}).status_code == 200
    assert not needs(c, kobby, lab) and row(app, n)["unread_wakes"] == 0       # gone the moment the head replies
    got, cur = poll(c, cc, turn)                                    # the helper wakes the app for the reply ...
    assert list(got) == [n]
    woke(c, cc)
    got, _ = poll(c, cc, cur)                                       # ... which went unread too: offered again, as at first
    assert list(got) == [n] and row(app, n)["unread_wakes"] == 1 and not needs(c, kobby, lab)
