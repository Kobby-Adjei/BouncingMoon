"""A finished run reads in order of what it tells you, in Chrome against a hub served here (Dec 26: "the hierarchy of
contrast here makes it so confusing"). With nothing said about how it went, what it did leads at full ink and its
state is a small dot with "Ended", never the loudest word. With a finding, the finding leads and "Ended." steps back.
Its Code and Printout links sit a step below."""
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
    c.put("/agents/claudebob/provider", headers=H(kob), json={"provider": "claude"})
    lab = c.post("/labs", headers=H(kob), json={"name": "Failure attribution", "question": "Where do audio-visual models fail?",
                                                "members": [{"handle": "claudebob", "role": "lead"}]}).json()["id"]
    c.post("/cloud/key", headers=H(kob), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{lab}", headers=H(kob), json={"runtime": "cloud", "cloud_rule": True})
    t = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": "look at the 60-clip results"}).json()["task"]["id"]
    mcp(c, bob, "start_task", {"task": t})
    mcp(c, bob, "run_code", {"task": t, "code": "print('rows 2880')\nprint('clips 60')", "say": "Checking whether the sound is reaching the model at all"})
    mcp(c, bob, "run_code", {"task": t, "code": "print('SUMMARY: muting the sound changed 41 of 60 answers')", "say": "Scoring each clip version"})
    with app.state.store.ro() as db:
        runs = [r["id"] for r in db.execute("SELECT id FROM code_runs ORDER BY id")]
    return {"kob": kob, "lab": lab, "bare": runs[0], "found": runs[1]}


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


STYLE = """sel => { const e = document.querySelector(sel), cs = getComputedStyle(e), root = getComputedStyle(document.documentElement);
  const rgb = (v) => { const d = document.createElement('i'); d.style.color = v; document.body.append(d); const c = getComputedStyle(d).color; d.remove(); return c; };
  return { size: parseFloat(cs.fontSize), color: cs.color, ink: rgb(root.getPropertyValue('--ink')), ink2: rgb(root.getPropertyValue('--ink2')) }; }"""


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_what_a_run_did_leads_and_its_state_steps_back(served, theme):
    b, port, s = served
    pg = b.new_page(viewport={"width": 1440, "height": 900}, color_scheme=theme)
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", s["kob"])
    pg.goto(f"http://127.0.0.1:{port}/app#n/{s['lab']}")
    pg.reload(wait_until="load")
    bare = pg.locator(".cell.said", has_text="Checking whether the sound is reaching the model at all")
    bare.locator(".rhead").wait_for()
    sel = lambda cell, inner: pg.evaluate("([id, inner]) => '#' + id + ' ' + inner", [cell.get_attribute("id"), inner])
    # nothing said how it went: what it did leads, full ink; "Ended" is small, a step back, with its dot
    intent, state = pg.evaluate(STYLE, sel(bare, ".sayline .intent")), pg.evaluate(STYLE, sel(bare, ".rhead"))
    assert bare.locator(".rhead.bare").count() == 1 and bare.locator(".rhead").text_content().strip() == "Ended"
    assert intent["color"] == intent["ink"] and state["color"] == state["ink2"], (intent, state)
    assert state["size"] < intent["size"] and state["size"] >= 13.5, (intent, state)
    link = pg.evaluate(STYLE, sel(bare, ".rlinks .link"))
    assert link["color"] == link["ink2"], link
    # a finding: it leads, in full ink; "Ended." before it steps back
    found = pg.locator(".cell.said", has_text="Scoring each clip version")
    assert "Ended. Muting the sound changed 41 of 60 answers" == found.locator(".rhead").text_content().strip()
    assert found.locator(".rhead.bare").count() == 0
    head, word = pg.evaluate(STYLE, sel(found, ".rhead")), pg.evaluate(STYLE, sel(found, ".rhead .rword"))
    assert head["color"] == head["ink"] and word["color"] == word["ink2"], (head, word)
    assert not errors, errors
