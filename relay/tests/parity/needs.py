"""PR 2 of the redesign: Needs you, and the top of the notebook (the question, where its idea stands, the step, the
brief). One check per feature row it touches (bench/notebook-feature-map.md): N1, N3-N9, N13-N22, NY1-NY18, CT10-CT23,
EX3-EX5, R4, SH9, SH21, AB11, SG2, SB1, VD6, K7, BG24; then the founder's decisions for the bar and the read counts.

    python3 -m relay.tests.parity.needs            # every check; exit code 1 if any fails
    python3 -m relay.tests.parity.needs NY6 CT17   # only these rows

The seeded notebook has two decisions of its own (a run waiting for an OK, a task stuck on a download). Every other
state a row can be in is put into the notebook the app reads, in the hub's own shape (a question, a hold, a limit, each
way a task can be stuck), and each call a button sends is answered here: the check is the row and the call."""
import json
import re
import sys
import time
import urllib.request

from playwright.sync_api import sync_playwright

from . import shell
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
    L, L3, s = x.L, x.L3, x.s
    pg, am = x.page("kobby"), x.page("ama")
    want = (lambda row: not only or row.split(" ")[0] in only)

    def on(row):
        def wrap(fn):
            if want(row):
                try:
                    check(row, fn)
                finally:                         # a call that follows the one a check waited for is answered here too, then the stubs go
                    for page in (pg, am):
                        page.wait_for_timeout(250)
                        page.unroute_all(behavior="wait")
            return fn
        return wrap
    text = lambda page, sel: page.locator(sel).first.inner_text()
    count = lambda page, sel: page.locator(sel).count()
    active = lambda page: page.evaluate("(() => { const a = document.activeElement; return { id: a.id, k: a.dataset ? a.dataset.k || '' : '', at: a.dataset ? a.dataset.at || '' : '', row: !!(a.classList && a.classList.contains('nrow')) }; })()")
    row = lambda page, need, n=0: page.locator(f'#c-next .nrow[data-need="{need}"]').nth(n)
    now = time.time()

    def scene(page, change, lab=None):
        """Open the notebook as the hub would send it after `change`: a state put into the read, in the hub's shape."""
        def answer(route):
            if route.request.method != "GET":
                return route.fallback()
            try:
                r = route.fetch()
                nb = r.json()
                change(nb)
                route.fulfill(response=r, body=json.dumps(nb))
            except Exception:                    # the page moved on while this read was in flight: nothing to answer
                pass
        page.unroute_all(behavior="wait")
        page.route(re.compile(f"/labs/{lab or L}/notebook"), answer)
        x.fresh(page, lab or L)
        page.wait_for_selector("#c-next")

    def more(page, r, label):
        r.locator(".nmore").click()
        page.wait_for_selector(".menu[role=menu]")
        return x.item(page, label)
    cell = lambda nb, cid: next(c for c in nb["cells"] if c["id"] == cid)
    probs = lambda *ps: (lambda nb: nb["lab"].__setitem__("problems", list(ps)))
    sent = lambda r: r.value.post_data_json

    def stuck(action, alt=None, **card):          # the stuck task (t5), with the card the hub would give it for this way out
        def change(nb):
            c = cell(nb, "t5")
            c["narration"]["stuck"] = {"state": "fail", "what": "Stuck: it stopped.", "todo": "", "action": action, "alt": alt, **card}
            nb["lab"]["problems"] = [{"kind": "stuck", "who": "muse", "task": 5, "fix": "open_task", "cause": "stopped", "text": "muse is stuck on “Skeptic's check of the search”."}]
        return change

    # ------------------------------------------------------------------ the bar itself
    @on("N13 N21 the bar: a left rule, its count, one row per decision")
    def _():
        x.fresh(pg); pg.wait_for_selector("#c-next .needs")
        assert text(pg, '[data-k="next-label"]').split() == ["Needs", "you", "2"] and count(pg, "#c-next .nrow") == 2
        assert pg.evaluate("(() => { const n = document.querySelector('#c-next .needs'), st = getComputedStyle(n); return st.borderLeftWidth === '3px' && st.backgroundColor === 'rgba(0, 0, 0, 0)' && getComputedStyle(document.getElementById('c-next')).position !== 'sticky'; })()")
        assert pg.evaluate("[...document.querySelectorAll('#c-next .nrow')].every((r) => r.querySelectorAll('.nacts > .btn').length <= 1)")       # one main button a row

    @on("N14 N16 a row's words go to its cell")
    def _():
        x.fresh(pg); row(pg, "approve").locator(".ntext").click(); x.until(pg, "document.activeElement.id === 'c-ex_wait1'")
        assert count(pg, '#c-next [data-k="next-goto"]') == 0

    @on("NY9 EX3 K7 Approve is the row's button; Enter on the selected row presses it")
    def _():
        x.fresh(pg); x.stub(pg, "POST", "/experiments/ex_wait1/approve", {"id": "ex_wait1"})
        with x.req(pg, "POST", "/experiments/ex_wait1/approve"): row(pg, "approve").locator(".nacts > .btn").click()
        x.fresh(pg); x.stub(pg, "POST", "/experiments/ex_wait1/approve", {"id": "ex_wait1"}); row(pg, "approve").focus()
        assert row(pg, "approve").get_attribute("aria-keyshortcuts") == "Enter"
        with x.req(pg, "POST", "/experiments/ex_wait1/approve"): pg.keyboard.press("Enter")
        x.fresh(pg); row(pg, "approve").focus(); pg.keyboard.press("ArrowDown"); assert active(pg)["at"] == "t5"
        pg.keyboard.press("ArrowUp"); assert active(pg)["at"] == "ex_wait1"

    @on("EX4 approve and turn autopilot on, behind ⋯")
    def _():
        x.fresh(pg); x.stub(pg, "POST", "/experiments/ex_wait1/approve", {"id": "ex_wait1"}); x.stub(pg, "PUT", f"/labs/{L}$", {"id": L})
        with x.req(pg, "POST", "/experiments/ex_wait1/approve"), x.req(pg, "PUT", f"/labs/{L}$") as r:
            more(pg, row(pg, "approve"), "Approve, and let later runs and models start without asking").click()
        assert sent(r) == {"autopilot": True}

    @on("EX5 Decline, behind ⋯")
    def _():
        x.fresh(pg); x.stub(pg, "POST", "/experiments/ex_wait1/decline", {"id": "ex_wait1"})
        with x.req(pg, "POST", "/experiments/ex_wait1/decline"): more(pg, row(pg, "approve"), "Decline").click()

    @on("N22 a cell whose decision is a row says In Needs you, and goes to the row")
    def _():
        x.fresh(pg); link = pg.locator('[data-k="held-ex_wait1"]'); assert link.inner_text() == "In Needs you" and count(pg, '[data-k="approve-ex_wait1"]') == 0
        link.click(); a = active(pg); assert a["row"] and a["at"] == "ex_wait1"
        assert pg.locator('[data-k="held-t5"]').inner_text() == "In Needs you" and count(pg, '[data-k^="fix-net-"]') == 0 and count(pg, '[data-k="drop-t5"]') == 0

    # ------------------------------------------------------------------ a stuck task: its way out in its row
    @on("NY11 CT20 a task that needs a download: Let it download")
    def _():
        x.fresh(pg); x.stub(pg, "POST", "/tasks/5/internet", {"said": "One run may download it."}); b = row(pg, "stuck").locator(".nacts > .btn")
        assert b.get_attribute("title") == "Let it download" and b.get_attribute("aria-label") == "Let it download" and b.locator("svg").count() == 1
        assert row(pg, "stuck").locator('.ntext [aria-label="Stuck"]').count() == 1
        with x.req(pg, "POST", "/tasks/5/internet"): b.click()
        # a member who gave the task sees why they can't: only the head lets a run use the internet
        scene(am, lambda nb: cell(nb, "t5").__setitem__("giver", "ama")); assert "Only kobby can let a run use the internet." in row(am, "stuck").inner_text() and row(am, "stuck").locator(".nacts > .btn").count() == 0

    @on("NY11 two tasks stuck on downloads: one row, one button for both")
    def _():
        def two(nb):
            c = json.loads(json.dumps(cell(nb, "t5"))); c.update(id="t8", task=8); nb["cells"].append(c)
            nb["lab"]["problems"].insert(0, {"kind": "stuck", "who": "muse", "task": 8, "fix": "open_task", "cause": "net", "text": "muse is stuck on another download."})
        scene(pg, two); x.stub(pg, "POST", f"/labs/{L}/internet", {"said": "They may download."})
        assert count(pg, '#c-next .nrow[data-need="stuck"]') == 1 and "2 tasks need files from the internet" in row(pg, "stuck").inner_text()
        with x.req(pg, "POST", f"/labs/{L}/internet"): row(pg, "stuck").locator(".nacts > .btn").click()

    @on("CT23 give-to is just faces, in the row")
    def _():
        x.fresh(pg); x.stub(pg, "POST", "/tasks/5/reassign", {"id": 5}); faces = row(pg, "stuck").locator(".give .face")
        assert faces.count() == 2 and row(pg, "stuck").locator(".give").inner_text().strip() in ("CM", "C\nM", "C M")
        f = pg.locator('[data-k="give-my-codex-t5-bar"]'); assert f.get_attribute("title") == "Give to my-codex"
        with x.req(pg, "POST", "/tasks/5/reassign") as r: f.click()
        assert sent(r) == {"to": "my-codex"}

    @on("CT22 Drop it, behind ⋯")
    def _():
        x.fresh(pg); x.stub(pg, "POST", "/tasks/5/drop", {"id": 5})
        with x.req(pg, "POST", "/tasks/5/drop"): more(pg, row(pg, "stuck"), "Drop it").click()

    @on("CT16 Reply, behind ⋯ (and as the main button when it is the way out)")
    def _():
        x.fresh(pg); more(pg, row(pg, "stuck"), "Reply").click(); pg.wait_for_selector('[data-k="reply-text-t5"]')
        scene(pg, stuck("reply")); b = row(pg, "stuck").locator(".nacts > .btn"); assert b.inner_text() == "Reply"; b.click(); pg.wait_for_selector('[data-k="reply-text-t5"]')

    @on("CT10 CT11 Try again")
    def _():
        scene(pg, stuck("retry", "reply")); x.stub(pg, "POST", "/tasks/5/reply", {"said": "muse is trying again"})
        with x.req(pg, "POST", "/tasks/5/reply") as r: row(pg, "stuck").locator(".nacts > .btn", has_text="Try again").click()
        assert sent(r) == {"text": "Try again."}

    @on("CT12 Raise the budget and try again (the head's)")
    def _():
        scene(pg, stuck("raise")); x.stub(pg, "POST", f"/labs/{L}/raise", {"budget": 20}); x.stub(pg, "POST", "/tasks/5/reply", {"said": "trying again"})
        b = row(pg, "stuck").locator(".nacts > .btn"); assert re.fullmatch(r"Raise to \$\d+ and try again", b.inner_text())
        with x.req(pg, "POST", f"/labs/{L}/raise") as r, x.req(pg, "POST", "/tasks/5/reply"): b.click()
        assert sent(r)["limit"] == "budget"
        mine = stuck("raise"); scene(am, lambda nb: (mine(nb), cell(nb, "t5").__setitem__("giver", "ama"))); assert "Only kobby can raise the budget." in row(am, "stuck").inner_text()

    @on("CT13 Raise the cloud time and try again")
    def _():
        scene(pg, stuck("cloud")); x.stub(pg, "POST", f"/labs/{L}/raise", {"cloud_limit": 120}); x.stub(pg, "POST", "/tasks/5/reply", {"said": "trying again"})
        b = row(pg, "stuck").locator(".nacts > .btn"); assert re.fullmatch(r"Raise to \d+ min and try again", b.inner_text())
        with x.req(pg, "POST", f"/labs/{L}/raise") as r, x.req(pg, "POST", "/tasks/5/reply"): b.click()
        assert sent(r)["limit"] == "cloud_limit"

    @on("CT14 Change budget opens the machine's limits")
    def _():
        scene(pg, stuck("budget")); row(pg, "stuck").locator(".nacts > .btn", has_text="Change budget").click(); assert x.title(pg) == "Where code runs"

    @on("CT15 Fix it in Keys")
    def _():
        scene(pg, stuck("keys"))
        with x.req(pg, "GET", "/me/keys$"): row(pg, "stuck").locator(".nacts > .btn", has_text="Fix it in Keys").click()
        pg.wait_for_selector(".klist")

    @on("CT17 Go ahead: it stopped after its plan was approved")
    def _():
        scene(pg, stuck("ahead", approved="Shall I run the pilot?", approver="kobby", answer="Approve")); x.stub(pg, "POST", "/tasks/5/reply", {"said": "muse is going ahead"})
        b = row(pg, "stuck").locator(".nacts > .btn"); assert b.get_attribute("title") == "Go ahead" and b.locator("svg").count() == 1
        with x.req(pg, "POST", "/tasks/5/reply") as r: b.click()
        assert "Carry on with it." in sent(r)["text"] and "Shall I run the pilot?" in sent(r)["text"]

    @on("CT18 it waits on its own run: the cell links to the run; nothing to decide in the bar")
    def _():
        scene(pg, stuck("run", run="ex_wait1", state="need")); assert row(pg, "stuck").locator(".nacts").count() == 0
        pg.locator('[data-k="fix-run-t5"]', has_text="Go to the run").click(); x.until(pg, "document.activeElement.id === 'c-ex_wait1'")
        assert count(pg, '[data-k^="give-"][data-k$="-t5"]') == 0

    @on("CT19 its result went on: the cell links to that task; no Drop")
    def _():
        scene(pg, stuck("next", next=6)); b = pg.locator('[data-k="fix-next-t5"]'); assert b.inner_text() == "See task 6" and count(pg, '[data-k="drop-t5"]') == 0
        b.click(); x.until(pg, "document.activeElement.id === 'c-t6'")

    # ------------------------------------------------------------------ the other rows
    @on("NY1 stopped: Resume for the head, who stopped it for a member")
    def _():
        stopped = lambda nb: nb["lab"].__setitem__("paused", True)        # put into the read: really stopping would hold every task for the checks below
        scene(pg, stopped); x.stub(pg, "PUT", f"/labs/{L}/paused", {"said": "Resumed. Each task waits for your Go."})
        assert count(pg, "#c-next .nrow") == 1 and "Everything is stopped." in row(pg, "stopped").inner_text()
        with x.req(pg, "PUT", f"/labs/{L}/paused") as r: row(pg, "stopped").locator(".nacts > .btn", has_text="Resume").click()
        assert sent(r) == {"paused": False}
        scene(am, stopped); assert "kobby stopped everything" in row(am, "stopped").inner_text() and row(am, "stopped").locator(".btn").count() == 0

    blocked = {"limit": "budget", "headline": "Add $5 and keep going", "detail": "$5.00 of $5 is spent; the pilot needs about $2 more.", "was": 5, "to": 10, "spent": 5, "tasks": ["t5"]}

    @on("NY2 N20 CT21 held at a limit: one tap to keep going; another amount and Stop here behind ⋯")
    def _():
        hold = lambda nb: nb.__setitem__("blocked", dict(blocked))
        scene(pg, hold); x.stub(pg, "POST", f"/labs/{L}/keep-going", {"said": "Budget $10 · continuing"}); x.stub(pg, "POST", "/tasks/5/drop", {"id": 5})
        r0 = row(pg, "budget"); assert "the pilot needs about $2 more" in r0.inner_text() and pg.evaluate("document.querySelector('#c-next .nrow').dataset.need") == "budget"
        with x.req(pg, "POST", f"/labs/{L}/keep-going") as r: r0.locator(".nacts > .btn", has_text="Add $5 and keep going").click()
        assert sent(r) == {"limit": "budget", "was": 5, "to": 10}
        scene(pg, hold); x.stub(pg, "POST", f"/labs/{L}/keep-going", {"said": "ok"}); more(pg, row(pg, "budget"), "Choose amount…").click()
        pg.fill('[data-k="relief-amount"]', "12")
        with x.req(pg, "POST", f"/labs/{L}/keep-going") as r: pg.locator("dialog[open] button[type=submit]").click()
        assert sent(r)["to"] == 12
        scene(pg, hold); x.stub(pg, "POST", "/tasks/5/drop", {"id": 5})
        with x.req(pg, "POST", "/tasks/5/drop"): more(pg, row(pg, "budget"), "Stop here").click()
        assert pg.locator('[data-k="held-t5"]').count() == 1                # the blocked task's cell points at the row
        scene(am, hold); assert "Only kobby can add to the budget." in row(am, "budget").inner_text() and row(am, "budget").locator(".btn").count() == 0

    def asks(*qs):
        def change(nb):
            cell(nb, "t6")["thread"] = list(qs)
        return change

    @on("NY3 a model to approve: Approve, with Pick another behind ⋯")
    def _():
        scene(pg, asks({"id": 91, "kind": "ask", "open": True, "to": "kobby", "by": "claude-code-pc", "at": now, "text": "Use Claude Opus for this task?", "proposal": {"label": "Claude Opus"}, "options": []}))
        x.stub(pg, "POST", "/tasks/6/reply", {"said": "ok"}); r0 = row(pg, "model")
        with x.req(pg, "POST", "/tasks/6/reply") as r: r0.locator(".nacts > .btn", has_text="Approve").click()
        assert sent(r) == {"text": "Approve", "ask": 91}
        assert more(pg, r0, "Pick another").count() == 1

    question = {"id": 92, "kind": "ask", "open": True, "to": "kobby", "by": "claude-code-pc", "at": now, "text": "Use the 4 good clips?", "blocking": True, "options": ["Yes, use the 4", "Find replacements first", "Stop"]}

    @on("NY4 N15 N19 SB1 a question: its first answer is the button, the others and Answer in words behind ⋯")
    def _():
        scene(pg, asks(question)); x.stub(pg, "POST", "/tasks/6/reply", {"said": "ok"}); r0 = row(pg, "question")
        assert "asks you: “Use the 4 good clips?”" in r0.inner_text() and r0.locator(".nacts > .btn").count() == 1
        with x.req(pg, "POST", "/tasks/6/reply") as r: r0.locator(".nacts > .btn", has_text="Yes, use the 4").click()
        assert sent(r) == {"text": "Yes, use the 4", "ask": 92}
        scene(pg, asks(question)); x.stub(pg, "POST", "/tasks/6/reply", {"said": "ok"})
        with x.req(pg, "POST", "/tasks/6/reply") as r: more(pg, row(pg, "question"), "Find replacements first").click()
        assert sent(r)["text"] == "Find replacements first"
        scene(pg, asks(question)); assert more(pg, row(pg, "question"), "Stop").count() == 1; x.item(pg, "Answer in words").click(); pg.wait_for_selector('[data-k="reply-text-t6"]')
        assert row(pg, "approve").locator(".nacts > .btn", has_text="Approve").count() == 1          # the run that waits is still one press away
        assert pg.evaluate("[...document.querySelectorAll('#c-next .nrow')].map((r) => r.dataset.need)")[0] == "question"

    @on("AB11 the Ask box still says who waits on you")
    def _():
        scene(pg, asks(question)); pg.wait_for_selector('[data-k="ask-waiting"]')

    @on("NY5 an agent wants to open a page: Allow; this site, and Not now, behind ⋯")
    def _():
        fetch = lambda nb: nb.__setitem__("fetch_asks", [{"id": "fa_1", "url": "https://example.org/data.csv", "host": "example.org", "agent": "claude-code-pc"}])
        for label, answer in (("", "once"), ("Allow this site for this notebook", "site"), ("Not now", "no")):
            scene(pg, fetch); x.stub(pg, "POST", "/fetch-asks/fa_1", {"ok": True}); r0 = row(pg, "fetch")
            with x.req(pg, "POST", "/fetch-asks/fa_1") as r: (more(pg, r0, label) if label else r0.locator(".nacts > .btn", has_text="Allow")).click()
            assert sent(r) == {"answer": answer}, label

    def held(hold, n=1, started=None):
        def change(nb):
            for i in range(n):
                c = json.loads(json.dumps(cell(nb, "t6")))
                c.update(id=f"t{9 + i}", task=9 + i, by="my-codex", giver="claude-code-pc", status="waiting", hold=hold, what="Check the lens data in the EXIF", started=started, doing=None, progress=None, thread=[])
                c["narration"].update(state="need", outcome="Waits for your OK.", stuck=None)
                nb["cells"].append(c)
        return change

    @on("NY6 a hand-off waits for your OK: OK; Not now and OK the rest behind ⋯")
    def _():
        scene(pg, held("handoff", 2)); x.stub(pg, "POST", "/tasks/9/ok", {"said": "my-codex has it"}); x.stub(pg, "POST", "/tasks/9/not-now", {"said": "Not now"}); r0 = row(pg, "held")
        assert re.search(r"claude-code-pc wants \W*\w?\W*my-codex to check the lens data", r0.inner_text())
        with x.req(pg, "POST", "/tasks/9/ok") as r: r0.locator(".nacts > .btn", has_text="OK").click()
        assert sent(r) == {"rest": False}
        scene(pg, held("handoff", 2)); x.stub(pg, "POST", "/tasks/9/ok", {"said": "ok"})
        with x.req(pg, "POST", "/tasks/9/ok") as r: more(pg, row(pg, "held"), "OK the rest of this step").click()
        assert sent(r) == {"rest": True}
        scene(pg, held("handoff", 2)); x.stub(pg, "POST", "/tasks/9/not-now", {"said": "Not now"})
        with x.req(pg, "POST", "/tasks/9/not-now"): more(pg, row(pg, "held"), "Not now").click()

    @on("NY6 a step's first task waits for Go: Go; Change it and Stop behind ⋯")
    def _():
        scene(pg, held("step")); x.stub(pg, "POST", "/tasks/9/ok", {"said": "Going"}); x.stub(pg, "PUT", "/tasks/9$", {"id": 9})
        assert row(pg, "held").locator(".nacts > .btn").inner_text() == "Go" and more(pg, row(pg, "held"), "Stop").count() == 1
        x.item(pg, "Change it").click(); pg.wait_for_selector('[data-k="hold-text-t9"]'); pg.fill('[data-k="hold-text-t9"]', "Check only the JPEGs")
        with x.req(pg, "PUT", "/tasks/9$") as r: pg.click('[data-k="hold-save-t9"]')
        assert sent(r) == {"what": "Check only the JPEGs"}

    @on("NY7 CT6 an agent proposes to go ahead: Approve; See it behind ⋯")
    def _():
        def propose(nb):
            cell(nb, "t1")["closing_ask"] = {"text": "Needs from you: shall I run the pilot with 8 seeds?", "handoffs": []}
        scene(pg, propose); x.stub(pg, "POST", "/tasks/1/reply", {"said": "Approved"}); r0 = row(pg, "proposal")
        assert "proposes: “shall I run the pilot with 8 seeds?”" in r0.inner_text()
        with x.req(pg, "POST", "/tasks/1/reply") as r: r0.locator(".nacts > .btn", has_text="Approve").click()
        assert sent(r) == {"text": "Approve"}
        assert more(pg, r0, "See it").count() == 1

    @on("NY8 a run that measures the question with no idea: lock its drafted test with the run, in one press")
    def _():
        def draft(nb):
            nb["cells"].append({"kind": "draft", "id": "dr_1", "by": "kobby", "status": "ready", "text": "A lens hint lowers size error", "time": now, "step": 0, "guessed": [], "notes": [], "drafter": None, "said": None, "from": None, "bar": False,
                                "fields": {"metric": "mae_log", "arm": "hint", "baseline": "plain", "higher": False, "seeds": 8, "predicted": None},
                                "run": {"id": "ex_wait1", "status": "proposed", "title": "Full pose-convention search"}})
        scene(pg, draft); x.stub(pg, "POST", "/idea-drafts/dr_1/lock", {"id": "dr_1"}); r0 = row(pg, "lock-run")
        assert count(pg, '#c-next .nrow[data-need="approve"]') == 0          # its one approval is locking its idea
        assert more(pg, r0, "See the test").count() == 1; pg.keyboard.press("Escape")
        with x.req(pg, "POST", "/idea-drafts/dr_1/lock"): r0.locator(".nacts > .btn", has_text="Lock the idea and run").click()

    @on("CT9 a task that can't start, with no card: why, Drop it and the faces stay on its cell")
    def _():
        def waiting(nb):
            c = json.loads(json.dumps(cell(nb, "t6")))
            c.update(id="t9", task=9, by="my-codex", status="waiting", reach="asks", hold=None, thread=[], doing=None, progress=None)
            c["narration"].update(state="plain", stuck=None, outcome="Waiting for my-codex.")
            nb["cells"].append(c)
        scene(pg, waiting); assert "works only when someone asks it in its app" in text(pg, "#c-t9 .fixline")
        assert count(pg, '[data-k="drop-t9"]') == 1 and count(pg, "#c-t9 .give .face") == 2 and count(pg, "#c-t9 .give .dim") == 0     # faces only, no words

    @on("NY10 a limit reached: the head raises it; a member is told who can")
    def _():
        limit = probs({"kind": "cloud_limit", "who": None, "fix": "cloud_limit", "text": "60 of 60 cloud minutes are used: runs wait."})
        scene(pg, limit); x.stub(pg, "POST", f"/labs/{L}/raise", {"cloud_limit": 120}); b = row(pg, "cloud_limit").locator(".nacts > .btn")
        assert b.inner_text() == "Raise to 120 min"
        with x.req(pg, "POST", f"/labs/{L}/raise") as r: b.click()
        assert sent(r) == {"limit": "cloud_limit", "was": 60, "to": 120}
        scene(am, limit); assert "Only kobby can raise it." in row(am, "cloud_limit").inner_text() and row(am, "cloud_limit").locator(".btn").count() == 0

    @on("NY11b a task gone quiet: its row goes to it, with faces and Drop")
    def _():
        scene(pg, probs({"kind": "quiet", "who": "claude-code-pc", "task": 6, "fix": "open_task", "text": "claude-code-pc has gone quiet on “Re-verify furniture targets”."}))
        r0 = row(pg, "quiet"); assert r0.locator(".nacts > .btn").count() == 0 and r0.locator(".give .face").count() == 2 and more(pg, r0, "Drop it").count() == 1
        pg.keyboard.press("Escape"); r0.locator(".ntext").click(); x.until(pg, "document.activeElement.id === 'c-t6'")

    @on("NY12 a helper asleep: How to start it")
    def _():
        scene(pg, probs({"kind": "asleep", "who": "my-codex", "app": "codex", "fix": "start_helper", "text": "my-codex's computer isn't listening."}))
        row(pg, "asleep").locator(".nacts > .btn", has_text="How to start it").click(); assert x.title(pg) == "Start my-codex"
        assert "cli.py --as my-codex helper install --app codex" in text(pg, "dialog[open] pre.cmd")

    @on("NY13 a key problem: Fix it in Keys")
    def _():
        scene(pg, probs({"kind": "key", "who": "muse", "fix": "keys", "text": "muse can't work: there's no Google key."}))
        with x.req(pg, "GET", "/me/keys$"): row(pg, "key").locator(".nacts > .btn", has_text="Fix it in Keys").click()

    @on("NY14 someone asks to join: Let them in; Decline behind ⋯")
    def _():
        join = probs({"kind": "join", "who": "bo", "fix": "join", "text": "bo asks to join this notebook."})
        scene(pg, join); x.stub(pg, "POST", f"/labs/{L}/members", {"ok": True})
        with x.req(pg, "POST", f"/labs/{L}/members") as r: row(pg, "join").locator(".nacts > .btn", has_text="Let them in").click()
        assert sent(r) == {"handle": "bo", "role": "member"}
        scene(pg, join); x.stub(pg, "DELETE", f"/labs/{L}/join-asks/bo", {"ok": True})
        with x.req(pg, "DELETE", f"/labs/{L}/join-asks/bo"): more(pg, row(pg, "join"), "Decline").click()

    @on("NY15 the hub's address: words, and nothing to press")
    def _():
        scene(pg, probs({"kind": "hub_address", "who": None, "fix": None, "text": "This hub doesn't know its own address, so links in email won't open."}))
        r0 = row(pg, "hub-address"); assert "doesn't know its own address" in r0.inner_text() and r0.locator("button").count() == 0

    @on("NY16 no machine: Connect, or the Modal key in Keys")
    def _():
        scene(pg, probs({"kind": "machine", "who": None, "fix": "runtime", "text": "No machine is chosen, so code can't run."}))
        row(pg, "machine").locator(".nacts > .btn", has_text="Connect").click(); assert x.title(pg) == "Where code runs"
        scene(pg, probs({"kind": "machine", "who": None, "fix": "modal_key", "text": "The cloud machine has no Modal key."}))
        assert row(pg, "machine").locator(".nacts > .btn").inner_text() == "Add it in Keys"

    @on("NY17 SG2 a step waits for your OK: the row goes to it; OK, go is on its cell")
    def _():
        def signoff(nb):
            nb["cells"].append({"kind": "signoff", "id": "so_0", "by": "claude-code-pc", "step": 0, "step_name": "Plan", "next": "Quick prior-work check", "yours": True, "what": "Sign off Plan.", "summary": "The plan is ready.", "time": now, "status": "waiting"})
        scene(pg, signoff); x.stub(pg, "POST", f"/labs/{L}/step", {"step": 1}); r0 = row(pg, "signoff")
        assert "Plan is done and waits for your OK to move on." in r0.inner_text() and r0.locator(".nacts").count() == 0
        r0.locator(".ntext").click(); x.until(pg, "document.activeElement.id === 'c-so_0'")
        with x.req(pg, "POST", f"/labs/{L}/step") as r: pg.click('[data-k="ok-so_0"]')
        assert sent(r) == {"to": 1}

    @on("NY18 N17 SH21 a limit comes first, and every decision is in the bar (no See all)")
    def _():
        def many(nb):
            nb["lab"]["problems"] += [{"kind": "budget", "who": None, "fix": "budget", "text": "$10.00 of $10.00 spent: the notebook reached its limit."},
                                      {"kind": "join", "who": "bo", "fix": "join", "text": "bo asks to join this notebook."},
                                      {"kind": "quiet", "who": "claude-code-pc", "task": 6, "fix": "open_task", "text": "claude-code-pc has gone quiet."}]
            cell(nb, "t6")["thread"] = [question]
        scene(pg, many); kinds = pg.evaluate("[...document.querySelectorAll('#c-next .nrow')].map((r) => r.dataset.need)")
        assert kinds[0] == "budget" and set(kinds) == {"budget", "question", "approve", "join", "quiet"} and len(kinds) == 5 and text(pg, '[data-k="next-count"]') == "5"      # (the task stuck at a limit is the limit's row)
        assert count(pg, '[data-k="next-more"]') == 0 and "See all" not in text(pg, "#c-next")
        assert pg.evaluate("[...document.querySelectorAll('#c-next .nrow')].every((r) => r.querySelector('button'))")

    @on("N18 nothing needs you: one grey line; what would help next is in ⌘K")
    def _():
        x.fresh(pg, L3); pg.wait_for_selector("#c-next .needs.clear")
        assert text(pg, "#c-next").strip() == "Nothing needs you" and count(pg, "#c-next button") == 0
        pg.keyboard.press("Control+k"); pg.wait_for_selector("#cmdq"); pg.keyboard.type("add an idea"); pg.wait_for_selector("#cmdlist button.on")
        assert "Add an idea" in text(pg, "#cmdlist button.on"); pg.keyboard.press("Enter"); pg.wait_for_selector("section.cell.draft")

    @on("⌘K lists this notebook's decisions by their button's words, and what's next")
    def _():
        x.fresh(pg); x.stub(pg, "POST", "/experiments/ex_wait1/approve", {"id": "ex_wait1"}); pg.keyboard.press("Control+k"); pg.wait_for_selector("#cmdq")
        have = pg.locator("#cmdlist button .ml > span:last-child").all_inner_texts()
        assert have[0].startswith("Approve: “Full pose-convention search”") and have[1].startswith("Let it download: muse is stuck")
        for nxt in ("Lock its test", "Test it", "Search prior work: Nobody has searched whether “A lens hint lowers size error” was shown before"): assert any(h.startswith(nxt[:40]) for h in have), nxt
        pg.keyboard.type("approve: ")
        with x.req(pg, "POST", "/experiments/ex_wait1/approve"): pg.keyboard.press("Enter")

    # ------------------------------------------------------------------ under the question
    @on("N1 the question, in the serif")
    def _():
        x.fresh(pg); assert text(pg, "#c-title h1") == "Does a lens hint help vision models estimate object size from one photo?"
        assert pg.evaluate("(() => { const st = getComputedStyle(document.querySelector('#c-title h1')); return st.fontFamily.includes('BM Serif') && st.fontSize === '32px'; })()")

    @on("the four checks under the question, each its own mark, and Not tested in words while none has passed")
    def _():
        x.fresh(pg); marks = pg.locator('[data-k="checks"] .cmark')
        assert [m.get_attribute("data-check") for m in marks.all()] == ["evidence", "code", "data", "second"]
        assert [m.get_attribute("aria-label") for m in marks.all()] == ["Evidence: not yet", "Code: not yet", "Data: not yet", "Second opinion: not yet"]
        assert len({m.inner_html() for m in marks.all()}) == 4 and all("<svg" in m.inner_html() for m in marks.all())
        assert text(pg, '[data-k="checks"] .cword') == "Not tested"
        def passed(nb):
            xi = nb["ideas"][0]; xi["status"] = "testing"
            xi["gates"] = {"evidence": {"state": "pass", "says": "Its sources say so."}, "code": {"state": "fail", "says": "It went the other way.", "why": "wrong_way"}, "data": {"state": "waiting", "says": "Not checked yet."}, "rival": {"state": "waiting", "says": "Nobody has checked."}}
        scene(pg, passed); assert [m.get_attribute("class").split()[-1] for m in pg.locator('[data-k="checks"] .cmark').all()] == ["pass", "fail", "wait", "wait"]
        assert count(pg, '[data-k="checks"] .cword') == 0
        assert pg.evaluate("getComputedStyle(document.querySelector('.cmark.pass')).color !== getComputedStyle(document.querySelector('.cmark.wait')).color")

    @on("VD6 the checks open idea by idea, with how a result is checked one press away")
    def _():
        x.fresh(pg); pg.click('[data-k="checks"]'); assert x.title(pg) == "Does the idea hold?"
        assert count(pg, "dialog[open] [data-idea]") == 2 and count(pg, f'dialog[open] [data-idea="{s["idea"]}"] .cmark') == 4
        pg.click('[data-k="checks-how"]'); assert x.title(pg) == "How a result is checked"

    @on("N8 N9 R4 SH9 the step under the question opens the plan; the head moves on")
    def _():
        x.fresh(pg); b = pg.locator('#c-title [data-k="plan"]'); assert b.inner_text() == "1/7" and b.get_attribute("title") == "Step 1 of 7: Plan"
        assert "See the steps" not in text(pg, ".nb") and "step 1 of 7 of the method" not in text(pg, ".nb")
        b.click(); assert x.title(pg).startswith("The plan") and count(pg, "dialog[open] ol > li") == 7; x.stub(pg, "POST", f"/labs/{L}/step", {"step": 1})
        with x.req(pg, "POST", f"/labs/{L}/step") as r: pg.locator("dialog[open] button", has_text="Move on to").click()
        assert sent(r) == {"to": 1}

    @on("N3 renaming over someone else's change: Use that, or Save mine")
    def _():
        x.fresh(pg); x.stub(pg, "PUT", f"/labs/{L}$", {"detail": {"current": {"name": "multimodal models", "question": "Does a lens hint help at all?"}}}, 409)
        x.menu(pg, "File", "Rename"); pg.get_by_label("The question").fill("Does a lens hint help vision models?"); pg.locator("#c-title button", has_text="Save").click()
        pg.wait_for_selector('[data-k="conflict-theirs"]'); assert count(pg, '[data-k="conflict-mine"]') == 1

    # ------------------------------------------------------------------ the brief
    @on("N4 N5 N7 the brief: pinned, in the head's words; Edit on it; what changed is marked")
    def _():
        x.fresh(pg); assert "Measure early: a small pilot run beats a long search." in text(pg, "#c-brief .bbody")
        assert pg.locator("#c-brief .mineline .ic").get_attribute("aria-label").startswith("Your brief: every agent reads this") and count(pg, "#c-brief .mineline .av.me") == 1
        assert pg.evaluate("getComputedStyle(document.querySelector('#c-brief .bbody')).borderLeftWidth") == "3px"
        pg.hover("#c-brief"); pg.click('[data-k="edit-brief"]'); pg.fill('[data-k="brief-text"]', "Measure early: a small pilot run beats a long search.\nCite every claim with a source you opened or a run.\nKeep every run under ten minutes.")
        with x.req(pg, "PUT", f"/labs/{L}$") as r: pg.keyboard.press("Control+Enter")
        assert "Keep every run under ten minutes." in sent(r)["brief"]
        pg.wait_for_selector('[data-k="brief-changed"]'); assert "Keep every run under ten minutes." in text(pg, '[data-k="brief-changed"]')
        x.fresh(am); assert count(am, '[data-k="edit-brief"]') == 0 and am.locator("#c-brief .mineline .ic").get_attribute("aria-label").startswith("kobby's brief")

    @on("N4 a long brief folds")
    def _():
        scene(pg, lambda nb: nb["lab"].__setitem__("brief", "\n".join(f"- Rule {i}: keep it small." for i in range(1, 9))))
        b = pg.locator("#c-brief button", has_text=re.compile(r"Show all of it \(8 lines\)")); b.click(); pg.locator("#c-brief button", has_text="Show less").wait_for()

    @on("N6 no brief yet: the head is asked to write it; a member sees none")
    def _():
        scene(pg, lambda nb: nb["lab"].__setitem__("brief", "")); pg.click('[data-k="write-brief"]'); pg.wait_for_selector('[data-k="brief-text"]')
        scene(am, lambda nb: nb["lab"].__setitem__("brief", "")); assert count(am, "#c-brief") == 0

    # ------------------------------------------------------------------ keys, jumps, reads
    @on("BG24 a jump lands under the top bar")
    def _():
        x.fresh(pg); pg.click('.toc a[href="#c-t4"]'); pg.wait_for_timeout(1200)
        assert pg.evaluate("document.getElementById('c-t4').getBoundingClientRect().top >= document.querySelector('header.top').getBoundingClientRect().bottom")

    @on("one notebook read a tap, and what needs you read once, when the hub says something changed")
    def _():
        r = urllib.request.Request(f"{x.U}/labs/{L}/notebook", headers={"Authorization": "Bearer " + s["t"]["kobby"]})
        state = urllib.request.urlopen(r).headers.get("X-Relay-State"); assert state and len(state) == 16
        x.fresh(pg); pg.wait_for_timeout(1500); seen = []
        pg.on("request", lambda q: seen.append(q.url.replace(x.U, "")) if q.method == "GET" and ("/notebook" in q.url or "/me/needs" in q.url) else None)
        x.focus_cell(pg, s["note"]); x.cmdk(pg, "Hide the selected cell"); pg.wait_for_selector(f"#c-{s['note']}", state="detached"); pg.wait_for_timeout(2500)
        reads = [u for u in seen if "/notebook" in u]; needs = [u for u in seen if "/me/needs" in u]
        x.api("DELETE", f"/labs/{L}/hidden/{s['note']}")
        # the seeded notebook has an agent working, so the timed read (every 2 s) still runs: at most that beside the tap's own
        assert 1 <= len(reads) <= 3 and len(needs) <= 1, (reads, needs)


if __name__ == "__main__":
    sys.exit(run(set(sys.argv[1:]) or None))
