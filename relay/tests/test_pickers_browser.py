"""The Dec 24 dive into selection: pickers and drop-downs, in Chrome against a hub served here.

- A menu opened inside a pinned sheet (Agents in this notebook, Notebooks, Import work, Notifications) scrolls: the
  sheet's own "no scroll" rule caught the menu too, so a long list showed a sliver and only the arrow keys went past it.
- A short sheet doesn't squeeze its menu to a sliver: the list may reach past the sheet's top or bottom.
- Adding an agent is one list: the agents on this hub, one press each, then a new one by its logo. Adding one from the
  notebook's sheet stays in that sheet, its new row ready for its role (it jumped to the hub-wide list, in rename).
- The company of an agent on your keys, and Claude Code or Codex, are picked by their logos, with the keyboard too.
- Escape on a wide screen leaves the contents beside the notebook (a phone's hidden scrim was pressed, and shut them).
"""
import socket
import tempfile
import threading
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient

from relay.hub import create_app

H = lambda t: {"Authorization": f"Bearer {t}"}
HUB = ["claude-code-pc", "claudemath", "codex-pc", "gemini-audio", "glmnewguy", "kimiguy", "lessbusy", "my-codex"]


@pytest.fixture(scope="module")
def served():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token="adm", hosted_workers=False, file_threads=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H("adm"), json={"handle": "kobby"}).json()["token"]
    for a in ["claudebob", *HUB]:
        c.post("/agents", headers=H(kob), json={"handle": a})
    lab = c.post("/labs", headers=H(kob), json={"name": "Surgical skill transfer", "question": "Can edits move a skill?",
                                               "members": [{"handle": "claudebob", "role": "lead"}]}).json()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    try:
        with sync_api.sync_playwright() as p:
            try:
                b = p.chromium.launch(channel="chrome")
            except Exception as e:
                if "is not found" not in str(e):
                    raise
                pytest.skip(f"no Chrome: {e}")
            yield b, port, kob, lab["id"]
            b.close()
    finally:
        server.should_exit = True


def opened(b, port, kob, lab, w=1280, h=760):
    ctx = b.new_context(viewport={"width": w, "height": h})
    pg = ctx.new_page()
    pg.set_default_timeout(30000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
    pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
    pg.reload(wait_until="load")
    pg.wait_for_selector(".cell")
    return ctx, pg, errors


def agents_sheet(pg):
    pg.click('[data-k="m-Agents"]')
    pg.get_by_role("menuitem", name="Agents in this notebook…").click()
    pg.wait_for_selector('dialog[open] [data-k="agents-add"]')


def test_a_long_menu_in_a_short_sheet_is_reached_by_the_mouse(served):
    b, port, kob, lab = served
    ctx, pg, errors = opened(b, port, kob, lab, 1280, 640)
    agents_sheet(pg)
    pg.click('[data-k="agents-add"]')
    m = pg.locator(".menu")
    m.wait_for()
    box = m.evaluate("e => ({ over: getComputedStyle(e).overflowY, h: e.clientHeight, all: e.scrollHeight })")
    assert box["over"] == "auto", box                          # it scrolls (the sheet's overflow: hidden caught it)
    assert box["h"] >= min(box["all"], 300), box               # and is not squeezed into the sheet's few rows (it was 131px of 485)
    last = pg.get_by_role("menuitem", name="On your keys…")
    m.hover()
    for _ in range(10):                                        # the wheel brings the last item into the list
        pg.mouse.wheel(0, 200)
    pg.wait_for_timeout(200)
    r, mr = last.bounding_box(), m.bounding_box()
    assert mr["y"] <= r["y"] and r["y"] + r["height"] <= mr["y"] + mr["height"] + 1, (r, mr)
    assert not errors, errors
    ctx.close()


def test_adding_an_agent_is_one_list_and_the_sheet_stays(served):
    b, port, kob, lab = served
    ctx, pg, errors = opened(b, port, kob, lab)
    pg.click('[data-k="m-Agents"]')
    pg.get_by_role("menuitem", name="Add an agent").click()
    names = pg.eval_on_selector_all(".menu [role=menuitem]", "bs => bs.map(b => b.querySelector('.ml > span:last-child').textContent.trim())")
    assert names == [*HUB, "Claude Code on a computer…", "Codex on a computer…", "On your keys…"], names    # no "One already on this hub…" hop
    assert pg.locator(".menu [role=menuitem] .av.logo").count() >= 2                # a new one by its logo, not a word
    pg.keyboard.press("Escape")
    agents_sheet(pg)
    pg.click('[data-k="agents-add"]')
    pg.get_by_role("menuitem", name="gemini-audio").click()
    pg.wait_for_selector('dialog[open] [data-agent="gemini-audio"]')
    assert pg.locator("dialog[open] h2").first.text_content() == "Agents in this notebook"     # still here, not the hub-wide list
    pg.wait_for_function("document.activeElement && document.activeElement.dataset.k === 'member-gemini-audio'")    # its role is one press away
    assert not errors, errors
    ctx.close()


def test_company_and_app_are_picked_by_logo_with_the_keyboard_too(served):
    b, port, kob, lab = served
    ctx, pg, errors = opened(b, port, kob, lab)
    pg.click('[data-k="m-Agents"]')
    pg.get_by_role("menuitem", name="Add an agent").click()
    pg.get_by_role("menuitem", name="On your keys…").click()
    group = pg.get_by_role("radiogroup", name="Company")
    group.wait_for()
    tiles = group.get_by_role("radio")
    assert tiles.count() == 6 and group.locator(".av.logo").count() == 5            # five logos and a server mark
    tops = tiles.evaluate_all("ts => new Set(ts.map(t => Math.round(t.getBoundingClientRect().top))).size")
    assert tops == 1, tops                                                          # one row
    group.get_by_role("radio", name="Anthropic").focus()
    pg.keyboard.press("ArrowRight")
    pg.keyboard.press("ArrowRight")
    assert group.get_by_role("radio", name="Google").get_attribute("aria-checked") == "true"
    pg.wait_for_function("document.querySelector('dialog[open] .agent-handle input').value.startsWith('gemini')")    # the rest follows the choice
    pg.keyboard.press("Escape")
    pg.wait_for_selector("dialog[open]", state="detached")
    pg.click('[data-k="m-Agents"]')
    pg.get_by_role("menuitem", name="Add an agent").click()
    pg.get_by_role("menuitem", name="Codex on a computer…").click()
    which = pg.get_by_role("radiogroup", name="Which one")
    which.wait_for()
    assert which.get_by_role("radio", name="Codex").get_attribute("aria-checked") == "true"     # the one asked for
    assert pg.evaluate("document.activeElement.dataset.v") == "codex"                         # and the keyboard starts on it
    assert pg.input_value("dialog[open] .agent-handle input").startswith("codex-")
    assert not errors, errors
    ctx.close()


def test_escape_on_a_wide_screen_keeps_the_contents(served):
    b, port, kob, lab = served
    ctx, pg, errors = opened(b, port, kob, lab)
    w = lambda: pg.eval_on_selector("aside.side, .side", "e => e.offsetWidth")
    before = w()
    assert before > 150
    pg.keyboard.press("Escape")
    pg.wait_for_timeout(300)
    assert w() == before
    assert not errors, errors
    ctx.close()
