"""The question chain: every answer raises the next questions, and the work keeps going on its own, inside limits.

A notebook keeps a tree of questions. Its root is the notebook's question; an agent finishing a task adds the questions
its answer raised (finish_task's `raises`, or the `questions` tool mid-task), ranked by the order it gives them, each with
why it's worth asking. A question an agent's work couldn't answer (finish_task's `dead_end`) raises one "Why did that
fail?" child by itself, so a dead end becomes the next thing to look at instead of a stop.

States: queued, working (its task is open; "running now" while its task has a run going), answered, failed ("didn't
work"), asks (waits on you: it needs a GPU, a long run or real money, so it waits for Yes, run it / Not yet), stuck (its
task is stuck on the person), parked (Not yet), dropped.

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
LIMITS = {"budget": "Keep going with another as much money", "time": "Keep going for another as long",
          "checkin": "Look over the results and keep going"}     # what a person's Go can't step past

RULE = ("Close every question with `lesson`: what it teaches, in one plain sentence anyone can follow (\"Deep layers need "
        "more examples to compare fairly, because they fire less often.\"). Answer fast: start with the cheapest probe that "
        "could answer it, and don't load more than the question needs. Dig with code. Before you settle on an answer, probe the data and models with short exploring scripts (run_code "
        "in the cloud, else run_experiment): look at the data's shape, a few examples, a quick baseline, a plot. Each finding "
        "raises the next questions: when you finish, give finish_task `raises`, up to 3 next questions ranked best first, each "
        "with `why` it's worth asking, and `needs` when answering it needs a GPU, a run over 30 minutes or real money (the "
        "person then says Yes or Not yet). If your approach didn't work, say so with `dead_end`: a \"Why did that fail?\" "
        "question follows by itself, so a dead end is the next thing to look at. Work on a question is exploring: its runs count "
        "toward no idea's verdict. A finding that should count becomes an idea with a declared test (propose_hypothesis).")
TALK_RULE = ("Talk to your teammates in plain words when it helps the work (\"Can you check my matching isn't unfair to deep "
             "layers?\"): give_task's `say` and your results are read by the person too, as the team's talk.")

RAISES_SCHEMA = {"type": "array", "maxItems": RAISE_MAX, "description": (
    "Up to 3 questions this answer raises, best first: each {text, why, needs}. text: the question in plain words. why: "
    "one line on why it's worth asking now. needs: only when answering it needs a GPU, a run over 30 minutes or real money "
    "(\"the graphics card, about 20 minutes\"): the person says Yes or Not yet first."),
    "items": {"type": "object", "properties": {"text": {"type": "string"}, "why": {"type": "string"}, "needs": {"type": "string"}},
              "required": ["text"], "additionalProperties": False}}
LESSON_SCHEMA = {"type": "string", "description": (
    "Required when your task answers a question of the chain (answered or didn't work): what this teaches, one plain "
    "sentence with no jargon (\"Deep layers need more examples to compare fairly, because they fire less often.\").")}
DEAD_END_SCHEMA = {"type": "boolean", "description": (
    "True when your approach didn't work (a dead end, not a result). A \"Why did that fail?\" question follows by itself.")}


class ChainError(Exception):
    pass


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
            "(q.state='working' AND t.status NOT IN ('waiting','working')) OR (q.state='stuck' AND t.status!='stuck'))")]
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

    def task_set(self, c, lab_id: str) -> set:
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

    def add(self, c, lab, parent, items, by: Optional[str], auto: bool = False) -> tuple:
        """Add up to RAISE_MAX children under `parent`. Returns (added rows, words for what was left out)."""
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
            if not auto and c.execute("SELECT COUNT(*) FROM questions WHERE lab=? AND created>? AND why_fail=0 AND parent IS NOT NULL",
                                      (lab["id"], lim["seen_at"] or 0)).fetchone()[0] >= ROUND_MAX:
                left.append(f"{ROUND_MAX} questions were raised since {lab['head']} last looked")
                break
            needs = clean(it.get("needs"), NEEDS_MAX) or None
            now = self.hub.now()
            cur = c.execute("INSERT INTO questions(lab,parent,label,depth,text,why,rank,state,needs,by,why_fail,created,updated) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (lab["id"], parent["id"], self._label(c, lab["id"], parent), parent["depth"] + 1, text,
                             clean(it.get("why"), WHY_MAX) or None, -1 if auto else i, "asks" if needs else "queued", needs, by,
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
        if q is None and not raises:
            return None
        lab = self.lab_of(c, t["lab"])
        now = self.hub.now()
        answer = clean(t["summary"] or t["result"], ANSWER_MAX) or None
        said = []
        if q is None:                                 # work that wasn't on a question: what it raised goes under the root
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
        return " ".join(said) or None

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
        self.sync(c, t["lab"])
        self.pick(c, t["lab"])

    # ------------------------------------------------------------ the next question
    def top(self, c, lab_id: str):
        return c.execute("SELECT * FROM questions WHERE lab=? AND state='queued' ORDER BY approved DESC, rank, id LIMIT 1", (lab_id,)).fetchone()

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
            q = self.top(c, lab_id)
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
                 + (f". Why it's asked: {q['why']}" if q["why"] else "") + (f". {lab['head']} said yes to what it needs: {q['needs']}" if q["approved"] and q["needs"] else "")
                 + ". " + RULE + " Start the result with the plain answer and its key numbers.")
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
                t = tasks.get(r["task"]) if r["task"] not in hidden else None
                runs = [x for n in ts for x in runs_of.get(n, [])]
                if state == "working" and any(x["status"] == "running" for x in runs_of.get(r["task"], [])):
                    state = "running"
                out.append({"id": r["id"], "parent": r["parent"], "label": r["label"], "depth": r["depth"], "text": r["text"],
                            "why": r["why"], "state": state, "word": STATE_WORDS.get(state, state),
                            "answer": r["answer"] if r["task"] not in hidden else None,
                            "lesson": r["lesson"] if r["task"] not in hidden else None, "needs": r["needs"], "by": r["by"],
                            "task": r["task"] if t else None, "owner": t["owner"] if t else None,
                            "since": (t["started"] or t["created"]) if t and state in ("working", "running") else None,
                            "runs": runs[-4:], "checks": [k for n in ts for k in checks.get(n, [])][-3:], "why_fail": bool(r["why_fail"]),
                            "rank": r["rank"], "approved": bool(r["approved"])})
            nxt = self.top(c, lab["id"])
            talk = self.talk(c, lab, me, hidden, {n: r["label"] for r in rows for n in json.loads(r["tasks"] or "[]")})
            live = [{"who": q["owner"], "label": q["label"], "state": q["state"]} for q in out if q["state"] in ("working", "running") and q["owner"]]
            from .autopilot import on
            return {"lab": lab["id"], "head": lab["head"], "autopilot": on(lab), "questions": out, "next": nxt["id"] if nxt else None,
                    "talk": talk, "live": live,
                    "limits": {"budget": lim["budget"], "hours": lim["hours"], "every": lim["every"], "paused": bool(lim["paused"]),
                               "started": lim["started"], **u},
                    "blocked": why, "explore_tasks": sorted(n for n in self.task_set(c, lab["id"]) if n not in hidden)}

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
                if text:
                    out.append({"at": t["finished"], "by": t["owner"], "to": to, "text": clean(text, 280), "task": t["id"], "about": about,
                                "kind": "stuck" if t["status"] == "stuck" else "answer"})
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='task_notes'").fetchone():
            for x in c.execute("SELECT n.task, n.by, n.kind, n.text, n.at, t.owner FROM task_notes n JOIN lab_tasks t ON t.id=n.task "
                               "WHERE n.lab=? AND n.kind!='result' ORDER BY n.id DESC LIMIT ?", (lab["id"], limit)):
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
