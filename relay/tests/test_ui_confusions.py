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


def test_a_runs_result_goes_to_its_own_open_task_in_every_open_state():
    """The run's own task, still open when the run ends, gets the result as a note and no second task beside it: sent back
    and waiting, sent back and being worked on again, sent back and held by Stop everything (not woken), or put aside
    until the run ends (park). Before, all but the first drew a second reading task."""
    def setup(sent_back=True):
        app, c, kob, lab = build()
        n = c.post(f"/labs/{lab['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "have we recorded the before scores?"}).json()["task"]["id"]
        app.state.tasks.start("claudebob", n)
        run = app.state.experiments.propose("claudebob", ExperimentIn(lab=lab["id"], title="Before scores", code="print(1)", minutes=5, task=n))["id"]
        if sent_back:
            app.state.tasks.finish("claudebob", n, "Not yet. Approve the run and I measure both.", [])
            assert c.post(f"/tasks/{n}/reply", headers=H(kob), json={"text": "Approve: run it now"}).json()["did"] == "sent_back"
        woke = []
        hub = app.state.tasks.hub
        hub.on_turn = lambda owner, t: woke.append(t)
        return app, c, kob, lab, n, run, woke

    def end(app, run, status="done", said="finished"):
        with app.state.store.tx() as db:
            db.execute("UPDATE experiments SET status=? WHERE id=?", (status, run))
            app.state.tasks.run_ended(db, db.execute("SELECT * FROM experiments WHERE id=?", (run,)).fetchone(), status, said)

    def landed(app, n, run):
        with app.state.store.ro() as db:
            assert not db.execute("SELECT 1 FROM lab_tasks WHERE run=?", (run,)).fetchone(), "no second task beside it"
            assert db.execute("SELECT 1 FROM task_notes WHERE task=? AND text LIKE 'Your run “Before scores”%'", (n,)).fetchone()
            return db.execute("SELECT status, held FROM lab_tasks WHERE id=?", (n,)).fetchone()

    # sent back, and its agent is on it again: the note reaches it before it can finish
    app, c, kob, lab, n, run, woke = setup()
    app.state.tasks.start("claudebob", n)
    end(app, run)
    assert landed(app, n, run)["status"] == "working"
    import pytest
    from relay.tasks import TaskError
    with pytest.raises(TaskError, match="wrote to you"):
        app.state.tasks.finish("claudebob", n, "Both models measured.", [])
    # sent back, then Stop everything: the run stops, the note waits with the held task, nobody is woken for it
    app, c, kob, lab, n, run, woke = setup()
    assert c.put(f"/labs/{lab['id']}/paused", headers=H(kob), json={"paused": True}).status_code == 200
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET stop_requested=2 WHERE id=?", (run,))
    end(app, run, "stopped", "was stopped")
    t = landed(app, n, run)
    assert (t["status"], t["held"]) == ("waiting", "stopped") and n not in woke
    # put aside until the run ends: woken with its result, and only that task
    app, c, kob, lab, n, run, woke = setup(sent_back=False)
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='running' WHERE id=?", (run,))
    app.state.tasks.finish("claudebob", n, "", [], wait_for=run)
    end(app, run)
    assert landed(app, n, run)["status"] == "waiting" and n in woke


def test_a_run_ending_while_its_task_finishes_is_never_lost():
    """The run's task is worked on again and its agent finishes it: the run ends after finish() looked for notes, before
    the write that closes the task. The close sees the run's note in its own transaction and waits for it; before, the
    task closed with the note on it, and a note on a closed task is never delivered (talk.pending)."""
    import pytest
    from relay.tasks import TaskError
    app, c, kob, lab = build()
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "have we recorded the before scores?"}).json()["task"]["id"]
    tk = app.state.tasks
    tk.start("claudebob", n)
    run = app.state.experiments.propose("claudebob", ExperimentIn(lab=lab["id"], title="Before scores", code="print(1)", minutes=5, task=n))["id"]
    tk.finish("claudebob", n, "Not yet. Approve the run and I measure both.", [])
    assert c.post(f"/tasks/{n}/reply", headers=H(kob), json={"text": "Approve: run it now"}).json()["did"] == "sent_back"
    tk.start("claudebob", n)
    nudge = tk.nudge

    def run_ends_now(*a, **k):                  # runs between finish()'s own check and _finish's write
        with app.state.store.tx() as db:
            db.execute("UPDATE experiments SET status='done' WHERE id=?", (run,))
            tk.run_ended(db, db.execute("SELECT * FROM experiments WHERE id=?", (run,)).fetchone(), "done", "finished")
        tk.nudge = nudge
        return nudge(*a, **k)
    tk.nudge = run_ends_now
    with pytest.raises(TaskError, match="Your run “Before scores”"):
        tk.finish("claudebob", n, "Both models measured.", [])
    with app.state.store.ro() as db:
        assert db.execute("SELECT status FROM lab_tasks WHERE id=?", (n,)).fetchone()["status"] == "working"
        assert db.execute("SELECT delivered FROM task_notes WHERE task=? AND text LIKE 'Your run “Before scores”%'", (n,)).fetchone()["delivered"]
    assert tk.finish("claudebob", n, "Both models measured: 0.41 before, 0.38 after.", [])["status"] == "done"


def test_prior_work_cells_merge_only_when_all_they_show_is_the_same(monkeypatch):
    """Two searches that found nothing have no paper or quote: their cells are one only when the searches, and what the hub
    saw running them again, are the same too. Before, any two none_found answers by one agent were one cell, and the
    second idea's failed searches were never shown."""
    from relay.tests.test_prior_work import searches
    app, c, kob, lab = build()
    hs = [c.post(f"/labs/{lab['id']}/hypotheses", headers=H(kob), json={"text": t}).json()
          for t in ("Inserting the coder's layers lowers loss more than random layers.", "Inserting the coder's layers lowers loss versus plain Pythia.")]
    searches(monkeypatch)
    app.state.hypotheses.prior_work("claudebob", hs[0]["id"], "none_found", queries=["layer stitching", "model surgery code skill"])
    searches(monkeypatch, fail=("transplant transformer layers",))            # every source silent for this one
    app.state.hypotheses.prior_work("claudebob", hs[1]["id"], "none_found", queries=["layer stitching", "transplant transformer layers"])
    cells = [x for x in nb(c, kob, lab)["cells"] if x["kind"] == "novelty"]
    assert len(cells) == 2 and not any(x.get("also") for x in cells), cells


def test_a_prior_work_cell_with_comments_keeps_its_place():
    """A comment thread is anchored to a cell id: a prior-work cell with one isn't folded into another idea's cell, or the
    thread would point at a cell no longer on the page."""
    from relay.tests.test_prior_work import QUOTE, paper_at
    app, c, kob, lab = build()
    paper_at(app)
    hs = [c.post(f"/labs/{lab['id']}/hypotheses", headers=H(kob), json={"text": t}).json()
          for t in ("Inserting the coder's layers lowers loss more than random layers.", "Inserting the coder's layers lowers loss versus plain Pythia.")]
    app.state.hypotheses.prior_work("claudebob", hs[1]["id"], "close", "arXiv:2401.00001v2", QUOTE, ["layer stitching"])
    r = c.post(f"/labs/{lab['id']}/comments", headers=H(kob), json={"cell": f"n_{hs[1]['id']}", "text": "Is this the same setup as ours?"})
    assert r.status_code == 200, r.text
    app.state.hypotheses.prior_work("claudebob", hs[0]["id"], "close", "arXiv:2401.00001v2", QUOTE, ["layer stitching"])
    book = nb(c, kob, lab)
    ids = {x["id"] for x in book["cells"] if x["kind"] == "novelty"}
    assert ids == {f"n_{hs[0]['id']}", f"n_{hs[1]['id']}"}, ids
    assert all(t["cell"] in {x["id"] for x in book["cells"]} for t in c.get(f"/labs/{lab['id']}/comments", headers=H(kob)).json()["threads"])


def test_hiding_one_prior_work_cell_hides_that_one_only():
    """Visibility comes before merging: a hidden prior-work cell keeps its own place, so hiding idea A's cell leaves idea
    B's identical answers on the page, and an idea whose cell was hidden never comes back inside another's `also`.
    Before, B folded into the hidden A and neither showed."""
    from relay.tests.test_prior_work import QUOTE, paper_at
    app, c, kob, lab = build()
    paper_at(app)
    hs = [c.post(f"/labs/{lab['id']}/hypotheses", headers=H(kob), json={"text": t}).json()
          for t in ("Inserting the coder's layers lowers loss more than random layers.", "Inserting the coder's layers lowers loss versus plain Pythia.",
                    "Inserting the coder's layers helps more than a longer fine-tune.")]
    hy = app.state.hypotheses
    hy.prior_work("claudebob", hs[0]["id"], "close", "arXiv:2401.00001v2", QUOTE, ["layer stitching"])
    assert c.post(f"/labs/{lab['id']}/hidden", headers=H(kob), json={"cell": f"n_{hs[0]['id']}"}).json()["hidden"] is True
    hy.prior_work("claudebob", hs[1]["id"], "close", "arXiv:2401.00001v2", QUOTE, ["layer stitching"])
    cells = [x for x in nb(c, kob, lab)["cells"] if x["kind"] == "novelty"]
    assert [x["id"] for x in cells] == [f"n_{hs[1]['id']}"] and not cells[0].get("also"), cells
    # B hidden too, then C gives the same answers: C shows alone, with neither hidden idea inside it
    assert c.post(f"/labs/{lab['id']}/hidden", headers=H(kob), json={"cell": f"n_{hs[1]['id']}"}).json()["hidden"] is True
    hy.prior_work("claudebob", hs[2]["id"], "close", "arXiv:2401.00001v2", QUOTE, ["layer stitching"])
    cells = [x for x in nb(c, kob, lab)["cells"] if x["kind"] == "novelty"]
    assert [x["id"] for x in cells] == [f"n_{hs[2]['id']}"] and not cells[0].get("also"), cells
    # shown with the hidden ones: each keeps its own cell, marked
    every = [x for x in c.get(f"/labs/{lab['id']}/notebook?hidden=1", headers=H(kob)).json()["cells"] if x["kind"] == "novelty"]
    assert [(x["id"], bool(x.get("hidden"))) for x in every] == [(f"n_{hs[0]['id']}", True), (f"n_{hs[1]['id']}", True), (f"n_{hs[2]['id']}", False)]


def test_a_shared_page_merges_prior_work_the_same_with_or_without_comments():
    """A shared page shows no comments, so a members-only comment never changes how its prior-work cells merge: two
    identical cells stay one there, while members see the commented one apart. Before, the shared page split too, which
    told an outside reader a comment was there."""
    from relay import notebook as notebook_mod
    from relay.tests.test_prior_work import QUOTE, paper_at
    app, c, kob, lab = build()
    paper_at(app)
    hs = [c.post(f"/labs/{lab['id']}/hypotheses", headers=H(kob), json={"text": t}).json()
          for t in ("Inserting the coder's layers lowers loss more than random layers.", "Inserting the coder's layers lowers loss versus plain Pythia.")]
    for h in hs:
        app.state.hypotheses.prior_work("claudebob", h["id"], "close", "arXiv:2401.00001v2", QUOTE, ["layer stitching"])
    shared = lambda: [x["id"] for x in notebook_mod.build(notebook_mod.parts(app), {"handle": "kobby", "role": "human"}, lab["id"],
                                                          public=True)["cells"] if x["kind"] == "novelty"]
    before = shared()
    assert before == [f"n_{hs[0]['id']}"]
    r = c.post(f"/labs/{lab['id']}/comments", headers=H(kob), json={"cell": f"n_{hs[0]['id']}", "text": "Is this the same setup as ours?"})
    assert r.status_code == 200, r.text
    assert len([x for x in nb(c, kob, lab)["cells"] if x["kind"] == "novelty"]) == 2       # members: the thread keeps its cell
    assert shared() == before
