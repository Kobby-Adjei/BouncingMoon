"""The report, in Chrome, against a hub served here (Dec 18): Ask for changes and Listen beside Read; in the reader a
selected sentence takes a note, the notes go to the lead with the rest, and the revision shows as version 2 with version 1
one press away; Listen plays the report with the paragraph being read marked and its word highlighted. ElevenLabs is
faked: the hub's tests never call it."""
import base64
import json
import socket
import tempfile
import threading
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient

from relay import report as R
from relay.hub import create_app

ADMIN = "r-admin"
H = lambda t: {"Authorization": f"Bearer {t}"}
REPORT = """# Do separately trained models share one inner structure?

We trained two copies of a small model from different seeds and asked whether their layers line up. The short answer is
yes in the early layers and no at the end. Each claim below names the run it came from.

## What we found

Matching channels by reordering lines up about 20% of the early-layer signal (run ex_4f2a). A rotation lines up far more:
71% in layer 2 and 64% in layer 6 (run ex_9c10). In the last layer neither helps, and swapping it in breaks the model.

| layer | reorder | rotation |
|-------|---------|----------|
| 2 | 0.21 | 0.71 |
| 6 | 0.19 | 0.64 |
| 11 | 0.02 | 0.05 |

![Agreement by layer](agreement.png)

## What held up

- The early-layer match held under the skeptic's check with three more seeds.
- The rotation result held, but only for layers up to 8.
- The swap test failed: the borrowed final layer drops accuracy to chance.

## What's next

Test a rotation learned on one pair of seeds on a third copy, to see whether the shared structure is one structure or many.
"""


def frame_mp3(seconds):
    """Silence as a real MPEG-1 layer III stream (64 kbps, 44.1 kHz, mono): a browser plays it."""
    frames = max(1, int(seconds * 44100 / 1152))
    return (b"\xff\xfb\x50\xc4" + b"\x00" * 204) * frames


class FakeEleven:
    def __init__(self):
        self.calls = []

    def __call__(self, method, path, key, body=None, timeout=90):
        self.calls.append((method, path))
        if path == "/v1/user":
            return {}
        text = body["text"]
        time.sleep(0.4)                                  # a request takes a moment: the progress shows
        return {"audio_base64": base64.b64encode(frame_mp3(len(text) * 0.06)).decode(),
                "alignment": {"characters": list(text), "character_start_times_seconds": [k * 0.06 for k in range(len(text))],
                              "character_end_times_seconds": [(k + 1) * 0.06 for k in range(len(text))]}}


def make_hub(data_dir=None, key=True, ask=False, revised=False):
    """A notebook at its last step with the lead's report.md: (app, kobby's token, the lab id, the report's file id).
    key: kobby's ElevenLabs key is in Keys. ask: kobby asked for changes. revised: the lead's version 2 is in."""
    app = create_app(data_dir=data_dir or tempfile.mkdtemp(), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    bob = c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"]
    c.post("/agents", headers=H(kob), json={"handle": "my-codex"})
    lab = c.post("/labs", headers=H(kob), json={"name": "Shared inner structure", "question": "Do separately trained models share one structure?",
                                                "members": [{"handle": "claudebob", "role": "lead"}, {"handle": "my-codex", "role": "skeptic"}]}).json()["id"]
    with app.state.store.tx() as db:
        steps = json.loads(db.execute("SELECT steps FROM labs WHERE id=?", (lab,)).fetchone()["steps"] or "[]")
        db.execute("UPDATE labs SET step=?, waiting=0 WHERE id=?", (max(0, len(steps) - 1), lab))
    n = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Write the final report."}).json()["task"]["id"]
    c.post(f"/tasks/{n}/start", headers=H(bob))
    m = app.state.files.from_text("claudebob", "report.md", REPORT)
    app.state.tasks.finish("claudebob", n, "The final report: early layers line up, the last doesn't.", [m["id"]])
    fid = m["id"]
    if key:
        app.state.vault.add("kobby", R.KEY_KIND, "api.elevenlabs.io", "sk_test_browser_000000")
    if ask or revised:
        t = c.post(f"/labs/{lab}/report/changes", headers=H(kob), json={"file": fid, "text": "Make the summary shorter.",
              "notes": [{"quote": "The short answer is yes in the early layers and no at the end.", "text": "Say how much, with the numbers."}]}).json()["task"]
        if revised:
            c.post(f"/tasks/{t}/start", headers=H(bob))
            m2 = app.state.files.from_text("claudebob", "report.md", REPORT.replace(
                "The short answer is\nyes in the early layers and no at the end.", "The short answer: early layers line up\n(71% with a rotation), the last layer doesn't (5%)."))
            app.state.tasks.finish("claudebob", t, "Shortened the summary and put the numbers in it.\nThe rest is as it was.", [m2["id"]])
            fid = m2["id"]
    while app.state.files.run_once():                    # the hub reads each file once (its worker is off here)
        pass
    return app, kob, lab, fid


def serve(app):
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
    return server, thread, port


@pytest.fixture
def chrome():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch(channel="chrome")
        except Exception as e:
            if "is not found" not in str(e):
                raise
            pytest.skip(f"no Chrome: {e}")
        yield b
        b.close()


def until(pg, js, tries=150):
    for _ in range(tries):
        if pg.evaluate(js):
            return
        pg.wait_for_timeout(100)
    raise AssertionError(f"never held: {js}")


def opened(b, port, kob, lab, width=1440):
    pg = b.new_page(viewport={"width": width, "height": 900})
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
    pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
    pg.reload(wait_until="load")
    pg.wait_for_selector('[data-k="report-read"]')
    return pg, errors


def select_text(pg, text):
    """Select these words in the reader, as a person dragging over them would."""
    pg.evaluate("""t => { const w = document.createTreeWalker(document.querySelector('.rdbody'), NodeFilter.SHOW_TEXT); let n;
      while ((n = w.nextNode())) { const i = n.data.indexOf(t); if (i >= 0) { const r = document.createRange(); r.setStart(n, i); r.setEnd(n, i + t.length);
        const s = getSelection(); s.removeAllRanges(); s.addRange(r); return; } } throw new Error('not found: ' + t); }""", text)


def test_no_key_says_so_and_a_note_on_a_sentence_goes_to_the_lead(chrome, monkeypatch):
    monkeypatch.setattr(R, "_http", FakeEleven())
    app, kob, lab, fid = make_hub(key=False)
    server, thread, port = serve(app)
    try:
        pg, errors = opened(chrome, port, kob, lab)
        until(pg, "!!document.querySelector('[data-k=\"report-changes\"]')")
        assert pg.text_content('[data-k="report-listen"]') == "Add your ElevenLabs key to listen"
        pg.click('[data-k="report-listen"]')                                   # opens Keys, at ElevenLabs, its form open
        pg.wait_for_selector('dialog[open] [data-key="elevenlabs"] form input')
        pg.keyboard.press("Escape")                                           # the form, then the sheet
        pg.keyboard.press("Escape")
        pg.wait_for_selector("dialog[open]", state="detached")
        pg.click('[data-k="report-read"]')
        pg.wait_for_selector(".reader .rdbody h1")
        assert pg.text_content('[data-k="reader-listen"]') == "Add your ElevenLabs key to listen"
        select_text(pg, "The short answer is yes in the early layers and no at the end.")
        pg.wait_for_selector('[data-k="reader-add-note"]:not([hidden])')
        pg.click('[data-k="reader-add-note"]')
        pg.fill('[data-k="reader-note-text"]', "Say how much, with the numbers.")
        pg.click('[data-k="reader-note-add"]')
        pg.wait_for_selector('[data-k="reader-notes"] li')
        assert "The short answer is yes" in pg.text_content('[data-k="reader-notes"] li blockquote')
        pg.fill('[data-k="reader-changes-text"]', "Make the summary shorter.")
        pg.click('[data-k="reader-changes-send"]')
        pg.wait_for_selector('[data-k="reader-changes-said"]')
        assert pg.text_content('[data-k="reader-changes-said"]').startswith("Sent to claudebob.")
        with app.state.store.ro() as db:
            t = db.execute("SELECT * FROM lab_tasks WHERE purpose='report' ORDER BY id DESC LIMIT 1").fetchone()
        assert "On “The short answer is yes in the early layers and no at the end.”: Say how much, with the numbers." in t["what"]
        pg.click('[data-k="reader-close"]')
        until(pg, "!!document.querySelector('[data-k=\"report-asking\"]')")
        assert "claudebob has the changes you asked for" in pg.text_content('[data-k="report-asking"]')
        assert not errors, errors
    finally:
        server.should_exit = True
        thread.join(10)


def test_version_2_shows_what_changed_with_version_1_a_press_away_and_listen_plays_with_the_words_marked(chrome, monkeypatch):
    fake = FakeEleven()
    monkeypatch.setattr(R, "_http", fake)
    app, kob, lab, fid = make_hub(revised=True)
    server, thread, port = serve(app)
    try:
        pg, errors = opened(chrome, port, kob, lab)
        until(pg, "!!document.querySelector('[data-k=\"report-v1\"]')")
        line = pg.text_content('[data-k="report-version"]')
        assert line.startswith("Version 2 · ") and "what changed: Shortened the summary and put the numbers in it." in line and line.endswith("Version 1")
        pg.click('[data-k="report-v1"]')                                       # version 1, one press away
        pg.wait_for_selector(".reader .rdbody h1")
        assert "version 1" in pg.text_content(".rdname") and "The short answer is" in pg.text_content(".rdbody")
        assert not pg.query_selector('[data-k="reader-changes"]')              # changes are asked of the newest version
        pg.click('[data-k="reader-close"]')
        pg.click('[data-k="report-listen"]')                                   # Listen: made once, then it plays
        pg.wait_for_selector('[data-k="reader-making"]')
        assert "Making the audio… paragraph" in pg.text_content('[data-k="reader-making"]')
        pg.wait_for_selector('[data-k="reader-play"]', timeout=30000)
        pg.click('[data-k="reader-next"]')
        pg.click('[data-k="reader-next"]')
        until(pg, "!!document.querySelector('.rdbody .rdnow')")
        assert pg.evaluate("CSS.highlights.has('rdword')")
        now = pg.evaluate("document.querySelector('.rdbody .rdnow').tagName")
        assert now in ("P", "H2", "H1", "LI")
        assert len([k for k in fake.calls if k[0] == "POST"]) >= 1
        assert pg.evaluate("[...document.querySelectorAll('.rdbar *')].every((e) => !e.textContent.trim() || e.children.length"
                           " || parseFloat(getComputedStyle(e).fontSize) >= 13.5)")
        assert not errors, errors
    finally:
        server.should_exit = True
        thread.join(10)
