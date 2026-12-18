"""Drawing: a show block an agent writes itself (HTML, SVG and JS), for what the fixed blocks can't show: motion, a step at
a time, a slider, something to press. The person asked "show me", and a heatmap or a scatter wasn't enough.

What keeps it safe is the frame, not the checks here. The hub serves the drawing from its own address with a header that
seals it (CSP sandbox allow-scripts, no allow-same-origin: an origin of its own that matches nothing), and a policy that
lets nothing in or out (default-src 'none'; scripts and styles only inline; pictures only data: and blob:). The app shows
it in <iframe sandbox="allow-scripts">. So it can't read the notebook, the person's key (sessionStorage of the app's
origin), cookies or storage, and it can't fetch, post a form, open a window or move the page. A srcdoc or blob: frame
would inherit the app's own policy (script-src 'self') and its inline script wouldn't run, so it is a URL of its own.

The checks here teach early: an address, fetch or storage in a drawing would fail in the frame anyway, so the hub says
what to do instead before anything is stored. The drawing is kept as one of the lab's files (a pointer in the block,
not 200 KB in every read of the notebook), and its numbers come from a named run.
"""
from __future__ import annotations

import html as htmllib
import re
from html.parser import HTMLParser
from typing import Optional

DRAWING_MAX = 200_000                      # bytes of one drawing's HTML
HEIGHT = (120, 1200)                       # how tall its frame may be, in px
HEIGHT_DEFAULT = 420

# what the drawing can do, as the frame's own policy: nothing reaches out, nothing comes in but its own inline code
CSP = ("sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
       "img-src data: blob:; media-src data: blob:; font-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'self'")
HEADERS = {"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
           "X-Robots-Tag": "noindex, nofollow", "Cache-Control": "private, max-age=3600", "Cross-Origin-Resource-Policy": "same-origin"}

# for agents. LINE goes in the show tool's description (read on every call); GUIDE, with its starter, comes back only
# when an agent sends {type: drawing} with no html, so the tokens are paid only by an agent about to draw
LINE = ("{type: drawing, title, html, run, caption?, height?} (your own sealed HTML, SVG and JS for motion, steps or a "
        "slider that heatmap, scatter and chart can't show; those cost fewer tokens. First show {type: drawing} with no "
        "html: the reply is the guide and a starter)")
GUIDE = (
    "Drawing guide. {type: drawing, title, html, run, caption?, height?} draws what heatmap, scatter and chart can't: motion, a change "
    "step by step, a slider, something to press. Those blocks cost far fewer tokens: use them when they fit. "
    "html is your own fragment (no <html> or <head>): <style>, markup, one <script>. It runs sealed: no network, no "
    "storage, no files or fonts from elsewhere, no moving to another page, so put the run's numbers in a const and name that run in run (ex_… or "
    "code_run:N); a drawing with no measured numbers says sketch: true instead. Up to 200 KB. The page gives you: "
    "ink on paper and colour only for state (var(--ink), --ink2, --line, --fill, --bg; --blue needs the person, "
    "--amber working, --green held up, --red failed; a word with every colour), text 13.5px or larger, the app's "
    "light or dark theme on its own, a frame 640 to 1200px wide (draw in a viewBox about 960 wide so text stays readable) and as tall as your content, and bm.el(tag, attrs, parent) and "
    "bm.play(slider, draw, ms). Starter: <div class=bar><button id=play>Play</button><input id=t type=range min=0 "
    "max=100 value=0><span class=say id=say></span></div><svg id=v viewBox='0 0 960 360'></svg><script>"
    "const D={before:0.05,after:0.88}; /* from run ex_… */ const v=document.getElementById('v'); "
    "const dot=bm.el('circle',{r:8,cy:180,fill:'var(--ink)'},v); function draw(p){dot.setAttribute('cx',80+800*p); "
    "say.textContent='match '+(D.before+(D.after-D.before)*p).toFixed(2)} t.oninput=()=>draw(t.value/100); "
    "play.onclick=()=>bm.play(t,draw,2400); draw(0)</script> Now show it again with your html.")

# the page around a drawing: the app's palette and type, the theme, a few defaults that already look right, two helpers,
# and its height said to the app (a number, and only that)
PALETTE_LIGHT = ("color-scheme:light;--bg:#FFFFFF;--ink:#1F2328;--ink2:#59636E;--line:#D8DCE1;--line2:#E3E6EA;--fill:#F3F4F6;"
                 "--blue:#2456C8;--amber:#8A5800;--green:#1F7A4D;--red:#B3261E")
PALETTE_DARK = ("color-scheme:dark;--bg:#0F1114;--ink:#E6E8EB;--ink2:#A3ABB6;--line:#2A2F36;--line2:#23272D;--fill:#23272D;"
                "--blue:#8FB1FA;--amber:#E0AC4A;--green:#63C492;--red:#F28B82")
PAGE_HEAD = (
    "<!DOCTYPE html><html lang=en{cls}><head><meta charset=utf-8>"
    "<style>:root{" + PALETTE_LIGHT + "}:root.dark{" + PALETTE_DARK + "}"
    "@media (prefers-color-scheme:dark){:root:not(.light){" + PALETTE_DARK + "}}"
    "html,body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 system-ui,-apple-system,'Segoe UI',sans-serif}"
    "body{padding:0 0 4px}svg{display:block;width:100%;height:auto;overflow:visible;font:15px system-ui,-apple-system,sans-serif}"
    "svg text{fill:var(--ink)}button,input,select{font:inherit;font-size:14px;color:var(--ink)}"
    "button{padding:4px 12px;min-height:30px;border:1px solid var(--line);border-radius:6px;background:var(--bg);cursor:pointer}"
    "button:hover{border-color:var(--ink2)}input[type=range]{accent-color:var(--ink);flex:1;max-width:360px}"
    ".bar{display:flex;flex-wrap:wrap;gap:8px 14px;align-items:center;padding:10px 14px;border-bottom:1px solid var(--line2);margin-bottom:8px}"
    ".say{font-size:14px;color:var(--ink2)}</style>"
    "<script>(function(){var last=0;function size(){var b=document.body;if(!b)return;"
    "var h=Math.ceil(b.getBoundingClientRect().height+parseFloat(getComputedStyle(b).marginTop||0)+parseFloat(getComputedStyle(b).marginBottom||0));"
    "if(Math.abs(h-last)>1){last=h;parent.postMessage(h,'*')}}"
    "var ns='http://www.w3.org/2000/svg';"
    "window.bm={el:function(t,a,p){var svg=/^(svg|g|circle|rect|line|path|text|tspan|polyline|polygon|ellipse|defs|marker|use|linearGradient|radialGradient|stop|clipPath|mask|pattern|symbol|foreignObject|image)$/.test(t)||!!(p&&p.namespaceURI===ns&&p.localName!=='foreignObject');"
    "var e=svg?document.createElementNS(ns,t):document.createElement(t);for(var k in a||{}){if(k==='text')e.textContent=a[k];else e.setAttribute(k,a[k])}"
    "if(p)p.appendChild(e);return e},"
    "play:function(s,draw,ms){ms=ms||2400;var t0=null;function go(n){if(t0===null)t0=n;"
    "var p=Math.min(1,(n-t0)/ms);if(s)s.value=(+(s.min||0))+p*((+(s.max||100))-(+(s.min||0)));draw(p);if(p<1)requestAnimationFrame(go)}"
    "requestAnimationFrame(go)}};"
    "addEventListener('load',function(){parent.postMessage(-1,'*');last=-9;size();if(window.ResizeObserver)new ResizeObserver(size).observe(document.body)});"
    "addEventListener('resize',size)})()</script></head><body>")


# opened on its own (a new tab, a copied link), a drawing is framed by this page, whose frame-src 'self' holds it in place
FULL_CSP = ("default-src 'none'; style-src 'unsafe-inline'; frame-src 'self'; base-uri 'none'; form-action 'none'; "
            "frame-ancestors 'none'")
FULL_HEADERS = {**HEADERS, "Content-Security-Policy": FULL_CSP}


def full_page(title: str, src: str) -> str:
    t = htmllib.escape(title or "Drawing")
    return ("<!DOCTYPE html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{t}</title><style>html,body{{margin:0;height:100%;background:#fff;color:#1F2328;font:15px system-ui,sans-serif}}"
            "@media (prefers-color-scheme:dark){html,body{background:#0F1114;color:#E6E8EB}}"
            "h1{font-size:15px;font-weight:600;margin:0;padding:12px 16px}"
            "iframe{display:block;width:100%;height:calc(100% - 46px);border:0}</style></head><body>"
            f"<h1>{t}</h1><iframe sandbox=allow-scripts referrerpolicy=no-referrer src='{htmllib.escape(src)}' title='{t}'></iframe></body></html>")


class DrawingError(Exception):
    pass


# ------------------------------------------------------------------ what the hub refuses, and how to fix it
NAMESPACES = re.compile(r"https?://www\.w3\.org/(?:2000/svg|1999/xhtml|1999/xlink|XML/1998/namespace|2000/xmlns/?)(?![\w./-])", re.I)
ADDRESS = re.compile(r"\b(?:https?|wss?|ftp)://[^\s'\"<>)`]{0,60}", re.I)
SCHEMELESS = re.compile(r"""(?:\b(?:src|href|action|poster|srcset|xlink:href|formaction)\s*=\s*["']?\s*|url\(\s*["']?\s*|@import\s+(?:url\(\s*)?["']?\s*)//""", re.I)
CSS_URL = re.compile(r"""url\(\s*(["']?)\s*(?!data:|blob:|#|\1\s*\))([^)'"]{0,40})""", re.I)
CSS_IMPORT = re.compile(r"@import\b", re.I)
NETWORK = (
    (re.compile(r"(?<![\w$.])fetch\s*\("), "fetch("),
    (re.compile(r"\bXMLHttpRequest\b"), "XMLHttpRequest"),
    (re.compile(r"\bWebSocket\b"), "WebSocket"),
    (re.compile(r"\bEventSource\b"), "EventSource"),
    (re.compile(r"\bsendBeacon\b"), "sendBeacon"),
    (re.compile(r"\bRTCPeerConnection\b"), "RTCPeerConnection"),
    (re.compile(r"\bimportScripts\b"), "importScripts"),
    (re.compile(r"(?<![\w$.])import\s*\("), "import("),
    (re.compile(r"^\s*import\s+[\w{*$][^;\n]*?\bfrom\s*['\"]", re.M), "import … from"),
    (re.compile(r"\bnew\s+(?:Shared)?Worker\b"), "new Worker"),
    (re.compile(r"\bwindow\.open\s*\("), "window.open("),
)
# best effort: code can always build a call these don't match. The frame is the guard: the app's and the shared page's
# frame-src 'self' stops the frame opening any other address, and a drawing opened on its own is framed by the hub too
NAVIGATE = (
    (re.compile(r"\blocation\s*\.\s*(?:href|pathname|search|host|hostname|port|protocol)\s*=(?!=)"), "location.href ="),
    (re.compile(r"\blocation\s*\.\s*(?:assign|replace)\s*\("), "location.assign / replace"),
    (re.compile(r"(?<![\w$])(?:(?:window|document|self|top|parent|globalThis)\s*\.\s*)?location\s*=(?!=)"), "location ="),
    (re.compile(r"\bnavigation\s*\.\s*navigate\b"), "navigation.navigate"),
    (re.compile(r"\bcreateElement\s*\(\s*['\"`]a['\"`]\s*\)"), "a link made in code"),
    (re.compile(r"(?<![\w$.])open\s*\(\s*['\"`]"), "open("),
)
STORAGE = re.compile(r"\b(localStorage|sessionStorage|indexedDB|document\.cookie|caches\.open)\b")
BANNED_TAGS = {"iframe": "a frame inside it", "frame": "a frame inside it", "object": "an embedded object",
               "embed": "an embedded object", "base": "a <base>", "form": "a form", "link": "a <link> (a stylesheet or font from elsewhere)",
               "portal": "a portal", "applet": "an applet"}
URL_ATTRS = {"src", "href", "xlink:href", "srcset", "poster", "action", "formaction", "data", "background", "ping", "manifest"}
LOCAL = re.compile(r"^\s*(data:|blob:|#|javascript:\s*void|$)", re.I)


class _Shape(HTMLParser):
    """Walks the tags once: what would try to load something, and a <script> or <style> left open."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.problem: Optional[str] = None
        self.open = {"script": 0, "style": 0}
        self.scripts = 0

    def handle_starttag(self, tag, attrs):
        self._tag(tag, attrs)
        if tag in self.open:
            self.open[tag] += 1
            self.scripts += tag == "script"

    def handle_startendtag(self, tag, attrs):
        self._tag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in self.open and self.open[tag]:
            self.open[tag] -= 1

    def _tag(self, tag, attrs):
        if self.problem:
            return
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag in BANNED_TAGS:
            self.problem = (f"it has {BANNED_TAGS[tag]}, which can't work in a sealed drawing. "
                            + ("Put the CSS in a <style> inside the drawing; fonts come from the page (system-ui)." if tag == "link" else
                               "Draw it in this one page with SVG and JS; a control (button, slider) needs no form." if tag == "form" else
                               "Draw everything in this one page."))
        elif tag == "script" and "src" in a:
            self.problem = (f"<script src={a['src'][:60]!r}> loads code from elsewhere, and nothing loads in a sealed drawing. "
                            "Write the code inside <script>…</script>, with no library from a CDN (plain SVG and JS draw it all).")
        elif tag == "meta" and "http-equiv" in a:
            self.problem = "a <meta http-equiv> can't work in a sealed drawing. Leave it out: the page around the drawing sets everything."
        else:
            for k, v in a.items():
                if k in URL_ATTRS and not LOCAL.match(v):
                    self.problem = (f"<{tag} {k}={v[:60]!r}> points at a file or an address, and a sealed drawing can't load one. "
                                    "Put a picture in as a data: URL, or draw it with SVG; link inside the drawing only with #id.")
                    return


def check(v, where: str) -> str:
    """The drawing's HTML, or DrawingError saying exactly what to change. The frame is the real guard: this catches what
    would fail in it, before anything is stored."""
    if not isinstance(v, str) or not v.strip():
        raise DrawingError(f"{where}: your drawing's HTML, as text (a <style>, the markup, and a <script>).")
    size = len(v.encode("utf-8"))
    if size > DRAWING_MAX:
        raise DrawingError(f"{where}: {size // 1000} KB; a drawing is at most {DRAWING_MAX // 1000} KB. Round the numbers "
                           "(3 significant digits), keep only the points the eye can tell apart, and build repeated shapes in a "
                           "loop instead of writing each one out. A grid of numbers on its own is a heatmap block.")
    if "\x00" in v:
        raise DrawingError(f"{where}: plain text, no NUL characters.")
    plain = NAMESPACES.sub("", v)
    m = ADDRESS.search(plain)
    if m:
        raise DrawingError(f"{where}: it has an address ({m.group(0)[:60]}…), and a drawing is sealed: nothing from the "
                           "internet loads in it, and it can't link out. Write the code and styles inline with no library from "
                           "a CDN, put pictures in as data: URLs, and name sources in the caption or your task's result. "
                           "(SVG's own namespace, http://www.w3.org/2000/svg, is fine.)")
    if SCHEMELESS.search(plain) or CSS_IMPORT.search(plain):
        raise DrawingError(f"{where}: it loads something from another address (// or @import), and a sealed drawing can't. "
                           "Write it inline.")
    m = CSS_URL.search(plain)
    if m:
        raise DrawingError(f"{where}: url({m.group(2)[:40]}) points at a file, and a sealed drawing can't load one. Use a "
                           "data: URL, url(#id) for an SVG gradient or pattern, or draw it.")
    for rx, word in NETWORK:
        if rx.search(plain):
            raise DrawingError(f"{where}: it uses {word}, and a drawing can't reach the network, the hub or other windows. "
                               "Put the run's numbers in the code as a const (const D = {...}) and draw from that.")
    for rx, word in NAVIGATE:
        if rx.search(plain):
            raise DrawingError(f"{where}: it moves to another page ({word}), and a sealed drawing stays where it is: it can't "
                               "open an address. Change what it shows in place (a step, a slider), and name any address in the "
                               "caption or your task's result.")
    m = STORAGE.search(plain)
    if m:
        raise DrawingError(f"{where}: it uses {m.group(1)}, and a sealed drawing has no storage or cookies (it would stop "
                           "with an error). Keep its state in variables.")
    p = _Shape()
    try:
        p.feed(v)
        p.close()
    except Exception:                                   # HTMLParser is lenient; anything it can't take isn't a drawing
        raise DrawingError(f"{where}: this doesn't read as HTML. Send a <style>, the markup and a <script>.") from None
    if p.problem:
        raise DrawingError(f"{where}: {p.problem}")
    for tag, n in p.open.items():
        if n:
            raise DrawingError(f"{where}: a <{tag}> isn't closed. End it with </{tag}>.")
    return v


def height(v, where: str) -> int:
    if v is None:
        return HEIGHT_DEFAULT
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        raise DrawingError(f"{where}: a number of pixels ({HEIGHT[0]} to {HEIGHT[1]}).")
    return int(max(HEIGHT[0], min(HEIGHT[1], v)))


def page(code: str, theme: Optional[str]) -> str:
    """The page the frame opens: the app's palette and the theme it is in, then the agent's drawing as it wrote it."""
    cls = f" class={theme}" if theme in ("light", "dark") else ""
    return PAGE_HEAD.replace("{cls}", cls, 1) + code + "</body></html>"


def slug(title: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", htmllib.unescape(title or "").lower()).strip("-")
    if len(s) > 56:                                   # cut between words
        s = s[:57].rsplit("-", 1)[0]
    return f"drawing-{s or 'untitled'}.html"
