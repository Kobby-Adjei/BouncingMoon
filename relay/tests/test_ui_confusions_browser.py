"""Confusing points found on a live notebook (lab_be964b588a, Dec 20), in Chrome against a hub served here:
1. the plan's button says what it does (Sign off), and the cell that asked for the sign-off says it was given;
2. the lead's line above the Ask box never calls the step it's still on done, and starts with a capital;
3. a plan's steps are a numbered list, not empty boxes that look like the person's to-do list;
6. the Ask box shows the person's own face where they type, and who it goes to after the words;
7. two ideas with the same prior-work answers are one cell, marked ×2;
8. "Nothing needs you" isn't said twice: Where you are says it;
9. one way to new work: no Newest button; the new-below chip sits in the Ask box, over no cell;
10. a comment on a cell names the cell once, and its box is as wide as the panel;
5. a page older than the hub's app loads the new one by itself."""
import socket
import tempfile
import threading
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient

from relay.hub import create_app

H = lambda t: {"Authorization": f"Bearer {t}"}
PLAN = ("Testing: whether Qwen's code-heavy layers make untrained Pythia-160m predict fresh Python better.\n"
        "Pass if: in all 5 samples, Pythia with Qwen's layers beats plain Pythia.\n"
        "Steps:\n- Run both models on the same Python and English.\n- Fit a straight-line translation each way.\n"
        "Open questions:\n- None.\n\nYou approved the plan. Both pass tests are locked, so it's ready for your sign-off.")
STEPS = ["Bring in both models: Pythia-160m and Qwen2.5-Coder-0.5B.", "Bring in a small public Python sample and a small English sample.",
         "Score how well each model predicts each text.", "Record the numbers as each model's 'before' score."]
IDEAS = ["Inserting Qwen2.5-Coder-0.5B's code-heavy layers into untrained Pythia-160m lowers loss more than random Qwen layers.",
         "Inserting Qwen2.5-Coder-0.5B's code-heavy layers into untrained Pythia-160m lowers loss versus the unedited model."]


def seed(signed=True):
    """A notebook like the live one: a plan signed off, a proposal's steps, two ideas with the same prior work, the lead's
    update, and enough finished work to scroll. -> app, client, key, lab id, the plan task, the sign-off cell id."""
    from relay.tests.test_prior_work import QUOTE, paper_at
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token="adm", hosted_workers=False, file_threads=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H("adm"), json={"handle": "kobby"}).json()["token"]
    c.post("/agents", headers=H(kob), json={"handle": "claudebob"})
    c.post("/agents", headers=H(kob), json={"handle": "my-codex"})
    # the live notebook's steps (no step runs code here, so no computer is asked for: nothing needs the person)
    m = c.post("/methods", headers=H(kob), json={"name": "Standard review", "steps": [
        {"name": "Plan", "about": "Agree what to find out and how.", "signoff": True}, {"name": "Search alone", "about": "Each searches alone."},
        {"name": "Share", "about": "Everyone reports what they found."}, {"name": "Debate", "about": "The skeptic checks each finding."}]}).json()["id"]
    lab = c.post("/labs", headers=H(kob), json={"name": "Surgical skill transfer", "method": m,
                                               "question": "Can we make Pythia-160m better at code by editing its weights alone?",
                                               "members": [{"handle": "claudebob", "role": "lead"}, {"handle": "my-codex", "role": "skeptic"}]}).json()["id"]
    c.post(f"/labs/{lab}/begin", headers=H(kob))
    ts = app.state.tasks
    give = lambda who, what: c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": who, "what": what}).json()["task"]["id"]
    plan = give("claudebob", "@claudebob not signing off yet. a same-shape pythia coder only proves the copy works. make the main test the coder.")
    ts.start("claudebob", plan)
    ts.finish("claudebob", plan, PLAN, [])
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET advance=1 WHERE id=?", (plan,))
        db.execute("INSERT INTO lab_step_notes(lab,step,summary,by,updated) VALUES (?,?,?,?,?)", (lab, 0, PLAN, "claudebob", time.time()))
        ts.ask_signoff(db, "claudebob", app.state.labs.row(db, lab), PLAN)
    so = next(x["id"] for x in c.get(f"/labs/{lab}/notebook", headers=H(kob)).json()["cells"] if x["kind"] == "signoff")
    if not signed:
        return app, c, kob, lab, plan, so
    assert c.post(f"/labs/{lab}/step", headers=H(kob), json={"to": 1, "seen": []}).status_code == 200
    for i in range(6):                                            # finished work to scroll past
        n = give("my-codex", f"Check source {i + 1} the lead relies on.")
        ts.start("my-codex", n)
        ts.finish("my-codex", n, f"I opened source {i + 1}. It says what the share claims, and it hasn't been retracted.", [])
    b = give("claudebob", "well have we tested both models and recorded their before surgical performance?")
    ts.start("claudebob", b)
    app.state.show.show("claudebob", b, [{"type": "checklist", "title": "Proposed 'before' measurement", "items": STEPS}])
    ts.finish("claudebob", b, "Not yet. Here is the small measurement I'd run first.", [])
    paper_at(app)
    for t in IDEAS:
        h = c.post(f"/labs/{lab}/hypotheses", headers=H(kob), json={"text": t}).json()
        app.state.hypotheses.prior_work("my-codex", h["id"], "close", "arXiv:2401.00001v2", QUOTE, ["layer stitching between model families"])
    w = give("claudebob", "Wrap up this step.")
    ts.start("claudebob", w)
    step = c.get(f"/labs/{lab}", headers=H(kob)).json()["current"]["name"]
    app.state.narration.narrate("claudebob", w, None, where=f"{step.lower()} done. The plan is sound, but fresh test code is short: only 1 of 5 projects is clearly new.")
    ts.finish("claudebob", w, "The plan stands. Fresh test code is short.", [])
    return app, c, kob, lab, plan, so


def serve(app):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    return server, port


def chrome(p):
    try:
        return p.chromium.launch(channel="chrome")
    except Exception as e:
        if "is not found" not in str(e):
            raise
        pytest.skip(f"no Chrome: {e}")


def open_nb(b, port, kob, lab, width=1280, height=800):
    ctx = b.new_context(viewport={"width": width, "height": height}, service_workers="block")
    pg = ctx.new_page()
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
    pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
    pg.reload(wait_until="load")
    pg.wait_for_selector("#c-where")
    return ctx, pg, errors


def test_the_sign_off_is_one_act_with_one_word():
    app, c, kob, lab, plan, so = seed(signed=False)
    server, port = serve(app)
    try:
        with sync_api.sync_playwright() as p:
            b = chrome(p)
            ctx, pg, errors = open_nb(b, port, kob, lab)
            pg.wait_for_selector(f"#c-{so}")
            assert pg.inner_text(f"[data-k='ok-{so}']").strip() == "Sign off"            # the button names the act
            assert "sign-off" in pg.inner_text(f"#c-{so} .box")
            assert pg.locator(f"#c-{so} ol.plist.ticks > li").count() == 2                  # the plan's steps: numbered, no empty boxes
            assert pg.locator(f"[data-k='signed-t{plan}']").count() == 0                  # before: only what's still needed
            pg.click(f"[data-k='ok-{so}']")
            pg.wait_for_selector(f"[data-k='signed-t{plan}']")
            assert pg.inner_text(f"[data-k='signed-t{plan}']").strip() == "You signed off Plan"
            assert not errors, errors
            b.close()
    finally:
        server.should_exit = True


def test_the_notebook_says_each_thing_once_and_plainly():
    app, c, kob, lab, plan, so = seed()
    server, port = serve(app)
    try:
        with sync_api.sync_playwright() as p:
            b = chrome(p)
            ctx, pg, errors = open_nb(b, port, kob, lab)
            nb = c.get(f"/labs/{lab}/notebook", headers=H(kob)).json()
            # 1. the cell that asked says the sign-off was given
            pg.wait_for_selector(f"[data-k='signed-t{plan}']")
            # 8. nothing needs you: said once, in Where you are
            assert "Nothing" in pg.inner_text("[data-where='you']") and pg.locator("#c-next").count() == 0
            # 2. the lead's line: no "<step> done." for the step still on, and a capital first
            line = pg.inner_text(".asklive [data-line='goal'] .lvt")
            assert line.startswith("The plan is sound"), line
            # 3. a plan's steps: numbered, no empty boxes
            t = next(x for x in nb["cells"] if x["kind"] == "task" and x["shows"])
            box = f"#c-{t['id']} .sb-checklist"
            assert pg.locator(f"{box} ol > li").count() == len(STEPS) and pg.locator(f"{box} .sb-box").count() == 0
            # 7. the same prior work for two ideas: one cell, ×2
            nv = [x for x in nb["cells"] if x["kind"] == "novelty"]
            assert len(nv) == 1 and pg.locator("section.cell[id^='c-n_']").count() == 1
            assert "×2" in pg.inner_text(f"#c-{nv[0]['id']} .box") and pg.locator(f"[data-k='nv-also-{nv[0]['id']}']").count() == 1
            # 6. the Ask box: your face where you type, who it goes to after the words
            row = ".askrow"
            assert pg.locator(f"{row} > :first-child .av.me").count() == 1
            order = pg.evaluate("""() => { const r = document.querySelector('.askrow'); const kids = [...r.children];
                return [kids.findIndex((k) => k.querySelector('.askwho')), kids.findIndex((k) => k.matches('textarea'))]; }""")
            assert order[0] > order[1] >= 0, order
            # 9. no Newest button when only the newest cell is off screen
            pg.evaluate("scrollTo(0, 0)"); pg.wait_for_timeout(300)
            assert "Newest" not in (pg.inner_text("[data-k='jump-now']") if pg.locator("[data-k='jump-now']:visible").count() else "")
            # new work while you read above: the chip, in the Ask box, over no cell
            for i in range(3):
                n = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "my-codex", "what": f"Late check {i}."}).json()["task"]["id"]
                app.state.tasks.start("my-codex", n)
                app.state.tasks.finish("my-codex", n, f"Late result {i}.", [])
            pg.wait_for_selector("[data-k='jump-now'].newbelow:visible")
            assert pg.evaluate("document.querySelector('[data-k=\"jump-now\"]').closest('#c-ask') !== null")
            assert "new below" in pg.inner_text("[data-k='jump-now']")
            # 10. a comment on a cell: the cell named once, the box as wide as the panel
            pg.evaluate("scrollTo(0, 0)")
            pg.locator(f"#c-t{plan}").hover()
            pg.click(f"[data-k='ct-comment-t{plan}']")
            pg.wait_for_selector("[data-k='cm-new-text']")
            assert pg.locator(".cmpanel .cmon").count() == 1 and pg.locator("[data-k='cm-draft'] .cmwhere").count() == 0
            wide = pg.evaluate("""() => [document.querySelector('[data-k="cm-new-text"]').getBoundingClientRect().width,
                document.querySelector('.cmpanel').getBoundingClientRect().width]""")
            assert wide[0] >= wide[1] - 4, wide
            assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert not errors, errors
            b.close()
    finally:
        server.should_exit = True


def test_a_page_older_than_the_hubs_app_loads_the_new_one():
    app, c, kob, lab, plan, so = seed(signed=False)
    server, port = serve(app)
    try:
        with sync_api.sync_playwright() as p:
            b = chrome(p)
            ctx = b.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
            pg = ctx.new_page()
            pg.set_default_timeout(20000)
            pg.goto(f"http://127.0.0.1:{port}/app")
            pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
            loads = []
            pg.on("load", lambda: loads.append(time.time()))

            def newer(route):                 # the hub was deployed since this page loaded: its answers say a newer app
                r = route.fetch()
                route.fulfill(response=r, headers={**r.headers, "x-relay-shell": "0123456789abcdef"})
            pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
            pg.reload(wait_until="load")
            pg.wait_for_selector("#c-where")
            n = len(loads)
            pg.route("**/labs/**", newer)
            c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "my-codex", "what": "Something new, so the page reads again."})
            for _ in range(100):
                if len(loads) > n:
                    break
                pg.wait_for_timeout(100)
            assert len(loads) > n, "the page loaded the new app by itself"
            pg.wait_for_selector("#c-where")
            k = len(loads)
            c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "my-codex", "what": "And again."}); pg.wait_for_timeout(2000)
            assert len(loads) == k                    # once per version: never a loop
            b.close()
    finally:
        server.should_exit = True



def test_a_newer_app_waits_while_words_typed_and_not_sent_are_on_the_page():
    """A comment typed and not sent lives only in the page: the newer app's load waits for it, even with the focus
    elsewhere. Before, a press anywhere else and the next read loaded the page, and the words went with it."""
    app, c, kob, lab, plan, so = seed(signed=False)
    server, port = serve(app)
    try:
        with sync_api.sync_playwright() as p:
            b = chrome(p)
            ctx, pg, errors = open_nb(b, port, kob, lab)
            loads = []
            pg.on("load", lambda: loads.append(time.time()))
            pg.locator(f"#c-t{plan}").hover()
            pg.click(f"[data-k='ct-comment-t{plan}']")
            pg.wait_for_selector("[data-k='cm-new-text']")
            pg.fill("[data-k='cm-new-text']", "Is this the same setup as the paper's?")
            pg.evaluate("document.activeElement.blur()")                     # the focus left the box: nothing else holds the load

            def newer(route):
                r = route.fetch()
                route.fulfill(response=r, headers={**r.headers, "x-relay-shell": "0123456789abcdef"})
            pg.route("**/labs/**", newer)
            c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "my-codex", "what": "Something new, so the page reads again."})
            pg.wait_for_timeout(4000)
            assert not loads, "the page waited for the words typed in it"
            assert pg.input_value("[data-k='cm-new-text']") == "Is this the same setup as the paper's?"
            assert not errors, errors
            b.close()
    finally:
        server.should_exit = True


def _newer_app(pg, c, kob, lab):
    """The hub was deployed since this page loaded: its next answers say a newer app, and something new makes it read."""
    def newer(route):
        r = route.fetch()
        route.fulfill(response=r, headers={**r.headers, "x-relay-shell": "0123456789abcdef"})
    pg.route("**/labs/**", newer)
    c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "my-codex", "what": "Something new, so the page reads again."})


def _tab_hidden(pg):
    pg.evaluate("Object.defineProperty(document, 'hidden', { configurable: true, get: () => true }); document.dispatchEvent(new Event('visibilitychange'))")


def test_a_newer_app_waits_for_a_name_typed_in_a_one_line_box_even_with_the_tab_hidden():
    """A new name typed for the notebook (a one-line box) and not saved: the newer app's load waits for it, with the focus
    elsewhere and when the tab is hidden. Before, only multi-line boxes counted, and a hidden tab loaded at once."""
    app, c, kob, lab, plan, so = seed(signed=False)
    server, port = serve(app)
    try:
        with sync_api.sync_playwright() as p:
            b = chrome(p)
            ctx, pg, errors = open_nb(b, port, kob, lab)
            loads = []
            pg.on("load", lambda: loads.append(time.time()))
            pg.keyboard.press("Control+k")                        # the command palette: Rename
            pg.fill("#cmdq", "Rename")
            pg.keyboard.press("Enter")
            box = "input[aria-label=\"The notebook's name\"]"
            pg.wait_for_selector(box)
            pg.fill(box, "Code skill by surgery")
            pg.evaluate("document.activeElement.blur()")
            _newer_app(pg, c, kob, lab)
            pg.wait_for_timeout(4000)
            assert not loads, "the page waited for the name typed in it"
            _tab_hidden(pg)
            pg.wait_for_timeout(1000)
            assert not loads, "a hidden tab waits for it too"
            assert pg.input_value(box) == "Code skill by surgery"
            assert not errors, errors
            b.close()
    finally:
        server.should_exit = True


def test_a_reply_typed_on_a_thread_resolved_since_still_holds_the_load():
    """A reply typed and not sent, then the thread is resolved by someone else: its box goes, its words wait in memory, and
    they come back when the thread is reopened. A newer app's load waits for them. Before, a resolved thread's words
    didn't count, and the load threw them away."""
    app, c, kob, lab, plan, so = seed(signed=False)
    tid = c.post(f"/labs/{lab}/comments", headers=H(kob), json={"cell": f"t{plan}", "text": "Is the coder the main test now?"}).json()["thread"]
    server, port = serve(app)
    try:
        with sync_api.sync_playwright() as p:
            b = chrome(p)
            ctx, pg, errors = open_nb(b, port, kob, lab)
            loads = []
            pg.on("load", lambda: loads.append(time.time()))
            pg.locator(f"#c-t{plan}").hover()
            pg.click(f"[data-k='ct-comment-t{plan}']")
            box = f"[data-k='cm-reply-{tid}']"
            pg.wait_for_selector(box)
            pg.fill(box, "Yes, and the same-shape copy stays as a control.")
            pg.evaluate("document.activeElement.blur()")
            assert c.post(f"/comment-threads/{tid}/resolve", headers=H(kob)).status_code == 200   # as if by another member
            pg.wait_for_selector(box, state="detached")                                           # the page reads it: its box goes
            _newer_app(pg, c, kob, lab)
            pg.wait_for_timeout(4000)
            assert not loads, "the page waited for the reply typed in it"
            pg.unroute("**/labs/**")
            assert c.post(f"/comment-threads/{tid}/reopen", headers=H(kob)).status_code == 200
            pg.wait_for_selector(box)
            assert pg.input_value(box) == "Yes, and the same-shape copy stays as a control."
            assert not errors, errors
            b.close()
    finally:
        server.should_exit = True
