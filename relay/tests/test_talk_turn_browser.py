"""A message in the box and its reply read like a conversation in an editor, in Chrome against a hub served here: the
cell shows your words, then the agent's whole reply under its face, then Yes / Not yet when it ended offering to do
something. Nothing to open and no "In Needs you" to chase (Dec 26: "i have to open the cell to see the response")."""
import socket
import tempfile
import threading
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient

from relay import sandbox
from relay.hub import create_app

ADMIN = "x-admin"
H = lambda t: {"Authorization": f"Bearer {t}"}
REPLY = ("Hey! I'm caught up on where your notebook stands.\n\n"
         "Your question is where an audio-visual model goes wrong when it fails. There are three places it can break: "
         "noticing the thing, saying it consistently, or placing it in time.\n\n"
         "The notebook is still on its first step, Plan. I'd take a quick look at the 60-clip results before writing a plan, "
         "so the pass rules match what your data can actually show.\n\n"
         "Want me to go through the 60-clip results and draft that plan for your sign-off?")


def mcp(c, tok, name, args):
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    res = r.json()["result"]
    assert not res.get("isError"), res["content"][0]["text"]
    return res


def scenario(c):
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    bob = c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"]
    cx = c.post("/agents", headers=H(kob), json={"handle": "my-codex"}).json()["token"]
    c.put("/agents/claudebob/provider", headers=H(kob), json={"provider": "claude"})
    c.put("/agents/my-codex/provider", headers=H(kob), json={"provider": "openai"})
    lab = c.post("/labs", headers=H(kob), json={"name": "Failure attribution", "question": "Where do audio-visual models fail?",
                                                "members": [{"handle": "claudebob", "role": "lead"}, {"handle": "my-codex", "role": "skeptic"}]}).json()["id"]
    hey = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": "hey"}).json()["task"]["id"]
    mcp(c, bob, "start_task", {"task": hey})
    mcp(c, bob, "finish_task", {"task": hey, "result": REPLY})
    # an agent's request to another agent ending the same way stays work: its offer is a Needs-you row, as before
    handed = mcp(c, bob, "give_task", {"lab": lab, "to": "my-codex", "what": "Check the 60-clip table."})["structuredContent"]["id"]
    c.post(f"/tasks/{handed}/ok", headers=H(kob), json={})
    mcp(c, cx, "start_task", {"task": handed})
    mcp(c, cx, "finish_task", {"task": handed, "result": "The table holds. Want me to rerun seed 3 on the larger model?"})
    return {"kob": kob, "lab": lab, "hey": hey, "handed": handed}


@pytest.fixture(scope="module")
def served():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token=ADMIN, file_threads=False, hosted_workers=False, cloud_box=sandbox.LocalBox)
    s = scenario(TestClient(app))
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        port = sk.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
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
            yield b, port, s
            b.close()
    finally:
        server.should_exit = True
        th.join(10)


def test_a_reply_to_your_message_reads_in_place_with_its_yes(served):
    b, port, s = served
    pg = b.new_page(viewport={"width": 1440, "height": 900})
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", s["kob"])
    pg.goto(f"http://127.0.0.1:{port}/app#n/{s['lab']}")
    pg.reload(wait_until="load")
    cell = f"#c-t{s['hey']}"
    pg.wait_for_selector(cell + " .talkreply")
    # your words lead, under your face; the whole reply sits under claudebob's face, every paragraph, no "more"
    assert pg.text_content(cell + " .sayline .intent").strip() == "hey"
    assert pg.get_attribute(cell + " .talkreply > .av", "title").startswith("claudebob")
    text = pg.text_content(cell + " .talkreply .talktext")
    for part in ("caught up on where your notebook stands", "three places it can break", "60-clip results before writing",
                 "Want me to go through the 60-clip results and draft that plan for your sign-off?"):
        assert part in text, part
    assert pg.locator(cell + " .talkreply .talktext > p").count() == 4
    assert pg.locator(cell + " .talkreply .rmore").count() == 0
    # its offer is answered here, in one tap: Yes / Not yet, not a pointer to Needs you
    assert pg.text_content(f'[data-k="close-yes-t{s["hey"]}"]') == "Yes"
    assert pg.is_visible(f'[data-k="close-no-t{s["hey"]}"]')
    body = pg.text_content(cell)
    assert "In Needs you" not in body and "proposes:" not in body
    # the Needs-you rows hold the agent-to-agent offer only
    rows = pg.eval_on_selector_all("#c-next .nrow", "els => els.map((e) => e.textContent)")
    assert not any("draft that plan" in r for r in rows), rows
    assert any("rerun seed 3" in r for r in rows), rows
    assert not errors, errors
