"""A file goes to an agent from the Ask box (Dec 26: "i cant pass any file to models via the chat window"). Attach it
(the paperclip, a drop or a paste), and on Send it joins the notebook's files and the message names it: the person sees
its name as a link, the agent gets its id to read with read_file, never the file in its prompt."""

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
    return {"kob": kob, "bob": bob, "lab": lab, "c": c, "app": app}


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



def opened(b, port, s):
    pg = b.new_page(viewport={"width": 1440, "height": 900})
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", s["kob"])
    pg.goto(f"http://127.0.0.1:{port}/app#n/{s['lab']}")
    pg.reload(wait_until="load")
    pg.wait_for_selector("[data-k=ask-attach]")
    return pg, errors


def tasks(s):
    with s["app"].state.store.ro() as db:
        return [dict(r) for r in db.execute("SELECT id, what FROM lab_tasks WHERE lab=? ORDER BY id", (s["lab"],))]


def test_a_file_attached_in_the_ask_box_reaches_the_agent(served):
    b, port, s = served
    pg, errors = opened(b, port, s)
    with pg.expect_file_chooser() as fc:
        pg.click("[data-k=ask-attach]")
    fc.value.set_files([{"name": "clip_scores.csv", "mimeType": "text/csv", "buffer": b"clip,acc\n1,0.62\n2,0.71\n"}])
    # it waits over the box, by name, and can be taken off
    pg.wait_for_selector("[data-k=ask-files]:not([hidden]) [data-k=ask-file-0]")
    assert "clip_scores.csv" in pg.text_content("[data-k=ask-file-0]")
    pg.fill("[data-k=ask-text]", "read this and tell me the mean")
    pg.click("[data-k=ask-send]")
    pg.wait_for_selector("[data-k=ask-files][hidden]", state="attached")
    c = s["c"]
    files = c.get(f"/labs/{s['lab']}/files", headers=H(s["kob"])).json()["files"]
    f = next(x for x in files if x["name"] == "clip_scores.csv")
    t = next(t for t in tasks(s) if t["what"].startswith("read this and tell me the mean"))
    assert t["what"] == f"read this and tell me the mean. Attached: {f['id']}", t["what"]
    # the person sees its name as a link in their message, never the id
    cell = f"#c-t{t['id']}"
    pg.wait_for_selector(cell + " button.link.ref:has-text('clip_scores.csv')")
    assert f["id"] not in pg.text_content(cell)
    # the agent gets the id, and reads the file with read_file
    st = mcp(c, s["bob"], "start_task", {"task": t["id"]})["content"][0]["text"]
    assert f["id"] in st, st
    got = mcp(c, s["bob"], "read_file", {"id": f["id"]})["content"][0]["text"]
    assert "clip_scores.csv" in got, got             # this hub reads files in the background: the name says it's the one
    assert not errors, errors


def test_a_file_alone_is_sent_and_one_taken_off_is_not(served):
    b, port, s = served
    pg, errors = opened(b, port, s)
    with pg.expect_file_chooser() as fc:
        pg.click("[data-k=ask-attach]")
    fc.value.set_files([{"name": "keep.txt", "mimeType": "text/plain", "buffer": b"keep"},
                        {"name": "drop.txt", "mimeType": "text/plain", "buffer": b"drop"}])
    pg.wait_for_selector("[data-k=ask-file-1]")
    pg.click("[data-k=ask-file-x-1]")
    assert pg.locator("[data-k^=ask-file-]").filter(has_text="drop.txt").count() == 0
    pg.click("[data-k=ask-send]")                       # no words: the file alone goes
    pg.wait_for_selector("[data-k=ask-files][hidden]", state="attached")
    c = s["c"]
    names = {x["name"]: x["id"] for x in c.get(f"/labs/{s['lab']}/files", headers=H(s["kob"])).json()["files"]}
    assert "keep.txt" in names and "drop.txt" not in names, names
    assert any(t["what"] == f"Attached: {names['keep.txt']}" for t in tasks(s))
    assert not errors, errors


def test_with_a_file_the_message_goes_whole(served):
    """Numbered points offer Split into N; with a file attached they don't, so the file never drops off a split."""
    b, port, s = served
    pg, errors = opened(b, port, s)
    pg.fill("[data-k=ask-text]", "1. read the table. 2. find the mean. 3. plot it.")
    pg.wait_for_selector("[data-k=split-yes]")
    with pg.expect_file_chooser() as fc:
        pg.click("[data-k=ask-attach]")
    fc.value.set_files([{"name": "points.csv", "mimeType": "text/csv", "buffer": b"a,b\n1,2\n"}])
    pg.wait_for_selector("[data-k=ask-file-0]")
    assert pg.locator("[data-k=split-yes]").count() == 0
    pg.click("[data-k=ask-file-x-0]")
    pg.wait_for_selector("[data-k=split-yes]")
    assert not errors, errors
