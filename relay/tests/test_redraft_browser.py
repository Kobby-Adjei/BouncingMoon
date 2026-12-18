"""A redraft says what changed, and a message with numbered points becomes one item per point, in Chrome.

After "Ask claudebob to change it", the draft shows claudebob redoing the test from the note until the redraft lands, then
one line says what it changed (each part it moved gets a dotted blue line) or that it kept the test as it was, in its own
words. A message with numbered points asks "4 points. Make each its own?" before anything is made; Split into 4 makes one
item per point, each with the whole message as what the person asked.
"""
import os
import socket
import tempfile
import threading
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "rd-admin"
H = lambda t: {"Authorization": f"Bearer {t}"}
SHOTS = os.environ.get("REDRAFT_SHOTS")          # a folder: the screens are saved there to compare with the mock
ASKED = "A fine-tune moved from Qwen2-7B to Qwen2.5-7B with the word-list lineup recalls more made-up facts than one added as-is."
LINES = ("claim: " + ASKED + "\nmetric: facts_recalled\nnew: word-list-lineup\ncurrent: {current}\nbetter: higher\nruns: {runs}\nexpect: none\n"
         "new words: word-list lineup\ncurrent words: {words}\nmetric words: facts recalled\n"
         "metric means: percent of the 100 made-up facts Qwen2.5-7B answers right after the move")
FIRST = LINES.format(current="layer-removed", runs=3, words="layer removed")
AS_IS = LINES.format(current="added-as-is", runs=5, words="added as-is")
PUSHBACKS = ("Four pushbacks on our results. Answer each with a locked test or a plain reason before we call anything a finding.\n"
             "1. Score against \"layer removed\", not \"scrambled\": rotating both sides should win back more than removing the layer.\n"
             "2. Add a fake-donor control: a real donor layer should beat a fake one rotated the same way.\n"
             "3. The Qwen run counts one pair as five. Tag its rows group=qwen and say if Qwen2.5 started from Qwen2.\n"
             "4. \"Reordering fails\" may only hold because Pythia-70m is narrow: reordering alone may work on a wider model.")


def make_hub(data_dir=None):
    """(app, test client, tokens, the lab, the changed draft, the kept draft, the draft being redone)."""
    app = create_app(data_dir=data_dir or tempfile.mkdtemp(), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    tok = {"kobby": kob, "claudebob": c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"]}
    lab = c.post("/labs", headers=H(kob), json={"name": "Moving a fine-tune", "question": "Can a fine-tune be carried from one model to its successor?",
                                                "members": [{"handle": "claudebob", "role": "lead"}]}).json()
    with app.state.store.tx() as db:                                     # its helper listens: it drafts the tests itself
        db.execute("UPDATE agents SET listener_seen=? WHERE handle='claudebob'", (app.state.tasks.hub.now(),))

    def answer(task, result):
        c.post(f"/tasks/{task}/start", headers=H(tok["claudebob"]))
        r = c.post(f"/tasks/{task}/finish", headers=H(tok["claudebob"]), json={"result": result})
        assert r.status_code == 200, r.text

    def draft():
        d = c.post(f"/labs/{lab['id']}/idea-drafts", headers=H(kob), json={"text": ASKED}).json()
        assert d["drafter"] == "claudebob", d
        answer(d["task"], FIRST)
        return d["id"]

    def change(did, note):
        y = c.post(f"/idea-drafts/{did}/change", headers=H(kob), json={"note": note, "to_lead": True}).json()
        assert y["redoing"], y
        return y["task"]

    changed = draft()
    answer(change(changed, "Compare against adding the change as-is, and use 5 fact sets as the runs."), AS_IS + "\nwhy: Compared against added as-is now, one run per fact set.")
    kept = draft()
    answer(change(kept, "Compare against adding it as-is, 5 runs."), AS_IS)
    answer(change(kept, "New direction for impact: show that a fine-tune can be carried from Qwen2-7B to Qwen2.5-7B, and lined up first."),
           AS_IS + "\nwhy: Your note asks for the same test I drafted at 6:50: added as-is is already the comparison.")
    redoing = draft()
    change(redoing, "Use 10 runs instead.")
    return app, c, tok, lab, changed, kept, redoing


@pytest.fixture(scope="module")
def served():
    app, c, tok, lab, changed, kept, redoing = make_hub()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started, "the hub didn't start"
    try:
        with sync_api.sync_playwright() as p:
            try:
                b = p.chromium.launch(channel="chrome")
            except Exception as e:
                if "is not found" not in str(e):
                    raise
                pytest.skip(f"no Chrome: {e}")
            yield b, port, c, tok, lab, changed, kept, redoing
            b.close()
    finally:
        server.should_exit = True
        thread.join(10)


def until(pg, js, tries=100):
    for _ in range(tries):
        if pg.evaluate(js):
            return
        pg.wait_for_timeout(100)
    raise AssertionError(f"never held: {js}")


def opened(b, port, kob, lab):
    pg = b.new_page(viewport={"width": 1440, "height": 900})
    pg.set_default_timeout(60000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
    pg.goto(f"http://127.0.0.1:{port}/app#n/{lab['id']}")
    pg.reload(wait_until="load")
    pg.wait_for_selector(".cell")
    return pg, errors


def shot(pg, sel, name):
    if SHOTS:
        pg.evaluate("s => document.querySelector(s).scrollIntoView({ block: 'start' })", sel)
        pg.wait_for_timeout(200)
        pg.locator(sel).screenshot(path=os.path.join(SHOTS, f"built-redraft-{name}.png"))


def test_a_redraft_says_what_it_changed_or_that_it_kept_it(served):
    b, port, c, tok, lab, changed, kept, redoing = served
    pg, errors = opened(b, port, tok["kobby"], lab)
    # changed: one line, who, when, from your note, and each part as it is now with what it was struck through
    rev = f'[data-k="rev-{changed}"]'
    pg.wait_for_selector(rev)
    said = pg.text_content(f"{rev} .t")
    assert said.startswith("claudebob changed 2 things") and "from your note" in said, said
    assert "Compared against added as-is layer removed" in said and "5 runs 3 runs" in said, said
    assert pg.text_content(f"{rev} li s") == "layer removed"
    # the parts it moved carry the dotted blue line; the others don't
    chg = pg.evaluate(f"[...document.querySelectorAll('#c-{changed} .tsent .chg')].map((e) => e.dataset.k)")
    assert sorted(chg) == sorted([f"df-baseline-{changed}", f"df-seeds-{changed}"]), chg
    style = pg.evaluate(f"(() => {{ const s = getComputedStyle(document.querySelector('[data-k=\"df-seeds-{changed}\"]')); return [s.textDecorationLine, s.textDecorationStyle]; }})()")
    assert style == ["underline", "dotted"], style
    # the idea is one plain claim, and what the person asked stays under the buttons
    assert pg.text_content(f'[data-k="asked-{changed}"]').startswith("You asked, ")
    assert "Compare against adding the change as-is" in pg.text_content(f'[data-k="asked-{changed}"]')
    shot(pg, f"#c-{changed}", "changed")
    # kept: it says so, with the lead's own reason
    k = f'[data-k="rev-{kept}"]'
    said = pg.text_content(f"{k} .t")
    assert said.startswith("claudebob kept it as it was") and "“Your note asks for the same test I drafted at 6:50" in said, said
    assert pg.locator(f"#c-{kept} .tsent .chg").count() == 0
    shot(pg, f"#c-{kept}", "kept")
    # being redone: the live line stays until the redraft lands, and there's nothing to lock meanwhile
    live = f'[data-k="revising-{redoing}"]'
    assert "claudebob is redoing the test from your note · you can keep working" in pg.text_content(live)
    assert pg.locator(f'[data-k="lockit-{redoing}"]').count() == 0
    shot(pg, f"#c-{redoing}", "redoing")
    assert pg.evaluate("[...document.querySelectorAll('.rev, .rev *, .asked')].every((e) => !e.textContent.trim() || parseFloat(getComputedStyle(e).fontSize) >= 13.5)")
    # the redraft lands: the line goes, and the change shows
    task = c.get(f"/idea-drafts/{redoing}", headers=H(tok["kobby"])).json()["task"]
    c.post(f"/tasks/{task}/start", headers=H(tok["claudebob"]))
    assert c.post(f"/tasks/{task}/finish", headers=H(tok["claudebob"]), json={"result": FIRST.replace("runs: 3", "runs: 10") + "\nwhy: Ten runs, as asked."}).status_code == 200
    until(pg, f"!!document.querySelector('[data-k=\"rev-{redoing}\"]')")
    assert pg.text_content(f'[data-k="rev-{redoing}"] .t').startswith("claudebob changed 1 thing")
    assert pg.locator(f'[data-k="revising-{redoing}"]').count() == 0
    assert not errors, errors


def test_a_message_with_numbered_points_asks_first_then_makes_one_item_each(served):
    b, port, c, tok, lab, changed, kept, redoing = served
    pg, errors = opened(b, port, tok["kobby"], lab)
    before = len([x for x in c.get(f"/labs/{lab['id']}/notebook", headers=H(tok["kobby"])).json()["cells"] if x["kind"] == "draft"])
    pg.fill('[data-k="ask-text"]', "@claudebob " + PUSHBACKS)
    pg.press('[data-k="ask-text"]', "Enter")
    pg.wait_for_selector('[data-k="split-ask"]')
    assert pg.text_content('[data-k="split-ask"]').startswith("4 points. Make each its own?")
    assert pg.text_content('[data-k="split-yes"]') == "Split into 4" and pg.text_content('[data-k="split-one"]') == "Keep as one"
    # nothing was made yet
    assert len([x for x in c.get(f"/labs/{lab['id']}/notebook", headers=H(tok["kobby"])).json()["cells"] if x["kind"] == "draft"]) == before
    shot(pg, "#c-ask", "split-ask")
    pg.click('[data-k="split-yes"]')
    until(pg, "!document.querySelector('[data-k=\"split-ask\"]') || document.querySelector('[data-k=\"split-ask\"]').offsetParent === null")
    cells = c.get(f"/labs/{lab['id']}/notebook", headers=H(tok["kobby"])).json()["cells"]
    points = [x for x in cells if x["kind"] == "draft" and x["notes"] and x["notes"][0]["text"].startswith("Four pushbacks")]
    assert len(points) == 4 and not [x for x in points if x["text"].startswith("Four pushbacks")]
    # claudebob reads point 3 as work and point 1 as a claim; 2 and 4 are still being drafted
    for i, result in ((2, "kind: task\ndo: Count the Qwen run as one pair, and say if Qwen2.5 started from Qwen2."),
                      (0, "claim: Rotating both sides wins back more than removing the layer.\nmetric: damage_repaired\nnew: rotate-both\n"
                          "current: layer-removed\nbetter: higher\nruns: 5\nexpect: 31")):
        n = points[i]["drafting_task"]
        c.post(f"/tasks/{n}/start", headers=H(tok["claudebob"]))
        assert c.post(f"/tasks/{n}/finish", headers=H(tok["claudebob"]), json={"result": result}).status_code == 200
    one, two = points[0]["id"], points[1]["id"]
    until(pg, f"!!document.querySelector('[data-k=\"lockit-{one}\"]')")
    assert "Rotating both sides wins back more than removing the layer." in pg.text_content(f"#c-{one}")
    assert "Score against" not in pg.text_content(f"#c-{one}").split("You asked")[0]       # the claim, not the point's words
    assert "claudebob is drafting its test" in pg.text_content(f'[data-k="drafting-{two}"]')
    assert pg.locator(f"#c-{points[2]['id']}").count() == 0
    until(pg, "[...document.querySelectorAll('.cell')].some((e) => e.textContent.includes('Count the Qwen run as one pair'))")
    assert "You asked" in pg.text_content(f'[data-k="asked-{two}"]') and "Four pushbacks" in pg.text_content(f'[data-k="asked-{two}"]')
    if SHOTS:
        first = pg.locator(f"#c-{one}")
        first.scroll_into_view_if_needed()
        box = first.bounding_box()
        pg.screenshot(path=os.path.join(SHOTS, "built-redraft-split-rows.png"), full_page=False,
                      clip={"x": 0, "y": max(0, box["y"] - 10), "width": 1440, "height": min(900 - max(0, box["y"] - 10), 1400)})
    # the whole message, under ⋯, in a sheet that holds the page still
    pg.hover(f"#c-{two}")
    pg.click(f'[data-k="ct-more-{two}"]')
    pg.click('[role="menuitem"] >> text=What you asked')
    pg.wait_for_selector("dialog.sheet .askedfull")
    assert pg.text_content("dialog.sheet .askedfull") == PUSHBACKS
    assert pg.evaluate("getComputedStyle(document.documentElement).overflow") == "hidden"
    pg.keyboard.press("Escape")
    until(pg, "!document.querySelector('dialog.sheet')")
    # Keep as one: one task for the lead, never one idea that is the whole message
    pg.fill('[data-k="ask-text"]', "@claudebob " + PUSHBACKS.replace("Four pushbacks", "Again, four pushbacks"))
    pg.press('[data-k="ask-text"]', "Enter")
    pg.wait_for_selector('[data-k="split-one"]')
    pg.click('[data-k="split-one"]')
    until(pg, "document.querySelector('[data-k=\"ask-text\"]').value === ''")
    cells = c.get(f"/labs/{lab['id']}/notebook", headers=H(tok["kobby"])).json()["cells"]
    assert len([x for x in cells if x["kind"] == "task" and (x.get("what") or "").startswith("Again, four pushbacks")]) == 1
    assert not [x for x in cells if x["kind"] == "draft" and "Again, four pushbacks" in x["text"]]
    assert not errors, errors


def test_a_locked_test_with_no_run_asks_once_and_the_tap_gives_the_lead_its_run(served):
    b, port, c, tok, lab, changed, kept, redoing = served
    pg, errors = opened(b, port, tok["kobby"], lab)
    pg.wait_for_selector(f'[data-k="lockit-{kept}"]')
    pg.click(f'[data-k="lockit-{kept}"]')
    hid = None
    for _ in range(100):
        ideas = c.get(f"/labs/{lab['id']}/notebook", headers=H(tok["kobby"])).json()["ideas"]
        if ideas:
            hid = ideas[-1]["id"]
            break
        time.sleep(0.1)
    assert hid, "nothing was locked"
    line = f'[data-k="runready-{hid}"]'
    pg.wait_for_selector(line)
    assert pg.text_content(line).strip().endswith("Ready to run · Ask claudebob to run it"), pg.text_content(line)
    shot(pg, f"#c-{hid}", "ready-to-run")
    pg.click(f'[data-k="runask-{hid}"]')
    until(pg, f"!document.querySelector('[data-k=\"runready-{hid}\"]')")
    tasks = [x for x in c.get(f"/labs/{lab['id']}/notebook", headers=H(tok["kobby"])).json()["cells"]
             if x["kind"] == "task" and (x.get("what") or "").startswith("Run the locked test for")]
    assert len(tasks) == 1 and tasks[0]["by"] == "claudebob"
    assert not errors, errors
