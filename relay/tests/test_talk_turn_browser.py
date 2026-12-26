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
    # a message answered with a question to tap, and one where you said yes and it works on it again
    asked = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": "which model first?"}).json()["task"]["id"]
    mcp(c, bob, "start_task", {"task": asked})
    mcp(c, bob, "ask_person", {"task": asked, "question": "Start with Qwen 3B or MiniCPM?", "options": ["Qwen 3B", "MiniCPM"]})
    yes = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": "what's next?"}).json()["task"]["id"]
    mcp(c, bob, "start_task", {"task": yes})
    mcp(c, bob, "finish_task", {"task": yes, "result": "The 60-clip table first. Want me to read it?"})
    assert c.post(f"/tasks/{yes}/reply", headers=H(kob), json={"text": "Approve"}).status_code == 200
    mcp(c, bob, "start_task", {"task": yes})
    # you said yes and it answered again: who said what in its thread, told apart by colour
    again = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": "look at the 60-clip results"}).json()["task"]["id"]
    mcp(c, bob, "start_task", {"task": again})
    mcp(c, bob, "finish_task", {"task": again, "result": "Done looking. Want me to draft a plan for your sign-off?"})
    assert c.post(f"/tasks/{again}/reply", headers=H(kob), json={"text": "Approve"}).status_code == 200
    mcp(c, bob, "start_task", {"task": again})
    mcp(c, bob, "finish_task", {"task": again, "result": "The sound never reached Qwen in that run."})
    # an old report-style answer to your message: it folds after its first lines
    report = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": "summarize the run"}).json()["task"]["id"]
    mcp(c, bob, "start_task", {"task": report})
    mcp(c, bob, "finish_task", {"task": report, "result": "\n\n".join(f"Point {i}: " + "the clips were shifted and asked again. " * 6 for i in range(8))})
    # a reply that proposes runs is a decision: whole on its turn, its buttons in Needs you only
    gpu = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": "try both seeds?"}).json()["task"]["id"]
    mcp(c, bob, "start_task", {"task": gpu})
    mcp(c, bob, "finish_task", {"task": gpu, "result": "Both seeds need the graphics card, about 35 minutes each. Want me to run both seeds side by side?"})
    # another notebook, nothing waiting: the lead's update above the box, written with Markdown marks
    quiet = c.post("/labs", headers=H(kob), json={"name": "Quiet one", "question": "Does timing fail first?",
                                                  "members": [{"handle": "claudebob", "role": "lead"}]}).json()["id"]
    c.post("/cloud/key", headers=H(kob), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{quiet}", headers=H(kob), json={"runtime": "cloud", "cloud_rule": True})      # a machine: nothing waits on you
    on = c.post(f"/labs/{quiet}/tasks", headers=H(kob), json={"to": "claudebob", "what": "keep going"}).json()["task"]["id"]
    mcp(c, bob, "start_task", {"task": on})
    mcp(c, bob, "narrate", {"task": on, "say": "Reading the table", "where": "Where we are: building a **diagnostic procedure** for n**2 clips\nWho did what: claudebob read the runs\nWhat happens next: a plan for your OK"})
    return {"kob": kob, "lab": lab, "hey": hey, "handed": handed, "asked": asked, "yes": yes, "again": again, "report": report, "gpu": gpu, "quiet": quiet}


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
    assert pg.locator(cell + " .talkreply button.more").count() == 0
    # no stray words: a line a turn doesn't have (working, its reply before one came) is left out, never written "null"
    words = pg.eval_on_selector_all(".cell.turn", "els => els.map((e) => e.innerText)")
    assert words and not any("null" in w for w in words), words
    # its offer is answered here, in one tap: Yes / Not yet, not a pointer to Needs you
    assert pg.text_content(f'[data-k="close-yes-t{s["hey"]}"]') == "Yes"
    assert pg.is_visible(f'[data-k="close-no-t{s["hey"]}"]')
    body = pg.text_content(cell)
    assert "In Needs you" not in body and "proposes:" not in body
    # a long report folds after its first lines, with "more"
    rep = f"#c-t{s['report']} .talkreply"
    assert pg.locator(rep + " button.more").count() == 1 and "Point 7" not in pg.text_content(rep)
    # Show work holds the work, not the reply a second time
    tog = pg.locator(f'[data-k="work-t{s["hey"]}"]')
    if tog.count():
        tog.dispatch_event("click")
        pg.wait_for_selector(f"#w-t{s['hey']}")
    assert pg.text_content(cell).count("three places it can break") == 1
    # the Needs-you rows hold the agent-to-agent offer only
    rows = pg.eval_on_selector_all("#c-next .nrow", "els => els.map((e) => e.textContent)")
    assert not any("draft that plan" in r for r in rows), rows
    assert any("rerun seed 3" in r for r in rows), rows
    assert not errors, errors


def test_a_question_and_a_yes_stay_in_the_conversation(served):
    b, port, s = served
    pg = b.new_page(viewport={"width": 1440, "height": 900})
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", s["kob"])
    pg.goto(f"http://127.0.0.1:{port}/app#n/{s['lab']}")
    pg.reload(wait_until="load")
    # it asked with buttons: a question waits for you in Needs you, with its buttons; the turn says it in words and points there
    asked = f"#c-t{s['asked']}"
    pg.wait_for_selector(asked + ".turn .talkheld")
    assert pg.text_content(asked + " .talkheld").strip() == "claudebob asks you: “Start with Qwen 3B or MiniCPM?” · In Needs you"
    assert pg.locator(asked + " button:has-text('Qwen 3B')").count() == 0
    rows = pg.eval_on_selector_all("#c-next .nrow", "els => els.map((e) => e.textContent)")
    assert any("Qwen 3B or MiniCPM" in r for r in rows), rows
    # you said yes and it works on it again: its first reply stays, your yes under it, then that it's working
    yes = f"#c-t{s['yes']}"
    pg.wait_for_selector(yes + ".turn .talkreply")
    assert "The 60-clip table first." in pg.text_content(yes + " .talkreply")
    assert "Approve" in pg.text_content(yes + " .talk")
    assert "claudebob is working on it" in pg.text_content(yes + " .talkwork")
    assert pg.locator(f'[data-k="close-yes-t{s["yes"]}"]').count() == 0
    assert not errors, errors



THREAD = """sel => [...document.querySelectorAll(sel)].map(li => { const root = getComputedStyle(document.documentElement), b = li.querySelector('.thead b');
  const rgb = (v) => { const d = document.createElement('i'); d.style.color = v; document.body.append(d); const c = getComputedStyle(d).color; d.remove(); return c; };
  const nameEl = b.querySelector('.an') || b;
  return { head: b.textContent.trim(), name: getComputedStyle(nameEl).color, line: getComputedStyle(li).borderLeftColor, face: !!b.querySelector('.av'),
           ink: rgb(root.getPropertyValue('--ink')) }; })"""


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_who_said_what_in_a_thread_reads_by_colour(served, theme):
    """Dec 26: "lets show the difference using colors: you has a color, the agent too". Your entry: name and line in the
    ink, like your face. The agent's: its face, its name and its line in its own colour, the same in both."""
    b, port, s = served
    pg = b.new_page(viewport={"width": 1440, "height": 900}, color_scheme=theme)
    pg.set_default_timeout(20000)
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", s["kob"])
    pg.goto(f"http://127.0.0.1:{port}/app#n/{s['lab']}")
    pg.reload(wait_until="load")
    cell = f"#c-t{s['again']}"
    pg.wait_for_selector(cell + " .thread .tmsg.ag")
    you, bob = pg.evaluate(THREAD, cell + " .thread .tmsg.mine"), pg.evaluate(THREAD, cell + " .thread .tmsg.ag")
    assert you and you[0]["head"].startswith("You") and you[0]["name"] == you[0]["ink"] and you[0]["line"] == you[0]["ink"], you
    assert bob and bob[0]["head"] == "claudebob answered" and bob[0]["face"], bob
    assert bob[0]["name"] == bob[0]["line"] != bob[0]["ink"], bob


def opened(b, port, s, lab, w=1440, h=900):
    pg = b.new_page(viewport={"width": w, "height": h})
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", s["kob"])
    pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
    pg.reload(wait_until="load")
    return pg, errors


def test_a_run_proposal_stays_a_decision_in_needs_you(served):
    b, port, s = served
    pg, errors = opened(b, port, s, s["lab"])
    cell = f"#c-t{s['gpu']}"
    pg.wait_for_selector(cell + ".turn .talkreply")
    assert "Want me to run both seeds side by side?" in pg.text_content(cell + " .talkreply")      # the reply, whole
    assert pg.text_content(cell + " .talkheld").strip() == "In Needs you"                          # where its buttons are
    assert pg.locator(f'{cell} [data-k="close-yes-t{s["gpu"]}"]').count() == 0                     # not here too
    rows = pg.eval_on_selector_all("#c-next .nrow", "els => els.map((e) => e.textContent)")
    assert any("run both seeds side by side" in r for r in rows), rows
    assert not errors, errors


def test_the_update_above_the_box_shows_no_markdown_marks(served):
    b, port, s = served
    pg, errors = opened(b, port, s, s["quiet"])
    pg.wait_for_selector('.lv[data-line="goal"] .lvt')
    line = pg.text_content('.lv[data-line="goal"] .lvt')
    assert "building a diagnostic procedure for n**2 clips" in line, line      # bold marks gone, a power kept
    assert not errors, errors


def test_a_turn_fits_a_phone(served):
    b, port, s = served
    pg, errors = opened(b, port, s, s["lab"], 390, 844)
    cell = f"#c-t{s['hey']}"
    pg.wait_for_selector(cell + " .talkreply")
    pg.evaluate("sel => document.querySelector(sel).scrollIntoView({ block: 'center' })", cell)
    pg.wait_for_timeout(300)
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")          # no sideways scroll
    yes = pg.locator(f'[data-k="close-yes-t{s["hey"]}"]')
    assert yes.is_visible()
    bx, rx = yes.bounding_box()["x"], pg.locator(cell + " .talktext").bounding_box()["x"]
    assert abs(bx - rx) < 4, (bx, rx)                                                             # under the reply's text
    assert not errors, errors
