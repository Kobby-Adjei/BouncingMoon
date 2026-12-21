"""The Notebooks sheet (File › Open…, the logo): every row stays inside the sheet, a name cut from its question ends at
a whole word with "…" and starts with a capital, and the second line says something the first doesn't: who is in it, its
state (blue needs you, amber working now, green an idea held up, each with its word) and when it was last active.
Notebooks with the same name are told apart. The hub's list carries what the rows need (Dec 20)."""
import socket
import tempfile
import threading
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app

H = lambda t: {"Authorization": f"Bearer {t}"}
QWEN = "Does the Qwen layer edit make it a better agent? Compare Qwen2.5-1.5B-Instruct,"
QWEN_Q = ("Does the Qwen layer edit make it a better agent? Compare Qwen2.5-1.5B-Instruct, unchanged and with one late layer "
          "shrunk (layer and size picked by the pilot), on a small agent benchmark of tool calls, three seeds per arm.")


def _hub():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token="adm", hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H("adm"), json={"handle": "kobby"}).json()["token"]
    for a in ("myclaudecode", "mycodex"):
        c.post("/agents", headers=H(kob), json={"handle": a})
    made = lambda name, q, mem: c.post("/labs", headers=H(kob), json={"name": name, "question": q,
                                       "members": [{"handle": m, "role": "lead" if not i else "member"} for i, m in enumerate(mem)]}).json()["id"]
    ids = {"asks": made(QWEN, QWEN_Q, ["myclaudecode", "mycodex"]), "works": made(QWEN, QWEN_Q, ["mycodex"]),
           "quiet": made(QWEN, QWEN_Q, ["myclaudecode"]),
           "held": made("Surgical weights", "Can you surgically change a trained model's weights and have it get better?", ["myclaudecode"]),
           "lower": made("we are to find issues and bugs in top 10 popular libraries like fffmpeg...",
                         "we are to find issues and bugs in top 10 popular libraries like fffmpeg, libpng and zlib", ["mycodex"]),
           "cut": made("Where do multimodal models break do their reported gains hold up when w...",
                       "Where do multimodal models break do their reported gains hold up when we re-run them?", ["mycodex"])}
    t = c.post(f"/labs/{ids['asks']}/tasks", headers=H(kob), json={"to": "myclaudecode", "what": "Pick the layer."}).json()["task"]["id"]
    app.state.tasks.start("myclaudecode", t)
    app.state.talk.ask("myclaudecode", t, "Shrink layer 22 or layer 24?", options=["22", "24"])
    t2 = c.post(f"/labs/{ids['works']}/tasks", headers=H(kob), json={"to": "mycodex", "what": "Run the agent benchmark."}).json()["task"]["id"]
    app.state.tasks.start("mycodex", t2)
    now = time.time()
    with app.state.store.tx() as db:
        db.execute("INSERT INTO hypotheses(id, lab, text, by, status, created, updated) VALUES (?,?,?,?,?,?,?)",
                   (uuid.uuid4().hex[:12], ids["held"], "Low rank helps", "myclaudecode", "survived", now, now))
        for i, (k, lid) in enumerate(ids.items()):
            db.execute("UPDATE labs SET updated=?, created=? WHERE id=?", (now - 86400 * 5, now - 86400 * (6 + i), lid))
        db.execute("UPDATE lab_tasks SET touched=? WHERE lab=?", (now - 600, ids["asks"]))
    app.state.needs.flush()
    return app, c, kob, ids, now


def test_the_notebooks_list_says_whats_working_what_held_and_when_it_was_last_active():
    app, c, kob, ids, now = _hub()
    rows = {r["id"]: r for r in c.get("/labs", headers=H(kob)).json()}
    assert rows[ids["works"]]["working"] == 1 and rows[ids["quiet"]]["working"] == 0
    assert rows[ids["held"]]["held"] == 1 and rows[ids["works"]]["held"] == 0
    assert abs(rows[ids["asks"]]["active"] - (now - 600)) < 2              # its last task touched, newer than its settings
    assert abs(rows[ids["quiet"]]["active"] - (now - 86400 * 5)) < 2       # nothing since: its last change
    assert {r["id"] for r in c.get("/labs?archived=1", headers=H(kob)).json()} == set(rows)


def test_the_notebooks_sheet_fits_tells_same_names_apart_and_shows_state():
    sync_api = pytest.importorskip("playwright.sync_api")
    uvicorn = pytest.importorskip("uvicorn")
    app, c, kob, ids, now = _hub()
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
            for vp in ({"width": 1440, "height": 900}, {"width": 390, "height": 844}):
                pg = b.new_page(viewport=vp)
                pg.set_default_timeout(20000)
                errors = []
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.goto(f"http://127.0.0.1:{port}/app")
                pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
                pg.goto(f"http://127.0.0.1:{port}/app#n/{ids['works']}")
                pg.reload(wait_until="load")
                pg.locator('[data-k="logo"]').click()
                pg.locator('[data-k="notebooks-desk"] .desk-row').first.wait_for()
                assert pg.evaluate("getComputedStyle(document.documentElement).overflow") == "hidden"     # the page holds still
                fit = pg.evaluate("""() => { const d = document.querySelector('dialog[open]'), box = d.getBoundingClientRect();
                  const out = [...d.querySelectorAll('.shead h2, .desk-tools input, .desk-row, .desk-title, .desk-q, .desk-meta > *')]
                    .filter((e) => { const r = e.getBoundingClientRect(); return r.width && (r.left < box.left - 0.5 || r.right > box.right + 0.5); })
                    .map((e) => e.className);
                  const body = d.querySelector('.sbody');
                  const cut = [...d.querySelectorAll('.desk-title, .desk-q')].filter((e) => getComputedStyle(e).whiteSpace === 'nowrap'
                    && e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).textOverflow !== 'ellipsis').length;
                  const left = (s) => Math.round(d.querySelector(s).getBoundingClientRect().left);
                  const words = (e) => { const r = document.createRange(); r.selectNodeContents(e); return Math.round(r.getBoundingClientRect().left); };
                  return { out, cut, sw: d.scrollWidth, cw: d.clientWidth, bsw: body.scrollWidth, bcw: body.clientWidth,
                    edges: [left('.shead h2'), left('.desk-tools input'), words(d.querySelector('.desk-title'))],
                    small: [...d.querySelectorAll('.desk-row *')].filter((e) => e.childElementCount === 0 && e.textContent.trim()
                      && parseFloat(getComputedStyle(e).fontSize) < 13.5 && !e.closest('.av')).length }; }""")
                assert not fit["out"], fit
                assert fit["sw"] <= fit["cw"] and fit["bsw"] <= fit["bcw"], fit               # nothing scrolls sideways
                assert not fit["cut"] and not fit["small"], fit
                assert max(fit["edges"]) - min(fit["edges"]) <= 1, fit                      # heading, filter and rows: one left edge
                titles = {k: pg.locator(f'[data-k="desk-{v}"] .desk-title').inner_text() for k, v in ids.items()}
                assert titles["asks"] == "Does the Qwen layer edit make it a better agent? Compare Qwen2.5-1.5B-Instruct…", titles
                assert not titles["asks"].rstrip("…").endswith(","), titles
                assert titles["lower"] == "We are to find issues and bugs in top 10 popular libraries like fffmpeg…", titles
                assert titles["cut"] == "Where do multimodal models break do their reported gains hold up when…", titles
                metas = {k: pg.locator(f'[data-k="desk-{ids[k]}"] .desk-meta').inner_text() for k in ("asks", "works", "quiet", "held")}
                assert len(set(metas[k] for k in ("asks", "works", "quiet"))) == 3, metas        # same name, told apart
                assert pg.locator(f'[data-k="desk-{ids["asks"]}"] .desk-q').count() == 0          # the question isn't said twice
                for k, word, tone in (("asks", "Needs you", "need"), ("works", "Working now", "wk"), ("held", "An idea held up", "ok")):
                    st = pg.locator(f'[data-k="desk-{ids[k]}"] .desk-st')
                    assert st.inner_text().strip() == word and tone in st.get_attribute("class") and st.locator("svg").count() == 1
                assert "Active 10 min ago" in metas["asks"] and "Started " in metas["quiet"]
                cur = pg.locator(f'[data-k="desk-{ids["works"]}"]')
                assert cur.get_attribute("aria-current") == "true" and "Current" in cur.inner_text()
                assert pg.locator('[data-k="desk-' + ids["asks"] + '"] .desk-faces .av').count() == 3
                assert pg.evaluate("getComputedStyle(document.querySelector('.desk-tools input')).outlineStyle") == "none"   # one quiet line
                pg.keyboard.press("Escape")
                pg.wait_for_selector("dialog[open]", state="detached")
                assert not errors, errors
                pg.close()
            b.close()
    finally:
        server.should_exit = True
