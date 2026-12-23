"""The notebook, read-only, as one page of plain HTML: what a shared link (/l/{token}) shows.

It draws the same cells the app draws (web/app.js), from the same read (notebook.build), with the app's own stylesheet
(its fonts, colour tokens, light and dark), in the app's frame: contents on the left, the cells across the rest. Nothing
on it runs: the page is served with no script at all, so what the app does with a click is here a link, a fold
(<details>) or a line of text. Every value that came from the record is escaped before it is placed; an agent's text is
drawn as the app's text cells draw it (headings, lists, bold, code and links to http(s) pages, nothing else), worked out
from the escaped text, so no markup an agent wrote can reach the page.

The verdict's plot and numbers are the app's: the same strip plot, the same table, the same Δ (new minus current, its
sign kept; "lower is better" said in words), formatted with hypotheses.num so the two pages print the same digits.
"""
from __future__ import annotations

import contextvars
import html
import math
import pathlib
import re
from datetime import datetime, timezone
from typing import Optional

from .hypotheses import bar_words, num, signed
from .tasks import first_line

WEB = pathlib.Path(__file__).resolve().parent / "web"
from .providers import COMPANY_NAMES as COMPANY  # noqa: E402  (a maker only OpenRouter names shows by its own name)
COMPANY_OF = {"claude": "anthropic", "openai": "openai", "codex": "openai", "gemini": "google", "grok": "xai"}
TINT = {"anthropic": "#B5562B", "openai": "#0E7C66", "google": "#7B4AB8", "xai": "#4A5560", "person": "#3B5BA9", "agent": "#6B5B3E"}
AGENT_COLORS = {"ink": "#3B3833", "blue": "#1E4F90", "green": "#1A6B4C", "oxide": "#8A3B24", "amber": "#835300", "plum": "#6B3A78",
                "teal": "#1F6870", "slate": "#4F5966"}
LOGO = {"claude": "claude", "claude-code": "claude", "codex": "codex", "openai": "openai", "gemini": "gemini", "grok": "grok",
        "muse": "muse", "cursor": "cursor", "copilot": "copilot", "openrouter": "openrouter"}
HUB = "Worked out by the hub from the record. No model is involved."


def esc(x) -> str:
    return html.escape(str(x if x is not None else ""), quote=True)


_CSS = None


def app_css() -> str:
    """The app's own stylesheet (the <style> in web/app.html), so the shared page can't drift from the notebook's look."""
    global _CSS
    if _CSS is None:
        m = re.search(r"<style>(.*?)</style>", (WEB / "app.html").read_text(), re.S)
        _CSS = m.group(1) if m else ""
    return _CSS


# ---------------------------------------------------------------- small words, as the app says them
def stamp(t) -> str:
    return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%-d %b %Y, %H:%M UTC") if t else ""


def hhmm(t) -> str:
    return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%H:%M") if t else ""


def dur(sec) -> str:
    if sec is None:
        return ""
    return f"{round(sec)}s" if sec < 60 else f"{round(sec / 60)}m" if sec < 3600 else f"{sec / 3600:.{1 if sec < 36000 else 0}f}h"


def money(v) -> str:
    v = v or 0
    return f"${v:.2f}" if v < 10 else f"${round(v)}"


def pval(p) -> str:
    if p is None:
        return "–"
    return f"{p:.1e}".replace("e-0", "e-").replace("e+0", "e+") if p < 0.0001 else f"{p:.4f}" if p < 0.01 else f"{p:.2f}"


def gist(text, n: int = 6) -> str:
    w = " ".join(str(text or "").split()).split(" ")
    return re.sub(r"[.,;:!?]+$", "", " ".join(w[:n])) + ("…" if len(w) > n else "")


def short(text, n: int = 60) -> str:
    t = " ".join(str(text or "").split())
    return t[:n - 1].rstrip() + "…" if len(t) > n else t


def list_words(xs: list) -> str:
    return "".join(xs) if len(xs) < 2 else f"{', '.join(xs[:-1])} and {xs[-1]}"


# ---------------------------------------------------------------- an agent's text, tidied for the person (as the app does)
# References an agent left in its text (a file's m_…, "task 31", a run's ex_… or code_run:N, an idea's hy_…, a prior-work
# answer's pw_…, a paper's pa_…, evidence ev_…) become the plain names they stand for, linked to their cell, or go; the
# punctuation they leave is tidied. Long text folds after about five lines. A plan reads as a checklist.
REF = re.compile(r"\b(?:m_[0-9a-f]{8,}|ex_[0-9a-f]{6,}|hy_[0-9a-f]{6,}|pw_[0-9a-f]{6,}|ev_[0-9a-f]{6,}|pa_[0-9a-f]{6,}|lab_[0-9a-f]{6,}"
                 r"|code_run:\d+|[Tt]ask\s+#?\d+)\b")
REF_ONLY = re.compile(r"^(?:m_[0-9a-f]{8,}|ex_[0-9a-f]{6,}|hy_[0-9a-f]{6,}|pw_[0-9a-f]{6,}|ev_[0-9a-f]{6,}|pa_[0-9a-f]{6,}|lab_[0-9a-f]{6,}|code_run:\d+)$")
PAGE: contextvars.ContextVar = contextvars.ContextVar("page", default=None)    # the Page being drawn: what references name
FOLD_LINES, LINE_CHARS = 5, 110


GROUNDS = {"light": ("#FFFFFF", "#F6F7F8", "#F0F3F8"), "dark": ("#0F1114", "#171A1F", "#1C2027")}   # page, code cell, hover


def _lum(hexc: str) -> float:
    v = [int(hexc[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    v = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in v]
    return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def ink_for(hexc: str, theme: str) -> str:
    """An agent's colour as text: darkened (light theme) or lightened (dark) until it reads at 4.5:1 on every ground.
    The same steps as the app's inkFor."""
    rgb = [float(int(hexc[i:i + 2], 16)) for i in (1, 3, 5)]
    out = lambda: "#" + "".join(f"{round(v):02X}" for v in rgb)
    for _ in range(60):
        if all(contrast(out(), g) >= 4.5 for g in GROUNDS[theme]):
            break
        rgb = [v + (255 - v) * 0.08 if theme == "dark" else v * 0.92 for v in rgb]
    return out()


def tidy_punct(s: str) -> str:
    """What a removed reference leaves: "( , )", "(, x", "x ,)", double commas and spaces."""
    s = re.sub(r"\(\s*(?:[,;]\s*)*\)", "", s)
    s = re.sub(r"\(\s*[,;]\s*", "(", s)
    s = re.sub(r"\s*[,;]\s*\)", ")", s)
    s = re.sub(r",(\s*,)+", ",", s)
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r"[ \t]+([,.;:)])", r"\1", s)
    return re.sub(r"^\s*[,;:]\s*", "", s)


def bare(line: Optional[str]) -> str:
    """One line of an agent's text without its marks: no heading #s, bold stars or code ticks (for the contents)."""
    return re.sub(r"\*\*|__|`", "", re.sub(r"^\s*#{1,6}\s+", "", line or "")).strip()


def plain(text: str) -> str:
    """Plain words from an agent, escaped, with its references named (or gone) and the names in it marked."""
    page = PAGE.get()
    return page.tidy(text) if page else esc(text)


def fold_cut(text: str) -> Optional[str]:
    """The first ~5 lines of a text, cut at a sentence or a word; None when it's short enough to show whole."""
    src = str(text or "").replace("\r", "").strip().split("\n")
    if sum(max(1, math.ceil(len(x) / LINE_CHARS)) for x in src if x.strip()) <= FOLD_LINES + 1:
        return None
    out, lines = [], 0
    for x in src:
        if not x.strip():
            out.append(x)
            continue
        need = max(1, math.ceil(len(x) / LINE_CHARS))
        if lines + need <= FOLD_LINES:
            out.append(x)
            lines += need
            continue
        room = (FOLD_LINES - lines) * LINE_CHARS
        if room >= 40:
            part = x[:room]
            end = max(part.rfind(". "), part.rfind("? "), part.rfind("! "))
            out.append(part[:end + 1] if end > room / 3 else re.sub(r"\s+\S*$", "", part) + " …")
        break
    return "\n".join(out).strip()


PLAN_LABELS = [("test", r"testing|what we(?:'re| are)? test(?:ing)?|we test|what we test|tests?|the test|question|goal"),
               ("pass", r"pass(?:es)? if|pass rule|pass criteri(?:on|a)|passing|(?:it )?counts as true if|success(?: criteri(?:on|a))?"),
               ("steps", r"steps|plan|the plan|how|method|next steps"),
               ("questions", r"open questions?|questions?|needs from you|for you|to decide"),
               ("next", r"next")]
PLAN_LINE = re.compile(r"^(?:#{1,6}\s*)?(?:\*\*)?([A-Za-z' ]{2,40}?)(?:\*\*)?\s*:(?:\*\*)?\s*(.*)$")


def plan_of(text) -> Optional[dict]:
    """A plan written in its labelled parts (Testing:, Pass if:, Steps:, Open questions:), or None."""
    plan, at, found = {"test": "", "pass": "", "steps": [], "questions": [], "next": "", "guessed": False}, None, set()
    for raw in str(text or "").replace("\r", "").split("\n"):
        line = raw.strip()
        if not line:
            continue
        m = PLAN_LINE.match(line)
        kind = next((k for k, rx in PLAN_LABELS if m and re.fullmatch(rx, m.group(1).strip(), re.I)), None)
        if kind:
            at = kind
            found.add(kind)
            line = m.group(2).strip()
            if not line:
                continue
        elif not at:
            continue
        line = re.sub(r"^(?:[-*•]|\d+[.)]|\[[ xX]\])\s+", "", line)
        if at in ("test", "pass", "next"):
            plan[at] = f"{plan[at]} {line}".strip()
        elif not re.fullmatch(r"none\.?", line, re.I):
            plan[at].append(line)
    return plan if len(found & {"test", "pass", "steps", "questions"}) >= 2 else None


def plan_guess(text) -> Optional[dict]:
    """A plan written as running text: its pass rule, what it tests, its other points and its questions, by sentence."""
    t = " ".join(str(text or "").split())
    if not t or t.startswith("Done in this step:"):
        return None
    sents = [x.strip() for x in re.split(r"(?<=[.!?…])\s+(?=[A-Z0-9“\"(])", t) if x.strip()]
    sents = [x for x in sents if not re.fullmatch(r"(?:the\s+)?(?:plan|this)(?:\s+step)?\s+(?:is\s+)?done[.!]?", x, re.I)]
    if len(sents) < 2:
        return None
    rule = (next((x for x in sents if re.match(r"(?:pass(?:es)?\s+(?:criteri\w*|rule|if)|(?:it\s+)?counts as true if|success criteri\w*)\b", x, re.I)), None)
            or next((x for x in sents if re.search(r"\bpass(?:es)? if\b|\bcounts as true\b|\bmust beat\b", x, re.I)), None))
    rest = [x for x in sents if x is not rule]
    qs = [x for x in rest if x.endswith("?")]
    rest = [x for x in rest if not x.endswith("?")]
    if not rule and not qs:
        return None
    return {"test": rest[0] if rest else "", "pass": re.sub(r"^(?:pass(?:es)?\s+(?:criteri\w*|rule)|success criteri\w*)\s*:\s*", "", rule or "", flags=re.I),
            "steps": rest[1:7], "questions": qs, "next": "", "guessed": True}


# ---------------------------------------------------------------- an agent's text: escaped first, then a few marks
INLINE = re.compile(r"\*\*([^*\n]+)\*\*|`([^`\n]+)`|\[([^\]\n]+)\]\((https?://[^\s)]+)\)|(https?://[^\s<>()]+[^\s<>().,;:!?'\"])")


def inline(text: str) -> str:
    out, last = [], 0
    for m in INLINE.finditer(text):
        out.append(plain(text[last:m.start()]))
        if m.group(1):
            out.append(f"<b>{plain(m.group(1))}</b>")
        elif m.group(2):
            out.append(plain(m.group(2)) if REF_ONLY.match(m.group(2)) else f"<code>{esc(m.group(2))}</code>")
        else:
            url = m.group(4) or m.group(5)
            out.append(f"<a href=\"{esc(url)}\" target=_blank rel=\"noopener noreferrer\">{esc(m.group(3) or m.group(5))}</a>")
        last = m.end()
    out.append(plain(text[last:]))
    return "".join(out)


def prose(text) -> str:
    """The app's prose(): headings, lists, bold, code and links, and nothing else."""
    out, para, lst, code = [], [], None, None

    def flush():
        nonlocal para
        if para:
            out.append(f"<p>{inline(' '.join(para))}</p>")
        para = []

    def close_list():
        nonlocal lst
        if lst:
            out.append(f"<{lst[0]}>" + "".join(f"<li>{x}</li>" for x in lst[1]) + f"</{lst[0]}>")
        lst = None

    for raw in str(text or "").replace("\r", "").split("\n"):
        if code is not None:
            if re.match(r"^\s*```", raw):
                out.append(f"<pre class=cmd>{esc(chr(10).join(code))}</pre>")
                code = None
            else:
                code.append(raw)
            continue
        line = raw.rstrip()
        if re.match(r"^\s*```", line):
            flush(); close_list(); code = []
        elif not line.strip():
            flush(); close_list()
        elif (m := re.match(r"^(#{1,6})\s+(.*)$", line)):
            flush(); close_list()
            tag = "h2" if len(m.group(1)) == 1 else "h3"
            out.append(f"<{tag}>{inline(m.group(2))}</{tag}>")
        elif (m := re.match(r"^\s*(?:[-*•]|(\d+)[.)])\s+(.*)$", line)):
            flush()
            tag = "ol" if m.group(1) else "ul"
            if not lst or lst[0] != tag:
                close_list()
                lst = (tag, [])
            lst[1].append(inline(m.group(2)))
        else:
            if lst and re.match(r"^\s{2,}", raw) and lst[1]:
                lst[1][-1] += " " + inline(line.strip())
                continue
            close_list()
            para.append(line.strip())
    close_list()
    if code is not None:
        out.append(f"<pre class=cmd>{esc(chr(10).join(code))}</pre>")
    flush()
    return "".join(out)


def fold_prose(text) -> str:
    """Text that folds after about five lines: the start, and a "more" that shows all of it in its place."""
    cut = fold_cut(text)
    if not cut:
        return prose(text)
    return (f"<div class=fold><div class=cut>{prose(cut)}</div><details class=more><summary><span class=mo>more</span><span class=le>less</span></summary>"
            f"<div class=whole>{prose(text)}</div></details></div>")


def prose_out(text) -> str:
    t = str(text or "")
    if not t.strip():
        return ""
    return f"<div class=outp>{fold_prose(t)}</div>"


def plan_html(p: dict) -> str:
    """A plan as a short checklist: what we test, the pass rule in one sentence, the steps, the open questions."""
    row = lambda label, v: f"<dt>{esc(label)}</dt><dd>{v}</dd>"
    tag = lambda cls: "ol" if cls == "ticks" else "ul"           # the steps numbered, as in the app
    lst = lambda xs, cls: f"<{tag(cls)} class='plist {cls}'>" + "".join(f"<li>{inline(x)}</li>" for x in xs) + f"</{tag(cls)}>"
    out = [row("The plan" if p.get("guessed") else "What we test", inline(p["test"])) if p["test"] else "",
           row("Pass rule", inline(p["pass"]) if p["pass"] else "<span class=dim>not said</span>"),
           row("Steps", lst(p["steps"], "ticks")) if p["steps"] else "",
           row("Open questions", lst(p["questions"], "qs") if p["questions"] else "<span class=dim>none</span>"),
           row("Next", inline(p["next"])) if p.get("next") else ""]
    return f"<dl class=plan>{''.join(out)}</dl>"


PY = set("False None True and as assert async await break class continue def del elif else except finally for from global if import in is "
         "lambda nonlocal not or pass raise return try while with yield".split())
PYRX = re.compile(r"(#[^\n]*)|((?:[rbfRBF]{0,2})(?:\"\"\"[\s\S]*?\"\"\"|'''[\s\S]*?'''|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'))"
                  r"|(\b\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?\b)|([A-Za-z_]\w*)")


def python(code: str) -> str:
    """The app's colours for code: comments, strings, numbers, keywords, names being defined."""
    out, last, prev = [], 0, ""
    for m in PYRX.finditer(code):
        if m.start() > last:
            out.append(esc(code[last:m.start()]))
        t = m.group(0)
        cls = "c" if m.group(1) else "s" if m.group(2) else "n" if m.group(3) else "k" if t in PY else "f" if prev in ("def", "class") else None
        out.append(f"<span class={cls}>{esc(t)}</span>" if cls else esc(t))
        prev = t if m.group(4) else ""
        last = m.end()
    out.append(esc(code[last:]))
    return "".join(out)


def folded(text: str, keep: int) -> tuple:
    """Long text shows its first lines, and the rest in a fold (the app's "Show all N lines")."""
    lines = str(text or "").rstrip("\n").split("\n")
    if len(lines) <= keep + 4:
        return "\n".join(lines), ""
    return "\n".join(lines[:keep]), "\n".join(lines[keep:]), len(lines)


# ---------------------------------------------------------------- the page's notebook
class Page:
    def __init__(self, nb: dict, files: Optional[list] = None):
        self.nb, self.files = nb, files or []
        self.ideas = {x["id"]: x for x in nb["ideas"]}
        self.people = nb["people"]
        self.lab = nb["lab"]
        self.labels = nb.get("labels") or {}             # run ref -> "run 1", "run 1 v2"
        self.cell_of = {v["ref"]: x["id"] for x in nb["cells"] if x["kind"] in ("run", "experiment")
                        for v in [x, *(x.get("versions") or [])]}
        self.cell_ids = {x["id"] for x in nb["cells"]}

    # ---- who wrote it
    def who(self, handle) -> dict:
        p = self.people.get(handle) or {}
        person = bool(p.get("person"))
        company = p.get("company") or COMPANY_OF.get(p.get("provider") or "")
        name = p.get("name") or handle
        kind = "" if person else (p.get("kind_label") or "")
        return {"name": name, "person": person, "company": company, "color": AGENT_COLORS.get(p.get("color") or ""),
                "logo": None if person else LOGO.get(p.get("provider") or ""), "tint": TINT.get("person" if person else company or "agent", TINT["agent"]),
                "title": handle if person else " · ".join(x for x in [handle if name == handle else f"{name} ({handle})", kind,
                                                                       COMPANY.get(company or "", company)] if x)}

    def nm(self, handle) -> str:
        return self.who(handle)["name"] if handle else "the hub"

    def avatar(self, handle, cls: str = "sm") -> str:
        if handle is None:
            return f"<span class='av hub {cls}' title='{esc(HUB)}' aria-hidden=true>H</span>"
        w = self.who(handle)
        if not w["color"] and w["logo"]:
            return (f"<span class='av logo {cls}' style='background:{w['tint']};color:#fff' title='{esc(w['title'])}' aria-hidden=true>"
                    f"<i style='--logo:url(\"/logos/{w['logo']}.svg\")'></i></span>")
        return (f"<span class='av {cls}' style='background:{w['color'] or w['tint']};color:#fff' title='{esc(w['title'])}' aria-hidden=true>"
                f"{esc((w['name'][:1] or '?').upper())}</span>")

    def byline(self, handle) -> str:
        title = HUB if handle is None else self.who(handle)["title"]
        return f"<span class=who title='{esc(title)}'>{self.avatar(handle)}<span>{esc('Hub, no model' if handle is None else self.nm(handle))}</span></span>"

    # ---- the pieces of a cell
    @staticmethod
    def cell(cid, body: str, cls: str = "", n=None, mark: str = "") -> str:
        return (f"<section class='cell {cls}' id='c-{esc(cid)}'><div class=gut>{f'<span>[{n}]</span>' if n is not None else ''}{mark}</div>"
                f"<div class=cbody>{body}</div></section>")

    @staticmethod
    def tick(sec=None) -> str:
        return f"<span class='mk ok'>✓{(' ' + dur(sec)) if sec is not None else ''}<span class=vh> done</span></span>"

    @staticmethod
    def cross(word) -> str:
        return f"<span class='mk no' title='{esc(word)}'>✕<span class=vh> {esc(word)}</span></span>"

    @staticmethod
    def star(sec=None) -> str:
        return f"<span class='mk spin' title=Running>[*]{(' ' + dur(sec)) if sec is not None else ''}</span>"

    @staticmethod
    def m(state) -> str:
        return {"pass": "<span class='m ok'>✓</span>", "fail": "<span class='m no'>✕</span>", "close": "<span class='m warn'>~</span>",
                "n/a": "<span class=m>–</span>"}.get(state, "<span class=m>…</span>")

    def chk(self, state, label, says=None) -> str:
        word = {"pass": "yes", "fail": "no", "waiting": "not yet", "n/a": "doesn't apply", "close": "partly"}.get(state, state)
        return f"<span class=chk title='{esc(says or '')}'>{self.m(state)} {esc(label)}<span class=vh>: {esc(word)}</span></span>"

    def code_box(self, code, by, head: str = "", hub: bool = False) -> str:
        f = folded(code or "", 40)
        rest = f"<details class=more><summary>Show all {f[2]} lines</summary><pre class=out>{python(f[1])}</pre></details>" if len(f) > 2 else ""
        return f"<div class='box by'><pre>{head}{python(f[0])}</pre>{self.byline(None if hub else by)}</div>{rest}"

    def cmd_box(self, by, inner: str) -> str:
        return f"<div class='box by'><pre class=wrap>{inner}</pre>{self.byline(by)}</div>"

    @staticmethod
    def output(text, cls: str = "") -> str:
        if not str(text or "").strip():
            return ""
        f = folded(text, 30)
        rest = f"<details class=more><summary>Show all {f[2]} lines</summary><pre class='out {cls}'>{esc(f[1])}</pre></details>" if len(f) > 2 else ""
        return f"<pre class='out {cls}'>{esc(f[0])}</pre>{rest}"

    @staticmethod
    def kw(text) -> str:
        return f"<span class=f>{esc(text)}</span>"

    def iname(self, x) -> str:
        return gist(x["text"])

    # ---- an agent's references, named: the app's tidy(), as HTML
    def ref_html(self, ref: str, before: str, after: str = "") -> Optional[str]:
        """The thing a reference names, linked to its cell in its own words; None: it is left out."""
        cells = self.nb["cells"]
        link = lambda cid, text, title="": f"<a class=ref href='#c-{esc(cid)}'" + (f" title='{esc(title)}'" if title else "") + f">{esc(text)}</a>"
        m = re.fullmatch(r"[Tt]ask\s+#?(\d+)", ref)
        if m:
            c = next((k for k in cells if k.get("task") == int(m.group(1)) and k["kind"] in ("task", "check", "signoff")), None)
            if not c:
                return None
            words = f"“{gist(c['what'], 5)}”"
            owner = None if c["kind"] == "signoff" else c["by"]
            said = owner and any(re.search(r"(^|[^\w-])" + re.escape(w.lower()) + r"([^\w-]|$)", near)        # its owner is named there
                                 for w in {owner, self.nm(owner)} for near in (before[-60:].lower(), after[:40].lower()))
            return (f"{self.name_html(owner)}’s " if owner and not said else "") + link(c["id"], words, c["what"])
        if ref.startswith(("ex_", "code_run:")):
            return self.to(ref) if ref in self.labels else None
        if ref.startswith("hy_"):
            x = self.ideas.get(ref)
            return link(x["id"], f"{x['label']} “{self.iname(x)}”", x["text"]) if x else None
        if ref.startswith("pw_"):
            x = next((y for y in self.ideas.values() if any(a.get("id") == ref for a in (y.get("novelty") or {}).get("answers") or [])), None)
            c = x and next((k for k in cells if k["kind"] == "novelty" and x["id"] in (k.get("idea"), *(k.get("also") or []))), None)
            return (link(c["id"], f"the prior-work answer on {x['label']}") if c else esc(f"the prior-work answer on {x['label']}")) if x else None
        if ref.startswith("pa_"):
            c = next((k for k in cells if k["kind"] == "paper" and k["id"] == ref), None)
            return link(c["id"], c.get("title") or f"arXiv:{c['arxiv']}") if c else None
        if ref.startswith("lab_"):
            return "this notebook" if ref == self.lab.get("id") else None
        if ref.startswith("m_"):
            f = (self.nb.get("files") or {}).get(ref)          # a file the page lists: its name, linked to it
            return f"<a class=ref href='{esc(f['page'])}'>{esc(f['name'])}</a>" if f else None
        return None                                       # evidence: its quote shows with the claims

    def name_html(self, handle, text: Optional[str] = None) -> str:
        """A name in running text: an agent in its own colour with its small mark, linked to its latest cell; a person bold."""
        w = self.who(handle)
        if w["person"]:
            return f"<b class=pn>{esc(text or w['name'])}</b>"
        color = w["color"] or w["tint"]
        last = next((k["id"] for k in reversed(self.nb["cells"]) if k.get("by") == handle), None)
        attrs = f"class=an style='--al:{ink_for(color, 'light')};--ad:{ink_for(color, 'dark')}' title='{esc(w['title'])}'"
        inner = self.avatar(handle, "xs") + esc(text or w["name"])
        return f"<a {attrs} href='#c-{esc(last)}'>{inner}</a>" if last else f"<span {attrs}>{inner}</span>"

    def name_rx(self):
        """The names to mark, as the app's nameRx: handles (any case when they have a hyphen, digit or underscore; a
        person's capitalised too) and display names."""
        if getattr(self, "_names", None) is None:
            of, alts = {}, []
            for k in self.people:
                w = self.who(k)
                forms = {k} | ({k[:1].upper() + k[1:]} if w["person"] else set()) | ({w["name"]} if w["name"] != k and len(w["name"]) >= 2 else set())
                for f in forms:
                    ci = bool(re.search(r"[-_\d]", f)) and f == k
                    of[f.lower() if ci else f] = k
                    alts.append((f, ci))
            alts.sort(key=lambda x: -len(x[0]))
            body = "|".join((("(?i:" + re.escape(f) + ")") if ci else re.escape(f)) for f, ci in alts)
            self._names = (re.compile(r"(?<![\w@./-])@?(" + body + r")(?![\w-]|\.\w)") if body else None, of)
        return self._names

    def names(self, text: str) -> str:
        rx, of = self.name_rx()
        if not rx or not text:
            return esc(text)
        out, last = [], 0
        for m in rx.finditer(text):
            handle = of.get(m.group(1)) or of.get(m.group(1).lower())
            if not handle:
                continue
            out.append(esc(text[last:m.start()]))
            out.append(self.name_html(handle, m.group(0)))
            last = m.end()
        out.append(esc(text[last:]))
        return "".join(out)

    def tidy(self, text: str) -> str:
        """Plain text, escaped: references named or left out, and what they leave tidied."""
        text = str(text or "")
        nodes, out, last = [], "", 0
        for m in REF.finditer(text):
            out += text[last:m.start()]
            got = self.ref_html(m.group(0), text[:m.start()], text[m.end():])
            if got is not None:
                nodes.append(got)
                out += f"\x01{len(nodes) - 1}\x02"
            last = m.end()
        if not nodes and last == 0:
            return self.names(text)
        out = tidy_punct(out + text[last:])
        parts = re.split(r"\x01(\d+)\x02", out)
        return "".join(nodes[int(x)] if i % 2 else self.names(x) for i, x in enumerate(parts))

    def standing(self, x) -> tuple:
        if x["status"] == "survived":
            nv = x["novelty"]["state"]
            return ("New", "ok") if nv == "new" else ("Holds, shown before", "warn") if nv == "already_shown" else ("Holds", "ok")
        if x["status"] == "falsified":
            return ("Failed", "no")
        if x.get("not_tested"):                       # stopped before any result (hypotheses.not_tested): not settled either way
            return ("Not tested yet", "dim")
        if x.get("replaced"):
            return ("Replaced", "dim")
        if x["status"] == "inconclusive":
            return ("Not settled", "dim")
        if x["status"] == "withdrawn":
            return ("Withdrawn", "dim")
        if x["status"] == "testing":
            return ("Being tested", "dim")
        return ("Not tested yet", "dim")

    # ---- the cells, as the app draws them, with nothing to press
    def task(self, c, n) -> str:
        x = self.ideas.get(c.get("idea") or "")
        mark = self.tick(c["seconds"]) if c["status"] == "done" else self.cross("stuck") if c["status"] == "stuck" else self.star() if c["status"] == "working" else ""
        what = (f"{self.kw('test:')} {esc(self.iname(x))}\n" if x else "") + self.tidy(c["what"])
        quotes = "".join(
            "<blockquote>" + (f"<mark>{esc(k['quote'])}</mark>" if k["status"] in ("verified", "abstract", "run") else f"<span>{esc(k['quote'])}</span>")
            + f"<span class=src>{self.source(k.get('source'))}"
            + ("" if k["status"] in ("verified", "abstract", "run") else "<span class=no> · words not found in it</span>")
            + "".join(f" · {esc(self.nm(q['by']))} opened it too: {esc({'holds': 'holds', 'partly': 'partly holds', 'fails': 'doesn’t hold'}.get(q['verdict'], q['verdict'] or ''))}"
                      for q in k.get("checks") or [])
            + "</span></blockquote>" for k in c["claims"] if k["kind"] in ("source", "run") and k.get("quote"))
        checks = []
        if c["status"] == "done":
            src = [k for k in c["claims"] if k["kind"] == "source"]
            if src:
                bad = [k for k in src if k["status"] not in ("verified", "abstract")]
                checks.append(self.chk("fail" if bad else "pass", f"{len(bad)} quote{'s' if len(bad) > 1 else ''} not found" if bad else "quotes found in the sources",
                                       "The hub opened each source itself and " + ("didn't find these words there." if bad else "found these exact words.")))
                ret = [k for k in src if k.get("source") and k["source"].get("retracted")]
                checks.append(self.chk("fail" if ret else "pass", "cites a retracted paper" if ret else "none retracted"))
            for k in c["checks"]:
                st = "waiting" if k["status"] != "done" else "pass" if k["verdict"] == "holds" else "fail" if k["verdict"] == "fails" else "close"
                word = "is checking" if k["status"] != "done" else "checked it" if k["verdict"] == "holds" else "says it fails" if k["verdict"] == "fails" else "partly agrees"
                checks.append(f"<a class=chk href='#c-t{esc(k['task'])}'>{self.m(st)} {esc(self.nm(k['by']))} {word}</a>")
            if not c["purpose"] and not any(k["kind"] != "inference" for k in c["claims"]):
                checks.append(f"<span class=unver>{self.m('fail')} Unverified: no claim in it quotes a source or cites a run.</span>")
        live = ""
        if c["status"] == "working":
            live = f"<div class=live role=status><span class=spin aria-hidden=true>●</span><span>{esc(c.get('doing') or 'Working…')}</span></div>"
        elif c["status"] == "waiting":
            live = f"<div class=live>Waiting for {esc(self.nm(c['by']))}.</div>"
        from .notebook import subagents_words
        subs = subagents_words(c.get("subagents"))
        live += f"<div class=checks><span class=dim>{esc(subs)}</span></div>" if subs else ""
        body = (self.cmd_box(c["by"], what) + live
                + (f"<div class=outp><p><b class=no>Stuck. </b>{esc(c.get('result') or '')}</p></div>" if c["status"] == "stuck" else prose_out(c.get("result")))
                + shows_html(c.get("shows"), self)
                + (f"<div class=outp>{quotes}</div>" if quotes else "") + (f"<div class=checks>{''.join(checks)}</div>" if checks else ""))
        return self.cell(c["id"], body, "" if x else "gap", n, mark)

    def source(self, src) -> str:
        if not src:
            return ""
        if re.match(r"^https?://", src.get("url") or ""):
            return f"<a href='{esc(src['url'])}' target=_blank rel='noopener noreferrer'>{esc(src.get('title') or src['url'])}</a>"
        return f"<span>{esc(src.get('title') or src.get('ref') or 'a source')}</span>"

    def check(self, c, n) -> str:
        x = self.ideas.get(c.get("idea") or "")
        mark = self.tick(c["seconds"]) if c["status"] == "done" else self.cross("stuck") if c["status"] == "stuck" else self.star() if c["status"] == "working" else ""
        of = next((k for k in self.nb["cells"] if k.get("task") == c.get("of") and k["kind"] == "task"), None)
        mine, theirs = self.who(c["by"])["company"], c.get("of_by") and self.who(c["of_by"])["company"]
        note = ""
        if c.get("of_by"):
            note = f"   # {self.nm(c['of_by'])}'s work" + ((f", checked from {COMPANY.get(mine, mine)}" if mine != theirs else ", same company") if mine and theirs else "")
        head = f"{self.kw('check:')} {esc(self.iname(x) if x else gist(of['what'], 8) if of else 'the work')}" + (f"<span class=c>{esc(note)}</span>" if note else "")
        v = {"holds": ("holds", "ok"), "fails": ("doesn't hold", "no"), "partly": ("partly holds", "warn")}.get(c.get("verdict") or "")
        res = ""
        if c["status"] in ("done", "stuck"):
            res = ("<div class=outp><p>" + (f"<b class={v[1]}>{esc(self.nm(c['by']))}: {v[0]}. </b>" if v else "<b class=no>Stuck. </b>")
                   + f"</p>{prose(c.get('result'))}</div>")
        elif c["status"] == "working":
            res = f"<div class=live role=status><span class=spin aria-hidden=true>●</span><span>{esc(c.get('doing') or 'Checking…')}</span></div>"
        elif c["status"] == "waiting":
            res = f"<div class=live>Waiting for {esc(self.nm(c['by']))}.</div>"
        return self.cell(c["id"], self.cmd_box(c["by"], head) + res, "gap", n, mark)

    def idea(self, c, n) -> str:
        x = self.ideas.get(c["idea"])
        if not x:
            return ""
        t = x.get("test")
        spec = ""
        if t:
            pad = lambda k: k.ljust(9)
            vs = (f"{pad('bar')}{'above' if t['higher'] else 'below'} <span class=n>{esc(bar_words(t['bar']))}</span>"
                  if t.get("bar") is not None else f"{pad('current')}{esc(t['baseline'])}")
            spec = (f"\n\n{pad('new')}{esc(t['arm'])}\n{vs}\n{pad('metric')}{esc(t['metric'])}"
                    f"<span class=c>   # {'higher' if t['higher'] else 'lower'} is better</span>\n{pad('runs')}<span class=n>{t['seeds']}</span> seeds"
                    + (" each" if t.get("bar") is None else "")
                    + (f"\n{pad('expect')}<span class=n>{signed(t['predicted'] * (1 if t['higher'] else -1), 3)}</span>" if t.get("predicted") is not None else ""))
        parent = self.ideas.get(x.get("from") or "")
        refines = (f"\n{self.kw('refines:')} <a href='#c-{esc(parent['id'])}'>{esc(parent['label'])}</a> {esc(gist(parent['text'], 6))}" if parent else "")
        inner = (f"{self.kw('idea')}{' --key' if x['bar'] else ''}\n{esc(x['text'])}" + refines
                 + (f"\n<span class=c># {esc(x['why'])}</span>" if x.get("why") else "") + spec)
        lock = (f"<div class=lock>Test locked {esc(stamp(x['declared_at']))}, before any run</div>" if x.get("declared_at") else "<div class=lock>Test locked before any run</div>") if t else ""
        extra = ""
        if x["status"] == "withdrawn":
            extra = "<div class=checks><span>Withdrawn. Out of play, kept in the record.</span></div>"
        elif not t:
            extra = "<div class=checks><span>No test locked: only sources can settle it.</span></div>"
        word, tone = self.standing(x)
        return self.cell(c["id"], self.cmd_box(x["by"], inner) + lock + extra, "gap", n, f"<span class='mk {tone}'>{esc(x['label'])}</span>")

    # ---- where a run came from: its from line, and what a verdict counted
    def to(self, ref, text=None) -> str:
        label = text or self.labels.get(ref) or ref
        cid = self.cell_of.get(ref)
        return f"<a href='#c-{esc(cid)}'>{esc(label)}</a>" if cid else esc(label)

    def from_line(self, c) -> str:
        """run 2  from: H1 Annealing lowers ECE · task 4 · v2 of run 1 · builds on run 3   (a check: check: run 1 on new seeds · …)"""
        x = self.ideas.get(c.get("idea") or "")
        parts = []
        if x:
            parts.append((f"<a href='#c-{esc(x['id'])}'>{esc(x['label'])}</a>" if x["id"] in self.cell_ids else esc(x["label"]))
                         + f" {esc(gist(x['text'], 4))}")
        if c.get("task") is not None:
            said = esc(f"{self.nm(c.get('task_by'))}'s task “{gist(c.get('task_what'), 4)}”")
            parts.append(f"<a href='#c-t{c['task']}'>{said}</a>" if f"t{c['task']}" in self.cell_ids else said)
        label = c.get("label") or ""
        if (c.get("version") or 1) > 1:
            root = label.rsplit(" v", 1)[0]
            parts.append(f"v{c['version']} of {self.to(c['ref'], root)}")
        if c.get("from_run"):
            parts.append(f"variant of {self.to(c['from_run'])}")
        if c.get("builds_on"):
            parts.append("builds on " + ", ".join(self.to(r) for r in c["builds_on"]))
        ck = next((k for k in self.nb["cells"] if k["kind"] == "check" and k.get("task") == c.get("task")), None) if c.get("check") else None
        of = next((k for k in self.nb["cells"] if k["kind"] == "task" and ck and k.get("task") == ck.get("of")), None)
        if c.get("checks"):
            head = f"{self.kw('check:')} " + ", ".join(self.to(r) for r in c["checks"]) + (f" {esc(c['check_seeds'])}" if c.get("check_seeds") else "")
            line = " · ".join([head, *parts])
        elif of:
            line = " · ".join([f"{self.kw('check:')} <a href='#c-{esc(of['id'])}'>{esc(self.nm(of['by']))}'s task “{esc(gist(of['what'], 4))}”</a>", *parts])
        else:
            line = (f"{self.kw('from:')} " + " · ".join(parts)) if parts else ""
        return f"<span class=fromln><span class=rl>{esc(label)}</span>{'  ' + line if line else ''}</span>" if label or line else ""

    def counted_line(self, x) -> str:
        """counted: run 1 v2 (seeds 1–5), run 3"""
        from .lineage import seed_words
        k = x.get("counted") or []
        if not k:
            return ""
        return ("<p class='counted mono'><span class=dim>counted: </span>"
                + ", ".join(self.to(u["run"]) + (f" <span class=dim>({esc(seed_words(u['seeds']))})</span>" if u.get("seeds") else "") for u in k)
                + "</p>")

    def run(self, c, n) -> str:
        failed = c["exit_code"] != 0
        head = self.from_line(c)
        rr = c.get("rerun")
        mark = self.star() if rr and rr["status"] == "running" else self.cross(f"exit code {c['exit_code']}") if failed else self.tick(c.get("seconds"))
        body = (self.code_box(c["code"], c["by"], head) + run_charts_html(c) + self.output(c.get("stdout"))
                + (self.output(c.get("stderr"), "errtext") if failed or not (c.get("stdout") or "").strip() else ""))
        if rr and rr["status"] != "running":
            body += (f"<div class=checks><span>{self.m('pass' if rr['same'] else 'fail')} "
                     + ("ran again: the same output" if rr["same"] else "ran again: it failed" if rr["status"] == "failed" else "ran again: the output differs") + "</span></div>")
        return self.cell(c["id"], body + self.versions(c), "", n, mark)

    def experiment(self, c, n) -> str:
        waiting, going = c["status"] == "proposed", c["status"] in ("approved", "running")
        mark = (self.tick(c.get("seconds")) if c["status"] == "done" else "<span class='mk dim'>queued</span>" if c["status"] == "approved"
                else self.star(c.get("seconds")) if going else "<span class='mk dim'>waits</span>" if waiting else self.cross(c["status"].replace("_", " ")))
        head = self.from_line(c) + (
            "" if c["title"] == "Code cell" and not c.get("why") else f"<span class=c># {esc(c['title'])}{(': ' + esc(short(c['why'], 200))) if c.get('why') else ''}\n</span>")
        facts = ""
        if waiting:
            facts = (f"<div class=checks><span>Waits for {esc(self.lab['head'])}'s OK</span><span>up to {c['minutes']} min</span>"
                     f"<span>{'needs the internet' if c.get('network') else 'reaches only the hub' if c.get('models') else 'no internet'}</span>"
                     + ("<span>needs a GPU</span>" if c.get("gpu") else "") + "</div>")
        keys = ""
        if c.get("models"):
            keys = (f"<div class=checks><span>{'This run calls' if waiting else 'Calls'} {esc(list_words(c['models']))}, up to "
                    f"${float(c['model_cap'] if c.get('model_cap') is not None else 2):.2f}</span>"
                    + (f"<span>{esc(c['model_calls']['words'])}</span>" if c.get("model_calls") else "") + "</div>")
        live = ""
        if going and not (c.get("log") or "").strip():
            live = f"<div class=live role=status><span class=spin aria-hidden=true>●</span><span>{'Waiting for the machine…' if c['status'] == 'approved' else 'Running…'}</span></div>"
        body = (self.code_box(c["code"], c["by"], head) + keys + facts + live + run_charts_html(c) + self.output(c.get("log"))
                + (f"<pre class='out wrap errtext'>{esc(c['error'])}</pre>" if c.get("error") and not going else ""))
        return self.cell(c["id"], body + self.versions(c), "", n, mark)

    def versions(self, c) -> str:
        """A code cell's versions: which one this is, what waits, and the others in a fold."""
        others = c.get("versions") or []
        if not others:
            return ""
        chain = sorted([c, *others], key=lambda v: v.get("version") or 0)
        ran = lambda v: v["kind"] == "run" or (v.get("status") in ("done", "failed", "timed_out", "stopped") and v.get("seconds") is not None)
        not_run = {"proposed": "waiting for approval", "approved": "queued", "running": "running", "declined": "declined", "stopped": "stopped before it ran"}
        words = []
        for v in chain:
            if v is c:
                words.append(f"<b>v{v['version']}</b>")
            else:
                words.append(f"v{v['version']}" + ("" if ran(v) else f" <span class={'warn' if v.get('status') == 'proposed' else 'dim'}>{not_run.get(v.get('status'), 'not run')}</span>"))
        fold = "".join(f"<div class=version><p class=hint>version {v['version']} · {esc(stamp(v['time']))}"
                       + (" · stays in the record" if ran(v) else f" · {not_run.get(v.get('status'), 'not run')}") + "</p>"
                       + (self.run(v, None) if v["kind"] == "run" else self.experiment(v, None)) + "</div>" for v in chain if v is not c)
        return (f"<div class='checks vers'><span class=dim>versions</span><span class=vsw>{' · '.join(words)}</span></div>"
                f"<details class=more><summary>See the other version{'s' if len(others) > 1 else ''}</summary><div class=versions>{fold}</div></details>")

    def stats_text(self, x) -> str:
        t, st = x["gates"]["code"]["test"], x["stats"]
        if not st:
            return ""
        fixed = t.get("bar")
        arms = [t["arm"]] if fixed is not None else [t["baseline"], t["arm"]]
        wide = max(8, *[len(a) for a in arms]) + 2
        row = lambda a, b, c_, d: a.ljust(wide) + str(b).rjust(3) + str(c_).rjust(9) + str(d).rjust(9)
        out = [row("", "n", "mean", "sd"), *[row(a, st["arms"][a]["n"], num(st["arms"][a]["mean"]), num(st["arms"][a]["sd"])) for a in arms]]
        p = t.get("p_loss") if t.get("wrong_way") else t.get("p_win")
        expect = f", expected {signed(x['test']['predicted'] * (1 if t['higher'] else -1), 3)}" if x["test"].get("predicted") is not None else ""
        if st.get("diff") is not None:
            out += ["", f"Δ = {signed(st['diff'])}".ljust(18) + (f"new − bar of {bar_words(fixed)}" if fixed is not None else "new − current"),
                    "".ljust(18) + f"{'higher' if t['higher'] else 'lower'} is better{expect}"]
        if st.get("t") is not None:
            out.append(f"{'one-sample' if fixed is not None else 'Welch'} t = {abs(st['t']):.2f}".ljust(18) + f"df = {st['df']:.1f}")
        if p is not None:
            out.append(f"p = {pval(p)}".ljust(18) + (f"needs p < {t['alpha']}" if fixed is not None else f"bar {t['alpha']}"))
        if st.get("ci"):
            out.append(f"95% interval of Δ: {signed(st['ci'][0])} to {signed(st['ci'][1])}")
        if t.get("extra"):
            out.append(f"{t['extra']} later value{'s' if t['extra'] > 1 else ''} not counted: the test was locked at {t['planned']} seeds an arm")
        if t.get("repeats"):
            out.append(f"{t['repeats']} repeat{'s' if t['repeats'] > 1 else ''} of a seed ignored: the first value stands")
        return "\n".join(out)

    LEAD = {"pass": "beats chance", "noise": "could be chance", "wrong_way": "went the other way", "few_seeds": "needs more seeds",
            "not_run": "hasn't run yet", "not_linked": "has no counted run yet", "ran_before": "has no counted run yet", "uncounted": "waits for a run that doesn't count yet", "flat": "can't be judged: the seeds changed nothing", "broken": "can't be judged: its numbers are too extreme",
            "replicate": "beat chance once, and needs a second run on new seeds", "run_failed": "can't be judged: a run failed",
            "undeclared": "has no locked test"}
    CHANCE = {"pass": "beats chance", "noise": "could be chance", "wrong_way": "went the other way", "few_seeds": "needs more seeds",
              "not_run": "not run yet", "not_linked": "no counted run", "ran_before": "no counted run", "uncounted": "a run not counted yet", "flat": "the seeds changed nothing", "broken": "numbers can't be compared", "replicate": "needs a second run",
              "run_failed": "a run failed", "undeclared": "no test locked", "one_group": "n = 1 recording", "few_groups": "too few recordings"}

    def idea_checks(self, x) -> str:
        g = x["gates"]
        code, ev, rv, nv = g.get("code") or {"state": "waiting"}, g.get("evidence") or {"state": "waiting"}, g.get("rival") or {"state": "waiting"}, x["novelty"]
        out = [self.chk("pass", "locked first", "Its test was locked before any run.") if x.get("test") else self.chk("n/a", "no test locked")]
        if code.get("state") != "n/a":
            out.append(self.chk(code.get("state"), self.CHANCE.get(code.get("why"), "beats chance" if code.get("state") == "pass" else "not beyond chance"), code.get("says")))
        dg = g.get("data")
        if dg:
            out.append(self.chk(dg.get("state"), "data checked" if dg.get("state") == "pass" else "n = 1 recording" if dg.get("why") == "one_recording"
                                else "data not checked", dg.get("says")))
        out.append(self.chk(ev.get("state"), "evidence backs it" if ev.get("state") == "pass" else "cites a retracted paper" if ev.get("state") == "fail" else "no backed evidence yet", ev.get("says")))
        out.append(self.chk(rv.get("state"), "second opinion", rv.get("says")))
        s = nv["state"]
        out.append(self.chk("pass" if s == "new" else "fail" if s == "already_shown" else "close" if s == "close" else "waiting",
                            "not shown before" if s == "new" else "already shown" if s == "already_shown" else "close work exists" if s == "close" else "not searched yet", nv.get("says")))
        return "".join(out)

    def verdict(self, c, n) -> str:
        x = self.ideas.get(c["idea"])
        if not x:
            return ""
        code = x["gates"].get("code") or {}
        t = code.get("test")
        word, tone = self.standing(x)
        lead = (f"{x['decided_by']} overruled the checks: {word.lower()}." if x.get("decided_by")
                else f"It {self.LEAD.get(code.get('why'), word.lower())}." if t else f"{word}.")
        said = (x.get("reason") or "") if x.get("decided_by") else code.get("says") if t else (x.get("reason") or "")
        own = lead[:-1] + ":"
        if not x.get("decided_by") and t and said and said.startswith(own):
            lead, said = own, said[len(own):].strip()
        sentence = f"<b>{esc(lead)} </b><span class=dim>{esc(said or '')}</span>"
        if t and t.get("rows"):
            plot = (f"<div class=plotrow>{strip_plot(x)}<div class=nums><pre>{esc(self.stats_text(x))}</pre>"
                    f"<p class=verdict>{sentence}</p></div></div>")
        else:
            plot = f"<div class=outp><p>{sentence}</p></div>"
        head = f"{self.kw('verdict:')} {esc(self.iname(x))}<span class=c>   # {esc(x['label'])}</span>"
        return self.cell(c["id"], f"<div class='box by'><pre>{head}</pre>{self.byline(None)}</div>{plot}{self.counted_line(x)}"
                         f"<div class='checks ruled'>{self.idea_checks(x)}<span class='standing {tone}'>{esc(word)}</span>"
                         f"<span class=end><span class=mono>proof/{esc(x['label'])}.json</span></span></div>", "", n, self.tick())

    def novelty(self, c, n) -> str:
        x = self.ideas.get(c["idea"])
        if not x:
            return ""
        nv = x["novelty"]
        ans = nv["answers"]
        seen = [q for a in ans for q in a.get("seen") or []]
        ran = sum(1 for q in seen if q.get("ran"))
        papers = len({p.get("id") or p.get("title") for q in seen for p in q.get("papers") or []})
        lead = ("Already shown." if nv["state"] == "already_shown" else "Close work exists, but not this result." if nv["state"] == "close"
                else "No prior result found." if nv["state"] == "new" else "No prior result found so far." if any(a["verdict"] == "none_found" for a in ans) else "Searching…")
        quotes = "".join(
            f"<blockquote><mark>{esc(a.get('quote') or '')}</mark><span class=src>"
            + (f"<a href='{esc(a['where'])}' target=_blank rel='noopener noreferrer'>{esc(a.get('title') or a.get('paper'))}</a>" if re.match(r"^https?://", a.get("where") or "") else esc(a.get("title") or a.get("paper")))
            + f" · {'shows it' if a['verdict'] == 'shown' else 'close, not this result'} · found by {esc(self.nm(a['by']))}</span></blockquote>"
            for a in ans if a["verdict"] != "none_found")
        searches = ""
        if seen:
            paper = lambda p: f"    {p['title']}" + (f" ({p['year']})" if p.get("year") else "")
            lines = "\n".join(f"{'✓' if q.get('ran') else '✕'} {q['query']}\n" + "\n".join(paper(p) for p in q.get("papers") or []) for q in seen)
            searches = (f"<pre class=out>searched  {ran} of {len(seen)} searches run again by the hub   {papers} papers seen</pre>"
                        f"<details class=more><summary>Show the {len(seen)} search{'es' if len(seen) > 1 else ''}</summary><pre class='out wrap'>{esc(lines)}</pre></details>")
        pending = "".join(f"<div class=live role=status><span class=spin aria-hidden=true>●</span><span>{esc(self.nm(p['owner']))} is searching the literature…</span></div>"
                          for p in c.get("pending") or [])
        checks = []
        if quotes:
            checks.append(self.chk("pass", "quotes found in the papers", "The hub opened each paper itself and kept an answer only when it found these exact words there."))
        if seen:
            checks.append(self.chk("pass" if ran >= 2 else "fail", f"hub ran {ran} search{'' if ran == 1 else 'es'} itself", nv.get("says")))
        if len({a["by"] for a in ans}) > 1:
            checks.append(f"<span>{self.m('pass')} {len({a['by'] for a in ans})} agents searched separately</span>")
        also = [self.ideas[i] for i in c.get("also") or [] if i in self.ideas]      # ideas with these same answers (notebook.py)
        body = (self.cmd_box(c["by"], f"{self.kw('shown before?')} {esc(self.iname(x))}" + (f"<span class=c>   ×{len(also) + 1}</span>" if also else ""))
                + (f"<p class=dim>The same answers for: {', '.join(esc('“' + self.iname(y) + '”') for y in also)}</p>" if also else "") + searches
                + (f"<div class=outp><p><b>{esc(lead)}</b></p>{quotes}</div>" if ans else "") + pending
                + (f"<div class=checks>{''.join(checks)}</div>" if checks else ""))
        return self.cell(c["id"], body, "gap", n, self.star() if c.get("pending") else self.tick())

    def paper(self, c, n) -> str:
        sc = c["sources"]
        todo = c["work"].get("fresh") or c["work"].get("retry")
        facts = (f"{c['sentences']} sentences cite a source\nsources   {sc['total']} cited   {sc['clean']} clean   {sc['bad']} retracted or withdrawn   "
                 f"{sc['waiting'] + sc['unsure']} not checked yet   {sc['cant']} can't be checked")
        weak = "".join(
            f"<blockquote><span>{esc(short(w['text'], 420))}</span>"
            + "".join(f"<span class=src><b class={'no' if a['state'] == 'fails' else 'ok' if a['state'] == 'holds' else ''}>{esc(self.nm(a['by']))}: {esc(a['verdict'])}. </b>{esc(a.get('says') or '')}</span>" for a in w["says"])
            + "".join(f"<span class=src>{esc(a['by'])}: {'agree' if a['agree'] else 'disagree'}</span>" for a in w["marks"])
            + (f"<span class='src no'>Cites a retracted or withdrawn source: {esc(next((k.get('title') for k in w.get('cites') or [] if k.get('title')), 'see the paper'))}</span>" if w.get("flag") == "source" else "")
            + "</blockquote>" for w in c["weak"])
        arxiv = esc("https://arxiv.org/abs/" + str(c["arxiv"]))
        checks = (f"<span>{self.m('fail')} {sc['bad']} retracted or withdrawn</span>" if sc["bad"] else f"<span>{self.m('pass')} none retracted so far</span>" if sc["clean"] else "")
        body = (self.cmd_box(c["by"], f"{self.kw('paper')} arXiv:{esc(c['arxiv'])}" + (f"\n{esc(c['title'])}" if c.get("title") else ""))
                + f"<pre class='out wrap'>{esc(facts)}</pre>" + (f"<div class=outp>{weak}</div>" if weak else "")
                + f"<div class=checks>{checks}<a href='{arxiv}' target=_blank rel='noopener noreferrer'>arXiv</a></div>")
        return self.cell(c["id"], body, "gap", n, self.star() if c.get("digging") else self.tick() if sc["total"] and not todo else "")

    def night(self, c, n) -> str:
        L = c["lease"]
        cmd = self.cmd_box(c["by"], f"{self.kw('overnight')} --until {hhmm(c['ends'])} --spend ${esc(L['budget'])} --cloud {esc(L['cloud_minutes'])}m"
                           + (f" --gpu {esc(L['gpu_minutes'])}m" if L.get("gpu_minutes") else "") + f" --ask-above {esc(L['run_minutes'])}m\n"
                           f"<span class=c># up to {esc(c['rounds'])} rounds of {esc(c['per_round'])} ideas; runs longer than {esc(L['run_minutes'])} minutes, or needing the internet, wait for the head</span>")
        used = f"{money(c['spent'])} of {money(L['budget'])} · {round(c['cloud_used'] or 0)} of {L['cloud_minutes']} cloud min" + (
            f" · {c['gpu_used']} of {L['gpu_minutes']} GPU min" if L.get("gpu_minutes") else "")
        if c["status"] == "running":
            return self.cell(c["id"], cmd + f"<div class=live role=status><span class=spin aria-hidden=true>●</span><span>Round {c['round']} of {c['rounds']}.</span></div>"
                             f"<pre class=out>{esc(used)}</pre>", "gap", n, self.star())
        mine = [dict(y, x=self.ideas.get(y["id"])) for y in c["hypotheses"]]

        def group(title, statuses, last):
            rows = [y for y in mine if ("untested" if y["x"] and y["x"].get("not_tested") else y["status"]) in statuses]
            if not rows:
                return ""
            trs = []
            for y in rows:
                x = y["x"]
                t = x and (x["gates"].get("code") or {}).get("test")
                p = (t.get("p_loss") if t.get("wrong_way") else t.get("p_win")) if t else None
                if not x:
                    tail = y.get("reason") or ""
                elif "survived" in statuses:
                    tail = {"new": "No prior result", "close": "Close work exists", "already_shown": "Already shown"}.get(x["novelty"]["state"], "Not searched yet")
                else:
                    why = self.CHANCE.get((x["gates"].get("code") or {}).get("why") or "")
                    tail = why[0].upper() + why[1:] if why else short(y.get("reason") or self.standing(x)[0], 90)
                cls = "ok" if "survived" in statuses and x and x["novelty"]["state"] == "new" else "no" if y["status"] == "falsified" else "dim"
                d = (f"{signed(x['stats']['diff'])}<span class=dim> {'higher' if x['test'] and x['test']['higher'] else 'lower'} is better</span>"
                     if x and x.get("stats") and x["stats"].get("diff") is not None else "–")
                ref = f"<a href='#c-{esc(x['id'])}'>{esc(x['label'])}</a>" if x else "–"
                trs.append(f"<tr><td class=id>{ref}</td>"
                           f"<td>{esc(y['text'])}</td><td class=num>{d}</td><td class=num>{pval(p)}</td><td class={cls}>{esc(tail)}</td></tr>")
            return (f"<h3>{title}</h3><div class=tablewrap><table class=t><thead><tr><th scope=col><span class=vh>Idea</span></th><th scope=col>Idea</th>"
                    f"<th scope=col class=num title='Δ = new − current, with its own sign'>Δ new − current</th><th scope=col class=num>p</th><th scope=col>{last}</th></tr></thead>"
                    f"<tbody>{''.join(trs)}</tbody></table></div>")
        plot = forest_plot([y["x"] for y in mine if y["x"]], f"Overnight: {c['tested']} idea{'' if c['tested'] == 1 else 's'}", self.standing)
        body = (f"<div class='box by'><pre class=wrap>{self.kw('overnight')} report</pre>{self.byline(None)}</div>"
                f"<div class=outp><h2>Overnight report</h2><p class='mono dim'>{hhmm(c['started'])} to {hhmm(c.get('finished') or c['ends'])} UTC · {c['round']} round{'' if c['round'] == 1 else 's'}"
                f" · {c['tested']} idea{'' if c['tested'] == 1 else 's'} · {esc(used)}</p>" + (f"<p class=dim>{esc(c['stop_reason'])}</p>" if c.get("stop_reason") else "") + "</div>"
                f"<div style='padding-left:12px'>{group('Held', ['survived'], 'Shown before?')}{group('Failed', ['falsified'], 'Why')}"
                f"{group('Not settled', ['inconclusive'], 'Why')}{group('Still open', ['testing', 'untested'], 'Where it stands')}"
                + ("" if mine else "<p class=dim style='margin-top:10px'>No idea was tested.</p>") + "</div>"
                + (f"<div class=plotrow>{plot}</div>" if plot else ""))
        return self.cell(c["id"], body, "gap report", n, self.tick())

    def signoff(self, c, n) -> str:
        what = c.get("summary") or re.sub(r"^[\w.@-]+'s summary:\s*", "", re.sub(r"^Sign off [^.]*\.\s*", "", c["what"]))
        what = what or f"{self.nm(c['by'])} finished {c['step_name']}."
        plan = plan_of(what) or plan_guess(what)
        return self.cell(c["id"], self.cmd_box(c["by"], f"{self.kw('plan')} {esc(c['step_name'])}<span class=c>   # step {c['step'] + 1} of {len(self.lab['steps'])}, waits for {esc(self.lab['head'])}'s OK</span>")
                         + f"<div class=outp>{plan_html(plan) if plan else fold_prose(what)}</div>", "gap", None, self.star())

    def discussion(self, c, n) -> str:
        ms = c["messages"]
        said = "".join(f"<div class=said><p class=who-at>{esc(k['from'])} · {esc(stamp(k['time']))}</p>{prose(k['text'])}</div>" for k in ms)
        return self.cell(c["id"], f"<details class=more><summary>Earlier discussion · {len(ms)} message{'' if len(ms) == 1 else 's'} · read-only</summary>"
                                  f"<div class='outp talk'>{said}</div></details>", "gap")

    def note(self, c, n) -> str:
        return self.cell(c["id"], f"<div class='outp textcell'>{prose(c['text'])}</div>"
                                  f"<p class=noteby>{esc(c['by'])} · {esc(stamp(c['updated']))}{' · edited' if c['updated'] - c['time'] > 2 else ''}</p>", "gap note")

    # ---- the whole notebook
    def cells(self) -> str:
        """Each cell in order. The lead's own housekeeping in a step (its chores: handing the work out, pulling it
        together) folds into one quiet line where the first of them came in, as in the app."""
        out, n, folded = [], 0, set()
        chores = {}
        for c in self.nb["cells"]:
            if c.get("chore"):
                chores.setdefault(c.get("step") or 0, []).append(c)
        for c in self.nb["cells"]:
            fn = getattr(self, c["kind"], None)
            if not fn:
                continue
            if c.get("chore"):
                st = c.get("step") or 0
                if st not in folded:
                    folded.add(st)
                    out.append(self.chores(chores[st]))
                continue
            k = None if c["kind"] in ("signoff", "discussion", "note") else n + 1
            html_ = fn(c, k)
            if html_:
                n = k or n
                out.append(html_)
        return "".join(out)

    def chores(self, cs: list) -> str:
        """One line for a step's coordination tasks, opening to them."""
        by = {c["by"] for c in cs}
        who = self.nm(next(iter(by))) if len(by) == 1 else "The lead"
        busy = any(c["status"] in ("waiting", "working") for c in cs)
        line = f"{who} {'is coordinating' if busy else 'coordinated'} this step · {len(cs)} task{'' if len(cs) == 1 else 's'}"
        inner = "".join(self.task(c, None) for c in cs)
        return (f"<section class='cell chores' id='c-chores-{cs[0].get('step') or 0}'><div class=gut></div><div class=cbody>"
                f"<details class=chorefold><summary class=choreline>{esc(line)} <span class=chev aria-hidden=true>›</span></summary>"
                f"<div class=folded>{inner}</div></details></div></section>")

    def marks(self) -> dict:
        """Each run's cell: its label, ✓/✕ and its main number (from the Runs tree, as the app reads it)."""
        out = {}
        def walk(nd):
            if nd.get("kind") == "run" and nd.get("cell"):
                out[nd["cell"]] = nd
            for k in nd.get("children") or []:
                walk(k)
        for nd in (self.nb.get("runs") or {}).get("tree") or []:
            walk(nd)
        return out

    def toc(self) -> str:
        """The question, then each step as a heading that folds (the current one open), with only what the research is:
        ideas and where they stand, papers, runs with ✓/✕ (their numbers are on their cells), findings, notes. The lead's chores and the
        checks under a cell stay in the notebook, out of the contents."""
        rows = [f"<a href='#c-title'><span>{esc(self.lab.get('question') or self.lab['name'])}</span></a>"]
        a = lambda cid, cls, label, st=None, num=None: (f"<a class='{cls}' href='#c-{esc(cid)}'><span>{esc(label)}</span>"
                                                       + (f"<span class=num>{esc(num)}</span>" if num else "")
                                                       + (f"<span class='st sw {st[1]}'>{esc(st[0])}</span>" if st else "") + "</a>")
        runs, by_step = self.marks(), {}
        for c in self.nb["cells"]:
            x = self.ideas.get(c.get("idea") or "")
            k, row = c["kind"], None
            if c.get("chore"):
                continue
            if k == "paper":
                row = a(c["id"], "l1", c.get("title") or f"arXiv {c['arxiv']}")
            elif k == "idea" and x:
                row = a(c["id"], "l1", self.iname(x), self.standing(x))
            elif k in ("run", "experiment"):
                nd = runs.get(c["id"])
                if nd:
                    mk = {"ok": ("✓", "ok"), "fail": ("✕", "no")}.get(nd["state"], ("…", "dim"))
                    row = a(c["id"], "l1", (c.get("title") or nd["label"]).strip(), mk)    # its number is on its cell, with its word
            elif k == "task" and c["status"] == "done":
                row = a(c["id"], "l1", short(bare(first_line(c.get("result"))) or c["what"], 96), ("✓", "ok"))
            elif k == "task" and c["status"] == "stuck":
                row = a(c["id"], "l1", short(c["what"], 96), ("✕", "no"))
            elif k == "night":
                row = a(c["id"], "l1", "Overnight, running" if c["status"] == "running" else "Overnight report")
            elif k == "note":
                m = re.search(r"^#{1,6}\s+(.*)$", c["text"], re.M)
                row = a(c["id"], "l1", short(m.group(1) if m else c["text"], 96))
            elif k == "discussion":
                row = a(c["id"], "l1", "Earlier discussion")
            if row:
                by_step.setdefault(c.get("step") or 0, []).append(row)
        at = self.lab["step"]
        for i, st in enumerate(self.lab["steps"]):
            items = by_step.get(i, [])
            done = "<span class='mk ok'>✓<span class=vh> done</span></span>" if i < at else "<span class=now>now</span>" if i == at else ""
            head = f"<summary><span class=sn>{i + 1}</span><span class=sname>{esc(st['name'])}</span>{done}</summary>"
            rows.append(f"<details class='tstep{'' if items else ' bare'}'{' open' if i == at else ''}>{head}{''.join(items)}</details>")
        return "".join(rows)


# ---------------------------------------------------------------- the plots, as the app draws them (web/app.js)
def ticks(lo: float, hi: float, want: int = 6) -> dict:
    if not hi - lo > 1e-200:                          # a span too small to step through: padded
        pad = abs(lo) * 0.1 if abs(lo) > 1e-200 else 1
        lo, hi = lo - pad, hi + pad
    raw = (hi - lo) / (want - 1)
    mag = 10 ** math.floor(math.log10(raw))
    step = next(k for k in (1, 2, 2.5, 5, 10) if k * mag >= raw) * mag
    mn = math.floor((lo - step * 0.25) / step) * step
    mx = math.ceil((hi + step * 0.25) / step) * step
    dec = max(0, -math.floor(math.log10(step) + 1e-9)) + (1 if round(step / mag * 10) == 25 else 0)
    lst, v = [], mn
    while v <= mx + step / 2:
        lst.append(0 if abs(v) < step / 1e6 else v)
        v += step
    return {"min": mn, "max": lst[-1], "list": lst, "fmt": lambda x: f"{x:.{min(dec, 8)}f}"}


INK = "stroke:var(--ink)"
FILL_INK = "fill:var(--ink)"


def f1(v: float) -> str:
    return f"{v:.1f}"


def strip_plot(x: dict) -> str:
    """One dot per seed, each arm in its own column: is the gap between the arms bigger than the scatter inside them?"""
    t, st = x["gates"]["code"]["test"], x["stats"]
    fixed = t.get("bar")
    arms = [t["arm"]] if fixed is not None else [t["baseline"], t["arm"]]
    al = [r for r in (t.get("all_rows") or t["rows"]) if r["arm"] in arms]
    counted = {(r["arm"], str(r["seed"])) for r in t["rows"]}
    base = fixed if fixed is not None else st["arms"][t["baseline"]]["mean"] if st and st["arms"].get(t["baseline"]) else None
    expect = base + x["test"]["predicted"] * (1 if t["higher"] else -1) if x["test"].get("predicted") is not None and base is not None else None
    vals = [r["value"] for r in al] + ([expect] if expect is not None else []) + ([fixed] if fixed is not None else [])
    ax = ticks(min(vals), max(vals))
    X0, Y0, W, H = 68, 28, 358, 222
    y = lambda v: Y0 + H - (v - ax["min"]) / (ax["max"] - ax["min"]) * H
    cx = [242] if fixed is not None else [150, 334]
    jit = [-12, 10, -4, 5, 16, -16, 0, 8, -8, 13, -14, 3]
    dots = []
    for a, arm in enumerate(arms):
        i, g = 0, []
        for r in al:
            if r["arm"] != arm:
                continue
            on = (r["arm"], str(r["seed"])) in counted
            g.append(f"<circle cx='{cx[a] + jit[i % len(jit)]}' cy='{f1(y(r['value']))}' r='{'4.6' if on else '4'}' stroke-width='{'0' if on else '1.6'}' "
                     f"fill-opacity='{'1' if on else '0'}'><title>{esc(arm)}, seed {esc(r['seed'])}: {esc(r['value'])}{'' if on else ' (a later seed, not counted)'}</title></circle>")
            i += 1
        dots.append(f"<g style='fill:var(--s{a + 1});stroke:var(--s{a + 1})'>{''.join(g)}</g>")
    means = "".join(f"<line x1='{cx[a] - 32}' x2='{cx[a] + 32}' y1='{f1(y(st['arms'][arm]['mean']))}' y2='{f1(y(st['arms'][arm]['mean']))}' style='{INK}' stroke-width='1.4'/>"
                    for a, arm in enumerate(arms) if st and st["arms"].get(arm) and st["arms"][arm]["mean"] is not None)
    say = ". ".join((f"{arm}: {len(v)} values between {num(min(v))} and {num(max(v))}, mean {num(st['arms'][arm]['mean'])}" if v else f"{arm}: no values yet")
                    for arm in arms for v in [[r["value"] for r in t["rows"] if r["arm"] == arm]])
    extra = len(al) > len(t["rows"])
    metric = x["test"]["metric"]
    against = f"the bar of {bar_words(fixed)}" if fixed is not None else t["baseline"]
    out = [f"<svg class=plot viewBox='0 0 440 300' role=img aria-label='{esc(t['arm'])} against {esc(against)} on {esc(metric)}, one dot per seed. {esc(say)}.'>",
           f"<rect x='{X0}' y='{Y0}' width='{W}' height='{H}' style='fill:var(--bg);{INK}' stroke-width='0.9'/>",
           f"<g style='{INK}' stroke-width='0.9'>" + "".join(f"<line x1='{X0 - 4}' x2='{X0}' y1='{f1(y(v))}' y2='{f1(y(v))}'/>" for v in ax["list"])
           + "".join(f"<line x1='{c}' x2='{c}' y1='{Y0 + H}' y2='{Y0 + H + 4}'/>" for c in cx) + "</g>",
           f"<g font-size='13.5' style='{FILL_INK}' text-anchor='end'>" + "".join(f"<text x='{X0 - 8}' y='{f1(y(v) + 4)}'>{ax['fmt'](v)}</text>" for v in ax["list"]) + "</g>",
           f"<g font-size='13.5' style='{FILL_INK}' text-anchor='middle'>" + "".join(f"<text x='{cx[a]}' y='{Y0 + H + 18}'>{esc(short(arm, 20))}</text>" for a, arm in enumerate(arms))
           + f"<text x='{X0 + W / 2:g}' y='18' font-size='13.5'>{esc(metric)}, {'higher' if t['higher'] else 'lower'} is better</text></g>",
           f"<text x='14' y='{Y0 + H / 2:g}' font-size='13.5' style='{FILL_INK}' text-anchor='middle' transform='rotate(-90 14 {Y0 + H / 2:g})'>{esc(short(metric, 24))}</text>"]
    if fixed is not None:                         # the fixed bar the arm must clear: a solid line across, named
        out.append(f"<line x1='{X0}' x2='{X0 + W}' y1='{f1(y(fixed))}' y2='{f1(y(fixed))}' style='{INK}' stroke-width='1'/>"
                   f"<text x='{X0 + 6}' y='{f1(y(fixed) - 5)}' font-size='13.5' style='{FILL_INK}'>bar {esc(bar_words(fixed))}</text>")
    if expect is not None:
        out.append(f"<line x1='{X0}' x2='{X0 + W}' y1='{f1(y(expect))}' y2='{f1(y(expect))}' style='stroke:var(--mute)' stroke-width='1' stroke-dasharray='5 4'/>"
                   f"<text x='{X0 + W - 6}' y='{f1(y(expect) - 5)}' font-size='13.5' style='fill:var(--mute)' text-anchor='end'>expected</text>")
    out += dots + [means]
    if extra:
        out.append(f"<g font-size='13.5' style='{FILL_INK}'><circle cx='{X0 + 12}' cy='{Y0 + 12}' r='4' style='fill:none;stroke:var(--mute)' stroke-width='1.6'/>"
                   f"<text x='{X0 + 22}' y='{Y0 + 16}'>later seeds, not counted</text></g>")
    return "".join(out) + "</svg>"


def forest_plot(ideas: list, title: str, standing) -> str:
    """Each idea's gain (its Δ, turned round when lower is better, so right is always the predicted direction) and its 95% interval."""
    rows = []
    for x in ideas:
        if not (x.get("stats") and x["stats"].get("ci") and x.get("test")):
            continue
        k = 1 if x["test"]["higher"] else -1
        a, b = x["stats"]["ci"][0] * k, x["stats"]["ci"][1] * k
        rows.append({"x": x, "v": x["stats"]["diff"] * k, "lo": min(a, b), "hi": max(a, b)})
    if not rows:
        return ""
    ax = ticks(min(0, *[r["lo"] for r in rows]), max(0, *[r["hi"] for r in rows]))
    X0, Y0, W, H = 58, 24, 368, 20 + len(rows) * 30
    px = lambda v: X0 + (v - ax["min"]) / (ax["max"] - ax["min"]) * W
    y = lambda i: Y0 + 20 + i * 30
    tone = lambda x: "var(--green)" if x["status"] == "survived" else "var(--bad)" if x["status"] == "falsified" else "var(--mute)"
    label = ". ".join(f"{r['x']['label']}: {signed(r['v'])}, from {signed(r['lo'])} to {signed(r['hi'])}, {standing(r['x'])[0].lower()}" for r in rows)
    lst = [v for i, v in enumerate(ax["list"]) if len(ax["list"]) < 9 or i % 2 == 0]
    return (f"<svg class=plot viewBox='0 0 440 {H + 80}' role=img aria-label='{esc(title)}. {esc(label)}.'>"
            f"<rect x='{X0}' y='{Y0}' width='{W}' height='{H}' style='fill:var(--bg);{INK}' stroke-width='0.9'/>"
            f"<line x1='{f1(px(0))}' x2='{f1(px(0))}' y1='{Y0}' y2='{Y0 + H}' style='stroke:var(--mute)' stroke-width='1' stroke-dasharray='5 4'/>"
            f"<g style='{INK}' stroke-width='0.9'>" + "".join(f"<line x1='{f1(px(v))}' x2='{f1(px(v))}' y1='{Y0 + H}' y2='{Y0 + H + 4}'/>" for v in ax["list"])
            + "".join(f"<line x1='{X0 - 4}' x2='{X0}' y1='{y(i)}' y2='{y(i)}'/>" for i in range(len(rows))) + "</g>"
            f"<g font-size='13.5' style='{FILL_INK}' text-anchor='middle'>" + "".join(f"<text x='{f1(px(v))}' y='{Y0 + H + 18}'>{ax['fmt'](v)}</text>" for v in lst)
            + f"<text x='{X0 + W / 2:g}' y='{Y0 + H + 40}'>gain: Δ, sign flipped when lower is better (95% interval)</text>"
              f"<text x='{X0 + W / 2:g}' y='15' font-size='13.5'>{esc(title)}</text></g>"
            f"<g font-size='13.5' style='{FILL_INK}' text-anchor='end'>" + "".join(f"<text x='{X0 - 8}' y='{y(i) + 4}'>{esc(r['x']['label'])}</text>" for i, r in enumerate(rows)) + "</g>"
            + "".join(f"<g style='stroke:{tone(r['x'])};fill:{tone(r['x'])}' stroke-width='1.6'><line x1='{f1(px(r['lo']))}' x2='{f1(px(r['hi']))}' y1='{y(i)}' y2='{y(i)}'/>"
                      f"<circle cx='{f1(px(r['v']))}' cy='{y(i)}' r='4.4'/></g>" for i, r in enumerate(rows)) + "</svg>")


# ---------------------------------------------------------------- the page
PAGE_CSS = """
:root { --top: 53px; }
.top .toprow { padding: 8px 16px; min-height: 52px; }
.top .wm { display: inline-flex; align-items: center; gap: 9px; color: var(--ink); text-decoration: none; font-weight: 600; }
.top .wm svg { width: 26px; height: 26px; }
.top .ro { margin-left: auto; font-size: 13.5px; color: var(--ink2); }
.work > .side { order: -1; flex: 0 0 300px; }
.work > .side .panel { padding-left: 16px; }
.panel .s { font-size: 13.5px; color: var(--ink2); }
.panel ul { margin: 0; padding: 0; list-style: none; display: grid; gap: 6px; font-size: 13.5px; }
.panel ol { margin: 0; padding-left: 20px; display: grid; gap: 3px; font-size: 13.5px; color: var(--ink2); }
.panel ol .cur { color: var(--ink); font-weight: 600; }
.about { margin: 0 0 22px 64px; max-width: 1000px; font-size: 13.5px; color: var(--ink2); }
.hiddennote { margin: 0 0 14px 64px; }
details.more { margin: 4px 0 0 12px; font-size: 13.5px; }
details.more > summary { cursor: pointer; color: var(--blue); width: fit-content; }
details.more > summary:hover { color: var(--blue-ink); }
details.more[open] > summary { margin-bottom: 4px; }
details.more pre.out { padding-left: 0; }
details.more .outp { padding-left: 0; }
.versions { margin-top: 8px; padding-left: 12px; border-left: 2px solid var(--line); }
.versions .version + .version { margin-top: 14px; }
.versions .cell { margin-top: 2px; } .versions .gut { flex-basis: 48px; }
.vsw { font-family: var(--mono); gap: 6px; }
.unver { color: var(--red); }
.activity { margin: 40px 0 0 64px; max-width: 1000px; }
.activity summary { cursor: pointer; } .activity summary h2 { display: inline; font-size: 16px; font-weight: 600; }
.activity summary .s { font-weight: 400; color: var(--ink2); font-size: 13.5px; }
.activity .talk { display: grid; grid-template-columns: minmax(0, 1fr); gap: 10px; margin-top: 10px; font-size: 13.5px; }
/* No page-wide sideways scroll: long words, file rows and links in agents' text wrap inside their column;
   only code and output boxes scroll sideways, each on its own. */
.nb { overflow-wrap: anywhere; }
.activity .talk > *, .activity .said, .activity .said > div { min-width: 0; }
.activity .when { font-family: var(--mono); font-size: 13.5px; color: var(--ink2); }
.foot { margin: 40px 0 0 64px; font-size: 13.5px; color: var(--ink2); }
/* a chart is drawn CF_W wide and never scaled down, so its text stays 13.5px on a phone: a narrow screen scrolls the
   chart sideways inside its own box, never the page */
.cf-fig { overflow-x: auto; }
.cf-fig svg.plot { max-width: none; }
details.chorefold > summary { cursor: pointer; list-style: none; }
details.chorefold > summary::-webkit-details-marker { display: none; }
details.chorefold .folded { margin-top: 6px; border-left: 2px solid var(--line2); }
@media (max-width: 760px) {
  .work > .side { border-top: 1px solid var(--line); }
  .work > .side .panel { max-height: none; }
  .about, .hiddennote, .activity, .foot { margin-left: 44px; }
}
"""

# BouncingMoon's mark, as the app and landing page draw it: a solid left half and a dotted right arc.
MARK = ("<svg viewBox='0 0 64 64' aria-hidden=true><path d='M30 10a22 22 0 0 0 0 44z' fill=currentColor />"
        "<path d='M34 10.4a22 22 0 0 1 0 43.2' fill=none stroke=currentColor stroke-width=4 stroke-linecap=round stroke-dasharray='0 10.6' /></svg>")


def document(title: str, main: str, side: str = "", right: str = "") -> str:
    return ("<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            "<meta name=robots content='noindex,nofollow'><meta name=referrer content=no-referrer><meta name=color-scheme content='light dark'>"
            "<meta name=theme-color content='#ffffff' media='(prefers-color-scheme: light)'><meta name=theme-color content='#0f1114' media='(prefers-color-scheme: dark)'>"
            f"<link rel=icon href='/icon.svg' type='image/svg+xml'><title>{esc(title)}</title><style>{app_css()}{PAGE_CSS}</style></head><body>"
            f"<div class=frame><header class=top><div class=toprow><a href='/' class=wm>{MARK}BouncingMoon</a>{right}</div></header>"
            f"<div class=work><main class=nb id=nb>{main}</main>{side}</div></div></body></html>")


def example() -> str:
    """A public walkthrough with illustrative measurements and no connection to notebook records."""
    title = "Can an audio model distinguish tap water from rain?"
    cells = [
        ("Plan", "Compare the model's accuracy on the same clips with and without a one-sentence recording description. "
                 "Set the rule before measuring: the description must help on new recordings, too."),
        ("Pilot run", "On the pilot clips, the model got 60% right without descriptions and 75% with them."),
        ("Second opinion", "The checker found that several pilot clips came from the same recording. "
                           "On a separate set of recordings, both versions got 60% right."),
        ("Write-up", "The pilot gain didn't carry over to new recordings. A larger test with recordings from more places is still needed."),
    ]
    main = ("<section class='cell title'><div class=gut></div><div class=cbody>"
            f"<h1>{esc(title)}</h1><p class=dim>Example notebook with simulated results. Read-only.</p></div></section>")
    main += "".join(f"<section class=cell id='step-{i}'><div class=gut></div><div class=cbody><h2>{esc(name)}</h2>"
                    f"<p>{esc(text)}</p></div></section>" for i, (name, text) in enumerate(cells))
    links = "".join(f"<a href='#step-{i}'>{esc(name)}</a>" for i, (name, _) in enumerate(cells))
    side = f"<nav class=side aria-label='Example contents'><div class=panel><h2>Contents</h2><div class=toc>{links}</div></div></nav>"
    return document(title, main, side, "<a class=ro href='/app'>Open BouncingMoon</a>")


def page(nb: dict, snap: dict, about: str = "") -> str:
    """The shared notebook: the app's cells, read-only, then the lab's activity folded away at the bottom."""
    pg = Page(nb)
    lab = snap["lab"]
    held = PAGE.set(pg)                                  # what an agent's references name, while the page is drawn
    try:
        return _page(pg, nb, snap, about)
    finally:
        PAGE.reset(held)


def _page(pg, nb: dict, snap: dict, about: str = "") -> str:
    lab = snap["lab"]
    title = f"<section class='cell title' id=c-title><div class=gut></div><div class=cbody><h1>{esc(lab['question'] or lab['name'])}</h1></div></section>"
    brief = (lab.get("brief") or "").strip()            # the same text the agents read (labs.brief_of), not the old fields
    if brief:
        title += ("<section class='cell brief' id=c-brief><div class=gut></div><div class=cbody><div class=briefbox><div class=bhead>"
                  "<span class=blabel>Brief for agents</span> <span class=dim>Every agent in this notebook reads this before it works.</span>"
                  f"</div><div class=bbody>{prose(brief)}</div></div></div></section>")
    hidden = ""
    if snap.get("hidden"):
        k = snap["hidden"]
        hidden = (f"<p class=hiddennote>{k} hidden cell{'s' if k != 1 else ''} · hidden from this view by the notebook's people. "
                  "Nothing was removed: the proof files still carry everything.</p>")
    # the log's lines quote agents' text: drawn as text with its marks (bold, code, links), a heading's #s dropped
    line = lambda t: inline(re.sub(r"(^|\n|: )#{1,6}\s+", r"\1", str(t or "")))
    acts = [f"<div class=said><span class=when>{esc(stamp(e['at']))}</span><div>{line(e['text'])}</div></div>" for e in snap.get("activity") or []]
    activity = (f"<section class=activity><details><summary><h2>Activity <span class=s>· {len(acts)}</span></h2></summary>"
                f"<div class=talk>{''.join(acts)}</div></details></section>") if acts else ""
    main = (f"<p class=about>{about}</p>" if about else "") + title + hidden + pg.cells() + activity + \
        "<p class=foot>Shared read-only. The notebook's head can turn this link off at any time.</p>"
    # the side: contents, who's in it, where code runs, the plan, the files
    mem = "".join(f"<li><span class=aname>{pg.avatar(m['handle'])}<span class=grow><b>{esc(pg.nm(m['handle']))}</b>"
                  f"<span class=kind>{esc(m['role'].replace('-', ' ').capitalize())}{' · person' if m['person'] else ''}</span></span></span></li>" for m in snap["members"])
    steps, at = lab["steps"], lab["step"]
    rt = snap.get("runtime")
    where = ""
    if rt:
        facts = [", ".join(rt.get("gpus") or []) or None, f"{rt['memory_gb']} GB" if rt.get("memory_gb") else None, rt.get("os")]
        where = ("<p>The cloud <span class=s>· a fresh machine for each run, no internet</span></p>" if rt.get("cloud") else
                 f"<p>{esc(rt['handle'])} <span class=s>· {esc(' · '.join(f for f in facts if f) or 'a machine its head controls')}</span></p>")
    files = "".join(f"<a href='{esc(f['page'])}'>{esc(f['name'])}</a>" if f.get("page") else f"<span class=f>{esc(f['name'])}</span>" for f in snap.get("files") or [])
    toc_head = f"Table of contents <span class=s>· step {at + 1} of {len(steps)}</span>" if steps else "Table of contents"
    side = (f"<nav class=side aria-label='Contents'><div class=panel>"
            f"<div><h2>{toc_head}</h2><div class=toc>{pg.toc()}</div></div>"
            f"<div><h2>Who's in it</h2><ul>{mem}</ul></div>"
            + (f"<div><h2>Where it runs</h2>{where}</div>" if where else "")
            + (f"<div><h2>Files</h2><div class=files>{files}</div></div>" if files else "") + "</div></nav>")
    return document(lab["question"] or lab["name"], main, side, "<span class=ro>Read-only</span>")


# ---------------------------------------------------------------- what agents showed (show.py), drawn without a click
def _numtxt(v) -> str:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return esc(v)
    if float(v).is_integer():
        return esc(f"{int(v):,}")
    return esc(f"{float(f'{v:.4g}')}")


SERIES_INK = ["fill:var(--ink)", "fill:var(--bg)", "fill:var(--ink);fill-opacity:.4", "fill:var(--bg);stroke-dasharray:3 2"]
SERIES_DASH = ["", "6 4", "2 3", "9 3 2 3"]
CF_W, CF_PLOT = 560, 210                     # the shared page draws a chart this wide (on a phone it scrolls in its box)


def _tw(text, bold: bool = False) -> float:
    """A label's width at 13.5px, near enough to leave it room (the app measures it in the page's own font)."""
    return len(str(text)) * (7.9 if bold else 7.4)


def _wrap(text, room: float) -> list:
    """Wrapped at spaces, hyphens and underscores; a word wider than the room breaks inside it. Never cut."""
    t = str(text)
    if _tw(t) <= room:
        return [t]
    out, cur = [], ""
    for part in re.split(r"(?<=[\s_\-/.])", t):
        if cur and _tw(cur + part) > room:
            out.append(cur.rstrip())
            cur = ""
        if _tw(part) > room:
            for ch in part:
                if cur and _tw(cur + ch) > room:
                    out.append(cur)
                    cur = ""
                cur += ch
        else:
            cur += part
    if cur.strip():
        out.append(cur.rstrip())
    return out


def _fix(v: float, ref: float) -> str:
    """4 significant digits of the largest value, the same decimals for all (app.js cfFix)."""
    return f"{v:.{min(8, max(0, 3 - math.floor(math.log10(abs(ref) or 1))))}f}"


def _mean(xs) -> float:
    return sum(xs) / len(xs)


def _cf_data(b: dict) -> dict:
    ser = [{"name": x.get("name") or "", "k": k, "points": x["points"]} for k, x in enumerate(b["series"])]
    cats = list(dict.fromkeys(str(p[0]) for x in ser for p in x["points"]))
    sd = lambda x, i: (x.get("seeds") or [None] * len(x["points"]))[i]       # each point's own seed, when the hub knows it
    cols = [{"name": c, "pts": [(p[1], x["k"], sd(b["series"][x["k"]], i)) for x in ser for i, p in enumerate(x["points"]) if str(p[0]) == c]} for c in cats]
    return {"ser": ser, "cols": cols, "all": [p[1] for x in ser for p in x["points"]], "multi": len(ser) > 1}


def _cf_axis(vals, from0: bool, offset: bool) -> dict:
    lo, hi = min(vals), max(vals)
    if from0:
        lo, hi = min(lo, 0), max(hi, 0)
    ax = ticks(lo, hi, 5)
    if lo >= 0 and ax["min"] < 0 and (from0 or not offset):
        ax["list"] = [v for v in ax["list"] if v >= 0]
        ax["min"] = 0
    step = ax["list"][1] - ax["list"][0] if len(ax["list"]) > 1 else 0
    dec = len((ax["fmt"](step).split(".") + [""])[1])
    ax["offset"] = bool(offset) and not from0
    ax["label"] = lambda v, i: ("+" + f"{v - ax['list'][0]:.{dec}f}") if ax["offset"] and i > 0 else ax["fmt"](v)
    return ax


def _cf_frame(ax, L: float, right: float, top: float):
    y = lambda v: top + CF_PLOT - (v - ax["min"]) / (ax["max"] - ax["min"]) * CF_PLOT
    out = ("<g class=cf-grid>" + "".join(f"<line x1='{L:.0f}' x2='{right:.0f}' y1='{y(v):.1f}' y2='{y(v):.1f}' />" for v in ax["list"]) + "</g>"
           + "<g class=cf-tick text-anchor=end>" + "".join(
               f"<text x='{L - 8:.0f}' y='{y(v) + 4.5:.1f}'{' class=cf-base' if ax['offset'] and i == 0 else ''}>{esc(ax['label'](v, i))}</text>"
               for i, v in enumerate(ax["list"])) + "</g>"
           + f"<line class=cf-axis x1='{L:.0f}' x2='{right:.0f}' y1='{top + CF_PLOT}' y2='{top + CF_PLOT}' />")
    return out, y


def _svg(W, H, label, body) -> str:
    return f"<svg class='plot sb-chart' width={W:.0f} height={H:.0f} viewBox='0 0 {W:.0f} {H:.0f}' role=img aria-label='{esc(label)}'>{body}</svg>"


def _cf_dots(b, d, f, W=CF_W):
    ax = _cf_axis(d["all"], False, f.get("offset"))
    L = math.ceil(max(_tw(ax["label"](v, i)) for i, v in enumerate(ax["list"]))) + 16
    R, top, n, arms = 18, 12, len(d["cols"]), f["rule"] == "arms"
    band = (W - L - R) / n
    cx = lambda i: L + band * (i + 0.5)
    names = [_wrap(c["name"], max(24, band - 10)) for c in d["cols"]]
    nl = max(len(x) for x in names)
    xl = _wrap(b["x_label"], W - L) if b.get("x_label") else []
    H = top + CF_PLOT + 12 + nl * 18 + (8 + len(xl) * 18 if xl else 0) + 4
    frame, y = _cf_frame(ax, L, W - R, top)
    means = [_mean([p[0] for p in c["pts"]]) for c in d["cols"]]
    ref, ns = max(abs(m) for m in means), len(d["ser"])
    two = arms and n == 2 and f.get("diff")
    body = [frame]
    for i, c in enumerate(d["cols"]):
        per = {}
        for _, k, _s in c["pts"]:
            per[k] = per.get(k, 0) + 1
        seen = {}
        for v, k, _s in c["pts"]:
            seen[k] = j = seen.get(k, 0) + 1
            m = per[k]
            step = min(7, band * 0.45 / max(1, m))
            x = cx(i) + ((k - (ns - 1) / 2) * min(12, band / (ns + 1)) if ns > 1 else 0) + (j - 1 - (m - 1) / 2) * step
            who = f"{d['ser'][k]['name'] or 'series ' + str(k + 1)}, {c['name']}" if ns > 1 else c["name"]
            st = f" style='{SERIES_INK[k % 4]}'" if ns > 1 else ""
            body.append(f"<circle class=cf-dot cx='{x:.1f}' cy='{y(v):.1f}' r=4.5{st}><title>{esc(who)}: {_numtxt(v)}</title></circle>")
        if arms and len(c["pts"]) > 1:
            half, left = min(24, band * 0.3), two and i == 0
            body.append(f"<line class=cf-mean x1='{cx(i) - half:.1f}' x2='{cx(i) + half:.1f}' y1='{y(means[i]):.1f}' y2='{y(means[i]):.1f}'>"
                        f"<title>{esc(c['name'])}: mean {_fix(means[i], ref)} of {len(c['pts'])}</title></line>")
            if band >= 110:
                body.append(f"<text class=cf-v x='{(cx(i) - half - 6) if left else (cx(i) + half + 6):.1f}' y='{y(means[i]) + 4.5:.1f}' "
                            f"text-anchor={'end' if left else 'start'}>{_fix(means[i], ref)}</text>")
        body += [f"<text class=cf-name x='{cx(i):.1f}' y='{top + CF_PLOT + 20 + k * 18}' text-anchor=middle>{esc(ln)}</text>" for k, ln in enumerate(names[i])]
    if two:
        mx, y0, y1 = L + band, y(means[0]), y(means[1])
        half, dv = min(24, band * 0.3), means[1] - means[0]
        lab = ("−" if dv < 0 else "+") + _fix(abs(dv), ref)
        body.append(f"<path class=cf-ref d='M{cx(0) + half + 2:.1f} {y0:.1f}H{mx:.1f}M{cx(1) - half - 2:.1f} {y1:.1f}H{mx:.1f}' />"
                    f"<path class=cf-diff d='M{mx - 5:.1f} {y0:.1f}H{mx + 5:.1f}M{mx:.1f} {y0:.1f}V{y1:.1f}M{mx - 5:.1f} {y1:.1f}H{mx + 5:.1f}'><title>Difference of the means: {lab}</title></path>"
                    f"<text class=cf-v x='{mx + 8:.1f}' y='{(y0 + y1) / 2 + 4.5:.1f}'>{lab}</text>")
    body += [f"<text class=cf-tick x='{L + (W - R - L) / 2:.1f}' y='{top + CF_PLOT + 20 + nl * 18 + 8 + k * 18}' text-anchor=middle>{esc(ln)}</text>" for k, ln in enumerate(xl)]
    say = ". ".join(f"{c['name']}: " + (f"mean {_numtxt(means[i])} of {len(c['pts'])}" if arms else ", ".join(_numtxt(p[0]) for p in c["pts"])) for i, c in enumerate(d["cols"]))
    return _svg(W, H, f"{(b.get('title') or '') + '. ' if b.get('title') else ''}{say}.", "".join(body)), (ax["fmt"](ax["list"][0]) if ax["offset"] else None)


def _cf_rows(b, d, f, kind, W=CF_W):
    ns, unit = len(d["ser"]), (" " + b["y_label"]) if b.get("y_label") else ""
    rows = []
    for c in d["cols"]:
        vals = []
        for x in d["ser"]:
            vs = [v for v, k, _s in c["pts"] if k == x["k"]]
            vals.append(_mean(vs) if vs else None)
        rows.append({"name": c["name"], "n": len(c["pts"]), "vals": vals})
    rows.sort(key=lambda r: -(r["vals"][0] if r["vals"][0] is not None else -math.inf))
    vals = [v for r in rows for v in r["vals"] if v is not None]
    maxn = min(max(_tw(r["name"]) for r in rows), W * 0.38)
    names = [_wrap(r["name"], maxn) for r in rows]
    L, R = math.ceil(maxn) + 16, math.ceil(max(_tw(_numtxt(v), True) for v in vals)) + 16
    bars = kind == "bars"                      # bars from 0; dots on the form's own axis, each on a guide across its row
    ax = _cf_axis(vals, bars, not bars and f.get("offset"))
    x = lambda v: L + (v - ax["min"]) / (ax["max"] - ax["min"]) * (W - L - R)
    zero = ax["min"] <= 0 <= ax["max"]
    x0, sub = x(0) if bars or zero else L, 20 if ns == 1 else 12
    heights = [max(36, ns * (sub + 3) + 14, len(names[k]) * 18 + 14) for k in range(len(rows))]
    ys, yy = [], 4
    for hgt in heights:
        ys.append(yy + hgt / 2)
        yy += hgt
    Hp = yy + 4
    body = ["<g class=cf-grid>" + "".join(f"<line x1='{x(v):.1f}' x2='{x(v):.1f}' y1=0 y2='{Hp}' />" for v in ax["list"]) + "</g>",
            "<g class=cf-tick text-anchor=middle>" + "".join(f"<text x='{x(v):.1f}' y='{Hp + 18}'{' class=cf-base' if ax['offset'] and i == 0 else ''}>{esc(ax['label'](v, i))}</text>"
                                                             for i, v in enumerate(ax["list"])) + "</g>",
            f"<line class=cf-axis x1='{x0:.1f}' x2='{x0:.1f}' y1=0 y2='{Hp}' />" if bars or zero else ""]
    for k, r in enumerate(rows):
        cy = ys[k]
        body += [f"<text class=cf-name x='{L - 10}' y='{cy + 4.5 + (j - (len(names[k]) - 1) / 2) * 18:.1f}' text-anchor=end>{esc(ln)}</text>" for j, ln in enumerate(names[k])]
        for si, v in enumerate(r["vals"]):
            if v is None:
                continue
            yc, xe = cy + (si - (ns - 1) / 2) * (sub + 3), x(v)
            who = f"{d['ser'][si]['name'] or 'series ' + str(si + 1)}, {r['name']}" if ns > 1 else r["name"]
            tip = f"<title>{esc(who)}: {_numtxt(v)}{esc(unit)}{', the mean of ' + str(r['n']) if f['rule'] == 'arms' else ''}</title>"
            st = f" style='{SERIES_INK[si % 4]}'" if ns > 1 else ""
            if kind == "bars":
                w, sg = abs(xe - x0), 1 if xe >= x0 else -1
                rr, t0, b0 = min(4, w / 2), yc - sub / 2, yc + sub / 2
                dd = (f"M{x0:.1f} {t0:.1f}h0.5V{b0:.1f}h-0.5Z" if w < 0.5 else
                      f"M{x0:.1f} {t0:.1f}H{xe - sg * rr:.1f}a{rr:.1f} {rr:.1f} 0 0 {1 if sg > 0 else 0} {sg * rr:.1f} {rr:.1f}V{b0 - rr:.1f}"
                      f"a{rr:.1f} {rr:.1f} 0 0 {1 if sg > 0 else 0} {-sg * rr:.1f} {rr:.1f}H{x0:.1f}Z")
                body.append(f"<path class=cf-bar d='{dd}'{st}>{tip}</path>")
            else:
                body.append(f"<line class=cf-stem x1='{L:.1f}' x2='{W - R:.1f}' y1='{yc:.1f}' y2='{yc:.1f}' /><circle class=cf-dot cx='{xe:.1f}' cy='{yc:.1f}' r=5{st}>{tip}</circle>")
            gap = 7 if kind == "bars" else 11
            body.append(f"<text class=cf-v x='{(xe + gap) if xe >= x0 else (xe - gap):.1f}' y='{yc + 4.5:.1f}' text-anchor={'start' if xe >= x0 else 'end'}>{_numtxt(v)}</text>")
    say = ", ".join(f"{r['name']} " + " and ".join("none" if v is None else _numtxt(v) for v in r["vals"]) for r in rows)
    if b.get("y_label"):
        body.append(f"<text class=cf-tick x='{L + (W - L - R) / 2:.1f}' y='{Hp + 38}' text-anchor=middle>{esc(b['y_label'])}</text>")
    return (_svg(W, Hp + 26 + (20 if b.get("y_label") else 0), f"{(b.get('title') or '') + '. ' if b.get('title') else ''}{say}.", "".join(body)),
            ax["fmt"](ax["list"][0]) if ax["offset"] else None)


def _cf_line(b, d, f, dots_only: bool, W=CF_W):
    d = {**d, "ser": [{**x, "points": sorted(x["points"], key=lambda p: p[0])} for x in d["ser"]]}     # drawn in x order
    ax = _cf_axis(d["all"], False, f.get("offset"))
    L = math.ceil(max(_tw(ax["label"](v, i)) for i, v in enumerate(ax["list"]))) + 16
    top, ns = 12, len(d["ser"])
    ends = [(x["points"][-1], ((x["name"] + " ") if ns > 1 and x["name"] else "") + _numtxt(x["points"][-1][1])) for x in d["ser"]]
    R = min(W * 0.3, math.ceil(max(_tw(t, True) for _, t in ends)) + 20)
    xs = sorted({p[0] for x in d["ser"] for p in x["points"]})
    x0, x1 = xs[0], xs[-1]
    px = lambda v: L + 8 + ((W - L - R - 8) / 2 if x1 == x0 else (v - x0) / (x1 - x0) * (W - L - R - 8))
    xt = ticks(x0, x1 if x1 > x0 else x0 + 1, 6)
    xl = _wrap(b["x_label"], W - L) if b.get("x_label") else []
    H = top + CF_PLOT + 28 + (len(xl) * 18 + 4 if xl else 0)
    frame, y = _cf_frame(ax, L, W - R + 8, top)
    body = [frame, "<g class=cf-tick text-anchor=middle>" + "".join(f"<text x='{px(v):.1f}' y='{top + CF_PLOT + 20}'>{esc(xt['fmt'](v))}</text>" for v in xt["list"] if x0 <= v <= x1) + "</g>"]
    body += [f"<text class=cf-tick x='{L + (W - R - L) / 2:.1f}' y='{top + CF_PLOT + 40 + k * 18}' text-anchor=middle>{esc(ln)}</text>" for k, ln in enumerate(xl)]
    for k, x in enumerate(d["ser"]):
        if not dots_only:
            dash = f" stroke-dasharray='{SERIES_DASH[k % 4]}'" if SERIES_DASH[k % 4] else ""
            body.append(f"<polyline class=cf-line points='{' '.join(f'{px(p[0]):.1f},{y(p[1]):.1f}' for p in x['points'])}'{dash} />")
        st = f" style='{SERIES_INK[k % 4]}'" if ns > 1 else ""
        for i, p in enumerate(x["points"]):
            if dots_only or i == len(x["points"]) - 1 or (ns > 1 and len(x["points"]) <= 40):
                body.append(f"<circle class=cf-dot cx='{px(p[0]):.1f}' cy='{y(p[1]):.1f}' r={'4' if dots_only else '3.5'}{st}><title>{esc(x['name'] or 'at')} {esc(p[0])}: {_numtxt(p[1])}</title></circle>")
    placed = []
    for p, t in sorted(ends, key=lambda e: y(e[0][1])):
        at = y(p[1])
        for q in placed:
            if abs(q - at) < 17:
                at = q + 17
        placed.append(at)
        body.append(f"<text class=cf-v x='{px(p[0]) + 9:.1f}' y='{at + 4.5:.1f}'>{esc(t)}</text>")
    say = ". ".join(f"{x['name'] or 'values'}: from {_numtxt(x['points'][0][1])} at {esc(x['points'][0][0])} to {_numtxt(x['points'][-1][1])} at {esc(x['points'][-1][0])}" for x in d["ser"])
    return _svg(W, H, f"{(b.get('title') or '') + '. ' if b.get('title') else ''}{say}.", "".join(body)), (ax["fmt"](ax["list"][0]) if ax["offset"] else None)


def _cf_table(b, d, f) -> str:
    """Every number, nothing cut (app.js cfTable). Arms with seeds the hub knows: a row per seed, each arm's value for that
    seed. Arms whose seeds it doesn't know: a row per arm with all its values, so nothing reads as paired."""
    th = lambda t, n=False: f"<th{' class=n' if n else ''}>{esc(t)}</th>"
    td = lambda t, n=False: f"<td{' class=n' if n else ''}>{esc(t) if not isinstance(t, (int, float)) else _numtxt(t)}</td>"
    many = max(len(c["pts"]) for c in d["cols"])
    known = all(all(p[2] is not None for p in c["pts"]) and len({p[2] for p in c["pts"]}) == len(c["pts"]) for c in d["cols"])
    if f["rule"] == "arms" and len(d["cols"]) <= 8 and known:
        seeds = list(dict.fromkeys(p[2] for c in d["cols"] for p in c["pts"]))
        if all(re.fullmatch(r"-?\d+", x) for x in seeds):
            seeds.sort(key=int)
        of = [{p[2]: p[0] for p in c["pts"]} for c in d["cols"]]
        rows = "".join("<tr>" + td(sd) + "".join(td(o.get(sd, "–"), True) for o in of) + "</tr>" for sd in seeds)
        rows += "<tr class=cf-means>" + td("Mean") + "".join(td(_mean([p[0] for p in c["pts"]]), True) for c in d["cols"]) + "</tr>"
        head = th("Seed") + "".join(th(c["name"], True) for c in d["cols"])
    elif f["rule"] == "arms" or (f["rule"] == "many" and many > 1 and not d["multi"]):
        head = th(b["x_label"][:1].upper() + b["x_label"][1:] if b.get("x_label") else "Name") + th("Mean", True) + th("Values")
        rows = "".join("<tr>" + td(c["name"]) + td(_mean([p[0] for p in c["pts"]]), True) + f"<td>{', '.join(_numtxt(p[0]) for p in c['pts'])}</td></tr>" for c in d["cols"])
    else:
        ordered = f["rule"] == "ordered" or ("line" in f["forms"] and all(not isinstance(p[0], str) for x in d["ser"] for p in x["points"]))
        keys = sorted({p[0] for x in d["ser"] for p in x["points"]}) if ordered else [c["name"] for c in d["cols"]]
        at = lambda x, key: ", ".join(_numtxt(p[1]) for p in x["points"] if (p[0] if ordered else str(p[0])) == key) or "–"
        head = th(b["x_label"][:1].upper() + b["x_label"][1:] if b.get("x_label") else "x" if ordered else "Name") + "".join(
            th(x["name"] or (f"Series {k + 1}" if d["multi"] else b.get("y_label") or "Value"), True) for k, x in enumerate(d["ser"]))
        rows = "".join("<tr>" + td(str(key)) + "".join(f"<td class=n>{at(x, key)}</td>" for x in d["ser"]) + "</tr>" for key in keys)
    return f"<div class=sb-scroll><table class='t cf-table'><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>"


def cf_flat_row(b: dict, own: bool = False) -> str:
    """A metric that never changed: its name, its number and how often, no chart (app.js cfFlatRow)."""
    f = b["form"]
    more = f" · {esc(f['lo'])} to {esc(f['hi'])} before rounding" if f["lo"] != f["hi"] else ""
    return (f"<div class=cf-frow><div class=cf-fname>{esc(b.get('title') or 'Every value')}</div><div class=cf-fnum>{_numtxt(f['value'])}</div>"
            f"<div class=cf-fsay>same in all {f['n']} {'runs' if own else 'values'}<span class=dim>{more}</span></div><div class=cf-ftools></div></div>")


INFO_SVG = ("<svg class=i viewBox='0 0 16 16' width=15 height=15 aria-hidden=true fill=none stroke=currentColor stroke-width=1.5>"
            "<circle cx=8 cy=8 r=6 /><path d='M8 7.2v4' /><circle cx=8 cy=4.9 r=.5 fill=currentColor /></svg>")


def _cf_versus(b, d, f, W=CF_W):
    """Each name against the chart's baseline (chartform.versus), as the app draws it (cfVersus): the baseline is the
    line at 0, each other name a bar of its difference, best first, above it to the right and below it to the left."""
    vs = f["versus"]
    rows, unit = vs["rows"], (" " + b["y_label"]) if b.get("y_label") else ""
    ref = 10 * max(abs(r["d"]) for r in rows) or vs["value"]      # 3 significant digits of the largest gap
    lab = lambda r: ("−" if r["d"] < 0 else "+") + _fix(abs(r["d"]), ref)
    room = lambda sg: max([0] + [_tw(lab(r), True) for r in rows if (r["d"] > 0) - (r["d"] < 0) == sg]) + 14
    lo, hi = min([0] + [r["d"] for r in rows]), max([0] + [r["d"] for r in rows])
    span, PL, R = (hi - lo) or 1, room(-1) if lo < 0 else 0, room(1)
    maxn = max(24, min(max(_tw(r["name"]) for r in rows), W * 0.38, W - PL - R - 56))
    names = [_wrap(r["name"], maxn) for r in rows]
    L = math.ceil(maxn) + 16
    x = lambda v: L + PL + (v - lo) / span * max(40, W - L - PL - R)
    x0, top = x(0), 24
    heights = [max(36, len(n) * 18 + 14) for n in names]
    ys, yy = [], top
    for hgt in heights:
        ys.append(yy + hgt / 2)
        yy += hgt
    H, head = yy + 4, f"{vs['base']}, {_numtxt(vs['value'])}"
    hw = _tw(head)
    body = [f"<text class=cf-tick x='{max(hw / 2, min(W - hw / 2, x0)):.1f}' y=14 text-anchor=middle>{esc(vs['base'])}, {_numtxt(vs['value'])}</text>"]
    for k, r in enumerate(rows):
        cy, xe = ys[k], x(r["d"])
        w, sg = abs(xe - x0), 1 if r["d"] >= 0 else -1
        rr, t0, b0 = min(4, w / 2), cy - 10, cy + 10
        body += [f"<text class=cf-name x='{L - 10}' y='{cy + 4.5 + (j - (len(names[k]) - 1) / 2) * 18:.1f}' text-anchor=end>{esc(ln)}</text>" for j, ln in enumerate(names[k])]
        dd = (f"M{x0:.1f} {t0:.1f}h0.5V{b0:.1f}h-0.5Z" if w < 0.5 else
              f"M{x0:.1f} {t0:.1f}H{xe - sg * rr:.1f}a{rr:.1f} {rr:.1f} 0 0 {1 if sg > 0 else 0} {sg * rr:.1f} {rr:.1f}V{b0 - rr:.1f}"
              f"a{rr:.1f} {rr:.1f} 0 0 {1 if sg > 0 else 0} {-sg * rr:.1f} {rr:.1f}H{x0:.1f}Z")
        tip = (f"<title>{esc(r['name'])}: {_numtxt(r['v'])}{esc(unit)} against {_numtxt(vs['value'])} for {esc(vs['base'])}"
               f"{', means of their seeds' if r['n'] > 1 or vs['n'] > 1 else ''}</title>")
        body.append(f"<path class='cf-bar cf-vbar' d='{dd}'>{tip}</path>")
        body.append(f"<text class=cf-v x='{(max(xe, x0 + 0.5) + 7) if sg > 0 else (xe - 7):.1f}' y='{cy + 4.5:.1f}' text-anchor={'start' if sg > 0 else 'end'}>{esc(lab(r))}</text>")
    body.append(f"<line class=cf-zero x1='{x0:.1f}' x2='{x0:.1f}' y1='{top - 4}' y2='{H - 4}' />")
    say = f"Against {vs['base']} ({_numtxt(vs['value'])}): " + ", ".join(f"{r['name']} {lab(r)}" for r in rows)
    return _svg(W, H, f"{(b.get('title') or '') + '. ' if b.get('title') else ''}{say}.", "".join(body)), None


def show_chart(b: dict, own: bool = False) -> str:
    """A chart in the form its numbers pick (chartform.pick), as the app draws it (showChart in app.js): the same rules,
    the first pick only (nothing here opens; the app's ⋯ switches forms). The ⓘ says which rule picked it."""
    from .chartform import pick
    kept = b.get("form") or {}                 # the notebook's read sends a form without its words: said again from the same rules,
    f = kept if kept.get("why") else pick(b, flat=kept.get("rule") in (None, "flat"))     # never one number when it wasn't
    if f["rule"] == "flat":
        return f"<div class=cf-flat>{cf_flat_row({**b, 'form': f}, own)}</div>"
    d, cur = _cf_data(b), f["pick"]
    if cur == "table":
        fig, base = _cf_table(b, d, f), None
    elif cur == "versus":
        fig, base = _cf_versus(b, d, f)
    elif cur == "line":
        fig, base = _cf_line(b, d, f, False)
    elif cur == "bars":
        fig, base = _cf_rows(b, d, f, "bars")
    elif f["rule"] == "named" or (f["rule"] == "many" and not d["multi"]):
        fig, base = _cf_rows(b, d, f, "dots")
    elif f["rule"] == "ordered":
        fig, base = _cf_line(b, d, f, True)
    else:
        fig, base = _cf_dots(b, d, f)
    say = ""
    if f.get("versus") and cur == "versus":
        from .chartform import versus_says
        bt, base_ = f["versus"]["better"], f["versus"]["base"]
        dir_ = f"{bt} is better, bars to the right are {'worse' if bt == 'lower' else 'better'}" if bt else "bars to the right are above it"
        say = f"<p class=cf-say><b>{esc(versus_says(f['versus']))}</b><span class=dim> · {esc(dir_)}</span></p>"
    elif f.get("diff"):
        up = "higher is better" in (b.get("title") or "")
        n1, n2 = f["diff"]["seeds"]
        ref = max(abs(_mean([p[0] for p in c["pts"]])) for c in d["cols"])
        say = (f"<p class=cf-say><b>{esc(f['diff']['higher'] if up else f['diff']['lower'])}</b> is {'higher' if up else 'lower'} by "
               f"<b>{_fix(f['diff']['by'], ref)}</b>{(' ' + esc(b['y_label'])) if b.get('y_label') else ''}"
               f"<span class=dim> · {'mean of ' + str(n1) + ' seeds each' if n1 == n2 else 'means of ' + str(n1) + ' and ' + str(n2) + ' seeds'}</span></p>")
    legend = ""
    if d["multi"] and any(x["name"] for x in d["ser"]) and cur != "table":
        legend = "<span class='sb-legend cf-legend'>" + "".join(
            (f"<span><svg viewBox='0 0 26 10' width=26 height=10 aria-hidden=true><line x1=1 x2=25 y1=5 y2=5 style='stroke:var(--ink)' stroke-width=2"
             + (f" stroke-dasharray='{SERIES_DASH[k % 4]}'" if SERIES_DASH[k % 4] else "") + " /></svg>" if cur == "line" else
             f"<span><svg viewBox='0 0 12 12' width=12 height=12 aria-hidden=true><circle cx=6 cy=6 r=4.5 style='stroke:var(--ink);{SERIES_INK[k % 4]}' stroke-width=1.4 /></svg>")
            + f"{esc(x['name'] or 'series ' + str(k + 1))}</span>" for k, x in enumerate(d["ser"])) + "</span>"
    cap = " ".join(w for w in [f"The axis counts up from {base}." if base else "",
                               "Each bar is the mean of its seeds." if cur == "bars" and f["rule"] == "arms" else "", b.get("cut") or ""] if w)
    return (f"<div class='sb sb-chartbox cf' data-form={cur} style='max-width:{CF_W + 40}px'><div class=cf-head><p class=cf-title>{esc(b.get('title') or '')}</p>{legend}"
            f"<div class=cf-tools><span class='ib cf-info' role=img title='{esc(f['why'])}' aria-label='{esc(f['why'])}'>{INFO_SVG}</span></div></div>"
            f"{say}<div class=cf-fig>{fig}</div>" + (f"<p class='sb-cap cf-cap'>{esc(cap)}</p>" if cap else "") + "</div>")


# pictures an agent showed (show.py: picture, heatmap, scatter), as the app draws them (showPicture, showHeatmap, showScatter
# in app.js), without the hover: each square or point says its value in a <title>, and the page shows the "after" points
def heat_fill(t: float) -> str:
    """Quiet to strong: the app's --heat-lo to --heat-hi (light grey to the ink, either theme)."""
    return f"fill:color-mix(in srgb,var(--heat-hi) {round(max(0.0, min(1.0, t)) * 100)}%,var(--heat-lo))"


def fig_head(title, right: str = "") -> str:
    return (f"<div class=sb-fhead><p class=sb-title>{esc(title or '')}</p>"
            + (f"<div class=sb-fright>{right}</div>" if right else "") + "</div>")


def show_picture(b: dict, page=None) -> str:
    f = ((getattr(page, "nb", None) or {}).get("files") or {}).get(b["file"]) if page else None
    name = b.get("name") or b["file"]
    acts = (f"<span class=sb-acts><a href='{esc(f['page'])}' target=_blank rel=noopener>Open full size</a>"
            f"<a href='{esc(f['page'])}' download='{esc(name)}'>Download</a></span>") if f else ""
    img = (f"<img class=sb-img src='{esc(f['page'])}' alt='{esc(b['title'] + ('. ' + b['caption'] if b.get('caption') else ''))}'>" if f
           else f"<p class=dim>{esc(name)}, in the notebook's files.</p>")
    run = b.get("run")
    made = datetime.fromtimestamp(b["at"], timezone.utc).strftime("%b %-d") if b.get("at") else None
    said = page and run and (next((k.get("title") for k in (page.nb.get("cells") or []) if k.get("id") == run and k.get("title")), None)
                             or page.labels.get(run))
    src = (f"From the run {page.to(run, '“' + said + '”') if said else 'a run'} · its file {esc(name)}"
           if run else f"The notebook's file {esc(name)}") + (f" · made {made}" if made else "")
    return (f"<div class='sb sb-fig sb-wide sb-picture'>{fig_head(b['title'], acts)}<div class=sb-picframe>{img}</div>"
            + (f"<p class='sb-cap sb-say'>{esc(b['caption'])}</p>" if b.get("caption") else "") + f"<p class=sb-cap>{src}</p></div>")


def show_drawing(b: dict, page=None) -> str:
    """An agent's drawing, sealed as in the app: its own page from the hub (drawing.CSP), in a sandboxed frame. This page
    runs no script, so the frame keeps the height the agent asked for, and follows the reader's light or dark setting."""
    f = ((getattr(page, "nb", None) or {}).get("files") or {}).get(b["file"]) if page else None
    src = f["page"][: -len("/original")] + "/drawing" if f and f["page"].endswith("/original") else None
    name = b.get("name") or b["file"]
    acts = (f"<span class=sb-acts><a href='{esc(src)}' target=_blank rel=noopener>Open full size</a>"
            f"<a href='{esc(src)}?view=code' target=_blank rel=noopener>See its code</a>"
            f"<a href='{esc(src)}?view=file' download='{esc(name)}'>Download</a></span>") if src else ""
    frame = (f"<iframe class=sb-draw sandbox=allow-scripts referrerpolicy=no-referrer loading=lazy src='{esc(src)}' "
             f"style='height:{int(b.get('height') or 420)}px' title='{esc(b['title'])}'></iframe>" if src
             else f"<p class=dim>{esc(name)}, in the notebook's files.</p>")
    run = b.get("run")
    said = page and run and (next((k.get("title") for k in (page.nb.get("cells") or []) if k.get("id") == run and k.get("title")), None)
                             or page.labels.get(run))
    whence = ("a sketch: no run's numbers in it" if b.get("sketch") or not run
              else f"numbers from the run {page.to(run, '“' + said + '”') if said else esc(run)}" if page else f"numbers from the run {esc(run)}")
    kb = max(1, round((b.get("size") or 0) / 1000))
    return (f"<div class='sb sb-fig sb-wide sb-drawing'>{fig_head(b['title'], acts)}<div class=sb-drawbox>{frame}</div>"
            + (f"<p class='sb-cap sb-say'>{esc(b['caption'])}</p>" if b.get("caption") else "")
            + f"<p class=sb-cap>Sealed: it can't see the notebook, keys or the internet · {whence} · {kb} KB</p></div>")


def show_heatmap(b: dict) -> str:
    grids = [(b.get("name"), b["values"])] + ([(b["pair"].get("name"), b["pair"]["values"])] if b.get("pair") else [])
    vals = [v for _, g in grids for r in g for v in r if v is not None]
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1
    R, C, two = len(b["rows"]), len(b["values"][0]), len(grids) > 1
    cw, ch = max(5, min(22, (370 if two else 760) // C)), max(5, min(22, 420 // R))
    lw = min(150, 12 + max(len(t) for t in b["rows"]) * 7.4)
    row_step = -(-15 // ch)
    cols = b.get("columns")
    col_step = max(1, -(-int(max(len(t) for t in cols) * 7.4 + 6) // cw)) if cols else 0
    W, H = lw + C * cw + 4, R * ch + (22 if cols else 0) + (22 if b.get("x_label") else 0) + 4
    gx, gy = (2 if cw > 8 else 1), (2 if ch > 8 else 1)
    col_name = lambda j: cols[j] if cols else f"column {j + 1}"

    def svg(g) -> str:
        out = [f"<svg class=sb-heat viewBox='0 0 {W:.0f} {H}' width='{W:.0f}' height='{H}' aria-hidden=true>",
               f"<g font-size=13.5 style='{FILL_INK}' text-anchor=end>"]
        out += [f"<text x='{lw - 8:.0f}' y='{r * ch + ch / 2 + 4.5:.1f}'>{esc(short(t, 18))}</text>" for r, t in enumerate(b["rows"]) if not r % row_step]
        out.append("</g><g>")
        for r in range(R):
            for j in range(C):
                v = g[r][j]
                fillc = "fill:none;stroke:var(--line2)" if v is None else heat_fill((v - lo) / span)
                out.append(f"<rect x='{lw + j * cw:.1f}' y='{r * ch}' width='{max(1, cw - gx)}' height='{max(1, ch - gy)}' style='{fillc}'>"
                           f"<title>{esc(col_name(j))} · “{esc(b['rows'][r])}” · {'–' if v is None else _numtxt(v)}</title></rect>")
        out.append("</g>")
        if cols:
            out.append(f"<g font-size=13.5 style='{FILL_INK}' text-anchor=middle>" + "".join(
                f"<text x='{lw + j * cw + cw / 2:.1f}' y='{R * ch + 16}'>{esc(t)}</text>" for j, t in enumerate(cols) if not j % col_step) + "</g>")
        if b.get("x_label"):
            out.append(f"<text x='{lw:.0f}' y='{R * ch + (22 if cols else 0) + 18}' font-size=13.5 style='fill:var(--ink2)'>{esc(b['x_label'])} →</text>")
        return "".join(out) + "</svg>"
    say = (f"{(b['title'] + '. ') if b.get('title') else ''}A grid of {R} rows by {C} columns"
           + (", twice: " + " and ".join(n or ("first" if k == 0 else "second") for k, (n, _) in enumerate(grids)) if two else "")
           + f". Values from {_numtxt(lo)} (quiet) to {_numtxt(hi)} (strong).")
    legend = "<span class=sb-legend aria-hidden=true><span>quiet</span><span class=sb-ramp></span><span>strong</span></span>"
    return (f"<div class='sb sb-fig sb-wide sb-heatbox' role=figure aria-label='{esc(say)}'>{fig_head(b.get('title'), legend)}"
            f"<div class='sb-heatgrid{' two' if two else ''}'>"
            + "".join(f"<div class=sb-heatone>{'<p class=sb-sub>' + esc(n or '') + '</p>' if n or two else ''}{svg(g)}</div>" for n, g in grids)
            + "</div>" + (f"<p class=sb-cap>{esc(b['caption'])}</p>" if b.get("caption") else "") + "</div>")


def show_scatter(b: dict) -> str:
    pts = b["points"]
    paired = "x2" in pts[0]
    every = pts + ((b.get("before") or {}).get("points") or [])
    xs = [v for p in every for v in ((p["x"], p["x2"]) if paired else (p["x"],))]
    ys = [v for p in every for v in ((p["y"], p["y2"]) if paired else (p["y"],))]
    ax, ay = ticks(min(xs), max(xs), 6), ticks(min(ys), max(ys), 5)
    X0, Y0, W, H = 64, 16, 900, 300
    VW, VH = X0 + W + 24, Y0 + H + (52 if b.get("x_label") else 34)
    px = lambda v: X0 + (v - ax["min"]) / (ax["max"] - ax["min"]) * W
    py = lambda v: Y0 + H - (v - ay["min"]) / (ay["max"] - ay["min"]) * H
    A, B = short(b.get("name") or "first", 30), short(b.get("name2") or "second", 30)
    at = lambda x, y: f"({_numtxt(x)}, {_numtxt(y)})"
    out = [f"<svg class=sb-scatter viewBox='0 0 {VW} {VH}' aria-hidden=true><g style='stroke:var(--line2)' stroke-width=1>"]
    out += [f"<line x1='{X0}' x2='{X0 + W}' y1='{py(v):.1f}' y2='{py(v):.1f}' />" for v in ay["list"]]
    out.append("</g><g font-size=13.5 style='fill:var(--ink2)' text-anchor=end>")
    out += [f"<text x='{X0 - 8}' y='{py(v) + 4.5:.1f}'>{esc(ay['fmt'](v))}</text>" for v in ay["list"]]
    out.append("</g><g font-size=13.5 style='fill:var(--ink2)' text-anchor=middle>")
    out += [f"<text x='{px(v):.1f}' y='{Y0 + H + 20}'>{esc(ax['fmt'](v))}</text>" for v in ax["list"]]
    if b.get("x_label"):
        out.append(f"<text x='{X0 + W / 2:.0f}' y='{Y0 + H + 44}' style='{FILL_INK}'>{esc(b['x_label'])}</text>")
    out.append("</g>")
    if b.get("y_label"):
        out.append(f"<text x=14 y='{Y0 + H / 2:.0f}' font-size=13.5 style='{FILL_INK}' text-anchor=middle transform='rotate(-90 14 {Y0 + H / 2:.0f})'>{esc(short(b['y_label'], 40))}</text>")
    dot = lambda x, y: (x - 6, y - 6, x + 6, y + 6)          # the marks themselves: a label never covers one
    placed = [d for p in pts for d in ((dot(px(p["x"]), py(p["y"])), dot(px(p["x2"]), py(p["y2"]))) if paired else (dot(px(p["x"]), py(p["y"])),))]
    for p in pts:
        tip = (f"“{esc(p['label'])}” · " if p.get("label") else "") + (f"{esc(A)} {at(p['x'], p['y'])} · {esc(B)} {at(p['x2'], p['y2'])}" if paired else at(p["x"], p["y"]))
        g = f"<g><title>{tip}</title>"
        if paired:
            g += f"<line x1='{px(p['x']):.1f}' y1='{py(p['y']):.1f}' x2='{px(p['x2']):.1f}' y2='{py(p['y2']):.1f}' style='stroke:var(--ink2)' stroke-width=1.3 />"
        g += f"<circle cx='{px(p['x']):.1f}' cy='{py(p['y']):.1f}' r=4 style='{FILL_INK}' />"
        if paired:
            g += f"<circle cx='{px(p['x2']):.1f}' cy='{py(p['y2']):.1f}' r=4.5 style='fill:var(--bg);stroke:var(--ink)' stroke-width=1.6 />"
        if p.get("label") and len(pts) <= 60:
            w, x0, y0 = len(p["label"]) * 7.4 + 2, px(p["x"]), py(p["y"])
            for x, y, anc in ((x0 + 8, y0 - 7, "start"), (x0 + 9, y0 + 5, "start"), (x0 - 9, y0 + 5, "end"), (x0 + 8, y0 + 17, "start"),
                              (x0 - 8, y0 - 7, "end"), (x0 - 8, y0 + 17, "end"), (x0, y0 - 11, "middle"), (x0, y0 + 21, "middle")):
                L = x - w if anc == "end" else x - w / 2 if anc == "middle" else x
                if L < X0 - 40 or L + w > VW or y < 12 or y > Y0 + H + 4 or any(L < q[2] and L + w > q[0] and y - 11 < q[3] and y + 3 > q[1] for q in placed):
                    continue
                placed.append((L, y - 11, L + w, y + 3))
                g += f"<text x='{x:.1f}' y='{y:.1f}' text-anchor={anc} font-size=13.5 style='{FILL_INK}'>{esc(p['label'])}</text>"
                break
        out.append(g + "</g>")
    out.append("</svg>")
    legend = ""
    if b.get("name") or paired:
        legend = ("<span class=sb-legend><span><svg viewBox='0 0 12 12' width=12 height=12 aria-hidden=true><circle cx=6 cy=6 r=4 style='fill:var(--ink)'/></svg>"
                  f"{esc(b.get('name') or 'first')}</span>"
                  + (f"<span><svg viewBox='0 0 12 12' width=12 height=12 aria-hidden=true><circle cx=6 cy=6 r=4 style='fill:var(--bg);stroke:var(--ink)' stroke-width=1.6 /></svg>"
                     f"{esc(b.get('name2') or 'second')}</span>" if paired else "") + "</span>")
    if b.get("before"):
        legend += f"<span class=sb-legend>{esc(b.get('after_label') or 'After')}</span>"
    say = (f"{(b['title'] + '. ') if b.get('title') else ''}{len(pts)} points"
           + (f", each in {A} (filled dot) and {B} (ring), joined by a line" if paired else "") + ".")
    table = ("<table class=vh><tr><th>point</th><th>" + (f"{esc(A)} x, y</th><th>{esc(B)} x, y" if paired else "x, y") + "</th></tr>"
             + "".join(f"<tr><th>{esc(p.get('label') or str(i + 1))}</th><td>{at(p['x'], p['y'])}</td>"
                       + (f"<td>{at(p['x2'], p['y2'])}</td>" if paired else "") + "</tr>" for i, p in enumerate(pts)) + "</table>")
    return (f"<div class='sb sb-fig sb-wide sb-scatterbox' role=figure aria-label='{esc(say)}'>{fig_head(b.get('title'), legend)}"
            + "<div class=sb-plane>" + "".join(out) + "</div>" + (f"<p class=sb-cap>{esc(b['caption'])}</p>" if b.get("caption") else "") + table + "</div>")


def run_charts_html(c: dict) -> str:
    """The hub's own charts of a run's METRIC lines (show.run_charts), as the app draws them, all of them: nothing here
    opens. Metrics that never changed are one line each, first; a chart the run cell of its task draws is linked to."""
    flat, out = [], []
    for b in c.get("charts") or []:
        try:
            if (b.get("form") or {}).get("rule") == "flat":
                flat.append(cf_flat_row(b, own=True))
            else:
                out.append(show_chart(b, own=True))
        except (ValueError, ArithmeticError, KeyError, TypeError):    # one chart that can't be drawn never takes the page down
            continue
    moved = "".join(f"<p class='rcap cf-elsewhere'>The chart of {esc(x.get('metric') or 'this metric')} is in the run "
                    f"<a href='#c-{esc(x['cell'])}'>{esc(x['ref'])}</a> ↓</p>" for x in c.get("chart_in") or [])
    if flat:
        out.insert(0, "<div class=cf-flat>" + "".join(flat) + "</div>")
    return moved + ("<div class=runcharts>" + "".join(out) + "</div>" if out else "")


def show_block(b: dict, page=None) -> str:
    t = b["type"]
    title = lambda x: f"<p class=sb-title>{esc(x)}</p>" if x else ""
    if t == "checklist" and not any(i["done"] for i in b["items"]):     # a plan's steps: numbered, never empty boxes (app.js)
        return ("<div class='sb sb-checklist steps'>" + title(b.get("title")) + "<ol>" + "".join(f"<li>{esc(i['text'])}</li>" for i in b["items"]) + "</ol></div>")
    if t == "checklist":
        return ("<div class='sb sb-checklist'>" + title(b.get("title")) + "<ul>" + "".join(
            f"<li class='{'done' if i['done'] else ''}'><span class=sb-box aria-hidden=true>{'✓' if i['done'] else ''}</span>"
            f"<span class=vh>{'Done: ' if i['done'] else 'To do: '}</span><span>{esc(i['text'])}</span></li>" for i in b["items"]) + "</ul></div>")
    if t == "table":
        numcol = [all(r[k] is None or (isinstance(r[k], (int, float)) and not isinstance(r[k], bool)) for r in b["rows"]) for k in range(len(b["columns"]))]
        return ("<div class='sb sb-tablebox'>" + title(b.get("title")) + "<div class=sb-scroll><table class=sb-table><thead><tr>"
                + "".join(f"<th scope=col class='{'n' if numcol[k] else ''}'>{esc(col)}</th>" for k, col in enumerate(b["columns"])) + "</tr></thead><tbody>"
                + "".join("<tr>" + "".join(f"<td class='{'n' if isinstance(v, (int, float)) and not isinstance(v, bool) else ''}'>{'–' if v is None else _numtxt(v)}</td>" for v in r) + "</tr>"
                          for r in b["rows"]) + "</tbody></table></div></div>")
    if t == "compare":
        side = lambda x: f"<div class=sb-col><p class=sb-ctitle>{esc(x['title'])}</p><ul>" + "".join(f"<li>{esc(i)}</li>" for i in x["items"]) + "</ul></div>"
        return "<div class='sb sb-compare'>" + title(b.get("title")) + "<div class=sb-cols>" + side(b["left"]) + side(b["right"]) + "</div></div>"
    if t == "metric":
        d = b.get("delta")
        good = "" if d is None or not b.get("better") or d == 0 else "ok" if (d > 0) == (b["better"] == "up") else "no"
        delta = (f"<span class='sb-delta {good}'>{'+' if d > 0 else '−' if d < 0 else '±'}{_numtxt(abs(d))}"
                 f"{(' ' + esc(b['delta_label'])) if b.get('delta_label') else ''}</span>") if d is not None else ""
        return (f"<div class='sb sb-metric'><span class=sb-mlabel>{esc(b['label'])}</span><span class=sb-mvalue><b>{_numtxt(b['value'])}</b>"
                + (f"<span class=sb-unit>{esc(b['unit'])}</span>" if b.get("unit") else "") + f"</span>{delta}</div>")
    if t == "chart":
        return show_chart(b)
    if t == "picture":
        return show_picture(b, page)
    if t == "drawing":
        return show_drawing(b, page)
    if t == "heatmap":
        return show_heatmap(b)
    if t == "scatter":
        return show_scatter(b)
    if t == "callout":
        return (f"<div class='sb sb-callout {'warning' if b['tone'] == 'warning' else 'note'}'><b>{'Warning' if b['tone'] == 'warning' else 'Note'} </b>"
                f"<span>{esc(b['text'])}</span></div>")
    if t == "link":
        to = b["to"]
        url = to.get("url") if to["kind"] == "url" else None
        if to["kind"] == "paper":
            m = re.match(r"^(arxiv|doi):(.+)$", to["id"], re.I)
            url = m and (f"https://arxiv.org/abs/{m.group(2)}" if m.group(1).lower() == "arxiv" else f"https://doi.org/{m.group(2)}")
        if url and re.match(r"^https?://", url, re.I):
            return f"<p class='sb sb-link'><a href='{esc(url)}' target=_blank rel='noopener noreferrer'>{esc(b['label'])}</a></p>"
        if to["kind"] == "cell":
            cid = f"t{to['id']}" if str(to["id"]).isdigit() else str(to["id"])
            return f"<p class='sb sb-link'><a href='#c-{esc(cid)}'>{esc(b['label'])}</a></p>"
        if to["kind"] == "run":
            return f"<p class='sb sb-link'><a href='#c-{esc(to['id'] if not str(to['id']).startswith('code_run:') else 'r' + str(to['id']).split(':')[1])}'>{esc(b['label'])}</a></p>"
        return f"<p class='sb sb-link'><span>{esc(b['label'])}</span></p>"
    return ""                                          # choices: a click, so not on a page nobody can press


def shows_html(shows, page=None) -> str:
    if not shows:
        return ""
    return "<div class=shows>" + "".join("<div class=sblk>" + "".join(show_block(b, page) for b in x["blocks"] if b["type"] != "choices") + "</div>"
                                         for x in shows) + "</div>"
