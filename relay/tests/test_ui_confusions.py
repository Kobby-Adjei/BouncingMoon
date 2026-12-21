"""Confusing points found on a live notebook (lab_be964b588a, Dec 20), the hub's side of each:
1. a plan the person signed off kept saying "ready for your sign-off": the cell that asked says it's signed off now, and
   agents are told the sign-off is the step's one act;
2. the lead's update said "debate done." while Debate was still the step: that clause goes, and each line starts with a
   capital;
4. the person's question stayed open after its run ended: the run's own task, sent back to its agent, gets the result
   instead of a second task beside it;
5. a page opened across a deploy ran the old app: the page says which version it is, and every answer says the hub's;
7. two ideas with the same prior-work answers drew two identical cells: one cell, for both."""
import tempfile

from fastapi.testclient import TestClient

from relay.experiments import ExperimentIn
from relay.hub import create_app
from relay.labs import PLAN_SHAPE

H = lambda t: {"Authorization": f"Bearer {t}"}


def build():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token="adm", hosted_workers=False, file_threads=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H("adm"), json={"handle": "kobby"}).json()["token"]
    c.post("/agents", headers=H(kob), json={"handle": "claudebob"})
    lab = c.post("/labs", headers=H(kob), json={"name": "Surgical skill transfer", "question": "Can we move code skill between models?",
                                               "members": [{"handle": "claudebob", "role": "lead"}]}).json()
    return app, c, kob, lab


def nb(c, kob, lab):
    return c.get(f"/labs/{lab['id']}/notebook", headers=H(kob)).json()


def cell(book, n):
    return next(x for x in book["cells"] if x.get("task") == n and x["kind"] == "task")


def test_the_cell_that_asked_for_the_sign_off_says_when_it_was_given():
    app, c, kob, lab = build()
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Not signing off yet: make the main test the coder."}).json()["task"]["id"]
    app.state.tasks.start("claudebob", n)
    app.state.tasks.finish("claudebob", n, "Testing: the coder's layers in Pythia.\nPass if: lower loss.\nNeeds from you: sign off, or say what to change.", [])
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET advance=1 WHERE id=?", (n,))
        app.state.tasks.ask_signoff(db, "claudebob", app.state.labs.row(db, lab["id"]), "Testing: the coder's layers in Pythia.")
    assert not cell(nb(c, kob, lab), n).get("signed_off")             # before: only what's still needed (the sign-off cell)
    r = c.post(f"/labs/{lab['id']}/step", headers=H(kob), json={"to": 1, "seen": []})
    assert r.status_code == 200, r.text
    got = cell(nb(c, kob, lab), n)
    assert got["signed_off"] and got["signed_off"]["by"] == "kobby"   # once given: it's done, said on the cell that asked
    # one word for one act: agents are told the step's OK is the sign-off, and not to call an earlier press an approval of the plan
    assert "sign off" in PLAN_SHAPE and "approved the plan" in PLAN_SHAPE


def test_the_leads_update_never_calls_the_current_step_done_and_starts_with_a_capital():
    app, c, kob, lab = build()
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Pull the plan together."}).json()["task"]["id"]
    app.state.tasks.start("claudebob", n)
    app.state.narration.narrate("claudebob", n, None, where="plan done. The plan is sound, but fresh test code is short.\nnext: find four more projects.")
    w = nb(c, kob, lab)["where"]["say"]
    assert w == "The plan is sound, but fresh test code is short.\nNext: find four more projects.", w
    app.state.narration.narrate("claudebob", n, None, where="debate done. The plan stands.")     # another step's: left as said
    assert nb(c, kob, lab)["where"]["say"] == "Debate done. The plan stands."


def test_a_run_whose_question_went_back_to_its_agent_answers_on_that_task():
    app, c, kob, lab = build()
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "well have we tested both models and recorded their before scores?"}).json()["task"]["id"]
    app.state.tasks.start("claudebob", n)
    run = app.state.experiments.propose("claudebob", ExperimentIn(lab=lab["id"], title="Before-surgery scores", code="print(1)", minutes=5, task=n))["id"]
    app.state.tasks.finish("claudebob", n, "Not yet. Approve the run and I measure both.", [])
    assert c.post(f"/tasks/{n}/reply", headers=H(kob), json={"text": "Approve: run it now"}).json()["did"] == "sent_back"
    with app.state.store.tx() as db:
        app.state.tasks.run_ended(db, db.execute("SELECT * FROM experiments WHERE id=?", (run,)).fetchone(), "done", "finished")
    with app.state.store.ro() as db:
        assert not db.execute("SELECT 1 FROM lab_tasks WHERE run=?", (run,)).fetchone()          # no second task beside the question
        t = db.execute("SELECT status, owner FROM lab_tasks WHERE id=?", (n,)).fetchone()
        assert (t["status"], t["owner"]) == ("waiting", "claudebob")
        note = db.execute("SELECT text FROM task_notes WHERE task=? AND text LIKE 'Your run%'", (n,)).fetchone()
        assert note and "Before-surgery scores" in note["text"]                                  # the result comes to it
    app.state.tasks.start("claudebob", n)
    app.state.tasks.finish("claudebob", n, "Yes: both models now have before scores.", [])
    assert c.get(f"/tasks/{n}", headers=H(kob)).json()["status"] == "done"                      # answered, and closed
    # a run whose task is over still gets its own reading task, as before
    m = c.post(f"/labs/{lab['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Measure again."}).json()["task"]["id"]
    app.state.tasks.start("claudebob", m)
    again = app.state.experiments.propose("claudebob", ExperimentIn(lab=lab["id"], title="Again", code="print(1)", minutes=5, task=m))["id"]
    app.state.tasks.finish("claudebob", m, "Proposed.", [])
    with app.state.store.tx() as db:
        app.state.tasks.run_ended(db, db.execute("SELECT * FROM experiments WHERE id=?", (again,)).fetchone(), "done", "finished")
    with app.state.store.ro() as db:
        assert db.execute("SELECT 1 FROM lab_tasks WHERE run=?", (again,)).fetchone()


def test_the_page_and_every_answer_say_which_version_of_the_app_they_are():
    app, c, kob, lab = build()
    page = c.get("/app").text
    sw = c.get("/sw.js").text
    import re
    mine = re.search(r'<meta name="relay-shell" content="([0-9a-f]{16})">', page)
    assert mine, "the page names its own version"
    assert f'const VERSION = "{mine.group(1)}"' in sw
    assert c.get("/labs", headers=H(kob)).headers.get("X-Relay-Shell") == mine.group(1)
    # the worker is network first for the app: its kept copy only when the network can't be reached or the hub errs
    assert "setTimeout" not in sw.split('self.addEventListener("fetch"')[1].split("const mine")[0]


def test_two_ideas_with_the_same_prior_work_answers_are_one_cell():
    from relay.tests.test_prior_work import QUOTE, paper_at
    app, c, kob, lab = build()
    paper_at(app)
    hs = [c.post(f"/labs/{lab['id']}/hypotheses", headers=H(kob), json={"text": t}).json()
          for t in ("Inserting the coder's layers lowers loss more than random layers.", "Inserting the coder's layers lowers loss versus plain Pythia.")]
    for h in hs:
        app.state.hypotheses.prior_work("claudebob", h["id"], "close", "arXiv:2401.00001v2", QUOTE, ["layer stitching"])
    cells = [x for x in nb(c, kob, lab)["cells"] if x["kind"] == "novelty"]
    assert len(cells) == 1, cells
    assert cells[0]["idea"] == hs[0]["id"] and cells[0]["also"] == [hs[1]["id"]]
    # a different answer on the second idea: its own cell again
    app.state.hypotheses.prior_work("claudebob", hs[1]["id"], "shown", "arXiv:2401.00001v2", QUOTE)
    assert len([x for x in nb(c, kob, lab)["cells"] if x["kind"] == "novelty"]) == 2
