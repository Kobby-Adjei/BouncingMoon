"""An agent asked "show me how layer 6 looks in both models" shows pictures in its cell: a run's own picture (one of the
notebook's files, fetched with the key), a heatmap and a scatter the app draws from numbers, each with a hover that says
the value, and words a screen reader reads. In Chrome, against a hub served here."""
import random
import re
import socket
import struct
import tempfile
import threading
import time
import zlib

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient

from relay.experiments import ExperimentIn
from relay.hub import create_app
from relay.tests.test_show import heat, scat

H = lambda t: {"Authorization": f"Bearer {t}"}


def layer_png(w=960, h=260) -> bytes:
    """Three panels of grey stripes, as a run's matplotlib figure of a layer's weights would look."""
    rnd = random.Random(6)
    cols = [rnd.random() for _ in range(40)]
    rows = []
    for y in range(h):
        row = bytearray()
        for x in range(w):
            panel, px = divmod(x, w // 3)
            inside = 20 <= px < w // 3 - 20 and 10 <= y < h - 10
            k = (px // 8 + (panel * 7 if panel == 1 else 0)) % 40
            v = 250 if not inside else int(240 - 200 * cols[k] * (0.85 + 0.15 * ((y // 8 + k) % 3) / 2))
            row.append(v)
        rows.append(b"\0" + bytes(row))
    chunk = lambda k, d: struct.pack(">I", len(d)) + k + d + struct.pack(">I", zlib.crc32(k + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b""))


def build(blocks=None):
    """A hub with a notebook whose agent showed all three pictures on its task. -> app, person's key, lab, task."""
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token="adm", hosted_workers=False, file_threads=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H("adm"), json={"handle": "kobby"}).json()["token"]
    bob = c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"]
    lab = c.post("/labs", headers=H(kob), json={"name": "Shared inner structure", "question": "Do two models trained apart store words the same way?",
                                               "members": [{"handle": "claudebob", "role": "lead"}]}).json()["id"]
    n = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Show me how layer 6 looks in both models."}).json()["task"]["id"]
    app.state.tasks.start("claudebob", n)
    run = app.state.experiments.propose("claudebob", ExperimentIn(lab=lab, title="Line up layer 6 of two Pythia-160M models",
                                                                  code="print(1)", minutes=5, task=n))["id"]
    art = c.post("/artifacts", params={"name": "layer6.png", "mime": "image/png"}, content=layer_png(), headers=H(kob)).json()["id"]
    c.post(f"/labs/{lab}/files", headers=H(kob), json={"artifact": art})
    with app.state.store.tx() as db:                  # read already, as the file worker would have
        mid = db.execute("SELECT f.file FROM lab_files f WHERE f.lab=?", (lab,)).fetchone()[0]
        db.execute("UPDATE media SET status='ready', stage=NULL, kind='image', mime='image/png' WHERE id=?", (mid,))
        db.execute("UPDATE artifacts SET mime='image/png' WHERE id=(SELECT artifact FROM media WHERE id=?)", (mid,))
        db.execute("UPDATE lab_files SET at=at-120, run=? WHERE file=?", (run, mid))     # what that run saved under out/
    app.state.show.show("claudebob", n, blocks or [
        {"type": "picture", "file": "out/layer6.png", "title": "Layer 6 before and after reordering"},
        heat(), {**scat(), "x_label": "first direction", "y_label": "second direction"}])
    return app, kob, lab, n


def serve(app):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    return server, port


def hover_tip(pg, box, mark):
    """Hover a mark until its block's tooltip shows (a live refresh may draw the cell again under the pointer)."""
    for _ in range(20):
        pg.mouse.move(0, 0)
        mark().hover()
        try:
            box.locator(".sb-tip").wait_for(state="visible", timeout=2000)
            return box.locator(".sb-tip")
        except Exception:
            continue
    raise AssertionError("no tooltip on hover")


def test_pictures_draw_in_the_cell_with_a_hover_and_words_for_screen_readers():
    app, kob, lab, n = build()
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
            pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
            pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
            pg.reload(wait_until="load")
            # the run's picture: fetched with the key into an <img>, its links live, where it came from under it
            pg.locator(".sb-picture img").wait_for(state="attached", timeout=60000)    # a busy machine (the suite at -n 6) is slow
            for _ in range(100):                      # (the app's CSP has no eval, so no wait_for_function)
                if pg.locator(".sb-picture img").evaluate("i => i.complete && i.naturalWidth > 0"):
                    break
                pg.wait_for_timeout(100)
            assert pg.locator(".sb-picture img").evaluate("i => i.naturalWidth") == 960
            pic = pg.locator(".sb-picture")
            assert pic.locator("a", has_text="Open full size").get_attribute("href").startswith("blob:")
            assert pic.locator("a", has_text="Download").get_attribute("download") == "layer6.png"
            cap = pic.locator(".sb-cap").last.text_content()           # made 2 minutes before (more on a slow machine)
            assert re.fullmatch(r"From the run “Line up layer 6 of two Pythia-160M models” · its file layer6\.png · made [2-9]m ago", cap), cap
            # the heatmap: two grids of 10 x 24 squares on one grey ramp; a hover names the square and both values
            hm = pg.locator(".sb-heatbox")
            assert hm.locator("svg.sb-heat").count() == 2 and hm.locator("rect[data-tip]").count() == 480
            assert "10 rows by 24 columns" in hm.get_attribute("aria-label") and hm.locator("table.vh tr").count() == 11
            tip = hover_tip(pg, hm, lambda: hm.locator("svg.sb-heat").first.locator("rect[data-tip]").nth(8))
            assert tip.text_content().startswith("column 9 · “w0” · Model A (seed 1) ") and "Model B (seed 2)" in tip.text_content()
            fills = set(pg.eval_on_selector_all(".sb-heat rect[data-tip]", "rs => rs.map(r => getComputedStyle(r).fill)"))
            assert {"color(srgb 0.952941 0.956863 0.964706)", "color(srgb 0.121569 0.137255 0.156863)"} <= fills, sorted(fills)[:5]     # #F3F4F6 to #1F2328: one grey ramp
            # the scatter: a dot and a ring per word joined by a line, a hover with both places, a Before / After switch
            sc = pg.locator(".sb-scatterbox")
            assert sc.locator("g.sb-hit").count() == 14 and sc.locator("svg.sb-scatter line").count() >= 14
            tip = hover_tip(pg, sc, lambda: sc.locator("g.sb-hit").first)
            assert tip.text_content() == "“word0” · Model A (0, 0) · Model B, reordered (0.02, -0.02)", tip.text_content()
            after = sc.locator("table.vh").text_content()
            sc.locator("button", has_text="Before").click(no_wait_after=True)
            assert sc.locator("button", has_text="Before").get_attribute("aria-pressed") == "true"
            assert sc.locator("table.vh").text_content() != after and sc.locator("g.sb-hit").count() == 14
            assert "each in Model A (filled dot) and Model B, reordered (ring)" in sc.get_attribute("aria-label")
            assert not errors, errors
            b.close()
    finally:
        server.should_exit = True
