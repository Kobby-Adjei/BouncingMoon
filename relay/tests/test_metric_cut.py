"""A long run's log is cut to its end (experiments.cut_log), but every METRIC line of the part cut stays in the stored
log, in the order printed. The stored log is what the code gate counts and what a receipt pins, so: an early number
still counts, the first value per (arm, seed) is still the first one printed, a planted late reprint can't win the
gate, and a receipt still verifies offline from the stored text alone."""
import json

from relay import experiments as X
from relay import receipt as RC
from relay.hypotheses import parse_metrics
from relay.tests.test_hosted import H
from relay.tests.test_hypotheses import board  # noqa: F401  (board is a fixture)
from relay.tests.test_lineage import idea, ran
from relay.tests.test_notebook import cloud

FILL = "print('\\n'.join(f'[step {j:05d}] loss=0.4 grad_norm=1.2345 lr=0.0003 ' + 'x' * 40 for j in range(3000)))"   # ~300 KB


def prints(*rows):
    return "\n".join(f"print('METRIC name=ece value={v} seed={s} arm={a}')" for a, s, v in rows)


def counted(app, eid):
    with app.state.store.ro() as cx:
        return [(m["arm"], m["seed"], m["value"]) for m in cx.execute("SELECT arm, seed, value FROM metrics WHERE run=? ORDER BY id", (eid,))]


def stored(app, eid):
    with app.state.store.ro() as cx:
        return cx.execute("SELECT log FROM experiments WHERE id=?", (eid,)).fetchone()["log"]


EARLY_SMOOTH = [("smooth", i, v) for i, v in enumerate([0.171, 0.166, 0.178])]
EARLY_ANNEAL = [("anneal", i, v) for i, v in enumerate([0.148, 0.143, 0.151])]


def test_early_metric_lines_survive_a_long_cloud_log_and_still_count(board):
    c, app, kobby, labx = board
    cloud(c, app, kobby, labx)
    h = idea(c, kobby, labx)
    x = ran(c, kobby, labx, prints(*EARLY_SMOOTH, *EARLY_ANNEAL) + "\n" + FILL + "\nprint('done')", hypothesis=h["id"])
    log = stored(app, x["id"])
    assert len(log) <= X.CLOUD_LOG_MAX and log.startswith(X.CUT_HEAD) and log.rstrip().endswith("done")
    assert len(counted(app, x["id"])) == 6                         # every number it printed, counted
    test = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["gates"]["code"]["test"]
    assert len(test["rows"]) == 6


def test_planted_late_reprint_after_the_cut_does_not_win_the_gate(board):
    """Planted false: the run prints the true numbers first (anneal is worse), then 300 KB, then the same (arm, seed)
    again with anneal far better. Before, the cut dropped the first print and the late one counted: a false pass."""
    c, app, kobby, labx = board
    cloud(c, app, kobby, labx)
    h = idea(c, kobby, labx)
    first = [("smooth", i, v) for i, v in enumerate([0.150, 0.152, 0.149])] + [("anneal", i, v) for i, v in enumerate([0.190, 0.192, 0.188])]
    late = [("smooth", i, v) for i, v in enumerate([0.170, 0.171, 0.169])] + [("anneal", i, v) for i, v in enumerate([0.100, 0.101, 0.099])]
    x = ran(c, kobby, labx, prints(*first) + "\n" + FILL + "\n" + prints(*late), hypothesis=h["id"])
    code = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["gates"]["code"]
    assert code["state"] != "pass", code
    rows = {(r["arm"], str(r["seed"])): r["value"] for r in code["test"]["rows"]}
    assert rows == {(a, str(s)): v for a, s, v in first}              # the first value per (arm, seed) stands
    assert counted(app, x["id"])[:6] == [(a, str(s), v) for a, s, v in first]


def test_a_receipt_for_a_cut_log_verifies_offline_from_the_stored_text(board):
    c, app, kobby, labx = board
    cloud(c, app, kobby, labx)
    h = idea(c, kobby, labx)
    x = ran(c, kobby, labx, prints(*EARLY_SMOOTH, *EARLY_ANNEAL) + "\n" + FILL, hypothesis=h["id"])
    key = c.get("/v1/receipt-key").json()["key"]
    doc = json.loads(json.dumps(c.get(f"/hypotheses/{h['id']}/receipt", headers=H(kobby)).json()))
    assert len(doc["counted"]["eligible"]) == 6
    assert RC.verify(doc, key, outputs={x["id"]: stored(app, x["id"])}) == []


def test_a_log_within_the_cap_is_unchanged_and_the_block_carries_over_cuts():
    small = "a\nMETRIC name=m value=1 seed=0 arm=a\n"
    assert X.cut_log(small, 1000) == small
    log, printed = "", []
    for i in range(400):                                           # cut many times, a line at a time
        line = f"METRIC name=m value={i} seed={i} arm=a\n" if i % 10 == 0 else f"noise {i} " + "y" * 60 + "\n"
        printed += parse_metrics(line)
        log = X.cut_log(log + line, 4000)
        assert len(log) <= 4000
    assert log.startswith(X.CUT_HEAD) and parse_metrics(log) == printed   # every number, once, in print order
    assert log.rstrip().endswith("y" * 60)


def test_the_block_has_a_limit_and_says_when_it_was_reached():
    log = "".join(f"METRIC name=m value={i} seed={i} arm=a\n" for i in range(200))
    out = X.cut_log(log + "z" * 50 + "\n", 1000)
    assert len(out) <= 1000 and X.CUT_FULL in out
    got, printed = parse_metrics(out), parse_metrics(log)
    k = out[:out.index(X.CUT_FULL)].count("\nMETRIC ")
    assert 0 < k < len(got) and got[:k] == printed[:k] and got[k:] == printed[len(printed) - (len(got) - k):]
    # the first ones printed, then (after the line saying some were cut) the end of the log, in order


def test_a_line_cut_in_two_is_never_read_as_a_number():
    log = "x\nMETRIC name=m value=123456789" + "9" * 3000          # its end not here yet: the cut goes through it
    out = X.cut_log(log, 500)
    assert len(out) <= 500 and parse_metrics(out) == [] and out.endswith("9" * 100)
