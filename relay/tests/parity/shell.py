"""PR 1 of the redesign, the shell: the top bar, the menus, ⌘K, the side rail and the contents. One check per feature
row it touches (bench/notebook-feature-map.md): H, T, F, E, V, I, R, A, HP, AC, AM, the shell's keys (K1, K3, K12, K18),
S, N2, N10-N12, SH1-SH3, SH7's web search, CS7, OS4-OS13, BG25, ST12; then the founder's rules for the top bar and the
menus, and ⌘K itself. A check passes when the element or the hub call it names appears.

    python3 -m relay.tests.parity.shell            # every check; exit code 1 if any fails
    python3 -m relay.tests.parity.shell H6 S4      # only these rows

Calls that would start real work outside the hub (a cloud run, a key checked with its company, arXiv) are answered
here, so nothing leaves this machine; the check is that the app sent them."""
import json
import re
import sys
import time
import traceback

from playwright.sync_api import sync_playwright

from .seed import Hub, seed

RESULTS = []


class _Sent:
    def __init__(self, waiting):
        self._waiting = waiting

    def __enter__(self):
        self._info = self._waiting.__enter__()
        return self

    def __exit__(self, *exc):
        return self._waiting.__exit__(*exc)

    @property
    def value(self):                             # the request that was sent
        return self._info.value.request


class Shell:
    def __init__(self, hub, s, browser):
        self.hub, self.s, self.b, self.U = hub, s, browser, hub.url
        self.L, self.L2, self.L3, self.L4 = s["L"], s["L2"], s["L3"], s["L4"]

    # ---- a signed-in page
    def page(self, who, w=1440, h=900, phone=False, init=""):
        # no service worker: every call goes straight to the hub, where a check can see it and answer it (the kept copy is
        # the phone PR's to check). Each load starts clean: no drafts or half-written text kept from the check before.
        ctx = self.b.new_context(viewport={"width": w, "height": h}, accept_downloads=True, service_workers="block",
                                 **({"is_mobile": True, "has_touch": True, "device_scale_factor": 2} if phone else {}))
        ctx.add_init_script(f"try {{ localStorage.setItem('relay_key', {json.dumps(self.s['t'][who])}); localStorage.removeItem('relay_out'); }} catch (e) {{}}"
                            "try { for (const k of Object.keys(localStorage)) if (/^bm_(drafts|edit|ask)_/.test(k)) localStorage.removeItem(k); } catch (e) {}" + init)
        pg = ctx.new_page()
        pg.set_default_timeout(8000)
        return pg

    def fresh(self, pg, lab=None, hash_=None, wait="#c-title"):
        pg.goto("about:blank")
        pg.goto(f"{self.U}/app#{hash_ if hash_ is not None else 'n/' + (lab or self.L)}")
        pg.wait_for_selector("header.top")
        if wait:
            pg.wait_for_selector(wait)
        return pg

    # ---- the helpers the feature map names
    def item(self, pg, label):
        return pg.locator(".menu button").filter(has=pg.locator(".ml > span:last-child", has_text=re.compile("^" + re.escape(label) + "$")))

    def open_menu(self, pg, m):
        pg.click(f'[data-k="m-{m}"]' if m not in ("me", "phone-menu", "rt") else f'[data-k="{m}"]')
        pg.wait_for_selector(".menu[role=menu]")

    def menu(self, pg, m, label):
        self.open_menu(pg, m)
        self.item(pg, label).click()

    def add_agent(self, pg, label):          # Agents › Add an agent › one of its one list
        self.menu(pg, "Agents", "Add an agent")
        self.item(pg, label).click()

    def cmdk(self, pg, text):
        pg.keyboard.press("Control+k")
        pg.wait_for_selector("#cmdq")
        pg.keyboard.type(text)
        pg.wait_for_selector("#cmdlist button.on")
        pg.keyboard.press("Enter")

    def title(self, pg):
        pg.wait_for_selector("dialog[open] h2")
        return pg.locator("dialog[open] h2").last.inner_text()

    def shut(self, pg):
        pg.evaluate("document.querySelectorAll('dialog[open]').forEach((d) => d.close())")
        pg.keyboard.press("Escape")

    def req(self, pg, method, pattern):
        """Wait for a call the app sends, until it has been answered (by the hub, or by a stub here): a check never ends,
        and never takes its stubs away, while its call is still on its way to the real hub."""
        return _Sent(pg.expect_response(lambda r: r.request.method == method and re.search(pattern, r.url) is not None))

    def stub(self, pg, method, pattern, body=None, status=200):
        def answer(route):
            if route.request.method != method:
                return route.fallback()
            try:
                route.fulfill(status=status, content_type="application/json", body=json.dumps({} if body is None else body))
            except Exception:                    # the page moved on while this was in flight: nothing to answer
                pass
        pg.route(re.compile(pattern), answer)

    def until(self, pg, js, timeout=8.0):
        """Wait for an expression to be true in the page. (The app's CSP allows no eval, which wait_for_function needs.)"""
        end = time.time() + timeout
        while time.time() < end:
            if pg.evaluate(js):
                return
            pg.wait_for_timeout(100)
        raise AssertionError("never true: " + js[:120])

    def api(self, method, path, body=None, who="kobby"):
        return self.hub.call(method, path, self.s["t"][who], body)

    def focus_cell(self, pg, cid):
        pg.evaluate("(id) => { const c = document.getElementById('c-' + id); c.scrollIntoView({ block: 'center' }); c.focus(); }", cid)
        assert pg.evaluate("document.activeElement.id") == "c-" + cid


def check(row, fn):
    try:
        fn()
        RESULTS.append((row, True, ""))
    except Exception as e:                       # a failed check says why, and the rest still run
        where = traceback.extract_tb(e.__traceback__)[-1]
        RESULTS.append((row, False, (str(e).strip().split("\n")[0] or f"line {where.lineno}: {where.line}")[:260]))


def run(only=None):
    hub = Hub()
    try:
        s = seed(hub)
        with sync_playwright() as p:
            b = p.chromium.launch(channel="chrome")
            checks(Shell(hub, s, b), only)
            b.close()
    finally:
        hub.stop()
    bad = [r for r in RESULTS if not r[1]]
    for row, ok, why in RESULTS:
        print(f"{'ok  ' if ok else 'FAIL'} {row}" + (f"  · {why}" if why else ""))
    print(f"\n{len(RESULTS) - len(bad)} of {len(RESULTS)} parity checks passed")
    return 1 if bad else 0


def checks(x, only):
    L, L2, L3, L4, s = x.L, x.L2, x.L3, x.L4, x.s
    pg = x.page("kobby")                         # the head, and the hub's owner
    am = x.page("ama")                           # a member
    want = (lambda row: not only or row.split(" ")[0] in only)

    def on(row):
        def wrap(fn):
            if want(row):
                check(row, fn)
            return fn
        return wrap
    text = lambda page, sel: page.locator(sel).first.inner_text()
    count = lambda page, sel: page.locator(sel).count()
    active = lambda page: page.evaluate("(() => { const a = document.activeElement; return { id: a.id, tag: a.tagName, k: a.dataset ? a.dataset.k || '' : '', cell: !!(a.matches && a.matches('section.cell')), text: (a.textContent || '').trim() }; })()")
    drafts = lambda page: count(page, "section.cell.draft")

    # ------------------------------------------------------------------ 1. the top bar
    @on("H1 the logo opens all notebooks")
    def _():
        x.fresh(pg); pg.click('[data-k="logo"]')
        assert x.title(pg) == "Notebooks" and "multimodal models" in text(pg, "dialog[open]")

    @on("H2 the notebook's name, Untitled on a new one")
    def _():
        x.fresh(pg); assert text(pg, ".fname") == "multimodal models"
        x.fresh(pg, hash_="new", wait=".fname"); assert text(pg, ".fname") == "Untitled"
        x.open_menu(pg, "File"); assert pg.evaluate("(() => { const m = document.querySelector('.menu'); return m.firstElementChild.tagName + m.lastElementChild.tagName; })()") == "BUTTONBUTTON"   # no rule left hanging

    @on("H3 Saved, and unrun cells kept on this device, in the name's tooltip")
    def _():
        x.fresh(pg); assert re.search("Saved", pg.get_attribute(".fname", "title"))
        pg.click('[data-k="add-code"]'); pg.keyboard.type("print(1)"); pg.click('[data-k="add-text"]')
        assert "kept on this device" in pg.get_attribute(".fname", "title")
        pg.evaluate("(l) => localStorage.removeItem('bm_drafts_' + l)", L)

    @on("H4 Skip to the notebook")
    def _():
        x.fresh(pg); pg.keyboard.press("Tab")
        assert active(pg)["k"] == "skip" and pg.locator('[data-k="skip"]').is_visible()
        pg.keyboard.press("Enter"); assert active(pg)["cell"]

    @on("H5 seven menus")
    def _():
        x.fresh(pg)
        for m in ("File", "Edit", "View", "Insert", "Runtime", "Agents", "Help"):
            x.open_menu(pg, m); assert count(pg, ".menu[role=menu] button") >= 2, m
            pg.keyboard.press("Escape"); pg.wait_for_selector(".menu", state="detached")

    @on("H6 faces: one per agent, a ring for working and for stuck, they open Agents")
    def _():
        x.fresh(pg)
        assert count(pg, ".faces .av") == 3
        assert "busy" in pg.get_attribute('[data-face="claude-code-pc"]', "class") and "stuck" in pg.get_attribute('[data-face="muse"]', "class")
        cls = pg.get_attribute('[data-face="my-codex"]', "class"); assert "busy" not in cls and "stuck" not in cls
        label = pg.get_attribute(".faces", "aria-label"); assert "claude-code-pc working" in label and "muse stuck" in label
        pg.click(".faces"); assert x.title(pg) == "Agents in this notebook"

    @on("H7 no agents: Agents has the two ways to add one")
    def _():
        x.fresh(pg, L3); assert count(pg, ".faces") == 0 and count(pg, '[data-k="agents"]') == 0
        x.menu(pg, "Agents", "Add an agent"); assert all(x.item(pg, w).is_enabled() for w in ("Claude Code on a computer…", "Codex on a computer…", "On your keys…"))

    @on("H8 Share from File and from ⌘K")
    def _():
        x.fresh(pg); x.menu(pg, "File", "Share…"); assert x.title(pg) == "Share, read-only"; x.shut(pg)
        x.cmdk(pg, "Share"); assert x.title(pg) == "Share, read-only"

    @on("H9 Runtime says whether autopilot is on")
    def _():
        x.fresh(pg); x.open_menu(pg, "Runtime"); assert x.item(pg, "Autopilot…").locator(".about").inner_text() == "off"

    @on("H10 the head turns autopilot on; a member can't")
    def _():
        # answered here: on the hub, turning it on would start the run the checks below need waiting
        x.fresh(pg); x.stub(pg, "PUT", f"/labs/{L}$", {"id": L}); x.menu(pg, "Runtime", "Autopilot…")
        with x.req(pg, "PUT", f"/labs/{L}$") as r: pg.click('[data-k="autopilot-on"]')
        assert r.value.post_data_json == {"autopilot": True}
        # the sheet is drawn again from what the hub says (here: still off)
        x.until(pg, "document.querySelector('[data-k=\"autopilot-off\"]').checked && !document.querySelector('[data-k=\"autopilot-on\"]').disabled")
        pg.unroute_all(behavior="wait")
        x.fresh(am); x.menu(am, "Runtime", "Autopilot…")
        assert am.locator('[data-k="autopilot-on"]').is_disabled() and am.locator('[data-k="autopilot-off"]').is_disabled()

    @on("H11 turning it on also starts what waits: how many")
    def _():
        x.fresh(pg); x.menu(pg, "Runtime", "Autopilot…")
        w = pg.locator('[data-k="autopilot-waiting"]'); assert w.inner_text() == "1 waiting" and "also starts the one thing waiting" in w.get_attribute("title")

    @on("H12 what still asks, and who changes it")
    def _():
        x.fresh(pg); x.menu(pg, "Runtime", "Autopilot…")
        assert "Starts what's waiting. GPU, internet and over-budget runs still ask." in text(pg, '[data-k="autopilot"]')
        assert "runs over 30 minutes" in pg.locator('label.srow', has=pg.locator('[data-k="autopilot-on"]')).get_attribute("title")
        x.fresh(am); x.menu(am, "Runtime", "Autopilot…"); assert "Only kobby" in text(am, '[data-k="autopilot"]')

    @on("H13 quick checks")
    def _():
        x.fresh(pg); x.menu(pg, "Runtime", "Autopilot…")
        was = pg.locator('[data-k="quick-checks"]').is_checked()
        with x.req(pg, "PUT", f"/labs/{L}$") as r: pg.click('[data-k="quick-checks"]')
        assert r.value.post_data_json == {"cloud_rule": not was}
        x.api("PUT", f"/labs/{L}", {"cloud_rule": was})

    @on("H14 H16 Stop everything, and what the hub did, said")
    def _():
        x.fresh(pg); x.open_menu(pg, "Runtime"); assert x.item(pg, "Stop everything").locator(".about").inner_text() == "1"
        with x.req(pg, "PUT", f"/labs/{L}/paused") as r: x.item(pg, "Stop everything").click()
        assert r.value.post_data_json == {"paused": True}
        pg.wait_for_selector(".toast:not([hidden])"); assert len(text(pg, ".toast").strip()) > 10

    @on("H17 a member sees who stopped everything")
    def _():
        x.fresh(am); am.wait_for_selector("#c-next"); assert "kobby stopped everything" in text(am, "#c-next")

    @on("H15 Resume is the stopped row in Needs you")
    def _():
        x.fresh(pg); pg.wait_for_selector("#c-next")
        assert count(pg, '.toolbar [data-k="resume"]') == 0
        with x.req(pg, "PUT", f"/labs/{L}/paused") as r: pg.locator("#c-next button", has_text="Resume").click()
        assert r.value.post_data_json == {"paused": False}
    if x.api("GET", f"/labs/{L}/notebook")["lab"].get("paused"):
        x.api("PUT", f"/labs/{L}/paused", {"paused": False})

    @on("H18 the machine: its name and a connected mark; Connect opens where one is chosen")
    def _():
        x.fresh(pg); rt = pg.locator('[data-k="rt"]')
        assert rt.inner_text().strip() == "Cloud CPU" and rt.locator(".rtdot").count() == 1 and "Connected" in rt.get_attribute("aria-label")
        rt.click(); pg.wait_for_selector(".menu[role=menu]"); assert x.item(pg, "Change machine…").count() == 1; pg.keyboard.press("Escape")
        x.fresh(pg, L3); assert text(pg, '[data-k="rt"]').strip() == "Connect"
        pg.click('[data-k="rt"]'); assert x.title(pg) == "Where code runs"

    @on("H19 cloud minutes used, of the limit")
    def _():
        x.fresh(pg); x.open_menu(pg, "Runtime"); assert re.search(r"Cloud CPU · \d+/60 min", x.item(pg, "Change machine…").locator(".about").inner_text())
        assert "of 60 cloud minutes used" in pg.get_attribute('[data-k="rt"]', "title")

    @on("H20 money shows at rest only when it's almost out")
    def _():
        x.fresh(pg); assert count(pg, '[data-k="budget"]') == 0 and "$" not in text(pg, "header.top")
        x.api("PUT", f"/labs/{L}", {"budget": 2.8})
        try:
            x.fresh(pg); assert "almost out" in text(pg, '.toolbar [data-k="budget"]')
            pg.click('[data-k="budget"]'); assert re.search(r"\$2\.40 of \$2\.80", x.title(pg))
        finally:
            x.api("PUT", f"/labs/{L}", {"budget": 10})

    @on("H21 R6 CS7 Budget: spent of the limit, where it went, Costs one press away")
    def _():
        x.fresh(pg); x.open_menu(pg, "Runtime"); assert x.item(pg, "Budget…").locator(".about").inner_text() == "$2.40 / $10"
        with x.req(pg, "GET", f"/labs/{L}/spend"): x.item(pg, "Budget…").click()
        assert x.title(pg) == "$2.40 of $10"
        pg.wait_for_selector('[data-k="spend-list"] .srow'); body = text(pg, '[data-k="spend-list"]')
        assert "claude-code-pc, thinking" in body and "Runs' model calls" in body
        pg.click('[data-k="costs-open"]'); pg.wait_for_selector('[data-k="costs"]'); assert x.title(pg) == "Costs"

    @on("H22 the limit is changed with the machine's limits")
    def _():
        x.fresh(pg); x.menu(pg, "Runtime", "Budget…"); pg.click('[data-k="budget-limit"]'); assert x.title(pg) == "Where code runs"
        f = pg.get_by_label("Spend on models ($)"); f.fill("11")
        with x.req(pg, "PUT", f"/labs/{L}$") as r: f.press("Tab")
        assert r.value.post_data_json == {"budget": 11}
        x.api("PUT", f"/labs/{L}", {"budget": 10})

    @on("H23 what needs you in other notebooks: File › Open… and ⌘K, never the logo")
    def _():
        x.fresh(pg); x.until(pg, "document.title.startsWith('(')")
        assert pg.evaluate("(() => { const l = document.querySelector('.logo'); return l.children.length === 1 && l.children[0].tagName === 'svg' && !l.textContent.trim(); })()")
        x.open_menu(pg, "File"); a = x.item(pg, "Open…").locator(".about"); assert a.inner_text() == "1" and "need" in a.get_attribute("class")
        x.item(pg, "Open…").click(); assert x.title(pg) == "Notebooks"
        rows = pg.locator("dialog[open] tbody tr").all_inner_texts(); mark = pg.locator(f'dialog[open] [data-k="needs-{L2}"]')
        assert {r.split("\t")[0].split(" ●")[0].strip() for r in rows[:2]} == {"multimodal models", "sound order"} and "●" not in "".join(rows[2:])     # the ones that need you, first
        assert mark.inner_text().strip().startswith("● 1") and "need you" in mark.inner_text()
        x.shut(pg); x.cmdk(pg, "Shuffle pilot"); pg.wait_for_url(re.compile(f"#n/{L2}")); pg.wait_for_selector("#c-ex_wait2")

    @on("H24 AC1 the me button: your name, that you run this hub, Sign out")
    def _():
        x.fresh(pg); x.open_menu(pg, "me")
        assert text(pg, ".menu .mhead") == "kobby · runs this hub" and x.item(pg, "Sign out").count() == 1

    @on("H26 offline: showing what you last saw")
    def _():
        x.fresh(pg); pg.context.set_offline(True)
        try:
            pg.wait_for_selector("#offnote.show", timeout=15000); assert text(pg, "#offnote") == "Offline. Showing what you last saw."
        finally:
            pg.context.set_offline(False)

    # ------------------------------------------------------------------ 2. the toolbar
    @on("T1 T2 T3 + Code, + Text, + Idea: words, each adds its draft")
    def _():
        x.fresh(pg)
        assert [text(pg, f'[data-k="add-{k}"]') for k in ("code", "text", "idea")] == ["+ Code", "+ Text", "+ Idea"]
        pg.click('[data-k="add-code"]'); assert drafts(pg) == 1 and active(pg)["tag"] == "TEXTAREA"
        pg.click('[data-k="add-text"]'); assert drafts(pg) == 2
        pg.click('[data-k="add-idea"]'); assert drafts(pg) == 3

    @on("T4 T6 the toolbar holds adding, ⌘K and the machine; the rest is in menus")
    def _():
        x.fresh(pg); bar = text(pg, ".toolbar")
        for gone in ("Autopilot", "Stop", "Now", "working", "stuck", "Paper", "overnight"):
            assert gone not in bar, gone
        assert count(pg, '.toolbar [data-k="cmdk"]') == 1 and count(pg, '.toolbar [data-k="rt"]') == 1
        x.open_menu(pg, "Runtime"); assert x.item(pg, "Autopilot…").count() == 1 and x.item(pg, "Stop everything").count() == 1 and x.item(pg, "Run overnight…").count() == 1
        pg.keyboard.press("Escape"); x.open_menu(pg, "Agents"); x.item(pg, "Now").click(); x.title(pg)
        assert count(pg, ".mrow .av.busy") == count(pg, ".faces .av.busy") == 1 and count(pg, ".mrow .av.stuck") == count(pg, ".faces .av.stuck") == 1

    # ------------------------------------------------------------------ 3. the menus
    @on("F1 New notebook")
    def _():
        x.fresh(pg); x.menu(pg, "File", "New notebook…"); pg.wait_for_url(re.compile("#new$"))
        x.fresh(pg); x.menu(pg, "File", "Open…"); pg.locator("dialog[open] button", has_text="New notebook").click(); pg.wait_for_url(re.compile("#new$"))

    @on("F2 OS4 Open… lists the notebooks")
    def _():
        x.fresh(pg); x.menu(pg, "File", "Open…"); assert x.title(pg) == "Notebooks" and count(pg, "dialog[open] tbody tr") >= 4

    @on("F3 E4 N2 Rename is in File (the head's); the title has no pen")
    def _():
        x.fresh(pg); assert count(pg, '[data-k="edit-title"]') == 0 and "Edit" not in " ".join(b.get_attribute("aria-label") or "" for b in pg.locator("#c-title button").all())
        x.menu(pg, "File", "Rename"); f = pg.get_by_label("The notebook's name"); f.fill("multimodal models 2")
        with x.req(pg, "PUT", f"/labs/{L}$") as r: pg.locator("#c-title button", has_text="Save").click()
        assert r.value.post_data_json["name"] == "multimodal models 2" and "question" in r.value.post_data_json
        x.api("PUT", f"/labs/{L}", {"name": "multimodal models"})
        x.fresh(am); x.open_menu(am, "File"); assert x.item(am, "Rename").count() == 0

    @on("F6 Download as .ipynb")
    def _():
        x.fresh(pg); x.open_menu(pg, "File")
        with pg.expect_download() as d: x.item(pg, "Download as .ipynb").click()
        assert d.value.suggested_filename.endswith(".ipynb")

    @on("F7 Download as Markdown")
    def _():
        x.fresh(pg); x.open_menu(pg, "File")
        with pg.expect_download() as d: x.item(pg, "Download as Markdown").click()
        assert d.value.suggested_filename.endswith(".md")

    @on("F8 Download the proof files")
    def _():
        x.fresh(pg); x.open_menu(pg, "File")
        with x.req(pg, "GET", f"/hypotheses/{s['idea']}/receipt"):
            with pg.expect_download() as d: x.item(pg, "Download the proof files").click()
        assert d.value.suggested_filename.endswith(".json")

    @on("F9 Import work")
    def _():
        x.fresh(pg); x.open_menu(pg, "File")
        nb = json.dumps({"cells": [{"cell_type": "markdown", "source": "# From a notebook\nIt came in as text."}], "nbformat": 4, "nbformat_minor": 5, "metadata": {}})
        x.item(pg, "Import work…").click()
        assert x.title(pg) == "Import work"
        pg.locator('[data-k="import-file"]').set_input_files({"name": "in.ipynb", "mimeType": "application/json", "buffer": nb.encode()})
        with x.req(pg, "POST", "/imports/read"): pg.get_by_role("button", name="Read it").click()

    @on("F12 AC2 Notifications is yours, in the me menu")
    def _():
        x.fresh(pg); x.open_menu(pg, "File"); assert x.item(pg, "Notifications…").count() == 0 and x.item(pg, "Sign out").count() == 0; pg.keyboard.press("Escape")
        x.open_menu(pg, "me")
        with x.req(pg, "GET", "/me/prefs"): x.item(pg, "Notifications…").click()
        assert x.title(pg) == "Notifications"

    @on("F13 AC5 Passkeys")
    def _():
        x.fresh(pg); x.open_menu(pg, "me")
        with x.req(pg, "GET", "/auth/passkeys"): x.item(pg, "Passkeys…").click()
        assert x.title(pg) == "Passkeys"
        if pg.evaluate("!!window.PublicKeyCredential"): assert "Add a passkey on this device" in text(pg, "dialog[open]")

    @on("F14 AC6 Invite a person")
    def _():
        x.fresh(pg); x.menu(pg, "me", "Invite a person…"); assert x.title(pg) == "Invite a person"
        pg.locator("dialog[open] input").first.fill("zed")
        with x.req(pg, "POST", "/invites$"): pg.locator("dialog[open] button", has_text="Make a link").click()
        x.until(pg, "[...document.querySelectorAll('dialog[open] h2')].some((h) => h.textContent === 'A link for zed')")

    @on("E1 Enter edits the selected cell; so does ⌘K")
    def _():
        x.fresh(pg); x.focus_cell(pg, s["note"]); pg.keyboard.press("Enter"); pg.wait_for_selector(f"#c-{s['note']} textarea")
        x.fresh(pg); x.focus_cell(pg, s["note"]); x.cmdk(pg, "Edit the selected cell"); pg.wait_for_selector(f"#c-{s['note']} textarea")
        x.open_menu(pg, "Edit"); assert x.item(pg, "Edit the selected cell").count() == 0        # the Edit menu keeps the brief and hidden cells

    @on("E2 Withdraw the selected idea")
    def _():
        x.fresh(pg); x.stub(pg, "POST", f"/hypotheses/{s['loose']}/withdraw", {"id": s["loose"], "status": "withdrawn"})
        x.focus_cell(pg, s["loose"]); x.cmdk(pg, "Withdraw the selected idea")
        with x.req(pg, "POST", f"/hypotheses/{s['loose']}/withdraw"): pg.click(f'[data-k="yes-{s["loose"]}"]')
        pg.unroute_all(behavior="wait")

    @on("E3 V9 hide the selected cell; Edit shows hidden cells, with how many")
    def _():
        x.fresh(pg); x.focus_cell(pg, s["note"])
        with x.req(pg, "POST", f"/labs/{L}/hidden"): x.cmdk(pg, "Hide the selected cell")
        pg.wait_for_selector(f"#c-{s['note']}", state="detached")
        x.open_menu(pg, "Edit"); assert x.item(pg, "Show hidden cells").locator(".about").inner_text() == "1"
        x.item(pg, "Show hidden cells").click(); pg.wait_for_selector(f"#c-{s['note']} .hiddenline"); assert "Hidden by" in text(pg, f"#c-{s['note']} .hiddenline")
        x.open_menu(pg, "Edit"); assert x.item(pg, "Leave hidden cells out").count() == 1; pg.keyboard.press("Escape")
        x.focus_cell(pg, s["note"])
        with x.req(pg, "DELETE", f"/labs/{L}/hidden/"): x.cmdk(pg, "Unhide the selected cell")

    @on("E5 V5 OS12 Search: the rail, View and ⌘K focus the box; it finds a word")
    def _():
        x.fresh(pg); x.cmdk(pg, "Search"); pg.wait_for_selector("#find"); assert active(pg)["id"] == "find"
        x.fresh(pg); pg.click('[data-k="side-find"]'); assert active(pg)["id"] == "find"
        x.fresh(pg); x.menu(pg, "View", "Search"); pg.wait_for_selector("#find")
        x.open_menu(pg, "Edit"); assert x.item(pg, "Find in this notebook").count() == 0

    @on("N5 Edit › Edit the brief")
    def _():
        x.fresh(pg); x.menu(pg, "Edit", "Edit the brief"); pg.wait_for_selector('[data-k="brief-text"]')

    @on("V1 Table of contents")
    def _():
        x.fresh(pg); assert count(pg, ".side.shut") == 0 and pg.get_attribute('[data-k="side-toc"]', "aria-pressed") == "true"
        x.open_menu(pg, "View"); assert x.item(pg, "Table of contents").get_attribute("aria-checked") == "true"
        x.item(pg, "Table of contents").click(); pg.wait_for_selector(".side.shut")
        x.menu(pg, "View", "Table of contents"); pg.wait_for_selector(".side:not(.shut) .toc")

    @on("V2 S6 Runs opens from View: where each run came from")
    def _():
        x.fresh(pg); assert count(pg, '[data-k="side-runs"]') == 0
        x.menu(pg, "View", "Runs"); pg.wait_for_selector(".rtree .rrow"); assert count(pg, ".rtree .rrow") >= 3 and "run 1" in text(pg, ".rtree")
        pg.click('[data-k="side-close"]'); pg.wait_for_selector(".side.shut")

    @on("S7 tick two runs, Compare")
    def _():
        x.fresh(pg); x.menu(pg, "View", "Runs"); pg.wait_for_selector('[data-k^="cmp-"]')
        boxes = pg.locator('.rtree input[data-k^="cmp-"]'); boxes.nth(0).click(); pg.locator('.rtree input[data-k^="cmp-"]').nth(1).click()
        pg.click('[data-k="cmp-go"]'); pg.wait_for_url(re.compile(f"#n/{L}/compare/")); pg.wait_for_selector("#viewer")

    @on("S8 no runs yet")
    def _():
        x.fresh(pg, L3); x.menu(pg, "View", "Runs"); pg.wait_for_selector(".rtree"); assert "No code has run yet." in text(pg, ".rtree")

    @on("V3 S9 OS10 Agents › Now: each agent, its state, and a press goes to what it's on")
    def _():
        x.fresh(pg); x.menu(pg, "Agents", "Now"); assert x.title(pg) == "Agents in this notebook"
        for h, word in (("claude-code-pc", "working"), ("my-codex", "idle"), ("muse", "stuck")):
            assert pg.locator(f'.mrow[data-agent="{h}"] .av').get_attribute("title") == f"{h}, {word}"
        pg.click('[data-k="now-claude-code-pc"]'); pg.wait_for_selector("dialog[open]", state="detached"); assert active(pg)["id"] == "c-t6"

    @on("S10 the model of the task an agent is on")
    def _():
        def patched(route):
            r = route.fetch(); nb = r.json()
            for c in nb["cells"]:
                if c["id"] == "t6": c.update(model_mode="auto", model_label="Claude Opus")
            route.fulfill(response=r, body=json.dumps(nb))
        pg.route(re.compile(f"/labs/{L}/notebook"), patched)
        try:
            x.fresh(pg); pg.click(".faces"); assert text(pg, '.mrow[data-agent="claude-code-pc"] .amodel') == "Claude Opus"
        finally:
            pg.unroute_all(behavior="wait")

    @on("V4 S12 S13 S14 OS11 Files: the folders, upload, a file opens")
    def _():
        x.fresh(pg); x.menu(pg, "View", "Files"); pg.wait_for_selector('[data-k="upload"]')
        with pg.expect_file_chooser() as fc: pg.click('[data-k="upload"]')
        with x.req(pg, "POST", "/artifacts") as a, x.req(pg, "POST", f"/labs/{L}/files") as f:
            fc.value.set_files({"name": "targets.csv", "mimeType": "text/csv", "buffer": b"size,lens\n1,2\n"})
        assert a.value and f.value
        row = pg.locator(".files button.f", has_text="targets.csv"); row.wait_for(); assert "uploaded/" in text(pg, ".files")
        with x.req(pg, "GET", "/files/.+/original"):
            with pg.expect_download(): row.click()
        assert pg.get_attribute('[data-k="side-files"]', "aria-pressed") == "true"

    @on("S15 S16 K14 find: two letters or more, hits, the hit marked in its cell")
    def _():
        x.fresh(pg); pg.click('[data-k="side-find"]'); pg.keyboard.type("p"); assert "Type two letters or more." in text(pg, ".panel")
        pg.keyboard.type("apers"); pg.wait_for_selector(".panel a.hit"); assert count(pg, ".panel a.hit") >= 1 and "found" in text(pg, '[data-k="find-count"]')
        pg.keyboard.press("Enter"); pg.wait_for_selector("section.cell mark.findhit"); assert pg.evaluate("document.querySelector('mark.findhit').closest('section.cell').id") == "c-t2"

    @on("V6 S17 OS13 Activity opens from File: every event, filtered by word and kind")
    def _():
        x.fresh(pg); assert count(pg, '[data-k="side-activity"]') == 0; x.open_menu(pg, "File")
        with x.req(pg, "GET", f"/labs/{L}/events"): x.item(pg, "Activity").click()
        pg.wait_for_selector(".actlist li"); n = count(pg, ".actlist li"); assert n >= 3 and count(pg, '[data-k="act-kind"]') == 1
        pg.fill('[data-k="act-q"]', "zzqqzz"); x.until(pg, "document.querySelectorAll('.actlist li').length === 0")
        pg.fill('[data-k="act-q"]', "kobby"); pg.wait_for_selector(".actlist li"); assert 0 < count(pg, ".actlist li") <= n
        assert count(pg, '[data-k="side-close"]') == 1

    @on("V7 V8 Show all code and output; fold it again")
    def _():
        x.fresh(pg); pg.locator("#c-r1").hover(); pg.click('[data-k="work-r1"]')
        more = pg.locator("#c-r1 button", has_text=re.compile(r"Show all \d+ lines")); more.first.wait_for()
        x.menu(pg, "View", "Show all code and output"); x.until(pg, "![...document.querySelectorAll('#c-r1 button')].some((b) => /Show all \\d+ lines/.test(b.textContent))")
        x.menu(pg, "View", "Fold long code and output"); more.first.wait_for()

    @on("V10 ST12 Theme: System, Light, Dark")
    def _():
        x.fresh(pg); x.open_menu(pg, "View"); assert x.item(pg, "System").get_attribute("aria-checked") == "true"
        x.item(pg, "Light").click(); assert pg.evaluate("[document.documentElement.dataset.theme, localStorage.bm_theme]") == ["light", "light"]
        x.menu(pg, "View", "Dark"); assert pg.evaluate("[document.documentElement.dataset.theme, localStorage.bm_theme]") == ["dark", "dark"]
        pg.reload(); pg.wait_for_selector("header.top")
        assert pg.evaluate("[document.documentElement.dataset.theme, document.querySelector('meta[name=theme-color]').content]") == ["dark", "#0f1114"]
        x.cmdk(pg, "Theme: system"); assert pg.evaluate("[document.documentElement.dataset.theme || null, localStorage.bm_theme || null]") == [None, None]

    @on("I1 I2 I4 Insert: Code cell, Text cell, Idea")
    def _():
        x.fresh(pg)
        for n, label in enumerate(("Code cell", "Text cell", "Idea"), 1):
            x.menu(pg, "Insert", label); assert drafts(pg) == n, label

    @on("I3 / asks; Insert no longer repeats the Ask box")
    def _():
        x.fresh(pg); x.open_menu(pg, "Insert"); assert x.item(pg, "Ask an agent").count() == 0; pg.keyboard.press("Escape")
        x.focus_cell(pg, "t1"); pg.keyboard.press("/"); assert active(pg)["id"] == "ask-text"

    @on("I5 Insert › Paper")
    def _():
        x.fresh(pg); x.stub(pg, "POST", f"/labs/{L}/papers", {"id": "pa_stub", "arxiv": "2401.00001", "title": "A stub"}); x.stub(pg, "POST", "/papers/pa_stub/dig")
        x.menu(pg, "Insert", "Paper"); pg.keyboard.type("2401.00001")
        with x.req(pg, "POST", f"/labs/{L}/papers") as a, x.req(pg, "POST", "/papers/pa_stub/dig") as d:
            pg.click('[data-k^="draft-run-paper-"]')
        assert a.value.post_data_json == {"arxiv": "2401.00001"} and d.value
        pg.unroute_all(behavior="wait")

    @on("R1 OS6 OS7 Change machine, from Runtime and ⌘K")
    def _():
        x.fresh(pg); x.menu(pg, "Runtime", "Change machine…"); assert x.title(pg) == "Where code runs"
        assert "search the web" not in text(pg, "dialog[open]")          # web search is with Autopilot's rules now
        x.shut(pg); x.cmdk(pg, "machine"); assert x.title(pg) == "Where code runs"

    @on("R2 Run all your unrun code")
    def _():
        x.fresh(pg); x.stub(pg, "POST", "/experiments", {"id": "ex_stub", "status": "proposed", "title": "stub"})
        sent = []; pg.on("request", lambda r: sent.append(r.url) if r.method == "POST" and r.url.endswith("/experiments") else None)
        for code in ("print(1)", "print(2)"):
            pg.click('[data-k="add-code"]'); pg.keyboard.type(code)
        x.open_menu(pg, "Runtime"); assert x.item(pg, "Run all your unrun code").locator(".about").inner_text() == "2"
        x.item(pg, "Run all your unrun code").click(); x.until(pg, "document.querySelectorAll('section.cell.draft').length === 0")
        assert len(sent) == 2; pg.unroute_all(behavior="wait"); pg.evaluate("(l) => localStorage.removeItem('bm_drafts_' + l)", L)

    @on("R3 Run the step now")
    def _():
        db = x.hub.db(); db.execute("UPDATE agents SET listener_seen=?, listener_app='codex' WHERE handle='my-codex'", (time.time(),)); db.commit(); db.close()
        try:
            x.fresh(pg); x.stub(pg, "POST", f"/labs/{L}/run-step", {"started": []}); x.open_menu(pg, "Runtime")
            with x.req(pg, "GET", f"/labs/{L}/run-step"): x.item(pg, "Run the Plan step now").click()
            assert x.title(pg) == "Run Plan now?"
            with x.req(pg, "POST", f"/labs/{L}/run-step"): pg.locator("dialog[open] button", has_text="Run it").click()
        finally:
            pg.unroute_all(behavior="wait"); db = x.hub.db(); db.execute("UPDATE agents SET listener_seen=NULL, listener_app=NULL WHERE handle='my-codex'"); db.commit(); db.close()

    @on("R4 The plan…, with the step it's on")
    def _():
        x.fresh(pg); x.open_menu(pg, "Runtime"); assert x.item(pg, "The plan…").locator(".about").inner_text() == "1/7"
        x.item(pg, "The plan…").click(); assert x.title(pg).startswith("The plan") and count(pg, "dialog[open] ol > li") == 7

    @on("R7 OS9 Costs, the head's")
    def _():
        x.fresh(pg); x.menu(pg, "Runtime", "Costs…"); pg.wait_for_selector('[data-k="costs"] .ctotal'); assert "spent on this notebook" in text(pg, '[data-k="costs"]')
        x.fresh(am); x.open_menu(am, "Runtime"); c = x.item(am, "Costs…"); assert c.is_disabled() and c.get_attribute("title") == "Only kobby sees the costs"

    @on("Runtime › Run the waiting cell approves the run that waits for you")
    def _():
        x.fresh(pg); x.stub(pg, "POST", "/experiments/ex_wait1/approve", {"id": "ex_wait1", "status": "proposed"}); x.open_menu(pg, "Runtime")
        assert x.item(pg, "Run the waiting cell").locator(".about").inner_text() == "run 3"
        with x.req(pg, "POST", "/experiments/ex_wait1/approve"): x.item(pg, "Run the waiting cell").click()
        pg.unroute_all(behavior="wait")

    @on("A1 AM4 Agents in this notebook…, with how many")
    def _():
        x.fresh(pg); x.open_menu(pg, "Agents"); assert x.item(pg, "Agents in this notebook…").locator(".about").inner_text() == "3"
        x.item(pg, "Agents in this notebook…").click(); x.title(pg); assert count(pg, ".mrow") == 5

    @on("A2 A3 All agents: rename, remove; a helper's version")
    def _():
        x.fresh(pg); x.menu(pg, "Agents", "All agents…"); x.title(pg); pg.wait_for_selector('[data-k="agent-edit-muse"]')
        assert count(pg, '[data-k="agent-remove-muse"]') == 1 and text(pg, '[data-k="agent-version-deep-reader"]').strip(" ·") in ("up to date", "update waiting")
        x.shut(pg); pg.click(".faces"); pg.click('[data-k="agents-all"]'); pg.wait_for_selector('[data-k="agent-edit-muse"]')

    @on("A4 AM1 Claude Code or Codex")
    def _():
        x.fresh(pg); x.add_agent(pg, "Codex on a computer…"); assert x.title(pg) == "Claude Code or Codex on a computer"
        assert pg.get_attribute('dialog[open] [role=radio][data-v="codex"]', "aria-checked") == "true"

    @on("A5 AM2 On your keys")
    def _():
        x.fresh(pg); x.add_agent(pg, "On your keys…"); assert x.title(pg) == "Add an agent on your keys"

    @on("AM3 One already on this hub, in the same list, one press")
    def _():
        x.fresh(pg); x.menu(pg, "Agents", "Add an agent"); assert x.item(pg, "deep-reader").count() == 1
        x.fresh(pg); x.menu(pg, "Agents", "Agents in this notebook…"); x.title(pg); pg.click('[data-k="agents-add"]'); assert x.item(pg, "deep-reader").count() == 1
        x.fresh(am); x.menu(am, "Agents", "Add an agent"); assert x.item(am, "deep-reader").count() == 0

    @on("S11 AB10 no agents: the Agents sheet and the Ask box offer to add one")
    def _():
        x.fresh(pg, L3); x.menu(pg, "Agents", "Agents in this notebook…"); x.title(pg); pg.click('[data-k="agents-add"]')
        assert x.item(pg, "Claude Code on a computer…").count() == 1 and x.item(pg, "On your keys…").count() == 1

    @on("N10 Catch me up")
    def _():
        x.fresh(pg); x.stub(pg, "POST", f"/labs/{L}/tasks", {"task": {"id": 1}}); x.open_menu(pg, "Agents")
        with x.req(pg, "POST", f"/labs/{L}/tasks") as r: x.item(pg, "Catch me up").click()
        assert r.value.post_data_json == {"to": "claude-code-pc", "what": "Catch me up"}; pg.unroute_all(behavior="wait")
        assert count(pg, "#c-plan") == 0 and count(pg, '[data-k="catch-up"]') == 0

    @on("HP1 How BouncingMoon works")
    def _():
        x.fresh(pg); x.menu(pg, "Help", "How BouncingMoon works"); assert x.title(pg) == "How BouncingMoon works" and count(pg, "dialog[open] tbody tr") == 6

    @on("HP2 How a result is checked")
    def _():
        x.fresh(pg); x.menu(pg, "Help", "How a result is checked"); assert x.title(pg) == "How a result is checked" and "second opinion" in text(pg, "dialog[open]")

    @on("HP3 What the colours mean")
    def _():
        x.fresh(pg); x.menu(pg, "Help", "What the colours mean"); assert x.title(pg) == "What the colours mean" and count(pg, "dialog[open] .colours dt") == 6

    @on("HP4 K1 K18 Keyboard shortcuts, from Help and ?, with ⌘K in the list")
    def _():
        x.fresh(pg); x.open_menu(pg, "Help"); assert x.item(pg, "Keyboard shortcuts").locator(".about").inner_text() == "?"
        x.item(pg, "Keyboard shortcuts").click(); assert x.title(pg) == "Keyboard shortcuts"; body = text(pg, "dialog[open]")
        for k in ("⌘ or Ctrl + K", "J or ↓", "A or B", "T", "/", "G", "Enter"): assert k in body, k
        x.shut(pg); x.focus_cell(pg, "t1"); pg.keyboard.press("?"); assert x.title(pg) == "Keyboard shortcuts"

    @on("AC3 OS5 S18 Keys is yours: the me menu and ⌘K open it; add, test, remove")
    def _():
        def keys(route):
            if route.request.method != "GET": return route.fallback()
            r = route.fetch(); d = r.json()
            for g in d["groups"]:
                if g["id"] == "claude": g["keys"] = [{"key": "ai-claude", "label": None, "last4": "abcd", "state": "ok", "fault": None, "rest_until": None, "used_by": [], "uses": {"agents": [], "notebooks": []}}]
            route.fulfill(response=r, body=json.dumps(d))
        x.fresh(pg); pg.route(re.compile(r"/me/keys$"), keys)
        x.stub(pg, "POST", "/me/keys/claude/ai-claude/test", {"status": "ok"}); x.stub(pg, "DELETE", "/me/keys/claude/ai-claude", {"detail": "This stops 1 agent", "stops": ["an agent"]}, 409); x.stub(pg, "POST", "/me/keys/openai/add", {"added": "ai-openai"})
        try:
            assert count(pg, '[data-k="side-keys"]') == 0; x.open_menu(pg, "me")
            with x.req(pg, "GET", "/me/keys$"): x.item(pg, "Keys…").click()
            pg.wait_for_selector(".kbox"); assert x.title(pg) == "Keys" and count(pg, '[data-k="ok-under"]') == 0
            with x.req(pg, "POST", "/me/keys/claude/ai-claude/test"): pg.click('[data-k="key-test-claude-1"]')
            with x.req(pg, "DELETE", "/me/keys/claude/ai-claude"): pg.click('[data-k="key-remove-claude-1"]')
            pg.wait_for_selector('[data-k^="key-remove-yes"]'); assert "anyway" in text(pg, '[data-k^="key-remove-yes"]').lower()
            pg.click('[data-k="key-add-openai"]'); pg.fill('[data-k="key-input"]', "sk-parity")
            with x.req(pg, "POST", "/me/keys/openai/add") as r: pg.click('[data-k="key-save"]')
            assert r.value.post_data_json == {"key": "sk-parity"}
            x.fresh(pg); x.cmdk(pg, "Keys"); pg.wait_for_selector(".kbox")
        finally:
            pg.unroute_all(behavior="wait")

    @on("S19 the model price you approve under is with Autopilot's rules")
    def _():
        x.fresh(pg); x.menu(pg, "Runtime", "Autopilot…"); f = pg.locator('[data-k="ok-under"]'); pg.wait_for_selector('[data-k="ok-under"]:not([disabled])'); f.fill("3")
        with x.req(pg, "PUT", "/me/keys/ok-under") as r: f.press("Tab")
        assert r.value.post_data_json == {"under": 3}

    @on("SH7 web search is with Autopilot's rules")
    def _():
        x.fresh(pg); x.menu(pg, "Runtime", "Autopilot…")
        with x.req(pg, "PUT", f"/labs/{L}$") as r: pg.click('[data-k="web-search"]')
        assert r.value.post_data_json == {"web": False}; x.api("PUT", f"/labs/{L}", {"web": True})

    @on("AC4 Your email")
    def _():
        x.fresh(pg); x.open_menu(pg, "me")
        with x.req(pg, "GET", "/me/email"): x.item(pg, "Your email…").click()
        assert x.title(pg) == "Your email"

    @on("AC7 Download my data")
    def _():
        x.fresh(pg); x.open_menu(pg, "me")
        with x.req(pg, "GET", "/me/export"):
            with pg.expect_download() as d: x.item(pg, "Download my data").click()
        assert d.value.suggested_filename.endswith(".zip")

    # ------------------------------------------------------------------ 4. keys
    @on("K3 A or B adds a code cell (A keeps Colab's meaning)")
    def _():
        x.fresh(pg); x.focus_cell(pg, "t1"); pg.keyboard.press("b"); assert drafts(pg) == 1
        pg.keyboard.press("Escape"); x.focus_cell(pg, "t1"); pg.keyboard.press("a"); assert drafts(pg) == 2

    @on("K12 menu keys: arrows wrap, Escape gives the focus back")
    def _():
        x.fresh(pg); x.open_menu(pg, "File"); labels = pg.locator(".menu button:not([disabled])").all_inner_texts()
        assert active(pg)["text"] == labels[0].replace("\n", "")
        pg.keyboard.press("ArrowUp"); assert active(pg)["text"] == labels[-1].replace("\n", "")
        pg.keyboard.press("ArrowDown"); assert active(pg)["text"] == labels[0].replace("\n", "")
        pg.keyboard.press("Escape"); pg.wait_for_selector(".menu", state="detached"); assert active(pg)["k"] == "m-File"

    @on("⌘K lists what the menus hold; arrows, Enter and Esc work; the button opens it too")
    def _():
        x.fresh(pg); pg.keyboard.press("Control+k"); pg.wait_for_selector("#cmdq"); assert active(pg)["id"] == "cmdq"
        have = pg.locator("#cmdlist button .ml > span:last-child").all_inner_texts()
        for m in ("File", "Edit", "View", "Insert", "Runtime", "Agents", "Help"):
            pg.keyboard.press("Escape"); x.open_menu(pg, m)
            for b in pg.locator(".menu button:not([disabled])").all():
                label = b.locator(".ml > span:last-child").inner_text()
                assert any(label.rstrip("…").lower() in h.lower() for h in have), f"{m} › {label} isn't a command"
        pg.keyboard.press("Escape"); pg.wait_for_selector(".menu", state="detached")
        for mine in ("Sign out", "Notifications…", "Theme: dark", "Insert: code cell"): assert mine in have, mine
        pg.click('[data-k="cmdk"]'); pg.wait_for_selector("#cmdq"); pg.keyboard.type("zzqq"); assert "No command has that word." in text(pg, "#cmdlist")
        for _ in range(4): pg.keyboard.press("Backspace")
        pg.keyboard.type("download"); pg.wait_for_selector("#cmdlist button.on"); first = text(pg, "#cmdlist button.on")
        pg.keyboard.press("ArrowDown"); assert text(pg, "#cmdlist button.on") != first
        pg.keyboard.press("ArrowUp"); assert text(pg, "#cmdlist button.on") == first
        pg.keyboard.press("Escape"); pg.wait_for_selector("#cmdq", state="detached"); assert active(pg)["k"] == "cmdk"

    # ------------------------------------------------------------------ 5. the side rail and the contents
    @on("S1 the rail: Contents, Files, Search")
    def _():
        x.fresh(pg); assert [b.get_attribute("data-k") for b in pg.locator(".rail button").all()] == ["side-toc", "side-files", "side-find"]
        assert [b.get_attribute("title") for b in pg.locator(".rail button").all()] == ["Table of contents", "Files", "Search"]

    @on("S3 N11 contents by step: numbered, the current one open and marked, folds kept")
    def _():
        x.fresh(pg); assert count(pg, "details.tstep") == 7 and pg.locator("details.tstep .sn").all_inner_texts() == [str(i) for i in range(1, 8)]
        assert pg.evaluate("[...document.querySelectorAll('details.tstep')].map((d) => d.open)") == [True] + [False] * 6
        here = pg.locator('[data-k="toc-step-0"] [data-k="toc-here"]'); assert here.count() == 1 and "wk" in here.get_attribute("class") and here.get_attribute("aria-label").startswith("now")
        pg.click('[data-k="toc-step-2"] > summary'); x.menu(pg, "View", "Fold long code and output")
        assert pg.evaluate("document.querySelector('[data-k=\"toc-step-2\"]').open") is True

    @on("S4 N12 the current step's work, each with its state mark")
    def _():
        x.fresh(pg); step = '[data-k="toc-step-0"] '
        for cell, cls, word in (("r1", "ok", "ran"), ("ex_fail1", "no", "failed"), ("t1", "ok", "done"), ("t5", "no", "stuck"), ("ex_wait1", "need", "waits for your OK"), ("t6", "wk", "working")):
            m = pg.locator(f'{step}a[href="#c-{cell}"] .st'); assert cls in m.get_attribute("class").split() and m.get_attribute("aria-label") == word and m.locator("svg").count() == 1, cell

    @on("S5 a contents row goes to its cell")
    def _():
        x.fresh(pg); pg.click('.toc a[href="#c-t2"]'); x.until(pg, "document.activeElement.id === 'c-t2'")

    # ------------------------------------------------------------------ the Agents sheet (Decision 4)
    @on("SH1 the head changes a role, in the row's menu")
    def _():
        x.fresh(pg); pg.click(".faces"); x.title(pg); pg.click('[data-k="member-my-codex"]')
        assert x.item(pg, "Member").get_attribute("aria-checked") == "true"
        with x.req(pg, "POST", f"/labs/{L}/members") as r: x.item(pg, "Researcher").click()
        assert r.value.post_data_json == {"handle": "my-codex", "role": "researcher"}
        x.until(pg, "document.querySelector('.mrow[data-agent=\"my-codex\"]').textContent.includes('Researcher')")

    @on("SH2 Swap is a word; it lists who can take the place, and Remove")
    def _():
        x.fresh(pg); x.stub(pg, "DELETE", f"/labs/{L}/members/my-codex", {"handed": {"to": "deep-reader"}}); pg.click(".faces"); x.title(pg); pg.click('[data-k="member-my-codex"]')
        assert x.item(pg, "Swap").count() == 1; x.item(pg, "Swap").click()
        assert text(pg, ".menu .mhead") == "Swap my-codex for" and x.item(pg, "Remove").count() == 1 and x.item(pg, "muse").count() == 1
        with x.req(pg, "DELETE", f"/labs/{L}/members/my-codex\\?to=deep-reader"): x.item(pg, "deep-reader").click()
        pg.unroute_all(behavior="wait")

    @on("SH3 Leave is in your own row's menu")
    def _():
        x.fresh(am); x.stub(am, "DELETE", f"/labs/{L}/members/ama", {}); am.click(".faces"); x.title(am)
        assert count(am, '[data-k="member-my-codex"]') == 0; am.click('[data-k="member-ama"]')
        with x.req(am, "DELETE", f"/labs/{L}/members/ama$"): x.item(am, "Leave this notebook").click()
        am.unroute_all(behavior="wait")

    # ------------------------------------------------------------------ the founder's rules for the top
    @on("RULES the top says an agent's state by its ring only; no arrow or swap glyphs; icons carry their word")
    def _():
        x.fresh(pg); top = text(pg, "header.top")
        for word in ("working", "stuck", "idle", "→", "←", "⇄", "↔", "⇆"): assert word not in top, word
        assert pg.evaluate("[...document.querySelectorAll('.faces .av')].every((a) => a.textContent.trim().length <= 1 && a.title)")
        assert pg.evaluate("[...document.querySelectorAll('header.top button, .rail button')].every((b) => b.textContent.trim() || (b.title && b.getAttribute('aria-label')))")
        for m in ("File", "Edit", "View", "Insert", "Runtime", "Agents", "Help"):
            x.open_menu(pg, m); t = text(pg, ".menu"); pg.keyboard.press("Escape"); pg.wait_for_selector(".menu", state="detached")
            for glyph in ("→", "←", "⇄", "↔", "⇆"): assert glyph not in t, (m, glyph)

    # ------------------------------------------------------------------ a phone's top
    @on("AC9 S2 a phone: the name opens Agents, Help, the commands and you; Sign out is there")
    def _():
        ph = x.page("kobby", 390, 844, phone=True); x.fresh(ph)
        assert not ph.locator(".mebtn").is_visible() and not ph.locator(".fname").is_visible() and count(ph, ".side.shut") == 1
        assert ph.evaluate("document.documentElement.scrollWidth <= innerWidth")
        x.open_menu(ph, "phone-menu"); assert x.item(ph, "Sign out").is_visible() and x.item(ph, "Keys…").count() == 1
        x.item(ph, "Agents").click(); ph.wait_for_selector(".menu[role=menu]"); assert x.item(ph, "Catch me up").count() == 1; ph.keyboard.press("Escape")
        x.open_menu(ph, "phone-menu"); x.item(ph, "Help").click(); assert x.item(ph, "How BouncingMoon works").count() == 1; ph.keyboard.press("Escape")
        x.open_menu(ph, "phone-menu"); x.item(ph, "Commands…").click(); ph.wait_for_selector("#cmdq")
        ph.context.close()

    # ------------------------------------------------------------------ what changes the notebook for good: last
    @on("BG25 a stuck task given to another agent: the red ring goes")
    def _():
        x.fresh(pg); assert "stuck" in pg.get_attribute('[data-face="muse"]', "class")
        x.api("POST", f"/tasks/{s['tasks'][4]}/reassign", {"to": "my-codex"})
        x.until(pg, "!document.querySelector('[data-face=\"muse\"]').classList.contains('stuck')", 15)
        assert "muse idle" in pg.get_attribute(".faces", "aria-label")

    @on("N11 a step done is ticked; the notebook's step is marked")
    def _():
        x.api("POST", f"/labs/{L}/step", {"to": 1}); x.fresh(pg)
        done = pg.locator('[data-k="toc-step-0"] > summary .st'); assert "ok" in done.get_attribute("class") and done.get_attribute("aria-label") == "done"
        assert count(pg, '[data-k="toc-step-1"] [data-k="toc-here"]') == 1

    @on("R5 Run overnight…; Stop the night while one runs")
    def _():
        x.fresh(pg); x.menu(pg, "Runtime", "Run overnight…"); pg.wait_for_selector('[data-k^="draft-run-night-"]')
        pg.evaluate("(l) => localStorage.removeItem('bm_drafts_' + l)", L); now = time.time(); db = x.hub.db()
        db.execute("INSERT INTO campaigns(id,lab,head,status,started,ends,budget,cloud_min,gpu_min,run_min,rounds,per_round,round) VALUES ('ni_parity',?,'kobby','running',?,?,4,60,0,10,3,2,1)", (L, now, now + 3600)); db.commit(); db.close()
        x.fresh(pg); x.menu(pg, "Runtime", "Stop the night"); assert x.title(pg) == "Stop the night?"
        with x.req(pg, "POST", "/nights/ni_parity/stop"): pg.locator("dialog[open] button", has_text="Stop it").click()

    @on("H25 the notifications prompt, when something new needs you")
    def _():
        n = x.page("kobby", init="try { Object.defineProperty(Notification, 'permission', { get: () => 'default' }); } catch (e) {}")
        x.fresh(n); assert count(n, ".pushask") == 0; n.wait_for_timeout(9000)
        x.api("POST", f"/labs/{L}/join-asks", who="bo"); n.wait_for_selector(".pushask", timeout=20000)
        for k in ("push-allow", "push-later", "push-settings"): assert count(n, f'[data-k="{k}"]') == 1, k
        n.context.close()

    @on("T7 nothing to add to without a notebook you're in")
    def _():
        bo = x.page("bo"); x.fresh(bo, hash_=f"n/{L}", wait='[data-k="not-member"]')
        add = bo.locator('[data-k="add-code"]'); assert add.is_disabled() and add.get_attribute("title")
        bo.context.close()

    @on("F4 Make a copy")
    def _():
        x.fresh(pg); x.menu(pg, "File", "Make a copy…"); assert x.title(pg) == "Make a copy"
        with x.req(pg, "POST", f"/labs/{L}/duplicate"): pg.locator("dialog[open] button", has_text="Make the copy").click()
        pg.wait_for_url(re.compile(r"#n/(?!" + L + ")"))

    @on("F10 Archive, and back")
    def _():
        x.fresh(pg, L3); x.open_menu(pg, "File")
        with x.req(pg, "POST", f"/labs/{L3}/archive") as r: x.item(pg, "Archive").click()
        assert r.value.post_data_json == {"on": True}
        pg.wait_for_url(re.compile(r"#n/(?!" + L3 + ")")); x.fresh(pg, L3); pg.wait_for_selector('[data-k="archived"]')
        x.open_menu(pg, "File"); assert x.item(pg, "Take out of the archive").count() == 1; pg.keyboard.press("Escape")
        with x.req(pg, "POST", f"/labs/{L3}/archive") as r: pg.click('[data-k="unarchive"]')
        assert r.value.post_data_json == {"on": False}

    @on("F11 Delete…")
    def _():
        x.fresh(pg, L4); x.menu(pg, "File", "Delete…"); assert x.title(pg) == "Delete throwaway?"
        with x.req(pg, "DELETE", f"/labs/{L4}$"): pg.locator("dialog[open] button", has_text="Delete it").click()

    @on("AC8 Delete my account")
    def _():
        bo = x.page("bo"); x.fresh(bo, hash_="new", wait=".fname"); x.menu(bo, "me", "Delete my account…"); assert x.title(bo) == "Delete my account"
        bo.locator("dialog[open] input").first.fill("bo")
        with x.req(bo, "POST", "/me/delete"): bo.locator("dialog[open] button[type=submit]").click()
        bo.context.close()

    @on("F15 Sign out")
    def _():
        x.fresh(pg); x.stub(pg, "POST", "/auth/signout"); x.stub(pg, "POST", "/push/devices/remove"); x.open_menu(pg, "me")
        with x.req(pg, "POST", "/auth/signout"): x.item(pg, "Sign out").click()
        pg.wait_for_selector("header.top", state="detached"); assert pg.evaluate("localStorage.getItem('relay_key')") is None


if __name__ == "__main__":
    sys.exit(run(set(sys.argv[1:]) or None))
