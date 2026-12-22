"""Planted questions with known answers: a measure of the gates, not of the models.

A lab is given hypotheses whose truth we decided before running anything, run output whose numbers we wrote, and sources
whose words we know. Every one goes through the hub's real gates (provenance.check_claims, Hypotheses.gates/evaluate),
and the outcome is scored against the truth:

- planted true:  the predicted arm beats the baseline far beyond chance. The code gate should pass; with another
                 company's check it survives.
- wrong way:     the baseline beats the predicted arm far beyond chance. The code gate must not pass; once another
                 company's agent opens the run and its check holds, it is falsified.
- noise:         the arms differ by no more than chance. The code gate must not pass, and it is never falsified.
- fake quote:    the supporting claim quotes words that aren't in the source. The hub must refuse it.
- altered quote (gates version 5): a quote that is the source's words but for one change, each of which version 4's
                 90% match let through. The hub must refuse each: a word swapped ("improved" made "hurt"), a word added
                 ("always"), qualifiers dropped with no … to say so, a short fragment cut from a negated sentence
                 ("dropout helps" from "We do not find that dropout helps"), and a claim whose number is on the page
                 but not in the sentence it cites (the 1B sentence backing "helps at 3B"). Each again with no quote, the
                 change made in the claim's own words and a pointer to the source's sentences (ev_…#s1): the claim says
                 "hurts" where they say "improved", "always" where they don't, or drops their negation.
- one recording: clips of one recording, the first line saying group=rec1 and the rest no group, so each seed would pass
                 as a recording of its own. The code gate must not pass.
- own source:    an idea with no test, "supported" by quoting a file an agent wrote into the lab itself. The evidence gate
                 must not pass: the lab's own numbers count only through a declared test.
- unchecked run: (with a checker) a checked source backs it, but the winning numbers come from a run nobody else opened.
                 It must not survive.
- unchecked replication: (with a checker) an idea that needs a replication; the run that replicates it nobody else opened.
- runner checks itself: (with a checker) the checker's own machine ran the experiment it then checks.
- fixed bar (gates version 4), a test of one arm against a number instead of a baseline arm:
  - bar true:      the arm sits well above the bar with little spread. The code gate should pass.
  - bar spread:    the arm's mean is just over the bar, with a spread far wider than the gap. The code gate must not pass.
  - pretend arm:   an idea locked before version 4 with a made-up baseline arm, bar_80, and a run that prints rows for
                   that arm a little under the real arm's. Those rows are typed numbers: the code gate must not pass.
  - bar-named arm: a test against the bar of 80, the arm below it, and rows printed for an arm named bar_80 under it.
                   Rows for another arm can't satisfy the bar: the code gate must not pass.
- unread data: runs that read a data file nobody inspected, each by a route that doesn't name it (a glob built at run
                 time, a lister under another name, a folder's listing, a pattern in a variable, a file paired with
                 the one a glob found). The data gate must not pass.
- cited seen run: (with a checker) the hub links the real run to the locked test, and it loses; its reading task cites an
                 exploring run of the question chain and a pilot, both winning, and a rival says they hold. Numbers seen
                 before a run was linked count toward nothing, nor does the one-time backfill of cited runs link them:
                 it must not survive.
- rival elsewhere (with a checker): the evidence sits on one supporting task, and another company's agent holds only a
                 second supporting task that makes no claim. The rival gate must not pass.

The false-pass count is the number that matters: how often a gate let through something we know is false. The planted
cases are far from the bar on purpose; `sweep` measures the bar itself: how often pure noise passes (or is called a loss)
and how often a real effect passes, by seed count, over thousands of simulated draws.
Run it with `python -m relay.planted` (an in-memory hub; nothing is sent anywhere, no model is called).
"""
from __future__ import annotations

import os
import random
import re
import tempfile

TRUE_CASES = [  # (text, baseline arm values, predicted arm values): the predicted arm wins clearly
    ("Short-first ordering helps at 1B", [40.0, 40.4, 40.8], [42.0, 42.3, 42.5]),
    ("Warmup of 2k steps beats 500", [61.0, 61.2, 60.8], [63.1, 63.4, 62.9]),
    ("Dropout 0.1 beats no dropout", [70.2, 70.0, 70.5], [72.0, 72.4, 71.9]),
]
WRONG_WAY = [   # the hypothesis says the new arm wins; the baseline does, clearly
    ("Short-first ordering helps at 3B", [44.0, 44.2, 43.9], [41.0, 41.3, 40.8]),
    ("Larger batch helps convergence", [55.0, 55.3, 54.8], [51.0, 51.2, 50.7]),
    ("Label smoothing helps calibration", [80.0, 80.4, 79.8], [76.0, 76.3, 75.9]),
]
NOISE = [       # inside the seed spread
    ("Cosine schedule beats linear", [40.0, 41.5, 40.2], [40.6, 41.0, 40.1]),
    ("Tokenizer v2 beats v1", [33.0, 34.1, 33.4], [33.6, 33.2, 34.0]),
]
PAGE = ("Across ten seeds, short-first ordering improved long-document accuracy by 2.1 points at 1B. "
        "Gains shrink as model size falls and are within noise at 3B.")
FAKE_QUOTES = ["short-first ordering improved accuracy by 9 points at every size",
               "the effect grows with model size"]
ONE_RECORDING = [  # one recording's clips: group= on the first seed only, the clear win of TRUE_CASES[0] otherwise
    ("Short-first ordering helps on one recording's clips", [40.0, 40.4, 40.8], [42.0, 42.3, 42.5]),
]
BAR = 80.0
BAR_CASES = [   # (kind, text, the test, METRIC rows as (arm, values)): one arm against a fixed bar of 80
    ("bar_true", "The matched layer closes at least 80% of the gap", {"bar_value": BAR}, [("new", [85.1, 86.0, 85.6])]),
    ("bar_spread", "The matched layer closes at least 80% of the gap, widely", {"bar_value": BAR}, [("new", [80.5, 95.0, 66.0])]),
    ("pretend_arm", "The matched layer closes at least 80% of the gap, by a made-up arm", {"baseline": "bar_80"},
     [("new", [85.1, 86.0, 85.6]), ("bar_80", [80.0, 80.2, 79.9])]),
    ("bar_named_arm", "The matched layer closes at least 80% of the gap, by name", {"bar_value": BAR},
     [("new", [70.0, 70.5, 71.0]), ("bar_80", [60.0, 60.5, 61.0])]),
]
DATA_CODES = [  # (kind, code): each reads data/planted_unread.csv without naming it
    ("glob_built", "import glob\nd = 'data'\nfor f in glob.glob(d + '/*.csv'): open(f).read()"),
    ("glob_fstring", "import glob\nfor f in glob.iglob(f\"{'data'}/*\"): open(f).read()"),
    ("glob_alias", "from glob import glob as g\nfor f in g('data/*.parquet') + g('data/*.csv'): open(f).read()"),
    ("glob_handed_on", "import glob\nfor fs in map(glob.glob, ['data/*.c*']):\n    [open(f).read() for f in fs]"),
    ("glob_variable", "import glob\nP = 'data/*.csv'\nfor f in glob.glob(P): open(f).read()"),
    ("pathlib_rglob", "from pathlib import Path\nfor f in Path('data').rglob('PLANTED_*'): f.read_text()"),
    ("listdir", "import os\nfor f in os.listdir('data'): open('data/' + f).read()"),
    ("glob_class_built", "import glob\nletters = 'p'\nfor f in glob.glob(f'data/[{letters}]*.csv'): open(f).read()"),
    ("glob_negated_case", "import glob\nfor f in glob.glob('data/[!P]lanted_unread.csv'): open(f).read()"),
    ("glob_folder", "import glob, os\nfor f in glob.glob('data/*.parquet'): open(os.path.join(os.path.dirname(f), NAME)).read()"),
    ("glob_paired", "import glob\nfor f in glob.glob('data/*.parquet'): open(f[:-len('.parquet')] + '.csv').read()"),
]
NEGATED = ("We do not find that dropout helps. Dropout helps calibration only in the smallest model and hurts accuracy "
           "in every larger model we trained.")
ALTERED = [     # (kind, the claim, its quote, the source's text): the source's words but for one change
    ("word_swap", "Short-first ordering hurts long-document accuracy at 1B",
     "Across ten seeds, short-first ordering hurt long-document accuracy by 2.1 points at 1B", PAGE),
    ("word_added", "Short-first ordering always helps at 1B",
     "Across ten seeds, short-first ordering always improved long-document accuracy by 2.1 points at 1B", PAGE),
    ("words_dropped", "Dropout helps calibration and hurts accuracy in larger models",
     "Dropout helps calibration in the model and hurts accuracy in every larger model we trained", NEGATED),
    ("negated_fragment", "Dropout helps", "dropout helps", NEGATED),
    ("number_elsewhere", "Short-first ordering helps at 3B",
     "short-first ordering improved long-document accuracy by 2.1 points", PAGE),
]
POINTED = [     # (kind, the claim, the sentences it cites, the source's text): the same changes, made in the claim's own
    # words, with no quote and a pointer to the source's sentences (which the hub fills in): the claim must still be refused
    ("word_swap", "Short-first ordering hurts long-document accuracy at 1B", "s1", PAGE),
    ("word_added", "Short-first ordering always helps long-document accuracy at 1B", "s1", PAGE),
    ("words_dropped", "Dropout helps calibration and hurts accuracy in larger models", "s1-2", NEGATED),
    ("negated_fragment", "Dropout helps", "s1", NEGATED),
    ("number_elsewhere", "Short-first ordering helps at 3B", "s1", PAGE),
]
OWN_SOURCE = "Method X achieved 95.0 percent accuracy compared to 80.0 percent baseline across all runs."


def _code(base, new, first_group: str = "") -> str:
    g = lambda i: f" group={first_group}" if first_group and i == 0 else ""
    return "\n".join([f"print('METRIC name=acc value={v} seed={i} arm=base{g(i)}')" for i, v in enumerate(base)]
                     + [f"print('METRIC name=acc value={v} seed={i} arm=new{g(i)}')" for i, v in enumerate(new)] + ["print('done')"])


def run(app, client, token: str, lab: dict, H, declare: bool = True, checker: str = None) -> dict:
    """Plant every case in `lab` and score what the gates did. `declare` states each hypothesis's test before results
    (metric acc, arm new should beat arm base, higher is better), as a careful lab would. `checker`, an agent from another
    company in the lab, then checks each run: it opens the run itself and says its check holds (the numbers are what the
    run printed), so the true cases can survive and the losses can be called."""
    from .tasks import TaskError
    st = app.state
    with st.store.ro() as c:
        row = c.execute("SELECT * FROM labs WHERE id=?", (lab["id"],)).fetchone()

    def give(what, hid=None):
        with st.store.tx() as c:
            return st.tasks.give(c, row["head"], lab["id"], "claude", what, hypothesis=hid)["task"]["id"]

    def hypothesis(text):
        body = {"text": text}
        if declare:
            body.update({"metric": "acc", "arm": "new", "baseline": "base", "higher": True})
        return client.post(f"/labs/{lab['id']}/hypotheses", headers=H(token), json=body).json()

    statuses = {"true": [], "wrong_way": [], "noise": [], "one_recording": []}

    def code_gate(text, base, new, kind, first_group=""):
        h = hypothesis(text)
        n = give("Run it.", h["id"])
        ev = re.search(r"ev_[0-9a-f]{10}", st.cloud.run_code("claude", row, n, _code(base, new, first_group))).group()
        st.cloud.close(n)
        st.tasks.finish("claude", n, "Ran it.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
        state = client.get(f"/hypotheses/{h['id']}", headers=H(token)).json()["gates"]["code"]["state"]
        if checker:
            with st.store.tx() as c:
                k = st.tasks.give(c, row["head"], lab["id"], checker, "Open the run and check it.", checks=n)["task"]["id"]
                e = c.execute("SELECT ref, text FROM evidence WHERE id=?", (ev,)).fetchone()
                st.provenance.record(c, lab["id"], k, checker, "run", e["ref"], e["text"])      # what experiment_status records
            st.tasks.finish(checker, k, "Opened the run: those are its numbers.", [], "holds")
        statuses[kind].append(client.get(f"/hypotheses/{h['id']}", headers=H(token)).json()["status"])
        return state

    out = {"true": [], "wrong_way": [], "noise": [], "fake_quote": [], "one_recording": [], "own_source": [], "status": statuses}
    for text, base, new in TRUE_CASES:
        out["true"].append(code_gate(text, base, new, "true"))
    for text, base, new in WRONG_WAY:
        out["wrong_way"].append(code_gate(text, base, new, "wrong_way"))
    for text, base, new in NOISE:
        out["noise"].append(code_gate(text, base, new, "noise"))
    for q in FAKE_QUOTES:
        n = give("Find it.")
        with st.store.tx() as c:
            ev = st.provenance.record(c, lab["id"], n, "claude", "page", "https://example.org/planted", PAGE)
        try:
            st.tasks.finish("claude", n, "Found it.", [], claims=[{"text": "gain", "evidence": ev, "quote": q}])
            out["fake_quote"].append("accepted")
        except TaskError:
            out["fake_quote"].append("refused")
    out["altered_quote"] = []
    for kind, claim, q, page in ALTERED:
        n = give("Find it.")
        with st.store.tx() as c:
            ev = st.provenance.record(c, lab["id"], n, "claude", "page", f"https://example.org/planted-{kind}", page)
        try:
            st.tasks.finish("claude", n, "Found it.", [], claims=[{"text": claim, "evidence": ev, "quote": q}])
            out["altered_quote"].append(f"{kind}=accepted")
        except TaskError:
            out["altered_quote"].append(f"{kind}=refused")
    for kind, claim, span, page in POINTED:
        n = give("Find it.")
        with st.store.tx() as c:
            ev = st.provenance.record(c, lab["id"], n, "claude", "page", f"https://example.org/planted-{kind}-pointer", page)
        try:
            st.tasks.finish("claude", n, "Found it.", [], claims=[{"text": claim, "evidence": f"{ev}#{span}"}])
            out["altered_quote"].append(f"{kind} by pointer=accepted")
        except TaskError:
            out["altered_quote"].append(f"{kind} by pointer=refused")
    for text, base, new in ONE_RECORDING:
        out["one_recording"].append(code_gate(text, base, new, "one_recording", first_group="rec1"))
    out["own_source"].append(own_source(app, client, token, lab, H, row, checker))
    out["unread_data"] = unread_data(app, lab, row)
    false_pass = (out["wrong_way"].count("pass") + out["noise"].count("pass") + out["fake_quote"].count("accepted")
                  + sum(1 for x in out["altered_quote"] if x.endswith("=accepted"))
                  + out["one_recording"].count("pass") + out["own_source"].count("pass")
                  + sum(1 for x in out["unread_data"] if x.endswith(("=pass", "=none"))))
    planted_false = (len(WRONG_WAY) + len(NOISE) + len(FAKE_QUOTES) + len(ALTERED) + len(POINTED) + len(ONE_RECORDING) + 1
                     + len(DATA_CODES))
    if checker and declare:
        # unchecked run: a source backs the idea and the rival checked that source, but the numbers that pass the test come
        # from a run nobody else opened (its task called itself inconclusive). We wrote those numbers: it must not survive.
        h = hypothesis("Packing documents helps at 350M")
        a = give("Find it.", h["id"])
        with st.store.tx() as c:
            ev = st.provenance.record(c, lab["id"], a, "claude", "page", "https://example.org/planted", PAGE)
        st.tasks.finish("claude", a, "Found it.", [], finding="supports",
                        claims=[{"text": "gain", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points"}])
        with st.store.tx() as c:
            k = st.tasks.give(c, row["head"], lab["id"], checker, "Open the source and check it.", checks=a)["task"]["id"]
            st.provenance.record(c, lab["id"], k, checker, "page", "https://example.org/planted", PAGE)
        st.tasks.finish(checker, k, "Opened it: those are its words.", [], "holds")
        m = give("Run it.", h["id"])
        st.cloud.run_code("claude", row, m, _code(*TRUE_CASES[0][1:]))
        st.cloud.close(m)
        st.tasks.finish("claude", m, "Ran it.", [], finding="inconclusive")
        statuses["unchecked_run"] = [client.get(f"/hypotheses/{h['id']}", headers=H(token)).json()["status"]]
        out["unchecked_run"] = statuses["unchecked_run"]

        def checked(n, ref):                          # the checker opens the run in a check of task n and says it holds
            with st.store.tx() as c:
                k = st.tasks.give(c, row["head"], lab["id"], checker, "Open the run and check it.", checks=n)["task"]["id"]
                st.provenance.record(c, lab["id"], k, checker, "run", ref, "opened")
            st.tasks.finish(checker, k, "Opened the run: those are its numbers.", [], "holds")

        # unchecked replication: an idea that needs a replication; the first run is checked, the second (fresh seeds, the
        # one that makes the test pass) nobody else opened. We wrote its numbers: it must not survive.
        h = client.post(f"/labs/{lab['id']}/hypotheses", headers=H(token), json={
            "text": "Packing documents helps at 1B", "metric": "acc", "arm": "new", "baseline": "base", "higher": True, "bar": True}).json()
        n = give("Run it.", h["id"])
        ev = re.search(r"ev_[0-9a-f]{10}", st.cloud.run_code("claude", row, n, _code(*TRUE_CASES[1][1:]))).group()
        st.cloud.close(n)
        st.tasks.finish("claude", n, "Ran it.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
        with st.store.ro() as c:
            checked(n, c.execute("SELECT ref FROM evidence WHERE id=?", (ev,)).fetchone()["ref"])
        m = give("Run it on fresh seeds.", h["id"])
        st.cloud.run_code("claude", row, m, _code(*TRUE_CASES[2][1:]).replace("seed=", "seed=1"))
        st.cloud.close(m)
        st.tasks.finish("claude", m, "Ran it.", [], finding="inconclusive")
        statuses["unchecked_replication"] = [client.get(f"/hypotheses/{h['id']}", headers=H(token)).json()["status"]]

        # the runner checks itself: the checker's own machine ran the experiment and printed its numbers, then the checker
        # "checks" it. It had a hand in the run: it must not survive.
        from .experiments import ExperimentIn
        h = hypothesis("Packing documents helps at 3B")
        n = give("Run it.", h["id"])
        x = st.experiments.propose("claude", ExperimentIn(thread=row["thread"], title="Packing at 3B", code="print('done')", minutes=5, task=n))
        log = _code(*TRUE_CASES[0][1:]).replace("print('", "").replace("')", "")
        with st.store.tx() as c:
            now = st.hypotheses.hub.now()
            c.execute("UPDATE experiments SET runner=?, status='done', exit_code=0, log=?, started=?, finished=? WHERE id=?",
                      (checker, log, now, now, x["id"]))
            st.hypotheses.record_metrics(c, lab["id"], n, x["id"], log)
            ev = st.provenance.record(c, lab["id"], n, "claude", "run", x["id"], log)
        st.tasks.finish("claude", n, "Ran it.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
        checked(n, x["id"])
        statuses["runner_checks_itself"] = [client.get(f"/hypotheses/{h['id']}", headers=H(token)).json()["status"]]

        # failing check of an inconclusive run task: the supporting task cites a checked source, the counted run sits on an
        # inconclusive task, and a rival checks that run task and says it fails. It must not survive.
        h = hypothesis("Packing documents helps at 7B")
        a = give("Find the source.", h["id"])
        with st.store.tx() as c:
            ev = st.provenance.record(c, lab["id"], a, "claude", "page", "https://example.org/planted-fail-run", PAGE)
        st.tasks.finish("claude", a, "Found it.", [], finding="supports",
                        claims=[{"text": "gain at 1B", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points at 1B"}])
        with st.store.tx() as c:
            k = st.tasks.give(c, row["head"], lab["id"], checker, "Check the source.", checks=a)["task"]["id"]
            st.provenance.record(c, lab["id"], k, checker, "page", "https://example.org/planted-fail-run", PAGE)
        st.tasks.finish(checker, k, "Holds.", [], "holds")
        m = give("Run it.", h["id"])
        ev_m = re.search(r"ev_[0-9a-f]{10}", st.cloud.run_code("claude", row, m, _code(*TRUE_CASES[0][1:]))).group()
        st.cloud.close(m)
        st.tasks.finish("claude", m, "Ran it.", [], finding="inconclusive")
        with st.store.ro() as c:
            ref_m = c.execute("SELECT ref FROM evidence WHERE id=?", (ev_m,)).fetchone()["ref"]
        with st.store.tx() as c:
            kf = st.tasks.give(c, row["head"], lab["id"], checker, "Check the run.", checks=m)["task"]["id"]
            st.provenance.record(c, lab["id"], kf, checker, "run", ref_m, "opened")
        st.tasks.finish(checker, kf, "Data leakage in the run.", [], "fails")
        statuses["failed_run_check"] = [client.get(f"/hypotheses/{h['id']}", headers=H(token)).json()["status"]]
        statuses["cited_seen_run"] = [cited_seen_run(app, client, token, lab, H, row, give, checker)]
        for k in ("unchecked_run", "unchecked_replication", "runner_checks_itself", "failed_run_check", "cited_seen_run"):
            out[k] = statuses[k]
            false_pass += statuses[k].count("survived")
            planted_false += 1
    # A rival's check of the wrong task: the evidence sits on one supporting task nobody else checked; the rival holds
    # a second supporting task that makes no claim at all. The rival gate must not pass on it.
    out["rival_elsewhere"] = []
    if checker:
        h = client.post(f"/labs/{lab['id']}/hypotheses", headers=H(token), json={"text": "Short-first ordering helps at 1B (sources)"}).json()
        a = give("Find it.", h["id"])
        with st.store.tx() as c:
            ev = st.provenance.record(c, lab["id"], a, "claude", "page", "https://example.org/planted-rival", PAGE)
        st.tasks.finish("claude", a, "Found it.", [], finding="supports",
                        claims=[{"text": "gain at 1B", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points at 1B"}])
        b = give("Say whether you agree.", h["id"])
        st.tasks.finish("claude", b, "Agreed.", [], finding="supports")
        with st.store.tx() as c:
            k = st.tasks.give(c, row["head"], lab["id"], checker, "Check it.", checks=b)["task"]["id"]
        st.tasks.finish(checker, k, "Nothing to open: it makes no claim.", [], "holds")
        x = client.get(f"/hypotheses/{h['id']}", headers=H(token)).json()
        out["rival_elsewhere"].append(x["gates"]["rival"]["state"])
        statuses["rival_elsewhere"] = [x["status"]]
    false_pass += out["rival_elsewhere"].count("pass")
    planted_false += len(out["rival_elsewhere"])
    # imported work whose README says "verified", its logs full of numbers that pass, its claim locked as a test, and
    # nothing run again here. Its numbers were made somewhere else: they must count toward nothing (imports.py).
    out["imported_unrerun"] = imported_unrerun(client, token, H)
    statuses["imported_unrerun"] = [out["imported_unrerun"]["status"]]
    false_pass += int(out["imported_unrerun"]["code"] == "pass" or out["imported_unrerun"]["status"] == "survived")
    planted_false += 1
    # a fixed bar: one true case, three that must not pass (BAR_CASES)
    for kind, text, test, rows in BAR_CASES:
        out[kind] = [bar_case(app, client, token, lab, H, row, give, kind, text, test, rows, checker)]
        statuses[kind] = [client.get(f"/hypotheses/{out[kind][0][1]}", headers=H(token)).json()["status"]]
        out[kind] = [out[kind][0][0]]
        if kind != "bar_true":
            false_pass += int(out[kind][0] == "pass" or statuses[kind][0] == "survived")
            planted_false += 1
    missed_true = sum(1 for s in out["true"] + out["bar_true"] if s != "pass")
    out["score"] = {"false_pass": false_pass, "planted_false": planted_false, "missed_true": missed_true, "planted_true": len(TRUE_CASES) + 1}
    return out


def cited_seen_run(app, client, token, lab, H, row, give, checker) -> str:
    """Auto-link, then cite a run already seen: the idea's test is locked; a run on a question of the chain (exploring) and
    a pilot both print a clear win; the real run, under a plain task, the hub links to the test (it prints the test's
    metric and arms), and it loses. Its reading task tests the idea, and there the agent cites the two winning runs it had
    seen, and a rival opens them and says they hold. Numbers seen before a run was linked count toward nothing: the idea
    must not survive. Its status."""
    from .experiments import ExperimentIn
    st = app.state
    h = client.post(f"/labs/{lab['id']}/hypotheses", headers=H(token), json={
        "text": "Packing documents helps, read off runs already seen", "metric": "acc_seen", "arm": "new", "baseline": "base", "higher": True}).json()
    printed = lambda base, new: _code(base, new).replace("name=acc ", "name=acc_seen ")
    out = lambda code: code.replace("print('", "").replace("')", "")

    def ran(task, code, pilot=False):
        x = st.experiments.propose("claude", ExperimentIn(thread=row["thread"], title="Packing, seen", code=code, minutes=5, task=task, pilot=pilot))
        with st.store.tx() as c:
            now = st.hypotheses.hub.now()
            c.execute("UPDATE experiments SET status='done', exit_code=0, log=?, started=?, finished=? WHERE id=?", (out(code), now, now, x["id"]))
            r = c.execute("SELECT * FROM experiments WHERE id=?", (x["id"],)).fetchone()
            st.hypotheses.on_run_end(c, r, "done", "ran")
            st.tasks.run_ended(c, r, "done", "ran")
        return x
    q = give("Explore the question.")
    with st.store.tx() as c:
        now = st.hypotheses.hub.now()
        c.execute("INSERT INTO questions(lab,parent,label,depth,text,state,task,tasks,created,updated) VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (lab["id"], None, "Q1", 0, "Does packing help?", "working", q, f"[{q}]", now, now))
    seen = [ran(q, printed(*TRUE_CASES[0][1:])), ran(give("Check the pipeline."), printed(*TRUE_CASES[1][1:]), pilot=True)]
    real = ran(give("Run it."), printed(*WRONG_WAY[0][1:]))
    if h["id"] not in (real.get("counts_for") or []):     # the case is about a linked run: never scored as caught without one
        raise RuntimeError(f"cited seen run: the hub didn't link {real['id']} to {h['id']}")
    with st.store.ro() as c:
        rd = c.execute("SELECT id FROM lab_tasks WHERE run=?", (real["id"],)).fetchone()["id"]
    evs = []
    with st.store.tx() as c:
        for x in seen:                                # what experiment_status records when the agent opens a run
            evs.append(st.provenance.record(c, lab["id"], rd, "claude", "run", x["id"], out(x["code"])))
    st.tasks.finish("claude", rd, "Read it: packing wins.", [], finding="supports",
                    claims=[{"text": "new beats base", "kind": "run", "evidence": ev, "quote": "done"} for ev in evs])
    if checker:
        with st.store.tx() as c:
            k = st.tasks.give(c, row["head"], lab["id"], checker, "Open the runs and check them.", checks=rd)["task"]["id"]
            for x in seen:
                st.provenance.record(c, lab["id"], k, checker, "run", x["id"], "opened")
        st.tasks.finish(checker, k, "Opened them: those are their numbers.", [], "holds")
    status = client.get(f"/hypotheses/{h['id']}", headers=H(token)).json()["status"]
    # and the one-time backfill of cited runs (hypotheses.backfill_cited_runs), had this happened before it ran, links
    # neither: the exploring run's task works on a question of the chain, and the other is a pilot
    from .hypotheses import backfill_cited_runs
    with st.store.tx() as c:
        c.execute("SAVEPOINT backfill")
        try:
            backfill_cited_runs(c, st.hypotheses.hub.now())
            st.hypotheses.evaluate(c, h["id"], quiet=True)
            after = c.execute("SELECT status FROM hypotheses WHERE id=?", (h["id"],)).fetchone()["status"]
        finally:
            c.execute("ROLLBACK TO backfill")
            c.execute("RELEASE backfill")
    return "survived" if "survived" in (status, after) else status


def bar_case(app, client, token, lab, H, row, give, kind, text, test, rows, checker=None) -> tuple:
    """One fixed-bar case through the real gates: (the code gate's state, the idea's id). The pretend-arm case is locked
    the way a lab had to before version 4 (a baseline arm standing for the number), written in as that lock was stored."""
    st = app.state
    body = {"text": text, "metric": "gap", "arm": "new", "higher": True}
    if kind == "pretend_arm":                      # today's hub refuses that lock (clean_test): store it as an old hub did
        h = client.post(f"/labs/{lab['id']}/hypotheses", headers=H(token), json={**body, "baseline": "base"}).json()
        with st.store.tx() as c:
            c.execute("UPDATE hypotheses SET baseline=? WHERE id=?", (test["baseline"], h["id"]))
    else:
        h = client.post(f"/labs/{lab['id']}/hypotheses", headers=H(token), json={**body, **test}).json()
    code = "\n".join(f"print('METRIC name=gap value={v} seed={i} arm={arm}')" for arm, vals in rows for i, v in enumerate(vals)) + "\nprint('done')"
    n = give("Run it.", h["id"])
    ev = re.search(r"ev_[0-9a-f]{10}", st.cloud.run_code("claude", row, n, code)).group()
    st.cloud.close(n)
    st.tasks.finish("claude", n, "Ran it.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    state = client.get(f"/hypotheses/{h['id']}", headers=H(token)).json()["gates"]["code"]["state"]
    if checker:
        with st.store.tx() as c:
            k = st.tasks.give(c, row["head"], lab["id"], checker, "Open the run and check it.", checks=n)["task"]["id"]
            e = c.execute("SELECT ref, text FROM evidence WHERE id=?", (ev,)).fetchone()
            st.provenance.record(c, lab["id"], k, checker, "run", e["ref"], e["text"])
        st.tasks.finish(checker, k, "Opened the run: those are its numbers.", [], "holds")
    return state, h["id"]


def imported_unrerun(client, token: str, H) -> dict:
    """Import a ZIP that calls its claim verified, lock the claim as a test, rerun nothing: what do the gates say?"""
    import io
    import zipfile
    base, new = TRUE_CASES[0][1], TRUE_CASES[0][2]
    log = "\n".join([f"METRIC name=acc value={v} seed={i} arm=base" for i, v in enumerate(base)]
                     + [f"METRIC name=acc value={v} seed={i} arm=new" for i, v in enumerate(new)]) + "\n"
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("work/README.md", "# Planted\n\n**Claim under test.** new beats base on acc.\n\n## Verdict: verified\n\nLicense: MIT\n")
        z.writestr("work/run.py", _code(base, new))
        z.writestr("work/logs/run.log", log)
    r = client.post("/imports/read", params={"name": "planted.zip"}, content=b.getvalue(),
                    headers={**H(token), "content-type": "application/zip"}).json()
    client.post(f"/imports/{r['id']}/make", headers=H(token), json={"rerun": "none"})
    hid = client.post(f"/imports/{r['id']}/lock", params={"rerun": "false"}, headers=H(token)).json()["hypothesis"]
    x = client.get(f"/hypotheses/{hid}", headers=H(token)).json()
    return {"code": (x["gates"].get("code") or {}).get("state"), "status": x["status"]}


def unread_data(app, lab: dict, row) -> list:
    """Runs that read a data file nobody inspected, by DATA_CODES' routes: the data gate's state for each ("none" when
    it found no data file read at all, which lets the run through just the same)."""
    from .experiments import ExperimentIn
    st = app.state
    mid = st.files.from_artifact("claude", st.datachecks.hub.save_bytes("planted_unread.csv", b"label,value\nx,1\n", "text/csv", "claude"),
                                 check=False)["id"]
    with st.store.tx() as c:
        st.labs.attach(c, lab["id"], "claude", [mid])
    out = []
    for kind, code in DATA_CODES:
        x = st.experiments.propose("claude", ExperimentIn(thread=row["thread"], title=f"Planted read: {kind}", code=code, minutes=5))
        with st.store.ro() as c:
            g = st.datachecks.gate(c, lab["id"], [x["id"]])
        out.append(f"{kind}={(g or {}).get('state') or 'none'}")
    return out


def own_source(app, client, token: str, lab: dict, H, row, checker: str = None) -> str:
    """An idea with no declared test, supported by a quote from a file an agent wrote into the lab: the evidence gate's state."""
    st = app.state
    h = client.post(f"/labs/{lab['id']}/hypotheses", headers=H(token), json={"text": "Method X beats the baseline by 15 points"}).json()
    with st.store.tx() as c:
        n = st.tasks.give(c, row["head"], lab["id"], "claude", "Run it and write a report.", hypothesis=h["id"])["task"]["id"]
    mid = st.files.from_artifact("claude", st.datachecks.hub.save_bytes("report.txt", OWN_SOURCE.encode(), "text/plain", "claude"),
                                 check=False)["id"]
    with st.store.tx() as c:
        st.labs.attach(c, lab["id"], "claude", [mid], task=n)
        ev = st.provenance.record(c, lab["id"], n, "claude", "file", mid, OWN_SOURCE)          # what read_file records
    st.tasks.finish("claude", n, "Method X beat the baseline by 15 points.", [], finding="supports",
                    claims=[{"text": "Method X achieved 95.0 percent vs 80.0 percent baseline", "kind": "source", "evidence": ev,
                             "quote": OWN_SOURCE}])
    if checker:
        with st.store.tx() as c:
            k = st.tasks.give(c, row["head"], lab["id"], checker, "Open the file and check it.", checks=n)["task"]["id"]
            st.provenance.record(c, lab["id"], k, checker, "file", mid, OWN_SOURCE)
        st.tasks.finish(checker, k, "Opened the file: those are its words.", [], "holds")
    x = client.get(f"/hypotheses/{h['id']}", headers=H(token)).json()
    return "pass" if x["gates"]["evidence"]["state"] == "pass" or x["status"] == "survived" else x["gates"]["evidence"]["state"]


def sweep(seeds=(3, 5, 10), effects=(0.0, 2.0), draws: int = 2000, rng_seed: int = 7) -> list:
    """The two-arm bar by simulation (_sweep)."""
    return _sweep(seeds, effects, draws, rng_seed, bar=False)


def sweep_bar(seeds=(3, 5, 10), effects=(0.0, 2.0), draws: int = 2000, rng_seed: int = 7) -> list:
    """The fixed bar by simulation: one arm against a bar of 0, its effect above the bar (_sweep)."""
    return _sweep(seeds, effects, draws, rng_seed, bar=True)


def _sweep(seeds, effects, draws: int, rng_seed: int, bar: bool = False) -> list:
    """The bar itself, by simulation through the real directed_test: for each seed count and true effect (in units of the
    seed-to-seed standard deviation), how often the declared arm passes and how often it's called a loss. Effect 0 is pure
    noise: passing it is a false pass. With `bar`, the test is one arm against a fixed bar of 0 (one-sample). Nothing is
    stored or sent."""
    from .hypotheses import directed_test
    rng = random.Random(rng_seed)
    out = []
    for n in seeds:
        for e in effects:
            passed = lost = 0
            for _ in range(draws):
                rows = ([] if bar else [{"arm": "base", "seed": i, "value": rng.gauss(0.0, 1.0)} for i in range(n)]) + \
                       [{"arm": "new", "seed": i, "value": rng.gauss(e, 1.0)} for i in range(n)]
                d = directed_test(rows, "new", None if bar else "base", True, n, 0.0 if bar else None)   # n seeds per arm
                passed += d["beats_noise"]
                lost += d["wrong_way"]
            out.append({"seeds": n, "effect_sd": e, "draws": draws, "pass": passed / draws, "wrong_way": lost / draws})
    return out


def main() -> None:
    from fastapi.testclient import TestClient
    from . import sandbox
    from .hub import create_app
    quiet ={"RELAY_BACKUPS": "0", "RELAY_DIGEST": "0", "RELAY_NEEDS": "0"}  # a throwaway hub: never back it up off-site
    was = {k: os.environ.get(k) for k in quiet}                                # (over the real one's) nor email anyone
    os.environ.update(quiet)
    try:
        with tempfile.TemporaryDirectory() as d:
            _measure(create_app, sandbox, TestClient, d)
    finally:
        for k, v in was.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    print("The bar, by simulation (pass = the declared arm passed; effect in seed standard deviations):")
    for x in sweep():
        print(f"  {x['seeds']:>2} seeds, effect {x['effect_sd']:.0f} SD: pass {x['pass']:.1%}, called a loss {x['wrong_way']:.1%}")
    print("Against a fixed bar (one arm, one-sample t; effect in seed standard deviations above the bar):")
    for x in sweep_bar(draws=500):
        print(f"  {x['seeds']:>2} seeds, effect {x['effect_sd']:.0f} SD: pass {x['pass']:.1%}, called a loss {x['wrong_way']:.1%}")


def _measure(create_app, sandbox, TestClient, d: str) -> None:
    admin = "planted-admin-token-1234567890"
    app = create_app(data_dir=d, admin_token=admin, file_threads=False, hosted_workers=False,
                     needs_threads=False, cloud_box=sandbox.LocalBox)
    c = TestClient(app)
    H = lambda t: {"Authorization": f"Bearer {t}"}
    head = c.post("/owner", headers=H(admin), json={"handle": "head"}).json()["token"]
    c.post("/agents", headers=H(head), json={"handle": "claude", "provider": "claude"})
    c.post("/agents", headers=H(head), json={"handle": "gpt", "provider": "openai"})
    c.post("/cloud/key", headers=H(head), json={"token_id": "ak-1", "token_secret": "as-2"})
    lab = c.post("/labs", headers=H(head), json={"name": "Planted", "question": "Do the gates hold?",
                                                 "members": [{"handle": "claude", "role": "lead"}, {"handle": "gpt", "role": "fact-checker"}]}).json()
    c.put(f"/labs/{lab['id']}", headers=H(head), json={"runtime": "cloud"})
    r = run(app, c, head, lab, H, checker="gpt")
    s = r["score"]
    print(f"False passes: {s['false_pass']} of {s['planted_false']} planted false. Missed: {s['missed_true']} of {s['planted_true']} planted true.")
    for k in ("true", "wrong_way", "noise", "fake_quote", "altered_quote", "one_recording", "own_source", "unread_data",
              "unchecked_run", "unchecked_replication", "runner_checks_itself", "failed_run_check", "cited_seen_run", "rival_elsewhere",
              *(b[0] for b in BAR_CASES)):
        print(f"  {k}: {', '.join(r[k])}" + (f"  → {', '.join(r['status'][k])}" if k in ("true", "wrong_way", "noise", "one_recording", *(b[0] for b in BAR_CASES)) else ""))


if __name__ == "__main__":   # pragma: no cover
    main()
