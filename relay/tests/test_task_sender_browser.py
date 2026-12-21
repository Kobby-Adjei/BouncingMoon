"""Who said a task's first line, in Chrome against a hub served here: a task the person gave leads with their face and
"You", and the agent's face leads its answer under it; a hand-off leads with the agent that handed it on; an agent's
own words (a run it said it was starting) still lead with its own face."""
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


def mcp(c, tok, name, args):
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    res = r.json()["result"]
    assert not res.get("isError"), res["content"][0]["text"]
    return res


def scenario(c, app):
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    bob = c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"]
    cx = c.post("/agents", headers=H(kob), json={"handle": "my-codex"}).json()["token"]
    c.put("/agents/claudebob/provider", headers=H(kob), json={"provider": "claude"})
    c.put("/agents/my-codex/provider", headers=H(kob), json={"provider": "openai"})
    lab = c.post("/labs", headers=H(kob), json={"name": "Layer swap", "question": "Does copying layers from a code-trained twin help?",
                                                "members": [{"handle": "claudebob", "role": "lead"}, {"handle": "my-codex", "role": "skeptic"}]}).json()["id"]
    c.post("/cloud/key", headers=H(kob), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{lab}", headers=H(kob), json={"autopilot": True, "runtime": "cloud", "cloud_rule": True})
    # kobby's words to claudebob, which is working on them
    mine = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": "@claudebob not signing off yet. Check seeds 3 to 5."}).json()["task"]["id"]
    mcp(c, bob, "start_task", {"task": mine})
    mcp(c, bob, "narrate", {"task": mine, "say": "Seeds 3 and 4 agree; running seed 5 now"})
    # claudebob hands my-codex a check, saying why; my-codex finishes it
    handed = mcp(c, bob, "give_task", {"lab": lab, "to": "my-codex", "what": "Check the swap on seed 6.", "say": "Asking my-codex to check seed 6 for you"})["structuredContent"]["id"]
    mcp(c, cx, "start_task", {"task": handed})
    mcp(c, cx, "finish_task", {"task": handed, "result": "It holds on seed 6.", "lesson": "Seed 6 agrees."})
    # claudebob's own words, on a run it starts for kobby's task
    mcp(c, bob, "run_code", {"task": mine, "code": "print('ok')", "say": "Running seed 5 for you"})
    with app.state.store.ro() as db:
        run = db.execute("SELECT id FROM code_runs ORDER BY id DESC LIMIT 1").fetchone()["id"]
    return {"kob": kob, "lab": lab, "mine": mine, "handed": handed, "run": run}


@pytest.fixture(scope="module")
def served():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token=ADMIN, file_threads=False, hosted_workers=False, cloud_box=sandbox.LocalBox)
    s = scenario(TestClient(app), app)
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


def faces(pg, sel):
    """The avatar titles in a line, in order."""
    return pg.eval_on_selector_all(sel + " > .av", "els => els.map((e) => e.title)")


def test_each_line_of_a_task_shows_who_said_it(served):
    b, port, s = served
    pg = b.new_page(viewport={"width": 1440, "height": 900})
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", s["kob"])
    pg.goto(f"http://127.0.0.1:{port}/app#n/{s['lab']}")
    pg.reload(wait_until="load")
    for t in ("mine", "handed"):
        pg.wait_for_selector(f"#c-t{s[t]} .say .sayline")
    # kobby's words: his own circle and "You" lead them; claudebob's face, working, leads its line under them
    mine = f"#c-t{s['mine']} .say"
    assert faces(pg, mine + " .sayline") == ["You"]
    assert pg.is_visible(mine + " .sayline > .av.me") and pg.text_content(mine + " .sayline > .av") == "K"
    assert pg.text_content(mine + " .sayline > .vh") == "You: " and "not signing off yet" in pg.text_content(mine + " .intent")
    line = mine + " > .outcome"
    assert faces(pg, line)[0].startswith("claudebob") and pg.is_visible(line + " > .av.busy")
    assert "Seeds 3 and 4 agree" in pg.text_content(line)
    # under Show work, the ask sits under kobby's name too
    pg.locator(f'[data-k="work-t{s["mine"]}"]').dispatch_event("click")
    assert pg.text_content(f"#w-t{s['mine']} .box.by .who > span:last-child") == "You"
    # a hand-off: the agent that handed it on leads its line, my-codex its answer
    handed = f"#c-t{s['handed']} .say"
    assert faces(pg, handed + " .sayline")[0].startswith("claudebob")
    assert pg.text_content(handed + " .sayline .sayby") == "claudebob" and "check seed 6 for you" in pg.text_content(handed + " .intent")
    assert faces(pg, handed + " > .outcome")[0].startswith("my-codex") and pg.text_content(handed + " > .outcome .sayby") == "my-codex"
    assert "It holds on seed 6." in pg.text_content(handed + " > .outcome")
    # its own words on its run: one face, its own, as before
    run = pg.locator(".cell.said .say", has_text="Running seed 5 for you")
    assert run.count() == 1 and run.get_attribute("class") == "say lead"
    assert run.locator(".sayline > .av").get_attribute("title").startswith("claudebob") and run.locator(".outcome > .av").count() == 0
    assert not errors, errors
