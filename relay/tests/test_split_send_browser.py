"""Send always sends, and the offer to split shows while you type, in Chrome.

Seen live on Dec 19: a message with numbered points ("1) … 2) … 3) … 4) …") and Send put up "4 points. Make each its own?"
and sent nothing, with the words still in the box. Chat apps keep one rule: Send sends, and a suggestion never stands in
its way. So the Ask box offers "4 points · Split into 4" on its line as soon as the text has two numbered points; Send (or
Enter) sends the message as one, and Split sends one item per point (POST /labs/{lab}/split). A reply to a question, and a
message to an @name picked from the list, send the same way.
"""
import socket
import tempfile
import threading
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "ss-admin"
H = lambda t: {"Authorization": f"Bearer {t}"}
POINTS = ("Before the next run:\n1) Score against layer removed, not scrambled.\n2) Add a fake-donor control.\n"
          "3) Tag the Qwen rows group=qwen.\n4) Try reordering on a wider model.")


def make_hub():
    """(test client, kobby's token, claudebob's token, the lab's id, a task claudebob finished)."""
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    bob = c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"]      # connected: nothing runs it but this test
    lab = c.post("/labs", headers=H(kob), json={"name": "Shared inner structure", "question": "Do separately trained models share one structure?",
                                                "members": [{"handle": "claudebob", "role": "lead"}]}).json()["id"]
    n = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Plan the next run."}).json()["task"]["id"]
    c.post(f"/tasks/{n}/start", headers=H(bob))
    assert c.post(f"/tasks/{n}/finish", headers=H(bob), json={"result": "Planned: two arms, five seeds each."}).status_code == 200
    return app, c, kob, bob, lab, n


@pytest.fixture(scope="module")
def served():
    app, c, kob, bob, lab, n = make_hub()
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
            yield b, port, c, kob, lab, n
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


def opened(b, port, kob, lab):
    pg = b.new_page(viewport={"width": 1440, "height": 900})
    pg.set_default_timeout(60000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
    pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
    pg.reload(wait_until="load")
    pg.wait_for_selector(".cell")
    pg.wait_for_selector('[data-k="ask-text"]')
    return pg, errors


def cells(c, kob, lab):
    return c.get(f"/labs/{lab}/notebook", headers=H(kob)).json()["cells"]


def asked(c, kob, lab, start):
    return [x for x in cells(c, kob, lab) if x["kind"] == "task" and (x.get("what") or "").startswith(start)]


def drafts(c, kob, lab, start):
    return [x for x in cells(c, kob, lab) if x["kind"] == "draft" and x.get("notes") and x["notes"][0]["text"].startswith(start)]


OFFER = 'document.querySelector(\'[data-k="split-ask"]\')'
SHOWN = f"!!{OFFER} && {OFFER}.offsetParent !== null"


def test_send_sends_a_numbered_message_as_one_and_the_offer_shows_while_typing(served):
    b, port, c, kob, lab, n = served
    pg, errors = opened(b, port, kob, lab)
    box = lambda: pg.evaluate("(() => { const r = document.querySelector('#ask-text').getBoundingClientRect(); return [r.top, r.height, r.width]; })()")
    text = "Send one. " + POINTS
    # one point typed: nothing offered yet
    pg.fill('[data-k="ask-text"]', text.split("\n2)")[0])
    pg.wait_for_timeout(200)
    assert pg.locator('[data-k="split-ask"]').count() == 0
    # the second point: the offer shows on the box's line, before anything is pressed, and the box doesn't move
    pg.fill('[data-k="ask-text"]', text)
    before = box()
    until(pg, SHOWN)
    assert pg.text_content('[data-k="split-ask"]') == "4 points · Split into 4"
    assert pg.text_content('[data-k="split-yes"]') == "Split into 4"
    assert box() == before, (box(), before)
    assert pg.evaluate(f"parseFloat(getComputedStyle({OFFER}).fontSize)") >= 13.5
    assert pg.evaluate(f"{OFFER}.closest('.askfoot') !== null")                     # on the box's existing line, not a new row
    assert pg.text_content('[data-k="ask-send"]') == "Send"
    assert not asked(c, kob, lab, "Send one.")                                         # offered, nothing made
    # Send: one message to the lead, the whole text, and the box clears
    pg.click('[data-k="ask-send"]')
    until(pg, "document.querySelector('#ask-text').value === ''")
    one = asked(c, kob, lab, "Send one.")
    assert len(one) == 1 and one[0]["by"] == "claudebob" and "4) Try reordering on a wider model." in one[0]["what"], one
    assert not drafts(c, kob, lab, "Send one.")
    assert pg.locator('[data-k="split-ask"]').count() == 0
    assert not errors, errors


def test_enter_sends_as_one_too_and_an_at_name_pick_never_holds_it(served):
    b, port, c, kob, lab, n = served
    pg, errors = opened(b, port, kob, lab)
    pg.click('[data-k="ask-text"]')
    pg.keyboard.type("@claudeb")
    pg.wait_for_selector("#ask-list:not([hidden]) .askopt")
    pg.keyboard.press("Enter")                                                        # picks claudebob from the list
    until(pg, "document.querySelector('#ask-text').value === '@claudebob '")
    pg.keyboard.insert_text("Enter one. " + POINTS)
    until(pg, SHOWN)
    pg.keyboard.press("Enter")
    until(pg, "document.querySelector('#ask-text').value === ''")
    one = asked(c, kob, lab, "Enter one.")
    assert len(one) == 1 and one[0]["by"] == "claudebob", one
    assert not drafts(c, kob, lab, "Enter one.")
    assert not errors, errors


def test_split_sends_one_item_per_point(served):
    b, port, c, kob, lab, n = served
    pg, errors = opened(b, port, kob, lab)
    pg.fill('[data-k="ask-text"]', "Split it. " + POINTS)
    until(pg, SHOWN)
    pg.click('[data-k="split-yes"]')
    until(pg, "document.querySelector('#ask-text').value === ''")
    made = drafts(c, kob, lab, "Split it.")
    assert len(made) == 4, made
    assert [x["text"] for x in made] == ["Score against layer removed, not scrambled.", "Add a fake-donor control.",
                                         "Tag the Qwen rows group=qwen.", "Try reordering on a wider model."]
    assert not asked(c, kob, lab, "Split it.")
    assert pg.locator('[data-k="split-ask"]').count() == 0
    assert not errors, errors


def test_a_reply_with_numbered_points_is_sent_as_the_reply(served):
    b, port, c, kob, lab, n = served
    pg, errors = opened(b, port, kob, lab)
    pg.evaluate("id => document.querySelector('#c-t' + id).scrollIntoView({ block: 'center' })", n)
    pg.hover(f"#c-t{n}")
    pg.click(f'#c-t{n} [data-k="reply-t{n}"]')
    pg.wait_for_selector('[data-k="ask-target"]')
    pg.fill('[data-k="ask-text"]', "Reply one. " + POINTS)
    pg.wait_for_timeout(300)
    assert pg.locator('[data-k="split-ask"]').count() == 0                             # a reply is never offered a split
    pg.click('[data-k="ask-send"]')
    until(pg, "document.querySelector('#ask-text').value === ''")
    cell = next(x for x in cells(c, kob, lab) if x.get("task") == n)
    assert any((x.get("text") or "").startswith("Reply one.") for x in cell.get("thread") or []), cell.get("thread")
    assert not asked(c, kob, lab, "Reply one.") and not drafts(c, kob, lab, "Reply one.")
    assert not errors, errors
