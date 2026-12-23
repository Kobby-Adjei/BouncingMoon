"""In Chrome, against a hub served here: each chart is drawn in the form its numbers pick (relay/chartform.py). A metric
that printed the same number in every run is one line, not a chart. Two arms with seeds say the difference of their
means above the chart and mark it on it. A long name is never cut. The chart's ⋯ switches it to a table, and the choice
is still there after a reload. An experiment whose task's run cell already charts a metric links to that chart instead
of drawing it again. The numbers are the shapes the Surgical skill transfer and Shared inner structure notebooks had."""
import tempfile

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient

from relay.experiments import ExperimentIn
from relay.hub import create_app
from relay.tests.test_hosted import ADMIN, H, SCRIPT, FakeChat, setup, until
from relay.tests.test_hypotheses import give
from relay.tests.test_lineage import agent, code_run
from relay.tests.test_notebook import cloud
from relay.tests.test_show_pictures_browser import serve

PYTHIA = [1.104, 0.934, 0.912, 0.772, 0.6415]
QWEN = [0.671, 0.578, 0.545, 0.478, 0.399]
LONG = "qwen2.5-coder-0.5b through a same-width adapter, 350 steps"


def metric_lines(name, arms):
    return "\n".join(f"print('METRIC name={name} value={v} seed={s} arm={a}')" for a, vs in arms for s, v in enumerate(vs))


def scene(data_dir):
    """A lab with: an experiment and a run of the same task, both measuring bits_per_byte_python on two arms x 5 seeds;
    a plug check run whose two metrics never changed; a same-width run three arms apart by under 1%; and an agent's
    charts (bars over three names, a long one among them, and a line over steps). -> app, key, lab, cells."""
    SCRIPT.clear()
    app = create_app(data_dir=data_dir, admin_token=ADMIN, file_threads=False, hosted_workers=False,
                     hosted_chats={p: FakeChat for p in ("claude", "openai", "gemini", "grok")},
                     cloud_box=__import__("relay.sandbox", fromlist=["LocalBox"]).LocalBox)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    labx = setup(c, kobby)
    cloud(c, app, kobby, labx)
    bpb = metric_lines("bits_per_byte_python", [("pythia-160m", PYTHIA), ("qwen2.5-coder-0.5b", QWEN)])
    t1 = give(app, labx["id"], "claude", "Score both models before surgery.")
    app.state.tasks.start("claude", t1)
    ex = app.state.experiments.propose("claude", ExperimentIn(lab=labx["id"], title="Before-surgery scores", code=bpb, minutes=2, task=t1))
    c.post(f"/experiments/{ex['id']}/approve", headers=H(kobby), json={})
    until(lambda: c.get(f"/experiments/{ex['id']}", headers=H(kobby)).json()["status"] == "done", 20)
    r1 = code_run(agent(app, labx, "claude", "run_code", {"code": bpb}, t1))
    plug = "\n".join([f"print('METRIC name=plug_bpc value=0.9219 seed={s} arm=v{a}')" for a in range(8) for s in range(5)]
                     + [f"print('METRIC name=plug_loss value={2.06648 if a == 7 and s == 4 else 2.06642} seed={s} arm=v{a}')" for a in range(8) for s in range(5)])
    t2 = give(app, labx["id"], "claude", "Run the plug check.")
    r2 = code_run(agent(app, labx, "claude", "run_code", {"code": plug}, t2))
    eqw = metric_lines("code_loss", [("qwen", [2.0408, 2.0386, 2.0384, 2.0377, 2.0373]), ("random version", [2.0467, 2.0453, 2.0450, 2.0447, 2.0445]),
                                     ("own", [2.0422, 2.0400, 2.0397, 2.0387, 2.0383])])
    t3 = give(app, labx["id"], "claude", "Same-width translators.")
    r3 = code_run(agent(app, labx, "claude", "run_code", {"code": eqw}, t3))
    t4 = give(app, labx["id"], "claude", "Show the translate-only check.")
    app.state.tasks.start("claude", t4)
    app.state.show.show("claude", t4, [
        {"type": "chart", "kind": "bar", "title": "Translate-only: how much worse than untouched Pythia (lower is better)", "y_label": "extra error",
         "series": [{"points": [["Qwen", 0.058], ["Own copy", 0.074], ["Random", 0.226], [LONG, 0.131]]}]},
        {"type": "chart", "kind": "line", "title": "Code loss over training steps", "x_label": "step",
         "series": [{"points": [[0, 2.31], [50, 2.19], [100, 2.12], [150, 2.08], [200, 2.06], [250, 2.05], [300, 2.045], [350, 2.042]]}]}])
    with app.state.store.ro() as cx:
        sid = cx.execute("SELECT id FROM task_shows WHERE task=?", (t4,)).fetchone()[0]
    return app, kobby, labx, {"ex": ex["id"], "run": r1, "plug": r2, "eqw": r3, "show": sid, "t4": t4}


def test_each_chart_is_drawn_in_the_form_its_numbers_pick():
    app, kobby, labx, at = scene(tempfile.mkdtemp())
    nbk = TestClient(app).get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()
    cells = {x["ref"]: x for x in nbk["cells"] if x["kind"] in ("run", "experiment")}
    ex, run = cells[at["ex"]], cells[at["run"]]
    assert "charts" not in ex and ex["chart_in"] == [{"metric": "bits per byte python", "cell": run["id"], "ref": at["run"]}]     # once, in the run
    assert [b["form"]["rule"] for b in run["charts"]] == ["arms"]
    server, port = serve(app)
    try:
        with sync_api.sync_playwright() as p:
            try:
                b = p.chromium.launch(channel="chrome")
            except Exception as e:
                if "is not found" not in str(e):
                    raise
                pytest.skip(f"no Chrome: {e}")
            pg = b.new_page(viewport={"width": 1440, "height": 1000})
            pg.set_default_timeout(20000)
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(f"http://127.0.0.1:{port}/app")
            pg.evaluate("k => localStorage.setItem('relay_key', k)", kobby)
            pg.goto(f"http://127.0.0.1:{port}/app#n/{labx['id']}")
            pg.reload(wait_until="load")
            # flat numbers: one line each, no chart
            plug = pg.locator(f"[data-k='chart-{at['plug']}:plug_bpc']")
            plug.wait_for(state="visible", timeout=60000)
            assert plug.locator("svg.sb-chart").count() == 0
            assert " ".join(plug.inner_text().split()).startswith("plug bpc 0.9219 same in all 40 runs")
            loss = pg.locator(f"[data-k='chart-{at['plug']}:plug_loss']")
            assert "2.066 same in all 40 runs · 2.06642 to 2.06648 before rounding" in " ".join(loss.inner_text().split())
            # two arms with seeds: the difference said above and marked between them
            bpb = pg.locator(f"[data-k='chart-{at['run']}:bits_per_byte_python']")
            say = " ".join(bpb.locator(".cf-say").inner_text().split())
            assert say == "qwen2.5-coder-0.5b is lower by 0.3385 · mean of 5 seeds each", say
            assert bpb.locator("svg .cf-mean").count() == 2 and bpb.locator("svg .cf-diff").count() == 1
            assert bpb.locator("svg text.cf-v", has_text="−0.3385").count() == 1
            assert bpb.locator("svg circle.cf-dot").count() == 10
            # the experiment links to the run's chart instead of drawing it again
            el = pg.locator(f"[data-k='chart-in-{ex['id']}']")
            assert "Its chart is in the run" in el.inner_text()
            assert pg.locator(f"#c-{ex['id']} svg.sb-chart").count() == 0
            # under a 1% spread: no bars offered, and the axis counts up from a printed base
            eqw = pg.locator(f"[data-k='chart-{at['eqw']}:code_loss']")
            assert eqw.locator("svg text.cf-base").count() == 1 and eqw.locator("svg .cf-tick text", has_text="+").count() >= 2
            assert eqw.locator(".cf-cap").inner_text().startswith("The axis counts up from 2.03")
            # an agent's bars: largest first, every name whole (a long one wraps, never cut)
            bars = pg.locator(f"[data-k='chart-{at['show']}:0']")
            names = [t.text_content() for t in bars.locator("svg text.cf-name").all()]
            assert " ".join(names).replace("- ", "-") .startswith("Random") and "…" not in "".join(names)
            assert " ".join(names).split(" Own copy")[0].endswith("350 steps"), names     # the long name, whole, before Own copy
            title = bars.locator(".cf-title")
            assert title.inner_text() == "Translate-only: how much worse than untouched Pythia (lower is better)"
            tb, sb = title.bounding_box(), bars.bounding_box()
            assert tb["x"] + tb["width"] <= sb["x"] + sb["width"] + 1
            # its ⓘ says which rule picked it; a hover on a bar says its value
            assert "one value per name" in bars.locator(".cf-info").get_attribute("aria-label")
            bars.locator("svg path.cf-bar").first.hover()
            pg.wait_for_function("k => !document.querySelector(`[data-k='${k}'] .cf-tip`).hidden", arg=f"chart-{at['show']}:0")
            assert bars.locator(".cf-tip").inner_text() == "Random: 0.226 extra error"
            # the line: a crosshair over the nearest step
            line = pg.locator(f"[data-k='chart-{at['show']}:1']")
            line.scroll_into_view_if_needed()
            box = line.locator("svg rect.cf-pad").bounding_box()
            pg.mouse.move(box["x"] + 3, box["y"] + box["height"] / 2)
            assert line.locator("svg .cf-xhair").get_attribute("visibility") == "visible"
            assert line.locator(".cf-tip").inner_text() == "step 0: 2.31"
            # the ⓘ says the same words the hub's rules give (the notebook's read leaves them out; the app says them)
            from relay.chartform import pick
            whys = [(f"{c['ref']}:{x['metric']}", x) for c in cells.values() for x in c.get("charts") or [] if x["form"]["rule"] != "flat"]
            whys += [(f"{at['show']}:{i}", x) for c in nbk["cells"] if c.get("task") == at["t4"] for sh in c.get("shows") or [] for i, x in enumerate(sh["blocks"])]
            assert len(whys) == 4 and all("why" not in x["form"] for _, x in whys)
            for k, x in whys:
                assert pg.locator(f"[data-k='chart-why-{k}']").get_attribute("aria-label") == pick(x)["why"], k
            # ⋯ lists what fits, the current one ticked; Table switches, and stays after a reload
            more = pg.locator(f"[data-k='chart-more-{at['eqw']}:code_loss']")
            more.click()
            items = pg.locator(".menu [role=menuitemradio]")
            assert [x.inner_text().strip() for x in items.all()] == ["Dots", "Table"]       # no bars under a 1% spread, no line over arms
            assert pg.locator(".menu [role=menuitemradio][aria-checked=true]").inner_text().strip() == "Dots"
            pg.locator(".menu [role=menuitemradio]", has_text="Table").click()
            eqw.locator("table.cf-table").wait_for(state="visible")
            assert eqw.locator("svg.sb-chart").count() == 0
            pg.reload(wait_until="load")
            eqw = pg.locator(f"[data-k='chart-{at['eqw']}:code_loss']")
            eqw.locator("table.cf-table").wait_for(state="visible", timeout=60000)
            assert eqw.get_attribute("data-form") == "table"
            assert "mean" in eqw.locator(".cf-info").get_attribute("aria-label").lower()
            # nothing readable under 13.5px, and no page-wide sideways scroll
            small = pg.evaluate("[...document.querySelectorAll('.cf text, .cf-flat *, .cf p')].filter((e) => parseFloat(getComputedStyle(e).fontSize) < 13.5).length")
            assert small == 0
            assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert not errors, errors
            b.close()
    finally:
        server.should_exit = True


def test_the_shared_pages_charts_keep_their_text_at_13_5px_on_a_phone():
    """Codex on #311: the shared page drew each chart 560 wide and let the browser shrink it, so on a 320px phone its
    text read near 7.7px while getComputedStyle still said 13.5px. The size that counts is the drawn one: the font size
    times how much the SVG was scaled. A narrow screen scrolls the chart inside its own box, never the page."""
    app, kobby, labx, at = scene(tempfile.mkdtemp())
    c = TestClient(app)
    url = c.post(f"/labs/{labx['id']}/share", headers=H(kobby)).json()["url"]
    path = "/l/" + url.rsplit("/l/", 1)[1]
    server, port = serve(app)
    try:
        with sync_api.sync_playwright() as p:
            try:
                b = p.chromium.launch(channel="chrome")
            except Exception as e:
                if "is not found" not in str(e):
                    raise
                pytest.skip(f"no Chrome: {e}")
            for width in (320, 390):
                pg = b.new_page(viewport={"width": width, "height": 800})
                pg.goto(f"http://127.0.0.1:{port}{path}", wait_until="load")
                n = pg.evaluate("document.querySelectorAll('.cf-fig svg.plot').length")
                assert n >= 4, n                                       # the run's charts and the agent's bars and line
                small = pg.evaluate("""[...document.querySelectorAll('.cf-fig svg.plot')].flatMap((svg) => {
                    const scale = svg.getBoundingClientRect().width / svg.viewBox.baseVal.width;
                    return [...svg.querySelectorAll('text')].map((t) => parseFloat(getComputedStyle(t).fontSize) * scale)
                      .filter((px) => px < 13.5 - 0.01); })""")
                assert small == [], (width, small[:5])
                assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
                pg.close()
            b.close()
    finally:
        server.should_exit = True


def test_a_chart_with_a_baseline_draws_each_arm_as_its_difference_from_it():
    """Dec 22: five arms of code perplexity as bars from 0 all looked alike, and a reader took the tallest for the best.
    With its baseline and which way is better named, the chart says how many beat it and draws each arm's gap."""
    from relay.tests.test_chart_forms import SURGERY
    SCRIPT.clear()
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token=ADMIN, file_threads=False, hosted_workers=False,
                     hosted_chats={p: FakeChat for p in ("claude", "openai", "gemini", "grok")})
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    labx = setup(c, kobby)
    t = give(app, labx["id"], "claude", "Show the four arms against untouched Pythia.")
    app.state.tasks.start("claude", t)
    app.state.show.show("claude", t, [{"type": "chart", "kind": "bar", "title": "Code perplexity after surgery", "baseline": "untouched Pythia",
                                       "better": "lower", "series": [{"points": SURGERY}]}])
    with app.state.store.ro() as cx:
        sid = cx.execute("SELECT id FROM task_shows WHERE task=?", (t,)).fetchone()[0]
    server, port = serve(app)
    try:
        with sync_api.sync_playwright() as p:
            try:
                b = p.chromium.launch(channel="chrome")
            except Exception as e:
                if "is not found" not in str(e):
                    raise
                pytest.skip(f"no Chrome: {e}")
            pg = b.new_page(viewport={"width": 1440, "height": 1000})
            pg.set_default_timeout(20000)
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(f"http://127.0.0.1:{port}/app")
            pg.evaluate("k => localStorage.setItem('relay_key', k)", kobby)
            pg.goto(f"http://127.0.0.1:{port}/app#n/{labx['id']}")
            pg.reload(wait_until="load")
            ch = pg.locator(f"[data-k='chart-{sid}:0']")
            ch.wait_for(state="visible", timeout=60000)
            pg.wait_for_timeout(800)                                                     # the notebook's first redraws settle
            ch.scroll_into_view_if_needed()
            assert ch.get_attribute("data-form") == "versus"
            say = " ".join(ch.locator(".cf-say").inner_text().split())
            assert say == "None of the 4 beat untouched Pythia on average. · lower is better, bars to the right are worse", say
            names = [t.text_content() for t in ch.locator("svg text.cf-name").all()]
            assert names == ["3 neighbouring layers", "1 layer", "3 scattered layers", "3 random layers"]
            assert [t.text_content() for t in ch.locator("svg text.cf-v").all()] == ["+0.017", "+0.025", "+0.068", "+0.119"]
            assert ch.locator("svg .cf-zero").count() == 1 and ch.locator("svg text", has_text="untouched Pythia, 9.546").count() == 1
            widths = [x.bounding_box()["width"] for x in ch.locator("svg path.cf-vbar").all()]
            assert widths == sorted(widths) and widths[-1] > 6 * widths[0]               # the gaps, not the values, set the lengths
            ch.locator("svg path.cf-vbar").first.hover()
            pg.wait_for_function("k => !document.querySelector(`[data-k='${k}'] .cf-tip`).hidden", arg=f"chart-{sid}:0")
            assert ch.locator(".cf-tip").inner_text() == "3 neighbouring layers: 9.563 against 9.546 for untouched Pythia, means of their seeds"
            assert "the chart names it as the baseline" in ch.locator(".cf-info").get_attribute("aria-label")
            ch.locator(".cf-more").click()                                               # the ⋯ still has the dots and the table
            items = [x.inner_text().strip() for x in pg.locator(".menu button").all()]
            assert items[:3] == ["Differences", "Dots", "Table"], items
            pg.keyboard.press("Escape")
            import os
            if os.environ.get("BM_SHOT"):                                                # a picture for the PR, light and dark
                for theme in ("light", "dark"):
                    pg.evaluate("t => localStorage.setItem('bm_theme', t)", theme)
                    pg.reload(wait_until="load")
                    ch.wait_for(state="visible", timeout=60000)
                    pg.wait_for_timeout(800)
                    ch.scroll_into_view_if_needed()
                    ch.screenshot(path=f"{os.environ['BM_SHOT']}-{theme}.png")
            assert not errors, errors
            b.close()
    finally:
        server.should_exit = True
