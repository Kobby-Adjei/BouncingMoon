"""A notebook says where you are and in plain words (the owner's screen recording, Dec 17): at the top, Now, Done in this
step and Waits on you; no button that only says "Go"; one box to write in, so replying to a cell uses the composer and
the cell says "Replying below"; an idea says where it stands in a sentence, with its code names under Details. In
Chrome, against a hub served here."""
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


def test_where_you_are_one_reply_box_and_plain_words():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token="adm", hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H("adm"), json={"handle": "kobby"}).json()["token"]
    c.post("/agents", headers=H(kob), json={"handle": "claudebob"})
    c.post("/agents", headers=H(kob), json={"handle": "codexdoubter"})
    lab = c.post("/labs", headers=H(kob), json={"name": "Shared inner structure", "question": "Do two small models line up?",
                                               "members": [{"handle": "claudebob", "role": "lead"},
                                                           {"handle": "codexdoubter", "role": "skeptic"}]}).json()["id"]
    c.post(f"/labs/{lab}/begin", headers=H(kob))
    n = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Write the plan."}).json()["task"]["id"]
    app.state.tasks.start("claudebob", n)
    app.state.tasks.finish("claudebob", n, "The plan has your two additions. Nothing has run.\n\nNeeds from you: choose one. "
                           "(1) 80% of the gap. (2) 90% of the gap.", [])
    hid = c.post(f"/labs/{lab}/hypotheses", headers=H(kob), json={
        "text": "A layer moved between two models, lined up first, works better than one moved scrambled.",
        "metric": "loss_increase", "arm": "matched_swap", "baseline": "random_perm_swap", "higher": False, "seeds": 5}).json()["id"]
    m = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "codexdoubter", "what": "Check the plan's pass rule."}).json()["task"]["id"]
    app.state.tasks.start("codexdoubter", m)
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
            pg = b.new_page(viewport={"width": 1440, "height": 900})
            pg.set_default_timeout(20000)
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(f"http://127.0.0.1:{port}/app")
            pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
            pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
            pg.reload(wait_until="load")
            # Where you are: three columns, each a dot with its word
            pg.wait_for_selector("#c-where")
            heads = pg.eval_on_selector_all("#c-where .wcol h3", "hs => hs.map(h => h.textContent)")
            assert heads[0] == "Now" and heads[1].startswith("Done in") and heads[2] == "Waits on you", heads
            now = pg.text_content('#c-where [data-where="now"]')
            assert "Working" in now and "codexdoubter is checking the plan's pass rule" in now and "rule." not in now, now
            assert "1 of 2" in pg.text_content('#c-where [data-where="done"]')
            you = pg.text_content('#c-where [data-where="you"]')
            assert "thing" in you and "claudebob" in you, you
            assert pg.locator('#c-where [data-where="you"] .dot.s-wait').count() == 1
            # work going on says what runs and that nothing waits on it
            assert "you can keep working" in pg.text_content(f"#c-t{m}"), pg.text_content(f"#c-t{m}")
            # papers say Read once; the composer is one line over the box, with nothing drawn behind it
            line = pg.eval_on_selector(".askhead", """h => { const live = h.querySelector('.asklive'), foot = h.querySelector('.askfoot'), r = (e) => e.getBoundingClientRect();
              return { bg: getComputedStyle(h).backgroundImage + getComputedStyle(live).backgroundImage, same: !foot.offsetHeight || Math.abs(r(foot).top - r(live).top) < 12,
                       rows: [...h.closest('form').children].filter((e) => e.offsetHeight).length }; }""")
            assert "gradient" not in line["bg"] and line["same"] and line["rows"] == 2, line
            assert "or on its work" not in pg.text_content("#c-ask")
            # no button that only says Go
            labels = pg.eval_on_selector_all("#app button", "bs => bs.map(b => b.textContent.trim())")
            assert "Go" not in labels, labels
            # the idea, in plain words; its code names only under Details
            st = pg.text_content(f'[data-k="istatus-{hid}"]')
            assert st.startswith("Not tested yet.") and "METRIC" not in st and "matched_swap" not in st, st
            cid = pg.eval_on_selector(f'[data-k="istatus-{hid}"]', "e => e.closest('section').id")
            assert not pg.locator(f"#{cid} .pdetails").is_visible()
            checks = pg.text_content(f"#{cid} .pchecks")
            assert "Test locked before any result" in checks and "Second opinion" in checks and "Details" in checks, checks
            pg.click(f'#{cid} [data-k="det-{cid[2:]}"]')
            pg.wait_for_selector(f"#{cid} .pdetails", state="visible")
            assert "matched_swap" in pg.text_content(f"#{cid} .pdetails")
            # one reply box: Reply on a cell sets the composer, and the cell says so
            pg.evaluate("document.querySelector('#c-t%d').scrollIntoView({block: 'center'})" % m)
            pg.hover(f"#c-t{m}")                                           # Reply is one of the cell's tools, on hover
            pg.click(f'#c-t{m} [data-k="reply-t{m}"]')
            pg.wait_for_selector(f'#c-t{m} [data-k="replying-t{m}"]')
            assert pg.locator(f"#c-t{m} textarea").count() == 0
            assert pg.locator("textarea").count() == 1                      # the composer's, and no other
            assert "codexdoubter" in pg.text_content('[data-k="ask-target"]')
            assert pg.text_content('[data-k="ask-send"]') == "Send to codexdoubter"
            pg.fill("#ask-text", "Use 5 pairs, not 3.")
            pg.click('[data-k="ask-send"]')
            pg.wait_for_selector(f'#c-t{m} [data-k="replying-t{m}"]', state="detached")
            cell = next(x for x in c.get(f"/labs/{lab}/notebook", headers=H(kob)).json()["cells"] if x.get("task") == m)
            assert any("Use 5 pairs" in (x.get("text") or "") for x in cell.get("thread") or []), cell.get("thread")
            # replying with @another agent gives it the task, with the note (the hub moves it)
            pg.hover(f"#c-t{m}")
            pg.click(f'#c-t{m} [data-k="reply-t{m}"]')
            pg.wait_for_selector(f'#c-t{m} [data-k="replying-t{m}"]')
            pg.fill("#ask-text", "@claudebob take the pass rule check")
            pg.wait_for_function("document.querySelector('[data-k=ask-send]').textContent === 'Give to claudebob'")
            pg.click('[data-k="ask-send"]')
            pg.wait_for_selector(f'[data-k="replying-t{m}"]', state="detached")
            got = c.get(f"/labs/{lab}/notebook", headers=H(kob)).json()["cells"]
            assert any(x.get("by") == "claudebob" and "pass rule" in (x.get("what") or "") + " ".join(t.get("text") or "" for t in x.get("thread") or [])
                       for x in got if x.get("kind") == "task"), [(x.get("by"), x.get("what")) for x in got if x.get("kind") == "task"]
            assert not errors, errors
            b.close()
    finally:
        server.should_exit = True
