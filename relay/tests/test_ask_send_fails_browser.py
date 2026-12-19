"""A message the hub never took doesn't look sent (Dec 19: notes typed while BouncingMoon restarted). When Send fails, a
502 from the host or a dropped line, the box keeps the words, says they weren't sent, and shows no tick; Send again
then sends them. In Chrome, against a hub served here."""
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
            pg.set_default_timeout(20000)
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(f"http://127.0.0.1:{port}/app")
            pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
            pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
            pg.reload(wait_until="load")
            pg.wait_for_selector("#ask-text")
            words = "@claudebob use the second list, not the first"
            tasks_url = f"**/labs/{lab}/tasks"

            def failing(how):
                def fail(route):                  # the host's 502 page (BouncingMoon restarting), or the line dropped
                    if route.request.method != "POST":
                        return route.continue_()
                    if how == "502":
                        return route.fulfill(status=502, content_type="text/html", body="<html>Bad gateway</html>")
                    if how == "502 after":        # it reached the hub, and the answer was lost on the way back
                        route.fetch()
                        return route.fulfill(status=502, content_type="text/html", body="<html>Bad gateway</html>")
                    return route.abort("connectionreset")
                return fail

            def tasks_with_words():
                got = c.get(f"/labs/{lab}/notebook", headers=H(kob)).json()["cells"]
                return sum("second list" in (x.get("what") or "") for x in got if x.get("kind") == "task")

            def settled():                        # the box is done checking: Send is back
                for _ in range(400):
                    if pg.text_content('[data-k="ask-send"]').startswith("Send") and pg.text_content("#c-ask .err") != \
                            "BouncingMoon is restarting. Checking whether that arrived…":
                        return
                    time.sleep(0.05)
                raise AssertionError("still checking")

            for how in ("502", "drop"):
                pg.route(tasks_url, failing(how))
                pg.fill("#ask-text", words)
                pg.click('[data-k="ask-send"]')
                pg.wait_for_selector("#c-ask .err:not(:empty)")
                settled()
                said = pg.text_content("#c-ask .err")
                assert "wasn't sent" in said, (how, said)
                assert pg.input_value("#ask-text") == words, how           # the words stay, to send again
                assert pg.locator(".donemark").count() == 0, how             # and nothing says it went
                pg.unroute(tasks_url)
            assert tasks_with_words() == 0
            pg.click('[data-k="ask-send"]')                                    # back: the same words go now
            for _ in range(200):
                if pg.input_value("#ask-text") == "":
                    break
                time.sleep(0.05)
            assert pg.input_value("#ask-text") == "" and tasks_with_words() == 1
            # a 502 whose words did arrive: the box finds them in the notebook, says so, and never sends them twice
            words2 = "@claudebob and count the clips in the second list"
            pg.route(tasks_url, failing("502 after"))
            pg.fill("#ask-text", words2)
            pg.click('[data-k="ask-send"]')
            pg.wait_for_selector("#c-ask .err:not(:empty)")
            settled()
            assert pg.input_value("#ask-text") == "" and pg.text_content("#c-ask .err") == "", pg.text_content("#c-ask .err")
            pg.unroute(tasks_url)
            assert tasks_with_words() == 2
            assert not errors, errors
            b.close()
    finally:
        server.should_exit = True
