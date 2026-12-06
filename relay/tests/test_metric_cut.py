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
    assert 0 < k < len(printed) and got == printed[:k]
    assert out[out.index(X.CUT_END):].count("METRIC ") > 0          # the end of the log still shows its lines, but only
    # the first ones printed count: a line after a full block could repeat one whose first value was dropped


def test_a_line_cut_in_two_is_never_read_as_a_number():
    log = "x\nMETRIC name=m value=123456789" + "9" * 3000          # its end not here yet: the cut goes through it
    out = X.cut_log(log, 500)
    assert len(out) <= 500 and parse_metrics(out) == [] and out.endswith("9" * 100)


def _firsts(ms):
    out = {}
    for m in ms:
        out.setdefault((m["name"], m["arm"], m["seed"]), m["value"])
    return out


def test_whatever_is_cut_every_number_counted_is_the_first_one_printed():
    """Random logs, cut many times at random sizes: a value that counts for an (arm, seed) is always the first value
    the run printed for it, even when the block runs out of room (then the end of the log doesn't count)."""
    import random
    rnd = random.Random(7)
    for _ in range(200):
        log, raw = "", ""
        cap = rnd.choice([600, 1000, 2500])
        for _ in range(rnd.randint(20, 120)):
            k = rnd.random()
            if k < 0.4:
                line = f"METRIC name={rnd.choice(['ece', 'diag'])} value={rnd.randint(0, 99)} seed={rnd.randint(0, 4)} arm={rnd.choice('ab')}" \
                       + (" pad=" + "p" * rnd.randint(0, 120) if rnd.random() < 0.3 else "") + "\n"
            elif k < 0.5:
                line = "z" * rnd.randint(cap // 2, cap * 2) + rnd.choice(["\n", ""])      # a line too long to keep whole
            else:
                line = "noise " + "y" * rnd.randint(0, 80) + "\n"
            raw += line
            log = X.cut_log(log + line, cap)
            assert len(log) <= cap
        first, got = _firsts(parse_metrics(raw)), _firsts(parse_metrics(log))
        assert all(first[k] == v for k, v in got.items()), (got, first)


def test_a_full_block_lets_no_later_reprint_count():
    """Codex's case: diagnostic numbers fill the block, the test's first values are dropped, a reprint lands in the end."""
    diag = "".join(f"METRIC name=diag value={i} seed={i} arm=x pad={'p' * 60}\n" for i in range(30))
    log = diag + "METRIC name=ece value=0.19 seed=0 arm=anneal\n" + "q" * 2000 + "\nMETRIC name=ece value=0.10 seed=0 arm=anneal\n"
    out = X.cut_log(log, 3000)
    assert X.CUT_FULL in out and "value=0.10" in out                   # still shown, at the end of the log
    assert all(m["name"] == "diag" for m in parse_metrics(out))       # but only the block counts


def test_a_line_cut_where_an_inline_metric_starts_is_not_read_as_a_number():
    for pad in range(0, 300):                                     # somewhere the cut lands right on METRIC
        log = "x" * 600 + "METRIC name=m value=1 seed=0 arm=a pad=" + "p" * pad   # inside a line, never at its start
        assert parse_metrics(log) == []
        out = X.cut_log(log, 400)
        assert len(out) <= 400 and parse_metrics(out) == []


def test_a_line_longer_than_the_cap_keeps_its_end():
    out = X.cut_log("start\n" + "a" * 5000 + " Error: boom\n", 1000)
    assert len(out) <= 1000 and out.endswith("Error: boom\n")


def test_blank_lines_dont_make_a_cut_slow():
    import time
    log = "Cloud machine\n" + "\n" * 16000 + "ordinary training progress\n" * 8000
    t0 = time.perf_counter()
    out = X.cut_log(log, X.CLOUD_LOG_MAX)
    parse_metrics(log)
    assert len(out) <= X.CLOUD_LOG_MAX and time.perf_counter() - t0 < 0.5
