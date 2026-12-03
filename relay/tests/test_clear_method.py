"""A new notebook measures early: its default method is Plan → Quick prior-work check → Pilot run → Full test → Second
opinion → Go deeper, with the plan and the full test waiting for the head's OK. Standard review stays for a question only
sources can settle, and a notebook keeps the method it was made with: older ones go on exactly as they were."""
import json

from fastapi.testclient import TestClient

from relay import labs as LB
from relay.hub import create_app
from relay.tests.test_hosted import H

ADMIN = "method-admin"
EXPERIMENT = ["Plan", "Quick prior-work check", "Pilot run", "Check the data", "Full test", "Second opinion", "Go deeper"]
STANDARD = ["Plan", "Search alone", "Share", "Debate", "Drop weak ideas", "Score", "Deep dive", "Experiment", "Write-up"]


def hub(path):
    app = create_app(data_dir=str(path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    return app, c


def test_a_new_notebook_starts_experiment_first_and_standard_review_stays_an_option(tmp_path):
    app, c = hub(tmp_path)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    lab = c.post("/labs", headers=H(kobby), json={"name": "Order", "question": "Does order matter?"}).json()
    assert lab["method"] == "Experiment first" and [s["name"] for s in lab["steps"]] == EXPERIMENT
    assert [s["name"] for s in lab["steps"] if s["signoff"]] == ["Plan", "Check the data", "Full test"]
    assert lab["rules"][0] == "Measure early: a small pilot run beats a long search."
    ready = c.get("/methods", headers=H(kobby)).json()
    assert [(m["id"], m["name"]) for m in ready[:2]] == [(None, "Experiment first"), ("ready_standard", "Standard review")]
    lit = c.post("/labs", headers=H(kobby), json={"name": "Survey", "question": "What does the literature say?", "method": "ready_standard"}).json()
    assert lit["method"] == "Standard review" and [s["name"] for s in lit["steps"]] == STANDARD
    assert LB.is_blind(lit["steps"][1]) and not any(LB.is_blind(s) for s in lab["steps"])
    # the agents read it: the method and its next step, in every briefing
    codex = c.post("/agents", headers=H(kobby), json={"handle": "codex"}).json()["token"]
    c.post(f"/labs/{lab['id']}/members", headers=H(kobby), json={"handle": "codex", "role": "lead"})
    r = c.post("/mcp", headers=H(codex), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "lab", "arguments": {"lab": lab["id"]}}})
    text = r.json()["result"]["content"][0]["text"]
    assert "Method: Experiment first. Now at step 1 of 7: Plan." in text and "3. Pilot run → 4. Check the data ✓sign-off → 5. Full test ✓sign-off" in text


def test_a_notebook_keeps_the_method_it_was_made_with(tmp_path):
    app, c = hub(tmp_path)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    lab = c.post("/labs", headers=H(kobby), json={"name": "Old", "question": "Made before"}).json()
    with app.state.store.tx() as db:                    # as a hub from before this change made it: Standard review, on step 3
        db.execute("UPDATE labs SET method_name='Standard review', steps=?, rules=?, step=2 WHERE id=?",
                   (json.dumps(LB.DEFAULT_STEPS), json.dumps(LB.DEFAULT_RULES), lab["id"]))
    app2, c2 = hub(tmp_path)                            # the hub starts again on the same records
    got = c2.get(f"/labs/{lab['id']}", headers=H(kobby)).json()
    assert got["method"] == "Standard review" and [s["name"] for s in got["steps"]] == STANDARD and got["step"] == 2
    copy = c2.post(f"/labs/{lab['id']}/duplicate", headers=H(kobby), json={}).json()          # a copy keeps its plan too
    assert copy["method"] == "Standard review" and [s["name"] for s in copy["steps"]] == STANDARD
    fresh = c2.post("/labs", headers=H(kobby), json={"name": "New", "question": "Made after"}).json()
    assert fresh["method"] == "Experiment first"
