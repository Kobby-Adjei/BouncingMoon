"""The notebook: a lab's work as cells in the order it happened, in one read.

The web app shows a lab as a research notebook. Each cell is something the record already holds, never something
written for the screen: a paper someone opened, a task an agent did (its result and the quotes the hub checked), an idea
with the test locked before any result, each piece of code that ran with its own output, the hub's verdict worked out
from the METRIC lines, a second opinion, a prior-work search, a night's run. This module only reads, and only joins
what labs.py, tasks.py, hypotheses.py, sandbox.py, experiments.py, campaigns.py and papers.py already keep.

    GET /labs/{id}/notebook[?hidden=1][&full=1]  ->  {lab, me, people, ideas, hidden, cells}

Text cells are a member's own notes (cells.py). A code cell edited after it ran is a new run that names the one it
replaces. Its versions stay where the work started: the chain sits at its first version's place in time, so a verdict
taken on the first run still has that run above it. The cell is the newest version that has run (a proposed, queued or
running one hasn't yet), and every other version rides along in `versions`, oldest first, each with its `version`
number (each stays in the record and still counts as it did); with none run yet, the newest is the cell. A cell someone
hid (cells.py) is left out unless asked for with ?hidden=1, when it comes marked `hidden`; `hidden` at the top level
lists them either way, with who hid each. Hiding a version of a code cell hides that version only: the cell is picked
from the versions still in view, and a run that replaces a hidden one leaves the hidden one hidden. Code is cut at TEXT_MAX (`code_clipped` says so); ?full=1
gives every cell's whole code, for editing it as a new version and for exporting.

During a blind step ("Search alone") a researcher's notebook leaves out the others' tasks in it, and the code and runs
they made, exactly as the lab's briefing and its search do (labs.blind_hidden); the lab's head sees everything.

The numbers under a verdict (each arm's mean and standard deviation, Welch's t and its degrees of freedom, the 95%
interval of the difference) are worked out here from exactly the rows the code gate counted, with the gate's own
arithmetic (hypotheses.welch, hypotheses.t_upper), so the plot and the table can't disagree with the verdict.
"""
from __future__ import annotations

import json
import math
import statistics
from typing import Optional

from fastapi import Depends, HTTPException

WEAK_MAX = 8                 # sentences a paper's cell shows: the flagged ones first
TEXT_MAX = 12_000            # of one result, one output, one piece of code
OPEN = ("waiting", "working")


def _clip(s: Optional[str], n: int = TEXT_MAX) -> str:
    s = s or ""
    return s if len(s) <= n else s[:n] + "\n…"


def _tail(s: Optional[str], n: int = TEXT_MAX) -> str:
    s = s or ""
    return s if len(s) <= n else "…\n" + s[-n:]


def _t_crit(df: float, p: float = 0.025) -> Optional[float]:
    """The t that leaves p in the upper tail, by bisection on the gate's own t distribution."""
    from .hypotheses import t_upper
    lo, hi = 0.0, 1000.0
    try:
        for _ in range(80):
            mid = (lo + hi) / 2
            if t_upper(mid, df) > p:
                lo = mid
            else:
                hi = mid
    except (ValueError, OverflowError, ZeroDivisionError):
        return None
    return (lo + hi) / 2


def stats(test: Optional[dict]) -> Optional[dict]:
    """What the verdict cell prints, from the rows the code gate counted: per arm n, mean and sd; the difference
    (arm minus baseline) with Welch's t, its degrees of freedom and a 95% interval. None before any number is in."""
    from .hypotheses import welch
    if not test or not test.get("rows"):
        return None
    arm, base = test["arm"], test["baseline"]
    vals = {a: [r["value"] for r in test["rows"] if r["arm"] == a] for a in (arm, base)}
    arms = {}
    for a, v in vals.items():
        try:
            arms[a] = {"n": len(v), "mean": statistics.fmean(v) if v else None, "sd": statistics.stdev(v) if len(v) > 1 else None}
        except (statistics.StatisticsError, OverflowError, ValueError):
            arms[a] = {"n": len(v), "mean": None, "sd": None}
    out = {"arms": arms, "diff": None, "t": None, "df": None, "ci": None}
    if arms[arm]["mean"] is None or arms[base]["mean"] is None:
        return out
    diff = arms[arm]["mean"] - arms[base]["mean"]
    out["diff"] = diff if math.isfinite(diff) else None
    w = welch(vals[arm], vals[base])
    if w and not w.get("flat") and out["diff"] is not None:
        out["t"], out["df"] = w["t"], w["df"]
        try:
            se = math.sqrt(arms[arm]["sd"] ** 2 / arms[arm]["n"] + arms[base]["sd"] ** 2 / arms[base]["n"])
            k = _t_crit(w["df"])
            if k is not None and math.isfinite(se):
                out["ci"] = [diff - k * se, diff + k * se]
        except (TypeError, ValueError, OverflowError):
            pass
    return out


def build(hub, me: dict, lab_id: str, show_hidden: bool = False, full: bool = False, public: bool = False) -> dict:
    """hub: store, labs, tasks, hypotheses, provenance, experiments, nights, papers, cells (any of the last six may be
    missing). show_hidden: include the cells someone hid, marked. full: each code cell's whole code, uncut. public: the
    notebook as its shared read-only link shows it (me is its head): in a blind step, nobody's work in that step yet."""
    name = me["handle"]
    viewer = "\0" if public else name                   # who the blind step is blind for: on a shared page, everyone
    code_of = lambda code: {"code": (code or "") if full else _clip(code), "code_clipped": not full and len(code or "") > TEXT_MAX}
    hy, prov, tk = getattr(hub, "hypotheses", None), getattr(hub, "provenance", None), hub.tasks
    cells, ideas, paper_ids = [], [], []
    with hub.store.ro() as c:
        c.execute("BEGIN")                               # one snapshot: tasks, runs and verdicts agree with each other
        r = hub.labs.find(c, name, lab_id)
        lab = hub.labs.out(c, r, name)
        has = lambda t: bool(c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone())
        from .providers import describe, known_company
        agents = {a["handle"]: a for a in c.execute("SELECT * FROM agents")}
        boss = next((a["handle"] for a in agents.values() if "owner" in a.keys() and a["owner"]), None)
        person_of = lambda h: None if h not in agents else h if agents[h]["role"] == "human" else (agents[h]["person"] or boss)
        from .providers import twins
        twin = twins(agents.values(), lambda a: a["person"] or boss)
        people = {}
        for m in lab["members"]:
            a = agents.get(m["handle"])
            cfg = json.loads(a["hosted"]) if a and "hosted" in a.keys() and a["hosted"] else None
            people[m["handle"]] = {"handle": m["handle"], "role": m["role"], "person": m["person"], "provider": a["provider"] if a else None,
                                   "company": known_company(c, m["handle"]) if a and not m["person"] else None,
                                   "model": cfg.get("label") if cfg else None,
                                   "helper": (a["listener_app"] if a and "listener_app" in a.keys() and not cfg else None) or None,
                                   "runs": m["runs"], "listening": m["listening"], "active": m["active"], "working": False,
                                   "name": a["display_name"] if a and "display_name" in a.keys() else None,
                                   "color": a["color"] if a and "color" in a.keys() else None,
                                   "kind_label": describe(a, m["listening"], m["handle"] in twin)["kind_label"] if a else None}

        # a blind step: the others' work in it waits until the step ends, as in the lab's briefing and its search (the head
        # sees the whole lab: they run it and aren't one of the researchers searching alone)
        hidden = set() if lab["head"] == viewer else hub.labs.blind_hidden(c, lab, viewer)["tasks"]

        # ---- tasks: what agents were asked and what they found; checks are second opinions; sign-offs wait for the head
        rows = c.execute("SELECT * FROM lab_tasks WHERE lab=? AND status!='dropped' ORDER BY id", (r["id"],)).fetchall() if has("lab_tasks") else []
        rows = [t for t in rows if t["id"] not in hidden]
        by_id = {t["id"]: t for t in rows}
        col = lambda t, k: t[k] if k in t.keys() else None
        idea_of = lambda t: col(t, "hypothesis") or (col(by_id[t["checks"]], "hypothesis") if t["checks"] in by_id else None)
        asks = {}                                        # idea -> open prior-work searches; paper -> open source questions
        for t in rows:
            if t["status"] in OPEN and t["owner"] in people:
                people[t["owner"]]["working"] = people[t["owner"]]["working"] or t["status"] == "working"
            purpose = col(t, "purpose")
            if purpose in ("prior_work", "source_says"):
                if t["status"] in OPEN:
                    ref = (t["what"] or "").split(":", 1)[0].split()[-1] if purpose == "prior_work" else \
                        next((w.rstrip(",") for w in (t["what"] or "").split() if w.startswith("pa_")), "")
                    asks.setdefault(ref, []).append({"task": t["id"], "owner": t["owner"], "status": t["status"], "created": t["created"]})
                continue                                 # typed answers: they show on the idea's novelty cell, or the paper's
            if t["kind"] == "signoff":
                if t["status"] in OPEN and t["step"] == lab["step"]:
                    nxt = lab["steps"][lab["step"] + 1]["name"] if lab["step"] + 1 < len(lab["steps"]) else None
                    cells.append({"kind": "signoff", "id": f"s{t['id']}", "time": t["created"], "by": t["giver"], "task": t["id"],
                                  "what": _clip(t["what"], 4000), "step": lab["step"], "step_name": lab["current"]["name"] if lab["current"] else "",
                                  "next": nxt, "yours": t["owner"] == name})
                continue
            if col(t, "run") and people.get(t["owner"], {}).get("person"):
                continue                                 # "read your run's output", given to a person: the output is right there in its cell
            o = tk.out(c, t)
            base = {"id": f"t{t['id']}", "task": t["id"], "time": t["created"], "by": t["owner"], "giver": t["giver"], "what": _clip(t["what"], 4000),
                    "status": t["status"], "result": _clip(t["result"]), "started": t["started"], "finished": t["finished"],
                    "seconds": round(t["finished"] - (t["started"] or t["created"])) if t["finished"] else None,
                    "doing": o.get("doing"), "progress": _tail(o.get("progress"), 2000) if t["status"] == "working" else None,
                    "quiet": o["quiet"], "reach": o["reach"], "cost": o.get("cost") or 0, "idea": idea_of(t), "purpose": purpose,
                    "step": t["step"]}
            if t["kind"] == "check":
                cells.append({**base, "kind": "check", "of": t["checks"], "verdict": t["verdict"],
                              "of_by": by_id[t["checks"]]["owner"] if t["checks"] in by_id else None})
                continue
            claims = []
            if prov and has("claims"):
                for x in prov.of_task(c, t["id"]):
                    ev = x["evidence"]
                    bad = c.execute("SELECT retracted FROM evidence WHERE id=?", (ev["id"],)).fetchone() if ev else None
                    claims.append({"text": x["text"], "kind": x["kind"], "status": x["status"], "status_words": x["status_words"],
                                   "quote": x["quote"], "checks": [{"by": k["by"], "verdict": k["verdict"]} for k in x["checks"]],
                                   "source": {"title": ev["title"], "url": ev["url"], "ref": ev["ref"], "kind": ev["kind"],
                                              "abstract_only": ev["abstract_only"], "retracted": bool(bad and bad["retracted"])} if ev else None})
            cells.append({**base, "kind": "task", "finding": col(t, "finding"), "claims": claims,
                          "checks": [{"task": k["id"], "by": k["owner"], "status": k["status"], "verdict": k["verdict"]} for k in o["checked_by"]]})

        # ---- code an agent ran in the lab's cloud machine: the code, and the output the hub itself saw
        if has("code_runs"):
            for x in c.execute("SELECT * FROM code_runs WHERE lab=? ORDER BY id", (r["id"],)):
                if x["task"] in hidden:
                    continue
                last = c.execute("SELECT status, same, exit_code, seconds, by FROM code_reruns WHERE run=? ORDER BY id DESC LIMIT 1", (x["id"],)).fetchone()
                t = by_id.get(x["task"])
                cells.append({"kind": "run", "id": f"r{x['id']}", "run": x["id"], "ref": f"code_run:{x['id']}", "time": x["created"], "by": x["by"],
                              "task": x["task"], "idea": idea_of(t) if t else None, "check": bool(t and t["kind"] == "check"),
                              **code_of(x["code"]), "stdout": _tail(x["stdout"]), "stderr": _tail(x["stderr"], 3000),
                              "exit_code": x["exit_code"], "seconds": x["seconds"], "rerun": dict(last) if last else None,
                              "can_rerun": bool(json.loads(x["manifest"] or "{}").get("box")) if "manifest" in x.keys() else False})

        # ---- runs that wait for an OK (or ran after one), on the lab's machine
        from .modelcalls import summary as calls_summary     # a run's model calls, in one line (modelcalls.py)
        if has("experiments"):
            linked = {}                                  # a person's own run, done to test an idea
            if has("hypothesis_runs"):
                linked = {u["run"]: u["hypothesis"] for u in c.execute(
                    "SELECT h.run, h.hypothesis FROM hypothesis_runs h JOIN experiments x ON x.id=h.run WHERE x.thread=? AND h.task IS NULL",
                    (r["thread"],))}
            for x in c.execute("SELECT * FROM experiments WHERE thread=? ORDER BY created", (r["thread"],)):
                e = hub.experiments.out(x, full=True)
                if e["task"] in hidden:
                    continue
                t = by_id.get(e["task"]) if e["task"] else None
                cells.append({"kind": "experiment", "id": e["id"], "ref": e["id"], "time": e["created"], "by": e["proposed_by"], "title": e["title"],
                              "why": e["why"], **code_of(e["code"]), "log": _tail(e["log"]), "status": e["status"], "minutes": e["minutes"],
                              "seconds": e["seconds"], "runner": e["runner"], "error": e["error"], "exit_code": e["exit_code"],
                              "approved_by": e["approved_by"], "network": e["network"], "gpu": e["gpu"], "preset": e["preset_label"],
                              "filename": e["filename"], "task": e["task"], "idea": idea_of(t) if t else linked.get(e["id"]),
                              "stop_requested": e["stop_requested"], "replaces": e.get("replaces"),
                              **({"models": e["model_labels"], "model_cap": e["model_cap"], "model_calls": calls_summary(c, e["id"])}
                                 if e.get("models") else {})})

        # ---- ideas: the claim, its test and when it was locked, the checks, novelty
        if hy and has("hypotheses"):
            for n, x in enumerate(c.execute("SELECT * FROM hypotheses WHERE lab=? ORDER BY created, rowid", (r["id"],)).fetchall(), 1):
                o = hy.out(c, x)
                test = (o["gates"].get("code") or {}).get("test")
                declared = x["declared_at"] if "declared_at" in x.keys() else None
                o.update({"n": n, "label": f"H{n}", "declared_at": declared, "decided_why": x["decided_why"] if "decided_why" in x.keys() else None,
                          "stats": stats(test)})
                ideas.append(o)
                cells.append({"kind": "idea", "id": o["id"], "idea": o["id"], "time": x["created"], "by": x["by"]})
                refs = sorted({u["run"] for u in (test or {}).get("rows") or [] if u.get("run")})      # the runs its verdict was taken on
                counted = [m["created"] for m in c.execute(f"SELECT created FROM metrics WHERE lab=? AND run IN ({','.join('?' * len(refs))})",
                                                           [r["id"]] + refs)] if refs else []
                if counted or o["decided_by"] or o["status"] in ("survived", "falsified", "inconclusive"):
                    cells.append({"kind": "verdict", "id": f"v_{o['id']}", "idea": o["id"], "by": None,
                                  "time": max(counted) if counted else x["updated"]})
                answers = o["novelty"]["answers"]
                pending = asks.get(o["id"], [])
                if answers or pending:
                    cells.append({"kind": "novelty", "id": f"n_{o['id']}", "idea": o["id"], "pending": pending,
                                  "by": answers[-1]["by"] if answers else pending[-1]["owner"],
                                  "time": answers[-1]["created"] if answers else pending[-1]["created"]})
        # ---- the lab's conversation from before the notebook: read-only, in one cell, only when there was one
        said = hub.labs.old_discussion(c, lab, viewer)
        if said:
            cells.append({"kind": "discussion", "id": "discussion", "time": said[0]["time"], "by": None, "messages": said})
        if has("papers"):
            paper_ids = [p["id"] for p in c.execute("SELECT id FROM papers WHERE lab=? ORDER BY created", (r["id"],))]
        # ---- text cells: the members' own notes
        cl = getattr(hub, "cells", None)
        if cl and has("lab_notes"):
            for x in cl.notes_of(c, lab, viewer):
                cells.append({"kind": "note", "id": x["id"], "time": x["created"], "by": x["by"], "text": x["text"], "updated": x["updated"]})
        hid_rows = cl.hidden_of(c, r["id"]) if cl and has("lab_hidden") else {}
        mine = lambda x: bool(x.get("by")) and (x["by"] == name or person_of(x["by"]) == name) or x.get("giver") == name

    # ---- papers someone opened: the sentences worth a look (a source retracted, a source that doesn't say it, a mark)
    papers = getattr(hub, "papers", None)
    for pid in paper_ids if papers else []:
        try:
            p = papers.get(name, pid)
        except Exception:
            continue
        rank = lambda cl: (cl["state"] != "flagged", not cl["says"], not cl["marks"], cl["n"])
        weak = [cl for cl in sorted(p["claims"], key=rank) if cl["state"] == "flagged" or cl["says"] or cl["marks"]][:WEAK_MAX]
        cells.append({"kind": "paper", "id": p["id"], "time": p["created"], "by": p["by"], "arxiv": p["arxiv"], "title": p["title"],
                      "source": p["source"], "version": p["version"], "counts": p["counts"], "sources": p["sources"], "work": p["work"],
                      "digging": p["digging"], "dig_note": p["dig_note"], "sentences": len(p["claims"]), "weak": weak,
                      "pending": asks.get(p["id"], [])})

    # ---- nights: the limits set, where it stands, what the morning found
    nights = getattr(hub, "nights", None)
    for k in (nights.of_lab(name, lab["id"]) if nights else []):
        cells.append({"kind": "night", "id": k["id"], "time": k["started"], "by": k["head"], **{x: k[x] for x in (
            "status", "started", "ends", "finished", "stop_reason", "round", "rounds", "per_round", "lease", "spent", "cloud_used",
            "gpu_used", "proposing", "tested", "counts", "hypotheses")}})

    order = {"discussion": -1, "paper": 0, "task": 1, "idea": 2, "run": 3, "experiment": 3, "verdict": 4, "check": 5, "novelty": 6, "night": 7, "signoff": 8}
    cells.sort(key=lambda x: (x["time"] or 0, order.get(x["kind"], 9)))
    for x in cells:
        x["mine"] = mine(x)
        if hid_rows.get(x["id"]):
            x["hidden"] = hid_rows[x["id"]]
    seen = {x["id"]: x["kind"] for x in cells}       # every cell this person sees, each version of a code cell included
    shown = []
    for x in versions(cells):
        if x["kind"] in ("run", "experiment") and x.get("versions"):
            # hiding a version hides that version only: the cell is picked from the versions left in view, the rest ride with it
            chain = x.pop("versions") + [x]
            if not show_hidden:
                chain = [v for v in chain if not v.get("hidden")]
            if not chain:
                continue
            x = next((v for v in reversed(chain) if ran(v)), chain[-1])
            x.pop("versions", None)
            if len(chain) > 1:
                x["versions"] = [v for v in chain if v is not x]
        elif x.get("hidden") and not show_hidden:
            continue
        shown.append(x)
    return {"lab": lab, "hidden": [{"cell": k, "kind": seen[k], **v} for k, v in hid_rows.items() if k in seen], "cells": shown,
            "me": {"handle": name, "head": lab["head"] == name, "member": any(m["handle"] == name for m in lab["members"]),
                   "person": me.get("role") == "human"},
            "people": people, "ideas": ideas}


def ran(x: dict) -> bool:
    """Has this version of a code cell run? Code an agent ran has; a run that waits for an OK, is queued or is running now
    hasn't yet, and neither has one stopped or declined before it started."""
    if x["kind"] == "run":
        return True
    return x.get("status") in ("done", "failed", "timed_out", "stopped") and x.get("seconds") is not None


def versions(cells: list) -> list:
    """An edited code cell is a chain of runs, each naming the one it replaces. The chain goes where its first version
    is (the work stays where it started), held by its newest version with the earlier ones (oldest first) in
    `versions`, and each one's number in the chain as `version`. build() then picks which version is the cell."""
    code = {x["ref"]: x for x in cells if x["kind"] in ("run", "experiment")}
    later = {x["replaces"]: x["ref"] for x in code.values() if x.get("replaces") in code}
    used, at_root = set(), {}
    for x in cells:
        if x["kind"] not in ("run", "experiment") or (x["ref"] in later and later[x["ref"]] in code):
            continue                                     # not code, or an earlier version: it rides with the newest
        chain, at = [], x.get("replaces")
        while at in code and at not in used:
            used.add(at)
            chain.append(code[at])
            at = code[at].get("replaces")
        if chain:
            x["versions"] = list(reversed(chain))
            for i, v in enumerate(x["versions"], 1):
                v["version"] = i
            x["version"] = len(chain) + 1
            at_root[id(x["versions"][0])] = x
    out = []
    for x in cells:
        if x["kind"] not in ("run", "experiment"):
            out.append(x)
        elif id(x) in at_root:
            out.append(at_root[id(x)])                   # the chain, where its first version is
        elif not x.get("versions") and not (x["ref"] in later and later[x["ref"]] in code) and x["ref"] not in used:
            out.append(x)                                # code with no other version
    return out


def every(cells: list):
    """Each cell, and each earlier version riding under a code cell."""
    for x in cells:
        yield x
        yield from x.get("versions") or ()


def parts(app):
    """What build reads, from app.state (each part is set there as the hub builds it)."""
    from types import SimpleNamespace
    s = app.state
    return SimpleNamespace(store=s.store, labs=s.labs, tasks=s.tasks, **{k: getattr(s, k, None) for k in (
        "hypotheses", "provenance", "experiments", "nights", "papers", "cells")})


def mount(app, auth) -> None:
    """Reads the hub's parts from app.state (set as each is built), so mounting takes one line."""

    @app.get("/labs/{lab_id}/notebook")
    def notebook(lab_id: str, hidden: int = 0, full: int = 0, me: dict = Depends(auth)):
        if me["role"] == "admin":
            raise HTTPException(403, "use your own key")
        try:
            return build(parts(app), me, lab_id, show_hidden=bool(hidden), full=bool(full))
        except Exception as e:
            if type(e).__name__ == "LabError":
                raise HTTPException(400, str(e)) from None
            raise
