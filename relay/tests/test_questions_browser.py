"""Your questions, in Chrome, against a hub served here: the top bar says a new answer came, the sheet opens wide from the
right with the notebook held still beneath it (no page scroll, no sideways scroll), and Go to cell closes it and lands on
the cell."""
import socket
import tempfile
import threading
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "q-admin"
H = lambda t: {"Authorization": f"Bearer {t}"}
LONG = ("Lining up helps only a little because we only reordered the parts. So yes, there is likely a way to get more.\n\n"
        "- Reordering can only swap whole channels. After the best reordering, matched channels agree only about 20% (0.199, where 1 is perfect).\n"
        "- The two copies seem to store the same things along tilted directions. A rotation can line those up; a reordering can't.\n"
        "- Next: test a rotation on the early, middle and last layers.")


def make_hub(data_dir=None):
    """A notebook with a few questions in every state, as kobby asked them: (app, kobby's token, the lab, the note's task)."""
    app = create_app(data_dir=data_dir or tempfile.mkdtemp(), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    bob = c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"]
    cod = c.post("/agents", headers=H(kob), json={"handle": "my-codex"}).json()["token"]
    lab = c.post("/labs", headers=H(kob), json={"name": "Shared inner structure", "question": "Do separately trained models share one structure?",
                                                "members": [{"handle": "claudebob", "role": "lead"}, {"handle": "my-codex", "role": "skeptic"}]}).json()["id"]
    give = lambda tok, to, what: c.post(f"/labs/{lab}/tasks", headers=H(tok), json={"to": to, "what": what}).json()["task"]["id"]
    work = lambda tok, n, result, **kw: (c.post(f"/tasks/{n}/start", headers=H(tok)),
                                         c.post(f"/tasks/{n}/finish", headers=H(tok), json={"result": result, **kw}))
    for i in range(14):                               # a notebook long enough to scroll
        work(bob, give(kob, "claudebob", f"Look at layer {i}: how close are the two copies there?"),
             f"Layer {i}: the copies agree on about {20 + i}% of channels.\n\n" + "More detail on the matching. " * 30)
    n = give(kob, "claudebob", "What does this mean in simple words?")
    work(bob, n, "Two copies of a model share some inner order, but not enough to swap a piece and have it work.")
    m = give(kob, "claudebob", "Does the borrowed final layer help?")
    work(bob, m, "Lining up helps a little in early layers, not at all at the end.")
    a = give(kob, "claudebob", "Plan the pass rule.")
    c.post(f"/tasks/{a}/start", headers=H(bob))
    c.post("/mcp", headers=H(bob), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "ask_person", "arguments": {
        "task": a, "question": "How close to the model's own layer counts as a pass?", "options": ["80% of the gap", "90% of the gap"]}}})
    work(bob, a, "Locked the pass rule at 80% of the gap.")
    c.get(f"/labs/{lab}/questions", headers=H(kob))  # kobby looked: what's answered from here on is new to him
    c.post(f"/tasks/{m}/reply", headers=H(kob), json={"text": "but why only a little tho lining helps meaning there is a way to move the little to more"})
    work(bob, m, LONG)
    s = give(kob, "my-codex", "Why did run 9 stop?")
    work(cod, s, "It ran out of memory on the small machine.", stuck=True)
    w = give(kob, "claudebob", "Can we try the rotation then?")
    c.post(f"/tasks/{w}/start", headers=H(bob))
    return app, kob, lab, m


@pytest.fixture(scope="module")
def served():
    app, kob, lab, m = make_hub()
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
            yield b, port, kob, lab, m
            b.close()
    finally:
        server.should_exit = True
        thread.join(10)


def until(pg, js, tries=100):
    """Wait until the expression holds (the app's CSP has no eval, so no wait_for_function)."""
    for _ in range(tries):
        if pg.evaluate(js):
            return
        pg.wait_for_timeout(100)
    raise AssertionError(f"never held: {js}")


def opened(b, port, kob, lab, width=1440):
    pg = b.new_page(viewport={"width": width, "height": 900})
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
    pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
    pg.reload(wait_until="load")
    pg.wait_for_selector('[data-k="your-questions"]')
    return pg, errors


def test_your_questions_opens_holds_the_page_still_and_goes_to_the_cell(served):
    b, port, kob, lab, m = served
    pg, errors = opened(b, port, kob, lab)
    assert pg.text_content('[data-k="your-questions"]') == "1 answer to your questions"
    pg.evaluate("window.scrollTo(0, 400)")
    y = pg.evaluate("window.scrollY")
    pg.click('[data-k="your-questions"]')
    pg.wait_for_selector("dialog.yq[open] .yq-item")
    box = pg.evaluate("(() => { const r = document.querySelector('dialog.yq').getBoundingClientRect(); return [r.left, r.width, innerWidth]; })()")
    assert 0.7 < box[1] / box[2] < 0.85 and abs(box[0] + box[1] - box[2]) < 2          # wide, from the right
    states = pg.eval_on_selector_all(".yq-item .yq-st", "els => els.map((e) => e.textContent)")
    assert {"New answer", "Working on it", "Answered", "Stuck", "Went ahead without you"} <= set(states), states
    assert pg.text_content(".yq-item.on .yq-q").startswith("“but why only a little")
    pg.mouse.move(80, 600)                                                                  # over the shade: the notebook doesn't move
    pg.mouse.wheel(0, 900)
    pg.wait_for_timeout(300)
    assert pg.evaluate("window.scrollY") == y
    assert pg.evaluate("getComputedStyle(document.documentElement).overflow") == "hidden"
    assert pg.evaluate("Math.abs(document.querySelector('header.top').getBoundingClientRect().top)") < 1   # the top bar stays above it
    assert pg.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")       # no sideways scroll
    assert pg.evaluate("[...document.querySelectorAll('dialog.yq *')].every((e) => !e.textContent.trim() || e.children.length"
                       " || parseFloat(getComputedStyle(e).fontSize) >= 13.5)")                     # nothing readable under 13.5px
    pg.click('[data-k="yq-filter"]')                                                        # the filter: only what waits
    pg.click('[role="option"] >> text=Still waiting')
    until(pg, "[...document.querySelectorAll('.yq-item .yq-st')].every((e) => !/^(Answered|New answer)$/.test(e.textContent))")
    pg.click('[data-k="yq-filter"]')
    pg.click('[role="option"] >> text=All')
    pg.click('.yq-item:has-text("but why only a little")')
    pg.click('[data-k="yq-go"]')
    pg.wait_for_selector("dialog.yq", state="detached")
    until(pg, f"(() => {{ const r = document.getElementById('c-t{m}'); if (!r) return false; const b = r.getBoundingClientRect();"
                         " return b.top < innerHeight && b.bottom > 0; })()")
    assert pg.evaluate("getComputedStyle(document.documentElement).overflow") != "hidden"   # the page scrolls again
    until(pg, "!document.querySelector('[data-k=\"your-questions\"]')")       # read now: nothing unread, so it isn't in the bar
    assert not errors, errors
    pg.close()
