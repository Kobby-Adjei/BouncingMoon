"""A lab with a lead BouncingMoon runs moves by itself: the lead hands out each step's work, pulls it together when
everyone is done, moves the lab on, stops at a sign-off step for the head, and starts again once the head signs off."""
import time

import pytest
from fastapi.testclient import TestClient

from relay import hosted as HO
from relay.hub import create_app

ADMIN = "orc-admin"
SEEN: dict = {}            # every run: (agent, its task text, its system prompt)


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


def script(me: str, task: str) -> list:
    """What each agent does, by what its task says."""
    if me == "gpt":
        return [{"calls": [("f", "finish_task", {"result": "Two papers on order effects, both at 7B: Liu 2024, Park 2025."})]}]
    if "Coordinate step 1," in task:
        return [{"calls": [("g", "give_task", {"to": "researcher", "what": "Find the two best papers on order effects."})]},
                {"calls": [("f", "finish_task", {"result": "gpt searches; I'll pull it together."})]}]
    if "Everyone has finished their tasks in step 1," in task:
        return [{"calls": [("n", "next_step", {})]},
                {"calls": [("f", "finish_task", {"result": "Search, summed up: two papers, both at 7B. Nothing at 1B."})]}]
    if "Coordinate step 2," in task:
        return [{"calls": [("n", "next_step", {})]},
                {"calls": [("f", "finish_task", {"result": "Answer: no evidence of a gain at 1B."})]}]
    if "Coordinate step 3," in task:
        return [{"calls": [("f", "finish_task", {"result": "Published the answer."})]}]
    return [{"calls": [("f", "finish_task", {"result": "Nothing to do."})]}]


class ScriptChat:
    def __init__(self, key, model, system, user, web=True):
        self.me = system.split("You are ", 1)[1].split(",", 1)[0]
        self.turns = script(self.me, user)
        SEEN.setdefault("runs", []).append((self.me, user, system))

    def step(self, on_text, stopping):
        t = self.turns.pop(0) if self.turns else {"text": "done"}
        return HO.Turn(t.get("text", ""), t.get("calls", []), "tools" if t.get("calls") else "end", 100, 50)

    def results(self, outs):
        SEEN.setdefault("results", []).extend(outs)

    @staticmethod
    def check_key(key):
        pass

    @staticmethod
    def models(key):
        return ["gpt-test"]


@pytest.fixture
def hub(tmp_path):
    SEEN.clear()
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False,
                     hosted_chats={p: ScriptChat for p in ("claude", "openai", "gemini", "grok")})
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    for prov, key in (("claude", "sk-ant-test-123"), ("openai", "sk-openai-test-123")):
        assert c.post("/hosted/keys", headers=H(kobby), json={"provider": prov, "key": key}).json()["saved"]
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude"})
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "openai", "name": "gpt"})
    return c, kobby


def until(fn, seconds=10.0):
    end = time.time() + seconds
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out")


def test_a_lead_moves_the_lab_and_stops_for_the_heads_sign_off(hub):
    c, kobby = hub
    steps = [{"name": "Search", "about": "Find the best sources."}, {"name": "Answer", "about": "A short answer.", "signoff": True},
             {"name": "Publish", "about": "Share it."}]
    m = c.post("/methods", headers=H(kobby), json={"name": "Quick", "steps": steps}).json()
    lab = c.post("/labs", headers=H(kobby), json={"name": "Order", "question": "Does short-first help at 1B?", "method": m["id"],
                                                  "members": [{"handle": "claude", "role": "lead"}, {"handle": "gpt", "role": "researcher"}]}).json()
    lid = lab["id"]
    c.put(f"/labs/{lid}", headers=H(kobby), json={"autopilot": True})          # the lead runs the steps by itself (off: each waits, test_loop.py)
    c.post(f"/labs/{lid}/begin", headers=H(kobby))
    work = lambda: c.get(f"/labs/{lid}/work", headers=H(kobby)).json()
    # the lead started on step 1 by itself, handed the search to the researcher, then moved the lab on to the sign-off step
    w = until(lambda: (lambda w: w if any(t["kind"] == "signoff" and t["status"] == "waiting" for t in w["tasks"]) else None)(work()))
    search = next(t for t in w["tasks"] if t["owner"] == "gpt")
    assert search["giver"] == "claude" and search["status"] == "done" and search["step"] == 0
    assert c.get(f"/labs/{lid}", headers=H(kobby)).json()["step"] == 1                # Answer, waiting for the head
    sign = next(t for t in w["tasks"] if t["kind"] == "signoff")
    assert sign["owner"] == "kobby" and "no evidence of a gain at 1B" in sign["what"]   # the lead's summary, not one-liners
    assert {"kind": "signoff", "task": sign["id"]} in w["needs_you"]
    answer_run = next(s for me, u, s in SEEN["runs"] if me == "claude" and "Coordinate step 2," in u)
    assert "Search, summed up by claude:" in answer_run and "Nothing at 1B." in answer_run   # each step starts from the last one's summary
    assert "You're the lead: you coordinate." in answer_run
    # the head signs off: the lab moves to Publish and the lead starts on it
    assert c.post(f"/labs/{lid}/step", headers=H(kobby), json={"to": 2}).json()["step"] == 2
    until(lambda: any(t["status"] == "done" and "Published" in (t["result"] or "") for t in work()["tasks"]))
    # the last step over, the lead writes the notebook's final report, once (hosted.report)
    until(lambda: any(t["status"] == "done" and t["what"] == HO.REPORT_WHAT for t in work()["tasks"]))
    w = work()
    assert sum(1 for t in w["tasks"] if t["what"] == HO.REPORT_WHAT) == 1
    assert not any(t["status"] in ("waiting", "working") for t in w["tasks"])          # it settles: no loop of wrap-ups
    assert sum(1 for me, u, s in SEEN["runs"] if "Everyone has finished" in u) == 1    # one wrap-up, for the step with delegated work
    # a question the head gives one agent gets its answer, and the lab settles again (at most one more wrap-up)
    c.post(f"/labs/{lid}/tasks", headers=H(kobby), json={"to": "gpt", "what": "anything at 1B?"})
    until(lambda: any(t["owner"] == "gpt" and "anything at 1B" in t["what"] and t["status"] == "done" for t in work()["tasks"]))
    until(lambda: not any(t["status"] in ("waiting", "working") for t in work()["tasks"]))
    time.sleep(0.5)
    assert sum(1 for me, u, s in SEEN["runs"] if "Everyone has finished" in u) <= 2
    assert not any(t["status"] in ("waiting", "working") for t in work()["tasks"])


def test_next_step_waits_for_the_steps_open_work(hub):
    c, kobby = hub
    lab = c.post("/labs", headers=H(kobby), json={"method": "ready_standard", "name": "Order", "question": "Q?",
                                                  "members": [{"handle": "claude", "role": "lead"}, {"handle": "gpt", "role": "researcher"}]}).json()
    lid = lab["id"]
    assert not c.get(f"/labs/{lid}/work", headers=H(kobby)).json()["tasks"]               # without start, nothing runs by itself
    app = c.app
    hosted = app.state.hosted
    with app.state.store.tx() as cx:
        gave = app.state.tasks.give(cx, "kobby", lid, "gpt", "Search.")["task"]["id"]
        mine = app.state.tasks.give(cx, "kobby", lid, "claude", "Plan.")["task"]["id"]
    lab_row = {"id": lid, "thread": lab["thread"], "head": "kobby"}
    with pytest.raises(HO.HostedError, match=f"task {gave} \\(gpt\\)"):
        with app.state.store.tx() as cx:
            cx.execute("UPDATE lab_tasks SET status='waiting' WHERE id IN (?, ?)", (gave, mine))
        hosted.call("claude", lab_row, "next_step", {}, mine)


def test_run_step_gives_each_role_its_own_part(hub):
    c, kobby = hub
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "skeptic"})
    lab = c.post("/labs", headers=H(kobby), json={"method": "ready_standard", "name": "Order", "question": "Q?",
                                                  "members": [{"handle": "claude", "role": "researcher"}, {"handle": "skeptic", "role": "skeptic"},
                                                              {"handle": "gpt", "role": "writer"}]}).json()
    lid = lab["id"]
    c.post(f"/labs/{lid}/step", headers=H(kobby), json={"to": 3})                         # Debate: the skeptic and the researchers
    out = c.post(f"/labs/{lid}/run-step", headers=H(kobby), json={}).json()
    tasks = {t["owner"]: t for t in c.get(f"/labs/{lid}/work", headers=H(kobby)).json()["tasks"] if t["id"] in out["given"]}
    assert set(tasks) == {"claude", "skeptic"}                                            # the writer waits for the write-up
    assert "As the skeptic: Attacks every claim" in tasks["skeptic"]["what"]
    assert "As the researcher: Finds and reads sources" in tasks["claude"]["what"]
    assert HO.step_roles({"name": "Write-up", "about": ""}) == {"writer", "lead"} and HO.step_roles({"name": "Wander"}) == set()
