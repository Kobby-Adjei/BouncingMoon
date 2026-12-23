"""Show: an agent attaches a few structured blocks to its task, and the app draws them in its own style.

Instead of a long paragraph, an agent shows what it means: a decision as 2 to 4 buttons (choices), a plan as a
checklist, results as a metric, a table or a chart, two options side by side (compare), a note or a warning (callout),
and a link to a cell, a run, a paper, a file or an http(s) page. Pictures too: one a run saved (picture: a PNG, JPEG,
GIF or WebP that is already one of the lab's files, by its id or name; never a URL), a grid of numbers (heatmap) or
points on a plane (scatter), which the app draws from the numbers.

What an agent sends is data, never markup: every block is checked against a strict shape with size limits, text is plain
(no HTML; the app and the shared page escape it anyway), a link is http(s) or one of the lab's own ids, and nothing the
agent sends runs. Blocks belong to the agent's own open task, and show wherever that task's cell shows (a blind step
hides them with the task). The shared read-only page draws the blocks that need no click.

Choices are a question: showing them asks the task's person (talk.ask), and a press sends the option back as the answer
to that task, never as a new one. A button may also carry ONE action from a short allowlist: approve this run, lock
this idea, run overnight, open a cell. The action happens only when the person presses it, as that person and under the
rules that already hold (only the head approves a cloud run, a night's limits are set in its own sheet): an agent can't
trigger anything by showing a button.
"""
from __future__ import annotations

import json
import math
import os
import re
from typing import Optional
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, Field

from . import drawing as DRAWING
from . import vote as VOTE

SCHEMA = """
CREATE TABLE IF NOT EXISTS task_shows(
  id INTEGER PRIMARY KEY AUTOINCREMENT, task INTEGER NOT NULL, lab TEXT NOT NULL, by TEXT NOT NULL, at REAL NOT NULL,
  blocks TEXT NOT NULL, ask INTEGER, chosen INTEGER, chosen_by TEXT);
CREATE INDEX IF NOT EXISTS task_shows_by_task ON task_shows(task, id);
CREATE INDEX IF NOT EXISTS task_shows_by_lab ON task_shows(lab);
CREATE TABLE IF NOT EXISTS show_drawings(file TEXT PRIMARY KEY, lab TEXT NOT NULL, task INTEGER NOT NULL, by TEXT NOT NULL, at REAL NOT NULL);
"""
PICTURE_MAX = 8_000_000
TYPES = ("choices", "checklist", "table", "compare", "metric", "chart", "callout", "link", "picture", "heatmap", "scatter", "drawing", "vote")
INTERACTIVE = ("choices", "vote")       # what the shared page leaves out
ACTIONS = ("approve_run", "lock_idea", "run_overnight", "open_cell")
ACTION_WORDS = {"approve_run": "approves the run", "lock_idea": "locks the idea", "run_overnight": "opens Run overnight",
                "open_cell": "opens the cell"}
BLOCKS_MAX = 6                           # blocks in one show
JSON_MAX = 48_000                        # bytes of one show, as stored (a 64x64 heatmap fits)
SHOWS_MAX = 12                           # shows on one task
TITLE_MAX, TEXT_MAX, CELL_MAX, LABEL_MAX = 120, 600, 120, 60
OPTIONS = (2, 4)
ITEMS_MAX, COLS_MAX, ROWS_MAX, SIDE_MAX = 12, 6, 20, 8
SERIES_MAX, POINTS_MAX = 4, 200
CHART_KINDS = ("strip", "bar", "line")
HEAT_SIDE, HEAT_CELLS = 64, 4096         # rows or columns of one heatmap grid; numbers in all its grids
SCATTER_MAX = 200                        # points in one view of a scatter
PICTURE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")

# what agents read: the tool's description and its arguments (the same for MCP and for agents BouncingMoon runs)
DESCRIPTION = (
    "Show the person a decision, a plan or a result on your task's cell, drawn by the app, instead of long prose. "
    "blocks: 1 to 6 of: "
    "{type: choices, prompt, options: 2-4 of {label, reply?, primary?, action?}} (a decision: the press comes back to "
    "this task as the answer; an action is approve_run with ref ex_…, lock_idea with ref id_…, run_overnight, or "
    "open_cell with ref, and happens only when the person presses it); "
    "{type: checklist, title?, items: [{text, done?}]} (a plan); "
    "{type: table, title?, columns: [..], rows: [[..]]}; "
    "{type: compare, title?, left: {title, items}, right: {title, items}}; "
    "{type: metric, label, value, unit?, delta?, delta_label?, better?: up|down}; "
    "{type: chart, kind: strip|bar|line, title?, x_label?, y_label?, series: [{name?, points: [[x, y], ...] or [y, ...]}], "
    "baseline?, better?: lower|higher} (baseline: the name the others are measured against, e.g. the untouched model; "
    "give it and which way is better whenever there is one, and each name is drawn as its difference from it); "
    "{type: callout, tone: note|warning, text} (a warning needs a choices block with exactly two options: the recommendation "
    "first with primary: true, then the alternative. Use a note if the person has nothing to do); "
    "{type: link, label, to: {kind: cell|run|paper|file, id} or {kind: url, url: https://…}}; "
    "{type: picture, file, title, caption?} (a PNG or JPEG a run saved, now a lab file: its id m_… or its name); "
    "{type: heatmap, title?, rows: [labels], columns?: [labels], x_label?, name?, values: [[n, ...] one list per row], "
    "pair?: {name, values}, caption?} (up to 64x64; pair draws a second grid of the same shape beside it); "
    "{type: scatter, title?, x_label?, y_label?, name?, name2?, points: [{label?, x, y, x2?, y2?}], "
    "before?: {label?, points}, after_label?, caption?} (x2, y2: the same point in a second set, joined by a line; "
    "before: the points before a change, behind a Before/After switch); "
    + DRAWING.LINE + "; " + VOTE.LINE + "; "
    "Text fields are plain text, no HTML (a drawing's html is the one exception). Choices are a question to the person, like ask_person: your task stops until they press one.")
ARGS = {"type": "object", "properties": {
    "task": {"type": "integer", "description": "Your open task this is on"},
    "blocks": {"type": "array", "minItems": 1, "maxItems": 6,
               "items": {"type": "object", "properties": {"type": {"type": "string", "enum": list(TYPES)}},
                         "required": ["type"]},
               "description": "The blocks, as described above"},
    "blocking": {"type": "boolean", "description": "Ignored: with choices, you always stop until the person presses one"}},
    "required": ["task", "blocks"], "additionalProperties": False}

RUN_ID = re.compile(r"^(ex_[0-9a-f]{10}|code_run:\d{1,9})$")
FILE_ID = re.compile(r"^m_[0-9a-f]{16}$")
DRAFT_ID = re.compile(r"^id_[0-9a-f]{10}$")
CELL_ID = re.compile(r"^[A-Za-z0-9_:.-]{1,64}$")
PAPER_ID = re.compile(r"^(arxiv:\d{4}\.\d{4,5}(v\d{1,3})?|doi:10\.\d{4,9}/[^\s<>\"']{1,200})$", re.I)
TAG = re.compile(r"<\s*/?\s*[A-Za-z!?]")          # something that reads as markup
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
FILE_NAME = re.compile(r"^[^\x00-\x1f<>\\\"|?*:]{1,160}$")     # a lab file's name (out/layer6.png); never a URL


class ShowError(Exception):
    pass


# ------------------------------------------------------------------ the shape of each block
def _keys(b: dict, where: str, allowed: set, required: set = frozenset()) -> None:
    extra = set(b) - allowed
    if extra:
        raise ShowError(f"{where}: no field {sorted(extra)[0]!r} (it takes {', '.join(sorted(allowed))}).")
    missing = required - set(b)
    if missing:
        raise ShowError(f"{where}: {sorted(missing)[0]} is required.")


def _text(v, where: str, n: int, required: bool = True) -> Optional[str]:
    if v is None and not required:
        return None
    if not isinstance(v, str):
        raise ShowError(f"{where}: plain text.")
    v = CONTROL.sub("", v).strip()
    if not v and required:
        raise ShowError(f"{where}: write something.")
    if len(v) > n:
        raise ShowError(f"{where}: at most {n} characters.")
    if TAG.search(v):
        raise ShowError(f"{where}: plain text only, no HTML or markup.")
    return v or None


NUM_MAX = 1e15                                   # past this a chart's span overflows (scale it, or show its log)


def _num(v, where: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ShowError(f"{where}: a number.")
    if abs(v) > NUM_MAX:
        raise ShowError(f"{where}: at most 1e15 either way. Scale the numbers, or show their log.")
    return v


def _cell(v, where: str):
    if v is None or (isinstance(v, (int, float)) and not isinstance(v, bool)):
        return None if v is None else _num(v, where)
    return _text(v, where, CELL_MAX, required=False) or ""


def _list(v, where: str, lo: int, hi: int) -> list:
    if not isinstance(v, list):
        raise ShowError(f"{where}: a list.")
    if not lo <= len(v) <= hi:
        raise ShowError(f"{where}: {lo} to {hi} of them." if lo != hi else f"{where}: exactly {lo}.")
    return v


def url_ok(u: str) -> bool:
    try:
        p = urlsplit(u)
    except ValueError:
        return False
    return p.scheme in ("http", "https") and bool(p.hostname) and not p.username and not p.password \
        and not any(ch.isspace() for ch in u) and len(u) <= 500


def target(v, where: str) -> dict:
    """Where a link goes: {kind: cell|run|paper|file, id} inside the lab, or {kind: url, url} for an http(s) page."""
    if not isinstance(v, dict):
        raise ShowError(f"{where}: {{kind, id}} or {{kind: url, url}}.")
    kind = v.get("kind")
    if kind == "url":
        _keys(v, where, {"kind", "url"}, {"url"})
        u = v["url"].strip() if isinstance(v["url"], str) else ""
        if not url_ok(u):
            raise ShowError(f"{where}: url must be an http(s) address.")
        return {"kind": "url", "url": u}
    _keys(v, where, {"kind", "id"}, {"id"})
    raw = v["id"]
    s = str(raw).strip() if isinstance(raw, (str, int)) and not isinstance(raw, bool) else ""
    ok = {"cell": CELL_ID, "run": RUN_ID, "paper": PAPER_ID, "file": FILE_ID}.get(kind)
    if not ok:
        raise ShowError(f"{where}: kind is cell, run, paper, file or url.")
    if not ok.match(s):
        raise ShowError(f"{where}: {s[:40]!r} isn't a {kind} id here" + {"cell": " (a task number or a cell's id).", "run": " (ex_… or code_run:N).",
                                                                      "paper": " (arxiv:2401.01234 or doi:10.…).", "file": " (m_…)."}[kind])
    return {"kind": kind, "id": s}


def action(v, where: str) -> dict:
    if not isinstance(v, dict):
        raise ShowError(f"{where}: {{kind, ref}}.")
    _keys(v, where, {"kind", "ref"}, {"kind"})
    kind = v["kind"]
    if kind not in ACTIONS:
        raise ShowError(f"{where}: an action is one of {', '.join(ACTIONS)}.")
    ref = str(v.get("ref") or "").strip()
    need = {"approve_run": RUN_ID, "lock_idea": DRAFT_ID, "open_cell": CELL_ID}.get(kind)
    if need and not need.match(ref):
        raise ShowError(f"{where}: {kind} needs ref, " + {"approve_run": "the run's id (ex_…)", "lock_idea": "the drafted idea's id (id_…)",
                                                          "open_cell": "the cell's id or task number"}[kind] + ".")
    if kind == "approve_run" and not ref.startswith("ex_"):
        raise ShowError(f"{where}: approve_run is for a proposed run (ex_…).")
    return {"kind": kind, **({"ref": ref} if need else {})}


def _grid(v, where: str, shape: Optional[tuple] = None) -> list:
    """A heatmap's numbers: one list per row, every row as long; null leaves a square empty. Kept to 4 significant digits."""
    rows = _list(v, where, 1, HEAT_SIDE)
    width = None
    out = []
    for j, r in enumerate(rows):
        if not isinstance(r, list) or not 1 <= len(r) <= HEAT_SIDE:
            raise ShowError(f"{where}[{j}]: a list of 1 to {HEAT_SIDE} numbers (one row).")
        if width is None:
            width = len(r)
        elif len(r) != width:
            raise ShowError(f"{where}[{j}]: every row as long as the first ({width} numbers).")
        out.append([None if x is None else float(f"{_num(x, f'{where}[{j}][{k}]'):.4g}") for k, x in enumerate(r)])
    if shape and (len(out), width) != shape:
        raise ShowError(f"{where}: the same shape as values ({shape[0]} rows of {shape[1]}).")
    if all(x is None for r in out for x in r):
        raise ShowError(f"{where}: at least one number.")
    return out


def heatmap(b: dict, where: str) -> dict:
    _keys(b, where, {"type", "title", "rows", "columns", "x_label", "name", "values", "pair", "caption"}, {"rows", "values"})
    labels = [_text(x, f"{where}.rows[{j}]", 40) for j, x in enumerate(_list(b["rows"], f"{where}.rows", 1, HEAT_SIDE))]
    values = _grid(b["values"], f"{where}.values")
    if len(values) != len(labels):
        raise ShowError(f"{where}.values: one list per row label ({len(labels)}).")
    width = len(values[0])
    cols = None
    if b.get("columns") is not None:
        cols = [_text(x, f"{where}.columns[{j}]", 40) for j, x in enumerate(_list(b["columns"], f"{where}.columns", width, width))]
    pair = None
    if b.get("pair") is not None:
        p = b["pair"]
        if not isinstance(p, dict):
            raise ShowError(f"{where}.pair: {{name, values}}.")
        _keys(p, f"{where}.pair", {"name", "values"}, {"values"})
        pair = {"name": _text(p.get("name"), f"{where}.pair.name", TITLE_MAX, required=False),
                "values": _grid(p["values"], f"{where}.pair.values", (len(values), width))}
    if len(values) * width * (2 if pair else 1) > HEAT_CELLS:
        raise ShowError(f"{where}: at most {HEAT_CELLS} squares in all (64 x 64, or two grids of 64 x 32).")
    return {"type": "heatmap", "title": _text(b.get("title"), f"{where}.title", TITLE_MAX, required=False), "rows": labels,
            "columns": cols, "x_label": _text(b.get("x_label"), f"{where}.x_label", LABEL_MAX, required=False),
            "name": _text(b.get("name"), f"{where}.name", TITLE_MAX, required=False), "values": values, "pair": pair,
            "caption": _text(b.get("caption"), f"{where}.caption", TEXT_MAX, required=False)}


def _points(v, where: str, paired: Optional[bool] = None) -> list:
    """A scatter's points: {label?, x, y}, and x2, y2 for where the same point sits in the second set (both or neither)."""
    out = []
    for k, p in enumerate(_list(v, where, 1, SCATTER_MAX)):
        w = f"{where}[{k}]"
        if not isinstance(p, dict):
            raise ShowError(f"{w}: {{label, x, y}} (and x2, y2 for its pair).")
        _keys(p, w, {"label", "x", "y", "x2", "y2"}, {"x", "y"})
        two = p.get("x2") is not None or p.get("y2") is not None
        if paired is None:
            paired = two
        if two != paired:
            raise ShowError(f"{w}: x2 and y2 on every point or on none.")
        x = {"label": _text(p.get("label"), f"{w}.label", 40, required=False), "x": _num(p["x"], f"{w}.x"), "y": _num(p["y"], f"{w}.y")}
        if two:
            x.update(x2=_num(p.get("x2"), f"{w}.x2"), y2=_num(p.get("y2"), f"{w}.y2"))
        out.append(x)
    return out


def scatter(b: dict, where: str) -> dict:
    _keys(b, where, {"type", "title", "x_label", "y_label", "name", "name2", "points", "before", "after_label", "caption"}, {"points"})
    pts = _points(b["points"], f"{where}.points")
    paired = "x2" in pts[0]
    before = None
    if b.get("before") is not None:
        x = b["before"]
        if not isinstance(x, dict):
            raise ShowError(f"{where}.before: {{label, points}}.")
        _keys(x, f"{where}.before", {"label", "points"}, {"points"})
        before = {"label": _text(x.get("label"), f"{where}.before.label", 30, required=False) or "Before",
                  "points": _points(x["points"], f"{where}.before.points", paired)}
    if b.get("name2") is not None and not paired:
        raise ShowError(f"{where}.name2: names the second set (x2, y2); give the points x2 and y2, or leave it out.")
    return {"type": "scatter", "title": _text(b.get("title"), f"{where}.title", TITLE_MAX, required=False),
            "x_label": _text(b.get("x_label"), f"{where}.x_label", LABEL_MAX, required=False),
            "y_label": _text(b.get("y_label"), f"{where}.y_label", LABEL_MAX, required=False),
            "name": _text(b.get("name"), f"{where}.name", LABEL_MAX, required=False),
            "name2": _text(b.get("name2"), f"{where}.name2", LABEL_MAX, required=False), "points": pts, "before": before,
            "after_label": (_text(b.get("after_label"), f"{where}.after_label", 30, required=False) or "After") if before else None,
            "caption": _text(b.get("caption"), f"{where}.caption", TEXT_MAX, required=False)}


def drawing(b: dict, where: str) -> dict:
    """An agent's own HTML, SVG and JS, run sealed (drawing.py). Stored as a lab file when shown; until then `html` rides along."""
    if b.get("html") is None:                     # asking how: the guide and its starter, paid for only by who draws
        raise ShowError(DRAWING.GUIDE)
    _keys(b, where, {"type", "title", "html", "caption", "run", "sketch", "height"}, {"title", "html"})
    try:
        code = DRAWING.check(b["html"], f"{where}.html")
        tall = DRAWING.height(b.get("height"), f"{where}.height")
    except DRAWING.DrawingError as e:
        raise ShowError(str(e)) from None
    run = str(b.get("run") or "").strip() or None
    if run and not RUN_ID.match(run):
        raise ShowError(f"{where}.run: the run its numbers come from, ex_… or code_run:N.")
    sketch = bool(b.get("sketch"))
    if not run and not sketch:
        raise ShowError(f"{where}.run: name the run its numbers come from (ex_… or code_run:N), so the person can check them. "
                        "Run the numbers first if there is no run yet. A drawing with no measured numbers in it (how a method "
                        "works, step by step) says sketch: true instead.")
    if run and sketch:
        raise ShowError(f"{where}: run or sketch: true, not both (a sketch has no run's numbers in it).")
    return {"type": "drawing", "title": _text(b["title"], f"{where}.title", TITLE_MAX),
            "caption": _text(b.get("caption"), f"{where}.caption", TEXT_MAX, required=False), "run": run, "sketch": sketch,
            "height": tall, "html": code}


def vote(b: dict, where: str) -> dict:
    """Several models' answers to one question, as HTML lab files: people compare two at a time, names hidden (vote.py)."""
    _keys(b, where, {"type", "question", "items"}, {"question", "items"})
    items = []
    for j, it in enumerate(_list(b["items"], f"{where}.items", *VOTE.ITEMS)):
        w = f"{where}.items[{j}]"
        if not isinstance(it, dict):
            raise ShowError(f"{w}: {{file, name, role?, checks?}}.")
        _keys(it, w, {"file", "name", "role", "checks"}, {"file", "name"})
        f = it["file"].strip() if isinstance(it["file"], str) else ""
        if not (FILE_ID.match(f) or (FILE_NAME.match(f) and not f.startswith("/") and ".." not in f.split("/"))):
            raise ShowError(f"{w}.file: one of the lab's HTML files, by its id (m_…) or its name (snake-3.html); never a URL.")
        checks = []
        for k, x in enumerate(_list(it.get("checks") if it.get("checks") is not None else [], f"{w}.checks", 0, VOTE.CHECKS_MAX)):
            if not isinstance(x, dict) or not isinstance(x.get("ok"), bool):
                raise ShowError(f"{w}.checks[{k}]: {{name, ok}} (ok true or false; name what was checked, like loads or keys move it).")
            _keys(x, f"{w}.checks[{k}]", {"name", "ok"}, {"name", "ok"})
            checks.append({"name": _text(x["name"], f"{w}.checks[{k}].name", 40), "ok": x["ok"]})
        items.append({"file": f, "name": _text(it["name"], f"{w}.name", LABEL_MAX),
                      "role": _text(it.get("role"), f"{w}.role", LABEL_MAX, required=False), "checks": checks})
    if len(VOTE.models(items)) < 2:
        raise ShowError(f"{where}.items: pages from at least two models (different names); a model's samples share its name.")
    return {"type": "vote", "question": _text(b["question"], f"{where}.question", TEXT_MAX), "items": items}


def block(b, i: int) -> dict:
    where = f"blocks[{i}]"
    if not isinstance(b, dict) or b.get("type") not in TYPES:
        raise ShowError(f"{where}: type is one of {', '.join(TYPES)}.")
    t = b["type"]
    if t == "choices":
        _keys(b, where, {"type", "prompt", "options"}, {"options"})
        opts = []
        for j, o in enumerate(_list(b["options"], f"{where}.options", *OPTIONS)):
            w = f"{where}.options[{j}]"
            if isinstance(o, str):
                o = {"label": o}
            if not isinstance(o, dict):
                raise ShowError(f"{w}: {{label, reply, action}}.")
            _keys(o, w, {"label", "reply", "action", "primary"}, {"label"})
            x = {"label": _text(o["label"], f"{w}.label", LABEL_MAX)}
            if o.get("reply") is not None:
                x["reply"] = _text(o["reply"], f"{w}.reply", TEXT_MAX)
            if o.get("action") is not None:
                x["action"] = action(o["action"], f"{w}.action")
            if o.get("primary"):
                x["primary"] = True
            opts.append(x)
        if len({o["label"].lower() for o in opts}) != len(opts):
            raise ShowError(f"{where}.options: each label once.")
        if sum(1 for o in opts if o.get("primary")) > 1:
            raise ShowError(f"{where}.options: at most one primary.")
        return {"type": t, "prompt": _text(b.get("prompt"), f"{where}.prompt", TEXT_MAX, required=False), "options": opts}
    if t == "checklist":
        _keys(b, where, {"type", "title", "items"}, {"items"})
        items = []
        for j, it in enumerate(_list(b["items"], f"{where}.items", 1, ITEMS_MAX)):
            if isinstance(it, str):
                it = {"text": it}
            if not isinstance(it, dict):
                raise ShowError(f"{where}.items[{j}]: {{text, done}}.")
            _keys(it, f"{where}.items[{j}]", {"text", "done"}, {"text"})
            items.append({"text": _text(it["text"], f"{where}.items[{j}].text", TITLE_MAX * 2), "done": bool(it.get("done"))})
        return {"type": t, "title": _text(b.get("title"), f"{where}.title", TITLE_MAX, required=False), "items": items}
    if t == "table":
        _keys(b, where, {"type", "title", "columns", "rows"}, {"columns", "rows"})
        cols = [_text(c, f"{where}.columns[{j}]", LABEL_MAX) for j, c in enumerate(_list(b["columns"], f"{where}.columns", 1, COLS_MAX))]
        rows = []
        for j, r in enumerate(_list(b["rows"], f"{where}.rows", 1, ROWS_MAX)):
            if not isinstance(r, list) or len(r) != len(cols):
                raise ShowError(f"{where}.rows[{j}]: a list of {len(cols)} values, one per column.")
            rows.append([_cell(v, f"{where}.rows[{j}][{k}]") for k, v in enumerate(r)])
        return {"type": t, "title": _text(b.get("title"), f"{where}.title", TITLE_MAX, required=False), "columns": cols, "rows": rows}
    if t == "compare":
        _keys(b, where, {"type", "title", "left", "right"}, {"left", "right"})
        sides = {}
        for side in ("left", "right"):
            s = b[side]
            if not isinstance(s, dict):
                raise ShowError(f"{where}.{side}: {{title, items}}.")
            _keys(s, f"{where}.{side}", {"title", "items"}, {"title", "items"})
            sides[side] = {"title": _text(s["title"], f"{where}.{side}.title", LABEL_MAX),
                           "items": [_text(x, f"{where}.{side}.items[{j}]", TITLE_MAX * 2)
                                     for j, x in enumerate(_list(s["items"], f"{where}.{side}.items", 1, SIDE_MAX))]}
        return {"type": t, "title": _text(b.get("title"), f"{where}.title", TITLE_MAX, required=False), **sides}
    if t == "metric":
        _keys(b, where, {"type", "label", "value", "unit", "delta", "delta_label", "better"}, {"label", "value"})
        v = b["value"]
        value = _num(v, f"{where}.value") if isinstance(v, (int, float)) and not isinstance(v, bool) else _text(v, f"{where}.value", 24)
        better = b.get("better")
        if better not in (None, "up", "down"):
            raise ShowError(f"{where}.better: up or down (which way is good).")
        return {"type": t, "label": _text(b["label"], f"{where}.label", LABEL_MAX), "value": value,
                "unit": _text(b.get("unit"), f"{where}.unit", 12, required=False),
                "delta": None if b.get("delta") is None else _num(b["delta"], f"{where}.delta"),
                "delta_label": _text(b.get("delta_label"), f"{where}.delta_label", LABEL_MAX, required=False), "better": better}
    if t == "chart":
        _keys(b, where, {"type", "kind", "title", "x_label", "y_label", "series", "baseline", "better"}, {"kind", "series"})
        if b["kind"] not in CHART_KINDS:
            raise ShowError(f"{where}.kind: strip, bar or line (a grid of numbers is type heatmap; points on a plane, type scatter).")
        series, total = [], 0
        for j, s in enumerate(_list(b["series"], f"{where}.series", 1, SERIES_MAX)):
            w = f"{where}.series[{j}]"
            if not isinstance(s, dict):
                raise ShowError(f"{w}: {{name, points}}.")
            _keys(s, w, {"name", "points"}, {"points"})
            pts = []
            for k, p in enumerate(_list(s["points"], f"{w}.points", 1, POINTS_MAX)):
                if isinstance(p, (int, float)) and not isinstance(p, bool):
                    p = [k, p]                               # a bare number: its place is its x
                if not isinstance(p, list) or len(p) != 2:
                    raise ShowError(f"{w}.points[{k}]: [x, y] (or just y).")
                x = p[0] if isinstance(p[0], (int, float)) and not isinstance(p[0], bool) else _text(p[0], f"{w}.points[{k}][0]", LABEL_MAX)
                if isinstance(x, (int, float)):
                    _num(x, f"{w}.points[{k}][0]")
                pts.append([x, _num(p[1], f"{w}.points[{k}][1]")])
            total += len(pts)
            series.append({"name": _text(s.get("name"), f"{w}.name", LABEL_MAX, required=False), "points": pts})
        if total > POINTS_MAX * 2:
            raise ShowError(f"{where}.series: at most {POINTS_MAX * 2} points in all.")
        if b["kind"] == "line" and any(isinstance(p[0], str) for s in series for p in s["points"]):
            raise ShowError(f"{where}: a line chart's x values are numbers.")
        out = {"type": t, "kind": b["kind"], "title": _text(b.get("title"), f"{where}.title", TITLE_MAX, required=False),
               "x_label": _text(b.get("x_label"), f"{where}.x_label", LABEL_MAX, required=False),
               "y_label": _text(b.get("y_label"), f"{where}.y_label", LABEL_MAX, required=False), "series": series}
        if b.get("baseline") is not None:
            base = _text(b["baseline"], f"{where}.baseline", LABEL_MAX)
            if base not in {str(p[0]) for s in series for p in s["points"]}:
                raise ShowError(f"{where}.baseline: one of the chart's names (its x values), the one the others are measured against.")
            out["baseline"] = base
        if b.get("better") is not None:
            if b["better"] not in ("lower", "higher"):
                raise ShowError(f"{where}.better: lower or higher (which way is good).")
            out["better"] = b["better"]
        return out
    if t == "picture":
        _keys(b, where, {"type", "file", "title", "caption"}, {"file", "title"})
        f = b["file"].strip() if isinstance(b["file"], str) else ""
        if not (FILE_ID.match(f) or (FILE_NAME.match(f) and not f.startswith("/") and ".." not in f.split("/"))):
            raise ShowError(f"{where}.file: one of the lab's files, by its id (m_…) or its name (layer6.png); never a URL.")
        return {"type": t, "file": f, "title": _text(b["title"], f"{where}.title", TITLE_MAX),
                "caption": _text(b.get("caption"), f"{where}.caption", TEXT_MAX, required=False)}
    if t == "drawing":
        return drawing(b, where)
    if t == "heatmap":
        return heatmap(b, where)
    if t == "vote":
        return vote(b, where)
    if t == "scatter":
        return scatter(b, where)
    if t == "callout":
        _keys(b, where, {"type", "tone", "text"}, {"text"})
        tone = b.get("tone") or "note"
        if tone not in ("note", "warning"):
            raise ShowError(f"{where}.tone: note or warning.")
        return {"type": t, "tone": tone, "text": _text(b["text"], f"{where}.text", TEXT_MAX)}
    _keys(b, where, {"type", "label", "to"}, {"label", "to"})          # link
    return {"type": t, "label": _text(b["label"], f"{where}.label", TITLE_MAX), "to": target(b["to"], f"{where}.to")}


def validate(blocks) -> list:
    """The blocks as stored, or ShowError saying what's wrong, in words an agent can fix."""
    if isinstance(blocks, str):
        try:
            blocks = json.loads(blocks)
        except ValueError:
            raise ShowError("blocks: a list of blocks, as JSON.") from None
    out = [block(b, i) for i, b in enumerate(_list(blocks, "blocks", 1, BLOCKS_MAX))]
    choices = [b for b in out if b["type"] == "choices"]
    if len(choices) > 1:
        raise ShowError("blocks: one choices block per show (one decision at a time).")
    if any(b["type"] == "callout" and b["tone"] == "warning" for b in out):
        options = choices[0]["options"] if choices else []
        if len(options) != 2 or not options[0].get("primary"):
            raise ShowError("blocks: a warning needs a choices block with exactly two options. Put the recommendation "
                            "first (primary: true) and the alternative second. Use a note if the person has nothing to do.")
    if sum(b["type"] == "vote" for b in out) > 1:
        raise ShowError("blocks: one vote per show. Show again for another question.")
    if sum(b["type"] == "drawing" for b in out) > 1:
        raise ShowError("blocks: one drawing per show. Show again for another, or put both in one drawing.")
    if len(json.dumps([{k: v for k, v in b.items() if k != "html"} for b in out]).encode()) > JSON_MAX:     # a drawing's html is a file
        raise ShowError(f"blocks: too big ({JSON_MAX // 1000} KB at most). Show less, or put the rest in a file.")
    return out


# ------------------------------------------------------------------ the hub's own charts of a run's numbers
# A run's METRIC lines, as the hub recorded them (hypotheses.record_metrics), drawn on its cell with no agent's help: one
# small chart per metric, the idea's declared metric first. Each is an ordinary chart block, checked by block() like any
# an agent sends, so the app and the shared page draw it as they draw one (showChart, readonly.show_chart).
RUN_CHARTS = 4                           # charts on one run's cell; the rest of its numbers stay in its table
RUN_FLAT = 8                             # metrics that never changed, each one line with its number (no chart), past those
RUN_ARMS = 24                            # arms (columns) in one chart (chartform.CATS_MAX): past this the run's table is the form
SHOW_RESULTS = ("When a result is numbers, show them with `show` (a chart, a table or a metric) instead of listing them in "
                "prose, and keep `result` the answer in words. The hub already charts each run's METRIC lines on its cell, so "
                "show what those don't: runs side by side, a summary.")


def _label(v, n: int = 24) -> str:
    v = str(v)
    return v if len(v) <= n else v[:n - 1] + "…"


def _readable(k) -> str:
    """An arm's name as a person reads it on a chart: own_full -> own full (the name stays the name, only its joins go)."""
    t = " ".join(re.sub(r"_+", " ", str(k)).split())
    return t or str(k)


def _labels(keys: list, n: int = LABEL_MAX) -> dict:
    """A short label for each key, no two alike: a chart's columns are its labels, so two arms that start the same (or an
    arm named like a missing one) must not fall into one column."""
    out, used = {}, set()
    for k in keys:
        w = _readable(k) if k is not None else "no arm"
        t, i = _label(w, n), 1
        while t in used:
            i += 1
            t = _label(w, n - len(str(i)) - 1) + f" {i}"
        used.add(t)
        out[k] = t
    return out


def run_charts(rows: list, test: Optional[dict] = None, cap: int = RUN_CHARTS) -> list:
    """The charts of one run's numbers, at most `cap` drawn ones plus RUN_FLAT that are one number each: rows are {name,
    value, seed, arm, group?} in the order printed. The first value per (arm, seed, group) stands, each read as the gates
    read it (hypotheses.seed_key, group_key). Arms with seeds: a strip, one column per arm and a dot per seed (the declared
    test's baseline, then its arm, first); one arm with its seeds is one column. Else a line in the order printed. One
    value alone is no chart, and neither are more arms than a chart shows whole: the run's table has them. Each block
    carries its metric and its form (chartform.pick): a metric that printed the same number every time is one line. A
    strip's series carries each point's own seed (`seeds`, with its recording when it has one), so a table pairs real
    seeds; past POINTS_MAX, `cut` says which values were drawn, and flatness is still judged on all of them."""
    from .chartform import pick
    from .hypotheses import group_key, seed_key
    arm_of = lambda m: " ".join(str(m.get("arm") or "").split()) or None
    by = {}
    for m in rows or []:
        if m.get("name") and isinstance(m.get("value"), (int, float)) and not isinstance(m.get("value"), bool):
            by.setdefault(m["name"], []).append(m)
    names = list(by)
    if test and test.get("metric") in by:
        names.remove(test["metric"])
        names.insert(0, test["metric"])
    out, drawn, flat = [], 0, 0
    for name in names:
        if drawn >= cap and flat >= RUN_FLAT:
            break
        seen, ms = set(), []
        for m in by[name]:
            sk = seed_key(m.get("seed"))
            k = (arm_of(m), sk, group_key(m.get("group")))
            if sk is not None and k in seen:
                continue
            seen.add(k)
            g = group_key(m.get("group"))
            ms.append({**m, "arm": arm_of(m), "seed": sk, "who": None if sk is None else sk + (f" · {g}" if g else "")})
        if len(ms) < 2:
            continue
        declared = bool(test and test.get("metric") == name)
        arms = list(dict.fromkeys(m["arm"] for m in ms))
        if declared:
            first = [a for a in (test.get("baseline"), test.get("arm")) if a in arms]
            arms = first + [a for a in arms if a not in first]
        seeds = [m["seed"] for m in ms]
        cut, who = [], None                    # who: each point's own seed (and recording), so a table pairs real seeds
        if len(arms) > RUN_ARMS:
            continue                           # more versions than a chart shows whole: the run's table is the form
        if len(arms) > 1:
            each, names_ = POINTS_MAX // len(arms), _labels(arms)
            pts, who = [], []
            for a in arms:
                mine = [m for m in ms if m["arm"] == a]
                if len(mine) > each and f"the first {each} values per version" not in cut:
                    cut.append(f"the first {each} values per version")
                pts += [[names_[a], m["value"]] for m in mine[:each]]
                who += [m["who"] for m in mine[:each]]
            b = {"type": "chart", "kind": "strip", "x_label": "version", "series": [{"points": pts}]}
            if declared and test.get("baseline") is not None and test["baseline"] in names_:     # a bar isn't a version on the chart     # drawn against the declared baseline, which way is better said
                b["baseline"], b["better"] = names_[test["baseline"]], "higher" if test.get("higher", True) else "lower"
        elif None not in seeds and len(set(seeds)) == len(seeds):
            col = _label(_readable(arms[0]), 30) if arms[0] else "every seed"
            b = {"type": "chart", "kind": "strip", "x_label": "version" if arms[0] else None,
                 "series": [{"points": [[col, m["value"]] for m in ms[:POINTS_MAX]]}]}
            who = [m["who"] for m in ms[:POINTS_MAX]]
            if len(ms) > POINTS_MAX:
                cut.append(f"the first {POINTS_MAX} of {len(ms)} seeds")
        else:
            if len(ms) > POINTS_MAX:
                cut.append(f"the first {POINTS_MAX} of {len(ms)} values")
            b = {"type": "chart", "kind": "line", "x_label": "in the order printed" + (f" · {_label(_readable(arms[0]), 24)}" if arms[0] else ""),
                 "series": [{"points": [[i + 1, m["value"]] for i, m in enumerate(ms[:POINTS_MAX])]}]}
        b["title"] = _label(_readable(name), 80) + ((", higher is better" if test.get("higher", True) else ", lower is better") if declared else "")
        try:
            blk = block(b, 0)
        except ShowError:                      # a name or a number a chart can't carry: the table still has it
            continue
        if who and None not in who:
            blk["series"][0]["seeds"] = who
        if cut:                                # said under every form, the one-number line too
            blk["cut"] = "Drawn from " + ", ".join(cut) + "."
        blk["metric"] = name
        blk["form"] = pick(blk, every=[m["value"] for m in ms])     # one number only when every value is the same, drawn or not
        one = blk["form"]["rule"] == "flat"
        if one and flat < RUN_FLAT:
            flat += 1
        elif not one and drawn < cap:
            drawn += 1
        else:
            continue
        out.append(blk)
    return out


def public(blocks: list) -> list:
    """What the shared read-only page draws: the blocks that need no click."""
    return [b for b in blocks if b["type"] not in INTERACTIVE]


class ChooseIn(BaseModel):
    option: int = Field(ge=0, lt=OPTIONS[1])


class Show:
    def __init__(self, hub):
        """hub: store, now, labs, tasks, talk, lab_changed; experiments and ideas for the allowlisted actions."""
        self.hub = hub
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)

    # ------------------------------------------------------------ an agent shows
    def show(self, me: str, n: int, blocks, question: Optional[str] = None, blocking: bool = False, runs: bool = False) -> dict:
        """Attach blocks to the agent's own open task. With a choices block, the person is asked (talk.ask): its prompt
        (or `question`) is the question and its labels the answers to tap."""
        hub = self.hub
        out = validate(blocks)
        with hub.store.ro() as c:
            r = c.execute("SELECT * FROM lab_tasks WHERE id=?", (int(n),)).fetchone()
            if not r or r["owner"] != me or r["status"] not in ("waiting", "working"):
                raise ShowError(f"Task {n} isn't an open task of yours: show inside the task you're working on.")
            lab = hub.labs.row(c, r["lab"])
            if c.execute("SELECT COUNT(*) FROM task_shows WHERE task=?", (r["id"],)).fetchone()[0] >= SHOWS_MAX:
                raise ShowError(f"This task has shown {SHOWS_MAX} times already: finish it, and say the rest in its result.")
            for b in out:                        # an action's target is this lab's: a run proposed here, an idea drafted here
                for o in b.get("options") or []:
                    a = o.get("action") or {}
                    run = a.get("kind") == "approve_run" and c.execute(
                        "SELECT status FROM experiments WHERE id=? AND thread=?", (a["ref"], lab["thread"])).fetchone()
                    if a.get("kind") == "approve_run" and not run:
                        raise ShowError(f"No run {a['ref']} in this lab: propose it first (run_experiment), then show its Approve button.")
                    if run and run["status"] != "proposed":  # a button that could never start anything: it would hang in Needs you
                        raise ShowError(f"Run {a['ref']} is {run['status']}, not waiting for an OK, so a button can't start it. "
                                        "To run it again, propose the new run (run_experiment) and show the button for that run's id.")
                    if a.get("kind") == "lock_idea" and not (c.execute("SELECT 1 FROM sqlite_master WHERE name='idea_drafts'").fetchone() and c.execute(
                            "SELECT 1 FROM idea_drafts WHERE id=? AND lab=?", (a["ref"], lab["id"])).fetchone()):
                        raise ShowError(f"No drafted idea {a['ref']} in this lab.")
            for b in out:                        # a picture is one of this lab's own files, and an image
                if b["type"] == "picture":
                    b.update(self.picture(c, lab, b["file"]))
                if b["type"] == "vote":
                    votes = getattr(hub, "votes", None)
                    if votes is None:
                        raise ShowError("This hub can't hold votes.")
                    try:
                        for it in b["items"]:
                            it.update(votes.page_file(c, lab, it["file"]))
                    except VOTE.VoteError as e:
                        raise ShowError(str(e)) from None
                if b["type"] == "drawing" and b["run"] and not self.run_here(c, lab, b["run"]):
                    raise ShowError(f"drawing.run: no run {b['run']} in this notebook. Name the run whose numbers the drawing "
                                    "shows (experiment_status lists a run's id).")
        for b in out:                            # a drawing's code becomes a lab file: the block keeps a pointer
            if b["type"] == "drawing":
                b.update(self.keep_drawing(me, lab, int(n), b.pop("html"), b["title"]))
        named = []                               # a vote keeps its names on the hub: the block holds a pointer
        for k, b in enumerate(out):
            if b["type"] == "vote":
                flat = lambda x: re.sub(r"[^a-z0-9]", "", x.casefold())
                named = [it["file_name"] for it in b["items"] if len(flat(it["name"])) >= 3 and flat(it["name"]) in flat(it["file_name"])]
                out[k] = hub.votes.create(me, lab, int(n), b["question"],
                                          [{kk: it[kk] for kk in ("file", "name", "role", "checks")} for it in b["items"]])
        ask, to, said = None, None, "Shown on your task's cell."
        choice = next((b for b in out if b["type"] == "choices"), None)
        if choice:
            q = choice["prompt"] or _text(question, "question", TEXT_MAX, required=False)
            if not q:
                raise ShowError("choices: give a prompt (the question the buttons answer).")
            choice["prompt"] = q
            x = hub.talk.ask(me, int(n), q, [o["label"] for o in choice["options"]], blocking, runs=runs)
            ask, to, said = x["ask"], x["to"], "Shown on your task's cell, with its buttons. " + x["said"]
            if choice and any(o.get("action") for o in choice["options"]):
                said += " A button's action happens only when the person presses it."
        voted = next((b for b in out if b["type"] == "vote"), None)
        if voted:
            said += (f" The notebook's people can now judge {voted['pairs']} pair{'' if voted['pairs'] == 1 else 's'} of your {voted['pages']} pages, names hidden; "
                     "the cell ranks the models as votes come in.")
            if named:
                said += (f" Careful: {', '.join(named[:3])} name{'s' if len(named) == 1 else ''} the model, and anyone who opens the "
                         "notebook's files sees it. Name the files neutrally next time (page-1.html).")
        drawn = next((b for b in out if b["type"] == "drawing"), None)
        if drawn:
            said += (f" Your drawing is the notebook's file {drawn['name']} ({max(1, round(drawn['size'] / 1000))} KB); the person "
                     "sees it run, sealed.")
        with hub.store.tx() as c:
            sid = c.execute("INSERT INTO task_shows(task,lab,by,at,blocks,ask) VALUES (?,?,?,?,?,?)",
                            (int(n), lab["id"], me, hub.now(), json.dumps(out), ask)).lastrowid
            c.execute("UPDATE lab_tasks SET touched=? WHERE id=?", (hub.now(), int(n)))
            hub.lab_changed(c, lab["thread"])
        return {"show": sid, "ask": ask, "to": to, "blocking": bool(choice and x["blocking"]), "said": said}

    @staticmethod
    def run_here(c, lab, ref: str) -> bool:
        if ref.startswith("ex_"):
            return bool(c.execute("SELECT 1 FROM experiments WHERE id=? AND thread=?", (ref, lab["thread"])).fetchone())
        return bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='code_runs'").fetchone() and c.execute(
            "SELECT 1 FROM code_runs WHERE id=? AND lab=?", (int(ref.split(":", 1)[1]), lab["id"])).fetchone())

    def keep_drawing(self, me: str, lab, n: int, code: str, title: str) -> dict:
        """The drawing's HTML as one of the lab's files (drawing-<title>.html: the same title again is its next version),
        known to the hub as a drawing so its sealed page may be served."""
        files = getattr(self.hub, "files", None)
        if files is None:
            raise ShowError("This hub can't keep drawings.")
        try:
            files.room_for(len(code.encode("utf-8")))
            m = files.from_text(me, DRAWING.slug(title), code)
        except Exception as e:
            raise ShowError(f"drawing: the hub couldn't keep it ({str(e)[:200]}).") from None
        with self.hub.store.tx() as c:
            self.hub.labs.attach(c, lab["id"], me, [m["id"]], task=n)
            c.execute("INSERT OR REPLACE INTO show_drawings(file,lab,task,by,at) VALUES (?,?,?,?,?)",
                      (m["id"], lab["id"], n, me, self.hub.now()))
        return {"file": m["id"], "name": m["name"], "size": len(code.encode("utf-8"))}

    def drawing_src(self, mid: str, scope: Optional[str] = None) -> Optional[str]:
        """Where a frame opens the drawing: a signed link to its sealed page. The same all day (it ends a week on, at a
        day's turn), so the app's frame isn't loaded again on every read."""
        files = getattr(self.hub, "files", None)
        if files is None:
            return None
        until = (int(self.hub.now() // 86400) + 8) * 86400
        return files.link(mid, scope=scope, until=until) + "/drawing"

    def picture(self, c, lab, ref: str) -> dict:
        """A picture block's file: one of this lab's files (by id, or the newest by that name), not removed, whose bytes
        are a PNG, JPEG, GIF or WebP. What the app needs to draw it: its id and name, the run that made it, and when."""
        from .files import sniff
        q = ("SELECT f.file, f.run, f.at, m.name, m.status, m.artifact, m.revoked FROM lab_files f JOIN media m ON m.id=f.file"
             " WHERE f.lab=? AND {} ORDER BY f.at DESC, f.id DESC LIMIT 1")
        if FILE_ID.match(ref):
            r = c.execute(q.format("f.file=?"), (lab["id"], ref)).fetchone()
        else:
            r = None
            for name in dict.fromkeys((ref, ref.rsplit("/", 1)[-1])):       # out/layer6.png: a run keeps layer6.png
                r = r or c.execute(q.format("m.name=? AND m.revoked IS NULL"), (lab["id"], name)).fetchone()
        if not r or r["revoked"]:
            raise ShowError(f"picture: no file {ref[:80]!r} in this lab. Save it under out/ in a run (it becomes a lab "
                            "file when the run ends), then show it by its name or id (lab_files lists them).")
        if r["status"] == "failed":
            raise ShowError(f"picture: the hub couldn't read {r['name'] or r['file']}. Save it as PNG or JPEG.")
        path = self.hub.files.blob(r["artifact"]) if getattr(self.hub, "files", None) else None
        mime = sniff(path)["mime"] if path else None
        if path and os.path.getsize(path) > PICTURE_MAX:          # every viewer downloads it: a figure, not a raw image
            raise ShowError(f"picture: {r['name'] or r['file']} is over {PICTURE_MAX // 1_000_000} MB. Save a smaller "
                            "figure (matplotlib: savefig('out/name.png', dpi=100)).")
        if mime not in PICTURE_TYPES:
            raise ShowError(f"picture: {r['name'] or r['file']} isn't a picture the app can draw (PNG, JPEG, GIF or WebP). "
                            "Save the figure as PNG (matplotlib: savefig('out/name.png')).")
        return {"file": r["file"], "name": r["name"] or r["file"], "run": r["run"], "at": r["at"]}

    # ------------------------------------------------------------ reading: on the task's cell
    def for_tasks(self, c, ids, public_only: bool = False) -> dict:
        """task id -> its shows, oldest first: {id, at, by, blocks, ask, open, chosen}. Only the tasks asked for, so a
        caller that hides a task (a blind step) hides its blocks with it."""
        ids = [int(i) for i in ids]
        if not ids or not c.execute("SELECT 1 FROM sqlite_master WHERE name='task_shows'").fetchone():
            return {}
        out: dict = {}
        q = ",".join("?" * len(ids))
        rows = c.execute(f"SELECT s.*, n.closed AS ask_closed FROM task_shows s LEFT JOIN task_notes n ON n.id=s.ask"
                         f" WHERE s.task IN ({q}) ORDER BY s.id", ids).fetchall()
        for r in rows:
            blocks = json.loads(r["blocks"])
            if public_only:
                blocks = public(blocks)
                if not blocks:
                    continue
            else:
                for b in blocks:
                    if b["type"] == "drawing":
                        b["src"] = self.drawing_src(b["file"])
            out.setdefault(r["task"], []).append({
                "id": r["id"], "at": r["at"], "by": r["by"], "blocks": blocks,
                **({} if public_only else {"ask": r["ask"], "open": bool(r["ask"]) and r["ask_closed"] is None, "chosen": r["chosen"],
                                           "chosen_by": r["chosen_by"]})})
        return out

    def text(self, blocks: list) -> str:
        """The blocks in words, for an agent reading the task back (its own results, a checker's view)."""
        lines = []
        for b in blocks:
            t = b["type"]
            if t == "choices":
                lines.append(f"Choices: {b['prompt']} [" + " | ".join(o["label"] for o in b["options"]) + "]")
            elif t == "checklist":
                lines.append((b["title"] or "Checklist") + ": " + "; ".join(("[x] " if i["done"] else "[ ] ") + i["text"] for i in b["items"]))
            elif t == "table":
                lines.append((b["title"] or "Table") + ": " + " | ".join(b["columns"]) + " / " + " / ".join(
                    " | ".join("" if v is None else str(v) for v in r) for r in b["rows"][:5]) + (" …" if len(b["rows"]) > 5 else ""))
            elif t == "compare":
                lines.append(f"{b['left']['title']} vs {b['right']['title']}")
            elif t == "metric":
                lines.append(f"{b['label']}: {b['value']}{b['unit'] or ''}" + (f" ({b['delta']:+g} {b['delta_label'] or ''})".rstrip() if b["delta"] is not None else ""))
            elif t == "chart":
                lines.append(f"Chart ({b['kind']}): {b['title'] or ', '.join(s['name'] or 'series' for s in b['series'])}")
            elif t == "picture":
                lines.append(f"Picture: {b['title']} (the lab's file {b.get('name') or b['file']})")
            elif t == "drawing":
                lines.append(f"Drawing: {b['title']} (sealed HTML, {max(1, round(b.get('size', 0) / 1000))} KB, the lab's file "
                             f"{b.get('name') or b['file']}; " + ("a sketch, no run's numbers)" if b.get("sketch") else f"numbers from {b['run']})"))
            elif t == "vote":
                lines.append(f"Vote: {b['question']} ({b['pages']} pages from {b['models']} models, {b['pairs']} pairs; people pick "
                             "the better of two in the cell, names hidden)")
            elif t == "heatmap":
                lines.append(f"Heatmap: {b['title'] or 'grid'}, {len(b['rows'])} rows x {len(b['values'][0])} columns" + (" (two grids)" if b["pair"] else ""))
            elif t == "scatter":
                lines.append(f"Scatter: {b['title'] or 'points'}, {len(b['points'])} points" + (" (paired)" if "x2" in b["points"][0] else "")
                             + (f", with a {b['before']['label']} view" if b["before"] else ""))
            elif t == "callout":
                lines.append(("Warning: " if b["tone"] == "warning" else "Note: ") + b["text"])
            else:
                lines.append(f"Link: {b['label']}")
        return "\n".join(lines)

    # ------------------------------------------------------------ a person presses a choice
    def choose(self, me: dict, sid: int, option: int) -> dict:
        """The person pressed option `option`: its action first (as that person, under the rules that already hold),
        then its words go back to the task as the answer to the question the choices asked."""
        hub = self.hub
        if me.get("role") != "human":
            raise ShowError("A choice is a person's to make.")
        with hub.store.ro() as c:
            s = c.execute("SELECT * FROM task_shows WHERE id=?", (int(sid),)).fetchone()
            if not s or not s["ask"]:
                raise ShowError("No choice to make here.")
            hub.labs.find(c, me["handle"], s["lab"])            # a lab this person can see, or it says no
            q = c.execute("SELECT * FROM task_notes WHERE id=?", (s["ask"],)).fetchone()
        choice = next((b for b in json.loads(s["blocks"]) if b["type"] == "choices"), None)
        if not choice or not 0 <= option < len(choice["options"]):
            raise ShowError("That option isn't there.")
        if not q or q["closed"] is not None:
            raise ShowError("This was answered already, or its task ended.")
        o = choice["options"][option]
        a, did = o.get("action") or {}, None
        if a.get("kind") == "approve_run":                       # the existing approval, as this person: only who may approve can
            from .experiments import ExperimentError
            try:
                hub.experiments.approve(me, a["ref"], None, answering=s["ask"])
            except ExperimentError as e:
                raise ShowError(str(e)) from None
            did = "approved the run"
        elif a.get("kind") == "lock_idea":
            ideas = getattr(hub, "ideas", None)
            if not ideas:
                raise ShowError("This hub can't lock ideas.")
            try:
                ideas.lock(me["handle"], a["ref"])
            except Exception as e:
                if type(e).__name__ in ("DraftError", "HypothesisError", "LabError"):
                    raise ShowError(str(e)) from None
                raise
            did = "locked the idea"
        words = o.get("reply") or o["label"]
        x = hub.talk.reply(me["handle"], s["task"], words, ask=s["ask"])
        with hub.store.tx() as c:
            c.execute("UPDATE task_shows SET chosen=?, chosen_by=? WHERE id=?", (option, me["handle"], s["id"]))
        return {**x, "option": option, "label": o["label"], "action": a.get("kind"), "did": did or x.get("did"),
                "then": a.get("kind") if a.get("kind") in ("run_overnight", "open_cell") else None, "ref": a.get("ref")}


def mount(app, hub, show: Show) -> None:
    auth = hub.auth
    from fastapi import Response

    @app.get("/m/{token}/drawing", include_in_schema=False)
    def drawing_page(token: str, request: Request, theme: Optional[str] = None, view: Optional[str] = None):
        """A drawing's sealed page, by a signed link (the frame can't send a key): its own origin, nothing in or out
        (drawing.CSP). view=code: its code as plain text; view=file: the code as a download."""
        files = getattr(show.hub, "files", None)
        try:
            r = files.open_link(token) if files else None
        except (LookupError, ValueError):
            r = None
        except TimeoutError:
            raise HTTPException(410, "This link has expired. Open the notebook again.") from None
        with show.hub.store.ro() as c:
            known = r is not None and c.execute("SELECT 1 FROM show_drawings WHERE file=?", (r["id"],)).fetchone()
        path = files.blob(r["artifact"]) if known else None
        if not path:
            raise HTTPException(404, "not found")
        with open(path, "rb") as f:
            code = f.read(DRAWING.DRAWING_MAX + 1).decode("utf-8", "replace")
        if view in ("code", "file"):
            name = (r["name"] or "drawing.html").replace('"', "")
            return Response(code, media_type="text/plain; charset=utf-8", headers={**DRAWING.HEADERS, "Content-Disposition":
                            f'{"attachment" if view == "file" else "inline"}; filename="{name}"'})
        if request.headers.get("sec-fetch-dest") == "document" or view == "full":
            # opened on its own (a new tab, a copied link): framed by a page of the hub's, whose frame-src 'self' holds it
            # where it is, as the app and the shared page do. Only a frame gets the drawing itself
            with show.hub.store.ro() as c:
                t = c.execute("SELECT blocks FROM task_shows WHERE task=(SELECT task FROM show_drawings WHERE file=?)"
                              " ORDER BY id DESC", (r["id"],)).fetchall()
            title = next((b.get("title") for x in t for b in json.loads(x["blocks"]) if b.get("file") == r["id"]), None)
            src = f"/m/{token}/drawing" + (f"?theme={theme}" if theme in ("light", "dark") else "")
            return Response(DRAWING.full_page(title or r["name"], src), media_type="text/html; charset=utf-8", headers=DRAWING.FULL_HEADERS)
        return Response(DRAWING.page(code, theme), media_type="text/html; charset=utf-8", headers=DRAWING.HEADERS)

    @app.post("/shows/{sid}/choose")
    def choose(sid: int, body: ChooseIn, me: dict = Depends(auth)):
        """A person pressed one of an agent's buttons: its action (if any, from the allowlist, as this person) and its words
        back to the task as the answer."""
        if me["role"] == "admin":
            raise HTTPException(403, "use your own key")
        try:
            return show.choose(me, sid, body.option)
        except ShowError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:
            if type(e).__name__ in ("TalkError", "TaskError", "LabError"):
                raise HTTPException(400, str(e)) from None
            raise
