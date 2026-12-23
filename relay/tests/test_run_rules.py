"""Rules for every run. Research drifted silently away from its question: the notebook asked for a skill moved from a big
model into a small one with no training, and run after run trained the plug anyway; each looked fine on its own. Now the
head pins up to 3 rules to the question. Every run an agent proposes answers each one (keeps it or breaks it, and why).
A run that breaks one, or doesn't answer one, is off-goal: it is never approved in one tap, autopilot never starts it,
approving it needs an explicit anyway, and it carries the mark wherever it shows. A notebook with no rules is as before."""
import pytest
from fastapi.testclient import TestClient

from relay import sandbox
from relay.hub import create_app
from relay.tests.test_helpers_in_labs import helper
from relay.tests.test_hosted import ADMIN, H, FakeChat
from relay.tests.test_wake_agrees import mcp

RULES = ["No training steps on the plug", "Beats untouched Pythia", "Anything trained must beat the adapter at the same cost"]
KEEP = {"keeps": True, "why": "Scored against untouched Pythia in the same run."}
BREAK = {"keeps": False, "why": "trains the maps for 2,000 steps"}


@pytest.fixture
def lab(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False,
                     hosted_chats={p: FakeChat for p in ("claude", "openai", "gemini", "grok")}, cloud_box=sandbox.LocalBox)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    cc = helper(c, kobby, "cc", "claude-code")                  # a connected agent: nothing runs it but the test
    x = c.post("/labs", headers=H(kobby), json={"name": "Plug", "question": "Can Pythia get better at code with no training?",
                                               "members": [{"handle": "cc", "role": "researcher"}]}).json()
    assert c.put(f"/labs/{x['id']}", headers=H(kobby), json={"runtime": "cloud"}).status_code == 200
    return c, app, kobby, cc, x


def ruled(c, kobby, x, rules=RULES):
    got = c.put(f"/labs/{x['id']}", headers=H(kobby), json={"run_rules": rules})
    assert got.status_code == 200, got.text
    return got.json()


def propose(c, cc, x, rules=None, **kw):
    args = {"lab": x["id"], "title": "Where Code Lives run 2", "code": "print(1)", "minutes": 5, **kw}
    if rules is not None:
        args["rules"] = rules
    text, data, err = mcp(c, cc, "run_experiment", args)
    assert not err, text
    return text, data


def run(app, eid):
    with app.state.store.ro() as db:
        return db.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone()


def events(app, lab_id):
    with app.state.store.ro() as db:
        return [r["text"] for r in db.execute("SELECT text FROM lab_events WHERE lab=? ORDER BY id", (lab_id,))]


def approval(c, kobby, x, eid):
    return next(p for p in c.get(f"/labs/{x['id']}", headers=H(kobby)).json()["problems"] if p["kind"] == "approval" and p["run"] == eid)


def test_only_the_head_pins_at_most_three_trimmed_rules(lab):
    c, app, kobby, cc, x = lab
    got = ruled(c, kobby, x, ["  No training   steps on the plug ", "", "  ", "Beats untouched Pythia"])
    assert got["run_rules"] == ["No training steps on the plug", "Beats untouched Pythia"]
    assert got["rules"] == x["rules"], "the method's rules are a separate thing and stay as they were"
    assert any(e.endswith("Rules for every run now: 1. No training steps on the plug. 2. Beats untouched Pythia.") for e in events(app, x["id"]))
    four = c.put(f"/labs/{x['id']}", headers=H(kobby), json={"run_rules": ["a", "b", "c", "d"]})
    assert four.status_code == 400 and "At most 3 rules for every run" in four.text
    long_ = c.put(f"/labs/{x['id']}", headers=H(kobby), json={"run_rules": ["x" * 161]})
    assert long_.status_code == 400 and "at most 160" in long_.text
    assert c.put(f"/labs/{x['id']}", headers=H(cc), json={"run_rules": ["mine"]}).status_code in (400, 403)
    inv = c.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    c.post(f"/labs/{x['id']}/members", headers=H(kobby), json={"handle": "ama", "role": "member"})
    assert c.put(f"/labs/{x['id']}", headers=H(ama), json={"run_rules": ["mine"]}).status_code == 400      # head only
    assert c.get(f"/labs/{x['id']}", headers=H(ama)).json()["run_rules"] == ["No training steps on the plug", "Beats untouched Pythia"]
    brief = app.state.labs.briefing("cc", x["id"])
    assert "Every run must keep these rules; answer each one, in order, when you propose a run" in brief
    assert "1. No training steps on the plug\n2. Beats untouched Pythia" in brief
    copy = c.post(f"/labs/{x['id']}/duplicate", headers=H(kobby), json={}).json()        # they go with the question
    assert copy["run_rules"] == ["No training steps on the plug", "Beats untouched Pythia"], copy
    assert ruled(c, kobby, x, [])["run_rules"] == []
    assert any(e.endswith("No rules for every run now.") for e in events(app, x["id"]))
    assert "Every run must keep these rules" not in app.state.labs.briefing("cc", x["id"])


def test_a_run_that_keeps_every_rule_is_approved_as_before(lab):
    c, app, kobby, cc, x = lab
    ruled(c, kobby, x)
    text, e = propose(c, cc, x, [KEEP, KEEP, KEEP])
    assert "off-goal" not in text
    assert [a["keeps"] for a in e["rules"]] == [True, True, True] and e["rules"][0]["rule"] == RULES[0] and e["off_goal"] is None
    p = approval(c, kobby, x, e["id"])
    assert p["fix"] == "approve" and "off_goal" not in p
    got = c.post(f"/experiments/{e['id']}/approve", headers=H(kobby), json={})
    assert got.status_code == 200 and got.json()["status"] != "proposed"


def test_a_run_that_breaks_a_rule_is_off_goal_and_needs_anyway(lab):
    c, app, kobby, cc, x = lab
    ruled(c, kobby, x)
    text, e = propose(c, cc, x, [BREAK, KEEP, KEEP])
    assert e["off_goal"] == "breaks rule 1"
    assert "It's off-goal: it breaks rule 1, so kobby reviews it before it runs" in text, text
    assert any("Off-goal: it breaks rule 1." in t for t in events(app, x["id"]))
    p = approval(c, kobby, x, e["id"])                       # Needs you: Review, with the agent's why under the title
    assert p["fix"] == "review" and p["off_goal"] == "breaks rule 1"
    assert p["rule_line"] == "Breaks rule 1: trains the maps for 2,000 steps"
    assert "is off-goal: it breaks rule 1. It waits for kobby to review it." in p["text"]
    refused = c.post(f"/experiments/{e['id']}/approve", headers=H(kobby), json={})
    assert refused.status_code == 400
    assert refused.json()["detail"] == ("This run breaks rule 1 (No training steps on the plug): cc says “trains the maps for 2,000 steps”. "
                                        "Approve it anyway to run it off-goal.")
    assert run(app, e["id"])["status"] == "proposed"
    with pytest.raises(Exception) as no:                    # an answer to an agent's question never counts as anyway
        app.state.experiments.approve({"handle": "kobby", "role": "human"}, e["id"], None, answering=1, anyway=True)
    assert "Approve it anyway" in str(no.value)
    got = c.post(f"/experiments/{e['id']}/approve", headers=H(kobby), json={"anyway": True}).json()
    assert got["status"] != "proposed" and got["off_goal"] == "breaks rule 1"
    assert any(t.startswith("kobby approved anyway, off-goal (breaks rule 1), “Where Code Lives run 2”") for t in events(app, x["id"]))
    nb = c.get(f"/labs/{x['id']}/notebook", headers=H(kobby)).json()
    cell = next(k for k in nb["cells"] if k.get("id") == e["id"])
    assert cell["off_goal"] == "breaks rule 1" and cell["rules"][0]["keeps"] is False, "the mark stays with the run and its results"


def test_missing_answers_are_off_goal_and_named(lab):
    c, app, kobby, cc, x = lab
    ruled(c, kobby, x)
    text, e = propose(c, cc, x, [KEEP])
    assert e["off_goal"] == "doesn't say on rules 2 and 3"
    assert [a["keeps"] for a in e["rules"]] == [True, None, None]
    assert "Answer rules 2 (Beats untouched Pythia) and 3 (Anything trained must beat the adapter at the same cost)" in text, text
    assert approval(c, kobby, x, e["id"])["rule_line"] == "Doesn't say if it keeps rule 2"
    text, e2 = propose(c, cc, x, title="Nothing said")
    assert e2["off_goal"] == "doesn't say on rules 1, 2 and 3"
    refused = c.post(f"/experiments/{e2['id']}/approve", headers=H(kobby), json={}).json()["detail"]
    assert refused.startswith("This run doesn't say if it keeps rule 1 (No training steps on the plug); it also doesn't say")
    _, e3 = propose(c, cc, x, [BREAK, {"keeps": True}], title="Both")
    assert e3["off_goal"] == "breaks rule 1 and doesn't say on rule 3"
    from relay.experiments import code_refusal                # a quick cloud cell runs only when it keeps every rule
    with app.state.store.ro() as db:
        row = db.execute("SELECT * FROM labs WHERE id=?", (x["id"],)).fetchone()
    assert code_refusal(row, [KEEP, KEEP, KEEP]) is None
    assert "Answer rules 2" in code_refusal(row, [KEEP])
    assert "Propose it with run_experiment" in code_refusal(row, [BREAK, KEEP, KEEP])


def test_the_minutes_path_needs_anyway_too(lab):
    c, app, kobby, cc, x = lab
    ruled(c, kobby, x)
    c.put(f"/labs/{x['id']}", headers=H(kobby), json={"cloud_limit": 20})
    _, e = propose(c, cc, x, [BREAK, KEEP, KEEP], minutes=30)
    lim = next(p for p in c.get(f"/labs/{x['id']}", headers=H(kobby)).json()["problems"] if p["kind"] == "cloud_limit" and p.get("run") == e["id"])
    assert lim["run_with"] == 20 and lim["off_goal"] == "breaks rule 1", "the app offers no one-tap Run with N min for it"
    refused = c.post(f"/experiments/{e['id']}/approve", headers=H(kobby), json={"minutes": 20})
    assert refused.status_code == 400 and "Approve it anyway" in refused.json()["detail"]
    assert run(app, e["id"])["minutes"] == 30, "nothing of the refused press stays"
    got = c.post(f"/experiments/{e['id']}/approve", headers=H(kobby), json={"minutes": 20, "anyway": True}).json()
    assert got["status"] != "proposed" and got["minutes"] == 20 and got["asked_minutes"] == 30


def test_autopilot_never_starts_an_off_goal_run(lab):
    c, app, kobby, cc, x = lab
    ruled(c, kobby, x)
    c.put(f"/labs/{x['id']}", headers=H(kobby), json={"autopilot": True})
    _, off = propose(c, cc, x, [BREAK, KEEP, KEEP], title="Trains the plug")
    _, on = propose(c, cc, x, [KEEP, KEEP, KEEP], title="No-training screen")
    assert run(app, off["id"])["status"] == "proposed"
    assert run(app, on["id"])["status"] != "proposed", "a run that keeps every rule goes as autopilot always did"
    assert "Autopilot left “Trains the plug” for kobby: it's off-goal: it breaks rule 1." in events(app, x["id"])
    p = approval(c, kobby, x, off["id"])
    assert p["fix"] == "review" and "ap" not in p, "no limit raise starts it: its review does"
    with app.state.store.ro() as db:
        need = next(n for n in app.state.needs.collect(db, db.execute("SELECT * FROM labs WHERE id=?", (x["id"],)).fetchone(), "kobby")
                    if n["key"] == f"approval:{off['id']}")
    line = app.state.needs.line(need, {})
    assert "is off-goal (breaks rule 1: trains the maps for 2,000 steps). Review it before it runs" in line, line


def test_a_notebook_with_no_rules_is_as_before(lab):
    c, app, kobby, cc, x = lab
    assert x["run_rules"] == []
    text, e = propose(c, cc, x, [BREAK])                     # answers to rules that aren't there: nothing is kept
    assert e["rules"] == [] and e["off_goal"] is None and "off-goal" not in text
    assert run(app, e["id"])["rule_answers"] is None
    p = approval(c, kobby, x, e["id"])
    assert p["fix"] == "approve" and "off_goal" not in p and p["text"].endswith("waits for kobby's OK to run.")
    assert "Every run must keep" not in app.state.labs.briefing("cc", x["id"])
    assert c.post(f"/experiments/{e['id']}/approve", headers=H(kobby), json={}).json()["status"] != "proposed"


def test_a_persons_own_run_answers_nothing(lab):
    c, app, kobby, cc, x = lab
    ruled(c, kobby, x)
    mine = c.post("/experiments", headers=H(kobby), json={"lab": x["id"], "title": "Mine", "code": "print(1)"}).json()
    assert mine["rules"] == [] and mine["off_goal"] is None


def test_run_again_and_a_variant_keep_the_first_runs_answers(lab):
    c, app, kobby, cc, x = lab
    ruled(c, kobby, x)
    _, e = propose(c, cc, x, [BREAK, KEEP, KEEP])
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='done', finished=1, exit_code=0 WHERE id=?", (e["id"],))
    again = c.post(f"/experiments/{e['id']}/again", headers=H(kobby))
    assert again.status_code == 200, again.text
    a = again.json()
    assert a["off_goal"] is None and a["status"] != "proposed", "a person's own run again is theirs to make: it runs"
    from relay.experiments import ExperimentIn, RuleAnswerIn
    ex = app.state.experiments
    v = ex.propose("cc", ExperimentIn(lab=x["id"], title="Variant", code="print(2)", from_run=e["id"]))   # gives none of its own
    assert v["rules"] == e["rules"]
    w = ex.propose("cc", ExperimentIn(lab=x["id"], title="Variant that keeps them", code="print(3)", from_run=e["id"],
                                      rules=[RuleAnswerIn(**KEEP)] * 3))
    assert w["off_goal"] is None, "its own answers stand"


def test_the_persons_claude_approves_an_off_goal_run_only_anyway(lab):
    c, app, kobby, cc, x = lab
    from relay.tests.test_person_mcp import call, key, yes
    ruled(c, kobby, x)
    _, e = propose(c, cc, x, [BREAK, KEEP, KEEP])
    k = key(c, kobby)["key"]
    res, text = call(c, k, "run", {"run": e["id"]})
    assert "Off-goal: it breaks rule 1. 1. No training steps on the plug: breaks (trains the maps for 2,000 steps)." in text, text
    res, text = call(c, k, "approve_run", {"run": e["id"]})
    assert res["isError"] and "Approve it anyway to run it off-goal" in text, text
    assert run(app, e["id"])["status"] == "proposed"
    res, text = call(c, k, "approve_run", {"run": e["id"], "anyway": True})      # read back first, saying it's off-goal
    assert not res["isError"] and "the off-goal run" in text and run(app, e["id"])["status"] == "proposed", text
    res, text = yes(c, k, "approve_run", {"run": e["id"], "anyway": True})
    assert not res["isError"], text
    assert run(app, e["id"])["status"] != "proposed"


def test_a_persons_new_version_of_an_agents_off_goal_run_is_theirs(lab):
    c, app, kobby, cc, x = lab
    ruled(c, kobby, x)
    _, e = propose(c, cc, x, [BREAK, KEEP, KEEP])
    mine = c.post("/experiments", headers=H(kobby), json={"lab": x["id"], "title": "Fixed", "code": "print(2)", "replaces": e["id"]}).json()
    assert mine["off_goal"] is None, "the agent's answers aren't put in the person's mouth"
    assert c.post(f"/experiments/{mine['id']}/approve", headers=H(kobby), json={}).status_code == 200


def test_pinning_rules_judges_runs_already_waiting(lab):
    c, app, kobby, cc, x = lab
    _, early = propose(c, cc, x)                              # queued before any rule
    assert early["off_goal"] is None
    ruled(c, kobby, x)
    assert c.get(f"/experiments/{early['id']}", headers=H(kobby)).json()["off_goal"] == "doesn't say on rules 1, 2 and 3"
    refused = c.post(f"/experiments/{early['id']}/approve", headers=H(kobby), json={})
    assert refused.status_code == 400 and "anyway" in refused.json()["detail"]


def test_changing_or_clearing_rules_follows_the_answers(lab):
    c, app, kobby, cc, x = lab
    ruled(c, kobby, x)
    _, e = propose(c, cc, x, [BREAK, KEEP, KEEP])
    ruled(c, kobby, x, [RULES[1], RULES[0]])                   # reordered: the answer follows its rule's text
    assert c.get(f"/experiments/{e['id']}", headers=H(kobby)).json()["off_goal"] == "breaks rule 2"
    ruled(c, kobby, x, [])                                     # no rules now: nothing waits on one
    got = c.get(f"/experiments/{e['id']}", headers=H(kobby)).json()
    assert got["off_goal"] is None and got["rules"] == []
    assert c.post(f"/experiments/{e['id']}/approve", headers=H(kobby), json={}).status_code == 200
