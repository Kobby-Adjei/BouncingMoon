"""A message typed while BouncingMoon restarts is sent once and never looks sent when it wasn't (Dec 19). Each send is
named (X-Relay-Once): while the host answers 502 it goes again, and the hub does a name only once, so a try whose
answer was lost isn't a second task. Still down after every try, or no signal: the box keeps the words, says they
weren't sent, and shows no tick; Send again goes under the same name. In Chrome, against a hub served here."""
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


def test_a_failed_send_keeps_the_words_and_says_they_were_not_sent():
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
            pg.clock.install()                                                  # the waits between tries, run on at once
            pg.set_default_timeout(20000)
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(f"http://127.0.0.1:{port}/app")
            pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
            pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
            pg.reload(wait_until="load")
            pg.wait_for_selector("#ask-text")
            tasks_url = f"**/labs/{lab}/tasks"
            tries = []

            def failing(how, times):
                def fail(route):                  # the host's 502 page while BouncingMoon restarts
                    if route.request.method != "POST":
                        return route.continue_()
                    tries.append(route.request.headers.get("x-relay-once"))
                    if len(tries) > times:
                        return route.continue_()  # back
                    if how == "lost":             # it reached the hub, and the answer was lost on the way back
                        route.fetch()
                    return route.fulfill(status=502, content_type="text/html", body="<html>Bad gateway</html>")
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

            # a restart: two 502s, then BouncingMoon is back. The words go, once, by themselves
            pg.route(tasks_url, failing("down", 2))
            pg.fill("#ask-text", "@claudebob use the second list")
            pg.click('[data-k="ask-send"]')
            box_is("")
            pg.unroute(tasks_url)
            assert len(tries) == 3 and len(set(tries)) == 1 and tries[0], tries     # one name, three tries
            assert tasks_with("use the second list") == 1
            # the first try arrived and its answer was lost: the second gets the first's answer, not a second task
            tries.clear()
            pg.route(tasks_url, failing("lost", 1))
            pg.fill("#ask-text", "@claudebob count the clips")
            pg.click('[data-k="ask-send"]')
            box_is("")
            pg.unroute(tasks_url)
            assert len(tries) == 2 and tries[0] == tries[1] and tasks_with("count the clips") == 1, tries
            # still down after every try: the box keeps the words and says they weren't sent; Send again goes once
            tries.clear()
            pg.route(tasks_url, failing("down", 99))
            pg.fill("#ask-text", "@claudebob read the third list")
            pg.click('[data-k="ask-send"]')
            for _ in range(40):                                                # each wait between tries, at once
                if pg.text_content("#c-ask .err"):
                    break
                pg.clock.fast_forward(25_000)
                time.sleep(0.1)
            box_is("@claudebob read the third list")
            said = pg.text_content("#c-ask .err")
            assert "wasn't sent" in said and "Your words are kept" in said, said
            assert pg.locator(".donemark").count() == 0
            pg.unroute(tasks_url)
            first = tries[0]
            tries.clear()
            pg.route(tasks_url, failing("down", 0))
            pg.click('[data-k="ask-send"]')
            box_is("")
            assert tries == [first] and tasks_with("read the third list") == 1, tries   # the same name: never twice
            pg.unroute(tasks_url)
            # the line dropped with no signal: said at once, and the words stay
            pg.context.set_offline(True)
            pg.fill("#ask-text", "@claudebob and the fourth")
            pg.click('[data-k="ask-send"]')
            pg.wait_for_selector("#c-ask .err:not(:empty)")
            assert "wasn't sent" in pg.text_content("#c-ask .err") and pg.input_value("#ask-text") == "@claudebob and the fourth"
            pg.context.set_offline(False)
            assert not errors, errors
            b.close()
    finally:
        server.should_exit = True
