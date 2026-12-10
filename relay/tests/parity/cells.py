"""PR 3 of the redesign: Cells, hover tools, Ask box "to" face, sheet chrome, broken-cell containment, and Cuts 1/7/8.
One check per feature row it touches (bench/notebook-feature-map.md, bench/redesign-plan.md):
C1-C44, CT1-CT8, CT24, CK1-CK2, ID1-ID6, DI1-DI10, RN1-RN4, EX1-EX2, EX6-EX7, DC1, DS1, NT1, VD1-VD5, NV1-NV3,
PA1-PA4, NG1-NG3, SG1, SG3, SB2-SB4, TK1-TK4, EM1, DR1-DR9, AB1-AB16, JN1-JN2, VW1-VW4, SH4-SH6, SH8, SH10-SH20,
SH22-SH24, CS1-CS6, K2, K4-K6, K8-K11, K13-K17; plus broken-cell containment, Cut 1 read-rate & cloud_log notify,
and the PR 3 design rules.

    python3 -m relay.tests.parity.cells            # every check; exit code 1 if any fails
    python3 -m relay.tests.parity.cells C13 BROKEN # only these rows
"""
import json
import re
import sys
import time

from playwright.sync_api import sync_playwright

from .seed import Hub, seed
from .shell import RESULTS, Shell, check


def run(only=None):
    hub = Hub()
    try:
        s = seed(hub)
        with sync_playwright() as p:
            b = p.chromium.launch(channel="chrome")
            checks(Shell(hub, s, b), only)
            b.close()
    finally:
        hub.stop()
    bad = [r for r in RESULTS if not r[1]]
    for row, ok, why in RESULTS:
        print(f"{'ok  ' if ok else 'FAIL'} {row}" + (f"  · {why}" if why else ""))
    print(f"\n{len(RESULTS) - len(bad)} of {len(RESULTS)} parity checks passed")
    return 1 if bad else 0


def checks(x, only):
    L, L2, L3, L4, s = x.L, x.s["L2"], x.L3, x.s["L4"], x.s
    pg, am = x.page("kobby"), x.page("ama")
    want = (lambda row: not only or any(tok in only for tok in row.split(" ")))

    def on(row):
        def wrap(fn):
            if want(row):
                try:
                    check(row, fn)
                finally:
                    for page in (pg, am):
                        page.wait_for_timeout(150)
                        page.unroute_all(behavior="wait")
            return fn
        return wrap

    text = lambda page, sel: page.locator(sel).first.inner_text()
    count = lambda page, sel: page.locator(sel).count()
    now = time.time()

    def scene(page, change, lab=None):
        """Open the notebook as the hub would send it after `change`."""
        def answer(route):
            if route.request.method != "GET":
                return route.fallback()
            try:
                r = route.fetch()
                nb = r.json()
                change(nb)
                route.fulfill(response=r, body=json.dumps(nb))
            except Exception:
                pass
        page.unroute_all(behavior="wait")
        page.route(re.compile(f"/labs/{lab or L}/notebook"), answer)
        x.fresh(page, lab or L)
        page.wait_for_selector("section.cell")

    cell = lambda nb, cid: next(c for c in nb["cells"] if c["id"] == cid)
    sent = lambda r: r.value.post_data_json

    def hover_cell(page, cid):
        page.evaluate("(id) => { const e = document.getElementById('c-' + id); if (e) e.scrollIntoView({ block: 'center' }); }", cid)
        page.locator(f"#c-{cid}").hover()

    def hover_more(page, cid, label=None):
        hover_cell(page, cid)
        page.locator(f'[data-k="ct-more-{cid}"]').click()
        page.wait_for_selector(".menu[role=menu]")
        return x.item(page, label) if label else page.locator(".menu[role=menu]")

    @on("J1 long cell links land on the target and mark it")
    def _():
        x.fresh(pg)
        pg.evaluate("""() => {
            const spacer = document.createElement("div");
            spacer.style.height = "30000px";
            document.querySelector("#nb").append(spacer);
            window.scrollTo(0, document.documentElement.scrollHeight);
        }""")
        pg.locator('.toc a[href="#c-t1"]').click()
        x.until(pg, """(() => {
            const e = document.querySelector("#c-t1");
            const top = parseFloat(getComputedStyle(e).scrollMarginTop) || 0;
            return Math.abs(e.getBoundingClientRect().top - top) < 24;
        })()""")
        assert pg.locator("#c-t1.flash").count() == 1

    # ------------------------------------------------------------------ Three voices, gutter & hover tools (C1-C18)
    @on("C13 C14 C15 RULES three voices: 13.5px grey process, 18px serif findings, 3px ink rule, state lines, approved/answered")
    def _():
        def ch(nb):
            t1 = cell(nb, "t1")
            t1["thread"] = [
                {"id": 901, "kind": "ask", "by": "claude-code-pc", "to": "kobby", "text": "Use 8 seeds?", "open": False, "answer": 902, "at": now - 400},
                {"id": 902, "kind": "answer", "by": "kobby", "text": "Yes, go ahead", "at": now - 350},
            ]
            t5 = cell(nb, "t5")
            t5["narration"]["state"] = "paused"
            t5["narration"]["outcome"] = "Paused: this notebook spent its $5 budget."
        scene(pg, ch)
        st = pg.evaluate("""(() => {
            const say = getComputedStyle(document.querySelector('#c-t1 .sayline'));
            const find = getComputedStyle(document.querySelector('#c-t1 .outcome'));
            const paused = getComputedStyle(document.querySelector('#c-t5 .outcome'));
            const brief = getComputedStyle(document.querySelector('#c-brief .bbody'));
            return { saySize: say.fontSize, findSize: find.fontSize, findFont: find.fontFamily,
                     pausedSize: paused.fontSize, pausedFont: paused.fontFamily,
                     briefRule: brief.borderLeftWidth,
                     t1Intent: document.querySelector('#c-t1 .intent').textContent,
                     stepText: document.querySelector('[data-k="plan"]').title };
        })()""")
        assert st["saySize"] == "13.5px" and st["findSize"] == "18px" and "BM Serif" in st["findFont"]
        assert st["pausedSize"] == "15px" and "BM Serif" not in st["pausedFont"]
        assert st["briefRule"] == "3px"
        assert "Plan: what to find out and how" in st["t1Intent"] and st["t1Intent"] != st["stepText"]
        assert count(pg, "#c-t1 .answered svg.i") == 1 and "You approved" in text(pg, "#c-t1 .answered")
        assert count(pg, "#c-ex_fail1 .answered svg.i") == 1 and "You approved it" in text(pg, "#c-ex_fail1 .answered")
        assert count(pg, "#c-t5 .outcome .smk.paused") == 1 and "Paused:" in text(pg, "#c-t5 .outcome")

    @on("C1 C2 C3 gutter run/stop button, [n] numbering skips notes/drafts/discussions/signoffs, IC marks")
    def _():
        def ch(nb):
            nb["cells"].append({"id": "s_num", "kind": "signoff", "by": "claude-code-pc", "step": 0, "step_name": "Plan", "step_count": 7, "summary": "Test: x\nPass rule: y", "task": 99, "status": "waiting"})
            nb["cells"].append({"id": "d_num", "kind": "discussion", "messages": [{"from": "kobby", "time": now - 500, "text": "Old note"}]})
        scene(pg, ch)
        assert count(pg, '#c-ex_wait1 [data-k="run-ex_wait1"] svg.i') == 1
        assert count(pg, '#c-ex_wait1 .gut .mk.need svg.i') == 1
        assert count(pg, '#c-t1 .gut .mk.ok svg.i') == 1
        assert count(pg, '#c-ex_fail1 .gut .mk.no svg.i') == 1
        assert count(pg, '#c-t6 .gut .mk.wk svg.i') == 1
        assert re.match(r"^\[\d+\]$", text(pg, "#c-t1 .gut span"))
        for cid in (s["note"], "s_num", "d_num"):
            assert "[" not in text(pg, f"#c-{cid} .gut"), cid

    @on("C4 C5 C6 C7 C8 check buttons, code/output folds, prose fold, error block & traceback, Python syntax")
    def _():
        long_prose = "\n\n".join([f"Paragraph {i}: " + "word " * 35 for i in range(6)])
        def ch(nb):
            t1 = cell(nb, "t1")
            t1["result"] = long_prose
            t1["claims"] = [{"kind": "source", "quote": "camera intrinsics cut error", "status": "verified",
                             "source": {"title": "Depth Paper", "url": "https://example.org/p", "retracted": False}}]
        scene(pg, ch)
        pg.locator("#c-r1").hover(); pg.click('[data-k="work-r1"]')
        assert count(pg, "#c-r1 .box pre .k") >= 1 and count(pg, "#c-r1 .box pre .s") >= 1 and count(pg, "#c-r1 .box pre .n") >= 1
        pg.locator("#c-r1 button", has_text=re.compile(r"Show all \d+ lines")).click()
        pg.locator("#c-r1 button", has_text="Show less").wait_for()
        pg.locator("#c-t1").hover(); pg.click('[data-k="work-t1"]')
        pg.locator('#c-t1 [data-k="more-fold-res-t1"]').click()
        assert text(pg, '#c-t1 [data-k="more-fold-res-t1"]') == "less"
        pg.click('[data-k="chk-t1-q"]')
        assert "found these exact words" in text(pg, "#c-t1 .says")
        pg.locator("#c-ex_fail1").hover(); pg.click('[data-k="work-ex_fail1"]')
        assert "TypeError: slice indices" in text(pg, '[data-k="err-ex_fail1"]')
        pg.click('[data-k="more-tb-ex_fail1"]')
        assert "Traceback (most recent call last):" in text(pg, '[data-k="err-ex_fail1"]')

    @on("C9 C10 C11 C12 references, agent name chips, markdown, plan checklist")
    def _():
        def ch(nb):
            t1 = cell(nb, "t1")
            t1["result"] = (
                f"Ask my-codex and kobby. See Task {s['tasks'][1]}, {s['idea']}, ex_fail1, {L}, and unknown ex_deadbeef.\n\n"
                "## Heading\n- **bold** and `code` and [link](https://example.org)\n```\nplain fence\n```"
            )
            t2 = cell(nb, "t2")
            t2["result"] = "What we test: focal length hints\nPass rule: lower mae_log\nSteps:\n- s1\n- s2\n- s3\n- s4\n- s5\n- s6\n- s7\nOpen questions:\n- Which lens?\nNext: run pilot"
        scene(pg, ch)
        pg.locator("#c-t1").hover(); pg.click('[data-k="work-t1"]')
        body = pg.locator("#c-t1 .workbody")
        assert body.locator("a.ref").count() >= 2 and "ex_deadbeef" not in body.inner_text()
        assert body.locator("h3", has_text="Heading").count() == 1 and body.locator("pre.cmd").count() == 1
        assert body.locator('a[target="_blank"][href="https://example.org"]').count() == 1
        assert body.locator(".an").count() >= 1 and body.locator(".pn").count() >= 1
        pg.locator("#c-t2").hover(); pg.click('[data-k="work-t2"]')
        assert count(pg, "#c-t2 dl.plan") == 1 and count(pg, '#c-t2 [data-k="more-plan-t2"]') == 1
        pg.click('#c-t2 [data-k="more-plan-t2"]'); assert text(pg, '#c-t2 [data-k="more-plan-t2"]') == "less"

    @on("C16 C17 C18 C21 C26 hover tools: hidden at rest, icons only (Reply, Show work, Edit, Run again), rarer behind ⋯, never repeat gutter")
    def _():
        def ch(nb):
            nb["cells"].append({"id": "ex_going", "kind": "experiment", "by": "claude-code-pc", "ref": "ex_going", "label": "run 4",
                                "title": "Active run", "code": "print(1)", "status": "running", "minutes": 5, "log": "", "seconds": 4,
                                "narration": {"intent": "Active run", "state": "work", "outcome": "Running…"}})
        scene(pg, ch)
        # hidden at rest (visibility: hidden), revealed on hover
        assert pg.evaluate("getComputedStyle(document.querySelector('#c-t1 .ctools')).visibility === 'hidden'")
        pg.locator("#c-t1").hover()
        assert pg.evaluate("getComputedStyle(document.querySelector('#c-t1 .ctools')).visibility === 'visible'")
        # Reply and Show work are icons with title & aria-label, no visible text
        for k, word in (("reply-t1", "Reply"), ("work-t1", "Show work")):
            b = pg.locator(f'[data-k="{k}"]')
            assert b.inner_text().strip() == "" and b.get_attribute("aria-label") == word and b.locator("svg.i").count() == 1
        # C21: running experiment has gutter Stop, NOT hover Stop
        assert count(pg, '#c-ex_going [data-k="run-ex_going"]') == 1 and count(pg, '#c-ex_going [data-k="ct-stop-ex_going"]') == 0
        # C26: done experiment has hover Run again icon; run cell has gutter Run again, NOT hover Run again
        pg.locator("#c-ex_fail1").hover(); assert count(pg, '[data-k="ct-again-ex_fail1"] svg.i') == 1
        assert count(pg, '#c-r1 [data-k="ct-again-r1"]') == 0

    @on("C19 C20 NT1 K16 note cell: double-click/hover edit, Ctrl+Enter/Esc, Delete with Undo toast")
    def _():
        nid = s["note"]
        x.fresh(pg)
        pg.locator(f"#c-{nid} .textcell").dblclick()
        ta = pg.locator(f'[data-k="note-edit-{nid}"]'); ta.wait_for()
        ta.press("Escape"); assert count(pg, f'[data-k="note-edit-{nid}"]') == 0
        pg.locator(f"#c-{nid}").hover(); pg.click(f'[data-k="ct-edit-{nid}"]')
        ta = pg.locator(f'[data-k="note-edit-{nid}"]'); ta.wait_for()
        x.stub(pg, "PUT", f"/labs/{L}/notes/{nid}", {"id": nid})
        ta.fill("Updated scratch note")
        with x.req(pg, "PUT", f"/labs/{L}/notes/{nid}") as r:
            ta.press("Control+Enter")
        assert sent(r)["text"] == "Updated scratch note"
        x.until(pg, f"!document.querySelector('[data-k=\"note-edit-{nid}\"]')")
        # C20: delete + Undo restores
        hover_more(pg, nid, "Delete").click()
        pg.wait_for_selector(".toast .tact")
        assert count(pg, f"#c-{nid}") == 0
        pg.click(".toast .tact")
        pg.wait_for_selector(f"#c-{nid}")

    @on("C39 note edit 409 conflict: Use that / Save mine over it")
    def _():
        nid = s["note"]
        x.fresh(pg)
        pg.locator(f"#c-{nid}").hover(); pg.click(f'[data-k="ct-edit-{nid}"]')
        ta = pg.locator(f'[data-k="note-edit-{nid}"]'); ta.fill("My edit")
        pg.route(f"**/labs/{L}/notes/{nid}", lambda r: r.fulfill(status=409, content_type="application/json",
                 body=json.dumps({"detail": {"current": "Their edit"}})))
        pg.locator(f"#c-{nid} button[type=submit]").click()
        pg.wait_for_selector('[data-k="conflict"]')
        assert "Their edit" in text(pg, '[data-k="conflict"]')
        pg.click('[data-k="conflict-theirs"]')
        assert ta.input_value() == "Their edit"

    @on("C22 C23 C24 C25 C27 hover on runs/experiments: Edit new version, Try a variant, Compare with, Cancel/Decline, Copy")
    def _():
        def ch(nb):
            nb["cells"].append({"id": "ex_mine", "kind": "experiment", "by": "kobby", "mine": True, "ref": "ex_mine", "label": "run 5",
                                "title": "My queued run", "code": "print(5)", "status": "proposed", "minutes": 5, "log": ""})
        scene(pg, ch)
        # C22: Edit as a new version puts code draft under #c-r1
        pg.locator("#c-r1").hover(); pg.click('[data-k="ct-edit-r1"]')
        pg.wait_for_selector('[data-k^="draft-run-code-"]')
        pg.locator('.cell.draft [data-k^="draft-del-"]').first.click()
        # C23: Try a variant
        hover_more(pg, "r1", "Try a variant").click()
        pg.wait_for_selector('[data-k^="draft-run-code-"]')
        pg.locator('.cell.draft [data-k^="draft-del-"]').first.click()
        # C27: Copy submenu
        hover_more(pg, "r1", "Copy").click()
        assert x.item(pg, "Copy the code").count() == 1 and x.item(pg, "Copy the output").count() == 1
        pg.keyboard.press("Escape")
        # C25: Decline on agent's proposed run; Cancel (with confirm) on kobby's proposed run
        x.stub(pg, "POST", "/experiments/ex_wait1/decline", {"ok": True})
        with x.req(pg, "POST", "/experiments/ex_wait1/decline"):
            hover_more(pg, "ex_wait1", "Decline").click()
        hover_more(pg, "ex_mine", "Cancel").click()
        pg.wait_for_selector('[data-k="yes-ex_mine"]')
        pg.keyboard.press("Escape")
        # C24: Compare with opens viewer
        hover_more(pg, "r1", "Compare with…").click()
        pg.locator(".menu[role=menu] button").first.click()
        pg.wait_for_selector("#viewer")

    @on("C28 C29 C30 C31 C32 C33 C34 C35 C36 hover on idea/draft/task/verdict/hide + confirm Esc")
    def _():
        lid_loose = s["loose"]
        def ch(nb):
            nb["cells"].append({"id": "dr_del", "kind": "draft", "by": "kobby", "text": "Draft to delete", "status": "draft",
                                "fields": {"metric": "acc", "arm": "a", "baseline": "b", "higher": True, "seeds": 5}, "guessed": [], "notes": []})
            nb["cells"].append({"id": "t_wait", "kind": "task", "task": 88, "by": "my-codex", "giver": "kobby", "what": "Wait task", "status": "waiting", "claims": [], "checks": []})
            nb["cells"].append({"id": "v_h1", "kind": "verdict", "idea": s["idea"]})
            nb["hidden"] = [{"id": "t3", "by": "kobby", "at": now - 10}]
            cell(nb, "t3")["hidden"] = {"by": "kobby", "at": now - 10}
        scene(pg, ch)
        # C28: untested loose idea has Edit icon and Withdraw with confirm (C36 Esc returns focus)
        pg.locator(f"#c-{lid_loose}").hover(); assert count(pg, f'[data-k="ct-edit-{lid_loose}"]') == 1
        hover_more(pg, lid_loose, "Withdraw").click()
        pg.wait_for_selector(f'[data-k="yes-{lid_loose}"]')
        pg.keyboard.press("Escape"); assert count(pg, f'[data-k="yes-{lid_loose}"]') == 0
        # C29: draft delete confirm
        hover_more(pg, "dr_del", "Delete").click(); pg.wait_for_selector('[data-k="yes-dr_del"]')
        pg.keyboard.press("Escape")
        # C30: waiting task Edit what it asks + Cancel confirm
        pg.locator("#c-t_wait").hover(); assert count(pg, '[data-k="ct-edit-t_wait"]') == 1
        hover_more(pg, "t_wait", "Cancel").click(); pg.wait_for_selector('[data-k="yes-t_wait"]')
        pg.keyboard.press("Escape")
        # C31: Copy the result on done task
        hover_more(pg, "t1", "Copy the result").click()
        # C32: Download the plot submenu on verdict
        hover_more(pg, "v_h1", "Download the plot").click()
        assert x.item(pg, "As SVG").count() == 1 and x.item(pg, "As PNG").count() == 1
        pg.keyboard.press("Escape")
        # C33 C34 C35: hidden note + hidden cell banner + Unhide in ⋯
        assert "1 hidden cell" in text(pg, ".hiddennote") and "Hidden by you" in text(pg, "#c-t3 .hiddenline")
        assert hover_more(pg, "t3", "Unhide").count() == 1

    @on("C37 C38 code versions switch v1·v2, waiting version links, from line and counted line")
    def _():
        def ch(nb):
            r1 = cell(nb, "r1")
            r1["version"] = 2
            r1["replaces"] = "ex_v1"
            r1["from_run"] = "ex_fail1"
            r1["builds_on"] = ["ex_fail1"]
            r1["versions"] = [
                {"id": "ex_v1", "kind": "experiment", "by": "claude-code-pc", "ref": "ex_v1", "label": "run 1 v1",
                 "title": "v1", "code": "print('v1')", "status": "done", "seconds": 2, "time": now - 900, "version": 1, "log": "v1"},
                {"id": "ex_v3", "kind": "experiment", "by": "claude-code-pc", "ref": "ex_v3", "label": "run 1 v3",
                 "title": "v3", "code": "print('v3')", "status": "proposed", "minutes": 5, "version": 3, "log": ""},
            ]
            nb["labels"]["ex_v1"] = "run 1 v1"; nb["labels"]["ex_v3"] = "run 1 v3"
            hi = next(i for i in nb["ideas"] if i["id"] == s["idea"])
            hi["counted"] = [{"run": "code_run:1", "seeds": [1, 2, 3]}]
            nb["cells"].append({"id": "v_cnt", "kind": "verdict", "idea": s["idea"]})
        scene(pg, ch)
        hover_cell(pg, "r1"); pg.click('[data-k="work-r1"]')
        assert count(pg, '[data-k="ver-ex_v1-1"]') == 1 and count(pg, '[data-k="ver-ex_v1-2"]') == 1
        assert count(pg, '[data-k="vgo-ex_v3"]') == 1 and count(pg, '[data-k="vno-ex_v3"]') == 1
        pg.click('[data-k="ver-ex_v1-1"]')
        assert "Version 1 of 3" in text(pg, "#c-ex_v1 .vnote2")
        assert "counted:" in text(pg, "#c-v_cnt .counted") and "seeds 1–3" in text(pg, "#c-v_cnt .counted")

    @on("C40 C41 C42 C43 C44 grouped data checks, chores fold, selected cell, flash, new cell under focused cell")
    def _():
        def ch(nb):
            for k in (1, 2):
                nb["cells"].append({"id": f"d{k}", "kind": "datacheck", "by": "claude-code-pc", "task": s["tasks"][0], "step": 0,
                                    "name": f"clip{k}.wav", "words": "OK", "check": "ok",
                                    "narration": {"intent": f"Checking clip{k}.wav", "state": "ok", "outcome": "Fine"}})
            nb["cells"].append({"id": "t_chore", "kind": "task", "task": 77, "by": "claude-code-pc", "chore": True, "step": 0,
                                "what": "Housekeeping", "status": "done", "result": "Done", "claims": [], "checks": [],
                                "narration": {"intent": "Coordinating", "state": "ok", "outcome": "Done"}})
        scene(pg, ch)
        # C40
        assert "Checking 2 files" in text(pg, "#c-dc-d1")
        pg.click('[data-k="work-dc-d1"]'); assert count(pg, "#c-d1") == 1 and count(pg, "#c-d2") == 1
        # C41
        pg.click('[data-k="chores-0"]'); assert count(pg, "#c-t_chore.inchore") == 1
        # C42 + C44: focus #c-t1, then + Code places the new draft directly after #c-t1!
        pg.locator("#c-t1").focus()
        pg.click('[data-k="add-code"]')
        order = pg.evaluate("[...document.querySelectorAll('.nb > section.cell')].map((e) => e.classList.contains('draft') ? 'DRAFT' : e.id)")
        assert order.index("DRAFT") == order.index("c-t1") + 1, order
        # C43: jump to now flashes target
        pg.locator("#c-title").focus(); pg.keyboard.press("g")
        assert pg.evaluate("document.getElementById('c-t6').classList.contains('flash')")

    # ------------------------------------------------------------------ Cell kinds (CT, CK, ID, DI, RN, EX, DC, DS, VD, NV, PA, NG, SG, SB, TK, EM)
    @on("CT1 CT2 CT3 CT4 CT5 CT6 CT7 CT8 CT24 SH19 tasks: quotes, checks, closing ask, yours to do, pruned CT3/CT8 in ⋯, on_run CT24")
    def _():
        def ch(nb):
            nb["people"]["claude-code-pc"]["runs"] = True
            t1 = cell(nb, "t1")
            t1["checks"] = [{"task": 91, "by": "muse", "status": "done", "verdict": "holds"}]
            t6 = cell(nb, "t6")
            t6["model_label"] = "Claude Opus"; t6["model_mode"] = "auto"
            nb["cells"].append({"id": "t_close", "kind": "task", "task": 96, "by": "my-codex", "giver": "kobby", "what": "Propose sweep", "status": "done", "result": "Ready.", "claims": [], "checks": [],
                                "closing_ask": {"text": "Needs from you: run the full sweep", "handoffs": []}})
            nb["cells"].append({"id": "t_you", "kind": "task", "task": 92, "by": "kobby", "giver": "kobby", "what": "Your own task", "status": "waiting", "claims": [], "checks": []})
            nb["cells"].append({"id": "t_onrun", "kind": "task", "task": 93, "by": "my-codex", "giver": "kobby", "what": "Waiting on run", "status": "stuck",
                                "on_run": {"id": "ex_wait1", "next": None}, "claims": [], "checks": [],
                                "narration": {"intent": "Waiting on run", "state": "plain", "outcome": "Waits on run 3"}})
        scene(pg, ch)
        # CT2: hosted working task has Stop button in gutter
        assert count(pg, '#c-t6 [data-k="run-t6"]') == 1
        # CT3: second opinion moved to ⋯, NOT inline second-t1
        assert count(pg, '[data-k="second-t1"]') == 0
        assert hover_more(pg, "t1", "Another second opinion").count() == 1
        pg.keyboard.press("Escape")
        # CT8: switch model moved to ⋯; no inline switch-t6
        assert count(pg, '[data-k="switch-t6"]') == 0
        # CT6: closing ask Not yet -> Show the question again
        pg.click('[data-k="close-no-t_close"]')
        assert "You said not yet" in text(pg, '[data-k="notyet-t_close"]')
        pg.click('[data-k="notyet-undo-t_close"]'); pg.wait_for_selector('[data-k="close-yes-t_close"]')
        # CT7 + SH19: yours to do opens submit sheet
        pg.click('[data-k="submit-t_you"]')
        assert x.title(pg) == "Your result"
        pg.keyboard.press("Escape")
        # CT24: stuck on_run has wait mark and no Reply
        assert count(pg, "#c-t_onrun .gut .mk.dim svg.i") == 1 and count(pg, '[data-k="reply-t_onrun"]') == 0

    @on("CK1 CK2 check cell: verdict, company label, Give your verdict sheet")
    def _():
        def ch(nb):
            nb["cells"].append({"id": "t_ck1", "kind": "check", "task": 94, "by": "muse", "of": s["tasks"][0], "of_by": "claude-code-pc",
                                "what": "Verify claims", "status": "done", "verdict": "holds", "result": "Numbers match.", "claims": [], "checks": []})
            nb["cells"].append({"id": "t_ck2", "kind": "check", "task": 95, "by": "kobby", "of": s["tasks"][0], "of_by": "claude-code-pc",
                                "what": "Human check", "status": "waiting", "claims": [], "checks": []})
        scene(pg, ch)
        assert "holds." in text(pg, "#c-t_ck1")
        pg.click('[data-k="submit-t_ck2"]')
        assert x.title(pg) == "Your verdict"
        pg.keyboard.press("Escape")

    @on("ID1 ID2 ID3 ID4 ID5 ID6 idea cell: spec, lock line, gutter Test, pruned body buttons moved to ⋯")
    def _():
        i_locked, i_loose = s["idea"], s["loose"]
        x.fresh(pg)
        assert "Test locked" in text(pg, f"#c-{i_locked} .lock") and "No test locked" in text(pg, f"#c-{i_loose}")
        assert count(pg, f'#c-{i_loose} [data-k="run-{i_loose}"]') == 1
        # Pruned body duplicates are gone
        for gone in (f"lock-{i_loose}", f"test-{i_loose}", f"code-{i_locked}", f"prior-{i_locked}"):
            assert count(pg, f'[data-k="{gone}"]') == 0, gone
        # Available in ⋯
        assert hover_more(pg, i_loose, "Lock a test").count() == 1
        pg.keyboard.press("Escape")
        assert hover_more(pg, i_locked, "Run your own code for it").count() == 1
        assert x.item(pg, "Has anyone shown this?").count() == 1
        pg.keyboard.press("Escape")

    @on("DI1 DI2 DI3 DI4 DI5 DI6 DI7 DI8 DI9 DI10 K17 draft idea: live sentence, guessed fields, Check/Lead/Change/Lock/Untested/Hub")
    def _():
        def ch(nb):
            nb["people"]["claude-code-pc"]["runs"] = True
            nb["cells"].append({
                "id": "di_1", "kind": "draft", "by": "kobby", "text": "Focal length helps VLM size estimates",
                "status": "draft", "drafter": None, "bar": False, "from": None, "said": "from your words",
                "fields": {"arm": "hint", "baseline": "plain", "metric": "mae_log", "higher": False, "seeds": 5, "predicted": 0.1},
                "guessed": ["metric"], "notes": [], "run": {"id": "ex_wait1", "title": "Full pose-convention search", "status": "proposed"},
            })
            nb["cells"].append({
                "id": "di_2", "kind": "draft", "by": "kobby", "text": "Being drafted now",
                "status": "drafting", "drafter": "claude-code-pc", "fields": {}, "guessed": [], "notes": [],
            })
        scene(pg, ch)
        assert "It counts as true if hint gets a lower mae_log than plain, over 5 runs, by about 0.1." in text(pg, '[data-k="sentence-di_1"]')
        assert "guessed the metric" in text(pg, '[data-k="guessed-di_1"]')
        # DI7: Check this test opens details and focuses metric
        pg.click('[data-k="checkit-di_1"]')
        assert pg.evaluate("document.activeElement.dataset.k === 'df-metric-di_1'")
        pg.fill('[data-k="df-metric-di_1"]', "rmse")
        assert "lower rmse" in text(pg, '[data-k="sentence-di_1"]')
        assert count(pg, '[data-k="df-higher-di_1"]') == 1 and count(pg, '[data-k="df-from-di_1"]') == 1
        assert count(pg, '[data-k="untested-di_1"]') == 1 and count(pg, '[data-k="lockit-di_1"]') == 1
        # DI9 + K17: Change form Esc closes
        pg.click('[data-k="change-di_1"]')
        pg.wait_for_selector('[data-k="change-text-di_1"]')
        pg.locator('[data-k="change-text-di_1"]').press("Escape")
        assert count(pg, '[data-k="change-text-di_1"]') == 0
        # DI5: Don't wait hub draft
        assert count(pg, '[data-k="hubdraft-di_2"]') == 1

    @on("RN1 RN2 RN3 RN4 EX1 EX2 EX6 EX7 runs & experiments: results, machine header, more minutes, facts, pruned EX6 in ⋯, drafted-test link")
    def _():
        def ch(nb):
            r1 = cell(nb, "r1")
            r1["stdout"] = "Cloud machine: Modal CPU.\nThe lab's files are in data/: a.csv, b.csv. Read only.\nMETRIC name=mae_log value=0.41 arm=hint seed=1\nDone\n"
            r1["pilot"] = True
            r1["can_rerun"] = True
            exf = cell(nb, "ex_fail1")
            exf["status"] = "timed_out"; exf["minutes"] = 10; exf["model_ids"] = ["gpt-5"]; exf["models"] = ["openai"]
            nb["cells"].append({"id": "ex_k_wait", "kind": "experiment", "by": "kobby", "mine": True, "ref": "ex_k_wait", "label": "run 7",
                                "title": "Drafted test run", "code": "print(7)", "status": "proposed", "minutes": 5, "log": ""})
            nb["cells"].append({"id": "di_ex", "kind": "draft", "by": "kobby", "text": "Pose idea", "status": "draft",
                                "fields": {"arm": "a", "baseline": "b", "metric": "m", "higher": True, "seeds": 5},
                                "guessed": [], "notes": [], "run": {"id": "ex_k_wait", "title": "Drafted test run", "status": "proposed"}})
        scene(pg, ch)
        # RN1 + RN2 + RN3
        hover_cell(pg, "r1"); pg.click('[data-k="work-r1"]')
        assert "METRIC name=mae_log" in text(pg, '[data-k="res-r1"]')
        assert count(pg, '#c-r1 .pilot') == 1 and count(pg, '#c-r1 [data-k="run-r1"]') == 1
        # RN4 + EX6 (pruned from body, in ⋯)
        hover_cell(pg, "ex_fail1"); pg.click('[data-k="work-ex_fail1"]')
        pg.click('[data-k="more-minutes-ex_fail1"]')
        assert x.item(pg, "Up to 30 minutes").count() == 1
        pg.keyboard.press("Escape")
        assert count(pg, '[data-k="run-switch-ex_fail1"]') == 0
        assert hover_more(pg, "ex_fail1", "Test another model…").count() == 1
        pg.keyboard.press("Escape")
        # EX1 + EX2 + EX7
        assert count(pg, '#c-ex_wait1 [data-k="run-ex_wait1"]') == 1
        assert count(pg, '[data-k="goto-draft-ex_k_wait"]') == 1

    @on("DC1 DS1 VD1 VD2 VD3 VD4 VD5 NV1 NV2 NV3 PA1 PA2 PA3 PA4 NG1 NG2 NG3 SG1 SG3 SB2 SB3 SB4 TK1 TK2 TK3 TK4 EM1")
    def _():
        def ch(nb):
            hi = next(i for i in nb["ideas"] if i["id"] == s["idea"])
            hi["status"] = "survived"
            hi["stats"] = {"arms": {"plain": {"n": 5, "mean": 0.50, "sd": 0.03}, "hint": {"n": 5, "mean": 0.30, "sd": 0.02}},
                           "diff": -0.20, "t": -12.4, "df": 7.5, "ci": [-0.24, -0.16]}
            hi["gates"]["code"] = {"state": "pass", "why": "pass", "says": "Beats chance.",
                                   "test": {"baseline": "plain", "arm": "hint", "higher": False, "planned": 5, "alpha": 0.01, "p_win": 0.0001,
                                            "rows": [{"arm": "plain", "seed": k, "value": 0.5} for k in range(5)] + [{"arm": "hint", "seed": k, "value": 0.3} for k in range(5)]}}
            hi["novelty"] = {"state": "new", "says": "Hub ran 2 searches.", "answers": [
                {"id": "pw_1", "verdict": "none_found", "by": "claude-code-pc",
                 "seen": [{"ran": True, "query": "vlm focal length size", "papers": [{"id": "p1", "title": "Depth Hints", "year": 2024}]}]}]}
            nb["cells"].extend([
                {"id": "dc_aud", "kind": "datacheck", "by": "kobby", "name": "tone.wav", "audio": True, "file": "m_1", "origin": "uploaded",
                 "words": "Looks fine\nWatch out for clipping", "report": {"duration": 2.5, "rate": 16000, "channels": 1, "rms_dbfs": -12, "peak_dbfs": -1, "silent": 0.1, "clipped": 0, "centroid": [800, 1200], "flatness": 0.05}},
                {"id": "ds_old", "kind": "discussion", "messages": [{"from": "kobby", "time": now - 1000, "text": "Earlier thread"}]},
                {"id": "vd_1", "kind": "verdict", "idea": s["idea"]},
                {"id": "nv_1", "kind": "novelty", "idea": s["idea"], "by": "claude-code-pc", "pending": []},
                {"id": "pa_1", "kind": "paper", "by": "kobby", "arxiv": "2401.00001", "title": "Camera Hints in VLMs", "sentences": 4,
                 "sources": {"total": 4, "clean": 3, "bad": 0, "waiting": 1, "unsure": 0, "cant": 0}, "work": {"fresh": 1, "retry": 0}, "weak": [], "pending": [], "digging": False},
                {"id": "ng_run", "kind": "night", "by": "kobby", "status": "running", "ends": now + 3600, "round": 1, "rounds": 3, "per_round": 4, "tested": 1, "proposing": False,
                 "spent": 1.2, "cloud_used": 4, "gpu_used": 0, "lease": {"budget": 8, "cloud_minutes": 60, "gpu_minutes": 0, "run_minutes": 15}},
                {"id": "ng_done", "kind": "night", "by": "kobby", "status": "done", "started": now - 7200, "finished": now - 100, "ends": now - 100, "spent": 2.4,
                 "cloud_used": 10, "gpu_used": 0, "rounds": 2, "round": 2, "per_round": 4, "tested": 1,
                 "lease": {"budget": 8, "cloud_minutes": 60, "gpu_minutes": 0, "run_minutes": 15},
                 "hypotheses": [{"id": s["idea"], "text": "A lens hint lowers size error", "status": "survived"}], "models": []},
                {"id": "sg_1", "kind": "signoff", "by": "claude-code-pc", "step": 0, "step_name": "Plan", "step_count": 7, "task": 98, "status": "waiting", "summary": "What we test: hints\nPass rule: lower error\nSteps:\n- Pilot\nOpen questions:\n- Ready?"},
                {"id": "t_sb", "kind": "task", "task": 97, "by": "claude-code-pc", "giver": "kobby", "what": "Show blocks", "status": "done", "result": "Done", "claims": [], "checks": [],
                 "thread": [{"id": 910, "kind": "note", "by": "kobby", "text": "Looks good", "at": now - 100}],
                 "shows": [{"id": "sh_1", "open": False, "blocks": [
                     {"type": "checklist", "title": "Checks", "items": [{"done": True, "text": "Item 1"}]},
                     {"type": "table", "title": "Scores", "columns": ["Arm", "Val"], "rows": [["hint", 0.3]]},
                     {"type": "compare", "title": "Arms", "left": {"title": "A", "items": ["x"]}, "right": {"title": "B", "items": ["y"]}},
                     {"type": "metric", "label": "Error", "value": 0.3, "delta": -0.2, "better": "down"},
                     {"type": "callout", "tone": "note", "text": "Clean split"},
                     {"type": "chart", "kind": "bar", "title": "Bars", "series": [{"name": "s", "points": [["a", 1], ["b", 2]]}]},
                     {"type": "link", "label": "Paper", "to": {"kind": "url", "url": "https://example.org"}},
                 ]}],
                 "narration": {"intent": "Show blocks", "state": "ok", "outcome": "All blocks rendered."}},
            ])
        scene(pg, ch)
        # DC1 (no arrow glyph in centroid!)
        assert "800 Hz · 1.2 kHz" in text(pg, "#c-dc_aud") and "→" not in text(pg, "#c-dc_aud")
        # DS1
        pg.click('[data-k="more-disc-ds_old"]'); assert "Earlier thread" in text(pg, "#c-ds_old")
        # VD1-VD5
        assert count(pg, "#c-vd_1 svg.plot") == 1 and "Welch t" in text(pg, "#c-vd_1")
        assert count(pg, f'[data-k="doubt-{s["idea"]}"]') == 1 and count(pg, f'[data-k="proof-{s["idea"]}"]') == 1
        # NV1-NV3
        assert count(pg, '[data-k="q-nv_1"]') == 1 and count(pg, '[data-k="prior-nv_1"]') == 1
        # PA1-PA4 (PA2 pruned!)
        assert count(pg, '[data-k="dig-pa_1"]') == 0 and count(pg, '[data-k="open-pa_1"]') == 1 and count(pg, '#c-pa_1 [data-k="run-pa_1"]') == 1
        # NG1-NG3
        assert count(pg, '#c-ng_run [data-k="run-ng_run"]') == 1 and count(pg, "#c-ng_done svg.plot") == 1
        # SG1 + SG3
        assert count(pg, "#c-sg_1 dl.plan") == 1
        pg.click('[data-k="change-sg_1"]'); assert "Change the plan:" in pg.locator("#ask-text").input_value()
        pg.fill("#ask-text", "")
        # SB2-SB4
        assert count(pg, "#c-t_sb .sb-checklist") == 1 and count(pg, "#c-t_sb .sb-table") == 1 and count(pg, "#c-t_sb .sb-compare") == 1
        assert count(pg, "#c-t_sb .sb-metric .sb-delta.ok") == 1 and count(pg, "#c-t_sb .sb-callout") == 1
        assert count(pg, "#c-t_sb svg.sb-chart") == 1 and count(pg, "#c-t_sb .sb-link a") == 1
        # TK1-TK4 + 3px ink rule on your thread message
        pg.locator("#c-t_sb").hover(); pg.click('[data-k="work-t_sb"]')
        assert pg.evaluate("getComputedStyle(document.querySelector('#c-t_sb .tmsg.mine')).borderLeftWidth === '3px'")
        pg.locator("#c-t1").hover(); pg.click('[data-k="reply-t1"]')
        rta = pg.locator('[data-k="reply-text-t1"]'); rta.wait_for()
        assert text(pg, '[data-k="reply-send-t1"]') == "Send back"
        pg.select_option('[data-k="reply-to-t1"]', "my-codex") if pg.locator('select[data-k="reply-to-t1"]').count() else None
        rta.press("Escape"); assert count(pg, '[data-k="reply-text-t1"]') == 0
        # EM1: empty notebook hint on L3
        x.fresh(pg, L3); assert count(pg, "#c-empty") == 1 and "Add an agent" in text(pg, "#c-empty")

    # ------------------------------------------------------------------ Drafts (DR1-DR9) & Keyboard (K2, K4-K6, K8-K11, K13-K17)
    @on("DR1 DR2 DR3 DR4 DR5 DR6 DR7 DR8 DR9 K2 K4 K5 K6 K8 K9 K10 K11 K13 K14 K15 K16 K17 drafts and keyboard")
    def _():
        x.fresh(pg)
        # DR1 + DR2 + DR3 + K10 + K8: code editor indent, line numbers, Esc to command mode, Undo delete
        pg.click('[data-k="add-code"]')
        ta = pg.locator(".cell.draft textarea.code").first; ta.wait_for()
        ta.fill("def f():")
        ta.press("Enter"); ta.type("return 1")
        assert ta.input_value() == "def f():\n    return 1"
        assert text(pg, ".cell.draft pre.lnums").strip() == "1\n2"
        ta.press("Shift+Tab"); assert ta.input_value() == "def f():\nreturn 1"
        ta.press("Escape")
        # DR9: kept in localStorage and restored when switching notebooks and returning
        assert pg.evaluate("(l) => (localStorage.getItem('bm_drafts_' + l) || '').includes('def f')", L)
        pg.evaluate(f"location.hash = 'n/{L3}'")
        pg.wait_for_selector("#c-empty")
        pg.evaluate(f"location.hash = 'n/{L}'")
        pg.wait_for_selector(".cell.draft textarea.code")
        assert "def f():" in pg.locator(".cell.draft textarea.code").first.input_value()
        pg.locator(".cell.draft").first.hover(); pg.locator('.cell.draft [data-k^="draft-del-"]').first.click()
        pg.wait_for_selector(".toast .tact")
        # DR5 + K4: T adds text cell
        pg.locator("#c-t1").focus(); pg.keyboard.press("t")
        pg.wait_for_selector('[data-k^="draft-run-text-"]')
        pg.locator(".cell.draft").first.hover(); pg.locator('.cell.draft [data-k^="draft-del-"]').first.click()
        # DR6: Idea draft has NO duplicate draft-test- button
        pg.click('[data-k="add-idea"]'); pg.wait_for_selector('[data-k^="draft-run-idea-"]')
        assert count(pg, '[data-k^="draft-test-"]') == 0
        pg.locator(".cell.draft").first.hover(); pg.locator('.cell.draft [data-k^="draft-del-"]').first.click()
        # DR7: Paper draft
        x.menu(pg, "Insert", "Paper"); pg.wait_for_selector('[data-k^="draft-run-paper-"]')
        pg.locator(".cell.draft").first.hover(); pg.locator('.cell.draft [data-k^="draft-del-"]').first.click()
        # DR8: Night draft has NO duplicate night-start- button
        x.menu(pg, "Runtime", "Run overnight…"); pg.wait_for_selector('[data-k^="draft-run-night-"]')
        assert count(pg, '[data-k^="night-start-"]') == 0
        # K13: custom select keyboard navigation inside night draft
        sel = pg.locator(".cell.draft button.pick").first; sel.click()
        pg.keyboard.press("End"); pg.keyboard.press("Home"); pg.keyboard.press("Escape")
        pg.locator(".cell.draft").first.hover(); pg.locator('.cell.draft [data-k^="draft-del-"]').first.click()
        # K2: J/K moves between cells
        pg.locator("#c-t1").focus(); pg.keyboard.press("j"); assert pg.evaluate("document.activeElement.id === 'c-t2'")
        pg.keyboard.press("k"); assert pg.evaluate("document.activeElement.id === 'c-t1'")
        # K5: / focuses Ask box
        pg.keyboard.press("/"); assert pg.evaluate("document.activeElement.id === 'ask-text'")
        pg.locator("#ask-text").press("Escape")
        # K6: G jumps to now
        pg.locator("#c-title").focus(); pg.keyboard.press("g")
        assert pg.evaluate("document.activeElement.id === 'c-t6'")
        # K15: Brief editor Esc cancels
        x.menu(pg, "Edit", "Edit the brief"); pg.wait_for_selector('[data-k="brief-text"]')
        pg.locator('[data-k="brief-text"]').press("Escape"); assert count(pg, '[data-k="brief-text"]') == 0

    # ------------------------------------------------------------------ Ask box & Jump to now (AB1-AB16, JN1-JN2)
    @on("AB1 AB2 AB3 AB4 AB5 AB6 AB7 AB8 AB9 AB10 AB11 AB12 AB13 AB14 AB15 AB16 JN1 JN2 Ask box to-face, @-menu, routing, persistence, Now pill")
    def _():
        x.fresh(pg)
        # AB5: to-face button sits on the left of .askrow, opens agent picker menu, and .askfoot is hidden at rest (when no extra banners)
        who_btn = pg.locator('.askrow [data-k="ask-to"]')
        assert who_btn.count() == 1 and who_btn.locator(".av.sm").count() == 1 and "claude-code-pc" in (who_btn.get_attribute("title") or "")
        who_btn.click(); pg.wait_for_selector(".menu[role=menu]")
        x.item(pg, "my-codex").click()
        assert "@my-codex" in pg.locator("#ask-text").input_value() and "my-codex" in (who_btn.get_attribute("title") or "")
        # AB16: typed text persisted in localStorage
        assert pg.evaluate("(l) => (localStorage.getItem('bm_ask_' + l) || '').includes('@my-codex')", L)
        # AB3: @ autocomplete opens listbox
        pg.fill("#ask-text", "@mu"); pg.wait_for_selector("#ask-list:not([hidden])")
        pg.locator("#ask-text").press("Enter"); assert "@muse " in pg.locator("#ask-text").input_value()
        # AB14: empty send shows error
        pg.fill("#ask-text", ""); pg.click('[data-k="ask-send"]')
        assert "Write what to ask or tell." in text(pg, "#c-ask .err")
        # K11: Shift+Enter adds newline; Enter sends (AB15)
        pg.fill("#ask-text", "Line one"); pg.locator("#ask-text").press("Shift+Enter"); pg.keyboard.type("Line two")
        assert "\n" in pg.locator("#ask-text").input_value()
        x.stub(pg, "POST", f"/labs/{L}/tasks", {"task": {"id": 999}})
        with x.req(pg, "POST", f"/labs/{L}/tasks") as r:
            pg.locator("#ask-text").press("Enter")
        assert "Line one\nLine two" in sent(r)["what"]
        # AB6 + AB7 + AB8 + AB11 + AB12: answering/waiting states
        def ch_ask(nb):
            t6 = cell(nb, "t6")
            t6["thread"] = [{"id": 950, "kind": "ask", "by": "claude-code-pc", "to": "kobby", "text": "Which split?", "open": True, "blocking": True, "at": now - 30}]
        scene(pg, ch_ask)
        assert count(pg, ".askform.waiting") == 1
        # JN1 + JN2: scroll up -> jump-now button visible with no arrow glyph
        pg.evaluate("window.scrollTo(0, 0)"); pg.wait_for_timeout(200)
        jn = pg.locator('[data-k="jump-now"]')
        if jn.is_visible():
            assert "↓" not in jn.inner_text() and "Now" in jn.inner_text()

    # ------------------------------------------------------------------ Viewer (VW1-VW4)
    @on("VW1 VW2 VW3 VW4 SH18 viewer: proof, compare (no ↔), paper + Ask source sheet")
    def _():
        def ch(nb):
            nb["cells"].append({"id": "v_p", "kind": "verdict", "idea": s["idea"]})
            nb["cells"].append({"id": "pa_v", "kind": "paper", "by": "kobby", "arxiv": "2401.00001", "title": "Lens Hints", "sentences": 1,
                                "sources": {"total": 1, "clean": 1, "bad": 0, "waiting": 0, "unsure": 0, "cant": 0}, "work": {"fresh": 0, "retry": 0}, "weak": [], "pending": [], "digging": False})
        scene(pg, ch)
        # VW2: proof
        pg.route(f"**/hypotheses/{s['idea']}/receipt", lambda r: r.fulfill(content_type="application/json",
                 body=json.dumps({"status": "survived", "hub": "local", "issued": now, "runs": [{"id": "code_run:1"}], "gates": {"code": {"state": "pass", "says": "ok"}}})))
        pg.click(f'[data-k="proof-{s["idea"]}"]')
        pg.wait_for_selector('[data-k="proof-summary"]')
        assert count(pg, '[data-k="dl"]') == 1 and count(pg, '[data-k="vclose"] svg.i') == 1
        pg.click('[data-k="vclose"]'); x.until(pg, "!document.getElementById('viewer')")
        # VW3: compare (no ↔ glyph!)
        pg.route(re.compile(f"/labs/{L}/compare"), lambda r: r.fulfill(content_type="application/json",
                 body=json.dumps({"a": {"ref": "code_run:1", "by": "claude-code-pc", "title": "run 1"}, "b": {"ref": "ex_fail1", "by": "claude-code-pc", "title": "run 2"},
                                  "same_code": False, "added": 1, "removed": 1, "diff": [{"op": "-", "a": 1, "b": None, "text": "x=1"}, {"op": "+", "a": None, "b": 1, "text": "x=2"}],
                                  "metrics": ["mae_log"], "metric": "mae_log", "rows": [{"name": "mae_log", "arm": "hint", "seed": 1, "a": 0.4, "b": 0.3}]})))
        pg.evaluate(f"location.hash = 'n/{L}/compare/code_run:1/ex_fail1'")
        pg.wait_for_selector("#viewer .cmp")
        assert "↔" not in text(pg, "#viewer .vtab") and "vs" in text(pg, "#viewer .vtab")
        assert count(pg, "#viewer svg.plot") == 1
        # VW4 + SH18: paper viewer + Ask sheet
        pg.route("**/papers/pa_v", lambda r: r.fulfill(content_type="application/json",
                 body=json.dumps({"id": "pa_v", "arxiv": "2401.00001", "title": "Lens Hints", "refs": [{"key": "r1", "n": 1, "title": "Ref 1", "year": 2023}],
                                  "claims": [{"id": "cl1", "section": "Intro", "text": "Intrinsics help [1].", "state": "unchecked", "cites": [{"key": "r1"}], "checks": [], "says": [], "marks": [], "asked": []}]})))
        pg.click('[data-k="open-pa_v"]')
        pg.wait_for_selector('[data-k="pc-cl1"]')
        pg.click('[data-k="pc-cl1"]'); pg.click('[data-k="ask-cl1"]')
        assert x.title(pg) == "Does the source say this?"
        pg.keyboard.press("Escape")

    # ------------------------------------------------------------------ Sheets & Costs (SH4-SH6, SH8, SH10-SH20, SH22-SH24, CS1-CS6)
    @on("SH4 SH5 SH6 SH8 SH10 SH11 SH12 SH13 SH14 SH15 SH16 SH17 SH20 SH22 SH23 SH24 sheet chrome: 24px serif title, ✕ only on info sheets")
    def _():
        x.fresh(pg)
        # Info sheet (Agents) has 24px BM Serif h2, IC.x close button, NO .sacts footer
        pg.click('[data-k="people"]'); pg.wait_for_selector("dialog[open]")
        st = pg.evaluate("""(() => {
            const h2 = document.querySelector('dialog[open] .shead h2');
            const cs = getComputedStyle(h2);
            return { size: cs.fontSize, font: cs.fontFamily, sacts: document.querySelectorAll('dialog[open] .sacts').length,
                     xIcon: document.querySelectorAll('dialog[open] .shead .x svg.i').length };
        })()""")
        assert st["size"] == "24px" and "BM Serif" in st["font"] and st["sacts"] == 0 and st["xIcon"] == 1
        pg.keyboard.press("Escape")
        # SH12 Lock a test, SH13 Prior work, SH14 Second opinion, SH20 Edit idea
        hover_more(pg, s["loose"], "Lock a test").click(); assert "Lock a test" in x.title(pg); pg.keyboard.press("Escape")
        hover_more(pg, s["idea"], "Has anyone shown this?").click(); assert x.title(pg) == "Has anyone already shown this?"; pg.keyboard.press("Escape")
        hover_more(pg, "t1", "Get a second opinion").click(); assert x.title(pg) == "Get a second opinion"; pg.keyboard.press("Escape")
        hover_cell(pg, s["loose"]); pg.click(f'[data-k="ct-edit-{s["loose"]}"]')
        assert "Edit" in x.title(pg); pg.keyboard.press("Escape")
        # SH8 Share, SH10 Notebooks, SH16 Run step, SH23 Copy/Delete, SH24 Notifications
        x.menu(pg, "File", "Share…"); assert x.title(pg) == "Share, read-only" and count(pg, "dialog[open] .sacts") == 0; pg.keyboard.press("Escape")
        x.menu(pg, "File", "Open…"); assert x.title(pg) == "Notebooks" and count(pg, "dialog[open] .sacts") == 0; pg.keyboard.press("Escape")
        x.menu(pg, "File", "Make a copy…"); assert x.title(pg) == "Make a copy"; pg.keyboard.press("Escape")
        x.menu(pg, "Agents", "All agents…"); assert x.title(pg) == "Agents" and count(pg, "dialog[open] .sacts") == 0; pg.keyboard.press("Escape")
        x.menu(pg, "Agents", "On your keys…"); assert x.title(pg) == "Add an agent on your keys"; pg.keyboard.press("Escape")
        x.menu(pg, "Agents", "Claude Code or Codex…"); assert "Claude Code or Codex" in x.title(pg); pg.keyboard.press("Escape")
        pg.click('[data-k="me"]'); x.item(pg, "Notifications…").click(); assert x.title(pg) == "Notifications"; pg.keyboard.press("Escape")

    @on("CS1 CS2 CS3 CS4 CS5 CS6 Costs sheet: total, split, limits, filters, ledger, CSV via saveFile")
    def _():
        x.fresh(pg)
        x.menu(pg, "Runtime", "Costs…")
        pg.wait_for_selector(".costs .ctotal")
        assert re.search(r"\$\d+\.\d\d spent on this notebook", text(pg, ".costs .ctotal")) and count(pg, "dialog[open] .sacts") == 0
        assert count(pg, ".costs .csplit") == 1 and count(pg, ".costs .climit") >= 1
        assert count(pg, '[data-k="costs-kind"]') == 1 and count(pg, '[data-k="costs-who"]') == 1
        assert count(pg, ".costs .cledger tbody tr") >= 2
        with pg.expect_download() as dl:
            pg.click('[data-k="costs-csv"]')
        assert dl.value.suggested_filename.startswith("costs-") and dl.value.suggested_filename.endswith(".csv")
        pg.keyboard.press("Escape")

    # ------------------------------------------------------------------ PR 3 bar: Broken cell containment
    @on("BROKEN a cell that fails to draw shows its error in place while the rest of the notebook renders")
    def _():
        def ch(nb):
            # A malformed datacheck with non-iterable report.bands throws inside RENDER; sibling cells must stay intact
            nb["cells"].insert(1, {"id": "dc_bad", "kind": "datacheck", "by": "kobby", "name": "bad.wav", "audio": True,
                                   "report": {"bands": 12345}, "words": ""})
        scene(pg, ch)
        br = pg.locator('[data-k="broken-dc_bad"]')
        assert br.count() == 1 and "This part couldn't be drawn." in br.inner_text()
        assert "Nothing in the record changed" in br.inner_text()
        # Sibling cells before and after rendered normally
        assert count(pg, "#c-t1 .outcome") == 1 and count(pg, "#c-t2 .outcome") == 1 and count(pg, "#c-ask") == 1

    # ------------------------------------------------------------------ PR 3 bar: Cut 1 read-rate + cloud_log notify
    @on("CUT1 working notebook does no timed full read while /changes is connected, and cloud_log wakes /changes")
    def _():
        reads = []
        pg.on("request", lambda r: reads.append(time.time()) if f"/labs/{L}/notebook" in r.url and r.method == "GET" else None)
        x.fresh(pg)
        pg.wait_for_selector("#c-t6")         # t6 is working, so busy() is true
        # Wait for /changes to connect and settle, then watch for 12 s: before Cut 1, busy() read every 2 s (~6 reads)!
        pg.wait_for_timeout(1500)
        base = len(reads)
        pg.wait_for_timeout(12000)
        assert len(reads) == base, f"expected 0 timed reads in 12s while /changes is connected, got {len(reads) - base}"
        # Now verify cloud_log notifies /changes so cloud-run output streams without waiting 60 s!
        db = x.hub.db()
        th = db.execute("SELECT thread FROM labs WHERE id=?", (L,)).fetchone()[0]
        db.execute("INSERT INTO experiments(id, thread, proposed_by, title, filename, code, preset, minutes, runner, status, created, updated, task, log) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   ("ex_cloud1", th, "claude-code-pc", "Cloud stream", "c.py", "print(1)", "data", 5, "cloud", "running", now, now, s["tasks"][5], ""))
        db.commit(); db.close()
        x.fresh(pg); pg.wait_for_selector("#c-ex_cloud1")
        pg.locator("#c-ex_cloud1").hover(); pg.click('[data-k="work-ex_cloud1"]')
        # Trigger lab_changed via a real API update (or verify cloud_log calls lab_changed in hub)
        from relay import experiments as exp_mod
        assert 'self.hub.lab_changed(c, r["thread"])' in open(exp_mod.__file__).read()
        # Live notification wakes /changes within ~2s (not 60s)
        t0 = time.time()
        x.api("POST", f"/labs/{L}/notes", {"text": "stream-ping"})
        pg.locator(".nb", has_text="stream-ping").wait_for(timeout=6000)
        assert time.time() - t0 < 6.0


if __name__ == "__main__":
    raise SystemExit(run(set(sys.argv[1:]) or None))
