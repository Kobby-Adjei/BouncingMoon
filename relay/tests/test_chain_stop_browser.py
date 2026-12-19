"""The chain keeps chasing, and any cell stops, in Chrome against a hub served here: a working connected agent's task has
a Stop under its number and pressing it says "Stopped by you"; a chain paused at its limit is a row in Needs you with Add
2 hours; a lead's split question shows one row per part."""
import socket
import tempfile
import threading
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "x-admin"
H = lambda t: {"Authorization": f"Bearer {t}"}


def mcp(c, tok, name, args):
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    res = r.json()["result"]
    assert not res.get("isError"), res["content"][0]["text"]
    return res


def scenario(c, app):
    """A notebook like the one in the recording: claudebob leads, my-codex helps, the chain ran past its 2 hours."""
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    bob = c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"]
    cx = c.post("/agents", headers=H(kob), json={"handle": "my-codex"}).json()["token"]
    c.put("/agents/claudebob/provider", headers=H(kob), json={"provider": "claude"})
    c.put("/agents/my-codex/provider", headers=H(kob), json={"provider": "openai"})
    lab = c.post("/labs", headers=H(kob), json={"name": "Shared inner structure", "question": "Do two separately trained copies of a model share one inner structure?",
                                                "members": [{"handle": "claudebob", "role": "lead"}, {"handle": "my-codex", "role": "skeptic"}]}).json()["id"]
    c.put(f"/labs/{lab}", headers=H(kob), json={"autopilot": True})
    n = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Does a moved layer work better once its parts are lined up?"}).json()["task"]["id"]
    mcp(c, bob, "start_task", {"task": n})
    mcp(c, bob, "finish_task", {"task": n, "result": "Reordering helps only a little.", "lesson": "Reordering swaps whole channels.", "raises": [
        {"text": "Does rotation line the copies up well enough?", "why": "Reordering only moved whole channels."},
        {"text": "Does it hold on seeds 3 to 5 and a larger Pythia?", "why": "Two seeds could be luck."},
        {"text": "Does a fine-tuned skill move with the layer?", "why": "A match should carry what the layer knows."}]})
    with app.state.store.ro() as db:
        q2 = db.execute("SELECT task FROM questions WHERE lab=? AND label='2'", (lab,)).fetchone()["task"]
    mcp(c, bob, "start_task", {"task": q2})
    parts = []
    for to, what in (("claudebob", "Which layer and part leak the most."), ("claudebob", "Reorder MLP neurons, rotate the main path."),
                     ("my-codex", "Seeds 3 to 5 and a larger model.")):
        parts.append(mcp(c, bob, "give_task", {"lab": lab, "to": to, "what": what, "task": q2})["structuredContent"]["id"])
    mcp(c, bob, "start_task", {"task": parts[0]})
    mcp(c, bob, "finish_task", {"task": parts[0], "result": "Layer 4's MLP leaks the most: rotating it closes most of the rest.", "lesson": "MLPs leak."})
    mcp(c, bob, "start_task", {"task": parts[1]})
    work = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Reproduce on seeds 3 to 5."}).json()["task"]["id"]
    mcp(c, bob, "start_task", {"task": work})
    mcp(c, bob, "narrate", {"task": work, "say": "Running seeds 3 to 5"})
    big = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "my-codex", "what": "Larger Pythia check."}).json()["task"]["id"]
    mcp(c, cx, "start_task", {"task": big})
    assert c.post(f"/tasks/{big}/stop", headers=H(kob)).status_code == 200
    with app.state.store.tx() as db:                         # the chain ran 202 of its 120 minutes
        db.execute("UPDATE chain_limits SET started=? WHERE lab=?", (app.state.chain.hub.now() - 202 * 60, lab))
    return {"kob": kob, "bob": bob, "lab": lab, "q2": q2, "parts": parts, "work": work, "big": big}


@pytest.fixture(scope="module")
def served():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    s = scenario(c, app)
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


def test_stop_needs_you_limit_and_helper_rows(served):
    b, port, s = served
    pg = b.new_page(viewport={"width": 1440, "height": 900})
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", s["kob"])
    pg.goto(f"http://127.0.0.1:{port}/app#n/{s['lab']}")
    pg.reload(wait_until="load")
    # Needs you: the chain paused at its limit, with the numbers and one press
    row = pg.wait_for_selector('[data-need="chain-limit"]')
    said = row.text_content()
    assert "The question chain stopped at its own 2-hour time limit." in said and "2 questions wait" in said
    assert "More time starts the next one now, then one at a time." in said and "paused" not in said.lower()
    assert pg.text_content('[data-k="next-chain-limit-chain-time"]') == "Add 2 hours"
    assert pg.is_visible('[data-k="next-chain-limit-other"]')
    # the lead's split question: one row per part, and who gathers
    pg.wait_for_selector(f'[data-k="helpers-t{s["q2"]}"]')
    assert pg.locator(f'[data-k="helpers-t{s["q2"]}"] .hrow').count() == 3
    said = pg.text_content(f'[data-k="helpers-t{s["q2"]}"]')
    assert "Done" in said and "Running" in said and "Queued" in said and "Only claudebob gathers and signs off." in said
    assert "Chasing" in pg.text_content(f'#c-t{s["q2"]} .intent')
    # a working connected agent's task: Stop is in view under its number; pressing it says so on the cell
    stop = pg.wait_for_selector(f'#c-t{s["work"]} .gut [data-k="stop-t{s["work"]}"]')
    assert stop.is_visible()
    stop.click()
    pg.wait_for_selector(f'#c-t{s["work"]} >> text=Stopped by you')
    assert pg.is_visible(f'#c-t{s["big"]} >> text=Stopped by you')
    assert not errors, errors
    pg.close()
