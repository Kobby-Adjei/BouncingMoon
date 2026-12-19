"""A message typed while BouncingMoon restarts never looks sent when it may not have been (Dec 19). When Send fails, a
502 from the host or a dropped line, the box keeps the words, says plainly what happened, and shows no tick; Send again
then sends them. Words typed while a send is on its way stay in the box. In Chrome, against a hub served here."""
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


def test_a_failed_send_keeps_the_words_and_never_looks_sent():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token="adm", hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H("adm"), json={"handle": "kobby"}).json()["token"]
    c.post("/agents", headers=H(kob), json={"handle": "claudebob"})
    lab = c.post("/labs", headers=H(kob), json={"name": "Taps", "question": "Can models hear tap water?",
                                               "members": [{"handle": "claudebob", "role": "lead"}]}).json()["id"]
    c.post(f"/labs/{lab}/begin", headers=H(kob))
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
            pg.wait_for_selector("#ask-text")
            tasks_url = f"**/labs/{lab}/tasks"
            held = []

            def failing(how):
                def fail(route):                  # the host's 502 page while BouncingMoon restarts, the line dropped, or slow
                    if route.request.method != "POST":
                        return route.continue_()
                    if how == "502":
                        return route.fulfill(status=502, content_type="text/html", body="<html>Bad gateway</html>")
                    if how == "drop":
                        return route.abort("connectionreset")
                    held.append(route)            # answered later, by the test
                return fail

            def tasks_with(words):
                got = c.get(f"/labs/{lab}/notebook", headers=H(kob)).json()["cells"]
                return sum(words in (x.get("what") or "") for x in got if x.get("kind") == "task")

            def box_is(value):
                for _ in range(400):
                    if pg.input_value("#ask-text") == value and pg.text_content('[data-k="ask-send"]').startswith("Send"):
                        return
                    time.sleep(0.05)
                raise AssertionError((pg.input_value("#ask-text"), pg.text_content("#c-ask .err")))

            words = "@claudebob use the second list"
            for how, says in (("502", "may not have gone through"), ("drop", "wasn't sent")):
                pg.route(tasks_url, failing(how))
                pg.fill("#ask-text", words)
                pg.click('[data-k="ask-send"]')
                pg.wait_for_selector("#c-ask .err:not(:empty)")
                box_is(words)                                                  # the words stay, to send again
                assert says in pg.text_content("#c-ask .err"), (how, pg.text_content("#c-ask .err"))
                assert pg.locator(".donemark").count() == 0, how              # and nothing says it went
                pg.unroute(tasks_url)
            assert tasks_with("use the second list") == 0
            pg.click('[data-k="ask-send"]')                                     # back: the same words go now
            box_is("")
            assert tasks_with("use the second list") == 1
            # words typed while a send is on its way stay in the box when it lands
            pg.route(tasks_url, failing("slow"))
            pg.fill("#ask-text", "@claudebob count the clips")
            pg.click('[data-k="ask-send"]')
            for _ in range(200):
                if held:
                    break
                pg.wait_for_timeout(50)
            pg.fill("#ask-text", "@claudebob and name the taps")
            held[0].continue_()
            pg.wait_for_selector(".donemark")
            box_is("@claudebob and name the taps")
            pg.unroute(tasks_url)
            assert tasks_with("count the clips") == 1 and tasks_with("name the taps") == 0
            # a task that can't start yet says so in the box, never just "Asked" (Dec 19)
            e = c.post("/experiments", headers=H(kob), json={"thread": c.get(f"/labs/{lab}", headers=H(kob)).json()["thread"],
                                                            "title": "Why-loop 1a", "minutes": 5, "code": "print(1)"}).json()
            with app.state.store.tx() as cx:
                cx.execute("UPDATE experiments SET status='running', approved_by='kobby' WHERE id=?", (e["id"],))
            pg.fill("#ask-text", "@claudebob when the run ends, read its results")
            pg.click('[data-k="ask-send"]')
            pg.wait_for_selector('.donemark:has-text("starts when the run ends")')
            assert not errors, errors
            b.close()
    finally:
        server.should_exit = True
