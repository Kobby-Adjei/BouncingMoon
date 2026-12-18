"""A drawing: a show block an agent writes itself (HTML, SVG and JS) when the fixed blocks can't show it (motion, a step
at a time, a slider). The hub refuses what couldn't work sealed and says how to fix it, keeps the code as one of the
lab's files (the block holds a pointer), and serves it from a signed link with a policy that lets nothing in or out."""
import json

import pytest

from relay import drawing as D
from relay import show as S
from relay.experiments import ExperimentIn
from relay.tests.test_talk import H, cell, give, hub, mcp  # noqa: F401  (hub is a fixture)

# the approved mock's animation, as an agent would write it: model B's parts slide under their twins in model A
LINE_UP = """<div class=bar><button id=play>Play</button><input id=t type=range min=0 max=100 value=0>
<span class=say id=say></span></div>
<svg id=v viewBox='0 0 1000 340'></svg>
<script>
// numbers from the run ex_4f2a91: the order of model B's parts, and the match before and after
const D = {perm: [11, 3, 14, 0, 7, 9, 1, 15, 5, 12, 2, 8, 13, 4, 10, 6], before: 0.05, after: 0.88};
const N = D.perm.length, v = document.getElementById('v');
const X = (i) => 140 + i * 52, shade = (i) => Math.round(235 - i * 12);
bm.el('text', {x: 20, y: 75, text: 'Model A'}, v);
bm.el('text', {x: 20, y: 265, text: 'Model B'}, v);
for (let i = 0; i < N; i++) { const g = shade(i);
  bm.el('rect', {x: X(i) - 20, y: 50, width: 40, height: 40, rx: 4, fill: `rgb(${g},${g},${g})`, stroke: 'var(--ink)'}, v); }
const lines = [], boxes = [];
D.perm.forEach((i, j) => { const g = shade(i);
  lines.push(bm.el('line', {stroke: 'var(--ink2)', 'stroke-width': 1.5, 'stroke-dasharray': '4 4'}, v));
  boxes.push([bm.el('rect', {width: 40, height: 40, rx: 4, y: 240, fill: `rgb(${g},${g},${g})`, stroke: 'var(--ink)'}, v), j, i]); });
const ease = (t) => t < .5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
function draw(p) { const e = ease(p);
  boxes.forEach(([b, j, i], k) => { const x = X(j) + (X(i) - X(j)) * e; b.setAttribute('x', x - 20);
    const l = lines[k]; l.setAttribute('x1', X(i)); l.setAttribute('y1', 90); l.setAttribute('x2', x); l.setAttribute('y2', 240);
    l.setAttribute('stroke-dasharray', e > .98 ? '' : '4 4'); });
  const m = (D.before + (D.after - D.before) * e).toFixed(2);
  say.textContent = p < .02 ? `Before: model B's parts in their own order. Match ${m}` : p > .98 ? `After: each part sits under its twin. Match ${m}` : `Sliding into place… match ${m}`; }
t.oninput = () => draw(t.value / 100);
play.onclick = () => bm.play(t, draw, 2400);
draw(0);
</script>"""


def drawing(**kw):
    return {"type": "drawing", "title": "Lining up layer 6: model B's parts slide into model A's order", "html": LINE_UP,
            "run": "ex_0123456789", "caption": "Each square is one part of layer 6.", **kw}


def a_run(app, lab, n, who="codex"):
    return app.state.experiments.propose(who, ExperimentIn(lab=lab["id"], title="Line up layer 6", code="print(1)", minutes=5, task=n))["id"]


# ------------------------------------------------------------------ the shape: what couldn't work sealed is refused, with the fix
def test_a_drawing_validates_and_what_couldnt_work_sealed_is_refused_with_how_to_fix_it():
    b = S.validate([drawing(height=380)])[0]
    assert b["html"] == LINE_UP and b["height"] == 380 and b["run"] == "ex_0123456789" and not b["sketch"]
    assert S.validate([drawing(height=99999)])[0]["height"] == 1200 and S.validate([drawing()])[0]["height"] == 420
    assert S.validate([drawing(run=None, sketch=True)])[0]["sketch"]
    fine = [                                                  # what a sealed drawing may hold
        "<svg xmlns='http://www.w3.org/2000/svg' xmlns:xlink='http://www.w3.org/1999/xlink'><use href='#a'/></svg>",
        "<style>.a{fill:url(#grad)}</style><svg><defs><linearGradient id=grad></linearGradient></defs></svg>",
        "<img src='data:image/png;base64,iVBORw0KGgo=' alt='x'><script>const prefetch = 1; node.parent.x = 2;</script>",
        "<a href='#step2'>Step 2</a><script>document.createElementNS('http://www.w3.org/2000/svg', 'g')</script>",
        "<script>if (location.hash === '#b') step = 2; location.hash = '#a'; const here = location.href;</script>",
    ]
    for html in fine:
        assert S.validate([drawing(html=html)])[0]["html"] == html
    bad = [
        ("<script src='https://cdn.jsdelivr.net/npm/d3@7'></script>", "no library from a CDN"),
        ("<script src='d3.js'></script>", "Write the code inside <script>"),
        ("<img src='https://example.com/x.png'>", "it has an address"),
        ("<img src='//example.com/x.png'>", "(// or @import)"),
        ("<img src='/files/m_0123456789abcdef/original'>", "data: URL"),
        ("<style>@import 'x.css';</style>", "(// or @import)"),
        ("<style>body{background:url(bg.png)}</style>", "url(bg.png)"),
        ("<link rel=stylesheet href='x.css'>", "Put the CSS in a <style>"),
        ("<iframe src='data:text/html,x'></iframe>", "Draw everything in this one page"),
        ("<form><input></form>", "needs no form"),
        ("<meta http-equiv=refresh content='0;url=x'>", "<meta http-equiv>"),
        ("<script>fetch('/labs')</script>", "it uses fetch("),
        ("<script>const x = new XMLHttpRequest()</script>", "XMLHttpRequest"),
        ("<script>new WebSocket('ws:x')</script>", "WebSocket"),
        ("<script>import('./x.js')</script>", "import("),
        ("<script>navigator.sendBeacon('/x', 'y')</script>", "sendBeacon"),
        ("<script>window.open('x')</script>", "window.open("),
        # moving to another page (best effort: the frame-src of the page around it is the guard)
        ("<script>location.href = atob('aHR0cA==')</script>", "it moves to another page (location.href =)"),
        ("<script>window.location = u</script>", "(location =)"),
        ("<script>location.assign(u)</script>", "(location.assign / replace)"),
        ("<script>document.location.replace(u)</script>", "(location.assign / replace)"),
        ("<script>navigation.navigate(u)</script>", "(navigation.navigate)"),
        ("<script>const a = document.createElement('a'); a.href = u; a.click()</script>", "(a link made in code)"),
        ("<script>localStorage.setItem('a', 1)</script>", "no storage or cookies"),
        ("<script>console.log(document.cookie)</script>", "document.cookie"),
        ("<script>let a = 1;", "a <script> isn't closed"),
        ("", "your drawing's HTML"),
        ("x" * (D.DRAWING_MAX + 1), "at most 200 KB. Round the numbers"),
    ]
    for html, says in bad:
        with pytest.raises(S.ShowError) as e:
            S.validate([drawing(html=html)])
        assert says in str(e.value), (html[:60], str(e.value))
        assert str(e.value).startswith("blocks[0].html: "), str(e.value)
    for b, says in (({"run": None}, "name the run its numbers come from"), ({"sketch": True}, "run or sketch: true, not both"),
                    ({"run": "the big run"}, "ex_… or code_run:N"), ({"height": "tall"}, "a number of pixels"),
                    ({"title": "<b>x</b>"}, "plain text only"), ({"onload": "x"}, "no field 'onload'")):
        with pytest.raises(S.ShowError, match=None) as e:
            S.validate([drawing(**b)])
        assert says in str(e.value), (b, str(e.value))
    with pytest.raises(S.ShowError, match="one drawing per show"):
        S.validate([drawing(), drawing()])
    # its html is a file, not part of the show's own 48 KB
    assert S.validate([drawing(html="<p>" + "x" * 150_000 + "</p>")])


# ------------------------------------------------------------------ kept as a lab file, served sealed
def test_a_drawing_is_kept_as_a_lab_file_and_served_sealed_by_a_signed_link(hub):
    app, c, t, lab = hub
    n = give(c, t, lab, what="Show me how the reordering lines up the two models. Animate it.")
    mcp(c, t["codex"], "start_task", {"task": n})
    run = a_run(app, lab, n)
    text, bad = mcp(c, t["codex"], "show", {"task": n, "blocks": [drawing(run=run)]})
    assert not bad and "Your drawing is the notebook's file drawing-lining-up-layer-6-model-b-s-parts-slide-into-model-a-s.html (2 KB)" in text, text
    nb = c.get(f"/labs/{lab['id']}/notebook", headers=H(t["kobby"])).json()
    assert "bm.play(t, draw, 2400)" not in json.dumps(nb)                    # every read of the notebook carries a pointer only
    b = next(x for x in nb["cells"] if x.get("task") == n)["shows"][0]["blocks"][0]
    assert b["type"] == "drawing" and "html" not in b and b["run"] == run and b["size"] == len(LINE_UP.encode())
    assert b["name"].startswith("drawing-") and b["src"].startswith("/m/") and b["src"].endswith("/drawing")
    again = cell(c, t, lab, n)["shows"][0]["blocks"][0]["src"]
    assert again == b["src"]                                                  # the same address all day: the frame isn't reloaded
    files = c.get(f"/labs/{lab['id']}/files", headers=H(t["kobby"])).json()["files"]
    assert any(f["id"] == b["file"] and f["name"] == b["name"] for f in files)          # one of the lab's files
    assert f"Drawing: {b['title']} (sealed HTML, " in app.state.show.text([b]) and f"numbers from {run})" in app.state.show.text([b])
    # its page: the agent's code inside the app's palette, under a policy that lets nothing in or out
    r = c.get(b["src"])
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    csp = r.headers["content-security-policy"]
    assert csp.startswith("sandbox allow-scripts;") and "allow-same-origin" not in csp and "default-src 'none'" in csp
    assert "connect-src" not in csp and "script-src 'unsafe-inline'" in csp and "img-src data: blob:" in csp
    assert "frame-ancestors 'self'" in csp and "form-action 'none'" in csp and r.headers["referrer-policy"] == "no-referrer"
    assert LINE_UP in r.text and "--ink:#1F2328" in r.text and "parent.postMessage(h,'*')" in r.text and "<html lang=en>" in r.text
    assert "<html lang=en class=dark>" in c.get(b["src"] + "?theme=dark").text
    assert "<html lang=en>" in c.get(b["src"] + "?theme=<script>").text          # anything else: the reader's own setting
    code = c.get(b["src"] + "?view=code")
    assert code.text == LINE_UP and code.headers["content-type"].startswith("text/plain") and "sandbox" in code.headers["content-security-policy"]
    down = c.get(b["src"] + "?view=file")
    assert down.text == LINE_UP and down.headers["content-disposition"] == f'attachment; filename="{b["name"]}"'
    # opened on its own (a tab, a copied link) it is framed by a page of the hub's, never run unframed
    for full in (c.get(b["src"], headers={"Sec-Fetch-Dest": "document"}), c.get(b["src"] + "?view=full&theme=dark")):
        assert full.status_code == 200 and LINE_UP not in full.text
        fcsp = full.headers["content-security-policy"]
        assert "frame-src 'self'" in fcsp and "script-src" not in fcsp and "default-src 'none'" in fcsp
        assert "<iframe sandbox=allow-scripts referrerpolicy=no-referrer src='" + b["src"] in full.text
        assert "<h1>Lining up layer 6: model B&#x27;s parts slide into model A&#x27;s order</h1>" in full.text
    assert "drawing?theme=dark'" in full.text
    assert LINE_UP in c.get(b["src"], headers={"Sec-Fetch-Dest": "iframe"}).text
    # only a drawing, only by a good signature
    tok = b["src"].split("/")[2]
    assert c.get(b["src"].replace(tok, tok[:-3] + ("AAA" if not tok.endswith("AAA") else "BBB"))).status_code == 404
    other = app.state.files.from_text("kobby", "notes.html", "<p>not a drawing</p>")
    with app.state.store.tx() as db:
        app.state.labs.attach(db, lab["id"], "kobby", [other["id"]])
    assert c.get(app.state.files.link(other["id"]) + "/drawing").status_code == 404
    # its run is one of this notebook's: another lab's run, or no run at all, is refused
    other_lab = c.post("/labs", headers=H(t["kobby"]), json={"name": "Other", "question": "Another question?",
                                                             "members": [{"handle": "codex", "role": "researcher"}]}).json()
    m = give(c, t, other_lab, what="x")
    mcp(c, t["codex"], "start_task", {"task": m})
    theirs = a_run(app, other_lab, m)
    for r_, says in ((theirs, f"no run {theirs} in this notebook"), ("ex_aaaaaaaaaa", "no run ex_aaaaaaaaaa"), ("code_run:999", "no run code_run:999")):
        text, bad = mcp(c, t["codex"], "show", {"task": n, "blocks": [drawing(run=r_)]})
        assert bad and says in text, text
    text, bad = mcp(c, t["codex"], "show", {"task": n, "blocks": [drawing(run=None, sketch=True, title="How reordering works")]})
    assert not bad, text
    sk = cell(c, t, lab, n)["shows"][-1]["blocks"][0]
    assert sk["sketch"] and "a sketch, no run's numbers)" in app.state.show.text([sk])


def test_the_app_and_the_shared_page_may_frame_the_hub_and_the_shared_page_draws_it_sealed(hub):
    app, c, t, lab = hub
    assert "frame-src 'self'" in c.get("/app").headers["content-security-policy"]
    from relay import readonly, share
    assert "frame-src 'self'" in share.HEADERS["Content-Security-Policy"] and "script-src 'none'" in share.HEADERS["Content-Security-Policy"]
    b = {**S.validate([drawing()])[0], "file": "m_0123456789abcdef", "name": "drawing-x.html", "size": 3100}
    b.pop("html")
    page = type("P", (), {"nb": {"files": {b["file"]: {"name": b["name"], "page": "/m/tok/original"}}, "cells": []},
                          "labels": {"ex_0123456789": "run 1"}, "to": lambda self, r, t=None: t or r})()
    html = readonly.show_block(b, page)
    assert "<iframe class=sb-draw sandbox=allow-scripts referrerpolicy=no-referrer loading=lazy src='/m/tok/drawing' style='height:420px'" in html
    assert "allow-same-origin" not in html and "<script" not in html
    assert "href='/m/tok/drawing?view=code' target=_blank rel=noopener>See its code" in html
    assert "Sealed: it can't see the notebook, keys or the internet · numbers from the run “run 1” · 3 KB" in html
    assert "in the notebook's files" in readonly.show_block(b, None)                 # no link: its name, no frame


def test_agents_are_told_when_to_draw_and_get_a_starter(hub):
    app, c, t, lab = hub
    tools = c.post("/mcp", headers=H(t["codex"]), json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()["result"]["tools"]
    d = next(x for x in tools if x["name"] == "show")["description"]
    # one line in the description (read on every call); the guide and starter only when an agent is about to draw
    assert D.LINE in d and "Starter:" not in d and "bm.play" not in d and len(D.LINE) < 320
    n = give(c, t, lab)
    mcp(c, t["codex"], "start_task", {"task": n})
    text, bad = mcp(c, t["codex"], "show", {"task": n, "blocks": [{"type": "drawing"}]})
    assert bad and text == D.GUIDE and "cost far fewer tokens" in text and "Starter: <div class=bar><button id=play>Play</button>" in text
    assert "bm.play(t,draw,2400)" in text and text.endswith("Now show it again with your html.")
    assert not cell(c, t, lab, n).get("shows")                                      # asking showed nothing
    text, _ = mcp(c, t["codex"], "lab", {"lab": lab["id"]})
    assert "write a drawing: your own HTML, SVG and JS, run sealed, with the run's numbers in it and that run named" in text
    from relay import connector
    assert "a drawing you write when it moves or needs a slider" in connector.INSTRUCTIONS
    starter = D.GUIDE.split("Starter: ", 1)[1].rsplit(" Now show it again", 1)[0]
    assert S.validate([drawing(html=starter)])                                       # the starter itself passes the checks
