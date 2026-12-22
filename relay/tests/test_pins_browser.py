"""Pins in Chrome, against a hub served here: a cell's ⋯ pins it (its toolbar stays while the menu is open); the cell
carries an ink pin under its number that says "Pinned by you"; the contents list it first and a tap jumps to it; another
device (a fresh browser) has it too; ⌘K finds it by "pinned" without the sidebar going blank; fifteen pins scroll inside
their group and the steps stay in view; a pin's ⋯ unpins one or all and stays inside the sidebar; a deleted cell's pin is
gone; and a read-only shared page has no pins at all."""
import re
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


@pytest.fixture(scope="module")
def served():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token="adm", hosted_workers=False, file_threads=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H("adm"), json={"handle": "kobby"}).json()["token"]
    c.post("/agents", headers=H(kob), json={"handle": "claudebob"})
    lab = c.post("/labs", headers=H(kob), json={"name": "Pins", "question": "Does it work?",
                                               "members": [{"handle": "claudebob", "role": "lead"}]}).json()["id"]
    c.post(f"/labs/{lab}/begin", headers=H(kob))
    n = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Read the paper."}).json()["task"]["id"]
    app.state.tasks.start("claudebob", n)
    app.state.tasks.finish("claudebob", n, "The paper reports 71.2 on the held-out split.", [])
    notes = [c.post(f"/labs/{lab}/notes", headers=H(kob), json={"text": f"Note number {i} about the held-out split and what to try next."}).json()["id"]
             for i in range(16)]
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    try:
        with sync_api.sync_playwright() as p:
            try:
                b = p.chromium.launch(channel="chrome")
            except Exception as e:
                if "is not found" not in str(e):
                    raise
                pytest.skip(f"no Chrome: {e}")
            yield c, b, port, kob, lab, f"t{n}", notes
            b.close()
    finally:
        server.should_exit = True


def opened(b, port, kob, lab):
    ctx = b.new_context(viewport={"width": 1440, "height": 900})
    pg = ctx.new_page()
    pg.set_default_timeout(30000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
    pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
    pg.reload(wait_until="load")
    pg.wait_for_selector(".cell[data-cell]:not(.title)", state="attached")
    return ctx, pg, errors


def item(pg, word):
    """A menu's item by its own word (its quiet note on the right, like "private", aside)."""
    return pg.locator(".menu button").filter(has=pg.locator(".ml", has_text=re.compile(f"^{word}$")))


def until(pg, js, seconds=20):
    """Wait for a page condition (the app's CSP refuses wait_for_function's eval)."""
    end = time.time() + seconds
    while time.time() < end:
        if pg.evaluate(js):
            return
        pg.wait_for_timeout(100)
    raise AssertionError(f"timed out: {js}")


def pins(c, kob, lab):
    return c.get(f"/labs/{lab}/pins", headers=H(kob)).json()["pins"]


def test_pin_from_the_menu_and_find_it_in_the_contents_another_device_and_cmdk(served):
    c, b, port, kob, lab, cell, notes = served
    c.delete(f"/labs/{lab}/pins", headers=H(kob))
    ctx, pg, errors = opened(b, port, kob, lab)
    assert pg.locator("[data-k='toc-pins']").count() == 0                       # no pins: no group
    pg.locator(f"#c-{cell}").hover()
    pg.click(f"#c-{cell} [data-k='ct-more-{cell}']")
    pin_item = item(pg, "Pin")
    pin_item.wait_for()
    pin_item.hover()                                                                 # the pointer leaves the cell for the menu...
    assert pg.eval_on_selector(f"#c-{cell} .ctools", "e => getComputedStyle(e).visibility") == "visible"   # ...its toolbar stays
    pin_item.click()
    mark = pg.locator(f"[data-k='pin-mark-{cell}']")
    mark.wait_for()
    for _ in range(100):                                                         # shown at once, saved just behind
        if pins(c, kob, lab) == [cell]:
            break
        time.sleep(0.1)
    assert pins(c, kob, lab) == [cell]
    assert mark.get_attribute("aria-label") == "Pinned by you"
    assert pg.eval_on_selector(f"[data-k='pin-mark-{cell}'] svg", "e => e.getBoundingClientRect().width") >= 13.5
    ink = pg.evaluate("(() => { const p = document.createElement('i'); p.style.color = 'var(--ink)'; document.body.append(p); const k = getComputedStyle(p).color; p.remove(); return k; })()")
    assert pg.eval_on_selector(f"[data-k='pin-mark-{cell}']", "e => getComputedStyle(e).color") == ink        # ink, no colour for state
    assert pg.eval_on_selector(f"#c-{cell} > .gut", "(g, m) => g.contains(m)", mark.element_handle())   # under its number
    mark.hover()
    tip = pg.eval_on_selector(f"[data-k='pin-mark-{cell}']", "e => getComputedStyle(e, '::after').content")
    assert "Pinned by you" in tip
    group = pg.locator("[data-k='toc-pins']")
    assert group.locator("summary").inner_text().split() == ["Pinned", "1"]
    row = group.locator(".pinrow a").first
    assert "71.2" in row.inner_text()
    assert pg.eval_on_selector("[data-k='toc-pins'] .pinrow a", "e => parseFloat(getComputedStyle(e).fontSize)") >= 13.5
    # the menu now says Unpin
    pg.locator(f"#c-{cell}").hover()
    pg.click(f"#c-{cell} [data-k='ct-more-{cell}']")
    assert item(pg, "Unpin").count() == 1
    pg.keyboard.press("Escape")
    # another device: a fresh browser with nothing kept in it has the pin
    ctx2, pg2, errors2 = opened(b, port, kob, lab)
    pg2.wait_for_selector(f"[data-k='pin-mark-{cell}']")
    assert pg2.locator("[data-k='toc-pins'] .pinrow").count() == 1
    # ⌘K: "pinned" lists it under its heading, with the sidebar still in place under the scrim
    pg2.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    pg2.wait_for_timeout(200)
    pg2.keyboard.press("Control+k")
    pg2.wait_for_selector("#cmdq")
    pg2.keyboard.type("pinned")
    pg2.wait_for_selector("#cmdlist .cmdgrp")
    assert pg2.locator("#cmdlist .cmdgrp").first.inner_text() == "Pinned"
    opts = pg2.locator("#cmdlist [role='option']")
    assert opts.count() == 1 and "71.2" in opts.first.inner_text()
    side = pg2.eval_on_selector(".side .panel", "e => { const r = e.getBoundingClientRect(); return [r.top, r.bottom, e.querySelector('.toc') ? e.querySelector('.toc').getBoundingClientRect().top : -1]; }")
    assert 0 <= side[0] < 200 and side[1] > 400 and 0 <= side[2] < 300                  # stuck in view, not scrolled away
    pg2.keyboard.press("Enter")
    until(pg2, f"(() => {{ const r = document.getElementById('c-{cell}').getBoundingClientRect(); return r.top >= 0 && r.top < innerHeight; }})()")
    # a sheet (any modal dialog) on a scrolled page holds the page still and leaves the sidebar in place too
    pg2.mouse.move(800, 400)
    for _ in range(40):                                                          # the jump holds its cell until you scroll yourself
        pg2.mouse.wheel(0, 1500)
        pg2.wait_for_timeout(250)
        if pg2.evaluate("scrollY") > 500:
            break
    pg2.wait_for_timeout(300)
    y = pg2.evaluate("scrollY")
    assert y > 500, y                                                            # a scrolled page
    pg2.evaluate("(() => { const d = document.createElement('dialog'); d.id = 'probe'; d.textContent = 'A sheet'; document.body.append(d); d.showModal(); })()")
    pg2.wait_for_timeout(200)
    side = pg2.eval_on_selector(".side .panel", "e => { const r = e.getBoundingClientRect(); return [r.top, r.bottom]; }")
    assert 0 <= side[0] < 200 and side[1] > 400, side
    assert pg2.evaluate("getComputedStyle(document.documentElement).overflow") == "hidden" and pg2.evaluate("scrollY") == y
    pg2.evaluate("document.getElementById('probe').close()")
    ctx2.close()
    assert not errors and not errors2, errors + errors2
    ctx.close()


def test_fifteen_pins_scroll_in_place_and_a_pins_menu_unpins(served):
    c, b, port, kob, lab, cell, notes = served
    c.delete(f"/labs/{lab}/pins", headers=H(kob))
    for n in notes[:15]:
        c.put(f"/labs/{lab}/pins/{n}", headers=H(kob))
    c.put(f"/labs/{lab}/pins/tx_gone000000", headers=H(kob))                  # a pin on no cell: not listed
    c.post(f"/labs/{lab}/hidden", headers=H(kob), json={"cell": notes[15]})
    c.put(f"/labs/{lab}/pins/{notes[15]}", headers=H(kob))                    # a pin on a cell hidden from the view: not listed
    ctx, pg, errors = opened(b, port, kob, lab)
    pg.wait_for_selector("[data-k='toc-pins'] .pinrow")
    assert pg.locator("[data-k='toc-pins'] .pinrow").count() == 15
    assert pg.locator("[data-k='toc-pins'] summary").inner_text().split() == ["Pinned", "15"]
    until(pg, "(() => { const l = document.querySelector('.pinlist'); return l && l.style.maxHeight; })()")
    fit = pg.evaluate("""(() => { const l = document.querySelector('.pinlist'), rows = [...l.children]; let h = 0, whole = false;
        for (const r of rows) { h += r.offsetHeight; if (Math.abs(h - l.clientHeight) < 1.5) whole = true; }
        return { scrolls: l.scrollHeight > l.clientHeight + 4, max: l.clientHeight, whole,
                 step: document.querySelector("[data-k='toc-step-0'] > summary").getBoundingClientRect().bottom }; })()""")
    assert fit["scrolls"] and fit["max"] <= 240 and fit["whole"]              # scrolls in place, ends on a whole row
    assert fit["step"] < 900                                                   # the steps stay on screen
    # ⌘K with nothing typed: a few pins, then the rest of the notebook; "pinned" lists them all
    pg.keyboard.press("Control+k")
    pg.wait_for_selector("#cmdlist .cmdgrp")
    groups = pg.eval_on_selector_all("#cmdlist .cmdgrp", "gs => gs.map((g) => g.textContent)")
    shown = pg.evaluate("[...document.querySelectorAll('#cmdlist > *')].reduce((a, e) => (e.classList.contains('cmdgrp') ? a.g = e.textContent : a.g === 'Pinned' && (a.n += 1), a), { g: '', n: 0 }).n")
    assert groups[0] == "Pinned" and len(groups) > 1 and shown == 8, (groups, shown)
    pg.keyboard.type("pinned")
    until(pg, "document.querySelectorAll('#cmdlist [role=option]').length === 15")
    pg.keyboard.press("Escape")
    # a pin's ⋯: Unpin and Unpin all, inside the sidebar's edges
    row = pg.locator("[data-k='toc-pins'] .pinrow").nth(1)
    row.hover()
    row.locator("button").click()
    pg.wait_for_selector(".menu")
    box = pg.evaluate("""(() => { const m = document.querySelector('.menu').getBoundingClientRect(), p = document.querySelector('.side .panel').getBoundingClientRect();
        return [m.left - p.left, p.right - m.right]; })()""")
    assert box[0] >= 0 and box[1] >= 0, box
    item(pg, "Unpin").click()
    until(pg, "document.querySelectorAll(\"[data-k='toc-pins'] .pinrow\").length === 14")
    for _ in range(100):
        if notes[1] not in pins(c, kob, lab):
            break
        time.sleep(0.1)
    assert notes[1] not in pins(c, kob, lab) and len(pins(c, kob, lab)) == 16        # the two not listed are still kept
    row = pg.locator("[data-k='toc-pins'] .pinrow").first
    row.hover()
    row.locator("button").click()
    item(pg, "Unpin all").click()
    until(pg, "!document.querySelector(\"[data-k='toc-pins']\")")
    kept = sorted(["tx_gone000000", notes[15]])                               # Unpin all takes the pins it lists, no more
    for _ in range(100):                                                         # shown at once, saved just behind
        if sorted(pins(c, kob, lab)) == kept:
            break
        time.sleep(0.1)
    assert sorted(pins(c, kob, lab)) == kept and pg.locator(".pinmk").count() == 0
    assert not errors, errors
    ctx.close()


def test_a_deleted_cells_pin_is_gone_and_a_shared_page_has_none(served):
    c, b, port, kob, lab, cell, notes = served
    c.delete(f"/labs/{lab}/pins", headers=H(kob))
    gone = c.post(f"/labs/{lab}/notes", headers=H(kob), json={"text": "Delete me soon."}).json()["id"]
    c.put(f"/labs/{lab}/pins/{gone}", headers=H(kob)); c.put(f"/labs/{lab}/pins/{cell}", headers=H(kob))
    c.delete(f"/labs/{lab}/notes/{gone}", headers=H(kob))
    assert pins(c, kob, lab) == [cell]
    ctx, pg, errors = opened(b, port, kob, lab)
    pg.wait_for_selector(f"[data-k='pin-mark-{cell}']")
    assert pg.locator("[data-k='toc-pins'] .pinrow").count() == 1
    url = c.post(f"/labs/{lab}/share", headers=H(kob)).json()["url"].replace("http://testserver", f"http://127.0.0.1:{port}")
    pg.goto(url)
    pg.wait_for_load_state("load")
    body = pg.inner_text("body")
    assert "Pinned" not in body and pg.locator(".pinmk, [data-k='toc-pins'], .pinrow").count() == 0
    assert not errors, errors
    ctx.close()
