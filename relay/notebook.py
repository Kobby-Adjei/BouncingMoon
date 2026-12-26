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

Every cell names its `step` (notebook.step_of), so the contents and the page group the work by step. A task that is the
lead's own housekeeping (tasks.CHORES: handing a step's work out, pulling it together) comes marked `chore`: the app folds
those into one line per step.

During a blind step ("Search alone") a researcher's notebook leaves out the others' tasks in it, and the code and runs
they made, exactly as the lab's briefing and its search do (labs.blind_hidden); the lab's head sees everything.

The numbers under a verdict (each arm's mean and standard deviation, Welch's t and its degrees of freedom, the 95%
interval of the difference) are worked out here from exactly the rows the code gate counted, with the gate's own
arithmetic (hypotheses.welch, hypotheses.t_upper), so the plot and the table can't disagree with the verdict.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import re
import statistics
import time
from typing import Optional

from fastapi import Depends, HTTPException, Request, Response

from .tasks import CHORES, plain_ask

WEAK_MAX = 8                 # sentences a paper's cell shows: the flagged ones first
QUOTE_SHOWN = 600            # characters of a claim's quote a cell shows (a passage runs to 3,000; "In source" shows it all)
TEXT_MAX = 12_000            # of one result, one output, one piece of code
OPEN = ("waiting", "working")
SLOW_READ_MS = 1000          # a notebook read this slow says where its time went, in the hub's log
ZIP_MIN = 1400               # bytes of a read worth packing with gzip
LEAN_KEEP = 150              # the newest cells a list read sends whole; older settled ones go lean (lean())
LEAN = ("code", "stdout", "stderr", "log", "result", "what", "claims", "report", "words", "narration", "charts")   # what a lean cell leaves out
HEAD = 120                   # characters of a lean cell's code, log, result and ask kept: their first line
SETTLED = {"run": None, "datacheck": None, "experiment": ("done", "failed", "timed_out", "stopped", "declined"), "task": ("done",),
           "check": ("done",)}


def subagents_of(raw) -> list:
    """A task's subagents as the helper recorded them (Claude Code's own record of each): [{what, model, finished}]."""
    try:
        v = json.loads(raw) if raw else []
    except ValueError:
        return []
    return [{"what": str(x.get("what") or "")[:200], "model": x.get("model"), "finished": x.get("finished") is True}
            for x in v if isinstance(x, dict) and x.get("what")] if isinstance(v, list) else []


def subagents_words(subs) -> Optional[str]:
    """The line under a task that used subagents (the app's subagentsWords says the same)."""
    if not subs:
        return None
    return (f"Used {len(subs)} subagent{'' if len(subs) == 1 else 's'}: "
            + " · ".join(x["what"] + ("" if x.get("finished") else " (didn't finish)") for x in subs))


def _clip(s: Optional[str], n: int = TEXT_MAX) -> str:
    s = s or ""
    return s if len(s) <= n else s[:n] + "\n…"


SIGN_RX = re.compile(r"\bsign(?:ed)?[- ]?off\b", re.I)      # a result that asks for, or talks of, the step's sign-off
DONE_RX = r"(?:is\s+)?(?:now\s+)?(?:done|finished|complete|over|wrapped up)"
RESULT_LINE = re.compile(r"^[^\S\n]*(?:METRIC|SUMMARY|RESULT)\b.*$", re.M | re.I)


def _kept(s: Optional[str], n: int = TEXT_MAX) -> Optional[str]:
    """A long printout's own result lines (METRIC, SUMMARY, RESULT), when the tail the cell carries would lose some: the
    app shows a run's numbers from these, never from what it printed besides."""
    s = s or ""
    if len(s) <= n:
        return None
    lines = RESULT_LINE.findall(s[:-n])
    return "\n".join(lines)[:n] if lines else None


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
    from .hypotheses import one_sample, welch
    if not test or not test.get("rows"):
        return None
    arm, base, bar = test["arm"], test.get("baseline"), test.get("bar")
    vals = {a: [r["value"] for r in test["rows"] if r["arm"] == a] for a in ((arm,) if bar is not None else (arm, base))}
    arms = {}
    for a, v in vals.items():
        try:
            arms[a] = {"n": len(v), "mean": statistics.fmean(v) if v else None, "sd": statistics.stdev(v) if len(v) > 1 else None}
        except (statistics.StatisticsError, OverflowError, ValueError):
            arms[a] = {"n": len(v), "mean": None, "sd": None}
    out = {"arms": arms, "diff": None, "t": None, "df": None, "ci": None}
    if bar is not None:                              # a fixed bar: the arm's mean minus the bar, a one-sample t and its interval
        out["bar"] = bar
        if arms[arm]["mean"] is None:
            return out
        diff = arms[arm]["mean"] - bar
        out["diff"] = diff if math.isfinite(diff) else None
        w = one_sample(vals[arm], bar)
        if w and not w.get("flat") and out["diff"] is not None:
            out["t"], out["df"] = w["t"], w["df"]
            try:
                se = arms[arm]["sd"] / math.sqrt(arms[arm]["n"])
                k = _t_crit(w["df"])
                if k is not None and math.isfinite(se):
                    out["ci"] = [diff - k * se, diff + k * se]
            except (TypeError, ValueError, OverflowError, ZeroDivisionError):
                pass
        return out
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


def honest_where(say: str, lab: dict) -> str:
    """The lead's update as the person reads it: a sentence calling the step the notebook is still on done goes (Dec 20:
    "debate done. The plan is sound…" while Debate still ran), and each line starts with a capital. Another step's "done"
    stays: the update may be about the one just left."""
    cur = (lab.get("current") or {}).get("name") or ""
    lines = []
    for ln in (say or "").split("\n"):
        if cur:
            ln = re.sub(rf"^(\s*(?:[\w ]+:\s*)?)(?:the\s+)?{re.escape(cur)}(?:\s+step)?\s+{DONE_RX}\s*[.!;:,]\s*", r"\1", ln, flags=re.I)
        m = re.match(r"^(\s*(?:[-*•]\s+)?)([a-z])", ln)
        lines.append(m.group(1) + m.group(2).upper() + ln[m.end():] if m else ln)
    return "\n".join(lines)


FOLLOW_DEPTH = 5             # hand-offs and runs followed from a task to where its results went


def _first_line(text: str, n: int = 300) -> str:
    """The first line of a result that says something: no heading marks, no bold, cut at n characters."""
    for line in (text or "").splitlines():
        s = line.strip().lstrip("#>*-• ").replace("**", "").strip()
        if len(s) >= 3:
            return s if len(s) <= n else s[:n].rstrip() + "…"
    return ""


class Followed:
    """Where a task's work ended up: the runs it started (experiments.task, code_runs.task), the tasks it handed on
    (from_task) or was moved to (moved_to), and the tasks that read those runs (lab_tasks.run, task_waits), followed a
    few levels deep. The latest finished task on that chain with a real result (done, said something, and not the
    reading of a run that failed) is where its results went. One lab's rows are read once, on first use."""

    def __init__(self, c, lab_id: str, hidden=()):
        self.c, self.lab, self.hidden, self.ready = c, lab_id, set(hidden), False

    def _load(self):
        c, lab = self.c, self.lab
        has = {t["name"] for t in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}.__contains__
        cols = {x["name"] for x in c.execute("PRAGMA table_info(lab_tasks)")}
        pick = ", ".join(k if k in cols else f"NULL AS {k}" for k in ("from_task", "moved_to", "run", "purpose"))
        self.tasks = {t["id"]: t for t in c.execute(
            f"SELECT id, owner, kind, status, result, finished, created, {pick} FROM lab_tasks WHERE lab=?", (lab,))}
        self.kids, self.readers, self.runs, self.run_state, self.read = {}, {}, {}, {}, {}
        for t in self.tasks.values():
            if t["from_task"]:
                self.kids.setdefault(t["from_task"], []).append(t["id"])
            if t["run"]:
                self.readers.setdefault(t["run"], []).append(t["id"])
                self.read.setdefault(t["id"], set()).add(t["run"])
        if has("task_waits"):
            for w in c.execute("SELECT w.task, w.run FROM task_waits w JOIN lab_tasks t ON t.id=w.task WHERE t.lab=?", (lab,)):
                if w["task"] not in self.readers.setdefault(w["run"], []):
                    self.readers[w["run"]].append(w["task"])
                self.read.setdefault(w["task"], set()).add(w["run"])     # every run it read, not only the first
        if has("experiments"):
            th = c.execute("SELECT thread FROM labs WHERE id=?", (lab,)).fetchone()
            for x in c.execute("SELECT id, task, status, exit_code FROM experiments WHERE thread=? AND task IS NOT NULL",
                               (th["thread"] if th else -1,)):
                self.runs.setdefault(x["task"], []).append(x["id"])
                self.run_state[x["id"]] = "failed" if x["status"] in ("failed", "timed_out") or (
                    x["status"] == "done" and x["exit_code"] not in (None, 0)) else "ok" if x["status"] == "done" else x["status"]
        if has("code_runs"):
            for x in c.execute("SELECT id, task, exit_code FROM code_runs WHERE lab=? AND task IS NOT NULL", (lab,)):
                rid = f"code_run:{x['id']}"
                self.runs.setdefault(x["task"], []).append(rid)
                self.run_state[rid] = "ok" if x["exit_code"] == 0 else "failed"
        self.ready = True

    def chain(self, n: int) -> tuple:
        """(tasks, runs) reached from task n, n itself left out, in the order they were found."""
        if not self.ready:
            self._load()
        seen, runs, front = {n}, [], [n]
        for _ in range(FOLLOW_DEPTH):
            nxt = []
            for k in front:
                t = self.tasks.get(k)
                if not t:
                    continue
                step = list(self.kids.get(k, ()))
                if t["moved_to"]:
                    step.append(t["moved_to"])
                for r in self.runs.get(k, ()):
                    if r not in runs:
                        runs.append(r)
                    step += self.readers.get(r, ())
                for m in step:
                    if m not in seen and m in self.tasks:
                        seen.add(m)
                        nxt.append(m)
            front = nxt
            if not front:
                break
        seen.discard(n)
        return [self.tasks[k] for k in sorted(seen)], runs

    def where(self, n: int) -> Optional[dict]:
        """Where task n's results went: {cell, task, line, by, at, failed}, or None when its work didn't go on elsewhere."""
        if not self.ready:
            self._load()
        t0 = self.tasks.get(n)
        if not t0 or not t0["finished"]:
            return None
        tasks, runs = self.chain(n)
        real = [t for t in tasks if t["status"] == "done" and t["kind"] not in ("check", "signoff") and not t["purpose"]
                and t["id"] not in self.hidden and (t["finished"] or 0) > t0["finished"] and _first_line(t["result"])
                and not any(self.run_state.get(r) != "ok" for r in self.read.get(t["id"], ()))]
        if not real:
            return None
        end = max(real, key=lambda t: (t["finished"], t["id"]))
        failed = sum(1 for r in runs if self.run_state.get(r) == "failed")
        return {"cell": f"t{end['id']}", "task": end["id"], "line": _first_line(end["result"]), "by": end["owner"],
                "at": end["finished"], "failed": failed, "runs": len(runs)}


def held_by_autopilot(c, lab_id: str, eid: str):
    """Why autopilot left a waiting run for the head (its latest word on it in the activity), or None."""
    r = c.execute("SELECT text FROM lab_events WHERE lab=? AND ref=? AND text LIKE 'Autopilot left %' ORDER BY at DESC LIMIT 1", (lab_id, eid)).fetchone()
    return r["text"].split(": ", 1)[1] if r and ": " in r["text"] else None


def build(hub, me: dict, lab_id: str, show_hidden: bool = False, full: bool = False, public: bool = False,
          whole_output: bool = False, timing: Optional[dict] = None) -> dict:
    """hub: store, labs, tasks, hypotheses, provenance, experiments, nights, papers, cells (any of the last six may be
    missing). show_hidden: include the cells someone hid, marked. full: each code cell's whole code, uncut. public: the
    notebook as its shared read-only link shows it (me is its head): in a blind step, nobody's work in that step yet.
    whole_output: include the saved task results, logs, and run details for the ZIP export. timing: filled with the
    milliseconds each part of the read took (the route sends them as Server-Timing)."""
    clock = [time.perf_counter()]

    def tick(part: str) -> None:
        now = time.perf_counter()
        if timing is not None:
            timing[part] = timing.get(part, 0.0) + (now - clock[0]) * 1000
        clock[0] = now
    name = me["handle"]
    viewer = "\0" if public else name                   # who the blind step is blind for: on a shared page, everyone
    code_of = lambda code: {"code": (code or "") if full else _clip(code), "code_clipped": not full and len(code or "") > TEXT_MAX}
    output = lambda text, limit=TEXT_MAX: (text or "") if whole_output else _tail(text, limit)
    hy, prov, tk = getattr(hub, "hypotheses", None), getattr(hub, "provenance", None), hub.tasks
    cells, ideas, paper_ids = [], [], []
    with hub.store.ro() as c:
        c.execute("BEGIN")                               # one snapshot: tasks, runs and verdicts agree with each other
        r = hub.labs.find(c, name, lab_id)
        lab = hub.labs.out(c, r, name)
        cm = getattr(hub, "comments", None)
        comments = cm.summary(c, r["id"]) if cm and not public else None      # in this snapshot: no connection of its own
        # trim fields the notebook never reads (and runtime.last_seen, a clock that would redraw an idle notebook)
        for m in lab.get("members") or ():
            m.pop("task_time", None)
        if isinstance(lab.get("runtime"), dict):
            for k in ("last_seen", "arch", "docker", "queued"):
                lab["runtime"].pop(k, None)
        tables = {t["name"] for t in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        has = tables.__contains__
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

        tick("lab")
        from .hypotheses import relock               # ideas whose locked test is older than the plan: said on the idea and the sign-off
        stale = relock(c, r) if hy and has("hypotheses") and not public else {}
        # ---- tasks: what agents were asked and what they found; checks are second opinions; sign-offs wait for the head
        rows = c.execute("SELECT * FROM lab_tasks WHERE lab=? AND status!='dropped' ORDER BY id", (r["id"],)).fetchall() if has("lab_tasks") else []
        rows = [t for t in rows if t["id"] not in hidden]
        by_id = {t["id"]: t for t in rows}
        # each sign-off step the head signed off: when and by whom. The cell that asked for it says so once it's given
        # (Dec 20: "ready for your sign-off" stayed on a plan signed off long before)
        signed = {t["step"]: {"by": t["owner"], "at": t["finished"]} for t in rows if t["kind"] == "signoff" and t["status"] == "done"
                  and t["step"] < lab["step"] and 0 <= t["step"] < len(lab["steps"]) and lab["steps"][t["step"]].get("signoff")}
        talk = getattr(hub, "talk", None)
        said_on = talk.threads(c, r["id"]) if talk and not public and has("task_notes") else {}   # replies, questions, answers
        sh = getattr(hub, "show", None)                  # what agents showed on their tasks: only on the tasks shown here
        shows = sh.for_tasks(c, list(by_id), public_only=public) if sh else {}
        if said_on and not public:                     # a question whose buttons' runs and ideas were all decided since:
            from .talk import settled_asks              # it folds on its cell and leaves Needs you (one without such buttons waits)
            gone = settled_asks(c, list(by_id))
            for x in (x for th in said_on.values() for x in th if x.get("kind") == "ask" and x["id"] in gone):
                x["settled"] = gone[x["id"]]
            for x in (x for ss in shows.values() for x in ss if x.get("ask") in gone):
                x["settled"] = gone[x["ask"]]
            # a question that only asks to start a run waiting for an OK: Needs you shows the run's approval, with its words
            ids = [x["id"] for th in said_on.values() for x in th if x.get("kind") == "ask" and x.get("open") and not x.get("settled")]
            runs = {q["id"]: e for q in (c.execute(f"SELECT * FROM task_notes WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()
                                         if ids else []) for e in [talk.run_ask_of(c, q)] if e}
            for x in (x for th in said_on.values() for x in th if x.get("kind") == "ask" and x["id"] in runs):
                x["for_run"] = runs[x["id"]]
        asked_last = {}                                  # agent -> when it last finished work ending in an ask, answered or not
        if not public:                                   # (sent back since, it is still the newer ask: the agent is on it)
            from .talk import closing_ask as _ends_asking
            for t in rows:
                if t["kind"] not in ("check", "signoff") and t["finished"] and _ends_asking(t["result"] or ""):
                    asked_last[t["owner"]] = max(asked_last.get(t["owner"], 0), t["finished"])
        col = lambda t, k: t[k] if k in t.keys() else None
        idea_of = lambda t: col(t, "hypothesis") or (col(by_id[t["checks"]], "hypothesis") if t["checks"] in by_id else None)
        # what a run's numbers count toward, as the gate reads them (hypotheses.gates, test_rows): the idea its own task
        # tests, or one it was linked to before it ran (no task); only an idea with a locked test, and not a run that
        # started before the test was locked. Not idea_of: a check's runs don't count toward the idea of the work it checks.
        # A run cell's idea, pilot and explore marks come from this too, so they say what the app's "Counts toward" line
        # says (app.js countsLine)
        locked = {h["id"]: h["declared_at"] for h in c.execute(
            "SELECT id, declared_at FROM hypotheses WHERE lab=? AND metric IS NOT NULL AND declared_at IS NOT NULL AND status!='withdrawn'",
            (r["id"],))} if has("hypotheses") else {}
        before = {}
        if locked and has("hypothesis_runs"):
            for u in c.execute("SELECT u.run, u.hypothesis FROM hypotheses h JOIN hypothesis_runs u ON u.hypothesis=h.id "
                               "WHERE h.lab=? AND u.task IS NULL ORDER BY u.rowid", (r["id"],)):
                before.setdefault(u["run"], []).append(u["hypothesis"])

        def counts_of(ref, t, created=None, started=None):
            if not locked:
                return []
            own = col(t, "hypothesis") if t else None
            hs = ([own] if own else []) + [h for h in before.get(ref, []) if h != own]
            # a run that started before the test was locked could have been watched first (test_rows)
            return [h for h in hs if h in locked and not (created is not None and started is not None
                                                         and created <= locked[h] and started <= locked[h])]
        asks = {}                                        # idea -> open prior-work searches; paper -> open source questions
        pre = tk.prefetch(c, r["id"]) if hasattr(tk, "prefetch") else None      # every task's files, checks and runs, at once
        claimed = prov.of_lab(c, r["id"]) if prov and has("claims") else {}       # every task's claims, at once
        follow = None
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
            if purpose == "draft_test":
                continue                                 # drafting an idea's test: it shows on the idea being drafted (ideas.py)
            if t["kind"] == "signoff":
                if t["status"] in OPEN and t["step"] == lab["step"]:
                    nxt = lab["steps"][lab["step"] + 1]["name"] if lab["step"] + 1 < len(lab["steps"]) else None
                    # the lead's summary of the step, whole and with its lines (the task's words are one line, cut short)
                    note = c.execute("SELECT summary, by FROM lab_step_notes WHERE lab=? AND step=?", (r["id"], lab["step"])).fetchone() \
                        if has("lab_step_notes") else None
                    cells.append({"kind": "signoff", "id": f"s{t['id']}", "time": t["created"], "by": t["giver"], "task": t["id"],
                                  "what": _clip(t["what"], 4000), "step": lab["step"], "step_name": lab["current"]["name"] if lab["current"] else "",
                                  "summary": _clip(note["summary"], 6000) if note else None, "next": nxt, "yours": t["owner"] == name,
                                  "relock": sorted(set(stale.values()))})
                continue
            if col(t, "run") and people.get(t["owner"], {}).get("person"):
                continue                                 # "read your run's output", given to a person: the output is right there in its cell
            o = tk.out(c, t, pre) if pre else tk.out(c, t)
            base = {"id": f"t{t['id']}", "task": t["id"], "time": t["created"], "by": t["owner"], "giver": t["giver"], "what": _clip(t["what"], 4000),
                    "status": t["status"], "result": (t["result"] or "") if whole_output else _clip(t["result"]),
                    "started": t["started"], "finished": t["finished"],
                    "seconds": round(t["finished"] - (t["started"] or t["created"])) if t["finished"] else None,
                    "doing": o.get("doing"), "progress": _tail(o.get("progress"), 2000) if t["status"] == "working" else None,
                    "quiet": o["quiet"], "reach": o["reach"], "cost": o.get("cost") or 0, "idea": idea_of(t), "purpose": purpose,
                    "counts": counts_of(None, t) if t["kind"] == "work" else [],      # what a run it proposes would count toward, by its task alone
                    "step": t["step"], "thread": said_on.get(t["id"], []), "asking": None if public else o.get("asking"),
                    "model": o.get("model"), "model_label": o.get("model_label"), "model_mode": o.get("model_mode"),
                    "model_pick": None if public else o.get("model_pick"), "model_usual": o.get("model_usual"),
                    "shows": shows.get(t["id"], []), "chore": purpose in CHORES,
                    "hold": o.get("held") if t["status"] in OPEN else None,       # waits for the head's OK (loop.py)
                    "held_at": (t["touched"] or t["created"]) if o.get("held") and t["status"] in OPEN else None,   # since: holding it touches it
                    "stopped_by": col(t, "stopped_by") if t["status"] == "stopped" else None,   # a person's Stop (tasks.stop)
                    "stopped_at": col(t, "stopped_at") if t["status"] == "stopped" else None,
                    "on_run": hub.tasks.on_run(c, t) if t["status"] == "stuck" else None,    # stuck only on its own run
                    "signed_off": signed.get(t["step"]) if t["status"] == "done" and t["step"] in signed and t["kind"] == "work"
                    and (col(t, "advance") or SIGN_RX.search(t["result"] or "")) else None,
                    "stuck_ask": json.loads(t["stuck_ask"]) if t["status"] == "stuck" and col(t, "stuck_ask") and not public else None}
            if t["giver"] in agents and agents[t["giver"]]["role"] == "human" and plain_ask(t):
                base["talk"] = True                        # the person's own message: its cell is a conversation turn (app.js talkTurn)
            subs = subagents_of(col(t, "subagents"))
            if subs:                                       # what its Full Claude Code handed to subagents (hub.py set_subagents)
                base["subagents"] = subs
            claims = []
            for x in claimed.get(t["id"], ()):
                ev = x["evidence"]
                claims.append({"id": x["id"], "text": x["text"], "kind": x["kind"], "status": x["status"], "status_words": x["status_words"],
                               # a passage can run to 3,000 characters: the cell shows its start, "In source" the rest
                               "quote": x["quote"] if not x["quote"] or len(x["quote"]) <= QUOTE_SHOWN
                               else x["quote"][:QUOTE_SHOWN].rsplit(" ", 1)[0] + "…",
                               "checks": [{"by": k["by"], "verdict": k["verdict"]} for k in x["checks"]],
                               "source": {"title": ev["title"], "url": ev["url"], "ref": ev["ref"], "kind": ev["kind"],
                                          "abstract_only": ev["abstract_only"], "retracted": ev["retracted"], "opened": ev["opened"],
                                          "from_lab": ev.get("from_lab"), "from_lab_name": ev.get("from_lab_name")} if ev else None})
            if t["kind"] == "check":                   # a check's own quotes (what it opened to judge the work) show with its verdict
                cells.append({**base, "kind": "check", "of": t["checks"], "verdict": t["verdict"], "claims": claims,
                              "of_by": by_id[t["checks"]]["owner"] if t["checks"] in by_id else None})
                continue
            if t["status"] == "done" and not public:   # it ended asking to go ahead in words: the app draws Approve / Not yet
                from .talk import closing_ask, proposes_run, closing_settled
                ask = closing_ask(t["result"] or "")
                after = t["finished"] or 0
                answered = any(x["at"] >= after for x in said_on.get(t["id"], []))
                ran_since = lambda: has("experiments") and c.execute("SELECT 1 FROM experiments WHERE task=? AND created>=?", (t["id"], after)).fetchone()
                from .tasks import step_moved_on
                if ask and not base["shows"] and not answered and not ran_since() and not step_moved_on(c, t, lab["step"]):
                    from .talk import Talk                 # what its Approve OKs: the hand-offs it gave that wait for the head
                    handoffs = [h["id"] for h in Talk.handed_on(c, t["id"])]
                    from .talk import ask_choices
                    choices = ask_choices(ask)           # "choose one: (1) … (2) …": a button for each, not Approve
                    base["closing_ask"] = {"text": ask, "run": proposes_run(t["result"] or ""), "handoffs": handoffs,
                                           "options": [x["label"] for x in choices] + ["Not yet"] if choices else ["Approve", "Not yet"],
                                           "choices": choices}
                    # every run and hand-off it asks about was decided since (approved, declined, ran, replaced): nothing
                    # its Approve does is left, so it stays on its cell as done detail and leaves Needs you
                    gone = closing_settled(c, t, ask)
                    if gone:
                        base["closing_ask"]["settled"] = gone
            if t["status"] == "done" and any(b.get("type") == "checklist" for x in base["shows"] for b in x["blocks"]):
                follow = follow or Followed(c, r["id"], hidden)       # a plan whose work went on: where its results went
                base["results_in"] = follow.where(t["id"])
            cells.append({**base, "kind": "task", "finding": col(t, "finding"), "claims": claims,
                          "checks": [{"task": k["id"], "by": k["owner"], "status": k["status"], "verdict": k["verdict"]} for k in o["checked_by"]]})

        # an agent's newest ask is what it wants now: its older closing asks (often done another way, or asked again since)
        # stay on their own cells but leave Needs you, so a stale Approve never leads above the question it is really asking.
        # Newest of all it asked, answered or not: once the newer ask is answered, an older one doesn't come back to lead
        newest = {}
        for x in cells:
            if x.get("closing_ask") and (x["finished"] or 0) >= (newest.get(x["by"], {}).get("finished") or 0):
                newest[x["by"]] = x
        for x in cells:
            if x.get("closing_ask") and (newest.get(x["by"]) is not x or (x["finished"] or 0) < asked_last.get(x["by"], 0)):
                x["closing_ask"]["older"] = True
        tick("tasks")
        measures = lambda text: "METRIC " in (text or "")
        # ---- code an agent ran in the lab's cloud machine: the code, and the output the hub itself saw
        if has("code_runs"):
            again = {}                                   # each run's latest run-again, in one read
            for k in c.execute("SELECT run, status, same, exit_code, seconds, by, machine FROM code_reruns WHERE run IN "
                               "(SELECT id FROM code_runs WHERE lab=?) ORDER BY run, id", (r["id"],)):
                again[k["run"]] = {n: k[n] for n in ("status", "same", "exit_code", "seconds", "by", "machine")}
            # never the manifests on a normal read: each lists its sandbox's files and packages, and only the export
            # (whole_output) shows them; the runs Run again can replay are kept apart for this (code_run_boxes, sandbox.py)
            cols = "r.id, r.task, r.by, r.code, r.stdout, r.stderr, r.exit_code, r.seconds, r.created" + (", r.manifest" if whole_output else "")
            boxes = ("b.run IS NOT NULL", "LEFT JOIN code_run_boxes b ON b.run = r.id") if has("code_run_boxes") else ("0", "")
            for x in c.execute(f"SELECT {cols}, {boxes[0]} AS can_rerun FROM code_runs r {boxes[1]} WHERE r.lab=? ORDER BY r.id", (r["id"],)):
                if x["task"] in hidden:
                    continue
                last = again.get(x["id"])
                t = by_id.get(x["task"])
                cnt = counts_of(f"code_run:{x['id']}", t, created=x["created"], started=x["created"])
                counts = cnt[0] if cnt else (idea_of(t) if t else None)     # the idea it counts toward, else the one its task is about
                manifest = json.loads(x["manifest"] or "{}") if whole_output else {}
                cells.append({"kind": "run", "id": f"r{x['id']}", "run": x["id"], "ref": f"code_run:{x['id']}", "time": x["created"], "by": x["by"],
                              "task": x["task"], "idea": counts, "check": bool(t and t["kind"] == "check"), "counts": cnt,
                              "pilot": bool(not counts and measures(x["stdout"]) and not (t and t["kind"] == "check")),     # counts toward nothing, its task about no idea
                              **code_of(x["code"]), "stdout": output(x["stdout"]), "stderr": output(x["stderr"], 3000),
                              **({"kept": k} if not whole_output and (k := _kept(x["stdout"])) else {}),
                              "exit_code": x["exit_code"], "seconds": x["seconds"], "rerun": dict(last) if last else None,
                              "can_rerun": bool(x["can_rerun"]),
                              **({"packages": manifest.get("packages", []),
                                  "inputs": [{k: f.get(k) for k in ("name", "sha256")} for f in manifest.get("files", [])
                                             if isinstance(f, dict)]} if whole_output else {})})

        tick("code_runs")
        # ---- runs that wait for an OK (or ran after one), on the lab's machine
        from .modelcalls import summary as calls_summary     # a run's model calls, in one line (modelcalls.py)
        if has("experiments"):
            for x in c.execute("SELECT * FROM experiments WHERE thread=? ORDER BY created", (r["thread"],)):
                e = hub.experiments.out(x, full=True, files=False)
                if e["task"] in hidden:
                    continue
                t = by_id.get(e["task"]) if e["task"] else None
                cnt = counts_of(e["id"], t, e["created"], e.get("started"))
                counts = cnt[0] if cnt else (idea_of(t) if t else None)     # the idea it counts toward, else the one its task is about
                cells.append({"kind": "experiment", "id": e["id"], "ref": e["id"], "time": e["created"], "by": e["proposed_by"], "title": e["title"],
                              "pilot": bool(not counts and (e.get("pilot") or measures(e["code"]) or measures(e["log"]))),
                              "why": e["why"], **code_of(e["code"]), "log": output(e["log"]), "status": e["status"], "minutes": e["minutes"],
                              **({"kept": k} if not whole_output and (k := _kept(e["log"])) else {}),
                              "seconds": e["seconds"], "runner": e["runner"], "error": e["error"], "exit_code": e["exit_code"],
                              "approved_by": e["approved_by"], "network": e["network"], "gpu": e["gpu"],
                              "task": e["task"], "idea": counts,
                              "counts": cnt, **({"ideas": cnt} if len(cnt) > 1 else {}),     # (ideas: it counts toward more than one)
                              "stop_requested": e["stop_requested"], "replaces": e.get("replaces"), "from_run": e.get("from_run"), "quiet": e.get("quiet"),
                              **({"warnings": e["warnings"]} if e.get("warnings") and e["status"] == "proposed" else {}),
                              **({"rules": e["rules"], "off_goal": e["off_goal"]} if e.get("rules") else {}),     # its answers to the rules for every run
                              "started": e.get("started"),      # a running run's clock counts from here, not from when it was proposed
                              "held": held_by_autopilot(c, lab["id"], e["id"]) if e["status"] == "proposed" else None,
                              "check": bool(t and t["kind"] == "check"),
                              **({"machine": e["machine"]} if e.get("machine") else {}),     # its Lambda machine, or Modal instead
                              **({k: e[k] for k in ("filename", "preset", "requirements", "inputs", "outputs",
                                                   "started", "finished")} if whole_output else {}),
                              **({"models": e["model_labels"], "model_cap": e["model_cap"], "model_ids": e["model_ids"], "model_calls": calls_summary(c, e["id"])}
                                 if e.get("models") else {})})

        tick("experiments")
        # ---- data checks: what each file holds (inspect_data), with its spectrogram and where it came from
        dc = getattr(hub, "datachecks", None)
        if dc and has("data_checks"):
            cells += dc.cells(c, r["id"], hidden)
        tick("datachecks")
        # ---- imported work: one cell per script, its imported runs as rows, and each rerun here folded into it
        im = getattr(hub, "imports", None)
        if im:
            im.cells(c, r["id"], cells)
        tick("imports")
        # ---- ideas: the claim, its test and when it was locked, the checks, novelty
        if hy and has("hypotheses"):
            every_idea = c.execute("SELECT * FROM hypotheses WHERE lab=? ORDER BY created, rowid", (r["id"],)).fetchall()
            ready = getattr(hub, "drafts", None)
            # a finished run a locked test measures that doesn't count yet (proposed before the hub linked such runs): its head counts it
            to_count = ready.to_count(c, r, every_idea) if ready and name == r["head"] and not public else {}
            novelty_seen: dict = {}                          # prior-work answers -> the one cell that shows them
            # a prior-work cell keeps its own place when someone commented on it (its threads are anchored to it, comments.py)
            # or hid it (hiding one idea's cell hides that one only, and a hidden one never comes back through another's
            # `also`). A shared page shows no comments, so they never shape it: its layout would tell a comment was there
            apart = {t["cell"] for t in c.execute("SELECT DISTINCT cell FROM comment_threads WHERE lab=? AND cell LIKE 'n\\_%' ESCAPE '\\'",
                                                   (r["id"],))} if has("comment_threads") and not public else set()
            apart |= {h["cell"] for h in c.execute("SELECT cell FROM lab_hidden WHERE lab=? AND cell LIKE 'n\\_%' ESCAPE '\\'",
                                                   (r["id"],))} if has("lab_hidden") else set()
            for n, x in enumerate(every_idea, 1):
                o = hy.out(c, x)
                test = (o["gates"].get("code") or {}).get("test")
                declared = x["declared_at"] if "declared_at" in x.keys() else None
                ready = getattr(hub, "drafts", None)              # a locked test nothing will run yet: who runs it (ideas.py)
                o["run_ready"] = ready.run_state(c, r, o["id"]) if ready and x["status"] == "untested" and x["metric"] and not public else None
                o["count_ready"] = to_count.get(o["id"])
                o.update({"n": n, "label": f"H{n}", "declared_at": declared, "decided_why": x["decided_why"] if "decided_why" in x.keys() else None,
                          "stats": stats(test), "counted": counted_runs(test), "relock": stale.get(o["id"])})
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
                # the same answers as an earlier idea's prior-work cell: one cell, for both. Dec 20: two ideas worded alike
                # drew two identical cells one under the other. The same means all the cell shows: each answer's verdict,
                # paper, quote and agent, the searches it ran and what the hub saw running them again, and what that adds
                # up to (a none_found has no paper or quote, so those alone made any two searches that found nothing one)
                same = (o["novelty"]["state"], o["novelty"]["says"], json.dumps(sorted(
                    json.dumps({k: v for k, v in a.items() if k not in ("id", "created")}, sort_keys=True, default=str) for a in answers))
                ) if answers and not pending and f"n_{o['id']}" not in apart else None
                if same and same in novelty_seen:
                    novelty_seen[same].setdefault("also", []).append(o["id"])
                    continue
                if answers or pending:
                    cells.append({"kind": "novelty", "id": f"n_{o['id']}", "idea": o["id"], "pending": pending,
                                  "by": answers[-1]["by"] if answers else pending[-1]["owner"],
                                  "time": answers[-1]["created"] if answers else pending[-1]["created"]})
                    if same:
                        novelty_seen[same] = cells[-1]
        tick("ideas")
        # ---- ideas whose test is being drafted or waits for its OK (ideas.py): never on a shared page, never evidence
        drafts = getattr(hub, "drafts", None)
        if drafts and not public:
            for d in drafts.of_lab(c, r["id"]):
                d["drafting_task"] = d.pop("task")      # its own task is not a task cell: other cells find tasks by "task"
                cells.append({**d, "kind": "draft", "time": d["created"]})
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
                cells.append({"kind": "note", "id": x["id"], "time": x["created"], "by": x["by"], "text": x["text"], "updated": x["updated"],
                              "to": x["to"], "about": x["about"], "quote": x["quote"], "seen": x["seen"]})
        hid_rows = cl.hidden_of(c, r["id"]) if cl and has("lab_hidden") else {}
        from . import lineage                            # where each run came from (lineage.py)
        links = lineage.edges(c, r["id"])
        seeds = lineage.seeds_of(c, r["id"])
        measured = {}
        if has("metrics"):
            for m in c.execute("SELECT run, name, value, seed, arm, grp AS \"group\" FROM metrics WHERE lab=? ORDER BY id", (r["id"],)):
                measured.setdefault(m["run"], []).append(dict(m))
        task_rows = {t["id"]: {"id": t["id"], "owner": t["owner"], "what": t["what"], "kind": t["kind"], "checks": t["checks"],
                               "idea": idea_of(t)} for t in rows}
        mine = lambda x: bool(x.get("by")) and (x["by"] == name or person_of(x["by"]) == name) or x.get("giver") == name
        moves = [(e["at"], int(e["ref"])) for e in c.execute("SELECT at, ref FROM lab_events WHERE lab=? AND kind='step' ORDER BY id",
                                                             (r["id"],)) if str(e["ref"] or "").isdigit()] if has("lab_events") else []
        task_step = {t["id"]: t["step"] for t in rows}
        nr = getattr(hub, "narration", None)
        said_lines = nr.of_lab(c, r["id"]) if nr else {}     # each step's intent and outcome lines (narrate.py)
        ch = getattr(hub, "chain", None)
        exploring = ch.task_set(c, r["id"]) if ch and has("questions") else set()
        chain_out = None
        if ch and has("questions") and not public:      # the chain's limits, a limit that stopped it, and the parts a lead split
            from .chain import limit_reached
            lim = ch.limits_ro(c, r["id"])
            chain_out = {"budget": lim["budget"], "hours": lim["hours"],
                         "limit": limit_reached(c, r, ch.hub.now()) if lab["head"] == name else None}
            on_q = {q["task"]: q for q in c.execute("SELECT * FROM questions WHERE lab=? AND task IS NOT NULL", (r["id"],))}
            for x in cells:
                q = on_q.get(x.get("task")) if x["kind"] == "task" else None
                if q is None:
                    continue
                x["question"] = {"label": q["label"], "text": q["text"]}
                parts = [p for p in ch.helpers(c, x["task"]) if p["id"] not in hidden]
                if parts:
                    x["helpers"] = [{"task": p["id"], "by": p["owner"], "what": p["what"], "status": p["status"]} for p in parts]

    tick("rest")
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

    tick("papers")
    # ---- nights: the limits set, where it stands, what the morning found
    nights = getattr(hub, "nights", None)
    for k in (nights.of_lab(name, lab["id"]) if nights else []):
        cells.append({"kind": "night", "id": k["id"], "time": k["started"], "by": k["head"], **{x: k[x] for x in (
            "status", "started", "ends", "finished", "stop_reason", "round", "rounds", "per_round", "lease", "spent", "cloud_used",
            "gpu_used", "proposing", "tested", "counts", "hypotheses", "models")}})

    tick("nights")
    order = {"discussion": -1, "paper": 0, "task": 1, "idea": 2, "run": 3, "experiment": 3, "verdict": 4, "check": 5, "novelty": 6, "night": 7, "signoff": 8, "draft": 2}
    cells.sort(key=lambda x: (x["time"] or 0, order.get(x["kind"], 9)))
    last = max(0, len(lab["steps"]) - 1)
    for x in cells:
        x["mine"] = mine(x)
        x["step"] = min(last, max(0, step_of(x, task_step, moves)))
        if hid_rows.get(x["id"]):
            x["hidden"] = hid_rows[x["id"]]
    seen = {x["id"]: x["kind"] for x in cells}       # every cell this person sees, each version of a code cell included
    out_of = {}
    for e in links:
        out_of.setdefault(e["from_run"], []).append(e)
    for x in cells:
        if x["kind"] in ("run", "experiment"):
            mine_ = out_of.get(x["ref"], [])
            x["builds_on"] = [e["to_run"] for e in mine_ if e["kind"] == "builds_on"]
            x["checks"] = [e["to_run"] for e in mine_ if e["kind"] == "check"]
    chained = versions(cells)
    labels = run_labels(chained)                     # "run 1", "run 1 v2": numbered where each chain started
    shown = []
    for x in chained:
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
    tick("order")
    tree = lineage_view(shown, ideas, labels, task_rows, seeds, measured)
    tick("lineage")
    from .show import run_charts                     # each run's METRIC lines, charted by the hub itself: no agent draws them
    tests = {o["id"]: o.get("test") for o in ideas}
    for x in shown:
        for v in [x, *(x.get("versions") or [])] if x["kind"] in ("run", "experiment") else []:
            if measured.get(v["ref"]):
                charts = run_charts(measured[v["ref"]], tests.get(v.get("idea")))
                if charts:
                    v["charts"] = charts
    one_chart_per_metric(shown)
    from .chartform import attach as chart_forms, compact, wire     # an agent's charts get their form as the hub's own do
    for x in shown:
        for sh in x.get("shows") or []:
            chart_forms(sh.get("blocks"))
            for b in sh.get("blocks") or []:
                if b.get("type") == "chart":
                    b["form"] = wire(dict(b["form"]))
        for v in [x, *(x.get("versions") or [])]:
            for b in v.get("charts") or []:
                b["form"] = wire(dict(b["form"]))
                compact(b)
    tick("charts")
    for x in shown:                                  # a run on a question of the chain is exploring: it counts toward no verdict
        if x["kind"] in ("run", "experiment") and x.get("task") in exploring and not x.get("counts"):
            x["explore"] = True
    from . import narrate
    narrate.attach(shown, said_lines, lab)
    if not public:
        narrate.attach_live(shown, said_lines, {t["id"]: col(t, "from_task") for t in rows})
    out = {"lab": lab, "hidden": [{"cell": k, "kind": seen[k], **v} for k, v in hid_rows.items() if k in seen], "cells": shown,
           "labels": labels, "runs": tree,
           # in a blind step the lead's line could carry others' results: only its author and the head see it until it ends
           "where": ({**{k: said_lines["where"][k] for k in ("by", "said_at")}, "say": honest_where(said_lines["where"]["say"], lab)}
                     if not public and said_lines.get("where") and not (hidden and said_lines["where"]["by"] != viewer) else None),
           "me": {"handle": name, "head": lab["head"] == name, "member": any(m["handle"] == name for m in lab["members"]),
                  "person": me.get("role") == "human"},
           "people": people, "ideas": ideas, "chain": chain_out}
    fo = getattr(hub, "fetchok", None)
    if fo and not public:                            # an agent of yours asks to open a web page (fetchok.py): yours to answer
        with hub.store.ro() as c:
            out["fetch_asks"] = fo.open_for(c, name, lab["id"])
    if comments is not None:                         # the comments are their own read (comments.py): when to read them again
        out["comments"] = comments
    out["plan"] = narrate.plan(out)                  # the steps, with where the work stands in this one (narrate.py)
    out["blocked"] = narrate.blocked(out, head=lab["head"] == name and not public)  # held at a limit: the way out, worked out from real numbers
    tick("narrate")
    return out


def step_of(x: dict, task_step: dict, moves: list) -> int:
    """The step a cell belongs to: a task's own step (and a run's, its task's), else the step the notebook was on when the
    cell came in, from the notebook's moves between steps (lab_events of kind step, oldest first)."""
    if isinstance(x.get("step"), int):
        return x["step"]
    if x.get("task") in task_step:
        return task_step[x["task"]]
    at, s = x.get("time") or 0, 0
    for when, to in moves:
        if when > at:
            break
        s = to
    return s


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


# ---------------------------------------------------------------- lineage: where each run came from (lineage.py)
def run_labels(chained: list) -> dict:
    """ref -> "run 1", "run 1 v2": each chain of versions is one run, numbered in the order the chains started, its
    versions after it. Worked out from every run this reader may see (hidden cells too), so hiding one renames none."""
    out, k = {}, 0
    for x in chained:
        if x["kind"] not in ("run", "experiment"):
            continue
        k += 1
        for v in sorted([x, *(x.get("versions") or [])], key=lambda v: v.get("version") or 1):
            out[v["ref"]] = f"run {k}" + (f" v{v['version']}" if (v.get("version") or 1) > 1 else "")
    for x in chained:
        for v in [x, *(x.get("versions") or [])]:
            if v["kind"] in ("run", "experiment"):
                v["label"] = out[v["ref"]]
    return out


def counted_runs(test: Optional[dict]) -> list:
    """The runs a verdict counted, in the order their numbers came in, each with the seeds it gave: the gate's own rows."""
    out = {}
    for u in (test or {}).get("rows") or []:
        if u.get("run"):
            x = out.setdefault(u["run"], {"run": u["run"], "seeds": [], "n": 0})
            x["n"] += 1
            if u.get("seed") is not None and str(u["seed"]) not in x["seeds"]:
                x["seeds"].append(str(u["seed"]))
    return list(out.values())


def _state(x: dict) -> str:
    """✓ ran, … waiting, ✕ failed (or never ran)."""
    if x["kind"] == "run":
        return "ok" if x.get("exit_code") == 0 else "fail"
    if x.get("status") in ("proposed", "approved", "running"):
        return "wait"
    return "ok" if x.get("status") == "done" and x.get("exit_code") in (0, None) else "fail"


def _metric(rows: list, test: Optional[dict]) -> Optional[str]:
    """A run's main number: Δ (new minus current) on its idea's metric when it measured both arms, else its first metric's
    mean. The first value for each arm and seed stands, as in the gates."""
    from .hypotheses import num, seed_key, signed
    if not rows:
        return None
    first = {}
    for m in rows:
        first.setdefault((m["name"], " ".join(str(m["arm"] or "").split()), seed_key(m["seed"])), m["value"])
    def mean(name, arm=None):
        v = [val for (n, a, _), val in first.items() if n == name and (arm is None or a == arm)]
        return sum(v) / len(v) if v else None
    if test and test.get("metric") and test.get("bar") is not None:     # a fixed bar: the arm's mean against the bar
        a = mean(test["metric"], test["arm"])
        if a is not None:
            return f"Δ {signed(a - test['bar'])}"
    elif test and test.get("metric"):
        a, b = mean(test["metric"], test["arm"]), mean(test["metric"], test["baseline"])
        if a is not None and b is not None:
            return f"Δ {signed(a - b)}"
    name = rows[0]["name"]
    m = mean(name)
    return f"{name} {num(m)}" if m is not None else None


def one_chart_per_metric(cells: list) -> None:
    """One chart per metric: an experiment cell whose task also has a run cell charting the same metric from the very
    same numbers (every point and seed alike) leaves that chart to the run cell and says where it is (chart_in: [{metric,
    cell, ref}]), so the notebook never draws one result twice. Different numbers are a different run: each keeps its
    own chart. Of several run cells with those numbers, the first in the notebook's order holds it. The experiment's
    table still has its numbers."""
    same = lambda task, b: (task, b.get("metric"), json.dumps(b.get("series"), sort_keys=True, default=str))
    runs = {}
    for x in cells:
        for v in [x, *(x.get("versions") or [])] if x["kind"] == "run" else []:
            for b in v.get("charts") or []:
                runs.setdefault(same(v.get("task"), b), {"id": x["id"], "ref": v["ref"]})
    for x in cells:
        for v in [x, *(x.get("versions") or [])] if x["kind"] == "experiment" else []:
            keep, moved = [], []
            for b in v.get("charts") or []:
                r = runs.get(same(v.get("task"), b)) if v.get("task") is not None else None
                (moved if r else keep).append((b, r))
            if moved:
                v["charts"] = [b for b, _ in keep]
                v["chart_in"] = [{"metric": b.get("title"), "cell": r["id"], "ref": r["ref"]} for b, r in moved]
                if not v["charts"]:
                    v.pop("charts")


def lineage_view(shown: list, ideas: list, labels: dict, tasks: dict, seeds: dict, measured: dict) -> dict:
    """Each run cell's lineage, said for its `from` line (only runs this reader may see), and the Runs tree: idea → task →
    run, with each run's versions, and the variants, checks and runs built on it nested under it; ideas that refine an
    idea under it; and the nights that ran them."""
    by_idea = {x["id"]: x for x in ideas}
    code = [x for x in shown if x["kind"] in ("run", "experiment")]
    cells = {x["id"] for x in shown}
    for x in code:
        for v in [x, *(x.get("versions") or [])]:
            v["from_run"] = v.get("from_run") if v.get("from_run") in labels else None
            v["builds_on"] = [r for r in v.get("builds_on") or [] if r in labels]
            v["checks"] = [r for r in v.get("checks") or [] if r in labels]
            if v.get("task") is not None and v["task"] not in tasks:
                v["task"] = None                         # a task this reader doesn't see (or a person's "read your run")
            if v.get("task") is not None:                # the task by whose it is and what it asked, not by its number
                # its first words are what is said ("Kobby's task “Find papers on…”"): a run doesn't carry the whole ask
                v["task_by"], v["task_what"] = tasks[v["task"]]["owner"], (tasks[v["task"]]["what"] or "")[:HEAD]
            if v["checks"]:
                mine, theirs = seeds.get(v["ref"]) or set(), set().union(*[seeds.get(r) or set() for r in v["checks"]])
                v["check_seeds"] = (None if not mine or not theirs else "on new seeds" if not mine & theirs
                                    else "on the same seeds" if mine == theirs else "on some new seeds")
    # ---- the tree: a node per chain of versions, the version in view as its row
    nodes, of_ref = [], {}
    for x in code:
        chain = sorted([x, *(x.get("versions") or [])], key=lambda v: v.get("version") or 1)
        test = (by_idea.get(x.get("idea")) or {}).get("test")
        row = lambda v: {"ref": v["ref"], "cell": v["id"], "label": v["label"], "by": v["by"], "state": _state(v),
                         "metric": _metric(measured.get(v["ref"]) or [], test), "hidden": bool(v.get("hidden"))}
        n = {"kind": "run", **row(x), "versions": [dict(row(v), label=f"v{v.get('version') or 1}") for v in chain if v is not x],
             "time": chain[0]["time"], "task": next((v["task"] for v in chain if v.get("task") is not None), None),   # where the work started
             "idea": next((v["idea"] for v in chain if v.get("idea")), None), "children": [], "rel": None, "of": None}
        nodes.append(n)
        for v in chain:
            of_ref[v["ref"]] = n
        n["_chain"] = chain
    for n in nodes:                                       # nested under the run it came from: a variant, a check, a build
        out = []
        for v in n.pop("_chain"):
            out += [("variant", v["from_run"])] if v.get("from_run") else []
            out += [("check", r) for r in v.get("checks") or []] + [("builds_on", r) for r in v.get("builds_on") or []]
        out = [(k, r) for k, r in out if r in of_ref and of_ref[r] is not n]
        rank = {"variant": 0, "check": 1, "builds_on": 2}
        best = min(out, key=lambda kr: rank[kr[0]]) if out else None
        if best:
            n["rel"], n["of"] = best[0], best[1]
            of_ref[best[1]]["children"].append(n)
    roots = [n for n in nodes if not n["rel"]]
    task_nodes, idea_nodes, loose = {}, {}, []
    def idea_node(hid):
        if hid not in idea_nodes:
            x = by_idea[hid]
            idea_nodes[hid] = {"kind": "idea", "idea": hid, "label": x["label"], "cell": hid if hid in cells else None,
                               "from": x.get("from") if x.get("from") in by_idea else None, "children": [], "nights": []}
        return idea_nodes[hid]
    for n in roots:
        t = tasks.get(n["task"]) if n["task"] is not None else None
        if t:
            if t["id"] not in task_nodes:
                task_nodes[t["id"]] = {"kind": "task", "task": t["id"], "cell": f"t{t['id']}" if f"t{t['id']}" in cells else None,
                                       "by": t["owner"], "what": t["what"], "check": t["kind"] == "check", "children": [], "idea": t["idea"]}
            task_nodes[t["id"]]["children"].append(n)
        elif n["idea"] in by_idea:
            idea_node(n["idea"])["children"].append(n)
        else:
            loose.append(n)
    top = []
    for tn in sorted(task_nodes.values(), key=lambda k: k["task"]):
        (idea_node(tn["idea"])["children"] if tn["idea"] in by_idea else top).append(tn)
    for x in ideas:                                       # an idea that refines another goes under it
        if x.get("from") in by_idea:
            idea_node(x["id"]), idea_node(x["from"])
    nights = []
    for k in (x for x in shown if x["kind"] == "night"):
        rounds = {}
        for h in k.get("hypotheses") or []:
            if h.get("id") in by_idea:
                rounds.setdefault(h.get("round") or 1, []).append(h["id"])
                idea_node(h["id"])["nights"].append({"night": k["id"], "round": h.get("round") or 1, "started": k["started"]})
        nights.append({"kind": "night", "id": k["id"], "cell": k["id"], "started": k["started"], "status": k["status"],
                       "rounds": [{"round": r, "ideas": v} for r, v in sorted(rounds.items())]})
    order = {x["id"]: i for i, x in enumerate(ideas)}
    for hid in sorted(idea_nodes, key=lambda h: order[h], reverse=True):
        nd = idea_nodes[hid]
        if nd["from"] and nd["from"] in idea_nodes:
            idea_nodes[nd["from"]]["children"].insert(0, nd)
    ideas_top = [idea_nodes[h] for h in sorted(idea_nodes, key=lambda h: order[h]) if not (idea_nodes[h]["from"] and idea_nodes[h]["from"] in idea_nodes)]
    return {"tree": ideas_top + top + loose, "nights": nights}


class _Flight:
    """One build of a read: readers wait on `done`. `stamp` is what it was built under, taken as it starts (None until)."""
    __slots__ = ("done", "stamp", "value", "error")

    def __init__(self):
        import threading
        self.done = threading.Event()
        self.stamp = None
        self.value = None
        self.error = None


class Reads:
    """Notebook reads, built once and shared, and never more than one at a time for the same reader and way of reading
    (a lane: lab, person, hidden, full). A read is stamped with the reader's live state (hub.live_state) and the
    database's change count (SQLite's data_version, which moves on every write by anyone), taken as its build starts:
    a kept read is served only while both still match, and for at most TTL seconds, so what depends on the clock (how
    long a task has been quiet) stays near now.

    While a build is under way, a reader asking under the same stamp waits for it. A reader asking under a newer one
    waits for the next build, which starts when this one ends and is stamped then, so it is at least as new as everyone
    waiting on it. However many tabs, wakes and retries ask, a lane has at most one build running and one waiting.
    On a big notebook a build takes seconds while its agents write every few: building one per ask piled up builds
    that slowed each other until none finished (Dec 2026, a 2,000-cell notebook that wouldn't open)."""
    TTL = 10.0
    KEEP = 24                                            # lanes kept: a read of a few megabytes each

    def __init__(self):
        import threading
        from collections import OrderedDict
        self.lock = threading.Lock()
        self.lanes: "OrderedDict" = OrderedDict()        # lane -> {"last": (built at, stamp, value) | None, "going", "next"}
        self.watch = None                                # a connection of its own, only ever asked what changed
        self.watch_lock = threading.Lock()

    def version(self, db_path: str) -> int:
        """SQLite's count of writes committed by any other connection: a new number means the database changed."""
        import sqlite3
        with self.watch_lock:
            if self.watch is None:
                self.watch = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)
            return self.watch.execute("PRAGMA data_version").fetchone()[0]

    def _trim(self):
        """At most KEEP lanes, and none holds a read past TTL: it can't be served again, and a big notebook's read is
        megabytes (the notebook, its JSON and its gzip)."""
        idle = [k for k, ln in self.lanes.items() if ln["going"] is None and ln["next"] is None]
        for k in idle[:max(0, len(self.lanes) - self.KEEP)]:
            del self.lanes[k]
        old = time.monotonic() - self.TTL
        for ln in self.lanes.values():
            if ln["last"] and ln["last"][0] <= old:
                ln["last"] = None

    def get(self, lane, stamp, make):
        """The read for `lane` as of now: (stamp it was built under, value). `stamp()` says what a read built now
        would be stamped; `make()` builds one."""
        with self.lock:
            ln = self.lanes.get(lane)
            if ln is None:
                ln = self.lanes[lane] = {"last": None, "going": None, "next": None}
            self._trim()
            self.lanes.move_to_end(lane)
            now = stamp()
            last = ln["last"]
            if last and last[1] == now and time.monotonic() - last[0] < self.TTL:
                return last[1], last[2]
            going, waiting, mine, after = ln["going"], ln["next"], None, None
            if going is None and waiting is None:
                going = mine = ln["going"] = _Flight()
                mine.stamp = now
            elif going is None:
                going = waiting                          # the next build, about to start: it will be newer
            elif going.stamp is None or going.stamp == now:
                pass                                     # not started yet (so it will be newer), or built under this stamp
            elif waiting is not None:
                going = waiting
            else:
                after, going = going, _Flight()
                mine = ln["next"] = going
        if after is not None:                            # the next build: it starts when the one under way ends
            after.done.wait()
            with self.lock:
                ln["going"], ln["next"] = mine, None
                mine.stamp = stamp()
        if mine is not None:
            self._build(ln, mine, make)
        going.done.wait()
        if going.error is not None:
            raise going.error
        return going.stamp, going.value

    def _build(self, ln, flight, make):
        try:
            flight.value = make()
        except BaseException as e:
            flight.error = e
        finally:
            with self.lock:
                if ln["going"] is flight:
                    ln["going"] = None
                if flight.error is None:
                    ln["last"] = (time.monotonic(), flight.stamp, flight.value)
            flight.done.set()


# ---------------------------------------------------------------- lean reads: a big notebook's older cells without their long text
# A 3,000-cell notebook was 18 MB of JSON (Dec 14), most of it code and output of runs nobody had open. A list read sends
# the newest LEAN_KEEP cells whole and every older cell that has settled (a run that ran, a task that is done) lean: the
# same cell without its long text (LEAN), marked `lean` with a fingerprint of what it left out. A settled cell in the
# whole part carries the same fingerprint as `fp`. The app keeps the long text of each cell it has seen whole, by that
# fingerprint, and fills a lean cell from it only when the fingerprints agree; else it asks for the cell whole
# (GET /labs/{id}/notebook/cells) before drawing it. So a lean cell is never drawn with old text. Everything else in a
# lean cell (its state, its checks, its words) comes fresh with every read.
def settled(x: dict) -> bool:
    """Has this cell (and every version under it) stopped changing its long text? A run that ran has; a run waiting,
    queued or running hasn't, nor a task still open or stuck."""
    def one(v):
        if v["kind"] not in SETTLED:
            return False
        ok = SETTLED[v["kind"]]
        return ok is None or v.get("status") in ok
    return one(x) and all(one(v) for v in x.get("versions") or ())


def fingerprint(x: dict) -> str:
    """What a lean cell leaves out, for it and each version under it, in 16 hex digits."""
    part = lambda v: [v.get("id"), *[v.get(k) for k in LEAN]]
    raw = json.dumps([part(x), *[part(v) for v in x.get("versions") or ()]], ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.blake2b(raw.encode("utf-8", "surrogatepass"), digest_size=8).hexdigest()


def _strip(v: dict) -> dict:
    v = dict(v)
    for k in LEAN:
        if k not in v:
            continue
        if k == "charts":                                # gone, not []: the app reads none either way, and a big read
            v.pop(k)                                     # is thousands of these
        elif k == "claims":
            v[k] = []
        elif k == "report":
            v[k] = {}
        elif k == "narration" and isinstance(v[k], dict):  # its state stays; the lines it says go
            v[k] = {**v[k], "intent": "", "outcome": "", "next": None}
        elif k == "words" and isinstance(v[k], str):      # a data check's first line, and what it says to watch out for
            lines = v[k].split("\n")
            v[k] = "\n".join([lines[0][:HEAD]] + [ln for ln in lines[1:] if ln.startswith("Watch out")])
        elif k in ("code", "log", "result", "what") and isinstance(v[k], str):
            first = next((ln for ln in v[k].split("\n", 8) if ln.strip()), "")
            v[k] = first[:HEAD]                          # the first line: a title in a menu, the contents' one line
        else:
            v[k] = ""
    return v


def lean(nb: dict, keep: int = LEAN_KEEP) -> dict:
    """The read with every settled cell older than the newest `keep` cells lean, and `fp` on the settled ones kept whole.
    The read itself is left as it is (it is kept whole for GET /labs/{id}/notebook/cells)."""
    cells, out = nb["cells"], []
    cut, n = max(0, len(cells) - keep), 0
    for i, x in enumerate(cells):
        if not settled(x):
            out.append(x)
        elif i >= cut:
            out.append({**x, "fp": fingerprint(x)})
        else:
            y = _strip(x)
            y["lean"] = fingerprint(x)
            if x.get("versions"):
                y["versions"] = [_strip(v) for v in x["versions"]]
            out.append(y)
            n += 1
    return {**nb, "cells": out, "lean": n}


def whole_cells(nb: dict, ids) -> list:
    """The cells asked for, whole, each with its fingerprint (as lean() would give it)."""
    want = set(ids)
    return [{**x, "fp": fingerprint(x)} for x in nb["cells"] if x["id"] in want]


def encode(nb: dict) -> bytes:
    """The read as JSON, as FastAPI would send it."""
    try:
        return json.dumps(nb, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except TypeError:                                    # something json can't write as it is (a set): FastAPI's encoder can
        from fastapi.encoders import jsonable_encoder
        return json.dumps(jsonable_encoder(nb), ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def parts(app):
    """What build reads, from app.state (each part is set there as the hub builds it)."""
    from types import SimpleNamespace
    s = app.state
    return SimpleNamespace(store=s.store, labs=s.labs, tasks=s.tasks, drafts=getattr(s, "ideas", None), **{k: getattr(s, k, None) for k in (
        "hypotheses", "provenance", "experiments", "nights", "papers", "cells", "talk", "show", "datachecks", "narration", "fetchok", "imports", "chain", "comments")})


def mount(app, auth) -> None:
    """Reads the hub's parts from app.state (set as each is built), so mounting takes one line."""

    @app.get("/labs/{lab_id}/compare")
    def compare(lab_id: str, a: str, b: str, me: dict = Depends(auth)):
        """Two of a notebook's runs side by side: a line diff of their code, and their METRIC values per arm and seed.
        Only runs this person can see (in a blind step, nobody else's work in it)."""
        from . import lineage
        if me["role"] == "admin":
            raise HTTPException(403, "use your own key")
        hub = parts(app)
        with hub.store.ro() as c:
            try:
                r = hub.labs.find(c, me["handle"], lab_id)
            except Exception as e:
                if type(e).__name__ == "LabError":
                    raise HTTPException(400, str(e)) from None
                raise
            x, y = (lineage.visible(c, hub.labs, r, me["handle"], ref) for ref in (a, b))
            if not x or not y:
                raise HTTPException(404, "No such run in this notebook that you can see.")
            test = lineage.test_of(c, x) or lineage.test_of(c, y)
            d = lineage.compare(x, y, test["metric"] if test else None)
        side = lambda v: {k: v[k] for k in ("ref", "by", "title", "status", "created", "kind")}
        return {"a": side(x), "b": side(y), "test": test, **d}

    reads = app.state.notebook_reads = Reads()

    def read(lab_id: str, me: dict, hidden: int, full: int):
        """(state, (body, packed, timing, the whole read)): kept and shared per lane (Reads). The list read is lean (lean());
        ?full=1, for editing and exporting, sends every cell whole with its whole code."""
        if me["role"] == "admin":
            raise HTTPException(403, "use your own key")
        # the state this read is at least as new as, taken as its build starts: the app skips the read a /changes wake
        # would otherwise cause when the wake is for a state it has already seen (its own tap's)
        live = getattr(app.state, "live_state", None)
        state = live(me) if live else None
        built: dict = {}

        def make():
            built["here"] = True                 # this request built it (else it was kept, or another request's build)
            timing: dict = {}
            nb = build(parts(app), me, lab_id, show_hidden=bool(hidden), full=bool(full), timing=timing)
            t = time.perf_counter()
            shown = nb if full else lean(nb)
            timing["lean"] = (time.perf_counter() - t) * 1000
            t = time.perf_counter()
            body = encode(shown)
            timing["encode"] = (time.perf_counter() - t) * 1000
            t = time.perf_counter()
            packed = gzip.compress(body, 5) if len(body) > ZIP_MIN else None
            timing["gzip"] = (time.perf_counter() - t) * 1000
            # the whole read stays kept beside a lean one, for its cells (about 26 MB for 3,000 cells; the whole JSON was 18)
            return body, packed, ", ".join(f"{k};dur={v:.0f}" for k, v in timing.items()), None if full else nb
        try:
            if state:
                lane = (lab_id, me["handle"], me.get("role"), bool(hidden), bool(full))
                db = app.state.store.db_path
                (state, _), value = reads.get(lane, lambda: (live(me), reads.version(db)), make)
            else:
                value = make()
        except Exception as e:
            if type(e).__name__ == "LabError":
                raise HTTPException(400, str(e)) from None
            raise
        return state, value, bool(built)

    def send(request: Request, body: bytes, packed: Optional[bytes], headers: dict) -> Response:
        headers = {**headers, "Vary": "Accept-Encoding"}
        if packed is not None and "gzip" in (request.headers.get("accept-encoding") or ""):
            return Response(packed, media_type="application/json", headers={**headers, "Content-Encoding": "gzip"})
        return Response(body, media_type="application/json", headers=headers)

    def slow(lab_id: str, what: str, began: float, took: str, size: int, here: bool) -> None:
        """A read over a second says, in the hub's log, how long it took in all and what its build spent on each part: a
        build that is small beside the whole means the read waited (on another build, a busy database or a full pool)."""
        ms = (time.perf_counter() - began) * 1000
        if ms >= SLOW_READ_MS:
            print(f"slow read: {what} {lab_id} {ms:.0f} ms, {size} bytes; "
                  + (f"built here: {took}" if here else "kept or another request's build"), flush=True)

    @app.get("/labs/{lab_id}/notebook")
    def notebook(lab_id: str, request: Request, hidden: int = 0, full: int = 0, me: dict = Depends(auth)):
        began = time.perf_counter()
        state, (body, packed, took, _), here = read(lab_id, me, hidden, full)
        slow(lab_id, "notebook", began, took, len(body), here)
        return send(request, body, packed, {"Server-Timing": took, **({"X-Relay-State": state} if state else {})})

    @app.get("/labs/{lab_id}/notebook/cells")
    def notebook_cells(lab_id: str, request: Request, ids: str = "", hidden: int = 0, me: dict = Depends(auth)):
        """Cells of the list read, whole, each with its fingerprint: what a lean cell left out, for drawing it. From the
        same kept read as the list (so a cell is as new as the notebook the app has, or newer). ids: comma-separated."""
        want = [i for i in ids.split(",") if i][:1000]
        began = time.perf_counter()
        state, (_, _, took, nb), here = read(lab_id, me, hidden, 0)
        body = encode({"cells": whole_cells(nb, want)})
        slow(lab_id, "cells", began, took, len(body), here)
        return send(request, body, gzip.compress(body, 5) if len(body) > ZIP_MIN else None, {})
