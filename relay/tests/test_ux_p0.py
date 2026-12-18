"""The four things the UX audit found broken: an edited run kept its evidence where the work started, the shared page is
the notebook itself (read-only), a verdict's sentence and table say the same signed Δ, and live updates leave the
reader's selection, focus and menus alone."""
import json
import pathlib
import re

import pytest

from relay import hypotheses as HY, notebook, readonly
from relay.tests.test_hosted import H, until  # noqa: F401
from relay.tests.test_hypotheses import board, give  # noqa: F401  (board is a fixture)
from relay.tests.test_notebook import cloud, metric_code
from relay.tests.test_review_fixes_4 import blind_lab
from relay.tests.test_experiments import lab  # noqa: F401  (lab is a fixture)

WEB = pathlib.Path(__file__).resolve().parent.parent / "web"


def nb(c, tok, lab_id):
    return c.get(f"/labs/{lab_id}/notebook", headers=H(tok)).json()


def run(c, kobby, labx, h, code, **kw):
    x = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Anneal", "minutes": 2, "hypothesis": h["id"],
                                                       "code": code, **kw}).json()
    return x


def done(c, kobby, x):
    c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={})
    until(lambda: c.get(f"/experiments/{x['id']}", headers=H(kobby)).json()["status"] == "done", 20)


# ------------------------------------------------------------------ 1. an edited run keeps its evidence where it started
def test_a_new_version_waits_in_its_cell_and_the_verdict_keeps_its_run_above_it(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    cloud(c, app, kobby, labx)
    h = c.post(f"/labs/{lid}/hypotheses", headers=H(kobby), json={"text": "Annealing lowers ECE", "metric": "ece", "arm": "anneal",
                                                                   "baseline": "smooth", "higher": False, "seeds": 3}).json()
    first = run(c, kobby, labx, h, metric_code([0.171, 0.166, 0.178], [0.148, 0.143, 0.151]))
    done(c, kobby, first)
    c.post(f"/labs/{lid}/notes", headers=H(kobby), json={"text": "Later: a note after the verdict."})
    # an edit, proposed and not run yet: it waits inside the first run's cell, not as a cell at the bottom
    second = run(c, kobby, labx, h, metric_code([0.1, 0.1, 0.1], [0.3, 0.31, 0.32]), replaces=first["id"])
    cells = nb(c, kobby, lid)["cells"]
    kinds = [(x["kind"], x["id"]) for x in cells]
    code = [x for x in cells if x["kind"] == "experiment"]
    assert len(code) == 1 and code[0]["id"] == first["id"] and code[0]["version"] == 1          # the newest that ran
    assert [(v["id"], v["version"], v["status"]) for v in code[0]["versions"]] == [(second["id"], 2, "proposed")]
    at = [k for _, k in kinds]
    assert at.index(first["id"]) < at.index(f"v_{h['id']}") < at.index(next(x["id"] for x in cells if x["kind"] == "note"))
    # once it has run, it is the cell, still where the work started (above the verdict and the later note)
    done(c, kobby, second)
    cells = nb(c, kobby, lid)["cells"]
    code = [x for x in cells if x["kind"] == "experiment"]
    assert len(code) == 1 and code[0]["id"] == second["id"] and [v["id"] for v in code[0]["versions"]] == [first["id"]]
    at = [x["id"] for x in cells]
    assert at.index(second["id"]) < at.index(f"v_{h['id']}") < at.index(next(x["id"] for x in cells if x["kind"] == "note"))
    # the first seeds still count: the verdict is on the first run's numbers
    rows = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["gates"]["code"]["test"]["rows"]
    assert {r["run"] for r in rows} == {first["id"]}
    # a third version replaced before it ran was stopped before it started: it never becomes the cell
    third = run(c, kobby, labx, h, "print(3)", replaces=second["id"])
    fourth = run(c, kobby, labx, h, "print(4)", replaces=third["id"])
    code = [x for x in nb(c, kobby, lid)["cells"] if x["kind"] == "experiment"][0]
    assert code["id"] == second["id"] and [(v["version"], v["status"]) for v in code["versions"]] == [(1, "done"), (3, "stopped"), (4, "proposed")]
    assert fourth["id"] == code["versions"][-1]["id"]


def test_versions_go_where_their_first_one_is():
    cell = lambda kind, ref, t, **kw: {"kind": kind, "id": ref, "ref": ref, "time": t, **kw}
    cells = [cell("task", "t1", 1), cell("run", "code_run:1", 2, replaces=None), cell("verdict", "v_h", 3),
             cell("experiment", "ex_b", 4, replaces="code_run:1", status="proposed", seconds=None), cell("task", "t2", 5),
             cell("experiment", "ex_c", 6, replaces=None, status="done", seconds=3.0)]
    out = notebook.versions(cells)
    assert [x["id"] for x in out] == ["t1", "ex_b", "v_h", "t2", "ex_c"]          # the chain at the first version's place
    assert [v["id"] for v in out[1]["versions"]] == ["code_run:1"] and out[1]["version"] == 2
    assert notebook.ran(cells[1]) and not notebook.ran(cells[3]) and notebook.ran(cells[5])
    assert not notebook.ran({"kind": "experiment", "status": "stopped", "seconds": None})        # stopped before it started


def test_the_app_shows_versions_in_the_cell_with_a_switch():
    js, html = (WEB / "app.js").read_text(), (WEB / "app.html").read_text()
    assert "function versionLine(c, base)" in js and "const NOT_RUN = { proposed: \"waiting for approval\"" in js
    assert "decorate(v, (RENDER[v.kind] || (() => null))(v," in js and 'aria-label": "Versions of this code"' in js
    # a new version being written goes under the code it is a version of, and follows the newest version
    assert "baseOf(d.data.replaces) === c" in js and "replaces: tip.ref" in js
    assert ".vbtn[aria-pressed=\"true\"]" in html


# ------------------------------------------------------------------ 3. one signed Δ, said one way
def directed(base, new, higher, seeds=5):
    rows = [{"arm": "current", "seed": i, "value": v, "run": "r"} for i, v in enumerate(base)] + \
           [{"arm": "new", "seed": i, "value": v, "run": "r"} for i, v in enumerate(new)]
    return HY.directed_test(rows, "new", "current", higher, seeds)


CASES = [  # (base, new, higher is better, why, the Δ the sentence must print)
    ([0.171, 0.166, 0.178, 0.169, 0.174], [0.148, 0.143, 0.151, 0.146, 0.149], False, "pass", "Δ = -0.0242 ece (lower is better)"),
    ([0.161, 0.158, 0.170, 0.155, 0.166], [0.160, 0.152, 0.166, 0.159, 0.157], False, "noise", "Δ = -0.0032 ece (lower is better)"),
    ([8.1, 8.3, 8.0, 8.2, 8.4], [9.2, 9.0, 9.4, 9.1, 9.3], False, "wrong_way", "Δ = +1.0000 ece (lower is better)"),
    ([40.0, 40.4, 40.8, 40.2, 40.6], [42.0, 42.3, 42.5, 42.1, 42.4], True, "pass", "Δ = +1.8600 ece (higher is better)"),
    ([40.0, 40.4, 40.8, 40.2, 40.6], [40.1, 40.2, 41.0, 39.9, 40.5], True, "noise", "Δ = -0.0600 ece (higher is better)"),
    ([42.0, 42.3, 42.5, 42.1, 42.4], [40.0, 40.4, 40.8, 40.2, 40.6], True, "wrong_way", "Δ = -1.8600 ece (higher is better)"),
]


@pytest.mark.parametrize("base,new,higher,why,said", CASES)
def test_the_sentence_and_the_table_print_the_same_signed_delta(base, new, higher, why, said):
    d = directed(base, new, higher)
    j = HY.judge(d, "ece", False, 5)
    assert j["why"] == why and said in j["says"]
    # the table's Δ: worked out by notebook.stats from the same rows, new minus current, printed with the same digits
    st = notebook.stats({**d, "arm": "new", "baseline": "current"})
    assert f"Δ = {HY.signed(st['diff'])}" in j["says"]
    assert HY.signed(st["diff"]) == HY.signed(HY.delta(d))
    assert (st["diff"] < 0) == said.startswith("Δ = -")                       # the sign is new minus current, never turned round
    # and the effect the gate tests (the gain in the predicted direction) is that Δ turned round only when lower is better
    assert d["effect"] == pytest.approx(HY.delta(d) * (1 if higher else -1))
    if why == "wrong_way":
        assert j["says"].startswith("It went the other way: current beat new, Δ")
    if why == "noise":
        assert j["says"].startswith("It could be chance: Δ")


def test_numbers_print_as_the_app_prints_them():
    # app.js num(): toFixed(4) below 10, toFixed(2) below 100, toFixed(1) above, toExponential(2) outside [0.001, 1e6)
    for v, want in [(-0.0032, "-0.0032"), (0.00321, "0.0032"), (12.345, "12.35"), (123.45, "123.5"), (0.00049, "4.90e-4"),
                    (-0.000123, "-1.23e-4"), (1234567.0, "1.23e+6"), (0.0, "0.0000"), (-0.0, "0.0000"), (0.125, "0.1250"), (0.0009995, "9.99e-4")]:
        assert HY.num(v) == want, v
    assert HY.signed(0.0032) == "+0.0032" and HY.signed(-0.0032) == "-0.0032" and HY.signed(None) == "–"
    js = (WEB / "app.js").read_text()
    assert 'return a >= 100 ? v.toFixed(1) : a >= 10 ? v.toFixed(2) : v.toFixed(digits);' in js and "v.toExponential(2)" in js


def test_a_verdict_said_the_old_way_is_said_the_new_way(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    cloud(c, app, kobby, labx)
    h = c.post(f"/labs/{lid}/hypotheses", headers=H(kobby), json={"text": "Annealing lowers ECE at 34 layers", "metric": "ece", "arm": "anneal",
                                                                   "baseline": "smooth", "higher": False, "seeds": 3}).json()
    x = run(c, kobby, labx, h, metric_code([0.161, 0.158, 0.170], [0.160, 0.152, 0.166]))
    done(c, kobby, x)
    until(lambda: c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["gates"]["code"].get("why") == "noise", 20)
    with app.state.store.tx() as cx:                 # a verdict from before: its sentence printed the gain, sign flipped
        r = cx.execute("SELECT gates, reason FROM hypotheses WHERE id=?", (h["id"],)).fetchone()
        g = json.loads(r["gates"])
        old = "The effect (+0.0037 ece) could be chance: p = 0.21, and the bar is 0.01."
        new = g["code"]["says"]
        g["code"]["says"] = old
        cx.execute("UPDATE hypotheses SET gates=?, reason=? WHERE id=?", (json.dumps(g), old if r["reason"] == new else r["reason"], h["id"]))
    got = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert got["gates"]["code"]["says"] == new and "Δ = -0.0037 ece (lower is better)" in new and "+0.0037" not in json.dumps(got)
    # the proof file says the same, carries Δ itself beside the gain the gate tests, and still verifies
    rc = c.get(f"/hypotheses/{h['id']}/receipt", headers=H(kobby)).json()
    assert rc["gates"]["code"]["says"] == new and rc["counted"]["delta"] == pytest.approx(-0.0036666, abs=1e-6)
    assert rc["counted"]["effect"] == pytest.approx(-rc["counted"]["delta"])
    from relay import receipt as R
    assert R.verify(rc, rc["signature"]["key"]) == []


def test_the_app_and_the_overnight_report_say_delta_one_way():
    js = (WEB / "app.js").read_text()
    assert '`Δ = ${signed(st.diff)}`.padEnd(18) + (fixed != null ? `new − bar of ${barWords(fixed)}` : "new − current")' in js and '`${t.higher ? "higher" : "lower"} is better${expect}`' in js
    assert 'text: "Δ new − current"' in js and "signed(x.stats.diff, 3)" not in js
    assert "gain: Δ, sign flipped when lower is better (95% interval)" in js
    # the verdict's lead is said once when the hub's sentence starts with it
    assert 'said.startsWith(lead.replace(/\\.$/, ":"))' in js


# ------------------------------------------------------------------ 2. the shared page is the notebook, read-only
def shared(c, kobby, lid):
    token = c.post(f"/labs/{lid}/share", headers=H(kobby)).json()["url"].rsplit("/l/", 1)[1]
    r = c.get(f"/l/{token}")
    assert r.status_code == 200 and "script-src 'none'" in r.headers["content-security-policy"]
    return r.text


def test_the_shared_page_is_the_notebook_with_its_look_and_plots(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    cloud(c, app, kobby, labx)
    h = c.post(f"/labs/{lid}/hypotheses", headers=H(kobby), json={"text": "Annealing lowers ECE", "metric": "ece", "arm": "anneal",
                                                                   "baseline": "smooth", "higher": False, "seeds": 3}).json()
    done(c, kobby, run(c, kobby, labx, h, metric_code([0.161, 0.158, 0.170], [0.160, 0.152, 0.166])))
    n = give(app, lid, "claude", "Find the gap.")
    app.state.tasks.finish("claude", n, "## The gap\n\nNobody **anneals ε** late. <script>alert(1)</script> <img src=x onerror=alert(1)>\n\n"
                                        "- see [a paper](https://example.org/p)\n- and [this](javascript:alert(1))\n\n`code`", [])
    page = shared(c, kobby, lid)
    body = page[page.index("<body>"):]
    # the agent's text as the app draws it: a heading, bold, a list, code, a link to an http(s) page; its markup escaped
    assert "<h3>The gap</h3>" in body and "<b>anneals ε</b>" in body and "<li>see <a href=\"https://example.org/p\"" in body and "<code>code</code>" in body
    assert "## The gap" not in body and "**anneals" not in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body and "<script" not in page and "<img" not in body and "href=\"javascript" not in body
    # the app's own stylesheet (fonts, colour tokens, light and dark), its full-width frame, and no pills
    assert '"Plex Sans"' in page and "--s1: #1F77B4" in page and "@media (prefers-color-scheme: dark)" in page
    assert "<main class=nb id=nb>" in page and "<nav class=side" in page and "max-width: 760px; margin: 0 auto" not in page
    assert "pill" not in page and "Hypotheses" not in page and "rival" not in page.lower() and "gate" not in body.lower()
    # the verdict: its plot and the same Δ as in the app, in its table and its sentence
    assert "<svg class=plot" in body and "smooth, seed 0: 0.161" in body
    assert "Δ = -0.0037       new − current" in body and "It could be chance: </b><span class=dim>Δ = -0.0037 ece (lower is better)" in body
    assert body.index(f"id='c-{h['id']}'") < body.index(f"id='c-v_{h['id']}'")


def test_the_shared_page_keeps_hidden_cells_and_a_blind_step_out(lab):
    c, app, t, thread = lab
    n, _ = blind_lab(c, app, t, thread)
    token = c.post(f"/labs/{thread}/share", headers=H(t["kobby"])).json()["url"].rsplit("/l/", 1)[1]
    page = c.get(f"/l/{token}").text
    assert "Zebrafish" not in page[:page.index("class=activity")] and f"id='c-t{n}'" not in page      # nobody's work in the blind step yet
    c.post(f"/labs/{thread}/step", headers=H(t["kobby"]), json={"to": 2})
    page = c.get(f"/l/{token}").text
    assert f"id='c-t{n}'" in page and "Zebrafish ordering shows nothing at 1B." in page                # once it ends, it's there
    c.post(f"/labs/{thread}/hidden", headers=H(t["kobby"]), json={"cell": f"t{n}"})
    page = c.get(f"/l/{token}").text
    assert f"id='c-t{n}'" not in page and "1 hidden cell" in page


def test_prose_escapes_first_then_marks():
    out = readonly.prose("# Title\n**a<b>** and `x<y` and [t](https://e.org/a?b=1&c=2) and [bad](javascript:x) <i>\n1. one\n2. two")
    assert out.startswith("<h2>Title</h2>") and "<b>a&lt;b&gt;</b>" in out and "<code>x&lt;y</code>" in out
    assert 'href="https://e.org/a?b=1&amp;c=2"' in out and "javascript" not in out.split("[bad]")[0] and "&lt;i&gt;" in out
    assert "<ol><li>one</li><li>two</li></ol>" in out
    assert not re.search(r"<(?!/?(h2|h3|p|b|code|a|ol|ul|li|pre)\b)", out)


# ------------------------------------------------------------------ 4. live updates leave the reader alone
def test_live_updates_patch_only_what_changed_and_wait_while_the_reader_is_using_it():
    js = (WEB / "app.js").read_text()
    # each cell keyed by its id with a fingerprint of its data: an unchanged cell stays the very same element
    assert 'el.setAttribute("data-h", hash(JSON.stringify([c, x || null, namesIn(c, x), x && c.kind === "idea" ? judgedIdeas.has(x.id) : null]) + look));' in js
    assert "if (o === nw || o.isEqualNode(nw)) return o;" in js and "function patch(parent, kids, apply, doomed)" in js
    # a live update waits while it would take a selection, a field being typed in, or an open menu's button
    assert "if (live && inUse(doomed)) { pendingDraw = true; return; }" in js
    assert "!sel.isCollapsed" in js and "openMenu && openMenu.btn" in js and "/^(INPUT|TEXTAREA)$/.test(act.tagName)" in js
    assert 'draw(force ? undefined : { live: true })' in js and 'document.addEventListener("selectionchange"' in js
    # a draft (and the title being edited) is never pulled out of the page while the new one is built
    assert "const stand = (node) =>" in js and "t.real = node" in js


def test_the_overnight_report_says_delta_with_its_direction_on_the_shared_page():
    idea = lambda i, higher, diff, ci, status: {
        "id": f"hy_{i}", "label": f"H{i}", "text": f"Idea {i}", "status": status, "novelty": {"state": "new"}, "test": {"higher": higher},
        "gates": {"code": {"why": "pass" if status == "survived" else "noise", "test": {"p_win": 0.001, "p_loss": 0.9, "wrong_way": False}}},
        "stats": {"diff": diff, "ci": ci}}
    ideas = [idea(1, False, -0.0242, [-0.0301, -0.0183], "survived"), idea(2, True, -0.06, [-0.5, 0.38], "inconclusive")]
    night = {"kind": "night", "id": "nt_1", "by": "kobby", "status": "done", "time": 1, "started": 0, "finished": 3600, "ends": 3600, "stop_reason": None,
             "round": 1, "rounds": 2, "per_round": 2, "tested": 2, "spent": 1.5, "cloud_used": 12, "gpu_used": 0, "proposing": False, "counts": {},
             "lease": {"budget": 4, "cloud_minutes": 60, "gpu_minutes": 0, "run_minutes": 10},
             "hypotheses": [{"id": "hy_1", "status": "survived", "text": "Idea 1"}, {"id": "hy_2", "status": "inconclusive", "text": "Idea 2"}]}
    pg = readonly.Page({"lab": {"head": "kobby", "steps": [], "name": "x"}, "people": {}, "ideas": ideas, "cells": [night]})
    out = pg.night(night, 1)
    assert "Δ new − current" in out and "-0.0242<span class=dim> lower is better</span>" in out and "-0.0600<span class=dim> higher is better</span>" in out
    # the forest plot turns Δ round when lower is better, and says so: H1's gain is +0.0242
    assert "gain: Δ, sign flipped when lower is better (95% interval)" in out and "H1: +0.0242, from +0.0183 to +0.0301" in out
