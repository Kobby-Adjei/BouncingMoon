"""An agent that uses all its steps without finishing hands the work on (Dec 11: kimiguy stopped twice at 32 steps on the
same pictures and only a person could move it). On autopilot it goes to another agent now; with autopilot off its card
gives it on in one tap; an agent that ran out of steps on the work isn't picked for it again; it moves at most HOPS_MAX
times, then waits for its person."""
import pytest

from relay import hosted as HO
from relay import narrate
from relay.tests.test_hosted import H, SCRIPT, SEEN, FakeChat, until, lab  # noqa: F401  (fixture)

SLOW: set = set()
BUSY: set = set()
app_ = [None]
STEP = [0]           # agents that never finish: each step reads, none finishes


@pytest.fixture
def three(lab, monkeypatch):
    """kobby's notebook with three agents BouncingMoon runs: glm leads, kimi and grok research."""
    c, app, kobby = lab
    SLOW.clear(); BUSY.clear()
    app_[0] = app
    monkeypatch.setattr(HO, "TURNS_MAX", 3)
    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-ant-the-key-0001"}).json()["saved"]
    for name in ("glm", "kimi", "grok"):
        assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": name}).status_code == 200
        SCRIPT[name] = []
    original = FakeChat.step

    def step(self, on_text, stopping):
        if self.me in BUSY:                      # saves a file now and then: it gets somewhere, and never finishes
            STEP[0] += 1
            with app_[0].state.store.tx() as cx:
                t = cx.execute("SELECT id, lab FROM lab_tasks WHERE owner=? AND status='working' ORDER BY id DESC", (self.me,)).fetchone()
                if t:
                    cx.execute("INSERT INTO lab_files(lab,file,by,at,task) VALUES (?,?,?,?,?)", (t["lab"], f"me_{STEP[0]}", self.me, 1.0, t["id"]))
            return HO.Turn("", [("f", "search_lab", {"query": f"pictures {STEP[0]}"})], "tools", 100, 50)
        if self.me in SLOW:                      # a new search each step: busy, never repeating itself, never done
            STEP[0] += 1
            return HO.Turn("", [("f", "search_lab", {"query": f"pictures {STEP[0]}"})], "tools", 100, 50)
        return HO.Turn("", [("f", "finish_task", {"result": f"Done by {self.me}."})], "tools", 100, 50)
    FakeChat.step = step
    yield c, app, kobby
    FakeChat.step = original


def make_lab(c, kobby, autopilot):
    labx = c.post("/labs", headers=H(kobby), json={"name": "Pictures", "question": "Does a wrong picture mislead?", "method": "ready_standard",
                                                   "members": [{"handle": "glm", "role": "lead"}, {"handle": "kimi", "role": "researcher"},
                                                               {"handle": "grok", "role": "researcher"}]}).json()
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"autopilot": autopilot})
    return labx


def tasks(app, labx):
    with app.state.store.ro() as cx:
        return [dict(r) for r in cx.execute("SELECT * FROM lab_tasks WHERE lab=? ORDER BY id", (labx["id"],))]


def give(c, kobby, labx, to, what):
    return c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": to, "what": what}).json()["task"]["id"]


def notes(app, n):
    with app.state.store.ro() as cx:
        return [dict(r) for r in cx.execute("SELECT * FROM task_notes WHERE task=? ORDER BY id", (n,))]


def test_on_autopilot_work_that_ran_out_of_steps_goes_to_another_agent_and_gets_done(three):
    c, app, kobby = three
    SLOW.add("kimi")
    labx = make_lab(c, kobby, autopilot=True)
    give(c, kobby, labx, "kimi", "Bring the pictures.")
    done = until(lambda: next((t for t in tasks(app, labx) if t["what"] == "Bring the pictures." and t["status"] == "done"), None), 15)
    assert done["owner"] in ("glm", "grok") and done["result"] == f"Done by {done['owner']}."
    assert not any(t["what"] == "Bring the pictures." and t["status"] in ("waiting", "working", "stuck") for t in tasks(app, labx))
    # the move says why, in the notebook's history and on the work that moved
    with app.state.store.ro() as cx:
        said = [r["text"] for r in cx.execute("SELECT text FROM lab_events WHERE lab=?", (labx["id"],))]
    assert any("kimi used all its steps" in s and done["owner"] in s for s in said)
    assert any(x["effect"] == "fallback:steps:kimi:steps" for x in notes(app, done["id"]))


def test_with_autopilot_off_it_stops_once_and_its_card_gives_it_on_in_one_tap(three):
    c, app, kobby = three
    SLOW.add("kimi")
    labx = make_lab(c, kobby, autopilot=False)
    n = give(c, kobby, labx, "kimi", "Bring the pictures.")
    t = until(lambda: next((x for x in tasks(app, labx) if x["id"] == n and x["status"] == "stuck"), None), 15)
    assert t["result"] == "Stopped after 3 steps without finishing."
    hand = [x["effect"] for x in notes(app, n) if (x["effect"] or "").startswith("handto:")]
    assert len(hand) == 1 and hand[0].endswith(":steps") and hand[0].split(":")[1] in ("glm", "grok")
    assert not any(x["owner"] != "kimi" for x in tasks(app, labx) if x["what"] == "Bring the pictures.")   # nothing moved by itself
    # the card: what happened, who can take it, one tap
    nb = c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()
    cell = next(x for x in nb["cells"] if x.get("task") == n)
    card = narrate.stuck_card(cell, nb["lab"])
    to = hand[0].split(":")[1]
    assert card["action"] == "handto" and card["to"] == to and card["todo"] == f"{to} can take it from here." and card["alt"] == "retry"
    assert "steps" in card["prompt"] and "provider" not in card["prompt"]
    # the tap: it goes to that agent with its notes, and gets done
    assert c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": card["prompt"], "to": to}).status_code == 200
    until(lambda: next((x for x in tasks(app, labx) if x["what"] == "Bring the pictures." and x["owner"] == to and x["status"] == "done"), None), 15)


def test_an_agent_that_ran_out_of_steps_on_the_work_isnt_picked_again_and_it_moves_at_most_twice(three):
    c, app, kobby = three
    SLOW.update({"kimi", "glm", "grok"})
    labx = make_lab(c, kobby, autopilot=True)
    give(c, kobby, labx, "kimi", "Bring the pictures.")

    def settled():
        ts = [t for t in tasks(app, labx) if t["what"] == "Bring the pictures."]
        return ts if ts and ts[-1]["status"] == "stuck" else None
    ts = until(settled, 20)
    owners = [t["owner"] for t in ts]
    assert len(owners) == len(set(owners)) == HO.HOPS_MAX + 1 and owners[0] == "kimi"    # each agent once, then it waits
    assert ts[-1]["result"] == "Stopped after 3 steps without finishing."
    assert not any((x["effect"] or "").startswith("handto:") for x in notes(app, ts[-1]["id"]))   # nobody left to offer


def test_a_provider_failure_card_still_says_provider():
    x = {"kind": "task", "status": "stuck", "result": "Claude didn't accept the key.", "thread": [{"kind": "fallback", "effect": "handto:grok", "text": "grok can take it on another provider."}]}
    card = narrate.stuck_card(x, {})
    assert card["action"] == "handto" and card["to"] == "grok" and card["todo"] == "grok can take it on another provider."


def test_a_sign_off_cant_be_checked(three):
    """Found by the chaos test: a check of the head's sign-off was given, and nothing could ever finish it."""
    c, app, kobby = three
    labx = make_lab(c, kobby, autopilot=False)
    with app.state.store.tx() as cx:
        n = app.state.tasks.give(cx, "kobby", labx["id"], "kobby", "Sign off Plan to move on.", kind="signoff")["task"]["id"]
    r = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "glm", "what": "Check this.", "checks": n})
    assert r.status_code == 400 and "sign-off" in r.json()["detail"]


def test_on_autopilot_an_agent_that_got_somewhere_carries_on_itself_twice_then_hands_on(three):
    c, app, kobby = three
    BUSY.add("kimi")
    labx = make_lab(c, kobby, autopilot=True)
    n = give(c, kobby, labx, "kimi", "Bring forty pictures.")
    moved = until(lambda: next((t for t in tasks(app, labx) if t["what"] == "Bring forty pictures." and t["owner"] != "kimi"
                                and t["status"] == "done"), None), 20)
    carried = [x for x in notes(app, n) if (x["effect"] or "").startswith("carry:steps:")]
    assert len(carried) == HO.CARRY_MAX and "Carry on from where you stopped" in carried[0]["text"]
    assert moved["owner"] in ("glm", "grok")                                   # then it went on, its notes with it
    with app.state.store.ro() as cx:
        said = [r["text"] for r in cx.execute("SELECT text FROM lab_events WHERE lab=?", (labx["id"],))]
    assert sum("got somewhere, so it carries on" in x for x in said) == HO.CARRY_MAX


def test_with_autopilot_off_an_agent_that_got_somewhere_offers_try_again_first(three):
    c, app, kobby = three
    BUSY.add("kimi")
    labx = make_lab(c, kobby, autopilot=False)
    n = give(c, kobby, labx, "kimi", "Bring forty pictures.")
    until(lambda: next((x for x in tasks(app, labx) if x["id"] == n and x["status"] == "stuck"), None), 15)
    assert not [x for x in notes(app, n) if (x["effect"] or "").startswith("carry:")]          # nothing goes on by itself
    nb = c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()
    card = narrate.stuck_card(next(x for x in nb["cells"] if x.get("task") == n), nb["lab"])
    assert card["action"] == "retry" and card["alt"] == "handto" and card["to"] in ("glm", "grok") and "got somewhere" in card["todo"]
