"""Autopilot off: nothing moves without the person (relay/loop.py). A task one agent hands another waits for the head's OK
and costs nothing until then; a step's first task waits for Go; a task the person gives goes at once; Pause stops all of
it and Resume lets it carry on; autopilot on, everything goes as before."""
import time

import pytest
from fastapi.testclient import TestClient

from relay import hosted as HO
from relay.hub import create_app
from relay.tests.test_hosted import SCRIPT, SEEN, FakeChat, H, until

ADMIN = "loop-admin"


@pytest.fixture
def hub(tmp_path):
    SCRIPT.clear(); SEEN.clear()
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False,
                     hosted_chats={"claude": FakeChat, "openai": FakeChat, "gemini": FakeChat, "grok": FakeChat},
                     cloud_box=__import__("relay.sandbox", fromlist=["LocalBox"]).LocalBox)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    for prov, key in (("claude", "sk-ant-real-secret-123"), ("openai", "sk-openai-test-123")):
        assert c.post("/hosted/keys", headers=H(kobby), json={"provider": prov, "key": key}).json()["saved"]
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude"})
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "openai", "name": "muse"})
    return c, app, kobby


def lab_of(c, kobby, **kw):
    return c.post("/labs", headers=H(kobby), json={"name": "Taps", "question": "Can models hear tap water?", "method": "ready_standard",
                                                   "members": [{"handle": "claude", "role": "lead"}, {"handle": "muse", "role": "researcher"}],
                                                   **kw}).json()


def task(c, kobby, n):
    return c.get(f"/tasks/{n}", headers=H(kobby)).json()


def handed(c, kobby, lab):
    """kobby gives claude a task; claude hands muse a check, then finishes. Returns (claude's task, muse's task)."""
    SCRIPT["claude"] = [{"calls": [("a", "give_task", {"to": "muse", "what": "Check the clips are usable.", "say": "Asking muse to check your clips"})]},
                        {"calls": [("b", "finish_task", {"result": "Handed the check to muse."})]}]
    SCRIPT["muse"] = [{"calls": [("c", "finish_task", {"result": "All 6 clips are usable."})]}]
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Get the clips ready."}).json()["task"]["id"]
    until(lambda: task(c, kobby, n)["status"] == "done")                      # a task the person gives goes straight away
    work = c.get(f"/labs/{lab['id']}/work", headers=H(kobby)).json()["tasks"]
    m = next(t for t in work if t["owner"] == "muse")
    return n, m["id"]


def test_a_hand_off_waits_for_the_persons_ok_and_costs_nothing_until_then(hub):
    c, app, kobby = hub
    lab = lab_of(c, kobby)
    n, m = handed(c, kobby, lab)
    time.sleep(0.6)
    t = task(c, kobby, m)
    assert t["status"] == "waiting" and t["held"] == "handoff" and t["giver"] == "claude"
    assert t["cost"] == 0 and t["tokens_in"] == 0 and "muse" not in SEEN                  # never started: $0
    spent = c.get(f"/labs/{lab['id']}", headers=H(kobby)).json()["spent"]
    assert spent == pytest.approx(task(c, kobby, n)["cost"], abs=1e-4)                   # only what the person asked for
    nb = c.get(f"/labs/{lab['id']}/notebook", headers=H(kobby)).json()
    cell = next(x for x in nb["cells"] if x.get("task") == m)
    assert cell["hold"] == "handoff" and cell["narration"]["state"] == "need" and cell["narration"]["outcome"] == "Waits for your OK to start"
    # the agent can't start it either, however it's asked
    with app.state.store.ro() as db:
        assert app.state.loop.hub.tasks.runs_on(db, db.execute("SELECT * FROM lab_tasks WHERE id=?", (m,)).fetchone(), None).startswith(f"Task {m} waits for kobby's OK")
    with pytest.raises(Exception, match="waits for kobby's OK"):
        app.state.loop.hub.tasks.start("muse", m)
    # an agent can't OK it; the head can
    assert c.post(f"/tasks/{m}/ok", headers=H(kobby), json={}).json()["ok"] == [m]
    done = until(lambda: (lambda x: x if x["status"] == "done" else None)(task(c, kobby, m)))
    assert done["result"].startswith("All 6 clips") and done["cost"] > 0 and done["held"] is None


def test_not_now_takes_a_hand_off_back_and_ok_the_rest_goes_for_the_whole_step(hub):
    c, app, kobby = hub
    lab = lab_of(c, kobby)
    SCRIPT["claude"] = [{"calls": [("a", "give_task", {"to": "muse", "what": "Check clip 1."}), ("b", "give_task", {"to": "muse", "what": "Check clip 2."}),
                                   ("c", "give_task", {"to": "muse", "what": "Check clip 3."})]},
                        {"calls": [("d", "finish_task", {"result": "Three checks handed out."})]}]
    SCRIPT["muse"] = [{"calls": [("e", "finish_task", {"result": "Fine."})]}] * 3
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Hand out the checks."}).json()["task"]["id"]
    until(lambda: task(c, kobby, n)["status"] == "done")
    held = [t["id"] for t in c.get(f"/labs/{lab['id']}/work", headers=H(kobby)).json()["tasks"] if t["owner"] == "muse"]
    assert len(held) == 3 and all(task(c, kobby, k)["held"] == "handoff" for k in held)
    assert c.post(f"/tasks/{held[0]}/not-now", headers=H(kobby)).json()["dropped"] == held[0]
    assert task(c, kobby, held[0])["status"] == "dropped"
    got = c.post(f"/tasks/{held[1]}/ok", headers=H(kobby), json={"rest": True}).json()
    assert got["ok"] == held[1:] and got["said"] == "OK'd 2 tasks"
    until(lambda: all(task(c, kobby, k)["status"] == "done" for k in held[1:]))


def test_each_step_starts_with_the_person(hub):
    c, app, kobby = hub
    SCRIPT["claude"] = [{"calls": [("a", "finish_task", {"result": "Planned."})]}] * 4
    m = c.post("/methods", headers=H(kobby), json={"name": "Three", "steps": [{"name": "Plan"}, {"name": "Pilot run"}, {"name": "Check"}]}).json()
    lab = lab_of(c, kobby, start=True, method=m["id"])                                           # started by kobby: its first step goes now
    first = until(lambda: [t for t in c.get(f"/labs/{lab['id']}/work", headers=H(kobby)).json()["tasks"] if t["owner"] == "claude"])
    assert first[0]["held"] is None
    until(lambda: task(c, kobby, first[0]["id"])["status"] == "done")
    moved = app.state.labs.move({"handle": "claude", "role": "agent"}, lab["id"], 1)
    assert moved["step"] == 1
    kick = until(lambda: [t for t in c.get(f"/labs/{lab['id']}/work", headers=H(kobby)).json()["tasks"] if t["step"] == 1 and t["owner"] == "claude"])
    time.sleep(0.4)
    k = task(c, kobby, kick[0]["id"])
    assert k["held"] == "step" and k["status"] == "waiting" and k["cost"] == 0
    nb = c.get(f"/labs/{lab['id']}/notebook", headers=H(kobby)).json()
    assert next(x for x in nb["cells"] if x.get("task") == k["id"])["hold"] == "step"
    # Change it: the head rewords it while it waits; it still waits for Go
    assert c.put(f"/tasks/{k['id']}", headers=H(kobby), json={"what": "Write the pilot code only."}).status_code == 200
    assert task(c, kobby, k["id"])["what"] == "Write the pilot code only." and task(c, kobby, k["id"])["held"] == "step"
    c.post(f"/tasks/{k['id']}/ok", headers=H(kobby), json={})
    until(lambda: task(c, kobby, k["id"])["status"] == "done")
    # a person who moves it on starts the step themselves: nothing to OK
    app.state.labs.move({"handle": "kobby", "role": "human"}, lab["id"], 2)
    two = until(lambda: [t for t in c.get(f"/labs/{lab['id']}/work", headers=H(kobby)).json()["tasks"] if t["step"] == 2 and t["owner"] == "claude"])
    assert two[0]["held"] is None


def test_pause_stops_everything_and_resume_carries_on(hub):
    c, app, kobby = hub
    lab = lab_of(c, kobby, start=False)
    assert c.put(f"/labs/{lab['id']}/paused", headers=H(kobby), json={"paused": True}).json()["paused"] is True
    assert c.get(f"/labs/{lab['id']}", headers=H(kobby)).json()["paused"] is True
    SCRIPT["claude"] = [{"calls": [("a", "finish_task", {"result": "Done after the pause."})]}]
    given = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Find two papers."}).json()
    assert "paused" in given["said"]
    n = given["task"]["id"]
    time.sleep(0.6)
    assert task(c, kobby, n)["status"] == "waiting" and task(c, kobby, n)["cost"] == 0 and "claude" not in SEEN
    assert c.post(f"/tasks/{n}/run", headers=H(kobby)).status_code in (200, 400)    # "Run it now" doesn't get round it
    time.sleep(0.3)
    assert "claude" not in SEEN
    assert c.put(f"/labs/{lab['id']}/paused", headers=H(kobby), json={"paused": False}).json()["said"] == "Resumed"
    until(lambda: task(c, kobby, n)["status"] == "done")


def test_a_working_agent_stops_at_its_next_turn_when_paused(hub):
    c, app, kobby = hub
    lab = lab_of(c, kobby, start=False)
    SCRIPT["claude"] = [{"text": "Reading.", "wait": True, "calls": [("a", "search_lab", {"query": "taps"})]},
                        {"calls": [("b", "finish_task", {"result": "Finished."})]}]
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Read up."}).json()["task"]["id"]
    until(lambda: task(c, kobby, n)["status"] == "working")
    c.put(f"/labs/{lab['id']}/paused", headers=H(kobby), json={"paused": True})
    c.post(f"/tasks/{n}/stop", headers=H(kobby))                                  # (ends the fake's long turn sooner)
    t = until(lambda: (lambda x: x if x["status"] in ("waiting", "stuck") else None)(task(c, kobby, n)))
    assert t["status"] in ("waiting", "stuck")


def test_only_the_head_says_what_goes_ahead(hub):
    c, app, kobby = hub
    lab = lab_of(c, kobby)
    n, m = handed(c, kobby, lab)
    from relay.loop import LoopError
    with pytest.raises(LoopError):
        app.state.loop.ok("claude", m)
    with pytest.raises(LoopError):
        app.state.loop.pause("muse", lab["id"], True)


def test_autopilot_on_nothing_is_held_and_turning_it_on_lets_the_held_go(hub):
    c, app, kobby = hub
    lab = lab_of(c, kobby)
    n, m = handed(c, kobby, lab)
    assert task(c, kobby, m)["held"] == "handoff"
    c.put(f"/labs/{lab['id']}", headers=H(kobby), json={"autopilot": True})
    until(lambda: task(c, kobby, m)["status"] == "done")
    SCRIPT["claude"] = [{"calls": [("a", "give_task", {"to": "muse", "what": "Check clip 9."})]}, {"calls": [("b", "finish_task", {"result": "ok"})]}]
    SCRIPT["muse"] = [{"calls": [("c", "finish_task", {"result": "Clip 9 is fine."})]}]
    k = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "One more."}).json()["task"]["id"]
    until(lambda: task(c, kobby, k)["status"] == "done")
    nine = until(lambda: [t for t in c.get(f"/labs/{lab['id']}/work", headers=H(kobby)).json()["tasks"] if t["what"] == "Check clip 9."])
    assert nine[0]["held"] is None
    until(lambda: task(c, kobby, nine[0]["id"])["status"] == "done")


def test_agents_are_told_to_talk_to_the_person():
    from relay import narrate
    assert "addressed to them as \"you\"" in narrate.RULE and "third person" in narrate.RULE
    assert "first-person-plural" not in narrate.SAY_DESCRIPTION and "said to them as \"you\"" in narrate.SAY_DESCRIPTION
