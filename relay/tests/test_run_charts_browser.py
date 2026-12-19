"""In Chrome, against a hub served here: a code run that printed METRIC lines for three metrics shows two of its charts
under its numbers, side by side, and the third one press away. Every chart is the app's own chart, drawn from the
numbers the hub recorded."""
import os

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
pytest.importorskip("uvicorn")

from relay.tests.test_hypotheses import board, give  # noqa: F401  (board is a fixture)
from relay.tests.test_lineage import agent, code_run
from relay.tests.test_notebook import cloud
from relay.tests.test_show_pictures_browser import serve

CODE = "\n".join(
    f"print('METRIC name={m} value={v + d * s:.3f} seed={s} arm={a}')"
    for m, v in (("ece", 0.17), ("acc", 0.71), ("loss", 1.9)) for a, d in (("smooth", 0.004), ("anneal", -0.003)) for s in range(5))


def test_a_runs_metric_lines_are_charted_on_its_cell(board):
    c, app, kobby, labx = board
    cloud(c, app, kobby, labx)
    t = give(app, labx["id"], "claude", "Measure it.")
    cr = code_run(agent(app, labx, "claude", "run_code", {"code": CODE}, t))
    server, port = serve(app)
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
            pg.evaluate("k => localStorage.setItem('relay_key', k)", kobby)
            pg.goto(f"http://127.0.0.1:{port}/app#n/{labx['id']}")
            pg.reload(wait_until="load")
            box = pg.locator(f"[data-k='rcharts-r{cr.split(':')[1]}']")
            box.wait_for(state="visible", timeout=60000)
            assert box.locator("svg.sb-chart").count() == 2
            assert box.locator("svg.sb-chart circle").count() == 20                # a dot per arm and seed, two metrics
            labels = [x.get_attribute("aria-label") for x in box.locator("svg.sb-chart").all()]
            assert labels[0].startswith("ece. ") and labels[1].startswith("acc. ")
            r = [x.bounding_box() for x in box.locator("svg.sb-chart").all()]
            assert abs(r[0]["y"] - r[1]["y"]) < 2 and r[1]["x"] > r[0]["x"] + r[0]["width"]     # side by side, across the cell
            more = pg.locator(f"[data-k='rcharts-r{cr.split(':')[1]}-more']")
            assert more.text_content() == "1 more chart"
            if os.environ.get("RUN_CHARTS_SHOT"):
                pg.locator(f"[data-k='runres-r{cr.split(':')[1]}']").screenshot(path=os.environ["RUN_CHARTS_SHOT"])
            more.click()
            box.locator("svg.sb-chart").nth(2).wait_for(state="visible")
            assert pg.locator(f"[data-k='rcharts-r{cr.split(':')[1]}-more']").text_content() == "Fewer charts"
            assert not errors, errors
            b.close()
    finally:
        server.should_exit = True
