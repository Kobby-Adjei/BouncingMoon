"""Reading the notebook while the work goes on, in Chrome, against a hub served here: the cell you read stays put when a
live update lands, and "N new below" takes you to what came in; the Ask box starts empty and quiet and goes into reply mode
only when you press Reply; the rules aren't pinned over the notebook; a batch of data checks says what matters in one
line; a run shows its result (its METRIC numbers in a table), not its printout."""
import socket
import threading
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from relay.tests.test_reading import H, make_hub


@pytest.fixture(scope="module")
def served():
    app, c, kob, tok, lab = make_hub()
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
            yield b, port, c, kob, tok, lab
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
    pg.wait_for_selector("#ask-text", timeout=90000)          # a fresh page reads and draws for a while before it answers
    return pg, errors


def test_the_ask_box_starts_empty_and_quiet_and_replies_only_after_reply(served):
    b, port, c, kob, tok, lab = served
    pg, errors = opened(b, port, kob, lab)
    pg.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")     # the stuck task is on screen, and recent
    pg.wait_for_timeout(400)
    rest = lambda: pg.evaluate("""() => ({ value: document.querySelector('#ask-text').value, ph: document.querySelector('#ask-text').placeholder,
      to: document.querySelector('#ask-to').textContent, err: document.querySelector('#c-ask .err').textContent,
      reply: !!document.querySelector('#c-ask .askreply'), waiting: document.querySelector('.askform').classList.contains('waiting') })""")
    got = rest()
    assert got["value"] == "" and got["ph"] == "Ask or tell the team… · @name picks who" and got["err"] == ""
    assert not got["reply"] and not got["waiting"] and "Replying to" not in got["to"]
    red = pg.evaluate("""() => [...document.querySelectorAll('#c-ask *')].filter((e) => e.offsetParent && e.textContent.trim() && getComputedStyle(e).color === getComputedStyle(document.documentElement).getPropertyValue('--red').trim()).length""")
    assert red == 0
    pg.click('[data-k="ask-send"]')                                    # nothing typed: the cursor goes in, nothing red
    assert pg.evaluate("document.activeElement.id") == "ask-text" and pg.text_content("#c-ask .err") == ""
    # a live update doesn't put it in reply mode
    c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": "One more look at layer 3"})
    pg.wait_for_timeout(1500)
    assert not rest()["reply"]
    # Reply on a cell: "Replying to claudebob on cell [n] · Cancel"
    cell = pg.locator("section.cell.said.by-lead").last
    cell.hover()
    cell.locator('[data-k^="reply-"]').click()
    until(pg, "!!document.querySelector('#c-ask .askreply')")
    words = pg.text_content("#ask-to")
    assert "Replying to claudebob on cell [" in words and "Cancel" in words
    assert pg.evaluate("document.querySelector('#ask-text').placeholder") == "Your reply…"
    pg.click('#ask-to [data-k="ask-as-new"]')
    until(pg, "!document.querySelector('#c-ask .askreply')")
    # a reload never brings it back
    pg.reload(wait_until="load")
    pg.wait_for_selector("#ask-text")
    pg.wait_for_timeout(500)
    assert not rest()["reply"] and rest()["err"] == ""
    assert errors == [], errors


def test_no_rules_box_and_the_rules_are_in_agents(served):
    b, port, c, kob, tok, lab = served
    pg, errors = opened(b, port, kob, lab)
    assert pg.locator("#c-brief").count() == 0 and "Show all of it" not in pg.text_content("#nb")
    pg.click('.menubar button:has-text("Agents")')
    pg.click('[role="menuitem"]:has-text("Rules")')
    pg.wait_for_selector('dialog.sheet[open] [data-k="brief-text"]')
    assert "Would change my mind: a rotation" in pg.input_value('dialog.sheet[open] [data-k="brief-text"]')
    assert errors == [], errors


def test_a_batch_of_data_checks_says_what_matters_in_one_line(served):
    b, port, c, kob, tok, lab = served
    pg, errors = opened(b, port, kob, lab)
    head = pg.locator('[data-k^="dc-head-"]').first
    head.scroll_into_view_if_needed()
    assert head.text_content().strip() == "13 files checked. All usable."
    table = head.locator("xpath=following-sibling::table[1]")
    rows = [r.split("\t") for r in table.evaluate("t => [...t.tBodies[0].rows].map((r) => [...r.cells].map((x) => x.textContent).join('\\t'))")]
    assert [(r[0], r[1]) for r in rows] == [("EleutherAI/pythia-70m model files", "10"), ("Tables", "3")], rows
    model = rows[0]
    assert model[1] == "10" and "version a1b2c3d" in model[2] and "MB in all" in model[2] and "rows" not in model[2]
    cell = head.locator("xpath=ancestor::section[1]")
    assert "column stats" not in cell.text_content()                  # the raw words are one press away
    cell.locator('button:has-text("Raw check output")').click()
    until(pg, "!!document.querySelector('[data-k^=\"dcraw-out-\"]')")
    assert "column stats" in pg.text_content('[data-k^="dcraw-out-"]')
    pg.locator('button:has-text("Show every file")').first.click()
    until(pg, "document.querySelectorAll('section.cell.inwork').length === 13")
    assert errors == [], errors


def test_a_run_shows_its_numbers_not_its_printout(served):
    b, port, c, kob, tok, lab = served
    pg, errors = opened(b, port, kob, lab)
    res = pg.locator('[data-k^="runres-"]').first
    res.scroll_into_view_if_needed()
    assert res.locator(".rhead").text_content().strip() == "Ended. Rotation lines the copies up far better."
    t = res.locator("table.rtab")
    assert t.evaluate("t => [...t.tHead.rows[0].cells].map((x) => x.textContent)") == ["Layer", "reordering", "rotation", "deleted"]
    assert t.evaluate("t => [...t.tBodies[0].rows].map((r) => [...r.cells].map((x) => x.textContent))")[0] == ["early", "7.5", "5.21", "5.7"]
    assert "lower is better" in res.locator(".rcap").text_content()
    cell = res.locator("xpath=ancestor::section[1]")
    text = cell.text_content()
    assert "import torch" not in text and "Battle of Hastings" not in text and "SUMMARY" not in text and "METRIC" not in text
    links = res.locator(".rlinks").text_content()
    assert "Code" in links and "Printout (" in links and "lines)" in links
    res.locator('button:has-text("Printout")').click()
    until(pg, "document.querySelector('[data-k^=\"runres-\"]').closest('section').textContent.includes('Battle of Hastings')")
    assert errors == [], errors


def test_what_you_read_stays_put_and_new_cells_wait_below(served):
    b, port, c, kob, tok, lab = served
    pg, errors = opened(b, port, kob, lab)
    above, read = c.app.state.reading_going
    # read task [read] at the top of the screen; [above] is a cell further up
    pg.evaluate(f"(() => {{ const top = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--top')) || 0; scrollBy(0, document.getElementById('c-t{read}').getBoundingClientRect().top - top - 30); }})()")
    pg.wait_for_timeout(800)
    at = {"id": f"c-t{read}", "y": pg.evaluate(f"document.getElementById('c-t{read}').getBoundingClientRect().top")}
    assert pg.evaluate(f"document.getElementById('c-t{above}').getBoundingClientRect().bottom") < 0
    # what lands: the cell above grows by a long result, the one you read is drawn anew, three new cells come in below
    c.post(f"/tasks/{above}/finish", headers=H(tok["claudebob"]), json={"result": "A long answer.\n\n" + "\n\n".join(f"- Point {i}: the copies line up here." for i in range(12))})
    c.post(f"/tasks/{read}/finish", headers=H(tok["claudebob"]), json={"result": "Layer 6: about 26%."})
    first = c.get(f"/labs/{lab}", headers=H(kob)).json()
    n = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "my-codex", "what": "Checks the rotation run"}).json()["task"]["id"]
    for i in range(2):
        c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": f"Next question {i}"})
    c.post(f"/tasks/{n}/start", headers=H(tok["my-codex"]))
    until(pg, "!!document.querySelector('.jumpnow.newbelow:not([hidden])')", tries=150)
    y = pg.evaluate(f"document.getElementById({at['id']!r}).getBoundingClientRect().top")
    assert abs(y - at["y"]) <= 2, (y, at)
    btn = pg.evaluate("""() => { const b = document.querySelector('.jumpnow'), r = b.getBoundingClientRect();
      return { text: b.querySelector(':scope > span:last-child').textContent, faces: b.querySelectorAll('.av').length, radius: getComputedStyle(b).borderRadius, mid: Math.abs((r.left + r.right) / 2 - innerWidth / 2) }; }""")
    assert btn["text"].endswith("new below ↓") and btn["text"][0].isdigit() and btn["faces"] >= 1 and btn["radius"] == "6px"
    pg.click(".jumpnow")
    until(pg, "document.querySelector('.jumpnow').hidden")
    assert errors == [], errors
    assert first["id"] == lab
