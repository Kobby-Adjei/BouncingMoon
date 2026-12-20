"""The notebook read: a lab's record as cells in the order it happened, with the numbers under each verdict."""
import re

from relay import notebook as NB
from relay.tests.test_hosted import H, SCRIPT, SEEN, lab, setup, until  # noqa: F401  (lab is a fixture)
from relay.tests.test_hypotheses import board, give, opened  # noqa: F401  (board is a fixture)


def cloud(c, app, kobby, labx):
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"})
    with app.state.store.ro() as cx:
        return cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()


def metric_code(base, new, first=0):
    return "\n".join([f"print('METRIC name=ece value={v} seed={first + i} arm=smooth')" for i, v in enumerate(base)]
                     + [f"print('METRIC name=ece value={v} seed={first + i} arm=anneal')" for i, v in enumerate(new)] + ["print('done')"])


def test_a_blank_notebook_is_its_question_and_the_people_in_it(board):
    c, app, kobby, labx = board
    nb = c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()
    assert nb["lab"]["question"] == "Does short-first help?" and nb["me"] == {"handle": "kobby", "head": True, "member": True, "person": True}
    assert nb["ideas"] == [] and [x["kind"] for x in nb["cells"]] == []
    assert nb["people"]["claude"]["company"] == "anthropic" and nb["people"]["gpt"]["company"] == "openai"
    assert nb["people"]["kobby"]["person"] is True and nb["people"]["claude"]["model"] == "Claude Opus 5.5"
    # nothing in the read changes by itself: when a member was last seen isn't in it (it made a quiet notebook read as
    # changed every 15 seconds, so the app polled it every 4 and redrew it)
    assert all("last_seen" not in m and "active" in m for m in nb["lab"]["members"])
    # only for the lab's own people, and never the setup code
    assert c.get(f"/labs/{labx['id']}/notebook", headers=H("admin-test-token")).status_code in (401, 403)
    assert c.get("/labs/lab_nope/notebook", headers=H(kobby)).status_code == 400


def test_cells_come_in_the_order_the_work_happened(board):
    c, app, kobby, labx = board
    row = cloud(c, app, kobby, labx)
    h = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={
        "text": "Annealing lowers calibration error under shift", "metric": "ece", "arm": "anneal", "baseline": "smooth",
        "higher": False, "seeds": 5, "predicted": 0.01}).json()
    n = give(app, labx["id"], "claude", "Run it with 5 seeds per arm.", hypothesis=h["id"])
    out = app.state.cloud.run_code("claude", row, n, metric_code([0.171, 0.166, 0.178, 0.169, 0.174], [0.148, 0.143, 0.151, 0.146, 0.149]))
    ev = re.search(r"ev_[0-9a-f]{10}", out).group()
    app.state.cloud.close(n)
    app.state.tasks.finish("claude", n, "Annealing lowered ECE on every seed.", [], finding="supports",
                           claims=[{"text": "anneal beats smooth", "kind": "run", "evidence": ev, "quote": "done"}])
    k = give(app, labx["id"], "gpt", "Check the run.", checks=n)
    app.state.hosted.call("gpt", {"id": labx["id"], "thread": labx["thread"], "head": "kobby"}, "experiment_status", {"id": "code_run:1", "task": k}, k)
    app.state.tasks.finish("gpt", k, "Opened the run: the numbers are its own.", [], "holds")
    nb = c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()
    kinds = [x["kind"] for x in nb["cells"]]
    assert kinds == ["idea", "novelty", "task", "run", "verdict", "check"], kinds      # the paper check its lock asked for
    idea = nb["ideas"][0]
    assert idea["label"] == "H1" and idea["declared_at"] and idea["test"]["seeds"] == 5 and idea["status"] == "survived"
    # the numbers under the verdict are the gate's own rows, with its own arithmetic
    st = idea["stats"]
    assert st["arms"]["anneal"]["n"] == 5 and round(st["arms"]["smooth"]["mean"], 4) == 0.1716 and round(st["arms"]["anneal"]["sd"], 4) == 0.0030
    assert round(st["diff"], 4) == -0.0242 and round(st["t"], 1) == -9.8 and 6.5 < st["df"] < 7.5
    assert st["ci"][0] < st["diff"] < st["ci"][1] < 0                                  # the whole interval is below zero
    assert idea["gates"]["code"]["test"]["p_win"] < 0.001 and idea["gates"]["rival"]["state"] == "pass"
    run = next(x for x in nb["cells"] if x["kind"] == "run")
    assert run["by"] == "claude" and run["ref"] == "code_run:1" and run["idea"] == h["id"] and "METRIC name=ece value=0.171 seed=0 arm=smooth" in run["stdout"]
    assert "print('METRIC" in run["code"] and run["exit_code"] == 0
    task = next(x for x in nb["cells"] if x["kind"] == "task")
    assert task["by"] == "claude" and task["finding"] == "supports" and task["claims"][0]["kind"] == "run" and task["checks"][0]["by"] == "gpt"
    check = next(x for x in nb["cells"] if x["kind"] == "check")
    assert check["by"] == "gpt" and check["verdict"] == "holds" and check["idea"] == h["id"] and check["of_by"] == "claude"
    verdict = next(x for x in nb["cells"] if x["kind"] == "verdict")
    assert verdict["idea"] == h["id"] and verdict["time"] >= run["time"]


def test_a_search_for_prior_work_shows_while_it_is_open(board):
    c, app, kobby, labx = board
    h = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": "Short-first helps a 1B model"}).json()
    c.post(f"/hypotheses/{h['id']}/prior-work/ask", headers=H(kobby), json={"to": "gpt"})
    nb = c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()
    assert [x["kind"] for x in nb["cells"]] == ["idea", "novelty"]                      # the typed task isn't a cell of its own
    nv = nb["cells"][1]
    assert nv["idea"] == h["id"] and nv["by"] == "gpt" and nv["pending"][0]["owner"] == "gpt"


def test_a_run_that_waits_for_an_ok_is_a_cell_with_its_code(board):
    c, app, kobby, labx = board
    cloud(c, app, kobby, labx)
    e = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Count to three", "code": "print(1 + 2)", "minutes": 2}).json()
    nb = c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()
    cell = next(x for x in nb["cells"] if x["kind"] == "experiment")
    assert cell["id"] == e["id"] and cell["status"] == "proposed" and cell["code"] == "print(1 + 2)" and cell["by"] == "kobby"


def test_the_numbers_under_a_verdict():
    assert NB.stats(None) is None and NB.stats({"rows": []}) is None
    rows = [{"arm": "a", "value": v} for v in (1.0, 2.0, 3.0)] + [{"arm": "b", "value": v} for v in (2.0, 2.0, 2.0)]
    flat = NB.stats({"arm": "a", "baseline": "b", "rows": rows})
    assert flat["diff"] == 0 and flat["t"] is None and flat["ci"] is None           # an arm that never varied: no t, as the gate says
    one = NB.stats({"arm": "a", "baseline": "b", "rows": rows[:1]})
    assert one["arms"]["a"] == {"n": 1, "mean": 1.0, "sd": None} and one["diff"] is None
    assert 2.7 < NB._t_crit(4) < 2.8 and 1.95 < NB._t_crit(1000) < 1.97             # 2.776 and 1.962 in the tables
