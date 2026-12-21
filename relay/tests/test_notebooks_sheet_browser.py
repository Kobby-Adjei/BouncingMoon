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
                       "Where do multimodal models break do their reported gains hold up when we re-run them?", ["mycodex"]),
           # same name, same members, same state, started within one minute: only their questions, or the second they
           # were started, tell them apart
           "expA": made("Experiment", "Does a warmup schedule change the final loss?", ["myclaudecode"]),
           "expB": made("Experiment", "Does label smoothing help calibration?", ["myclaudecode"]),
           "repA": made("Replicate", "Replicate", ["myclaudecode"]), "repB": made("Replicate", "Replicate", ["myclaudecode"]),
           }
    inv = c.post("/invites", headers=H(kob), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    ids["stopped"] = c.post("/labs", headers=H(ama), json={"name": "Stopped run", "question": "Does the stopped run say so?", "members": [
        {"handle": "mycodex", "role": "lead"}, {"handle": "kobby", "role": "member"}]}).json()["id"]      # ama's: kobby is in it
    t = c.post(f"/labs/{ids['asks']}/tasks", headers=H(kob), json={"to": "myclaudecode", "what": "Pick the layer."}).json()["task"]["id"]
    app.state.tasks.start("myclaudecode", t)
    app.state.talk.ask("myclaudecode", t, "Shrink layer 22 or layer 24?", options=["22", "24"])
    t2 = c.post(f"/labs/{ids['works']}/tasks", headers=H(kob), json={"to": "mycodex", "what": "Run the agent benchmark."}).json()["task"]["id"]
    app.state.tasks.start("mycodex", t2)
    t3 = c.post(f"/labs/{ids['stopped']}/tasks", headers=H(ama), json={"to": "mycodex", "what": "Run the long one."}).json()["task"]["id"]
    app.state.tasks.start("mycodex", t3)
    assert c.put(f"/labs/{ids['stopped']}/paused", headers=H(ama), json={"paused": True}).status_code == 200   # Stop everything
    now = time.time()
    with app.state.store.tx() as db:
        for lid in (ids["held"], ids["stopped"]):
            db.execute("INSERT INTO hypotheses(id, lab, text, by, status, created, updated) VALUES (?,?,?,?,?,?,?)",
                       (uuid.uuid4().hex[:12], lid, "Low rank helps", "myclaudecode", "survived", now, now))
        for i, (k, lid) in enumerate(ids.items()):
            db.execute("UPDATE labs SET updated=?, created=? WHERE id=?", (now - 86400 * 5, now - 86400 * (6 + i), lid))
        minute = (now - 86400 * 3) // 60 * 60
        for k, sec in (("expA", 5), ("expB", 35), ("repA", 10), ("repB", 40)):
            db.execute("UPDATE labs SET created=? WHERE id=?", (minute + sec, ids[k]))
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


def _person(c, kob, handle):
    inv = c.post("/invites", headers=H(kob), json={"handle": handle, "role": "human"}).json()
    return c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]


def _aged(app, lid, ago):
    with app.state.store.tx() as db:
        db.execute("UPDATE labs SET updated=?, created=? WHERE id=?", (ago, ago - 86400, lid))


def test_a_private_note_and_a_blind_steps_work_stay_out_of_the_others_last_active():
    """A note for one person is between the two of them, and in a blind step the others' notes and tasks wait: the list's
    "last active" and "working" don't give their times away to anyone else."""
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token="adm", hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H("adm"), json={"handle": "kobby"}).json()["token"]
    ama, zed = _person(c, kob, "ama"), _person(c, kob, "zed")
    c.post("/agents", headers=H(kob), json={"handle": "mycodex"})
    lid = c.post("/labs", headers=H(kob), json={"name": "Quiet", "question": "Does it hold?", "members": [
        {"handle": "mycodex", "role": "lead"}, {"handle": "ama", "role": "member"}, {"handle": "zed", "role": "member"}]}).json()["id"]
    old = time.time() - 86400 * 5
    _aged(app, lid, old)
    n = c.post(f"/labs/{lid}/notes", headers=H(kob), json={"text": "Just for you", "to": "ama"}).json()
    active = lambda tok: next(r for r in c.get("/labs", headers=H(tok)).json() if r["id"] == lid)["active"]
    assert abs(active(zed) - old) < 2                                    # zed can't see it, so nothing happened for him
    assert active(ama) > old + 3600 and active(kob) > old + 3600         # the two it is between see it
    assert c.delete(f"/labs/{lid}/notes/{n['id']}", headers=H(kob)).status_code == 200
    assert abs(active(zed) - old) < 2                                    # nor does its removal show
    # a blind step: the others' text cells and tasks in it wait, so their times and work wait too
    with app.state.store.tx() as db:
        db.execute("UPDATE labs SET steps=?, step=0 WHERE id=?",
                   ('[{"name": "Search alone", "blind": true}, {"name": "Compare"}]', lid))
    _aged(app, lid, old)
    c.post(f"/labs/{lid}/notes", headers=H(ama), json={"text": "My lead: Liu 2024."})
    t = c.post(f"/labs/{lid}/tasks", headers=H(kob), json={"to": "mycodex", "what": "Search."}).json()["task"]["id"]
    app.state.tasks.start("mycodex", t)
    row = lambda tok: next(r for r in c.get("/labs", headers=H(tok)).json() if r["id"] == lid)
    assert abs(row(zed)["active"] - old) < 2 and row(zed)["working"] == 0
    assert row(ama)["active"] > old + 3600
    assert row(kob)["working"] == 1 and row(kob)["active"] > old + 3600       # the head sees everything


def test_stopped_work_isnt_counted_as_working():
    """Stop everything holds every agent task; their status stays "working" underneath, but nothing is being worked on."""
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token="adm", hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H("adm"), json={"handle": "kobby"}).json()["token"]
    c.post("/agents", headers=H(kob), json={"handle": "mycodex"})
    lid = c.post("/labs", headers=H(kob), json={"name": "Run", "question": "Q?", "members": [{"handle": "mycodex", "role": "lead"}]}).json()["id"]
    t = c.post(f"/labs/{lid}/tasks", headers=H(kob), json={"to": "mycodex", "what": "Run it."}).json()["task"]["id"]
    app.state.tasks.start("mycodex", t)
    row = lambda: next(r for r in c.get("/labs", headers=H(kob)).json() if r["id"] == lid)
    assert row()["working"] == 1
    assert c.put(f"/labs/{lid}/paused", headers=H(kob), json={"paused": True}).status_code == 200
    assert row()["paused"] and row()["working"] == 0


def test_removing_a_text_cell_is_activity_too():
    """Deleting the newest text cell doesn't send the notebook's last active time back to before it was written."""
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token="adm", hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H("adm"), json={"handle": "kobby"}).json()["token"]
    lid = c.post("/labs", headers=H(kob), json={"name": "Old", "question": "Q?"}).json()["id"]
    old = time.time() - 86400 * 30
    _aged(app, lid, old)
    n = c.post(f"/labs/{lid}/notes", headers=H(kob), json={"text": "A thought"}).json()
    assert c.delete(f"/labs/{lid}/notes/{n['id']}", headers=H(kob)).status_code == 200
    assert next(r for r in c.get("/labs", headers=H(kob)).json() if r["id"] == lid)["active"] > time.time() - 60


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
                row = lambda k: pg.locator(f'[data-k="desk-{ids[k]}"]')
                for a, b2 in (("expA", "expB"), ("repA", "repB")):
                    assert row(a).locator(".desk-st").inner_text() == row(b2).locator(".desk-st").inner_text()   # the same state
                    assert row(a).inner_text() != row(b2).inner_text(), (vp, row(a).inner_text())             # still told apart
                assert row("expA").locator(".desk-q").is_visible(), vp            # on a phone too, the question tells them apart
                assert row("stopped").locator(".desk-st").inner_text().strip() == "Paused"   # not "Working now", not its idea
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
