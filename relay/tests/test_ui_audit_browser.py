"""The Dec 19 audit of lab_beddd498f4, in Chrome against a hub served here.

- Waits on you: the question reads in full (two lines, then "more"), one recommended press and one ⋯ that holds the
  rest (Go to it, See queue, Add to its task, Answer…); it fits a phone. It was eight controls and "claudebob asks yo…".
- On a phone the Steps sheet never opens by itself (a window narrowed from a desktop kept the contents open, now a sheet
  over the notebook), and an open sheet holds the page still beneath it.
- The contents: no bare numbers ("Δ +55.93", "74.40") beside titles cut to two words.
- Charts: an agent's bars are ink, not blue; nothing readable under 13.5px.
- An agent's "Start it?" about a run that waits for your OK is one thing to decide: the run's approval, in the
  question's words (Waits on you, the contents, Needs you's count), never two.
"""
import socket
import tempfile
import threading
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient

from relay import readonly, show as SHOW
from relay.hub import create_app

H = lambda t: {"Authorization": f"Bearer {t}"}
ASK = ("Both runs need the graphics card, so they wait for your OK. Start both side by side? 1a tries 10 times more training "
       "steps; 1b gives the in/out maps a small two-layer network. Each is about 35 minutes on the A10.")
RUN_ASK = "This run needs the graphics card (about 12 minutes). Start it?"
BARS = {"type": "chart", "kind": "bar", "title": "Drop in error", "y_label": "drop in error",
        "series": [{"name": "350 steps", "points": [["own layers", 0.0309], ["Qwen layers", 0.0282]]},
                   {"name": "3,500 steps", "points": [["own layers", 0.0331], ["Qwen layers", 0.0322]]}]}


@pytest.fixture(scope="module")
def served():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token="adm", hosted_workers=False, file_threads=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H("adm"), json={"handle": "kobby"}).json()["token"]
    bob = c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"]
    c.post("/agents", headers=H(kob), json={"handle": "my-codex"})
    lab = c.post("/labs", headers=H(kob), json={"name": "Shared inner structure", "question": "Do two models share one structure?",
                                               "members": [{"handle": "claudebob", "role": "lead"}, {"handle": "my-codex", "role": "fact-checker"}]}).json()
    with app.state.store.tx() as cx:
        cx.execute("UPDATE labs SET step=6 WHERE id=?", (lab["id"],))
    code = "\n".join(f"print('METRIC name=gap value={v} seed={i} arm={a}')" for a, vs in (("one_turn", [10.1, 12.3, 11.0]), ("two_turns", [66.0, 67.2, 65.9]))
                     for i, v in enumerate(vs))
    c.post(f"/labs/{lab['id']}/hypotheses", headers=H(kob), json={"text": "Does fitting a separate return rotation help on five new pairs?",
                                                                   "metric": "gap", "arm": "two_turns", "baseline": "one_turn", "higher": True, "seeds": 3})
    c.post("/experiments", headers=H(bob), json={"thread": lab["thread"], "title": "Does fitting a separate return rotation help on five new pairs?",
                                                 "minutes": 5, "code": code})
    k = c.post(f"/labs/{lab['id']}/tasks", headers=H(kob), json={"to": "my-codex", "what": "Chart the drop in error."}).json()["task"]["id"]
    app.state.tasks.start("my-codex", k)
    app.state.show.show("my-codex", k, [BARS])
    app.state.tasks.finish("my-codex", k, "Own layers drop the error most.", [])
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Run a why loop on why qwen loses."}).json()["task"]["id"]
    app.state.tasks.start("claudebob", n)
    app.state.show.show("claudebob", n, [{"type": "choices", "prompt": ASK, "options": [{"label": "Approve both", "primary": True},
                                                                                       {"label": "Only 1a"}, {"label": "Neither yet"}]}])
    # the live shape of lab_beddd498f4's two-for-one: claudebob's task proposed the run, then asked to start it
    lab2 = c.post("/labs", headers=H(kob), json={"name": "Same width", "question": "Does the width matter?",
                                                "members": [{"handle": "claudebob", "role": "lead"}]}).json()
    r = c.post(f"/labs/{lab2['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Check the same width."}).json()["task"]["id"]
    app.state.tasks.start("claudebob", r)
    call = lambda name, args: c.post("/mcp", headers=H(bob), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                                    "params": {"name": name, "arguments": args}}).json()["result"]
    call("run_experiment", {"lab": lab2["id"], "task": r, "title": "Same-width check", "code": "print('METRIC name=loss value=1')"})
    call("ask_person", {"task": r, "question": RUN_ASK, "options": ["Start it", "Not now"]})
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
            yield b, port, kob, lab["id"], lab2["id"]
            b.close()
    finally:
        server.should_exit = True


IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"


def opened(b, port, kob, lab, w, h, phone=False):
    ctx = b.new_context(viewport={"width": w, "height": h}, **({"user_agent": IPHONE, "is_mobile": True, "has_touch": True} if phone else {}))
    pg = ctx.new_page()
    pg.set_default_timeout(30000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
    pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
    pg.reload(wait_until="load")
    pg.wait_for_selector(".cell")
    return ctx, pg, errors


VISIBLE = "(e) => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length) && getComputedStyle(e).visibility !== 'hidden'"


@pytest.mark.parametrize("w,h,phone", [(1280, 760, False), (390, 844, True)])
def test_waits_on_you_reads_in_full_with_one_press_and_one_more(served, w, h, phone):
    b, port, kob, lab, lab2 = served
    ctx, pg, errors = opened(b, port, kob, lab, w, h, phone)
    pg.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    line = pg.locator(".lvneed")
    line.wait_for()
    pg.wait_for_selector('.lvneed [data-k="live-more"]')
    pg.wait_for_timeout(300)
    assert ASK in pg.text_content(".lvneed .lvqt")                         # the whole question is there, never cut in the text
    shown = pg.eval_on_selector_all(".lvneed button, .askfoot button", f"bs => bs.filter({VISIBLE}).map(b => b.textContent.trim() || b.getAttribute('title'))")
    assert shown == ["more", "Approve both", "More"], shown                  # one press, one ⋯, and "more" for the question
    q = pg.eval_on_selector(".lvneed .lvqt", "e => ({ lines: Math.round(e.clientHeight / parseFloat(getComputedStyle(e).lineHeight)), cut: e.scrollHeight > e.clientHeight + 1 })")
    assert q["lines"] == 2 and q["cut"], q                                  # two lines, then more
    pg.click('[data-k="live-q-more"]')
    pg.wait_for_selector(".lvneed.qopen")
    full = pg.eval_on_selector(".lvneed .lvqt", "e => e.scrollHeight <= e.clientHeight + 1")
    assert full and pg.text_content('[data-k="live-q-more"]') == "less"
    pg.click('[data-k="live-q-more"]')
    pg.click('.lvneed [data-k="live-more"]')
    items = pg.eval_on_selector_all(".menu button", "bs => bs.map(b => b.textContent.trim())")
    for want in ("Only 1a", "Neither yet", "Go to it", "Add to its task"):
        assert want in items, items
    pg.keyboard.press("Escape")
    # it fits: nothing past the right edge, the page doesn't scroll sideways
    edge = pg.eval_on_selector(".lvneed", "e => Math.max(...[...e.querySelectorAll('*')].map(k => k.getBoundingClientRect().right))")
    assert edge <= w and pg.evaluate("document.documentElement.scrollWidth") <= w, (edge, w)
    assert not errors, errors
    ctx.close()


def test_the_steps_sheet_never_opens_by_itself_and_holds_the_page(served):
    b, port, kob, lab, lab2 = served
    ctx, pg, errors = opened(b, port, kob, lab, 390, 844, phone=True)
    pg.wait_for_timeout(500)
    assert pg.locator(".phscrim").count() == 0 and pg.locator(".side:not(.shut) .panel").count() == 0
    pg.click('[data-k="ph-toc"]')
    pg.wait_for_selector(".phscrim")
    assert pg.evaluate("getComputedStyle(document.documentElement).overflow") == "hidden"
    y0 = pg.evaluate("window.scrollY")
    pg.mouse.move(195, 120)
    pg.mouse.wheel(0, 800)
    pg.wait_for_timeout(300)
    assert pg.evaluate("window.scrollY") == y0                                # the page beneath stays still
    ctx.close()
    # a desktop window narrowed to a phone: the contents beside the notebook shut, not a sheet over it
    ctx, pg, errors = opened(b, port, kob, lab, 1280, 800)
    assert pg.locator(".side:not(.shut) .panel").count() == 1
    pg.set_viewport_size({"width": 390, "height": 844})
    pg.wait_for_timeout(400)
    assert pg.locator(".phscrim").count() == 0 and pg.locator(".side:not(.shut) .panel").count() == 0
    pg.set_viewport_size({"width": 1280, "height": 800})
    pg.wait_for_timeout(400)
    assert pg.locator(".side:not(.shut) .panel").count() == 1               # widened again: back beside it
    assert not errors, errors
    ctx.close()


def test_contents_have_no_bare_numbers_charts_are_ink_and_text_is_readable(served):
    b, port, kob, lab, lab2 = served
    ctx, pg, errors = opened(b, port, kob, lab, 1280, 900)
    pg.wait_for_selector(".toc a.l1", state="attached")
    pg.evaluate("document.querySelectorAll('.toc details').forEach((d) => { d.open = true; })")
    assert pg.locator(".toc .num").count() == 0
    titles = pg.eval_on_selector_all(".toc a.l1", "as => as.map(a => [a.textContent, a.firstElementChild.getBoundingClientRect().width / a.getBoundingClientRect().width])")
    assert titles and all(r > 0.5 for _, r in titles), titles                  # a title has the row, a standing word wraps beside it
    assert not any(t.strip().endswith(("55.93", "74.40")) for t, _ in titles)
    # an agent's two series (bars it asked for; dots, as its numbers differ by under a quarter): ink, never a series colour
    marks = pg.locator("svg.sb-chart .cf-dot")
    marks.first.wait_for(state="attached")
    fills = pg.eval_on_selector_all("svg.sb-chart .cf-dot", "rs => rs.map(r => getComputedStyle(r).fill)")
    ink, bg = pg.evaluate("[getComputedStyle(document.body).color, getComputedStyle(document.body).backgroundColor]")
    s1 = pg.evaluate("(() => { const d = document.createElement('div'); d.style.color = 'var(--s1)'; document.body.append(d); const c = getComputedStyle(d).color; d.remove(); return c; })()")
    assert fills and s1 not in fills, (fills, s1)
    # nothing readable under 13.5px: every element with its own text, in the notebook and its contents
    small = pg.evaluate("""[...document.querySelectorAll('#app *')].filter((e) => [...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim())
        && !e.closest('svg, .av, .vh, [hidden]') && e.getClientRects().length && parseFloat(getComputedStyle(e).fontSize) < 13.5)
        .map((e) => e.className + ': ' + e.textContent.trim().slice(0, 30) + ' ' + getComputedStyle(e).fontSize)""")
    assert not small, small
    charts = pg.evaluate("[...document.querySelectorAll('svg.sb-chart text')].filter((t) => parseFloat(t.getAttribute('font-size') || t.closest('[font-size]')?.getAttribute('font-size')) < 13.5).length")
    assert charts == 0
    assert not errors, errors
    ctx.close()


def test_the_shared_page_draws_an_agents_bars_in_ink():
    blk = SHOW.validate([BARS])[0]
    svg = readonly.show_chart(blk)
    assert "var(--s1)" not in svg and "var(--s2)" not in svg and "fill:var(--ink)" in svg and "fill:var(--bg)" in svg
    assert "font-size=11" not in svg and "font-size='11'" not in svg
    line = readonly.show_chart(SHOW.validate([{"type": "chart", "kind": "line", "series": [{"name": "a", "points": [1, 2, 3]}, {"name": "b", "points": [2, 3, 4]}]}])[0])
    assert "stroke-dasharray='6 4'" in line                                   # the second line is told apart by its dashes


@pytest.mark.parametrize("w,h,phone", [(1280, 760, False), (390, 844, True)])
def test_a_question_to_start_a_waiting_run_is_one_thing_to_decide(served, w, h, phone):
    b, port, kob, lab, lab2 = served
    ctx, pg, errors = opened(b, port, kob, lab2, w, h, phone)
    pg.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    pg.wait_for_selector(".lvneed .lvqt")
    pg.wait_for_timeout(300)
    words = pg.text_content(".lvneed .lvqt")
    assert RUN_ASK in words and "claudebob asks you" in words and "Same-width check" in words, words
    main = pg.eval_on_selector_all(".lvneed .lvacts button", f"bs => bs.filter({VISIBLE}).map(b => b.textContent.trim() || b.getAttribute('title'))")
    # the run's own press leads: its test first, as a run that measures the question with no idea (a drafted test)
    assert main[0] in ("Check its test", "Lock the idea and run") and main[-1] == "More", main
    pg.click('.lvneed [data-k="live-more"]')
    items = pg.eval_on_selector_all(".menu button", "bs => bs.map(b => b.textContent.trim())")
    assert "Start it" not in items and "Not now" not in items, items                    # the run's choices, not the question's too
    pg.keyboard.press("Escape")
    if not phone:                                                                         # Waits on you: one thing, not two
        got = pg.evaluate("lab => fetch('/me/needs', { headers: { Authorization: 'Bearer ' + localStorage.getItem('relay_key') } }).then(r => r.json())", lab2)
        assert got["by_lab"][lab2] == 1, got                                             # the count the sidebar and the tab show
        pg.wait_for_selector(".toc a.l1", state="attached")
        pg.evaluate("document.querySelectorAll('.toc details').forEach((d) => { d.open = true; })")
        asks = pg.eval_on_selector_all(".toc a.l1", "as => as.map(a => a.textContent)")
        assert not any("asks you" in a for a in asks), asks
    ctx.close()
    assert not errors, errors
