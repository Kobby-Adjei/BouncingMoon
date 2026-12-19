"""Needs you, in Chrome against a hub served here, as the owner saw it on Dec 19 (lab_beddd498f4):

- a run's Approve says which locked test the run counts toward, and after the tap its row stays a moment saying so;
- Decline run from the row's ⋯ says Declined there, never the Approve button's "Approved, queued to run";
- the bar's "Needs you N" and Where you are's "Waits on you · N things" are one count;
- a test the hub drafted from a run whose task has since closed no longer asks to be locked;
- opening a notebook twice while its first read is on its way never puts the loading screen back over the Ask box.
"""
import socket
import tempfile
import threading
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "x-admin"
H = lambda t: {"Authorization": f"Bearer {t}"}
CODE = """for seed in [1,2,3]:
    for arm in ['qwen','random','own']:
        print(f'METRIC name=code_loss_10x value=1.0 seed={seed} arm={arm}')
"""


@pytest.fixture(scope="module")
def served():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token=ADMIN, file_threads=False, hosted_workers=False,
                     cloud_box=__import__("relay.sandbox", fromlist=["LocalBox"]).LocalBox)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    bob = c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"]
    lab = c.post("/labs", headers=H(kob), json={"name": "Shared inner structure", "question": "Do layers transfer?",
                                                "members": [{"handle": "claudebob", "role": "lead"}]}).json()
    assert c.post(f"/labs/{lab['id']}/begin", headers=H(kob)).status_code == 200
    c.post("/cloud/key", headers=H(kob), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{lab['id']}", headers=H(kob), json={"runtime": "cloud"})
    work = c.post(f"/labs/{lab['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Try 10x the training steps."}).json()["task"]["id"]
    old = c.post(f"/labs/{lab['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "A wikitext control."}).json()["task"]["id"]
    # yesterday: a run that tested no idea, its draft never locked, and its task closed since
    x = c.post("/experiments", headers=H(bob), json={"thread": lab["thread"], "title": "Wikitext-fit control v2", "minutes": 2, "task": old,
                                                     "code": "for s in [1,2,3]:\n    for a in ['own_tuned','real_stitched']:\n        print(f'METRIC name=damage value=1 seed={s} arm={a}')\n"}).json()
    assert x["idea_draft"]
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='done' WHERE id=?", (x["id"],))
        db.execute("UPDATE lab_tasks SET status='done' WHERE id=?", (old,))
    # today: the agent locks its test, then submits the run it is for under the person's plain ask
    hid = c.post(f"/labs/{lab['id']}/hypotheses", headers=H(bob), json={"text": "With 10x the steps, qwen layers beat own layers on code loss",
                 "metric": "code_loss_10x", "arm": "qwen", "baseline": "own", "higher": False, "seeds": 3}).json()["id"]
    run = c.post("/experiments", headers=H(bob), json={"thread": lab["thread"], "title": "Why-loop 1a: 10x training steps", "minutes": 2,
                                                       "task": work, "code": CODE}).json()
    assert run["counts_for"] == [hid]
    # another notebook: a run to decline from its row's ⋯
    other = c.post("/labs", headers=H(kob), json={"name": "Decline here", "question": "Does it hold?",
                                                  "members": [{"handle": "claudebob", "role": "lead"}]}).json()
    assert c.post(f"/labs/{other['id']}/begin", headers=H(kob)).status_code == 200
    ot = c.post(f"/labs/{other['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Try it."}).json()["task"]["id"]
    nay = c.post("/experiments", headers=H(bob), json={"thread": other["thread"], "title": "A run to decline", "minutes": 2,
                                                       "task": ot, "code": "print('hi')"}).json()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    try:
        with sync_api.sync_playwright() as p:
            try:
                b = p.chromium.launch(channel="chrome")
            except Exception as e:
                if "is not found" not in str(e):
                    raise
                pytest.skip(f"no Chrome: {e}")
            yield b, port, {"kob": kob, "lab": lab["id"], "run": run["id"], "hid": hid, "other": other["id"], "nay": nay["id"]}
            b.close()
    finally:
        server.should_exit = True
        t.join(10)


def page(b, port, s):
    # the app's service worker answers notebook reads itself, out of reach of page.route: blocked, so a read can be slowed
    pg = b.new_context(viewport={"width": 1440, "height": 900}, service_workers="block").new_page()
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", s["kob"])
    return pg, errors


def test_approve_says_its_test_and_stays_a_moment_after_the_tap(served):
    b, port, s = served
    pg, errors = page(b, port, s)
    pg.goto(f"http://127.0.0.1:{port}/app#n/{s['lab']}")
    pg.reload(wait_until="load")
    row = pg.wait_for_selector('#c-next [data-need="approve"]')
    said = row.text_content()
    assert "Counts toward H" in said and "code_loss_10x" in said, said             # which test its numbers go to, in one line
    # yesterday's drafted test, its task closed since: no longer in Needs you
    assert not pg.locator('#c-next [data-need="lock-run"]').count()
    # one count: the bar's header and Where you are say the same number
    n = int(pg.text_content('[data-k="next-count"]'))
    assert n == pg.locator("#c-next .nrow").count()
    assert pg.text_content('[data-where="you"] b') == (f"{n} thing" if n == 1 else f"{n} things")
    # the tap: the row keeps its place a few seconds, saying what it did
    pg.click('#c-next [data-k^="next-approve"]')
    pg.click('dialog[open] button:has-text("Approve run")')
    done = pg.wait_for_selector(f'#c-next [data-k="next-done-approve-r{s["run"]}"]')
    assert "Approved, queued to run" in done.text_content() and "Why-loop 1a" in done.text_content()
    assert "waits for" not in done.text_content()
    assert not pg.locator('#c-next [data-need="approve"]').count()
    pg.wait_for_selector(f'#c-next [data-k="next-done-approve-r{s["run"]}"]', state="detached", timeout=15000)   # then it goes
    assert not errors, errors
    pg.context.close()


def test_a_second_open_while_the_first_read_is_on_its_way_keeps_the_ask_box(served):
    b, port, s = served
    pg, errors = page(b, port, s)
    reads = []

    def slow(r):
        reads.append(time.time())
        time.sleep(1.5)
        r.continue_()
    pg.route(f"**/labs/{s['lab']}/notebook*", slow)
    # the page's own record of its notebook reads, when each was sent and when it came back, and the second route made by
    # the page itself 0.3 s into its first read (the route above holds this side's thread while it waits, so a route sent
    # from here would land only once the read is back)
    pg.add_init_script("""(() => { const f = window.fetch; window.__nb = [];
      window.fetch = function (u, o) { const s = String(u); if (!/\\/notebook(\\?|$)/.test(s)) return f.apply(this, arguments);
        const x = { at: performance.now(), end: null }; window.__nb.push(x);
        const hop = sessionStorage.getItem("hop");
        if (hop && window.__nb.length === 1) setTimeout(() => { location.hash = hop; }, 300);
        const p = f.apply(this, arguments); p.then(() => { x.end = performance.now(); }, () => { x.end = performance.now(); }); return p; }; })();""")
    pg.evaluate("h => sessionStorage.setItem('hop', h)", f"#n/{s['lab']}/c/x")          # a second route to the same notebook, mid-read
    pg.goto(f"http://127.0.0.1:{port}/app#n/{s['lab']}")
    pg.reload(wait_until="load")
    for _ in range(100):                                                                # (no wait_for_function: the app's CSP has no eval)
        if pg.evaluate("() => location.hash.endsWith('/c/x')"):
            break
        time.sleep(0.1)
    pg.wait_for_selector('[data-k="ask-text"]')
    nb = pg.evaluate("window.__nb")
    assert reads and nb and nb[0]["end"] and not [x for x in nb[1:] if x["at"] < nb[0]["end"]], nb       # the first read was kept, never started over
    pg.evaluate("() => sessionStorage.removeItem('hop')")
    pg.evaluate("() => { window.__ta = document.querySelector('[data-k=\"ask-text\"]'); }")
    pg.click('[data-k="ask-text"]')
    pg.keyboard.type("use five pairs")
    time.sleep(2)
    assert pg.evaluate("() => document.querySelector('[data-k=\"ask-text\"]') === window.__ta && window.__ta.value") == "use five pairs"
    assert pg.evaluate("document.activeElement && document.activeElement.id") == "ask-text"
    pg.unroute(f"**/labs/{s['lab']}/notebook*")
    assert not errors, errors
    pg.context.close()


def test_decline_from_the_menu_says_declined_not_approved(served):
    b, port, s = served
    pg, errors = page(b, port, s)
    pg.goto(f"http://127.0.0.1:{port}/app#n/{s['other']}")
    pg.reload(wait_until="load")
    pg.wait_for_selector(f'#c-next [data-uid="approve-r{s["nay"]}"]')
    pg.click(f'#c-next [data-uid="approve-r{s["nay"]}"] [data-k^="next-more-"]')      # (a locator: the bar redraws meanwhile)
    pg.click('.menu button:has-text("Decline run")')
    done = pg.wait_for_selector(f'#c-next [data-k="next-done-approve-r{s["nay"]}"]')
    said = done.text_content()
    assert "Declined" in said and "Approved" not in said, said
    assert not errors, errors
    pg.context.close()
