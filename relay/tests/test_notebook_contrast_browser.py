"""The rest of the notebook reads in order of what matters, in Chrome against a hub served here (Dec 26: "look at the
rest of the notebook for contrast issues"). Per view, what must and must not be there:
- a proposed run: one blue press (Approve and run) and the word "Needs you"; its note in ink; every other choice a quiet link;
- an idea's notes about its locked test: sentences in the text face, never the monospace stamp;
- a drafted test: a form a step below the findings (16px sans, not 18px serif); a mark leading a sentence sits on its line;
- the contents sidebar: an idea's standing is one line under its title, never a narrow wrapped column beside it."""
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
    mcp(c, bob, "propose_hypothesis", {"lab": lab, "text": "Muting the audio lowers timing accuracy more than blurring the video",
                                       "why": "From the 60-clip run", "metric": "acc", "arm": "muted", "baseline": "blurred", "higher": False})
    t = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": "test the muting idea"}).json()["task"]["id"]
    mcp(c, bob, "start_task", {"task": t})
    mcp(c, bob, "run_experiment", {"lab": lab, "task": t, "title": "Muted vs blurred on 60 clips", "code": "print('METRIC name=acc value=0.5 arm=muted seed=0')", "minutes": 5})
    return {"kob": kob, "lab": lab}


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


COLORS = """sel => [...document.querySelectorAll(sel)].map(e => { const root = getComputedStyle(document.documentElement);
  const rgb = (v) => { const d = document.createElement('i'); d.style.color = v; document.body.append(d); const c = getComputedStyle(d).color; d.remove(); return c; };
  const cs = getComputedStyle(e);
  return { text: e.textContent.trim(), color: cs.color, size: parseFloat(cs.fontSize), font: cs.fontFamily,
           ink: rgb(root.getPropertyValue('--ink')), ink2: rgb(root.getPropertyValue('--ink2')), blue: rgb(root.getPropertyValue('--blue')),
           sans: getComputedStyle(document.body).fontFamily }; })"""


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_each_view_keeps_one_loud_thing(served, theme):
    b, port, s = served
    pg = b.new_page(viewport={"width": 1440, "height": 900}, color_scheme=theme)
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", s["kob"])
    pg.goto(f"http://127.0.0.1:{port}/app#n/{s['lab']}")
    pg.reload(wait_until="load")
    pg.locator("[data-k^='decline-']").first.wait_for()
    # a proposed run: the note in ink, and every choice but Approve and run a quiet link
    note = pg.evaluate(COLORS, ".checks .lnote")
    assert len(note) == 1 and note[0]["color"] == note[0]["ink"], note
    quiet = pg.evaluate(COLORS, "[data-k^='decline-'], [data-k^='goto-draft-'], [data-k^='approve-auto-'], [data-k^='approve-on-']")
    assert quiet and all(q["color"] == q["ink2"] for q in quiet), quiet
    assert pg.locator("button.btn.primary[data-k^='approve-']").count() == 1
    # an idea's note about its locked test reads as a sentence: the text face
    notes = pg.evaluate(COLORS, ".lock.relock > span")
    assert notes and all(n["font"] == n["sans"] for n in notes), notes
    # the drafted test is a step below the findings, and a mark leading a sentence sits on its first line
    form = pg.evaluate(COLORS, ".tsent")
    assert form and form[0]["size"] == 16 and form[0]["font"] == form[0]["sans"], form
    marks = pg.evaluate("""() => [...document.querySelectorAll('p > .mk:first-child')].map(m => { const p = m.parentElement.getBoundingClientRect(),
      r = m.getBoundingClientRect(), lh = parseFloat(getComputedStyle(m.parentElement).lineHeight) || 24; return { top: r.top - p.top, bottom: r.bottom - p.top, lh }; })""")
    assert marks and all(m["bottom"] <= m["lh"] + 2 for m in marks), marks
    # the sidebar: an idea's standing is one line, under its title
    rows = pg.evaluate("""() => [...document.querySelectorAll('.toc a')].filter(a => a.querySelector(':scope > .st.sw')).map(a => {
      const t = a.querySelector('span:first-child').getBoundingClientRect(), w = a.querySelector(':scope > .st.sw'), r = w.getBoundingClientRect();
      return { text: w.textContent, below: r.top >= t.bottom - 1, lines: Math.round(r.height / parseFloat(getComputedStyle(w).lineHeight)) }; })""")
    assert rows and all(r["below"] and r["lines"] == 1 for r in rows), rows
    assert not errors, errors
