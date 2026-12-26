"""The colour hierarchy as Chrome draws it, in both themes, against a hub served here: in a cell a person gave an agent,
your own face is a solid ink disc with a paper letter, a working face shows only its amber ring (no grey line inside it),
a done face keeps its --ink2 ring; and while the Waits on you line shows its blue press Send stays quiet, but in answer
mode the Answer button is the filled blue press again, with a placeholder that reads on the wash."""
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


def scenario(c):
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    bob = c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"]
    lab = c.post("/labs", headers=H(kob), json={"name": "Shared structure", "question": "Do models share one inner structure?",
                                                "members": [{"handle": "claudebob", "role": "lead"}]}).json()["id"]
    give = lambda what: c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": what}).json()["task"]["id"]
    done = give("Look at layer 3.")
    mcp(c, bob, "start_task", {"task": done})
    mcp(c, bob, "finish_task", {"task": done, "result": "Layer 3 agrees on 23% of directions."})
    working = give("Check seeds 3 to 5.")
    mcp(c, bob, "start_task", {"task": working})
    mcp(c, bob, "narrate", {"task": working, "say": "Seeds 3 and 4 agree; running seed 5 now"})
    for i in range(6):                    # enough cells that the Needs you row scrolls out of sight, and the box's line shows its press
        n = give(f"Look at layer {4 + i}.")
        mcp(c, bob, "start_task", {"task": n})
        mcp(c, bob, "finish_task", {"task": n, "result": f"Layer {4 + i} agrees on {24 + i}%.\n\n" + "More detail. " * 40})
    asks = give("Plan the pass rule.")
    mcp(c, bob, "start_task", {"task": asks})
    mcp(c, bob, "ask_person", {"task": asks, "question": "How close to the model's own layer counts as a pass?", "options": ["80% of the gap", "90% of the gap"]})
    return {"kob": kob, "lab": lab, "done": done, "working": working}


@pytest.fixture(scope="module")
def served():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token=ADMIN, file_threads=False, hosted_workers=False)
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


# contrast of two computed colours, and a token's computed colour, measured in the page itself
PROBE = r"""(sel) => {
  const rgb = (c) => c.match(/[\d.]+/g).slice(0, 3).map(Number);
  const lum = (c) => { const v = rgb(c).map((x) => { x /= 255; return x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4; });
    return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]; };
  const ratio = (a, b) => { const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x); return (hi + 0.05) / (lo + 0.05); };
  const tok = (n) => { const d = document.createElement("i"); d.style.color = `var(--${n})`; document.body.append(d); const c = getComputedStyle(d).color; d.remove(); return c; };
  const el = document.querySelector(sel), s = getComputedStyle(el);
  return { color: s.color, bg: s.backgroundColor, shadow: s.boxShadow, ratio: ratio(s.color, s.backgroundColor),
           ink: tok("ink"), ink2: tok("ink2"), blue: tok("blue"), text: el.textContent.trim(), cls: el.className };
}"""


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_faces_and_the_one_blue_press_keep_their_colours(served, theme):
    b, port, s = served
    pg = b.new_page(viewport={"width": 1440, "height": 900}, color_scheme=theme)
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", s["kob"])
    pg.goto(f"http://127.0.0.1:{port}/app#n/{s['lab']}")
    pg.reload(wait_until="load")
    working, done = f"#c-t{s['working']} .say", f"#c-t{s['done']} .say"
    pg.wait_for_selector(working + " > .outcome > .av.busy")
    probe = lambda sel: pg.evaluate(PROBE, sel)
    # your own face: a solid ink disc, its letter in the paper colour, no ring drawn on it
    me = probe(working + " .sayline > .av.me")
    assert me["bg"] == me["ink"] and me["ratio"] >= 4.5 and me["shadow"] == "none", me
    # a working face: its amber ring only, no grey line inside it
    busy = probe(working + " > .outcome > .av.busy")
    assert busy["shadow"] == "none", busy
    # a done face: the letter a step back, the ring the --ink2 line (a graphic at 3:1 or more)
    face = probe(f"#c-t{s['done']} .talkreply > .av:not(.me)")          # your message's answer: its reply leads with the face
    assert face["color"] == face["ink2"] and face["ink2"] in face["shadow"] and "1.5px" in face["shadow"], face
    # the Waits on you line shows its blue press (the Needs you row out of sight), so Send is quiet while the box is empty
    pg.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
    pg.wait_for_selector(".askhead .lvneed .lvacts .btn.primary:not([hidden])")
    send = probe('[data-k="ask-send"]')
    assert send["bg"] != send["blue"], send
    # answer mode: the Waits on you line goes, and Answer is the filled blue press again, its placeholder --ink2 on the wash
    pg.evaluate("""() => document.querySelector('[data-k="ask-as-answer"]').click()""")
    pg.wait_for_selector(".askform.waiting")
    for _ in range(40):                   # the press eases from quiet to blue: read it once it settles
        send = probe('[data-k="ask-send"]')
        if send["bg"] == send["blue"]:
            break
        time.sleep(0.1)
    assert send["bg"] == send["blue"] and send["ratio"] >= 4.5 and send["text"] == "Answer", send
    ph = pg.evaluate("""() => getComputedStyle(document.querySelector('.askta'), '::placeholder').color""")
    assert ph == send["ink2"], (ph, send["ink2"])
    assert not errors, errors
