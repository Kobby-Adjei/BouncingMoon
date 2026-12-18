"""A result that held up moves once, in Chrome, against a hub served here (Dec 18): when the second opinion lands and the
hub says the idea held up, its checks tick in, its number counts up and the Held up stamp lands; a new best brings the
moon. Never for a result that was already held up when the page loaded, never with reduced motion, never with View ›
Celebrations off; the stamp and the number are there all the same."""
import re

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
pytest.importorskip("uvicorn")

from relay.tests.test_hosted import H
from relay.tests.test_hypotheses import board, give  # noqa: F401  (board is a fixture)
from relay.tests.test_notebook import cloud, metric_code
from relay.tests.test_report_browser import chrome, serve, until  # noqa: F401  (chrome is a fixture)

RECORD = "window.__moments = []; document.addEventListener('bm:moment', (e) => window.__moments.push(e.detail));"


def ran(c, app, kobby, labx, row, text, base, new):
    """An idea with a locked test and its run in, waiting on its second opinion: (its id, the run's task)."""
    h = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": text, "metric": "ece", "arm": "anneal", "baseline": "smooth",
                                                                        "higher": False, "seeds": 5}).json()
    n = give(app, labx["id"], "claude", "Run it with 5 seeds per arm.", hypothesis=h["id"])
    out = app.state.cloud.run_code("claude", row, n, metric_code(base, new))
    ev = re.search(r"ev_[0-9a-f]{10}", out).group()
    app.state.cloud.close(n)
    app.state.tasks.finish("claude", n, "Annealing lowered ECE on every seed.", [], finding="supports",
                           claims=[{"text": "anneal beats smooth", "kind": "run", "evidence": ev, "quote": "done"}])
    with app.state.store.ro() as cx:
        run = cx.execute("SELECT id FROM code_runs WHERE task=? ORDER BY id DESC LIMIT 1", (n,)).fetchone()["id"]
    return h["id"], n, run


def checked(app, labx, n, run):
    """Another company's agent opens the run and says it holds: the idea held up."""
    k = give(app, labx["id"], "gpt", "Check the run.", checks=n)
    app.state.hosted.call("gpt", {"id": labx["id"], "thread": labx["thread"], "head": "kobby"}, "experiment_status", {"id": f"code_run:{run}", "task": k}, k)
    app.state.tasks.finish("gpt", k, "Opened the run: the numbers are its own.", [], "holds")


def into_view(pg, hid):
    until(pg, f"!!document.querySelector('[data-k=\"vstatus-{hid}\"]')", 400)
    pg.evaluate(f"document.querySelector('[data-k=\"vstatus-{hid}\"]').closest('section').scrollIntoView({{block: 'center', behavior: 'instant'}})")


def lands(pg, hid):
    """The hub's word reaches the page on its own (the notebook follows its changes), and the stamp is drawn."""
    until(pg, f"!!document.querySelector('[data-k=\"vstamp-{hid}\"]')", 400)
    pg.evaluate(f"document.querySelector('[data-k=\"vstamp-{hid}\"]').closest('section').scrollIntoView({{block: 'center', behavior: 'instant'}})")


def test_a_held_up_result_moves_once_as_it_arrives_and_a_new_best_brings_the_moon(board, chrome):
    c, app, kobby, labx = board
    row = cloud(c, app, kobby, labx)
    h1, n1, r1 = ran(c, app, kobby, labx, row, "Annealing lowers calibration error", [0.171, 0.166, 0.178, 0.169, 0.174], [0.148, 0.143, 0.151, 0.146, 0.149])
    server, thread, port = serve(app)
    try:
        pg = chrome.new_page(viewport={"width": 1440, "height": 900})
        pg.set_default_timeout(20000)
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.add_init_script(RECORD)
        pg.goto(f"http://127.0.0.1:{port}/app")
        pg.evaluate("k => localStorage.setItem('relay_key', k)", kobby)
        pg.goto(f"http://127.0.0.1:{port}/app#n/{labx['id']}")
        pg.reload(wait_until="load")
        into_view(pg, h1)
        assert not pg.query_selector(f'[data-k="vstamp-{h1}"]')                 # being tested: no stamp, nothing moves
        checked(app, labx, n1, r1)
        lands(pg, h1)
        until(pg, "window.__moments.length === 1")
        got = pg.evaluate("window.__moments[0]")
        assert got["idea"] == h1 and got["kinds"] == ["checks", "count", "stamp"], got    # its metric's first: no moon
        pg.wait_for_timeout(3500)
        assert pg.text_content(f'[data-k="vhead-{h1}"] .vbig') == "0.1474"              # counted up to the hub's own number
        assert "was 0.1716" in pg.text_content(f'[data-k="vhead-{h1}"] .vscale')

        pg.reload(wait_until="load")                                                    # seen: a page load never moves it again
        into_view(pg, h1)
        pg.wait_for_selector(f'[data-k="vstamp-{h1}"]')
        pg.wait_for_timeout(1200)
        assert pg.evaluate("window.__moments") == []

        h2, n2, r2 = ran(c, app, kobby, labx, row, "Annealing longer lowers it further", [0.171, 0.166, 0.178, 0.169, 0.174], [0.121, 0.118, 0.125, 0.12, 0.122])
        into_view(pg, h2)
        checked(app, labx, n2, r2)
        lands(pg, h2)
        until(pg, "window.__moments.length === 1")
        assert pg.evaluate("window.__moments[0]") == {"idea": h2, "kinds": ["checks", "count", "stamp", "moon"]}   # better than every earlier one
        until(pg, "!!document.querySelector('.vmoon')")
        pg.wait_for_timeout(7500)
        assert not pg.query_selector(".vmoon")                                         # it lands, glows once and goes

        h3, n3, r3 = ran(c, app, kobby, labx, row, "A slower anneal also helps", [0.171, 0.166, 0.178, 0.169, 0.174], [0.150, 0.146, 0.152, 0.148, 0.151])
        into_view(pg, h3)
        checked(app, labx, n3, r3)
        lands(pg, h3)
        until(pg, "window.__moments.length === 2")
        assert pg.evaluate("window.__moments[1]")["kinds"] == ["checks", "count", "stamp"]   # held up, not a new best: no moon
        pg.wait_for_timeout(3500)

        pg.emulate_media(reduced_motion="reduce")                                        # reduced motion: the state, still
        h4, n4, r4 = ran(c, app, kobby, labx, row, "A warm restart helps", [0.171, 0.166, 0.178, 0.169, 0.174], [0.110, 0.108, 0.112, 0.109, 0.111])
        into_view(pg, h4)
        checked(app, labx, n4, r4)
        lands(pg, h4)
        pg.wait_for_timeout(1500)
        assert pg.evaluate("window.__moments.length") == 2 and pg.text_content(f'[data-k="vhead-{h4}"] .vbig') == "0.1100"
        assert h4 in pg.evaluate(f"JSON.parse(localStorage.getItem('bm_seen_held_{labx['id']}'))")   # seen, so it never moves later

        pg.emulate_media(reduced_motion="no-preference")                                 # View › Celebrations off
        pg.click('[data-k="m-View"]')
        pg.locator(".menu[role=menu] button", has_text="Celebrations").click()
        assert pg.evaluate("localStorage.getItem('bm_celebrate')") == "off"
        h5, n5, r5 = ran(c, app, kobby, labx, row, "Label smoothing helps", [0.171, 0.166, 0.178, 0.169, 0.174], [0.100, 0.098, 0.102, 0.099, 0.101])
        into_view(pg, h5)
        checked(app, labx, n5, r5)
        lands(pg, h5)
        pg.wait_for_timeout(1500)
        assert pg.evaluate("window.__moments.length") == 2
        assert not errors, errors
    finally:
        server.should_exit = True
        thread.join(10)
