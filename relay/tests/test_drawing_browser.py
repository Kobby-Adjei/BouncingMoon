"""An agent asked "show me how the reordering lines up the two models; animate it" writes a drawing. In Chrome, against a
hub served here: the drawing draws and plays in its cell, sized to its content, and it is sealed. From inside the frame a
fetch to the hub fails, there are no cookies or storage, the page around it can't be reached, and nothing it tries
(a picture, a fetch, moving itself or the page) reaches another address."""
import base64
import http.server
import socketserver
import threading

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
pytest.importorskip("uvicorn")

from relay import drawing as D
from relay.tests.test_drawing import LINE_UP
from relay.tests.test_show_pictures_browser import serve

import tempfile

from fastapi.testclient import TestClient

from relay.experiments import ExperimentIn
from relay.hub import create_app

H = lambda t: {"Authorization": f"Bearer {t}"}


def build():
    """A notebook whose agent drew the reordering on its task. -> app, the person's key, lab, task."""
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token="adm", hosted_workers=False, file_threads=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H("adm"), json={"handle": "kobby"}).json()["token"]
    c.post("/agents", headers=H(kob), json={"handle": "claudebob"})
    lab = c.post("/labs", headers=H(kob), json={"name": "Shared inner structure", "question": "Do two models trained apart store words the same way?",
                                               "members": [{"handle": "claudebob", "role": "lead"}]}).json()["id"]
    n = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Show me how the reordering lines up the two models. Animate it."}).json()["task"]["id"]
    app.state.tasks.start("claudebob", n)
    run = app.state.experiments.propose("claudebob", ExperimentIn(lab=lab, title="Line up layer 6", code="print(1)", minutes=5, task=n))["id"]
    app.state.show.show("claudebob", n, [{"type": "drawing", "title": "Lining up layer 6: model B's parts slide into model A's order",
                                          "html": LINE_UP, "run": run,
                                          "caption": "Each square is one part of layer 6, shaded by what it reacts to. Model B's parts are the same set "
                                                     "in a different order. Reordering slides each under its twin, and the match goes from 0.05 to 0.88."}])
    return app, kob, lab, n


class Catch(socketserver.ThreadingMixIn, socketserver.TCPServer):
    """Another address: every request that reaches it is written down."""
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self):
        self.hits = []
        hits = self.hits

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(b"reached")

            def log_message(self, *a):
                pass

        super().__init__(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()


def chrome(p):
    try:
        return p.chromium.launch(channel="chrome")
    except Exception as e:
        if "is not found" not in str(e):
            raise
        pytest.skip(f"no Chrome: {e}")


def drawing_frame(pg):
    pg.locator("iframe.sb-draw").first.wait_for(state="attached", timeout=60000)      # a busy machine (the suite at -n 6) is slow
    for _ in range(200):
        fr = next((f for f in pg.frames if f.url.endswith("/drawing?theme=light") or "/drawing?" in f.url), None)
        if fr and fr.locator("#play").count():
            return fr
        pg.wait_for_timeout(100)
    raise AssertionError("the drawing's frame never loaded")


def test_a_drawing_plays_in_its_cell_and_cant_reach_the_page_the_key_or_the_network(monkeypatch):
    app, kob, lab, n = build()
    other = Catch()
    away = f"http://127.0.0.1:{other.server_address[1]}"
    # a drawing that tries every way out (the hub's checks would refuse it: here they're skipped, so the frame alone holds)
    monkeypatch.setattr(D, "check", lambda v, where: v)
    escape = ("<p id=out>trying</p><script>const o=document.getElementById('out'), said=[];"
              f"new Image().src='{away}/img'; fetch('{away}/fetch').then(()=>said.push('fetched'),()=>said.push('no fetch'));"
              f"try{{top.location='{away}/top'}}catch(e){{said.push('no top')}}"
              f"setTimeout(()=>{{o.textContent=said.join(', ')}},500);setTimeout(()=>{{location.href='{away}/self'}},1500)</script>")
    app.state.show.show("claudebob", n, [{"type": "drawing", "title": "Trying the way out", "html": escape, "sketch": True}])
    # moving itself away, to an address built as it runs (so no check of the code could see it), by every route there is
    b64 = lambda path: base64.b64encode(f"{away}{path}".encode()).decode()
    moves = {"assign": "location.assign(atob('{}'))", "href": "location.href=atob('{}')", "replace": "location.replace(atob('{}'))",
             "navigate": "navigation.navigate(atob('{}'))", "chars": "location.href=String.fromCharCode(...[...atob('{}')].map(c=>c.charCodeAt(0)))",
             "click": "const a=document.createElement('a');a.href=atob('{}');document.body.append(a);a.click()"}
    for k, js in moves.items():
        app.state.show.show("claudebob", n, [{"type": "drawing", "title": f"Leaving by {k}", "sketch": True,
                                              "html": "<p>here</p><script>setTimeout(()=>{" + js.format(b64("/" + k)) + "},700)</script>"}])
    server, port = serve(app)
    try:
        with sync_api.sync_playwright() as p:
            b = chrome(p)
            pg = b.new_page(viewport={"width": 1440, "height": 1000})
            pg.set_default_timeout(20000)
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(f"http://127.0.0.1:{port}/app")
            pg.evaluate("k => { localStorage.setItem('relay_key', k); document.cookie = 'bm_probe=secret; path=/'; }", kob)
            pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
            pg.reload(wait_until="load")
            box = pg.locator(".sb-drawing").first
            frame_el = box.locator("iframe.sb-draw")
            frame_el.wait_for(state="attached", timeout=60000)
            assert frame_el.get_attribute("sandbox") == "allow-scripts"
            fr = drawing_frame(pg)
            # it draws: 16 squares a row, the words from the run's numbers
            assert fr.locator("svg rect").count() == 32
            assert fr.locator("#say").text_content() == "Before: model B's parts in their own order. Match 0.05"
            # and plays: Play moves the slider and the squares, to the end. The notebook opens at its newest work, below
            # this cell, so bring the drawing up first and let the page settle (the frames under it size themselves as they
            # load): a click on a button still moving can land beside it
            box.scroll_into_view_if_needed()
            last = None
            for _ in range(50):
                now = (pg.evaluate("scrollY"), fr.locator("#play").bounding_box()["y"])
                if now == last:
                    break
                last = now
                pg.wait_for_timeout(150)
            fr.locator("#play").click()
            # watch the words move rather than look once at a fixed time: on a slow machine the first second can pass
            # before the first frame
            seen = []
            for _ in range(400):                 # up to 40 s: a busy CI machine can start the first frame late
                said = fr.locator("#say").text_content()
                if not seen or seen[-1] != said:
                    seen.append(said)
                if said.startswith("After:"):
                    break
                pg.wait_for_timeout(100)
            assert any(x.startswith("Sliding into place… match ") for x in seen) or len(seen) > 1, seen
            assert seen[-1] == "After: each part sits under its twin. Match 0.88", seen
            # the words can reach their end a frame before the slider does: wait for it to land rather than look once
            for _ in range(50):
                if fr.locator("#t").input_value() == "100":
                    break
                pg.wait_for_timeout(100)
            assert fr.locator("#t").input_value() == "100"
            # sized to its content: the frame took the height the drawing said (a number), not the 420 it started at
            inner = fr.evaluate("Math.ceil(document.body.getBoundingClientRect().height)")
            outer = frame_el.evaluate("f => f.getBoundingClientRect().height")
            assert abs(outer - 2 - inner) <= 3 and int(outer) != 422, (inner, outer)
            # the words under it
            cap = box.locator(".sb-cap").last.text_content()
            assert cap.startswith("Sealed: it can't see your notebook, your keys or the internet · numbers from the run “Line up layer 6” · "), cap
            assert box.locator("a", has_text="Download").get_attribute("download").startswith("drawing-lining-up-layer-6")
            # sealed: an origin of its own; no way to the hub, the cookie, storage or the page around it
            assert fr.evaluate("self.origin") == "null"
            got = fr.evaluate(f"""async () => {{
                const r = {{}};
                try {{ await fetch('http://127.0.0.1:{port}/health'); r.fetch = 'reached'; }} catch (e) {{ r.fetch = 'failed'; }}
                try {{ await fetch('/labs'); r.fetch2 = 'reached'; }} catch (e) {{ r.fetch2 = 'failed'; }}
                try {{ r.cookie = document.cookie === '' ? 'empty' : 'read: ' + document.cookie; }} catch (e) {{ r.cookie = 'threw ' + e.name; }}
                try {{ localStorage.getItem('relay_key'); r.storage = 'reached'; }} catch (e) {{ r.storage = 'threw ' + e.name; }}
                try {{ r.parent = 'reached ' + parent.document.title; }} catch (e) {{ r.parent = 'threw ' + e.name; }}
                try {{ r.key = 'reached ' + parent.localStorage.getItem('relay_key'); }} catch (e) {{ r.key = 'threw ' + e.name; }}
                return r; }}""")
            assert got["fetch"] == "failed" and got["fetch2"] == "failed", got
            assert got["cookie"] in ("empty", "threw SecurityError"), got
            assert got["storage"] == "threw SecurityError" and got["parent"] == "threw SecurityError" and got["key"] == "threw SecurityError", got
            # nothing it tried reached another address, and the page stayed where it was
            for k in range(1, 8):                     # each frame loads when it comes into view
                pg.locator(".sb-drawing").nth(k).scroll_into_view_if_needed()
                pg.wait_for_timeout(300)
            # every one that tried to leave is gone from its cell, said in a line, and not loaded again
            stopped = pg.locator(".sb-drawing .sb-stopped")
            for _ in range(150):
                if stopped.count() == 7:
                    break
                pg.wait_for_timeout(100)
            assert stopped.count() == 7 and stopped.first.text_content() == "This drawing tried to open another page, so it was stopped."
            assert pg.locator(".sb-drawing").first.locator("iframe.sb-draw").count() == 1      # the one that stays put keeps running
            assert other.hits == [], other.hits
            assert pg.url == f"http://127.0.0.1:{port}/app#n/{lab}"
            assert not any(f.url.startswith(away) for f in pg.frames), [f.url for f in pg.frames]     # the frame stayed (frame-src 'self')
            # opened on its own in a tab, it is framed by the hub's page, and still can't leave
            tab = b.new_page()
            src = pg.locator(".sb-drawing").nth(2).locator("a", has_text="Open full size").get_attribute("href")
            tab.goto(f"http://127.0.0.1:{port}{src}")
            assert tab.locator("iframe[sandbox=allow-scripts]").count() == 1 and tab.locator("h1").text_content() == "Leaving by assign"
            tab.wait_for_timeout(2500)
            assert other.hits == [] and tab.url == f"http://127.0.0.1:{port}{src}", other.hits
            assert any(f.url.startswith("chrome-error://") for f in tab.frames)      # it ran, tried to leave, and Chrome stopped it
            tab.close()
            # See its code: the code as the agent wrote it, read-only
            box.locator("a", has_text="See its code").click()
            pre = pg.locator("dialog.sheet pre.sb-code")
            pre.wait_for()
            for _ in range(50):
                if "bm.play(t, draw, 2400)" in pre.text_content():
                    break
                pg.wait_for_timeout(100)
            assert pre.text_content() == LINE_UP
            assert not errors, errors
            b.close()
    finally:
        server.should_exit = True
        other.shutdown()
