"""Talking with agents while they work: a person's notes on a task, and an agent's questions for a person.

A person replies on an agent's cell. What the reply does depends on where the task is:
- waiting or working: a note for the agent, delivered mid-task (with its next tool result, in its briefing and, for an
  agent BouncingMoon runs, in its next model turn). While the agent has a question open, the reply is its answer;
- done: the task goes back to the agent with the note (what Send back did);
- stuck: the agent tries again, with the note (what Retry did);
- to another member: the task goes to them, with the note (what Give to another agent did).

An agent asks a person with ask_person: a question and up to four quick answers to tap. A question to a person always
waits for them, whatever the agent asked for and whether autopilot is on: working with a person means not deciding for
them. The asking task stops on it, and the answer makes the task its turn again, so a helper wakes its app and
BouncingMoon starts a hosted agent again. During an overnight run only that task parks; the night's other tasks go on.
(A model proposal, choose.py, is the hub's own question about a task's model: it keeps its own rules.) The question
shows on the agent's own cell, in Next step and Now, and as a "needs you" notification (needs.py).

Nothing closes a person's question silently. A newer question never replaces an older one. An agent that finishes its
task with its question still open went ahead without the answer: that is kept on the question (went_ahead, what it
did), and an answer that comes later sends the task back as a correction. A task that gets stuck or is taken back
closes its questions with the reason kept on them (effect).

A note only ever goes to the task's owner, about its own task. A person reaches only the tasks they can see (in a blind
step, nobody else's work, labs.blind_hidden), and only as the lab's head, the task's giver or the agent's own person.
"""
from __future__ import annotations

import json
import re
from typing import Optional

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

SCHEMA = """
-- what was said on a task while it ran: a person's note to the agent, the agent's question for a person, the answer
CREATE TABLE IF NOT EXISTS task_notes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, task INTEGER NOT NULL, lab TEXT NOT NULL, by TEXT NOT NULL, kind TEXT NOT NULL,
  text TEXT NOT NULL, at REAL NOT NULL, delivered REAL, effect TEXT, options TEXT, blocking INTEGER NOT NULL DEFAULT 0,
  ask_for TEXT, answers INTEGER, closed REAL);
CREATE INDEX IF NOT EXISTS task_notes_by_task ON task_notes(task, id);
CREATE INDEX IF NOT EXISTS task_notes_by_lab ON task_notes(lab, kind);
"""
NOTE_MAX = 2000            # characters in a note
QUESTION_MAX = 600         # in an agent's question
OPTIONS_MAX = 4            # quick answers to tap
OPTION_MAX = 80
ASKS_OPEN_MAX = 3          # questions one task may have waiting at once
OPEN = ("waiting", "working")
ASKABLE = OPEN + ("done",)        # an agent's question stays answerable after its task is done: the answer sends it back
ASKABLE_SQL = "('waiting','working','done')"
# a question asking to go ahead with a run: a button "Approve and run", or "Run the test?", "Shall I submit the trial?"
RUN_OPT = re.compile(r"^\s*(?:approve|run it|run|yes,? run|submit|launch|go ahead|start)\b", re.I)          # a button that says go
RUN_ASK = re.compile(r"^\s*(?:(?:shall|should|can|may) I |do you want me to |ok to |okay to )?(?:run|submit|launch|start)\b[^?]*\?", re.I)



def run_refs(blocks) -> list:
    """The runs a show's buttons would approve (approve_run), each once."""
    try:
        bl = json.loads(blocks or "[]") if isinstance(blocks, str) else (blocks or [])
    except ValueError:
        return []
    return list(dict.fromkeys(o["action"]["ref"] for b in bl if isinstance(b, dict) and b.get("type") == "choices"
                              for o in b.get("options") or [] if isinstance(o, dict) and isinstance(o.get("action"), dict)
                              and o["action"].get("kind") == "approve_run" and o["action"].get("ref")))

RUN_ID_IN = re.compile(r"\bex_[0-9a-f]{6,16}\b")
OK_ASK = re.compile(r"\b(?:approve|decline|ok|okay|go[- ]ahead|say (?:go|yes)|submit|launch)\b", re.I)    # an ask for an OK (or a No)
# a choice that only puts the decision off: with every real option's run or idea decided, nothing is left to choose
PUT_OFF = re.compile(r"^\s*(?:not (?:yet|now)|no(?:t this one)?|later|skip|cancel|decline|wait|hold off|leave it|don'?t)\b", re.I)
GONE_WORDS = {"declined": "was declined", "superseded": "was replaced", "stopped": "was stopped", "failed": "ran and failed",
              "timed_out": "ran out of time", "done": "ran", "approved": "was approved", "running": "is running"}
GONE_ALL = {"declined": "declined", "superseded": "replaced", "stopped": "stopped", "failed": "run, and failed", "timed_out": "out of time",
            "done": "run", "approved": "approved", "running": "running"}


def _decided_runs(c, ids) -> Optional[list]:
    """Runs `ids` as (status, title), or None when one of them still waits for an OK (or isn't there to tell)."""
    ids = list(dict.fromkeys(ids))
    if not ids or not c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
        return None
    st = [(r["status"], r["title"]) for r in c.execute(f"SELECT status, title FROM experiments WHERE id IN ({','.join('?' * len(ids))})", ids)]
    return st if len(st) == len(ids) and all(x[0] != "proposed" for x in st) else None


def _decided_words(st: list, held: int = 0) -> str:
    """What became of what an ask was about, in a few words: "the run “Locked test v5” ran and failed", "the 3 runs it
    named were all declined"."""
    if held:
        return "the work it asked you to OK was decided" if not st else "the runs and hand-offs it asked about were decided"
    if len(st) == 1:
        t, w = gist(st[0][1], 6).rstrip(".,;:…"), GONE_WORDS.get(st[0][0], "was decided")
        return f"the run “{t}” {w}" if t else f"the run {w}"
    words = {GONE_ALL.get(x[0], "decided") for x in st}
    return f"the {len(st)} runs it named were all " + (words.pop() if len(words) == 1 else "decided")


def closing_settled(c, t, ask: Optional[str]) -> Optional[str]:
    """A finished task's closing ask whose every target is decided: the runs it proposed (when it asks about a run) and
    any run it names by id, and the hand-offs its Approve would OK. Then nothing its Approve does is left, so it no longer
    waits on the person: what became of them, in words. None while any still waits, when the ask acts on nothing the
    hub can see, or when it isn't an ask to OK at all: a question ("tell me whether to retry ex_… with other data") or
    a choice between options waits for the person, always, whatever became of the runs it names."""
    if not OK_ASK.search(ask or "") or ask_choices(ask):
        return None
    runs = c.execute("SELECT id FROM experiments WHERE task=?", (t["id"],)).fetchall() \
        if proposes_run(t["result"] or "") and c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone() else []
    ids = [r["id"] for r in runs] + RUN_ID_IN.findall(ask or "")
    hands = Talk.handed_on(c, t["id"], held_only=False)
    if not ids and not hands:
        return None
    if any(h["held"] == "handoff" and h["status"] in ("waiting", "working") for h in hands):
        return None
    st = _decided_runs(c, ids) if ids else []
    if st is None:
        return None
    return _decided_words(st, held=len(hands))


def settled_asks(c, task_ids) -> dict:
    """The open questions on these finished tasks whose buttons act on runs or ideas (show.py's approve_run, lock_idea)
    that are all decided since: question id -> what became of them. A question without such buttons isn't here: it
    waits. Nor is one on a task still open: its agent may be stopped for the answer (blocked), so it waits too."""
    ids = [int(i) for i in task_ids]
    if not ids or not c.execute("SELECT 1 FROM sqlite_master WHERE name='task_shows'").fetchone():
        return {}
    out = {}
    q = ",".join("?" * len(ids))
    for s in c.execute(f"SELECT s.ask, s.blocks FROM task_shows s JOIN task_notes n ON n.id=s.ask JOIN lab_tasks t ON t.id=s.task"
                       f" WHERE s.task IN ({q}) AND t.status='done' AND n.closed IS NULL AND (s.blocks LIKE '%approve_run%' OR s.blocks LIKE '%lock_idea%')", ids):
        try:
            opts = [o for b in json.loads(s["blocks"] or "[]") if isinstance(b, dict) and b.get("type") == "choices"
                    for o in b.get("options") or []]
        except ValueError:
            continue
        acts = [o["action"] for o in opts if isinstance(o, dict) and isinstance(o.get("action"), dict)]
        # every option must be about those runs and ideas, or only put it off: another action, or other words to send,
        # is still a live answer, and the question waits for it
        if any(not (isinstance(o, dict) and isinstance(o.get("action"), dict) and o["action"].get("kind") in ("approve_run", "lock_idea"))
               and not PUT_OFF.search(o.get("label") if isinstance(o, dict) else str(o)) for o in opts):
            continue
        runs = [a.get("ref") for a in acts if a.get("kind") == "approve_run" and a.get("ref")]
        drafts = [a.get("ref") for a in acts if a.get("kind") == "lock_idea" and a.get("ref")]
        if not runs and not drafts:
            continue
        st = _decided_runs(c, runs) if runs else []
        if st is None:
            continue
        if drafts:
            dq = list(dict.fromkeys(drafts))
            got = [r["status"] for r in c.execute(f"SELECT status FROM idea_drafts WHERE id IN ({','.join('?' * len(dq))})", dq)] \
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='idea_drafts'").fetchone() else []
            if len(got) != len(dq) or any(x in ("drafting", "ready") for x in got):
                continue
            words = "the idea was " + ("locked" if all(x == "locked" for x in got) else "decided")
            out[s["ask"]] = words if not runs else _decided_words(st) + ", and " + words
        else:
            out[s["ask"]] = _decided_words(st)
    return out


# a question that asks the person for an id the hub already has ("paste the run id", "which ex_…")
ASKS_FOR_ID = re.compile(r"\b(paste|give|send|share|provide|need|which)\b[^?.]{0,40}\b(run|experiment)[ -]?ids?\b|\b(run|experiment)[ -]?ids?\b[^?.]{0,30}\b(didn't come|missing|isn't there)|starts with ex_|\bex_(…|\.\.\.)", re.I)
ASKS_FOR_ANY_ID = re.compile(r"\b(paste|give|send|share|provide|tell)\b[^?.]{0,40}\b(run|experiment|v\d+|version)(?:'s)?\b[^?.]{0,20}\bids?\b", re.I)   # "paste the v2 id"


def asks_run_id(text: str) -> bool:
    """Words asking a person for a run's id, which the hub always has (Dec 18: "I can't open the v2 stitching run …
    Can you paste the v2 id" got through the narrower rule)."""
    return bool(ASKS_FOR_ID.search(text or "") or ASKS_FOR_ANY_ID.search(text or ""))

# the head's answer to a task stuck on "own papers only" that opens other sources: a short, whole yes, never a phrase in a sentence
OPEN_SOURCES = re.compile(r"(yes,? )?(open|allow|approve)( (it|them|outside sources|other sources|sources|the sources))?[.!]?")

class TalkError(Exception):
    pass


class ReplyIn(BaseModel):
    text: str = Field(min_length=1, max_length=NOTE_MAX)
    ok: Optional[list[int]] = Field(default=None, max_length=20)    # Approve under a finished task: the hand-offs it stands for
    to: Optional[str] = Field(default=None, max_length=40)        # another member: the task goes to them
    ask: Optional[int] = None                                       # the question this answers (else the newest open one)


ANSWERISH = re.compile(r"^\s*(yes|yeah|yep|no|nope|ok|okay|sure|approved?|go( ahead)?|do it|use|pick|option|the (first|second|"
                       r"third|last)|both|all|none|agreed|fine|continue|proceed|sounds good|that one|this one)\b", re.I)
CONTEXT_WORDS = 12         # a message this short reads as an answer to what's open, not a task of its own


def answerish(text: str) -> bool:
    """A message that reads like an answer ("approved all", "use open router") rather than a task of its own."""
    t = " ".join((text or "").split())
    return bool(t) and (len(t.split(" ")) <= CONTEXT_WORDS or bool(ANSWERISH.match(t)))


# a question about where the notebook stands ("what's next?", "status", "where are we", "summarise"): never an answer to
# whichever task happens to be waiting. It goes to the lead as a new ask, with the Next step and what's open (status_context).
STATUS = re.compile(
    r"^\s*(?:(?:so|ok|okay|and|hey|hi|right|well|alright)[,!]?\s+)?(?:"
    r"(?:what(?:'|\u2019)?s|what\s+is|whats)\s+(?:next|now|up|new|left|going\s+on|happening|the\s+(?:status|plan|next\s+step|state|latest)|our\s+status)"
    r"|what\s+(?:now|next)|now\s+what|next\s+steps?|status(?:\s+(?:update|check|report))?|where\s+(?:are\s+we|do\s+we\s+stand|are\s+things|is\s+it|is\s+this)"
    r"|summari[sz]e|summary|recap|progress|update\s+me|catch\s+me\s+up|any\s+(?:news|updates?|progress)|how(?:'|\u2019)?s\s+it\s+going|how\s+is\s+it\s+going"
    r"|how\s+are\s+(?:we|things)\s+doing|what\s+(?:should|do|can|shall)\s+(?:i|we)\s+do(?:\s+(?:next|now))?|what\s+did\s+(?:we|you|they)\s+find"
    r"|what(?:\s+have|(?:'|\u2019)ve)\s+(?:you|we)\s+(?:got|found|learned)|what\s+do\s+(?:we|you)\s+(?:have|know))"
    r"(?:\b|$)", re.I)
STATUS_WORDS = 8           # longer than this, it is a task of its own, whatever its first words


def status_question(text: str) -> bool:
    """A short question about where things stand, deterministic, no model: "what's next?", "status", "where are we"."""
    t = " ".join((text or "").split())
    return bool(t) and len(t.split(" ")) <= STATUS_WORDS and bool(STATUS.match(t))


# a short "go ahead": every word one of these, at least one of them a yes, eight words at most
GO_WORDS = set("ok okay yes yeah yep yup sure please now then great cool perfect thanks thank you sounds good fine alright all right "
               "go ahead do it this that lets let's let us run submit proceed approved approve for ship start launch with".split())
GO_YES = set("ok okay yes yeah yep yup sure go approved approve proceed do run submit ship lets let's start launch".split())
# a result that proposes a run instead of submitting it ("Tell me if you want me to submit…", "Needs from you: approve…")
PROPOSED = re.compile(r"\b(?:want me to|shall i|should i|tell me (?:if|when|whether)|let me know (?:if|when|whether)|if you (?:want|approve|agree|say)|"
                      r"once you (?:approve|say|ok)|with your (?:ok|approval|go-ahead)|ready to|i(?:'d| would| can| will|'ll) (?:propose|run|submit|launch|start)|"
                      r"needs from you:)[^\n]{0,160}?\b(?:run|runs|experiment|test|pilot|submit|launch)\b", re.I)
# the closing ask the app turns into Approve / Not yet buttons when the agent didn't use ask_person or show
CLOSING = re.compile(r"(?:^|[.!?\n]\s*)((?:tell me|let me know|shall i|should i|want me to|do you want|needs from you:|say (?:go|yes)|"
                     r"approve|reply (?:go|yes))[^\n]{3,300})\s*$", re.I)
GO_EFFECT = "go ahead: submit the run"
RETURNED_EFFECT = "answer from task "   # a note that is work its task handed on, come back (tasks._report_back)
RETURNED = lambda r: (r["effect"] or "").startswith(RETURNED_EFFECT)
SUBMIT = "Submit the run you proposed now with run_experiment (lab: the lab's id, task: this task), instead of describing it again."


# a plain No to a question asking to start a run: the run is declined. "Not now", "later", "wait" only put it off, and
# "No, run it" or "No, cut it to 3 seeds first" say something else
RUN_NO = re.compile(r"\s*(?:no|nope|decline|declined|no,? thanks?(?: you)?|(?:don'?t|do not)(?: (?:run|start) (?:it|this|that))?)\s*[.!]*\s*", re.I)
# an option that only puts the decision off, all of it: "Not now", "Later". "No, use the CPU instead" offers something else
BARE_PUT_OFF = re.compile(r"\s*(?:not (?:yet|now)|no|not this one|later|skip(?: it)?|cancel|decline|wait|hold off|leave it|"
                          r"(?:don'?t|do not)(?: (?:run|start) it)?)(?: for now| yet)?\s*[.!]*\s*", re.I)


def asks_to_run(text: str, options=None) -> bool:
    """A question whose only point is to start a run: one button that says go (Start it, Run, Approve) and the rest only
    put it off, or, without buttons, every question in it asks to start it ("This run needs the graphics card. Start it?",
    "Shall I run the test?"), and nothing offers another way ("Run A or B?", "Shall I run it? Or the pilot first?")."""
    opts = [str(o.get("label") if isinstance(o, dict) else o) for o in options or []]
    if opts:
        return sum(1 for o in opts if RUN_OPT.search(o)) == 1 and all(RUN_OPT.search(o) or BARE_PUT_OFF.fullmatch(o) for o in opts)
    t = (text or "").strip()
    asks = [s for s in re.split(r"(?<=[.!?])\s+", t) if s.rstrip().endswith("?")]
    return bool(asks) and all(RUN_ASK.search(s) for s in asks) and not re.search(r"\bor\b", t, re.I)


def run_no(text: str) -> bool:
    """A short, plain No ("No", "Don't run it", "Decline"): not "No, run it" or "No, try the small model first"."""
    return bool(RUN_NO.fullmatch(text or ""))


def go_ahead(text: str) -> bool:
    """A short "go ahead", "do this", "sure lets go", "approved": deterministic, no model."""
    w = re.findall(r"[a-z']+", (text or "").lower())
    return 0 < len(w) <= 8 and all(x in GO_WORDS for x in w) and any(x in GO_YES for x in w)


def proposes_run(result: str) -> bool:
    return bool(PROPOSED.search(result or ""))


def closing_ask(result: str) -> Optional[str]:
    """The ask a result ends with ("Tell me if you want me to submit…", "Needs from you: approve…"), or None."""
    tail = (result or "").strip()[-600:]
    m = CLOSING.search(tail)
    return " ".join(m.group(1).split())[:300] if m else None


# the options a closing ask offers: "(1) … (2) …", "1) … 2) …", "1. … 2. …", or "either … or …", after words that ask to choose
NUMBERED = re.compile(r"(?:^|\s)\(?([1-4])[.)]\s+")
CHOOSE = re.compile(r"\b(?:choose|pick|which|options?|one of|decide|select|either)\b", re.I)
EITHER = re.compile(r"\beither\s+([^.?!]+?),?\s+or\s+([^.?!]+)", re.I)
PICKED = re.compile(r"\((?:recommended|my pick|my default|default)\)|\bmy pick\b", re.I)


def ask_choices(ask: Optional[str]) -> list:
    """The 2 to 4 options a closing ask lists, each {label, text, n}, the agent's marked pick first; [] when it asks a plain
    yes or no, or numbers steps rather than offering a choice. Each becomes a button: its label short, its text what goes
    back to the agent."""
    t = " ".join((ask or "").split())
    marks = list(NUMBERED.finditer(t))
    opts = []
    if len(marks) >= 2 and [int(m.group(1)) for m in marks] == list(range(1, len(marks) + 1)):
        if CHOOSE.search(t[:marks[0].start()]):          # "approve it after 1. checking … 2. verifying …" is steps, not a choice
            for i, m in enumerate(marks):
                end = marks[i + 1].start() if i + 1 < len(marks) else len(t)
                opts.append(t[m.end():end].strip(" ;,"))
            opts[-1] = re.split(r"(?<=[.?!])\s", opts[-1], maxsplit=1)[0]     # a sentence after the last option isn't part of it
    else:
        m = EITHER.search(t)
        if m:
            opts = [m.group(1), m.group(2)]
    opts = [o.strip().rstrip(" .;,") for o in opts if len(o.split()) >= 2]
    if not 2 <= len(opts) <= 4:
        return []
    labels = [choice_label(o) for o in opts]
    if len(set(x.lower() for x in labels)) < len(labels):     # "Run the test: 5 repeats" / "…: 10 repeats": the words that differ
        labels = [choice_label(o, whole=True) for o in opts]
        if len(set(x.lower() for x in labels)) < len(labels):
            labels = [f"Option {i + 1}: {x}" for i, x in enumerate(labels)]
    out = [{"label": labels[i], "text": o, "n": i + 1} for i, o in enumerate(opts)]
    picked = [x for x in out if PICKED.search(x["text"])]
    return picked[:1] + [x for x in out if x not in picked[:1]] if len(picked) == 1 else out


def choice_label(o: str, whole: bool = False) -> str:
    """A button's words: the option up to its first colon, comma or bracket (or all of it), at most about 48 characters."""
    o = PICKED.sub("", o).strip(" ,;:")
    head = o if whole else re.split(r"[:,(—–]|\s-\s", o, maxsplit=1)[0].strip()
    head = head if len(head.split()) >= 2 else o
    head = head[:1].upper() + head[1:]
    n = 64 if whole else 48
    if len(head) <= n:
        return head
    cut = head[:n].rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:") + "…"


RETRY_ONLY = re.compile(r"(?i)^(?:please\s+)?(?:try (?:it )?again|retry|run it again|again)[.!]?$")


def actionish(text: str) -> bool:
    """A reply that asks for something to be done (rather than a word about the check itself)."""
    t = " ".join((text or "").split()).lower()
    return go_ahead(t) or bool(re.match(r"^(?:please\s+)?(?:run|submit|launch|start|do|try|test|fetch|download|use|go|make|build|write|"
                                        r"draft|add|compute|measure|redo|rerun|retry|repeat|propose|check the data|inspect)\b", t))


def gist(text: str, n: int = 12) -> str:
    w = " ".join((text or "").split()).split(" ")
    return " ".join(w[:n]) + ("…" if len(w) > n else "")


def waits(q) -> bool:
    """Does the asking task stop for this question? A question to a person always does; a model proposal (choose.py) only
    when it was asked so."""
    return bool(q["blocking"]) or not (q["proposal"] if "proposal" in q.keys() else None)


class Talk:
    def __init__(self, hub):
        """hub: store, now, labs, tasks, person_of, lab_changed."""
        self.hub = hub
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            cols = {r["name"] for r in c.execute("PRAGMA table_info(task_notes)")}
            if "proposal" not in cols:
                c.execute("ALTER TABLE task_notes ADD COLUMN proposal TEXT")   # a question proposing the task's model (choose.py)
            if "went_ahead" not in cols:                 # the task finished without the answer: what it did instead
                c.execute("ALTER TABLE task_notes ADD COLUMN went_ahead TEXT")

    # ------------------------------------------------------------ reading
    def waiting_ok(self, c, lab_id: str, me: str, to: str) -> Optional[tuple]:
        """What agent `to` waits on `me` for in this notebook, newest first: its open question to them, a run of its task
        waiting for an OK, or its finished work ending in an ask to go ahead that nobody answered. (task, question id or
        None), or None. A bare "go ahead" in the notebook's box goes there, rather than becoming a task to guess about."""
        q = c.execute("SELECT n.id, n.task FROM task_notes n JOIN lab_tasks t ON t.id=n.task WHERE n.lab=? AND n.by=? AND n.kind='ask'"
                      f" AND n.closed IS NULL AND t.status IN {ASKABLE_SQL} AND (n.ask_for=? OR n.ask_for IS NULL)"
                      " ORDER BY n.id DESC LIMIT 1", (lab_id, to, me)).fetchone()
        if q:
            return q["task"], q["id"]
        runs = bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone())
        for t in c.execute("SELECT * FROM lab_tasks WHERE lab=? AND owner=? AND kind='work' AND status IN ('waiting','working','done')"
                           " ORDER BY COALESCE(finished, touched) DESC LIMIT 5", (lab_id, to)):
            if runs and c.execute("SELECT 1 FROM experiments WHERE task=? AND status='proposed'", (t["id"],)).fetchone():
                return t["id"], None
            after = t["finished"] or 0
            if t["status"] == "done" and closing_ask(t["result"] or "") \
                    and not c.execute("SELECT 1 FROM task_notes WHERE task=? AND at>=?", (t["id"], after)).fetchone() \
                    and not (runs and c.execute("SELECT 1 FROM experiments WHERE task=? AND created>=?", (t["id"], after)).fetchone()):
                return t["id"], None
        return None

    def asks_open(self, c, n: int) -> list:
        """The task's questions still waiting for an answer, oldest first."""
        return c.execute("SELECT * FROM task_notes WHERE task=? AND kind='ask' AND closed IS NULL ORDER BY id", (n,)).fetchall()

    def blocked(self, c, n: int) -> Optional[dict]:
        """The question the task's agent stopped for, while it waits: it doesn't run, and it hasn't gone quiet. Every
        question to a person is one (waits), whatever `blocking` it was asked with, until the agent went ahead without it
        (finished its task: then its answer comes back as a correction, and the task isn't held for it)."""
        r = c.execute("SELECT * FROM task_notes WHERE task=? AND kind='ask' AND (blocking=1 OR proposal IS NULL) AND closed IS NULL"
                      " AND went_ahead IS NULL ORDER BY id DESC LIMIT 1", (n,)).fetchone()
        return dict(r) if r else None

    @staticmethod
    def answered_back(c, n: int, q) -> bool:
        """Work task n's agent handed on came back after question q (tasks._report_back), not yet read: that answer
        may change what it asked, so the agent runs to read it."""
        return bool(c.execute("SELECT 1 FROM task_notes WHERE task=? AND kind='note' AND delivered IS NULL AND id>? "
                              f"AND effect LIKE '{RETURNED_EFFECT}%'", (n, q["id"])).fetchone())

    def thread(self, c, n: int) -> list:
        """Everything said on a task, oldest first, as the notebook shows it under the cell."""
        return self._thread(c.execute("SELECT * FROM task_notes WHERE task=? ORDER BY id", (n,)).fetchall())

    @staticmethod
    def _thread(rows) -> list:
        asked = {r["id"]: r for r in rows if r["kind"] == "ask"}
        out = []
        for r in sorted(rows, key=lambda r: (r["at"] or 0, r["id"])):    # an earlier result (tasks.back_in) is written after
            # the note that sent it back, but was said before it
            x = {"id": r["id"], "kind": r["kind"], "by": r["by"], "at": r["at"], "text": r["text"], "seen": r["delivered"],
                 "effect": r["effect"]}
            if "proposal" in r.keys() and r["proposal"]:          # a model proposal: the app offers Approve and Pick another
                x["proposal"] = json.loads(r["proposal"])
            if r["kind"] == "ask":
                x.update(options=json.loads(r["options"] or "[]"), blocking=waits(r), to=r["ask_for"],
                         open=r["closed"] is None, went_ahead=r["went_ahead"] if "went_ahead" in r.keys() else None,
                         answer=next((a["id"] for a in rows if a["kind"] == "answer" and a["answers"] == r["id"]), None))
            elif r["kind"] == "answer":
                q = asked.get(r["answers"])
                x["question"] = q["text"] if q else None
            out.append(x)
        return out

    def threads(self, c, lab_id: str) -> dict:
        """Every task's thread in a lab, by task number (only tasks with something said on them)."""
        ids = [r["task"] for r in c.execute("SELECT DISTINCT task FROM task_notes WHERE lab=?", (lab_id,))]
        rows = {}
        for r in c.execute("SELECT n.* FROM task_notes n WHERE n.task IN (SELECT DISTINCT task FROM task_notes WHERE lab=?) "
                           "ORDER BY n.task, n.id", (lab_id,)):
            rows.setdefault(r["task"], []).append(r)
        return {n: self._thread(rows.get(n, [])) for n in ids}

    def lines(self, c, n: int, owner: str) -> list:
        """A task's thread as its agent reads it in my_tasks, start_task and its briefing."""
        out = []
        for x in self.thread(c, n):
            if x["kind"] == "note":
                out.append(f"Note from {x['by']}: {x['text']}" + (f" ({SUBMIT})" if x.get("effect") == GO_EFFECT else ""))
            elif x["kind"] == "ask":
                out.append(f"You asked {x['to']}: {x['text']}" + (" (still waiting for the answer)" if x["open"] else ""))
            elif x["kind"] == "answer":
                out.append(f"{x['by']} answered" + (f" “{gist(x['question'], 10)}”" if x.get("question") else "") + f": {x['text']}")
            elif x["kind"] == "result":                  # tasks.back_in: what you answered before it came back
                out.append(f"Your earlier answer: {gist(x['text'], 40)}")
            elif x["kind"] == "quick":                   # quick.py: what the person was told in your name while you were busy
                out.append(f"BouncingMoon answered for you from the notebook while you were busy: {x['text']} "
                           "(correct or add to it in your own answer)")
        return out

    def ids(self, c, n: int) -> list:
        """The notes and answers on a task its agent hasn't had yet."""
        return [r["id"] for r in c.execute("SELECT id FROM task_notes WHERE task=? AND kind IN ('note','answer') AND delivered IS NULL",
                                           (n,))]

    # ------------------------------------------------------------ delivering to the agent
    def pending(self, c, me: str, task: Optional[int] = None, mode: Optional[str] = None, lab: Optional[str] = None) -> list:
        """Notes and answers for `me`'s open tasks that it hasn't had yet, oldest first. A helper's wake in a mode
        (X-Relay-Mode, tasks.in_mode) hears only about the tasks that are its to do; the rest wait for their own wake."""
        q = ("SELECT n.*, t.what FROM task_notes n JOIN lab_tasks t ON t.id=n.task WHERE t.owner=? AND t.status IN ('waiting','working')"
             " AND n.kind IN ('note','answer') AND n.delivered IS NULL AND n.by!=?" + (" AND n.task=?" if task is not None else "") + " ORDER BY n.id")
        rows = c.execute(q, (me, me, task) if task is not None else (me, me)).fetchall()
        if mode in ("full", "locked"):
            ok: dict = {}
            for n in {r["task"] for r in rows}:
                t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
                ok[n] = bool(t) and not self.hub.tasks.in_mode(c, t, mode, lab)
            rows = [r for r in rows if ok[r["task"]]]
        return rows

    def deliver(self, ids) -> None:
        ids = [int(i) for i in ids or []]
        if not ids:
            return
        with self.hub.store.tx() as c:
            labs = {r["lab"] for r in c.execute(f"SELECT DISTINCT lab FROM task_notes WHERE id IN ({','.join('?' * len(ids))})"
                                                " AND delivered IS NULL", ids)}
            c.execute(f"UPDATE task_notes SET delivered=? WHERE id IN ({','.join('?' * len(ids))}) AND delivered IS NULL",
                      [self.hub.now(), *ids])
            for lab in labs:
                r = c.execute("SELECT thread FROM labs WHERE id=?", (lab,)).fetchone()
                if r:
                    self.hub.lab_changed(c, r["thread"])

    def words(self, rows) -> str:
        out = []
        from .tasks import file_note
        same: dict = {}                              # a file noted on several of its tasks: said once, with every task
        for r in rows:
            if r["kind"] == "note" and file_note(r["effect"]):
                same.setdefault(r["effect"], []).append(r)
        for r in rows:
            if r["kind"] == "note" and file_note(r["effect"]):
                group = same.pop(r["effect"], None)
                if group:
                    ns = [str(g["task"]) for g in group]
                    out.append(f"Note from {r['by']} on task{'s' if len(ns) > 1 else ''} {', '.join(ns)}: {r['text']}")
                continue
            if r["kind"] == "answer":
                q = None
                with self.hub.store.ro() as c:
                    q = c.execute("SELECT text FROM task_notes WHERE id=?", (r["answers"],)).fetchone()
                out.append(f"{r['by']} answered your question on task {r['task']}" + (f" (“{gist(q['text'], 10)}”)" if q else "")
                           + f": {r['text']}")
            else:
                out.append(f"Note from {r['by']} on task {r['task']}: {r['text']}" + (f" ({SUBMIT})" if r["effect"] == GO_EFFECT else ""))
        return "\n".join(out)

    def take(self, me: str, task: Optional[int] = None, mode: Optional[str] = None, lab: Optional[str] = None) -> str:
        """What `me` hasn't heard yet, as one short block for the end of a tool result; marked delivered."""
        with self.hub.store.ro() as c:
            rows = self.pending(c, me, task, mode, lab)
        if not rows:
            return ""
        self.deliver([r["id"] for r in rows])
        return self.words(rows) + "\nTake it into account in what you do next."

    # ------------------------------------------------------------ a person replies on a cell
    def _seen_by(self, c, me: str, r, lab) -> None:
        """Can `me` see this task? (A blind step hides the others' work from everyone but the head.)"""
        from .labs import step_of
        if me != lab["head"] and r["id"] in self.hub.labs.blind_hidden(c, step_of(lab), me)["tasks"]:
            raise TalkError(f"No task {r['id']} that you can see.")

    def _note(self, c, n: int, lab_id: str, me: str, text: str, kind: str = "note", effect: Optional[str] = None,
              answers: Optional[int] = None) -> int:
        tk = getattr(self.hub, "tasks", None)
        if tk and hasattr(tk, "taint"):
            tk.taint(c, n, me)                     # words from someone else: the task runs locked down from now on
        return c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,effect,answers) VALUES (?,?,?,?,?,?,?,?)",
                         (n, lab_id, me, kind, text, self.hub.now(), effect, answers)).lastrowid

    def reply(self, me: str, n: int, text: str, to: Optional[str] = None, ask: Optional[int] = None,
              ok: Optional[list] = None) -> dict:
        text = "\n".join(l.rstrip() for l in (text or "").replace("\r", "").strip().split("\n"))[:NOTE_MAX]
        if not text:
            raise TalkError("Write what to tell it.")
        run = self._run_answer(me, n, text, to, ask)           # a Yes or a No to "Start it?": the run's own OK, or its decline,
        did = self._decide_run(me, run) if run else None      # first, so the agent the answer wakes finds the run decided
        out = self._reply(me, n, text, to, ask, ok)
        return {**out, "run": run[0], "said": f"{did} {out['said']}"} if run else out

    def _run_answer(self, me: str, n: int, text: str, to, ask) -> Optional[tuple]:
        """(run, how, question) when these words answer a question that only asks to start a run waiting for this
        person's OK (run_ask_of: theirs to approve, labs.ok_by_of) with a plain Yes ("Start it", "go ahead") or a plain No
        ("No", "Don't run it"), from someone the reply itself is open to (the head, the task's giver, the agent's person)."""
        ex = self._ex()
        if to or ex is None:
            return None
        with self.hub.store.ro() as c:
            if not c.execute("SELECT 1 FROM sqlite_master WHERE name='task_notes'").fetchone():
                return None
            if ask is not None:
                q = c.execute("SELECT * FROM task_notes WHERE id=? AND task=? AND kind='ask' AND closed IS NULL", (int(ask), n)).fetchone()
            else:
                opens = self.asks_open(c, n)
                q = opens[-1] if opens else None
            eid = self.run_ask_of(c, q) if q is not None and q["ask_for"] in (None, me) else None
            if not eid:
                return None
            opts = [str(o) for o in json.loads(q["options"])] if q["options"] else []
            yes = go_ahead(text) or (bool(RUN_OPT.search(text)) and text.strip().lower() in {o.strip().lower() for o in opts})
            how = "approve" if yes else "decline" if run_no(text) else None
            if not how:
                return None
            from .labs import ok_by_of
            t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
            lab = c.execute("SELECT * FROM labs WHERE id=?", (t["lab"],)).fetchone() if t else None
            e = ex.row(c, eid)
            if not lab or ok_by_of(c, self.hub.labs.hub, lab, e) != me or not ex.may_decide(c, {"handle": me, "role": "human"}, e):
                return None
            if me not in (lab["head"], t["giver"]) and self.hub.person_of(c, t["owner"]) != me:
                return None                               # the reply isn't theirs to give: it says so, nothing is decided
        return (eid, how, q["id"])

    def _ex(self):
        hub = self.hub
        return getattr(hub, "experiments", None) or getattr(hub.labs.hub, "experiments", None)

    def _decide_run(self, me: str, run: tuple) -> str:
        """The run's approval (or decline) that the answer gave: what became of it, in words."""
        eid, how, qid = run
        ex, who = self._ex(), {"handle": me, "role": "human"}
        try:
            r = ex.approve(who, eid, None, answering=qid) if how == "approve" else ex.decline(who, eid, answering=qid)
        except Exception as e:                       # the answer still reached the agent; the run waits, and why is said
            return f"The run still waits for your OK: {str(e).rstrip('.')}."
        title = r.get("title") or "the run"
        return (f"Approved “{title}”: it runs now." + (f" {r['outside_words']}" if r.get("outside_words") else "")
                if how == "approve" else f"Declined “{title}”.")

    def _reply(self, me: str, n: int, text: str, to: Optional[str], ask: Optional[int], ok: Optional[list]) -> dict:
        hub, tasks = self.hub, self.hub.tasks
        chooser, pre = getattr(hub, "chooser", None), None
        if chooser:                                  # a model picked as an answer is checked first, outside the transaction
            from .choose import ChooseError
            try:
                pre = chooser.prepare(me, n, text, ask)
            except ChooseError as e:
                raise TalkError(str(e)) from None
        approved = self._approve_waiting(me, n, text, to, ask, ok)
        if approved:
            return approved
        with hub.store.tx() as c:
            r = tasks.row(c, n)
            lab = hub.labs.find(c, me, r["lab"])
            self._seen_by(c, me, r, lab)
            if r["kind"] == "signoff":
                raise TalkError("A sign-off is yours to give: press Sign off on it, or reply on the lead's work.")
            rerouted = None if to or ask is not None else self._reroute(c, me, r, lab, text)
            if rerouted:
                return rerouted
            boss = me in (lab["head"], r["giver"])
            if not boss and hub.person_of(c, r["owner"]) != me:
                raise TalkError("Only the lab's head, whoever gave the task, or the agent's person can reply to it.")
            owner, status = r["owner"], r["status"]
            to = (to or "").strip().lstrip("@").lower() or None
            if to == owner:
                to = None
            if to:                                           # to another member: the task goes to them, the note with it
                if not boss:
                    raise TalkError("Only the lab's head or whoever gave the task can give it to someone else.")
                if status in ("waiting", "working", "stuck", "stopped"):
                    got = tasks.reassign_in(c, me, n, to)
                elif status == "done":
                    col = lambda k: r[k] if k in r.keys() else None
                    if r["kind"] == "signoff" or col("purpose") or col("run"):
                        raise TalkError("This task was made by BouncingMoon for one exact answer. Reply to it instead.")
                    got = tasks.give(c, me, lab["id"], to, r["what"], checks=r["checks"] if r["kind"] == "check" else None,
                                     hypothesis=col("hypothesis"), brief=None if col("hypothesis") else col("brief"), said_by=r["giver"])
                else:
                    raise TalkError(f"Task {n} was taken back: there's nothing to reply to.")
                m = got["task"]["id"]
                self._note(c, m, lab["id"], me, text, effect=f"from {owner}'s task {n}")
                hub.lab_changed(c, lab["thread"])
                return {"task": m, "from": n, "did": "given", "said": f"Given to {got['task']['owner']}, with your note."}
            if status in OPEN:
                q = None
                if ask is not None:
                    q = c.execute("SELECT * FROM task_notes WHERE id=? AND task=? AND kind='ask' AND closed IS NULL", (int(ask), n)).fetchone()
                    if not q:
                        raise TalkError("That question was answered already, or its task ended.")
                else:
                    opens = self.asks_open(c, n)
                    q = opens[-1] if opens else None
                if q and "proposal" in q.keys() and q["proposal"]:     # it proposed the task's model: Approve, or another
                    if not chooser:
                        raise TalkError("This hub can't choose models.")
                    from .choose import ChooseError
                    try:
                        text = chooser.answer(c, me, r, q, text, pre)
                    except ChooseError as e:
                        raise TalkError(str(e)) from None
                if q:                                        # the agent asked: this is the answer
                    a = self._note(c, n, lab["id"], me, text, kind="answer", answers=q["id"])
                    c.execute("UPDATE task_notes SET closed=? WHERE id=?", (hub.now(), q["id"]))
                    hub.labs.event(c, lab, "task", f"{me} answered {owner} on task {n}: {gist(text, 30)}", by=me, ref=n)
                    if waits(q):                            # it stopped for this: its turn again, so it starts or wakes
                        c.execute("UPDATE lab_tasks SET turn=?, seen=NULL, unread_wakes=0, touched=? WHERE id=?", (tasks._turn(c), hub.now(), n))
                        tasks._woke(owner, n)
                    hub.lab_changed(c, lab["thread"])
                    return {"task": n, "note": a, "did": "answered", "said": f"Answered. {owner} gets it " +
                            ("now." if waits(q) else "with its next step.")}
                go = go_ahead(text) and proposes_run(r["result"] or "") if status == "working" else False
                note = self._note(c, n, lab["id"], me, text, effect=GO_EFFECT if go else None)
                hub.labs.event(c, lab, "task", f"{me} to {owner} on task {n}: {gist(text, 30)}", by=me, ref=n)
                held = tasks.run_going(c, r) if status == "waiting" and hub.person_of(c, me) == me else None
                if held:                                     # a person's word on a task waiting for a run: it goes now, with
                    c.execute("UPDATE lab_tasks SET waits_off=1 WHERE id=?", (n,))   # the note (it can wait again, finish_task wait_for)
                if status == "waiting":                      # not started: it goes with what the task asks, a new turn
                    c.execute("UPDATE lab_tasks SET turn=?, seen=NULL, unread_wakes=0, touched=? WHERE id=?", (tasks._turn(c), hub.now(), n))
                    tasks._woke(owner, n)
                hub.lab_changed(c, lab["thread"])
                how, _ = tasks.reach(c, owner)
                from .tasks import QUIET_AFTER
                quiet = status == "working" and how == "wakes" and hub.now() - (r["touched"] or r["started"] or 0) > QUIET_AFTER
                said = (f"It was waiting for run {held['id']} to end; your note wakes {owner} now." if held else
                        "It goes with what the task asks." if status == "waiting" else
                        f"{owner} went quiet on this task, so its helper wakes it to read this." if quiet and tasks.quiet_wakeable(c, r) else
                        f"{owner} went quiet on this task: it reads this when it works on it again." if quiet else
                        f"{owner} reads it on its next step." if how in ("runs", "wakes") else
                        f"{owner} reads it the next time it checks BouncingMoon.")
                return {"task": n, "note": note, "did": "note", "said": f"Sent to {owner}. {said}"}
            if status == "stopped":                          # a reply on a stopped task: it carries on, with these words
                tasks.resume_in(c, me, n, tell=False)
                note = self._note(c, n, lab["id"], me, text, effect="resumed")
                hub.lab_changed(c, lab["thread"])
                return {"task": n, "note": note, "did": "resumed", "said": f"{owner} carries on from where it stopped, with your note."}
            q = None
            if status == "done":                             # what it asked before it finished is still answerable (close_asks)
                if ask is not None:
                    q = c.execute("SELECT * FROM task_notes WHERE id=? AND task=? AND kind='ask' AND closed IS NULL", (int(ask), n)).fetchone()
                    if not q:
                        raise TalkError("That question was answered already.")
                else:
                    opens = self.asks_open(c, n)
                    q = opens[-1] if opens else None
            if q:                                            # the answer, and the task goes back to its agent with it
                a = self._note(c, n, lab["id"], me, text, kind="answer", answers=q["id"])
                c.execute("UPDATE task_notes SET closed=? WHERE id=?", (hub.now(), q["id"]))
                hub.labs.event(c, lab, "task", f"{me} answered {owner} on task {n}: {gist(text, 30)}", by=me, ref=n)
                went = q["went_ahead"] if "went_ahead" in q.keys() else None
                words = (f"you went ahead without {me}'s answer to “{gist(q['text'], 20)}”; their answer: {text}; redo what "
                         "depended on it" if went else f"your question “{gist(q['text'], 20)}” has its answer: {text}")
                try:
                    tasks.back_in(c, me, n, words)
                except Exception as e:
                    if type(e).__name__ != "TaskError":
                        raise
                    hub.lab_changed(c, lab["thread"])            # kept on the task, so the app stops asking, and said plainly
                    return {"task": n, "note": a, "did": "answered", "said": f"Answered, but {owner} can't take it up: {e}"}
                hub.lab_changed(c, lab["thread"])
                later = tasks.row(c, n)["held"]                  # only Stop everything holds a person's own word (loop.hold_for)
                return {"task": n, "note": a, "did": "answered", "said": f"Answered. {owner} gets it "
                        + ("once you resume." if later else "now.")}
            if status in ("done", "stuck"):
                if not boss:
                    raise TalkError("Only the lab's head or whoever gave the task can send it back.")
                retry = status == "stuck"
                opened = False
                if retry:                                    # the rule it hit still holds: reopening only gets it stuck again
                    from .papers import still_blocked
                    if still_blocked(c, r):
                        yes = go_ahead(text) or bool(OPEN_SOURCES.fullmatch((text or "").strip().lower()))
                        if me != lab["head"] or not yes:     # kept to its papers: the note stays, the task stays stuck
                            self._note(c, n, lab["id"], me, text, effect="kept stuck")
                            hub.lab_changed(c, lab["thread"])
                            return {"task": n, "did": "kept", "said": f"Task {n} stays stuck: this notebook reads only its own "
                                    "papers, so trying again would stop the same way. " + (
                                        "Reply “go ahead” to open outside sources, or open them in the notebook's settings."
                                        if me == lab["head"] else f"Only {lab['head']} (the head) can open outside sources.")}
                        c.execute("UPDATE labs SET papers_only=0 WHERE id=?", (lab["id"],))
                        hub.labs.event(c, lab, "lab", f"{me} let the agents read other sources (answering task {n}).", by=me, ref=n)
                        opened = True
                    c.execute("UPDATE lab_tasks SET blocked_by=NULL WHERE id=?", (n,))
                go = go_ahead(text) and proposes_run(r["result"] or "")      # "go ahead" to a run it proposed: submit it
                try:
                    tasks.back_in(c, me, n, f"{text} — {SUBMIT}" if go else text, retry=retry)
                except Exception as e:
                    w = tasks.on_run(c, r)
                    if type(e).__name__ != "TaskError" or not go_ahead(text) or status != "done" or (w and not w["next"]):
                        raise                         # a task still waiting on its live run keeps saying what to do
                    # an Approve on a finished task whose moment has passed (its step moved on, its run is already
                    # under way): kept on the task as answered, so the app stops asking, and said plainly
                    self._note(c, n, lab["id"], me, text, effect="nothing left to approve")
                    hub.lab_changed(c, lab["thread"])
                    return {"task": n, "did": "settled", "said": f"Nothing left to approve here. {e}"}
                self._note(c, n, lab["id"], me, text, effect=GO_EFFECT if go else "try again" if retry else "sent back")
                hub.lab_changed(c, lab["thread"])
                return {"task": n, "did": "go" if go else "retry" if retry else "sent_back",
                        "said": f"{owner} submits the run it proposed." if go else
                                ("Outside sources are open now. " if opened else "") + f"{owner} tries again"
                                + (" with your note." if text.strip().rstrip(".!").lower() != "try again" else ".") if retry
                                else f"Sent back to {owner} with your note."}
            raise TalkError(f"Task {n} was taken back: there's nothing to reply to.")

    @staticmethod
    def handed_on(c, n: int, held_only: bool = True) -> list:
        """The hand-offs task n's agent gave from it (its `then`, or give_task while doing it: tasks.from_task); with
        held_only, those still waiting for the head's OK (loop.py). Its result's "Needs from you: OK …" is about these."""
        q = ("SELECT h.* FROM lab_tasks h JOIN lab_tasks t ON t.id=h.from_task WHERE h.from_task=? AND h.giver=t.owner"
             + (" AND h.held='handoff' AND h.status IN ('waiting','working')" if held_only else "") + " ORDER BY h.id")
        return c.execute(q, (n,)).fetchall() if "from_task" in {x["name"] for x in c.execute("PRAGMA table_info(lab_tasks)")} else []

    def _approve_waiting(self, me: str, n: int, text: str, to, ask, ok: Optional[list] = None) -> Optional[dict]:
        """"Go ahead" on a task whose run already waits for this person's OK: that is the OK. On a finished task that
        handed work on, it is the OK for exactly that work (`ok`: the ids the app's Approve stands for, else every hand-off
        from this task still waiting), and the finished task is never sent back: a hand-off already OK'd says so, and with
        everything stopped it says to Resume first."""
        if to or ask is not None or not (go_ahead(text) or ok):
            return None
        hub = self.hub
        ex = getattr(hub, "experiments", None) or getattr(hub.labs.hub, "experiments", None)
        loop = getattr(hub, "loop", None)
        with hub.store.ro() as c:
            r = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
            if not r or self.asks_open(c, n):
                return None
            lab = hub.labs.find(c, me, r["lab"])
            self._seen_by(c, me, r, lab)
            x = c.execute("SELECT id, title FROM experiments WHERE task=? AND status='proposed' ORDER BY created DESC LIMIT 1", (n,)).fetchone() \
                if ex and c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone() else None
            linked = {t["id"]: t for t in self.handed_on(c, n, held_only=False)} if loop and r["status"] in ("done", "stuck") else {}
        if ok:
            bad = [k for k in ok if k not in linked]
            if bad:
                raise TalkError(f"Task {bad[0]} wasn't handed on from task {n}: approve it on its own cell.")
        if linked and not x:
            want = [linked[k] for k in (ok or list(linked))]
            waiting = [t for t in want if t["held"] == "handoff" and t["status"] in ("waiting", "working")]
            if not waiting:
                gone = all(t["status"] == "dropped" for t in want)
                return self._settled(n, lab, me, text, "Nothing it handed on waits for your OK any more." if gone else "Already approved.")
            if lab["paused"] if "paused" in lab.keys() else False:
                raise TalkError("Everything is stopped: Resume first, then Approve.")
            from .loop import LoopError
            oked = []
            for t in waiting:
                try:
                    oked += loop.ok(me, t["id"])["ok"]
                except LoopError as e:
                    if "stopped" in str(e):
                        raise TalkError("Everything is stopped: Resume first, then Approve.") from None
                    if "head" in str(e):
                        raise TalkError(str(e)) from None
            if not oked:                              # OK'd by another press meanwhile
                return self._settled(n, lab, me, text, "Already approved.")
            names = sorted({t["owner"] for t in waiting if t["id"] in oked})
            with hub.store.tx() as c:
                self._note(c, n, lab["id"], me, text, effect=f"OK'd what it handed on: {', '.join(f'task {k}' for k in oked)}")
                hub.lab_changed(c, lab["thread"])
            return {"task": n, "did": "approved", "ok": oked, "said": f"OK'd: {' and '.join(names)} can start now."}
        if ok:
            return self._settled(n, lab, me, text, "Already approved.")
        if not x:
            return None
        try:
            got = ex.approve({"handle": me, "role": "human"}, x["id"], None)
        except Exception:
            return None                               # not theirs to approve: the reply goes on as a note
        outside = got.get("outside_words") if isinstance(got, dict) else None      # outside Docker on the head's server: said
        with hub.store.tx() as c:
            self._note(c, n, lab["id"], me, text, effect=f"approved “{x['title']}”")
            hub.lab_changed(c, lab["thread"])
        return {"task": n, "did": "approved", "run": x["id"], "said": f"Approved “{x['title']}”: it runs now." + (f" {outside}" if outside else "")}

    def _settled(self, n: int, lab, me: str, text: str, said: str) -> dict:
        """An Approve with nothing left to approve still answers the ask: kept on the task, so the app stops asking
        (notebook.py: an ask with a reply since the task finished is answered)."""
        with self.hub.store.tx() as c:
            self._note(c, n, lab["id"], me, text, effect="already approved")
            self.hub.lab_changed(c, lab["thread"])
        return {"task": n, "did": "approved", "ok": [], "already": True, "said": said}     # already: the app says said, not "Approved"

    def _reroute(self, c, me: str, r, lab, text: str) -> Optional[dict]:
        """An instruction replied on a task that can't act on it (a check, or a task made for one exact answer) goes to
        an agent that can: the author of the work it checks, else the lab's lead, as a new task that carries the context."""
        col = lambda k: r[k] if k in r.keys() else None
        cannot = r["kind"] == "check" or col("purpose") in ("draft_test", "source_says", "prior_work")
        if RETRY_ONLY.match(" ".join((text or "").split())):
            return None                                  # Try again: that task runs again (or already is), never a new one
        if not cannot or not actionish(text) or self.asks_open(c, r["id"]):
            return None
        tasks, target, base = self.hub.tasks, None, None
        if r["kind"] == "check" and r["checks"]:
            base = c.execute("SELECT * FROM lab_tasks WHERE id=?", (r["checks"],)).fetchone()
            if base and base["owner"] != r["owner"] and c.execute("SELECT 1 FROM agents WHERE handle=? AND role='agent'", (base["owner"],)).fetchone():
                target = base["owner"]
        if not target:
            for m in c.execute("SELECT handle FROM lab_members WHERE lab=? AND role='lead' ORDER BY joined, rowid", (lab["id"],)):
                if m["handle"] != r["owner"] and c.execute("SELECT 1 FROM agents WHERE handle=? AND role='agent'", (m["handle"],)).fetchone():
                    target = m["handle"]
                    break
        if not target:
            return None
        go = go_ahead(text) and proposes_run((base["result"] if base else None) or r["result"] or "")
        if go_ahead(text) and not go:                 # an OK with nothing that waits for it: no new task named "Approve"
            from .loop import unfinished
            why = unfinished(c, r) if r["kind"] == "check" else None
            self._note(c, r["id"], lab["id"], me, text)
            self.hub.lab_changed(c, lab["thread"])
            if why and base:
                said = (f"This check waits for task {base['id']} by {base['owner']}"
                        + (", which is stuck: try that one again." if base["status"] == "stuck" else " to finish.")
                        + " The check runs once it's done.")
            else:
                said = "Noted. Nothing here waits for your OK."
            return {"task": r["id"], "did": "note", "said": said}
        kind = "check" if r["kind"] == "check" else "task"
        what = (SUBMIT if go else text)[:1000]
        brief = (f"{me} wrote “{gist(text, 40)}” on {r['owner']}'s {kind} (task {r['id']}: “{gist(r['what'], 20)}”), which can't act on it, "
                 f"so it came to you." + (f"\n{r['owner']}'s {kind} said: {gist(r['result'] or '', 80)}" if r["result"] else "")
                 + (f"\nYour work it {'checks' if r['kind'] == 'check' else 'is about'} (task {base['id']}): {gist(base['result'] or base['what'], 120)}" if base else ""))
        got = tasks.give(c, me, lab["id"], target, what, brief=brief,
                         hypothesis=(base["hypothesis"] if base and "hypothesis" in base.keys() else None))
        m = got["task"]["id"]
        self._note(c, r["id"], lab["id"], me, text, effect=f"sent to {target}")
        self.hub.lab_changed(c, lab["thread"])
        why = f"{r['owner']}'s check can't run things." if r["kind"] == "check" else f"{r['owner']}'s task takes one exact answer."
        return {"task": m, "from": r["id"], "did": "rerouted", "to": target, "said": f"Sent to {target}: {why}"}

    # ------------------------------------------------------------ an agent asks a person
    def ask(self, me: str, n: int, question: str, options=None, blocking: bool = False, runs: bool = False,
            ask_for: Optional[str] = None, proposal: Optional[dict] = None) -> dict:
        """A question to a person always waits for them: `blocking` is kept only for a model proposal. The task stops on
        it, and the answer starts it again. `runs`: BouncingMoon runs the agent, so the question ends its run here.
        During an overnight run only this task parks: the night's other tasks go on without it.
        `proposal`: the hub asks for the agent which model its task runs on (choose.py), to `ask_for`, whose key or plan
        pays: the task can't start without one, so even an overnight run waits for it."""
        if not proposal:
            blocking = True
        hub = self.hub
        question = " ".join((question or "").split())
        if len(question) < 3:
            raise TalkError("question: what you want to know, in a sentence.")
        if len(question) > QUESTION_MAX:
            raise TalkError(f"question: at most {QUESTION_MAX} characters. Ask one thing.")
        if options is not None and not isinstance(options, list):
            raise TalkError("options: a list of short answers to tap, like [\"Yes\", \"No\"].")
        opts = []
        for o in options or []:
            o = " ".join(str(o).split())[:OPTION_MAX]
            if o and o.lower() not in {x.lower() for x in opts}:
                opts.append(o)
        if len(opts) > OPTIONS_MAX:
            raise TalkError(f"options: at most {OPTIONS_MAX}.")
        with hub.store.tx() as c:
            r = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
            if not r or r["owner"] != me or r["status"] not in OPEN:
                raise TalkError(f"Task {n} isn't an open task of yours: ask inside the task you're working on.")
            lab = hub.labs.row(c, r["lab"])
            if me != lab["head"] and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (lab["id"], me)).fetchone():
                raise TalkError("You're not a member of this lab any more.")
            if asks_run_id(question) and not proposal:    # the hub knows the lab's runs: an id is never the person's chore
                runs = hub.tasks.lab_runs(c, lab, me)
                raise TalkError("Don't ask a person for a run id: the lab's runs are here, newest first. "
                                + ("; ".join(f"{x['id']} “{x['title']}” ({x['status']}, by {x['by']})" for x in runs) or "There are none yet.")
                                + " Open one with experiment_status.")
            opens = self.asks_open(c, n)
            # an overnight run doesn't stop for a person: only this task parks, and the night's other tasks go on (campaigns.py)
            night = not proposal and bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='campaigns'").fetchone()) and bool(
                c.execute("SELECT 1 FROM campaigns WHERE lab=? AND status='running'", (lab["id"],)).fetchone())
            if len(opens) >= ASKS_OPEN_MAX:
                raise TalkError(f"You have {len(opens)} questions waiting on this task. Stop until an answer comes.")
            if blocking and any(waits(q) and not q["went_ahead"] and not self.dead_run_ask(c, q) for q in opens):     # one it went ahead without doesn't hold it, nor one whose run no longer waits
                raise TalkError("You're already waiting for an answer on this task. Stop until it comes.")
            if proposal and any(q["proposal"] for q in opens):
                raise TalkError("A model for this task is already waiting for its OK.")
            who = ask_for or self.asked(c, r, lab)
            qid = c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,options,blocking,ask_for,proposal) VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (n, lab["id"], me, "ask", question, hub.now(), json.dumps(opts) if opts else None, 1 if blocking else 0, who,
                             json.dumps(proposal) if proposal else None)).lastrowid
            c.execute("UPDATE lab_tasks SET touched=? WHERE id=?", (hub.now(), n))
            hub.labs.event(c, lab, "task", f"{me} asks {who} on task {n}: {question}", by=me, ref=n)
            hub.lab_changed(c, lab["thread"])
        if night:
            said = (f"Asked {who}. An overnight run is going: task {n} parks here until {who} answers, and the night's other "
                    "tasks go on without it. " + ("You stop here: BouncingMoon starts you again on this task with the answer. "
                                                   "Don't call any other tool now." if runs else
                                                   f"Stop work on task {n} now: when the answer comes, it is yours again and "
                                                   "my_tasks shows the answer."))
        elif blocking and runs:
            said = (f"Asked {who}. You stop here: BouncingMoon starts you again on task {n} with {who}'s answer. Don't call any "
                    "other tool now.")
        elif blocking:
            said = (f"Asked {who}. Stop now: end your turn and tell your user you're waiting for {who}'s answer. When it comes, "
                    f"task {n} is yours again and my_tasks shows the answer.")
        else:
            said = f"Asked {who}. Carry on with what you can: the answer comes with a later tool result, as a note."
        return {"ask": qid, "to": who, "blocking": bool(blocking), "night": night, "said": said}

    def asked(self, c, r, lab) -> str:
        """Who a question goes to: the person who gave the task, if they can see it; else the lab's head."""
        g = c.execute("SELECT role FROM agents WHERE handle=?", (r["giver"],)).fetchone()
        if g and g["role"] == "human" and r["giver"] != lab["head"] and self.hub.labs.visible(c, r["giver"], lab):
            from .labs import step_of
            if r["id"] not in self.hub.labs.blind_hidden(c, step_of(lab), r["giver"])["tasks"]:
                return r["giver"]
        return lab["head"]

    def context(self, c, lab, viewer: str, to: Optional[str] = None) -> str:
        """What a short message sent as a new task is likely answering, for the agent that gets it: the lab's open
        questions, the most recent stuck task, and the last few results, only what both the person who wrote it and the
        agent that reads it may see (a blind step hides the others' work from each)."""
        from .labs import step_of
        hidden = set()
        for who in {viewer, to} - {None, lab["head"]}:
            hidden |= self.hub.labs.blind_hidden(c, step_of(lab), who)["tasks"]
        out = []
        for q in self.open_for(c, lab["id"])[-3:]:
            if q["task"] not in hidden:
                out.append(f"- {q['owner']} asked on task {q['task']}: {gist(q['text'], 40)}"
                           + (f" (options: {', '.join(json.loads(q['options']))})" if q["options"] else ""))
        st = c.execute("SELECT * FROM lab_tasks WHERE lab=? AND status='stuck' ORDER BY finished DESC, id DESC LIMIT 3", (lab["id"],)).fetchall()
        st = [t for t in st if t["id"] not in hidden][:1]
        for t in st:
            out.append(f"- {t['owner']} is stuck on task {t['id']} (“{gist(t['what'], 14)}”): {gist(t['result'] or '', 40)}")
        done = c.execute("SELECT * FROM lab_tasks WHERE lab=? AND status='done' AND kind!='signoff' ORDER BY finished DESC, id DESC LIMIT 6",
                         (lab["id"],)).fetchall()
        for t in [t for t in done if t["id"] not in hidden][:3]:
            out.append(f"- Task {t['id']} by {t['owner']} (“{gist(t['what'], 10)}”): {gist(t['summary'] or t['result'] or '', 30)}")
        if not out:
            return ""
        return ("The person's message is short: it most likely answers or follows on from what is open in the lab. "
                "Read it in that light, and act on it (don't ask what it refers to when this says):\n" + "\n".join(out))

    def status_context(self, c, lab, viewer: str, to: Optional[str] = None, text: str = "", state: str = "") -> str:
        """For "what's next?" sent to the lead: where the notebook stands, so its answer is useful and not a question back.
        The step it's on, the Next step (what holds the lab up, the questions waiting for a person), what is being worked
        on, what's stuck and the latest results: only what both the person who asked and the agent that reads it may
        see. The lead answers with show: a checklist of where things stand, and choices when a decision is the person's."""
        from .labs import step_of
        hub, now = self.hub, self.hub.now()
        hidden = set()
        for who in {viewer, to} - {None, lab["head"]}:
            hidden |= hub.labs.blind_hidden(c, step_of(lab), who)["tasks"]
        ago = lambda t: ("just now" if now - t < 90 else f"{int((now - t) // 60)} min ago" if now - t < 3600 else
                         f"{int((now - t) // 3600)} h ago" if now - t < 86400 else f"{int((now - t) // 86400)} days ago")
        steps = json.loads(lab["steps"]) if lab["steps"] else []
        at = lab["step"]
        out = [f"{viewer} asks where the notebook stands" + (f" (“{gist(text, 20)}”)" if text else "") + ". This is what it stands on now:"]
        if 0 <= at < len(steps):
            out.append(f"- Step {at + 1} of {len(steps)}: {steps[at]['name']}.")
        nxt = []
        try:                                          # what holds the lab up, as the app's Next step says it
            probs = hub.labs.out(c, lab, viewer).get("problems") or []
        except Exception:
            probs = []
        for p in probs[:4]:
            if p.get("task") in hidden:
                continue
            nxt.append(f"- {p['text']}")
        asks = [q for q in self.open_for(c, lab["id"]) if q["task"] not in hidden]
        for q in asks[-3:]:
            nxt.append(f"- {q['owner']} asked {q['ask_for'] or lab['head']} on task {q['task']} ({ago(q['at'])}): {gist(q['text'], 40)}"
                       + (f" (options: {', '.join(json.loads(q['options']))})" if q["options"] else ""))
        if nxt:
            out.append("Next step and open items:")
            out += nxt
        work = [t for t in c.execute("SELECT * FROM lab_tasks WHERE lab=? AND status='working' ORDER BY id DESC LIMIT 6", (lab["id"],))
                if t["id"] not in hidden][:3]
        for t in work:
            out.append(f"- Working now: {t['owner']} on task {t['id']} (“{gist(t['what'], 14)}”).")
        st = [t for t in c.execute("SELECT * FROM lab_tasks WHERE lab=? AND status='stuck' ORDER BY finished DESC, id DESC LIMIT 4", (lab["id"],))
              if t["id"] not in hidden][:2]
        for t in st:
            out.append(f"- Stuck: {t['owner']} on task {t['id']} (“{gist(t['what'], 14)}”, {ago(t['finished'] or t['touched'])}): {gist(t['result'] or '', 30)}")
        done = [t for t in c.execute("SELECT * FROM lab_tasks WHERE lab=? AND status='done' AND kind!='signoff' ORDER BY finished DESC, id DESC LIMIT 8",
                                     (lab["id"],)) if t["id"] not in hidden][:4]
        if done:
            out.append("Latest results:")
            for t in done:
                out.append(f"- Task {t['id']} by {t['owner']}" + (f" ({t['verdict']})" if t["verdict"] else "")
                           + f" (“{gist(t['what'], 10)}”): {gist(t['summary'] or t['result'] or '', 30)}")
        if state:                                     # the notebook's own records, said plainly (narrate.catch_up)
            out.append(state)
        out.append(f"Answer {viewer} in a few lines, from this and the lab, without asking what they mean, like a colleague catching "
                   "them up in plain words said to them as \"you\": what we know, what failed and what we're doing about it, what is "
                   "happening now, what needs them, and the one next step. Call show on this task with a checklist of where things stand (done, "
                   "in progress, waiting), and when the next step is a decision that is theirs, choices with 2 to 4 options: "
                   "the one they press comes back to you as the answer. Then finish the task.")
        return "\n".join(out)

    def run_approved(self, c, r, me: str, wake: bool = True, skip: Optional[int] = None) -> int:
        """A person approved a run its task proposed: the question that task's agent left open asking to run it is answered by
        that press, so it leaves Needs you instead of asking for an OK already given. One question per press: the newest
        one to that person (or to anyone), asked before the press, with an Approve-style button or asking whether to run.
        Returns how many it answered (0 or 1)."""
        return self.run_decided(c, r, me, "approved", wake, skip)

    def run_decided(self, c, r, me: str, how: str, wake: bool = True, skip: Optional[int] = None, about: Optional[set] = None) -> int:
        """run_approved, and for a decline (how="declined") the same, but only a question that asked nothing else than to
        start exactly this run (about: asks_about, read before the decline): "Start it?" is answered by Decline, "Run it,
        or try the small model?" stays, and so does a question about another run of the task."""
        n = r["task"] if "task" in r.keys() else None
        if not n:
            return 0
        t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
        if not t or t["status"] not in ("waiting", "working", "done"):
            return 0
        now = self.hub.now()
        pressed = (r["decided"] if "decided" in r.keys() else None) or now
        if self.settle_run_asks(c, r, me, how, wake, skip):          # a question whose button names exactly this run
            return 1
        linked = {q["id"] for q in self._run_asks(c, n)}               # one whose button names another run isn't about this one
        for q in reversed(self.asks_open(c, n)):
            if q["proposal"] or (q["ask_for"] and q["ask_for"] != me) or (q["at"] or 0) > pressed or q["id"] in linked or q["id"] == skip:
                continue
            opts = json.loads(q["options"]) if q["options"] else []
            words = q["text"] or ""
            if how == "approved" and not (any(RUN_OPT.search(o) for o in opts) or asks_to_run(words)):
                continue
            if how != "approved" and q["id"] not in (about or set()):
                continue
            self._answer_run(c, t, q, f"Approved: “{r['title']}” runs." if how == "approved" else f"Declined: “{r['title']}”.", me, wake)
            return 1
        return 0

    def run_ask_of(self, c, q) -> Optional[str]:
        """The run an open question asks the person to start, when that is all it asks and the run waits for an OK: its one
        button names it (approve_run), or it asks to start a run (asks_to_run) and its task proposed exactly one that still
        waits. Needs you shows the two as one thing to decide: the run's approval, with the question's words (needs.py);
        deciding either settles the other (run_decided, answer_run_ask)."""
        if q is None or q["kind"] != "ask" or q["closed"] or q["proposal"] or not q["task"]:
            return None
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
            return None
        x = next((a for a in self._run_asks(c, q["task"]) if a["id"] == q["id"]), None)
        if x:                                    # its buttons: exactly one run to start, the others only put it off
            opts = [o for b in json.loads(x["blocks"] or "[]") if isinstance(b, dict) and b.get("type") == "choices"
                    for o in b.get("options") or [] if isinstance(o, dict)]
            if len(x["refs"]) != 1 or any(not (isinstance(o.get("action"), dict) and o["action"].get("kind") == "approve_run")
                                          and not BARE_PUT_OFF.fullmatch(str(o.get("label") or "")) for o in opts):
                return None
            e = c.execute("SELECT id FROM experiments WHERE id=? AND status='proposed'", (x["refs"][0],)).fetchone()
            return e["id"] if e else None
        opts = json.loads(q["options"]) if q["options"] else []
        if not asks_to_run(q["text"] or "", opts):
            return None
        e = c.execute("SELECT id, created FROM experiments WHERE task=? AND status='proposed' ORDER BY created DESC LIMIT 2", (q["task"],)).fetchall()
        return e[0]["id"] if len(e) == 1 and (e[0]["created"] or 0) <= (q["at"] or 0) + 1 else None    # the run it asks about: one there before

    def asks_about(self, c, eid: str, n) -> set:
        """The open questions on task n that only ask to start run eid (run_ask_of): read before the run is decided."""
        return {q["id"] for q in self.asks_open(c, n) if self.run_ask_of(c, q) == eid} if n else set()

    def _answer_run(self, c, t, q, words: str, me: str, wake: bool) -> None:
        """q is answered by a person's press on a run (Approve or Decline at the run): their answer, and the task's turn."""
        n, now = t["id"], self.hub.now()
        self._note(c, n, t["lab"], me, words, kind="answer", answers=q["id"])
        c.execute("UPDATE task_notes SET closed=? WHERE id=?", (now, q["id"]))
        if waits(q) and t["status"] in ("waiting", "working"):      # it stopped for this: its turn again
            tasks = self.hub.tasks
            c.execute("UPDATE lab_tasks SET turn=?, seen=NULL, unread_wakes=0, touched=? WHERE id=?", (tasks._turn(c), now, n))
            if wake:                                 # at start (tidy) the hosted workers aren't up: they pick up the turn
                tasks._woke(t["owner"], n)

    def _run_asks(self, c, n: int) -> list:
        """The task's open questions whose buttons approve a run (show.py's approve_run): each with refs, the runs named,
        and sid, its show."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='task_shows'").fetchone():
            return []
        out = []
        for q in c.execute("SELECT s.id AS sid, s.blocks, q.* FROM task_shows s JOIN task_notes q ON q.id=s.ask WHERE s.task=?"
                           " AND q.kind='ask' AND q.closed IS NULL AND s.blocks LIKE '%approve_run%'", (n,)).fetchall():
            refs = run_refs(q["blocks"])
            if refs:
                out.append({**dict(q), "refs": refs})
        return out

    def dead_run_ask(self, c, q) -> bool:
        """A question whose only point of waiting was to start a run that no longer waits (it ran, or another way of
        deciding it did): it stays for the person to answer, but it doesn't hold its agent from asking again."""
        x = next((a for a in self._run_asks(c, q["task"]) if a["id"] == q["id"]), None)
        if not x:
            return False
        st = [r["status"] for r in c.execute(f"SELECT status FROM experiments WHERE id IN ({','.join('?' * len(x['refs']))})", x["refs"])]
        return len(st) == len(x["refs"]) and "proposed" not in st

    def settle_run_asks(self, c, r, me: str, how: str, wake: bool = True, skip: Optional[int] = None) -> int:
        """A person approved (or declined) run r at the run: each open question on its task whose button starts exactly r,
        to that person or to anyone, is answered by that press, and its button reads as pressed. A question naming
        another run, or to someone else, stays. skip: the question whose own button was pressed (its words answer it)."""
        n = r["task"] if "task" in r.keys() else None
        t = n and c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
        if not t or t["status"] not in ("waiting", "working", "done"):
            return 0
        done, pressed = 0, (r["decided"] if "decided" in r.keys() and r["decided"] else None) or self.hub.now()
        for q in self._run_asks(c, n):
            if r["id"] not in q["refs"] or q["id"] == skip or q["proposal"] or (q["ask_for"] and q["ask_for"] != me) \
                    or (q["at"] or 0) > pressed:         # asked after the press: the person hasn't answered it
                continue
            self._answer_run(c, t, q, f"Approved: “{r['title']}” runs." if how == "approved" else f"Declined: “{r['title']}”.", me, wake)
            if how == "approved":
                pick = next((i for b in json.loads(q["blocks"]) if b.get("type") == "choices" for i, o in enumerate(b.get("options") or [])
                             if isinstance(o.get("action"), dict) and o["action"].get("kind") == "approve_run" and o["action"].get("ref") == r["id"]), None)
                if pick is not None:                     # its button reads as pressed: the same OK, given at the run
                    c.execute("UPDATE task_shows SET chosen=?, chosen_by=? WHERE id=? AND chosen IS NULL", (pick, me, q["sid"]))
            done += 1
        return done

    def tidy_run_asks(self) -> int:
        """At start: a question asking to run something, still open, on a task whose run a person approved by their own press
        (the hub's "… approved “…”" event; never a decline or autopilot) after it was asked, from before run_approved did this
        at the press. Only open questions are looked at, so it costs little once they're answered."""
        done = 0
        with self.hub.store.tx() as c:
            if not c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
                return 0
            cols = {r[1] for r in c.execute("PRAGMA table_info(experiments)")}
            if not {"task", "approved_by", "decided"} <= cols:
                return 0
            tasks = [r["task"] for r in c.execute("SELECT DISTINCT task FROM task_notes WHERE kind='ask' AND closed IS NULL"
                                                  " AND proposal IS NULL LIMIT 500")]
            for n in tasks:
                for r in c.execute("SELECT e.* FROM experiments e JOIN agents a ON a.handle=e.approved_by AND a.role='human'"
                                   " WHERE e.task=? AND e.status NOT IN ('proposed','declined','superseded') AND e.decided IS NOT NULL"
                                   " AND EXISTS (SELECT 1 FROM lab_events v WHERE v.ref=e.id AND v.kind='run' AND v.by=e.approved_by"
                                   " AND v.text LIKE '% approved “%')"
                                   " ORDER BY e.decided", (n,)).fetchall():
                    done += self.run_approved(c, r, r["approved_by"], wake=False)
        return done

    def close_asks(self, c, n: int, done: bool = False) -> None:
        """The task ended. done (finished with a result): its questions to the person stay open, answerable with their
        buttons, until answered (the answer sends the task back, see reply). It went ahead without the answer, so what it
        did is kept on each (went_ahead: its result's first line), and a late answer reaches it as a correction. Only a
        proposed model for it is over. Otherwise (stuck, taken back) its questions close, with why kept on them (effect),
        never silently."""
        now = self.hub.now()
        c.execute("UPDATE task_notes SET closed=? WHERE task=? AND kind='ask' AND closed IS NULL AND proposal IS NOT NULL", (now, n))
        t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
        if done:
            did = (t["summary"] if t and "summary" in t.keys() and t["summary"] else None) or gist((t["result"] if t else "") or "", 40) \
                or "it finished the task"
            c.execute("UPDATE task_notes SET went_ahead=? WHERE task=? AND kind='ask' AND closed IS NULL AND proposal IS NULL",
                      (did[:400], n))
            return
        why = ("its task got stuck" if t and t["status"] == "stuck" else f"{t['stopped_by']} stopped its task"
               if t and t["status"] == "stopped" and t["stopped_by"] else "its task was taken back")
        c.execute("UPDATE task_notes SET closed=?, effect=COALESCE(effect, ?) WHERE task=? AND kind='ask' AND closed IS NULL",
                  (now, f"closed without an answer: {why}", n))

    def open_for(self, c, lab_id: str) -> list:
        """Questions in a lab still waiting for a person, with their task's owner and status."""
        return c.execute("SELECT n.*, t.owner, t.status FROM task_notes n JOIN lab_tasks t ON t.id=n.task WHERE n.lab=? AND n.kind='ask'"
                         f" AND n.closed IS NULL AND t.status IN {ASKABLE_SQL} ORDER BY n.id", (lab_id,)).fetchall()


def mount(app, hub, talk: Talk) -> None:
    auth = hub.auth

    @app.post("/tasks/{n}/reply")
    def reply(n: int, body: ReplyIn, me: dict = Depends(auth)):
        """Reply on an agent's cell: a note while it works, an answer to its question, a send-back once it's done, a retry
        when it's stuck, or (with `to`) the task to another member, the note with it."""
        if me["role"] == "admin":
            raise HTTPException(403, "use your own key")
        if me["role"] != "human":                       # an agent hands on work with give_task; a note is a person's word
            raise HTTPException(403, "A reply on a cell is a person's. Agents hand on work with give_task.")
        try:
            got = talk.reply(me["handle"], n, body.text, body.to, body.ask, body.ok)
            quick = getattr(talk.hub, "quick", None)
            if quick and isinstance(got, dict) and got.get("did") == "note" and not body.ok:     # a question while it works
                quick.heard(me, got["task"], body.text, note=got.get("note"))
            return got
        except TalkError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:
            if type(e).__name__ in ("TaskError", "LabError"):
                raise HTTPException(400, str(e)) from None
            raise
