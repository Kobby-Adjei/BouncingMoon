"""A blind vote in Chrome, against a hub served here: two snake games side by side, names hidden, each sealed in its own
frame. Playing one is a click and the arrow keys; voting shows the names without loading the games again; once the
person's pairs are done the cell ranks the models; Ask people to vote is a sheet that holds the page still, and the link
opens a page of its own where anyone votes without signing in."""
import tempfile

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient

from relay.hub import create_app
from relay.tests.test_drawing_browser import chrome
from relay.tests.test_show_pictures_browser import serve

H = lambda t: {"Authorization": f"Bearer {t}"}

# three small games, as three models might write them: one plays, one stops at its title, one plays on a light board
GAME = """<!DOCTYPE html><html><head><meta charset=utf-8><style>html,body{margin:0;height:100%;background:__BG__;overflow:hidden}
canvas{display:block;width:100%;height:100%}</style></head><body><canvas id=c></canvas><script>
const c=document.getElementById('c'),x=c.getContext('2d');let W,H,S=20,snake=[[8,9],[7,9],[6,9],[6,10],[6,11]],dir=[1,0],food=[16,5],score=7,on=__MOVES__,ticks=0;
function size(){W=c.width=innerWidth;H=c.height=innerHeight}size();addEventListener('resize',size);
addEventListener('keydown',e=>{const k={ArrowUp:[0,-1],ArrowDown:[0,1],ArrowLeft:[-1,0],ArrowRight:[1,0]}[e.key];if(k&&on){dir=k;e.preventDefault()}document.body.dataset.key=e.key});
function draw(){x.fillStyle='__BG__';x.fillRect(0,0,W,H);x.strokeStyle='__GRID__';for(let i=14;i<W-14;i+=S){x.beginPath();x.moveTo(i,14);x.lineTo(i,H-14);x.stroke()}
for(let j=14;j<H-14;j+=S){x.beginPath();x.moveTo(14,j);x.lineTo(W-14,j);x.stroke()}
if(__TITLE__){x.fillStyle='__INK__';x.font='700 30px system-ui';x.textAlign='center';x.fillText('SNAKE',W/2,H/2-6);x.font='14px system-ui';x.fillStyle='__DIM__';x.fillText('Press any key',W/2,H/2+20);return}
x.fillStyle='#F2C14E';x.beginPath();x.arc(14+food[0]*S+S/2,14+food[1]*S+S/2,7,0,7);x.fill();
x.fillStyle='__SNAKE__';for(const[a,b]of snake)x.fillRect(14+a*S+1,14+b*S+1,S-2,S-2);
x.fillStyle='__INK__';x.font='600 15px ui-monospace,Menlo,monospace';x.textAlign='right';x.fillText('SCORE '+score+' · SPEED 3',W-24,38)}
setInterval(()=>{if(on&&!__TITLE__){ticks++;const h=snake[0],n=[(h[0]+dir[0]+30)%30,(h[1]+dir[1]+14)%14];snake.unshift(n);snake.pop()}draw()},260);draw();
</script></body></html>"""


def game(bg="#0F1720", grid="#1b2633", ink="#E7EDF3", dim="#9AA7B4", snake="#7CD992", moves=True, title=False):
    return (GAME.replace("__BG__", bg).replace("__GRID__", grid).replace("__INK__", ink).replace("__DIM__", dim).replace("__SNAKE__", snake)
            .replace("__MOVES__", "true" if moves else "false").replace("__TITLE__", "true" if title else "false"))


GAMES = [("OLMo-2-32B, after surgery", "the receiver", game(), [("loads", True), ("no errors", True), ("keys move it", True)]),
         ("OLMo-2-32B, before", None, game(moves=False, title=True), [("loads", True), ("no errors", True), ("keys move it", False)]),
         ("Qwen2.5-Coder-32B", "the donor", game(bg="#FBF7F1", grid="#EDE6DA", ink="#1F2328", dim="#59636E", snake="#2F6B4F"),
          [("loads", True), ("no errors", True), ("keys move it", True)])]


def build(games=GAMES):
    """A notebook whose agent asked three models for a snake game and showed a vote. -> app, the head's key, lab, task, vote."""
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token="adm", hosted_workers=False, file_threads=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H("adm"), json={"handle": "kobby"}).json()["token"]
    c.post("/agents", headers=H(kob), json={"handle": "claudebob"})
    lab = c.post("/labs", headers=H(kob), json={"name": "Shared inner structure", "question": "Does a layer moved from one model help another write code?",
                                               "members": [{"handle": "claudebob", "role": "lead"}]}).json()["id"]
    n = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Ask each model for a snake game, then let people vote."}).json()["task"]["id"]
    app.state.tasks.start("claudebob", n)
    items = []
    for k, (name, role, html, checks) in enumerate(games):
        m = app.state.files.from_text("claudebob", f"snake-{k + 1}.html", html)
        with app.state.store.tx() as db:
            app.state.labs.attach(db, lab, "claudebob", [m["id"]], task=n)
        items.append({"file": m["id"], "name": name, **({"role": role} if role else {}), "checks": [{"name": a, "ok": b} for a, b in checks]})
    app.state.show.show("claudebob", n, [{"type": "vote", "question": "Build a snake game in one HTML file. Arrow keys, a score, speeds up as it grows.",
                                          "items": items}])
    with app.state.store.ro() as db:
        vid = db.execute("SELECT id FROM votes").fetchone()["id"]
    return app, kob, lab, n, vid


def open_notebook(p, port, kob, lab, dark=False, height=1000):
    b = chrome(p)
    ctx = b.new_context(viewport={"width": 1440, "height": height}, color_scheme="dark" if dark else "light")
    pg = ctx.new_page()
    pg.set_default_timeout(20000)
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
    pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
    pg.reload(wait_until="load")
    pg.locator(".sb-vote iframe.vt-page").first.wait_for(state="attached", timeout=60000)
    return b, pg


def frame_of(pg, side):
    src = pg.locator(f".sb-vote [data-k$='-{side}'] iframe.vt-page").get_attribute("src")
    for _ in range(200):
        fr = next((f for f in pg.frames if f.url.endswith(src)), None)
        if fr and fr.locator("canvas").count():
            return fr
        pg.wait_for_timeout(100)
    raise AssertionError("the page's frame never loaded")


def test_a_blind_vote_plays_sealed_reveals_names_after_the_vote_and_ranks(tmp_path):
    app, kob, lab, n, vid = build()
    server, port = serve(app)
    try:
        with sync_api.sync_playwright() as p:
            b, pg = open_notebook(p, port, kob, lab)
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            box = pg.locator(".sb-vote")
            assert "asked 3 models the same thing · 3 pairs to judge" in box.locator(".vt-head").text_content()
            assert box.locator(".vt-q").text_content().startswith("“Build a snake game")
            assert "0 of 3 for you" in box.locator(".vt-head").text_content()
            frames = box.locator("iframe.vt-page")
            assert frames.count() == 2 and all(frames.nth(i).get_attribute("sandbox") == "allow-scripts" for i in range(2))
            text = box.text_content()
            assert not any(name in text for name, *_ in GAMES)                    # no names before the vote
            # sealed: an origin of its own, no way to the notebook or the key
            fa = frame_of(pg, "a")
            assert fa.evaluate("self.origin") == "null"
            got = fa.evaluate("""async () => { const r = {};
                try { r.parent = 'reached ' + parent.document.title; } catch (e) { r.parent = 'threw'; }
                try { localStorage.getItem('relay_key'); r.storage = 'reached'; } catch (e) { r.storage = 'threw'; }
                try { await fetch('/labs'); r.fetch = 'reached'; } catch (e) { r.fetch = 'failed'; }
                return r; }""")
            assert got == {"parent": "threw", "storage": "threw", "fetch": "failed"}, got
            # play: click inside, then the arrow keys reach the game
            for _ in range(40):                       # the notebook settles first (its frames load, the page scrolls to the newest)
                box.locator("iframe.vt-page").first.click()
                pg.keyboard.press("ArrowDown")
                if fa.evaluate("document.body.dataset.key") == "ArrowDown":
                    break
                pg.wait_for_timeout(250)
            assert fa.evaluate("document.body.dataset.key") == "ArrowDown"
            fa.evaluate("window.__still = 1")                                   # marks this load of the page
            # the menu: Ask people to vote is a sheet that holds the page still
            box.locator("[data-k^='vote-menu-']").click()
            pg.locator(".menu button", has_text="Ask people to vote").click()
            sheet = pg.locator("dialog.sheet[open]")
            sheet.wait_for()
            assert "Votes are anonymous. Agents can't vote." in sheet.text_content()
            assert pg.evaluate("getComputedStyle(document.documentElement).overflow") == "hidden"
            assert sheet.locator("[data-k='vote-mode-members']").is_checked()
            sheet.locator("label", has_text="Anyone with the link").click()
            for _ in range(50):
                if sheet.locator(".vt-linkbox:not(.off)").count():
                    break
                pg.wait_for_timeout(100)
            link = sheet.locator(".vt-linkbox .mono").text_content()
            assert "/v/" in link
            sheet.locator("button.x").click()
            # vote A: the names show, the pick is outlined, and the games keep running (not loaded again)
            box.locator("[data-k='vote-pick-a']").click()
            box.locator(".vt-side.picked").wait_for()
            names = box.locator(".vt-who").all_text_contents()
            assert len(names) == 2 and all(any(nm in w for nm, *_ in GAMES) for w in names), names
            assert box.locator(".vt-side.picked").locator("text=your pick").count() == 1
            assert box.locator(".vt-checks li").count() == 6
            assert frame_of(pg, "a").evaluate("window.__still") == 1
            assert "1 of 3 · your vote counts once per pair" in box.text_content()
            pg.wait_for_timeout(2500)                                             # a live redraw leaves it as it is
            assert box.locator(".vt-side.picked").count() == 1 and frame_of(pg, "a").evaluate("window.__still") == 1
            # the cell itself is drawn again (its agent says a line on the task): the vote's games still keep running
            app.state.narration.narrate("claudebob", n, "Three games are up: vote on each pair.")
            pg.locator(f"#c-t{n}", has_text="Three games are up").wait_for()
            assert box.locator(".vt-side.picked").count() == 1 and frame_of(pg, "a").evaluate("window.__still") == 1
            # the next two, then the ranking
            for pick in ("tie", "b"):
                box.locator("[data-k^='vote-next-']").click()
                box.locator("[data-k='vote-pick-a']").wait_for()
                assert not any(name in box.text_content() for name, *_ in GAMES)
                if pick == "tie":
                    box.locator("button", has_text="Both work equally well").click()
                    box.locator("text=You said both work equally well.").wait_for()
                else:
                    box.locator("[data-k='vote-pick-b']").click()
                    box.locator(".vt-side.picked").wait_for()
            box.locator("[data-k^='vote-next-']", has_text="See the ranking").click()
            box.locator("table.vt-rank").wait_for()
            rows = box.locator("table.vt-rank tbody tr:not(.vt-scale)")
            assert rows.count() == 3
            assert "3 votes from 1 person" in box.locator(".vt-head").text_content()
            assert box.locator(".vt-dot").count() == 3 and box.locator(".vt-range").count() == 3
            assert not errors, errors
            # anyone with the link: a page of its own, no sign-in, never the notebook
            other = b.new_context(viewport={"width": 1280, "height": 900}).new_page()
            other.goto(f"http://127.0.0.1:{port}{link[link.index('/v/'):]}")
            other.locator("iframe.page").first.wait_for(state="attached")
            assert "Shared inner structure" not in other.content() and other.locator("h1").text_content().startswith("“Build a snake game")
            assert other.locator("iframe.page").first.get_attribute("sandbox") == "allow-scripts"
            other.locator("button", has_text="B is better").click()
            other.locator(".side.picked").wait_for()
            assert any(nm in other.locator(".side.picked .who").text_content() for nm, *_ in GAMES)
            assert other.evaluate("localStorage.getItem('bm_voter')")
            with app.state.store.ro() as db:
                assert db.execute("SELECT COUNT(*) FROM vote_ballots WHERE voter LIKE 'link:%'").fetchone()[0] == 1
            b.close()
    finally:
        server.should_exit = True


def test_a_vote_cell_drawn_again_keeps_both_games_and_draws_the_rest_new():
    """A note put in above the vote, saved and deleted, and the task finishing: both games keep running through each, and
    the cell's ⋯ holds what the task can do now (a kept ⋯ would still offer Stop and never Copy the result)."""
    app, kob, lab, n, vid = build()
    server, port = serve(app)
    try:
        with sync_api.sync_playwright() as p:
            b, pg = open_notebook(p, port, kob, lab)
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            cell, box = pg.locator(f"#c-t{n}"), pg.locator(".sb-vote")
            app.state.narration.narrate("claudebob", n, "Three games are up: vote on each pair.")
            cell.locator(".say", has_text="Three games are up").wait_for()
            for side in ("a", "b"):
                frame_of(pg, side).evaluate("window.__still = 1")             # marks this load of each page

            def still():
                return [frame_of(pg, side).evaluate("window.__still") for side in ("a", "b")]

            def menu_labels():
                cell.hover()
                cell.locator(f"[data-k='ct-more-t{n}']").click()
                pg.locator(".menu button").first.wait_for()
                got = [t.strip() for t in pg.locator(".menu button").all_text_contents()]
                pg.keyboard.press("Escape")
                pg.locator(".menu").wait_for(state="detached")
                return got

            assert "Stop" in menu_labels()
            # Add a note: its editor goes in after the agent's line, above the vote
            cell.hover()
            cell.locator(f"[data-k='ct-more-t{n}']").click()
            pg.locator(".menu button", has_text="Add a note").click()
            ed = cell.locator(f"[data-k='pnote-edit-t{n}']")
            ed.wait_for()
            assert cell.evaluate("c => { const p = c.querySelector('.pnote'), s = c.querySelector('.shows'); return !!(p.compareDocumentPosition(s) & Node.DOCUMENT_POSITION_FOLLOWING); }")
            assert still() == [1, 1]
            pg.keyboard.type("Game A turns faster.")
            cell.get_by_role("button", name="Save").click()
            cell.locator(f"[data-k='pnote-t{n}']", has_text="Game A turns faster.").wait_for()
            assert still() == [1, 1]
            # cleared and saved: the note goes, the games stay
            cell.locator(f"[data-k='pnote-t{n}']").click()
            ed.wait_for()
            ed.fill("")
            cell.get_by_role("button", name="Save").click()
            cell.locator(".pnote").wait_for(state="detached")
            assert still() == [1, 1]
            # the task finishes: the cell is drawn again, its ⋯ is the new one
            app.state.tasks.finish("claudebob", n, "Three games are up, one vote across them.", [])
            for _ in range(100):
                if "Copy the result" in (labels := menu_labels()):
                    break
                pg.wait_for_timeout(200)
            assert "Copy the result" in labels and "Stop" not in labels, labels
            assert still() == [1, 1]
            assert box.locator("iframe.vt-page").count() == 2
            assert not errors, errors
            b.close()
    finally:
        server.should_exit = True
