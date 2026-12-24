"""The question chain: every answer raises the next questions, and the work keeps going on its own, inside limits.

A notebook keeps a tree of questions. Its root is the notebook's question; an agent finishing a task adds the questions
its answer raised (finish_task's `raises`, or the `questions` tool mid-task), ranked by the order it gives them, each with
why it's worth asking. A question an agent's work couldn't answer (finish_task's `dead_end`) raises one "Why did that
fail?" child by itself, so a dead end becomes the next thing to look at instead of a stop.

States: queued, working (its task is open; "running now" while its task has a run going), answered, failed ("didn't
work"), asks (waits on you: it needs a GPU, a long run or real money, so it waits for Yes, run it / Not yet; on autopilot
it is queued like the rest, and its runs start inside autopilot's limits, autopilot.py), stuck (its task is stuck on the
person), parked (Not yet), dropped.

Who works on what is code, not a prompt:
- Autopilot on: when a task ends and nothing in the chain is being worked on, the hub gives the top queued question
  (approved first, then rank, then oldest) to the notebook's lead; a "Why did that fail?" goes to its skeptic or
  fact-checker when there is one, so a second pair of eyes looks at the dead end.
- Autopilot off: nothing is picked. The next question waits for the head's Go (loop.py: the person says what goes ahead).
- Never during an overnight run (campaigns.py decides then) or while the notebook is stopped (loop.py).

The limits (per notebook, its head's): AI money the chain may spend since it started running on its own, wall-clock
hours, and "check in with you every N results". Reaching one stops the picking (work under way finishes) and the head
gets one tap: as much again from now and keep going, or keep going after looking. Pause stops the picking too.

Runaway guards: at most RAISE_MAX questions per raise, DEPTH_MAX levels, OPEN_MAX open (queued or waiting on you) at once,
TOTAL_MAX in a notebook, and ROUND_MAX raised between two check-ins; a "Why did that fail?" never raises another one; the
same question twice (same words) is said once. The chain is the notebook's own: a subnotebook has its own chain.

Exploring: work on a question is a plain task, never linked to an idea (hypotheses.py), so every run it makes is
exploring and none of its numbers count toward a verdict. The gates are untouched; a finding that should count becomes an
idea with a declared test (propose_hypothesis), tested in its own task.
"""
from __future__ import annotations

import json
import re
from typing import Optional

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

SCHEMA = """
CREATE TABLE IF NOT EXISTS questions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, lab TEXT NOT NULL, parent INTEGER, label TEXT NOT NULL, depth INTEGER NOT NULL,
  text TEXT NOT NULL, why TEXT, rank INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL, answer TEXT, needs TEXT,
  by TEXT, task INTEGER, tasks TEXT NOT NULL DEFAULT '[]', approved INTEGER NOT NULL DEFAULT 0, why_fail INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL, updated REAL NOT NULL, done REAL, lesson TEXT);
CREATE INDEX IF NOT EXISTS questions_by_lab ON questions(lab, state);
CREATE INDEX IF NOT EXISTS questions_by_task ON questions(task);
CREATE INDEX IF NOT EXISTS questions_by_state ON questions(state);
CREATE TABLE IF NOT EXISTS chain_limits(
  lab TEXT PRIMARY KEY, budget REAL NOT NULL, hours REAL NOT NULL, every INTEGER NOT NULL,
  started REAL, spent0 REAL NOT NULL DEFAULT 0, seen_at REAL NOT NULL DEFAULT 0, paused INTEGER NOT NULL DEFAULT 0)
"""

BUDGET, HOURS, EVERY = 5.0, 2.0, 5        # the limits a notebook starts with
RAISE_MAX = 3                             # questions one finish (or one call) may raise
DEPTH_MAX = 4                             # levels under the notebook's question
OPEN_MAX = 12                             # queued or waiting on the person, at once
TOTAL_MAX = 80                            # in one notebook
ROUND_MAX = 12                            # raised between two check-ins with the person
TEXT_MAX, WHY_MAX, ANSWER_MAX, NEEDS_MAX, LESSON_MAX = 300, 240, 400, 160, 240
WHY_FAIL = "Why did that fail?"
OPEN_STATES = ("queued", "asks", "stuck", "parked")
STATE_WORDS = {"queued": "Queued", "working": "Working on it", "running": "Running now", "answered": "Answered",
               "failed": "Didn't work", "asks": "Waits on you", "stuck": "Waits on you", "parked": "Not yet", "dropped": "Dropped",
               "open": "Open"}
RIVALS = ("skeptic", "fact-checker")
HELPERS_MAX = 3                           # parts a lead may split one question into, working at once
FOLLOW_MAX = 60                           # tasks followed down from one question's work
# a partial answer raises "what explains the rest?": a share short of 100% said with what it closes, or "mostly"/"partly"
PCT = re.compile(r"(?<![\d.])(\d{1,2}(?:\.\d+)?)\s?(?:%|per ?cent)", re.I)
CLOSES = re.compile(r"\b(clos\w*|recover\w*|explain\w*|accounts? for|fix\w*|restor\w*|removes?|gets? back|brings? back|"
                    r"of the (?:gap|damage|loss|difference|drop|effect))\b", re.I)
SOME = re.compile(r"\b(mostly|partly|partially|in part|only part)\b", re.I)
EXPLAINS = re.compile(r"^(?:Where is the missing \d+(?:\.\d+)?%|What explains the rest)\?$")
LOOP_RULE = ("Answer it with one batched run that loops over the variants (layers, parts, fixes, seeds) and prints one METRIC "
             "line per variant, not one run per idea.")
SPLIT_RULE = (f"To split it, give_task up to {HELPERS_MAX} parts (to teammates, or to yourself if you run sub-agents): their "
              "results come back here as notes; you gather them and finish.")
LIMITS = {"budget": "Keep going with another as much money", "time": "Keep going for another as long",
          "checkin": "Look over the results and keep going"}     # what a person's Go can't step past

RULE = ("Close every question with `lesson`: what it teaches, in one plain sentence anyone can follow (\"Deep layers need "
        "more examples to compare fairly, because they fire less often.\"). Answer fast: start with the cheapest probe that "
        "could answer it, and don't load more than the question needs. Dig with code. Before you settle on an answer, probe the data and models with short exploring scripts (run_code "
        "in the cloud, else run_experiment): look at the data's shape, a few examples, a quick baseline, a plot. Each finding "
        "raises the next questions: when you finish, give finish_task `raises`, up to 3 next questions ranked best first, each "
        "with `why` it's worth asking, and `needs` when answering it needs a GPU, a long run or real money (with "
        "autopilot off the person then says Yes or Not yet; on autopilot its runs start inside autopilot's limits). If your approach didn't work, say so with `dead_end`: a \"Why did that fail?\" "
        "question follows by itself, so a dead end is the next thing to look at. Work on a question is exploring: its runs count "
        "toward no idea's verdict. A finding that should count becomes an idea with a declared test (propose_hypothesis).")
TALK_RULE = ("Talk to your teammates in plain words when it helps the work (\"Can you check my matching isn't unfair to deep "
             "layers?\"): give_task's `say` and your results are read by the person too, as the team's talk.")

RAISES_SCHEMA = {"type": "array", "maxItems": RAISE_MAX, "description": (
    "Up to 3 questions this answer raises, best first: each {text, why, needs}. text: the question in plain words. why: "
    "one line on why it's worth asking now. needs: only when answering it needs a GPU, a long run or real money "
    "(\"the graphics card, about 20 minutes\"): with autopilot off the person says Yes or Not yet first."),
    "items": {"type": "object", "properties": {"text": {"type": "string"}, "why": {"type": "string"}, "needs": {"type": "string"}},
              "required": ["text"], "additionalProperties": False}}
LESSON_SCHEMA = {"type": "string", "description": (
    "Required when your task answers a question of the chain (answered or didn't work): what this teaches, one plain "
    "sentence with no jargon (\"Deep layers need more examples to compare fairly, because they fire less often.\").")}
DEAD_END_SCHEMA = {"type": "boolean", "description": (
    "True when your approach didn't work (a dead end, not a result). A \"Why did that fail?\" question follows by itself.")}


class ChainError(Exception):
    pass


def missing_part(answer: Optional[str]) -> Optional[str]:
    """The question a partial answer raises, or None. Deterministic: a share short of 100% in a sentence that says what it
    closes ("closes about 82% of the damage" asks where the missing 18% is), else "mostly", "partly" or a partial verdict."""
    text = " ".join(str(answer or "").split())
    for sent in re.split(r"(?<=[.!?;])\s+", text):
        if CLOSES.search(sent):
            got = [float(m.group(1)) for m in PCT.finditer(sent) if 0 < float(m.group(1)) < 100]
            if got:
                left = round(100 - max(got), 1)
                return f"Where is the missing {left:g}%?"
    if SOME.search(text):
        return "What explains the rest?"
    return None


def work_from(c, n: int) -> list:
    """Every task the work of task n led to, oldest first: the hand-offs it gave (from_task), where it was given on
    (moved_to), and the tasks that read its runs, and so on from each of those. Pointers only; n itself is left out."""
    runs = bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone())
    seen, out, todo = {n}, [], [n]
    while todo and len(out) < FOLLOW_MAX:
        t = todo.pop(0)
        q = "SELECT * FROM lab_tasks WHERE from_task=? OR id=(SELECT moved_to FROM lab_tasks WHERE id=?)"
        args = [t, t]
        if runs:
            q += " OR run IN (SELECT id FROM experiments WHERE task=?)"
            args.append(t)
        for r in c.execute(q + " ORDER BY id", args).fetchall():
            if r["id"] not in seen and r["kind"] == "work":
                seen.add(r["id"])
                out.append(r)
                todo.append(r["id"])
    return out


def came_from(c, t) -> list:
    """The tasks whose work led to task t, nearest first (the other way along work_from): who handed it on, the task it
    was given on from, the task whose run it reads."""
    out, seen, cur = [], {t["id"]}, t
    for _ in range(FOLLOW_MAX):
        k = cur.keys()
        up = cur["from_task"] if "from_task" in k and cur["from_task"] else None
        if up is None:
            prev = c.execute("SELECT id FROM lab_tasks WHERE moved_to=?", (cur["id"],)).fetchone()
            up = prev["id"] if prev else None
        if up is None and "run" in k and cur["run"] and c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
            x = c.execute("SELECT task FROM experiments WHERE id=?", (cur["run"],)).fetchone()
            up = x["task"] if x and x["task"] else None
        if up is None or up in seen:
            break
        seen.add(up)
        cur = c.execute("SELECT * FROM lab_tasks WHERE id=?", (up,)).fetchone()
        if cur is None:
            break
        out.append(cur)
    return out


def given_for_question(c, t) -> bool:
    """Task t was given to work on a question of the chain, or came from such work (came_from: handed on, split off,
    reading its run): its runs explore. Told by what was fixed when the work was given, never by who the chain names
    today: a plain task whose answer closes the notebook's own question (Chain.record, at its finish) joins that question
    only then, after its runs, so that membership doesn't count (Chain.task_set, read now, would count it)."""
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='questions'").fetchone():
        return False
    for u in [t, *came_from(c, t)]:
        for q in c.execute("SELECT * FROM questions WHERE lab=? AND (task=? OR EXISTS (SELECT 1 FROM json_each(tasks) j WHERE j.value=?))",
                           (u["lab"], u["id"], u["id"])).fetchall():
            if q["parent"] is None and q["done"] is not None and u["finished"] is not None and q["done"] >= u["finished"] - 1:
                continue                             # the notebook's own question, answered by this work as it finished
            return True
    return False


def limit_reached(c, lab, now: float) -> Optional[dict]:
    """The chain stopped picking at its hours or money limit with questions still waiting: what Needs you says, with an
    estimate from what the waiting questions say they need (minutes of GPU, dollars), or None."""
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='chain_limits'").fetchone():
        return None
    lim = c.execute("SELECT * FROM chain_limits WHERE lab=?", (lab["id"],)).fetchone()
    from .autopilot import on
    from .loop import paused
    if not lim or not lim["started"] or lim["paused"] or paused(lab) or not on(lab):
        return None
    from .modelcalls import lab_spent
    spent = max(0.0, lab_spent(c, lab["id"]) - (lim["spent0"] or 0))
    kind = "budget" if spent >= lim["budget"] else "time" if (now - lim["started"]) / 60 >= lim["hours"] * 60 else None
    if not kind:
        return None
    rows = c.execute("SELECT needs FROM questions WHERE lab=? AND state IN ('queued','asks')", (lab["id"],)).fetchall()
    if not rows:
        return None
    mins = sum(float(m.group(1)) for r in rows for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(?:min|minutes?)\b", r["needs"] or "", re.I))
    mins += 60 * sum(float(m.group(1)) for r in rows for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(?:h|hours?)\b", r["needs"] or "", re.I))
    cash = sum(float(m.group(1)) for r in rows for m in re.finditer(r"\$\s?(\d+(?:\.\d+)?)", r["needs"] or ""))
    return {"kind": kind, "hours": lim["hours"], "budget": lim["budget"], "waiting": len(rows), "started": lim["started"],
            "minutes": round(mins) if mins or cash else None, "dollars": round(cash, 2) if mins or cash else None}


def clean(s, n: int) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1].rsplit(" ", 1)[0] + "…"


def same(a: str, b: str) -> bool:
    k = lambda s: re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
    return k(a) == k(b)


def letters(i: int) -> str:
    out = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        out = chr(97 + r) + out
    return out


def ensure(c) -> None:
    for stmt in SCHEMA.split(";"):
        if stmt.strip():
            c.execute(stmt)
    if "lesson" not in {r["name"] for r in c.execute("PRAGMA table_info(questions)")}:
        c.execute("ALTER TABLE questions ADD COLUMN lesson TEXT")       # what answering it taught, in one plain line


class Chain:
    def __init__(self, hub):
        """hub: store, now, SYSTEM, labs, tasks, lab_changed, narration (optional), nights (optional)."""
        self.hub = hub
        with hub.store.tx() as c:
            ensure(c)
        if self._follow not in hub.store.before_commit:
            hub.store.before_commit.append(self._follow)

    def _follow(self, c) -> None:
        """In every write, just before it commits: a question whose task changed by any path (taken back, its agent
        removed, reassigned, stuck, back to work) follows it now, and on autopilot the next question goes. Only labs
        with such a question are touched; a failed pick never rolls the write back."""
        labs = [r[0] for r in c.execute(
            "SELECT DISTINCT q.lab FROM questions q JOIN lab_tasks t ON t.id=q.task WHERE q.state IN ('working','stuck') AND ("
            "(q.state='working' AND t.status NOT IN ('waiting','working')) OR (q.state='stuck' AND t.status NOT IN ('stuck','stopped')))")]
        for lab_id in labs:
            self.sync(c, lab_id)
            try:
                self.pick(c, lab_id)
            except Exception:
                import logging
                logging.getLogger("relay.chain").exception("the next question in %s didn't start", lab_id)

    # ------------------------------------------------------------ reading
    def lab_of(self, c, lab_id: str):
        return c.execute("SELECT * FROM labs WHERE id=?", (lab_id,)).fetchone()

    def limits(self, c, lab_id: str):
        c.execute("INSERT OR IGNORE INTO chain_limits(lab, budget, hours, every) VALUES (?,?,?,?)", (lab_id, BUDGET, HOURS, EVERY))
        return c.execute("SELECT * FROM chain_limits WHERE lab=?", (lab_id,)).fetchone()

    def limits_ro(self, c, lab_id: str) -> dict:
        r = c.execute("SELECT * FROM chain_limits WHERE lab=?", (lab_id,)).fetchone()
        return dict(r) if r else {"lab": lab_id, "budget": BUDGET, "hours": HOURS, "every": EVERY, "started": None, "spent0": 0,
                                  "seen_at": 0, "paused": 0}

    def used(self, c, lab_id: str, lim: dict) -> dict:
        from .modelcalls import lab_spent
        now = self.hub.now()
        spent = max(0.0, lab_spent(c, lab_id) - (lim["spent0"] or 0)) if lim["started"] else 0.0
        minutes = (now - lim["started"]) / 60 if lim["started"] else 0.0
        results = c.execute("SELECT COUNT(*) FROM questions WHERE lab=? AND state IN ('answered','failed') AND done>?",
                            (lab_id, lim["seen_at"] or 0)).fetchone()[0]
        return {"spent": round(spent, 4), "minutes": round(minutes, 1), "results": results}

    def blocked(self, c, lab, lim: dict, u: Optional[dict] = None) -> Optional[dict]:
        """Why the chain doesn't pick its next question by itself now, or None."""
        from .autopilot import on
        from .loop import paused
        u = u or self.used(c, lab["id"], lim)
        if paused(lab):
            return {"kind": "stopped", "said": "Everything is stopped in this notebook."}
        if lim["paused"]:
            return {"kind": "paused", "said": "Paused. Nothing new starts until you resume it."}
        if lim["started"] and u["spent"] >= lim["budget"]:
            return {"kind": "budget", "said": f"Reached its ${lim['budget']:g} limit."}
        if lim["started"] and u["minutes"] >= lim["hours"] * 60:
            return {"kind": "time", "said": f"Reached its {hours_words(lim['hours'])} limit."}
        if u["results"] >= lim["every"]:
            return {"kind": "checkin", "said": f"{u['results']} result{'' if u['results'] == 1 else 's'} since you last looked."}
        if not on(lab):
            return {"kind": "autopilot", "said": "Autopilot is off: the next question waits for your Go."}
        nights = getattr(self.hub, "nights", None)
        if nights and c.execute("SELECT 1 FROM sqlite_master WHERE name='campaigns'").fetchone() and \
                c.execute("SELECT 1 FROM campaigns WHERE lab=? AND status='running'", (lab["id"],)).fetchone():
            return {"kind": "night", "said": "Tonight's run decides what goes next."}
        return None

    def rows(self, c, lab_id: str) -> list:
        return c.execute("SELECT * FROM questions WHERE lab=? AND state!='dropped' ORDER BY id", (lab_id,)).fetchall()

    def of_task(self, c, n: int):
        return c.execute("SELECT * FROM questions WHERE task=? ORDER BY id DESC LIMIT 1", (n,)).fetchone()

    @staticmethod
    def task_set(c, lab_id: str) -> set:
        """Every task that worked on a question in this lab: their runs are exploring."""
        out = set()
        for r in c.execute("SELECT task, tasks FROM questions WHERE lab=?", (lab_id,)):
            out |= set(json.loads(r["tasks"] or "[]"))
            if r["task"]:
                out.add(r["task"])
        return out

    def for_agent(self, c, lab_id: str, n: int = 8) -> list:
        """The chain in an agent's briefing, short (pointers, not payloads): what's open, then the latest lessons."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='questions'").fetchone():
            return []
        rows = self.rows(c, lab_id)
        if not rows:
            return []
        open_ = [r for r in rows if r["state"] in ("working", "queued", "asks", "stuck")][:n]
        learned = [r for r in rows if r["lesson"]][-3:]
        out = ["Question chain (" + ", ".join(f"{r['label']} {STATE_WORDS.get(r['state'], r['state']).lower()}: {clean(r['text'], 90)}" for r in open_)
               + ")" if open_ else "Question chain: nothing open."]
        if learned:
            out.append("Learned so far: " + " ".join(f"({r['label']}) {r['lesson']}" for r in learned))
        return out

    # ------------------------------------------------------------ adding questions
    def root(self, c, lab, by: Optional[str] = None):
        r = c.execute("SELECT * FROM questions WHERE lab=? AND parent IS NULL ORDER BY id LIMIT 1", (lab["id"],)).fetchone()
        if r:
            return r
        now = self.hub.now()
        text = clean(lab["question"] or lab["name"], TEXT_MAX)
        cur = c.execute("INSERT INTO questions(lab,parent,label,depth,text,state,by,created,updated) VALUES (?,?,?,?,?,?,?,?,?)",
                        (lab["id"], None, "1", 0, text, "open", by, now, now))
        return c.execute("SELECT * FROM questions WHERE id=?", (cur.lastrowid,)).fetchone()

    def _label(self, c, lab_id: str, parent) -> str:
        depth = parent["depth"] + 1
        if depth <= 1:                                # the root's children are numbered on from it: 2, 3, 4…
            top = c.execute("SELECT COUNT(*) FROM questions WHERE lab=? AND depth<=1", (lab_id,)).fetchone()[0]
            return str(top + 1)
        k = c.execute("SELECT COUNT(*) FROM questions WHERE parent=?", (parent["id"],)).fetchone()[0]
        return parent["label"] + (letters(k) if depth == 2 else f".{k + 1}")   # 2a, 2b… then 2a.1, 2a.2…

    def add(self, c, lab, parent, items, by: Optional[str], auto: bool = False, first: bool = False) -> tuple:
        """Add up to RAISE_MAX children under `parent`. Returns (added rows, words for what was left out). auto: the hub's
        own "Why did that fail?"; first: the hub's own "what explains the rest?", ranked ahead of the rest."""
        if not isinstance(items, list):
            raise ChainError("raises: a list of {text, why, needs}.")
        added, left = [], []
        if parent["lab"] != lab["id"]:
            raise ChainError("That question is in another notebook.")
        if parent["depth"] + 1 > DEPTH_MAX:
            return [], [f"question {parent['label']} is {DEPTH_MAX} levels deep already: say it in your result instead"]
        lim = self.limits(c, lab["id"])
        for i, it in enumerate(items[:RAISE_MAX] if not auto else items):
            if isinstance(it, str):
                it = {"text": it}
            if not isinstance(it, dict):
                continue
            text = clean(it.get("text"), TEXT_MAX)
            if not text:
                continue
            if any(same(text, r["text"]) for r in c.execute("SELECT text FROM questions WHERE lab=? AND parent=?", (lab["id"], parent["id"]))) \
                    or any(same(text, r["text"]) for r in c.execute("SELECT text FROM questions WHERE lab=? AND state IN ('queued','asks','working')", (lab["id"],))):
                left.append(f"“{clean(text, 60)}” is already in the chain")
                continue
            if c.execute("SELECT COUNT(*) FROM questions WHERE lab=?", (lab["id"],)).fetchone()[0] >= TOTAL_MAX:
                left.append(f"the chain holds {TOTAL_MAX} questions already")
                break
            if c.execute("SELECT COUNT(*) FROM questions WHERE lab=? AND state IN ('queued','asks')", (lab["id"],)).fetchone()[0] >= OPEN_MAX:
                left.append(f"{OPEN_MAX} questions wait already: answer some first")
                break
            if not auto and not first and c.execute("SELECT COUNT(*) FROM questions WHERE lab=? AND created>? AND why_fail=0 AND parent IS NOT NULL",
                                      (lab["id"], lim["seen_at"] or 0)).fetchone()[0] >= ROUND_MAX:
                left.append(f"{ROUND_MAX} questions were raised since {lab['head']} last looked")
                break
            needs = clean(it.get("needs"), NEEDS_MAX) or None
            now = self.hub.now()
            cur = c.execute("INSERT INTO questions(lab,parent,label,depth,text,why,rank,state,needs,by,why_fail,created,updated) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (lab["id"], parent["id"], self._label(c, lab["id"], parent), parent["depth"] + 1, text,
                             clean(it.get("why"), WHY_MAX) or None, -1 if auto or first else i, "asks" if needs else "queued", needs, by,
                             1 if auto else 0, now, now))
            added.append(c.execute("SELECT * FROM questions WHERE id=?", (cur.lastrowid,)).fetchone())
        if len(items) > RAISE_MAX and not auto:
            left.append(f"only the first {RAISE_MAX} are kept")
        if added:
            self.hub.labs.event(c, lab, "task", f"Question {parent['label']} raised " + ", ".join(f"{r['label']} ({clean(r['text'], 80)})" for r in added),
                                by=by)
        return added, left

    # ------------------------------------------------------------ a task ends
    def needs_lesson(self, c, n: int) -> bool:
        """Is task n working on a question of the chain (so closing it needs its lesson)?"""
        q = self.of_task(c, n)
        return bool(q and q["state"] in ("working", "stuck"))

    def record(self, c, t, raises=None, dead_end: bool = False, lesson: Optional[str] = None) -> Optional[str]:
        """finish_task just wrote task t (done or stuck): its question takes the answer, and what it raised goes under it.
        Words for the agent, or None."""
        q = self.of_task(c, t["id"])
        if q is not None and q["state"] not in ("working", "stuck", "queued"):
            q = None
        raises = raises if isinstance(raises, list) else []
        later = self.followed(c, t, lesson) if q is None else None
        if later is not None:                         # later work the question started: its answer follows it (Q8 at 82%)
            q = later
        if q is None and not raises:
            return None
        lab = self.lab_of(c, t["lab"])
        now = self.hub.now()
        answer = clean(t["summary"] or t["result"], ANSWER_MAX) or None
        said = []
        if later is not None:
            pass                                      # followed() wrote its answer already
        elif q is None:                               # work that wasn't on a question: what it raised goes under the root
            q = self.root(c, lab, t["owner"])
            if q["state"] == "open" and t["status"] == "done":
                c.execute("UPDATE questions SET state='answered', answer=?, lesson=?, task=?, tasks=?, done=?, updated=? WHERE id=?",
                          (answer, clean(lesson, LESSON_MAX) or None, t["id"], json.dumps([t["id"]]), now, now, q["id"]))
        elif t["status"] == "stuck":
            need = json.loads(t["stuck_ask"]) if "stuck_ask" in t.keys() and t["stuck_ask"] else None
            c.execute("UPDATE questions SET state='stuck', answer=?, updated=? WHERE id=?",
                      (clean((need or {}).get("ask") or answer, ANSWER_MAX), now, q["id"]))
        else:
            state = "failed" if dead_end else "answered"
            c.execute("UPDATE questions SET state=?, answer=?, lesson=?, done=?, updated=? WHERE id=?",
                      (state, answer, clean(lesson, LESSON_MAX) or None, now, now, q["id"]))
            self.hub.labs.event(c, lab, "task", f"Question {q['label']} {'didn’t work' if dead_end else 'answered'}: {answer or ''}",
                                by=t["owner"], ref=t["id"])
            if dead_end and not q["why_fail"]:          # a dead end asks why, once: a why that fails doesn't ask why again
                got, _ = self.add(c, lab, q, [{"text": WHY_FAIL, "why": f"Question {q['label']} didn't work; knowing why says what to try next."}],
                                  t["owner"], auto=True)
                if got:
                    said.append(f"Question {got[0]['label']} asks why it failed.")
        q = c.execute("SELECT * FROM questions WHERE id=?", (q["id"],)).fetchone()
        if raises and t["status"] == "done":
            added, left = self.add(c, lab, q, raises, t["owner"])
            if added:
                said.append("Raised " + ", ".join(f"question {r['label']}" + (" (waits for the person's Yes)" if r["state"] == "asks" else "")
                                                  for r in added) + ".")
            if left:
                said.append("Left out: " + "; ".join(left) + ".")
        if q["state"] == "answered" and t["status"] == "done":
            got = self.chase_rest(c, lab, q, t["owner"])          # after its own raises, so their numbers stay as given
            if got:
                said.append(f"It closed only part of it: question {got['label']} asks “{got['text']}” and goes first.")
        return " ".join(said) or None

    def followed(self, c, t, lesson: Optional[str] = None):
        """Task t finished with a real result and came from the work a question started (a hand-off, a run it reads, a
        task given on): that question takes this newer answer, its state and lesson with it. The question, or None."""
        if t["status"] != "done" or t["kind"] != "work" or not (t["summary"] or t["result"] or "").strip():
            return None
        for up in came_from(c, t):
            q = self.of_task(c, up["id"]) or c.execute(
                "SELECT q.* FROM questions q, json_each(q.tasks) j WHERE q.lab=? AND j.value=? ORDER BY q.id DESC LIMIT 1",
                (t["lab"], up["id"])).fetchone()
            if q is None:
                continue
            if q["state"] not in ("answered", "failed") or (q["done"] or 0) > (t["finished"] or 0):
                return None                           # still being worked on (its own task answers it), or already newer
            now = self.hub.now()
            ts = json.loads(q["tasks"] or "[]")
            ts = ts if t["id"] in ts else ts + [t["id"]]
            c.execute("UPDATE questions SET state='answered', answer=?, lesson=COALESCE(?, lesson), tasks=?, done=?, updated=? WHERE id=?",
                      (clean(t["summary"] or t["result"], ANSWER_MAX), clean(lesson, LESSON_MAX) or None, json.dumps(ts), now, now, q["id"]))
            if q["state"] == "failed":                # it worked after all: asking why it failed is moot now
                c.execute("UPDATE questions SET state='dropped', updated=? WHERE parent=? AND why_fail=1 AND state='queued'", (now, q["id"]))
            lab = self.lab_of(c, t["lab"])
            self.hub.labs.event(c, lab, "task", f"Question {q['label']} answered by later work (task {t['id']}): "
                                f"{clean(t['summary'] or t['result'], 160)}", by=t["owner"], ref=t["id"])
            return c.execute("SELECT * FROM questions WHERE id=?", (q["id"],)).fetchone()
        return None

    def chase_rest(self, c, lab, q, by: Optional[str]):
        """An answer that closes only part of the effect raises "Where is the missing N%?" (or "What explains the rest?")
        under it, ranked first, once per question. The new question, or None."""
        ask = missing_part(q["answer"])                # (the notebook's own question isn't chased: its first answer
        if not ask or not q["parent"]:                 # raises its own ranked next questions, which would be pushed back)
            return None
        if any(EXPLAINS.match(r["text"] or "") for r in c.execute("SELECT text FROM questions WHERE parent=?", (q["id"],))):
            return None
        got, _ = self.add(c, lab, q, [{"text": ask, "why": f"Question {q['label']} closed only part of it; the rest is the next thing to explain."}],
                          by, first=True)
        return got[0] if got else None

    def helper_of(self, c, n: int):
        """The lead's task that task n helps with (a part of a chain question it split off), or None."""
        r = c.execute("SELECT from_task FROM lab_tasks WHERE id=?", (n,)).fetchone()
        if not r or not r["from_task"]:
            return None
        return c.execute("SELECT t.* FROM lab_tasks t JOIN questions q ON q.task=t.id WHERE t.id=?", (r["from_task"],)).fetchone()

    def helpers(self, c, n: int) -> list:
        """The parts the lead split task n into: each a task it gave while doing n."""
        return c.execute("SELECT * FROM lab_tasks WHERE from_task=? AND kind='work' AND status!='dropped' AND giver="
                         "(SELECT owner FROM lab_tasks WHERE id=?) ORDER BY id", (n, n)).fetchall()

    def split_ok(self, c, lead_task: int) -> Optional[str]:
        """Why the lead can't split off another part of task lead_task now, or None."""
        open_ = [h for h in self.helpers(c, lead_task) if h["status"] in ("waiting", "working")]
        if len(open_) >= HELPERS_MAX:
            return f"Task {lead_task} already has {HELPERS_MAX} parts working. Wait for one to finish, then split off the next."
        return None

    def helper_given(self, c, lead_task: int, n: int) -> None:
        """A part of a chain question: its runs are exploring, like the question's own (task_set)."""
        q = self.of_task(c, lead_task)
        if q is not None:
            ts = json.loads(q["tasks"] or "[]")
            if n not in ts:
                c.execute("UPDATE questions SET tasks=?, updated=? WHERE id=?", (json.dumps(ts + [n]), self.hub.now(), q["id"]))

    def helper_back(self, c, t) -> None:
        """A part ended: what it found goes back to the lead's task as a note, so the lead gathers it (talk.take)."""
        lead = self.helper_of(c, t["id"])
        if lead is None or t["giver"] != lead["owner"] or t["status"] not in ("done", "stuck", "stopped"):
            return
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='task_notes'").fetchone():
            return
        how = {"done": "found", "stuck": "got stuck", "stopped": "was stopped"}[t["status"]]
        text = f"Part (task {t['id']}, {t['owner']}) {how}: {clean(t['summary'] or t['result'] or t['what'], 300)}"
        by = self.hub.SYSTEM if t["owner"] == lead["owner"] else t["owner"]
        from .talk import RETURNED_EFFECT              # marked as work come back: a lead waiting on a question still reads it
        c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,effect) VALUES (?,?,?,?,?,?,?)",
                  (lead["id"], t["lab"], by, "note", text, self.hub.now(), f"{RETURNED_EFFECT}{t['id']}"))

    def sync(self, c, lab_id: str) -> None:
        """Questions follow their tasks, by whatever path the task changed: taken back and given on (it follows the new
        task), taken back for good or its agent removed (queued again), stuck (waits on you), back to work, or finished
        without finish_task's words (answered with its result)."""
        now = self.hub.now()
        for q in c.execute("SELECT * FROM questions WHERE lab=? AND state IN ('working','stuck') AND task IS NOT NULL", (lab_id,)).fetchall():
            t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (q["task"],)).fetchone()
            if t is None:
                c.execute("UPDATE questions SET state='queued', task=NULL, updated=? WHERE id=?", (now, q["id"]))
                continue
            hops = 0
            while t["status"] == "dropped" and "moved_to" in t.keys() and t["moved_to"] and hops < 10:
                nxt = c.execute("SELECT * FROM lab_tasks WHERE id=?", (t["moved_to"],)).fetchone()
                if not nxt:
                    break
                t, hops = nxt, hops + 1
            if t["id"] != q["task"]:
                ts = json.loads(q["tasks"] or "[]") + [t["id"]]
                c.execute("UPDATE questions SET task=?, tasks=?, updated=? WHERE id=?", (t["id"], json.dumps(ts), now, q["id"]))
            if t["status"] == "dropped":
                c.execute("UPDATE questions SET state='queued', task=NULL, updated=? WHERE id=?", (now, q["id"]))
            elif t["status"] == "stopped" and q["state"] != "stuck":     # a person stopped it: the question waits on them
                c.execute("UPDATE questions SET state='stuck', updated=? WHERE id=?", (now, q["id"]))
            elif t["status"] == "stuck" and q["state"] != "stuck":
                c.execute("UPDATE questions SET state='stuck', answer=?, updated=? WHERE id=?", (clean(t["summary"] or t["result"], ANSWER_MAX), now, q["id"]))
            elif t["status"] in ("waiting", "working") and q["state"] == "stuck":
                c.execute("UPDATE questions SET state='working', updated=? WHERE id=?", (now, q["id"]))
            elif t["status"] == "done":
                c.execute("UPDATE questions SET state='answered', answer=COALESCE(answer, ?), done=?, updated=? WHERE id=? AND state IN ('working','stuck')",
                          (clean(t["summary"] or t["result"], ANSWER_MAX), now, now, q["id"]))
        for q in c.execute("SELECT q.id FROM questions q JOIN lab_tasks t ON t.id=q.task WHERE q.lab=? AND q.state='stuck' AND t.status='done'", (lab_id,)).fetchall():
            c.execute("UPDATE questions SET state='answered', done=?, updated=? WHERE id=?", (now, now, q["id"]))

    def after(self, c, t) -> None:
        """Any task in the lab ended (tasks._finished): bring the chain up to date, and on autopilot go on to the next."""
        if not c.execute("SELECT 1 FROM questions WHERE lab=? LIMIT 1", (t["lab"],)).fetchone():
            return
        self.helper_back(c, t)
        self.sync(c, t["lab"])
        self.pick(c, t["lab"])

    # ------------------------------------------------------------ the next question
    def top(self, c, lab_id: str, asks: bool = False):
        """The next question to pick. `asks` (autopilot): one that needs a GPU, a long run or money is picked too, after
        the queued ones: autopilot's limits and the budget hold its runs, and past one a run waits for the head."""
        return c.execute("SELECT * FROM questions WHERE lab=? AND state IN (%s) ORDER BY approved DESC, state='asks', rank, id LIMIT 1"
                         % ("'queued','asks'" if asks else "'queued'"), (lab_id,)).fetchone()

    def owner_for(self, c, lab, q) -> Optional[str]:
        agents = lambda roles: [r["handle"] for r in c.execute(
            "SELECT m.handle FROM lab_members m JOIN agents a ON a.handle=m.handle AND a.role='agent' WHERE m.lab=? AND m.role IN (%s) "
            "ORDER BY m.joined, m.rowid" % ",".join("?" * len(roles)), (lab["id"], *roles))]
        if q["why_fail"]:
            r = agents(RIVALS)
            if r:
                return r[0]
        lead = agents(("lead",))
        if lead:
            return lead[0]
        anyone = [r["handle"] for r in c.execute("SELECT m.handle FROM lab_members m JOIN agents a ON a.handle=m.handle AND a.role='agent' "
                                                 "WHERE m.lab=? ORDER BY m.joined, m.rowid", (lab["id"],))]
        return anyone[0] if anyone else None

    def pick(self, c, lab_id: str, by: Optional[str] = None, qid: Optional[int] = None) -> Optional[dict]:
        """Give the next question its task. by None: the hub on autopilot, only when nothing blocks it and nothing in the
        chain is being worked on. by a person (their Go, or Yes, run it): that question, now."""
        lab = self.lab_of(c, lab_id)
        if lab is None:
            return None
        lim = dict(self.limits(c, lab_id))
        if by is None:
            if self.blocked(c, lab, lim):
                return None
            if c.execute("SELECT 1 FROM questions WHERE lab=? AND state='working'", (lab_id,)).fetchone():
                return None                           # one at a time: two agents never take the same question
            q = self.top(c, lab_id, asks=True)        # only on autopilot (blocked says so otherwise)
        else:
            q = c.execute("SELECT * FROM questions WHERE id=? AND lab=?", (qid, lab_id)).fetchone()
        if q is None or q["state"] not in ("queued", "asks", "parked"):
            return None
        owner = self.owner_for(c, lab, q)
        if not owner:
            return None
        now = self.hub.now()
        if not c.execute("UPDATE questions SET state='working', updated=? WHERE id=? AND state=?", (now, q["id"], q["state"])).rowcount:
            return None                               # someone took it in the meantime
        if by is None and not lim["started"]:         # the chain starts running on its own: its clock and money count from here
            from .modelcalls import lab_spent
            c.execute("UPDATE chain_limits SET started=?, spent0=? WHERE lab=?", (now, lab_spent(c, lab_id), lab_id))
        parent = c.execute("SELECT label, text, answer FROM questions WHERE id=?", (q["parent"],)).fetchone() if q["parent"] else None
        what = f"Question {q['label']}: {q['text']}"
        brief = (f"This task answers question {q['label']} of the notebook's question chain"
                 + (f", raised by question {parent['label']} (“{clean(parent['text'], 120)}”: {clean(parent['answer'], 200) or 'no answer yet'})" if parent else "")
                 + (f". Why it's asked: {q['why']}" if q["why"] else "") + (f". {lab['head']} said yes to what it needs: {q['needs']}" if q["approved"] and q["needs"] else
                                                                            f". It needs {q['needs']}: on autopilot its runs start inside the notebook's limits, and a run past one waits for {lab['head']}"
                                                                            if q["needs"] else "")
                 + ". " + RULE + (" " + LOOP_RULE if EXPLAINS.match(q["text"] or "") else "") + " " + SPLIT_RULE
                 + " Start the result with the plain answer and its key numbers.")
        from .tasks import TaskError
        try:
            given = self.hub.tasks.give(c, by or self.hub.SYSTEM, lab_id, owner, what, brief=brief)
        except TaskError as e:
            c.execute("UPDATE questions SET state=?, updated=? WHERE id=?", (q["state"], now, q["id"]))
            if by:
                raise ChainError(str(e)) from None
            return None
        n = given["task"]["id"]
        ts = json.loads(q["tasks"] or "[]") + [n]
        c.execute("UPDATE questions SET task=?, tasks=?, updated=? WHERE id=?", (n, json.dumps(ts), now, q["id"]))
        self.hub.lab_changed(c, lab["thread"])
        return {"question": q["label"], "task": n, "owner": owner}

    # ------------------------------------------------------------ the person
    def _head(self, c, me: str, lab_ref):
        lab = self.hub.labs.find(c, me, lab_ref)
        if lab["head"] != me:
            raise ChainError(f"Only the notebook's head ({lab['head']}) decides this.")
        return lab

    def _q(self, c, me: str, qid: int):
        q = c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
        if not q:
            raise ChainError(f"No question {qid}.")
        return q, self._head(c, me, q["lab"])

    def go(self, me: str, qid: int) -> dict:
        """The head's Go (or Yes, run it): this question gets its task now, given by them, so it starts at once."""
        with self.hub.store.tx() as c:
            q, lab = self._q(c, me, qid)
            from .loop import paused
            if paused(lab):
                raise ChainError("Everything is stopped in this notebook. Resume it first.")
            if q["state"] not in ("queued", "asks", "parked"):
                return {"said": f"Question {q['label']} isn't waiting any more."}
            why = self.blocked(c, lab, dict(self.limits(c, lab["id"])))
            if why and why["kind"] in LIMITS:         # past a limit only the bar's one tap goes on: never a question's Go
                raise ChainError(f"{why['said']} {LIMITS[why['kind']]} first, then this question can start.")
            c.execute("UPDATE questions SET approved=1, updated=? WHERE id=?", (self.hub.now(), qid))
            x = self.pick(c, lab["id"], by=me, qid=qid)
            self.hub.labs.event(c, lab, "task", f"{me} said go to question {q['label']}.", by=me)
            self.hub.lab_changed(c, lab["thread"])
        if not x:
            return {"said": "Nobody in the notebook can take it: add an agent first."}
        return {"said": f"Question {q['label']} goes to {x['owner']}", **x}

    def not_yet(self, me: str, qid: int) -> dict:
        with self.hub.store.tx() as c:
            q, lab = self._q(c, me, qid)
            if q["state"] not in ("queued", "asks"):
                return {"said": f"Question {q['label']} isn't waiting any more."}
            c.execute("UPDATE questions SET state='parked', updated=? WHERE id=?", (self.hub.now(), qid))
            self.hub.labs.event(c, lab, "task", f"{me} said not yet to question {q['label']}.", by=me)
            self.hub.lab_changed(c, lab["thread"])
        return {"said": f"Question {q['label']} set aside"}

    def set_limits(self, me: str, lab_ref, budget=None, hours=None, every=None, paused=None) -> dict:
        with self.hub.store.tx() as c:
            lab = self._head(c, me, lab_ref)
            self.limits(c, lab["id"])
            ch = []
            if budget is not None:
                c.execute("UPDATE chain_limits SET budget=? WHERE lab=?", (float(budget), lab["id"])); ch.append(f"${float(budget):g}")
            if hours is not None:
                c.execute("UPDATE chain_limits SET hours=? WHERE lab=?", (float(hours), lab["id"])); ch.append(hours_words(float(hours)))
            if every is not None:
                c.execute("UPDATE chain_limits SET every=? WHERE lab=?", (int(every), lab["id"])); ch.append(f"checks in every {int(every)} results")
            if paused is not None:
                c.execute("UPDATE chain_limits SET paused=? WHERE lab=?", (1 if paused else 0, lab["id"])); ch.append("paused" if paused else "resumed")
            if ch:
                self.hub.labs.event(c, lab, "settings", f"{me} set the question chain: " + ", ".join(ch) + ".", by=me)
            x = self.pick(c, lab["id"])
            self.hub.lab_changed(c, lab["thread"])
        return {"said": "Paused" if paused else "Saved", "picked": x}

    def keep_going(self, me: str, lab_ref, limit: str) -> dict:
        """The one tap on a reached limit: as much again from now (money or time), or 'I've looked' (a check-in)."""
        with self.hub.store.tx() as c:
            lab = self._head(c, me, lab_ref)
            lim = self.limits(c, lab["id"])
            from .modelcalls import lab_spent
            if limit == "budget":                     # another as much: the money counts from now
                c.execute("UPDATE chain_limits SET spent0=?, started=COALESCE(started, ?) WHERE lab=?", (lab_spent(c, lab["id"]), self.hub.now(), lab["id"]))
            elif limit == "time":                     # another as long: the clock counts from now
                c.execute("UPDATE chain_limits SET started=? WHERE lab=?", (self.hub.now(), lab["id"]))
            elif limit == "checkin":
                c.execute("UPDATE chain_limits SET seen_at=? WHERE lab=?", (self.hub.now(), lab["id"]))
            elif limit == "paused":
                c.execute("UPDATE chain_limits SET paused=0 WHERE lab=?", (lab["id"],))
            else:
                raise ChainError("limit: budget, time, checkin or paused.")
            self.hub.labs.event(c, lab, "settings", f"{me} let the question chain keep going ({limit}).", by=me)
            x = self.pick(c, lab["id"])
            self.hub.lab_changed(c, lab["thread"])
        return {"said": "Keeps going", "picked": x}

    # ------------------------------------------------------------ the screen
    def view(self, me: str, lab_ref) -> dict:
        with self.hub.store.ro() as c:
            lab = self.hub.labs.find(c, me, lab_ref)
            hidden = set() if lab["head"] == me else self.hub.labs.blind_hidden(c, self.hub.labs.out(c, lab, me), me)["tasks"]
            lim = self.limits_ro(c, lab["id"])
            u = self.used(c, lab["id"], lim)
            why = self.blocked(c, lab, lim, u)
            rows = self.rows(c, lab["id"])
            from .autopilot import on as on_
            auto = on_(lab)
            tasks = {}
            ids = {r["task"] for r in rows if r["task"]} | {n for r in rows for n in json.loads(r["tasks"] or "[]")}
            for n in ids:
                t = c.execute("SELECT id, owner, status, started, created FROM lab_tasks WHERE id=?", (n,)).fetchone()
                if t:
                    tasks[n] = dict(t)
            runs_of = {}
            if ids and c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
                for x in c.execute("SELECT id, task, status FROM experiments WHERE task IN (%s)" % ",".join("?" * len(ids)), tuple(ids)):
                    runs_of.setdefault(x["task"], []).append({"ref": x["id"], "status": x["status"]})
            if ids and c.execute("SELECT 1 FROM sqlite_master WHERE name='code_runs'").fetchone():
                for x in c.execute("SELECT id, task, exit_code FROM code_runs WHERE task IN (%s)" % ",".join("?" * len(ids)), tuple(ids)):
                    runs_of.setdefault(x["task"], []).append({"ref": f"code_run:{x['id']}", "status": "done" if x["exit_code"] == 0 else "failed"})
            checks = {}
            if ids:
                for k in c.execute("SELECT id, owner, checks, verdict, status FROM lab_tasks WHERE kind='check' AND checks IN (%s) AND status!='dropped'"
                                   % ",".join("?" * len(ids)), tuple(ids)):
                    checks.setdefault(k["checks"], []).append({"task": k["id"], "by": k["owner"], "verdict": k["verdict"], "status": k["status"]})
            out = []
            for r in rows:
                ts = [n for n in json.loads(r["tasks"] or "[]") if n not in hidden]
                state = r["state"]
                if state == "asks" and auto:          # on autopilot it is picked like the rest: nothing to say yes to
                    state = "queued"
                t = tasks.get(r["task"]) if r["task"] not in hidden else None
                runs = [x for n in ts for x in runs_of.get(n, [])]
                if state == "working" and any(x["status"] == "running" for x in runs_of.get(r["task"], [])):
                    state = "running"
                progress = self.progress(c, r["task"]) if state in ("working", "running") and t else None
                out.append({"id": r["id"], "parent": r["parent"], "label": r["label"], "depth": r["depth"], "text": r["text"],
                            "why": r["why"], "state": state, "word": STATE_WORDS.get(state, state),
                            "answer": r["answer"] if r["task"] not in hidden else None,
                            "lesson": r["lesson"] if r["task"] not in hidden else None, "needs": r["needs"], "by": r["by"],
                            "task": r["task"] if t else None, "owner": t["owner"] if t else None,
                            "since": (t["started"] or t["created"]) if t and state in ("working", "running") else None,
                            "runs": runs[-4:], "checks": [k for n in ts for k in checks.get(n, [])][-3:], "why_fail": bool(r["why_fail"]),
                            "rank": r["rank"], "approved": bool(r["approved"]), "progress": progress})
            from .autopilot import on as on_
            nxt = self.top(c, lab["id"], asks=on_(lab))          # what pick takes next: on autopilot, an asking question too
            talk = self.talk(c, lab, me, hidden, {n: r["label"] for r in rows for n in json.loads(r["tasks"] or "[]")})
            live = [{"who": q["owner"], "label": q["label"], "state": q["state"]} for q in out if q["state"] in ("working", "running") and q["owner"]]
            from .autopilot import on
            return {"lab": lab["id"], "head": lab["head"], "autopilot": on(lab), "questions": out, "next": nxt["id"] if nxt else None,
                    "talk": talk, "live": live,
                    "limits": {"budget": lim["budget"], "hours": lim["hours"], "every": lim["every"], "paused": bool(lim["paused"]),
                               "started": lim["started"], **u},
                    "blocked": why, "explore_tasks": sorted(n for n in self.task_set(c, lab["id"]) if n not in hidden)}

    def progress(self, c, n: int) -> Optional[str]:
        """A run going now in the work of task n (its own, its parts', what they handed on), in its own numbers: its title
        and the last "12 of 90" it printed. None when nothing runs."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
            return None
        ids = [n] + [t["id"] for t in work_from(c, n)]
        x = c.execute("SELECT title, log FROM experiments WHERE status='running' AND task IN (%s) ORDER BY started DESC LIMIT 1"
                      % ",".join("?" * len(ids)), ids).fetchone()
        if not x:
            return None
        done = re.findall(r"\b(\d+)\s*(?:of|/)\s*(\d+)\b", (x["log"] or "")[-4000:])
        done = [d for d in done if 0 < int(d[1]) and int(d[0]) <= int(d[1])]
        return clean(x["title"], 120) + (f" · {done[-1][0]} of {done[-1][1]} done" if done else " · running")

    def talk(self, c, lab, me: str, hidden: set, label_of: dict, limit: int = 40) -> list:
        """What the team said, newest last: each hand-off (who asked whom, in the giver's own line or the ask), each
        answer back (the finisher's line, else its result's first line), each note a person wrote on a task and each
        question an agent asked. Only lines already in the record: nothing is written here. Short, with pointers."""
        system = self.hub.SYSTEM
        said = {}
        for r in c.execute("SELECT ref, say, outcome FROM narration WHERE lab=? AND ref LIKE 'task:%'", (lab["id"],)) \
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='narration'").fetchone() else []:
            said[r["ref"]] = r
        people = {r["handle"] for r in c.execute("SELECT handle FROM agents WHERE role='human'")}
        out = []
        rows = c.execute("SELECT id, owner, giver, what, summary, status, created, finished, kind, verdict FROM lab_tasks WHERE lab=? "
                         "AND status!='dropped' ORDER BY id DESC LIMIT ?", (lab["id"], limit)).fetchall()
        for t in rows:
            if t["id"] in hidden:
                continue
            n = said.get(f"task:{t['id']}")
            about = label_of.get(t["id"])
            if t["giver"] != system and t["giver"] != t["owner"] and not (about and t["giver"] in people and (t["what"] or "").startswith("Question ")):
                # (the head's Go on a question isn't talk: the live line and the chain say who took it)
                out.append({"at": t["created"], "by": t["giver"], "to": t["owner"], "text": clean((n["say"] if n and n["say"] else None) or t["what"], 280),
                            "task": t["id"], "about": about, "kind": "ask"})
            if t["status"] in ("done", "stuck") and t["finished"]:
                to = t["giver"] if t["giver"] not in (system,) and t["giver"] not in people else lab["head"]
                text = (n["outcome"] if n and n["outcome"] else None) or t["summary"]
                if t["kind"] == "check" and t["verdict"]:
                    text = f"{({'holds': 'It holds', 'partly': 'It partly holds', 'fails': 'It does not hold'}).get(t['verdict'], t['verdict'])}. {text or ''}"
                if text:                       # an answer can be long now (narrate.whole): whole sentences, the rest a press away on its task
                    from .narrate import sentences
                    out.append({"at": t["finished"], "by": t["owner"], "to": to, "text": sentences(text, 280), "task": t["id"], "about": about,
                                "kind": "stuck" if t["status"] == "stuck" else "answer"})
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='task_notes'").fetchone():
            for x in c.execute("SELECT n.task, n.by, n.kind, n.text, n.at, t.owner FROM task_notes n JOIN lab_tasks t ON t.id=n.task "
                               "WHERE n.lab=? AND n.kind!='result' AND NOT (COALESCE(n.effect,'') LIKE 'file:%' OR "
                               "COALESCE(n.effect,'') LIKE 'import:%') ORDER BY n.id DESC LIMIT ?", (lab["id"], limit)):
                if x["task"] in hidden:
                    continue
                to = x["owner"] if x["by"] != x["owner"] else lab["head"]
                out.append({"at": x["at"], "by": x["by"], "to": to, "text": clean(x["text"], 280), "task": x["task"],
                            "about": label_of.get(x["task"]), "kind": x["kind"]})
        out.sort(key=lambda m: m["at"] or 0)
        return out[-limit:]


def hours_words(h: float) -> str:
    if h < 1:
        return f"{round(h * 60)} min"
    return f"{h:g} hour" + ("" if h == 1 else "s")


class LimitsIn(BaseModel):
    budget: Optional[float] = Field(default=None, gt=0, le=1000)
    hours: Optional[float] = Field(default=None, gt=0, le=72)
    every: Optional[int] = Field(default=None, ge=1, le=50)
    paused: Optional[bool] = None


class KeepIn(BaseModel):
    limit: str


def mount(app, auth, chain: Chain) -> None:
    def run(fn, *a):
        try:
            return fn(*a)
        except ChainError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:
            if type(e).__name__ in ("LabError", "TaskError"):
                raise HTTPException(400, str(e)) from None
            raise

    def person(me):
        if me["role"] != "human":
            raise HTTPException(403, "Only a person decides this.")
        return me["handle"]

    @app.get("/labs/{lab_id}/chain")
    def view(lab_id: str, me: dict = Depends(auth)):
        """The notebook's question chain, what the team said, and the chain's limits: one read for the screen."""
        return run(chain.view, me["handle"], lab_id)

    @app.post("/questions/{qid}/go")
    def go(qid: int, me: dict = Depends(auth)):
        return run(chain.go, person(me), qid)

    @app.post("/questions/{qid}/not-yet")
    def not_yet(qid: int, me: dict = Depends(auth)):
        return run(chain.not_yet, person(me), qid)

    @app.put("/labs/{lab_id}/chain")
    def limits(lab_id: str, body: LimitsIn, me: dict = Depends(auth)):
        return run(chain.set_limits, person(me), lab_id, body.budget, body.hours, body.every, body.paused)

    @app.post("/labs/{lab_id}/chain/keep-going")
    def keep(lab_id: str, body: KeepIn, me: dict = Depends(auth)):
        return run(chain.keep_going, person(me), lab_id, body.limit)
