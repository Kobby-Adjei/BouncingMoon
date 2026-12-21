"""Start from your work, in Chrome: a ZIP and a CSV dropped on the New screen. The ZIP is read first (the Reading sheet),
the notebook is made by its tap with its agents waiting, the CSV goes in, and only then does the notebook start: at that
moment the lead's briefing already points at both, and no task has started yet."""
import base64
import socket
import tempfile
import threading
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient

from relay.hub import create_app
from relay.tests.test_imports import project, zip_of

ADMIN = "x-admin"
H = lambda t: {"Authorization": f"Bearer {t}"}
CSV = b"listener,first,score\n" + b"a,left,0.71\n" * 40


@pytest.fixture(scope="module")
def served():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token=ADMIN, file_threads=True)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    inv = c.post("/helpers/invite", headers=H(kob), json={"name": "cc", "app": "claude-code"}).json()
    cc = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    c.put("/agents/me/listener", headers=H(cc), json={"app": "claude-code"})   # a helper listening: a task would wake it
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    try:
        with sync_api.sync_playwright() as p:
            try:
                b = p.chromium.launch(channel="chrome")
            except Exception as e:
                if "is not found" not in str(e):
                    raise
                pytest.skip(f"no Chrome: {e}")
            yield b, port, kob, app
            b.close()
    finally:
        server.should_exit = True
        t.join(10)


DROP = """([zip, csv]) => {
  const bytes = (b64) => Uint8Array.from(atob(b64), (ch) => ch.charCodeAt(0));
  const dt = new DataTransfer();
  dt.items.add(new File([bytes(zip)], "sound-order-study.zip", { type: "application/zip" }));
  dt.items.add(new File([bytes(csv)], "listener-scores.csv", { type: "text/csv" }));
  const zone = document.querySelector('[data-k="new-work-drop"]');
  zone.dispatchEvent(new DragEvent("dragover", { dataTransfer: dt, bubbles: true, cancelable: true }));
  zone.dispatchEvent(new DragEvent("drop", { dataTransfer: dt, bubbles: true, cancelable: true }));
}"""


def test_a_zip_and_a_csv_dropped_on_the_new_screen_are_in_the_briefing_before_the_first_task(served):
    b, port, kob, app = served
    labs = app.state.labs
    at_start = {}
    begin = labs.begin

    def begin_seen(me, lab_id):                   # the moment the notebook starts: what the lead would read, and the tasks
        at_start["briefing"] = labs.briefing("cc", lab_id)
        with app.state.store.ro() as db:
            at_start["tasks"] = db.execute("SELECT COUNT(*) FROM lab_tasks WHERE lab=?", (lab_id,)).fetchone()[0]
        return begin(me, lab_id)
    labs.begin = begin_seen
    try:
        run(b, port, kob, app, at_start)
    finally:
        labs.begin = begin


def run(b, port, kob, app, at_start):
    pg = b.new_page(viewport={"width": 1440, "height": 900})
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
    pg.goto(f"http://127.0.0.1:{port}/app#new")
    pg.reload(wait_until="load")
    pg.fill("textarea.qfield", "Can frontier models tell which of two sounds came first?")
    pg.evaluate(DROP, [base64.b64encode(zip_of(project())).decode(), base64.b64encode(CSV).decode()])
    rows = pg.locator('[data-k="new-work-list"] li')
    assert rows.count() == 2
    assert "Read first" in rows.nth(0).inner_text() and "File" in rows.nth(1).inner_text()   # the ZIP is read, the CSV goes in
    assert pg.locator('[data-k="start-says"]').inner_text() == "Agents start once your work is in."
    if not pg.locator('[data-k="role-cc"]').count():               # the helper on the team, as its lead
        if pg.locator('[data-k="team-more"]').count():
            pg.click('[data-k="team-more"]')
        pg.click('[data-k="add-cc"]')
    pg.click('[data-k="start-btn"]')
    yes = pg.locator('dialog[open] [data-k="import-yes"]')       # the Reading sheet: nothing is made before its tap
    yes.wait_for()
    with app.state.store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM labs").fetchone()[0] == 0
    yes.click()
    pg.wait_for_url("**/app#n/lab_*")
    lab_id = pg.url.split("#n/")[1].split("/")[0]
    for _ in range(200):
        if at_start:
            break
        time.sleep(0.05)
    assert at_start, "the notebook never started"
    assert at_start["tasks"] == 0                                  # nothing had started when the briefing was read
    brief = at_start["briefing"]
    assert "What the person brought" in brief
    assert "listener-scores.csv" in brief                          # the CSV, uploaded after the import was made
    assert "script code/run.py" in brief and "imported sound-order-study.zip" in brief     # the ZIP, as imported
    assert "a,left,0.71" not in brief                              # pointers, never the file's contents
    with app.state.store.ro() as db:
        r = db.execute("SELECT waiting, question FROM labs WHERE id=?", (lab_id,)).fetchone()
        assert r["waiting"] == 0 and r["question"] == "Can frontier models tell which of two sounds came first?"
        lead = db.execute("SELECT role FROM lab_members WHERE lab=? AND handle='cc'", (lab_id,)).fetchone()
        assert lead and lead["role"] == "lead"
    for _ in range(200):                                           # and then the lead's first task
        with app.state.store.ro() as db:
            if db.execute("SELECT COUNT(*) FROM lab_tasks WHERE lab=? AND owner='cc'", (lab_id,)).fetchone()[0]:
                break
        time.sleep(0.05)
    else:
        raise AssertionError("the lead was never given its first task")
    assert not errors, errors


def test_closing_the_reading_sheet_while_it_makes_the_notebook_still_finishes_the_new_screen(served):
    """The tap is in flight when the sheet is closed (✕ or Escape): the notebook is still made, and the New screen goes on
    with it (the CSV in, then Start), never stopping half done for a second Start to make another."""
    b, port, kob, app = served
    with app.state.store.ro() as db:
        before = db.execute("SELECT COUNT(*) FROM labs").fetchone()[0]
    pg = b.new_page(viewport={"width": 1440, "height": 900})
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
    pg.goto(f"http://127.0.0.1:{port}/app#new")
    pg.reload(wait_until="load")
    pg.fill("textarea.qfield", "Does the order of two sounds change what people hear?")
    pg.evaluate(DROP, [base64.b64encode(zip_of(project())).decode(), base64.b64encode(CSV).decode()])
    pg.route("**/imports/*/make", lambda r: (time.sleep(1.5), r.continue_()))      # a slow make: the sheet is closed meanwhile
    pg.click('[data-k="start-btn"]')
    pg.locator('dialog[open] [data-k="import-yes"]').click()
    pg.keyboard.press("Escape")
    pg.wait_for_url("**/app#n/lab_*")
    lab_id = pg.url.split("#n/")[1].split("/")[0]
    with app.state.store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM labs").fetchone()[0] == before + 1          # one notebook, not two
        assert db.execute("SELECT waiting FROM labs WHERE id=?", (lab_id,)).fetchone()["waiting"] == 0     # started
        assert db.execute("SELECT COUNT(*) FROM lab_files f JOIN media m ON m.id=f.file WHERE f.lab=? AND m.name='listener-scores.csv'",
                          (lab_id,)).fetchone()[0] == 1                                     # and the CSV went in
    assert not errors, errors


def test_a_zip_dropped_on_import_work_over_the_new_screen_stays_with_that_sheet(served):
    """Import work opened from File › Open… while the New screen is underneath: a ZIP dropped on its drop zone is that
    sheet's, never also added to the New screen's work."""
    b, port, kob, app = served
    pg = b.new_page(viewport={"width": 1440, "height": 900})
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
    pg.goto(f"http://127.0.0.1:{port}/app#new")
    pg.reload(wait_until="load")
    pg.locator('[data-k="new-work-drop"]').wait_for()
    pg.get_by_role("button", name="File", exact=True).click()
    pg.get_by_text("Open…", exact=True).first.click()
    pg.click('[data-k="open-import"]')
    zone = pg.locator('dialog[open] [data-k="import-drop"]')
    zone.wait_for()
    pg.evaluate("""(zip) => { const dt = new DataTransfer();
      dt.items.add(new File([Uint8Array.from(atob(zip), (ch) => ch.charCodeAt(0))], "work.zip", { type: "application/zip" }));
      const z = document.querySelector('dialog[open] [data-k="import-drop"]');
      z.dispatchEvent(new DragEvent("dragover", { dataTransfer: dt, bubbles: true, cancelable: true }));
      z.dispatchEvent(new DragEvent("drop", { dataTransfer: dt, bubbles: true, cancelable: true })); }""",
                base64.b64encode(zip_of(project())).decode())
    assert "work.zip" in pg.locator('dialog[open] [data-k="import-chosen"]').inner_text()       # the sheet has it
    assert pg.locator('[data-k="new-work-list"] li').count() == 0                               # the New screen doesn't
    assert not errors, errors
