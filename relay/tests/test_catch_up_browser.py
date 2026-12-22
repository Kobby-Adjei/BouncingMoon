"""Catch me up (Dec 22): Agents › Catch me up opens at once, built from the record, with no task and no model call.
Where we are, what we've done, where we're going, each row going to its cell; counted from the person's last look at the
notebook, which the hub keeps (lab_visits.prev), so it is the same on every device. Asking the lead for a fresh story
stays the option at its foot. With it, six fixes the mock found: the contents mark an idea with its mark only, a
metric's change is ink (its arrow says the way), a note is neutral, a jump lets go of a reply to another cell, the time and
"more" in Waits on you are two words, and a two-answer question shows both answers. In Chrome, against a hub served here.
"""
import socket
import tempfile
import threading
import time
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient

from relay import needs as N
from relay.hub import create_app

H = lambda t: {"Authorization": f"Bearer {t}"}
LONG_Q = ("Should the next test use 20 ms or 40 ms clips? The 20 ms clips are closer to what the paper used, and they make the "
          "order harder to hear, but the 40 ms clips keep more of each sound, so the model has more to go on. Both fit the "
          "budget. I would pick 40 ms unless you want to match the paper exactly.")
STORY = ("Where we are: the reranker beat self-ranking by 3.1 points on all three seeds.\n"
         "Who did what: myclaudecode ran the test and charted it.\n"
         "What happens next: a larger reranker, once you pick the clip length.")


# ------------------------------------------------------------------ the hub keeps when you last looked
def hub():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token="adm", hosted_workers=False, file_threads=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H("adm"), json={"handle": "kobby"}).json()["token"]
    cl = c.post("/agents", headers=H(kob), json={"handle": "myclaudecode"}).json()["token"]
    lab = c.post("/labs", headers=H(kob), json={"name": "Reranking drafts", "question": "Does a small reranker keep more of the right drafts?",
                                               "members": [{"handle": "myclaudecode", "role": "lead"}]}).json()
    return app, c, kob, cl, lab


def test_since_you_last_looked_is_the_end_of_your_last_look_on_any_device():
    app, c, kob, cl, lab = hub()
    n, lid = app.state.needs, lab["id"]
    clock = [2_000_000_000.0]
    n.hub.now = lambda: clock[0]
    look = lambda: c.get(f"/labs/{lid}/catch-up", headers=H(kob))
    assert look().json() == {"lab": lid, "since": None}             # never looked: everything so far
    n.visited("kobby", lid)                                          # a look from 10:00 to 10:20, a visit written every few minutes
    for _ in range(2):
        clock[0] += N.VISIT_EVERY
        n.visited("kobby", lid)
    end = clock[0]
    clock[0] += 60                                                   # still on that look: since is the one before it (none)
    assert look().json()["since"] is None
    clock[0] = end + 2 * 3600                                        # back two hours later, on another device: since the end of that look
    assert look().json()["since"] == end                             # before this visit is written
    n.visited("kobby", lid)
    assert look().json()["since"] == end                             # and after it
    clock[0] += N.VISIT_EVERY
    n.visited("kobby", lid)                                          # the same look goes on: since stays where it was
    assert look().json()["since"] == end
    assert N.VISIT_EVERY < N.LOOK_GAP
    # only a person in the notebook asks
    assert c.get(f"/labs/{lid}/catch-up", headers=H(cl)).status_code == 403
    assert c.get("/labs/lab_nope/catch-up", headers=H(kob)).status_code == 404
    # opening it gives no task to anyone
    with app.state.store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM lab_tasks WHERE what='Catch me up'").fetchone()[0] == 0


def test_a_quiet_afternoon_keeps_yesterdays_look():
    """Yesterday 18:00 was the last look. Today the notebook is open from 09:00 and nothing changes in it for 45 minutes: the
    app still says it is there every few minutes (app.js LOOK_PING), and asking for Catch me up is itself a visit, so
    Catch me up at 09:45 still counts from yesterday 18:00, never from 09:00."""
    app, c, kob, cl, lab = hub()
    n, lid = app.state.needs, lab["id"]
    clock = [2_000_000_000.0]
    n.hub.now = lambda: clock[0]
    look = lambda: c.get(f"/labs/{lid}/catch-up", headers=H(kob)).json()["since"]
    n.visited("kobby", lid)
    yesterday = clock[0]
    clock[0] += 15 * 3600                                            # 09:00 the next day: the page asks with here=
    n.visited("kobby", lid)
    for _ in range(9):                                               # 45 quiet minutes, a ping every 5
        clock[0] += 300
        n.visited("kobby", lid)
    assert look() == yesterday
    # and with no ping at all (a tab whose needs never changed), opening Catch me up after a pause still writes the visit first
    clock[0] += 20 * 60
    assert look() == yesterday


def test_a_hub_from_before_catch_up_gets_the_prev_column_and_keeps_its_visits():
    d = tempfile.mkdtemp()
    app = create_app(data_dir=d, admin_token="adm", hosted_workers=False, file_threads=False)
    with app.state.store.tx() as db:
        db.execute("DROP TABLE lab_visits")
        db.execute("CREATE TABLE lab_visits(handle TEXT NOT NULL, lab TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY(handle, lab))")
        db.execute("INSERT INTO lab_visits(handle, lab, at) VALUES ('kobby', 'lab_x', 123.0)")
    again = create_app(data_dir=d, admin_token="adm", hosted_workers=False, file_threads=False)
    with again.state.store.ro() as db:
        assert "prev" in {r["name"] for r in db.execute("PRAGMA table_info(lab_visits)")}
        assert dict(db.execute("SELECT at, prev FROM lab_visits WHERE handle='kobby'").fetchone()) == {"at": 123.0, "prev": None}


# ------------------------------------------------------------------ the sheet, in Chrome
def seeded():
    """A notebook with a tested idea (+3.1 points), seven more ideas, the lead's story, a result with a metric and a note,
    and a long question with two short answers; the person last looked two hours ago."""
    app, c, kob, cl, lab = hub()
    lid, st = lab["id"], app.state
    now = st.tasks.hub.now
    for i in range(7):
        c.post(f"/labs/{lid}/hypotheses", headers=H(kob), json={"text": f"Reranking helps on prompt set {i + 1}"})

    def tested(text, metric, higher, base, new):
        """An idea with a locked test and one counted run of three seeds an arm."""
        h = c.post(f"/labs/{lid}/hypotheses", headers=H(kob), json={"text": text, "metric": metric, "arm": "rerank", "baseline": "self_rank",
                                                                     "higher": higher, "seeds": 3}).json()["id"]
        log = "\n".join([f"METRIC name={metric} value={v} seed={i} arm=self_rank" for i, v in enumerate(base)]
                        + [f"METRIC name={metric} value={v} seed={i} arm=rerank" for i, v in enumerate(new)])
        eid = c.post("/experiments", headers=H(kob), json={"thread": lab["thread"], "title": f"Rerank against self-rank on {metric}", "minutes": 2,
                                                           "code": "print(1)", "hypothesis": h}).json()["id"]
        with st.store.tx() as db:
            db.execute("UPDATE experiments SET status='done', started=?, finished=?, exit_code=0, log=? WHERE id=?", (now(), now(), log, eid))
            x = db.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone()
            st.tasks.run_ended(db, x, "done", "finished")
            st.hypotheses.on_run_end(db, x, "done", "finished")
        return h
    # a share: in points; a loss between 0 and 1 that went the other way: in its own units, with the p of the other way
    loss = tested("The reranker lowers the validation loss", "val_loss", False, [0.411, 0.409, 0.414], [0.452, 0.449, 0.455])
    hid = tested("The reranker keeps more right drafts than self-ranking", "right_kept", True, [0.661, 0.668, 0.659], [0.692, 0.701, 0.688])
    t = c.post(f"/labs/{lid}/tasks", headers=H(kob), json={"to": "myclaudecode", "what": "Chart the pilot."}).json()["task"]["id"]
    st.tasks.start("myclaudecode", t)
    st.show.show("myclaudecode", t, [{"type": "metric", "label": "Wrong drafts caught", "value": 72, "unit": "%", "delta": 3.7,
                                      "delta_label": "points", "better": "down"},
                                     {"type": "callout", "tone": "note", "text": "Seed 2 used the old tokenizer. Its numbers stay in the table."}])
    st.tasks.finish("myclaudecode", t, "The reranker keeps more right drafts on every seed.", [])
    q = c.post(f"/labs/{lid}/tasks", headers=H(kob), json={"to": "myclaudecode", "what": "Choose the clip length."}).json()["task"]["id"]
    st.tasks.start("myclaudecode", q)
    st.talk.ask("myclaudecode", q, LONG_Q, options=["20 ms", "40 ms"])
    with st.store.tx() as db:
        db.execute("INSERT INTO narration(lab,ref,by,say,said_at) VALUES (?,?,?,?,?)", (lid, "where", "myclaudecode", STORY, now() - 300))
        db.execute("INSERT INTO lab_visits(handle, lab, at) VALUES ('kobby', ?, ?)", (lid, now() - 2 * 3600))
    app.state.cu_loss = loss
    return app, kob, lid, hid, t, q


@pytest.fixture(scope="module")
def served():
    app, kob, lid, hid, t, q = seeded()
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
            yield b, port, app, kob, lid, hid, t, q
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


def opened(b, port, kob, lab, vp=None):
    pg = b.new_page(viewport=vp or {"width": 1440, "height": 900})
    pg.set_default_timeout(30000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
    pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
    pg.reload(wait_until="load")
    pg.wait_for_selector(".cell")
    return pg, errors


def catch_up(pg):
    if pg.locator('.menubar [data-k="m-Agents"]').is_visible():
        pg.click('.menubar [data-k="m-Agents"]')
    else:                                            # a phone: the notebook's name opens its one menu, Agents is in it
        pg.click('[data-k="phone-menu"]')
        pg.click('[role="menuitem"]:has-text("Agents")')
    pg.click('[role="menuitem"]:has-text("Catch me up")')
    pg.wait_for_selector('dialog[open][data-k="catchup-sheet"] [data-k="cu-done"]')
    return pg.locator('dialog[open][data-k="catchup-sheet"]')


def tasks(app):
    with app.state.store.ro() as db:
        return db.execute("SELECT COUNT(*) FROM lab_tasks").fetchone()[0]


def test_catch_me_up_opens_at_once_from_the_record_with_no_task(served):
    b, port, app, kob, lid, hid, t, q = served
    for vp in ({"width": 1440, "height": 900}, {"width": 390, "height": 844}):
        pg, errors = opened(b, port, kob, lid, vp)
        posts = []
        pg.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
        before = tasks(app)
        d = catch_up(pg)
        y = pg.evaluate("scrollY")
        assert [d.locator(f'[data-k="{k}"] h3').first.evaluate("e => e.firstChild.textContent") for k in ("cu-where", "cu-done", "cu-going")] == \
            ["Where we are", "What we've done", "Where we're going"]
        # counted from the last look the hub kept, two hours ago
        assert d.locator('[data-k="cu-since"]').text_content().startswith("Since you last looked, ")
        # the lead's three lines, each at the head of its part, with who said it and when
        assert d.locator('[data-k="cu-story-where"] p').text_content() == "The reranker beat self-ranking by 3.1 points on all three seeds."
        assert d.locator('[data-k="cu-story-what"] p').text_content() == "A larger reranker, once you pick the clip length."
        # the idea's difference said the way the story says it: points, with the exact number in its title
        num = d.locator(f'[data-k="cu-{hid}"] .cu-num span').first
        assert num.text_content() == "+3.1 points", num.text_content()
        assert "a difference of +0.031" in num.get_attribute("title")
        assert d.locator(f'[data-k="cu-{hid}"] .cu-num small').text_content() == "69.4% vs 66.3% · p 0.002"      # its means as percents too
        assert d.locator(f'[data-k="cu-{hid}"] .cu-sub').text_content() == "Its test: rerank beats self_rank on right_kept"   # no raw Δ again
        assert d.locator('[data-k="cu-story-who"] p').text_content().startswith("myclaudecode ran")                       # a name keeps its case
        # a loss between 0 and 1 is not a share: its own units, its name, and the p of the way it went
        loss = app.state.cu_loss
        assert d.locator(f'[data-k="cu-{loss}"] .cu-num span').first.text_content() == "+0.04067"
        assert d.locator(f'[data-k="cu-{loss}"] .cu-num small').text_content().startswith("0.452 vs 0.4113 · val_loss · the other way, p ")
        assert "NaN" not in d.text_content() and "undefined" not in d.text_content()
        # its mark is the contents' mark for the same standing: went the other way, not failed
        assert d.locator(f'[data-k="cu-{loss}"] .cu-st').text_content() == "Didn't hold"
        # eight ideas: six in view, then one line for the rest
        fold = d.locator('[data-k="cu-fold-ideas"]')
        assert fold.text_content().endswith("3 more") and d.locator('[data-k="cu-group-ideas"] .cu-row').count() == 6
        fold.click()
        until(pg, "document.querySelectorAll('[data-k=\"cu-group-ideas\"] .cu-row').length === 9")
        # what waits on you, with both short answers in view
        need = d.locator('[data-k="cu-group-needs"] .cu-row').first
        assert need.locator("button.btn").all_text_contents() == ["20 ms", "40 ms"]
        # one ⋯ a row, and the fresh story is the option at the foot
        assert d.locator(f'[data-k="cu-{hid}"] button[data-k^="cu-more-"]').count() == 1
        assert d.locator('[data-k="cu-ask-lead"]').text_content() == "Ask myclaudecode for a fresh story"
        # nothing was asked of anyone, and the notebook stays still behind it
        assert tasks(app) == before and not [u for u in posts if "/tasks" in u or "/labs/" in u], posts
        pg.mouse.wheel(0, 600)
        pg.wait_for_timeout(200)
        assert pg.evaluate("scrollY") == y
        assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        # a row goes to its cell
        cell = d.locator(f'[data-k="cu-{hid}"]').get_attribute("data-to")
        d.locator(f'[data-k="cu-{hid}"] .cu-txt').click()
        until(pg, "!document.querySelector('dialog[open][data-k=\"catchup-sheet\"]')")
        until(pg, f"(() => {{ const r = document.getElementById('c-{cell}').getBoundingClientRect(); return r.top < innerHeight && r.bottom > 0 }})()")
        assert not errors, errors
        pg.close()


def test_the_six_fixes(served):
    b, port, app, kob, lid, hid, t, q = served
    pg, errors = opened(b, port, kob, lid)
    # 1. the contents mark an untested idea with its mark only; the word is its title and label
    mark = pg.locator('.toc a .st[aria-label="Not tested yet"]').first
    mark.wait_for()
    assert mark.text_content().strip() == "" and mark.get_attribute("title") == "Not tested yet"
    # "Didn't hold" and "Failed" are two marks, not only two words on hover; and the contents and Catch me up agree
    held = pg.locator(f'.toc a[href="#c-{app.state.cu_loss}"] .st')
    assert held.get_attribute("aria-label") == "Didn't hold"
    turned = held.locator("svg").inner_html()
    assert "a3.5 3.5" in turned and "M4 4l8 8" not in turned                 # a turned arrow, never the ✕ of Failed
    # 2. a metric's change is ink and sans; its arrow and sign say the way
    delta = pg.locator(f"#c-t{t} .sb-delta")
    assert delta.text_content() == "↑ +3.7 points, worse"                  # lower was better: said in words
    look = delta.evaluate("e => { const s = getComputedStyle(e), body = getComputedStyle(document.body); "
                          "return [s.color, s.fontFamily, getComputedStyle(e.closest('.sb, .cell')).color, body.fontFamily, parseFloat(s.fontSize)] }")
    ink = pg.evaluate("(() => { const p = document.createElement('i'); p.style.color = 'var(--ink)'; document.body.append(p); const c = getComputedStyle(p).color; p.remove(); return c })()")
    assert look[0] == ink and "mono" not in look[1].lower() and look[4] >= 13.5, look
    # 3. a note is neutral: no wash, no blue rule
    note = pg.locator(f"#c-t{t} .sb-callout.note").evaluate("e => { const s = getComputedStyle(e); return [s.backgroundColor, s.borderLeftColor] }")
    blue = pg.evaluate("(() => { const p = document.createElement('i'); p.style.color = 'var(--blue)'; document.body.append(p); const c = getComputedStyle(p).color; p.remove(); return c })()")
    assert note[0] == "rgba(0, 0, 0, 0)" and note[1] != blue, note
    # 6. a question with two short answers shows both, in Needs you and in the line above the Ask box
    row = pg.locator('#c-next .nrow[data-need="question"]')
    assert [x for x in row.locator("button.btn").all_text_contents() if x in ("20 ms", "40 ms")] == ["20 ms", "40 ms"]
    pg.evaluate("document.querySelectorAll('.asklive [hidden]').forEach((e) => { e.hidden = false })")
    live = pg.locator(".asklive .lvneed")
    assert live.locator(".lvacts .btn").all_text_contents()[:2] == ["20 ms", "40 ms"]
    # 5. its time and "more" read as two words: "now more", never "nowmore"
    gap = live.evaluate("e => { const w = e.querySelector('.lvq > .lvwhen').getBoundingClientRect(), m = e.querySelector('.lvqmore').getBoundingClientRect(); return m.left - w.right }")
    assert gap >= 6, gap
    # 4. a reply to one cell is let go when you jump to another, so the next message doesn't go to it by mistake
    pg.locator(f"#c-t{t}").hover()
    pg.click(f'#c-t{t} [data-k="reply-t{t}"]')
    pg.wait_for_selector('[data-k="ask-target"]')
    sheet = catch_up(pg)
    assert sheet.locator(f'[data-k="cu-{app.state.cu_loss}"] .cu-st svg').inner_html() == turned          # the same mark in both
    cell = sheet.locator(f'[data-k="cu-{hid}"]').get_attribute("data-to")
    pg.locator(f'dialog[open] [data-k="cu-{hid}"] .cu-txt').click()
    until(pg, "!document.querySelector('[data-k=\"ask-target\"]')")
    assert cell != f"t{t}"
    # with words in the box it stays: they were written for that cell
    pg.locator(f"#c-t{t}").hover()
    pg.click(f'#c-t{t} [data-k="reply-t{t}"]')
    pg.wait_for_selector('[data-k="ask-target"]')
    pg.fill("#ask-text", "Mark seed 2 in the chart too.")
    pg.evaluate(f"document.querySelector('.toc a[href=\"#c-{hid}\"]').click()")
    pg.wait_for_timeout(300)
    assert pg.locator('[data-k="ask-target"]').count() == 1
    assert not errors, errors
    pg.close()


def test_asking_the_lead_for_a_fresh_story_is_still_a_task(served):          # last: it gives the lead a task
    b, port, app, kob, lid, hid, t, q = served
    pg, errors = opened(b, port, kob, lid)
    before = tasks(app)
    catch_up(pg).locator('[data-k="cu-ask-lead"]').click()
    until(pg, "!document.querySelector('dialog[open][data-k=\"catchup-sheet\"]')")
    for _ in range(50):
        if tasks(app) == before + 1:
            break
        time.sleep(0.1)
    with app.state.store.ro() as db:
        r = db.execute("SELECT * FROM lab_tasks ORDER BY id DESC LIMIT 1").fetchone()
        assert r["what"] == "Catch me up" and r["owner"] == "myclaudecode"
    assert not errors, errors
    pg.close()


def test_the_shared_page_marks_an_idea_as_the_app_does():
    """The read-only page uses the app's stylesheet: its contents draw an idea's standing as the same mark, the word in its
    title and label (relay/readonly.py standing_mark), and a metric's change in ink with its way in words."""
    app, kob, lid, hid, t, q = seeded()
    c = TestClient(app)
    token = c.post(f"/labs/{lid}/share", headers=H(kob)).json()["url"].rsplit("/l/", 1)[1]
    page = c.get(f"/l/{token}").text
    toc = page[page.index("class=toc") if "class=toc" in page else page.index("class='toc"):]
    assert "role=img title='Not tested yet' aria-label='Not tested yet'><svg" in toc
    assert "title='Didn&#x27;t hold' aria-label='Didn&#x27;t hold'><svg" in toc and "st sw" not in page
    assert "<span class=sb-delta>↑ +3.7 points, worse</span>" in page and "sb-delta ok" not in page and "sb-delta no" not in page
