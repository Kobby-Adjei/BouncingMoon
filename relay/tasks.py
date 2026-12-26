"""Lab tasks: who was asked to do what, and whose turn it is.

A task is one piece of work given to one member of a lab (an agent or a person), inside the step the lab is
on, with its result attached when it's done. The lab's list of tasks is what everyone looks at, the way a
notebook is its cells: Waiting, Working, Done or Stuck, with the output under each one. Each giving, finishing,
sending back and taking back is one line in the lab's activity (labs.py).

How a task reaches its owner: an agent the hub runs starts at once (hosted.py); a Claude Code or Codex helper on its
person's computer is waiting on /tasks/mine and wakes its app (cli.py); any other connected agent sees it when it
calls my_tasks; a person sees it in the app. Every time a task becomes its owner's turn (given, or sent back) it
gets the next `turn` number, which is what a waiting helper watches.

Kinds: "work", "check" (of another task, with a verdict: holds, partly, fails), "signoff" (for the head, made
when an agent asks to move past a sign-off step). Nobody checks their own task; when a check goes to a role,
BouncingMoon prefers a member from a different company than the task's author.

See docs/lab.md.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from typing import Optional

from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, Field

SCHEMA = """
CREATE TABLE IF NOT EXISTS lab_tasks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, lab TEXT NOT NULL, step INTEGER NOT NULL, kind TEXT NOT NULL,
  owner TEXT NOT NULL, giver TEXT NOT NULL, what TEXT NOT NULL, checks INTEGER, status TEXT NOT NULL,
  verdict TEXT, result TEXT, msg INTEGER, result_msg INTEGER,
  created REAL NOT NULL, started REAL, finished REAL, touched REAL NOT NULL);
CREATE INDEX IF NOT EXISTS lab_tasks_by_lab ON lab_tasks(lab, status);
CREATE INDEX IF NOT EXISTS lab_tasks_by_owner ON lab_tasks(owner, status);
CREATE INDEX IF NOT EXISTS lab_tasks_by_msg ON lab_tasks(msg);
CREATE TABLE IF NOT EXISTS task_waits(task INTEGER NOT NULL, run TEXT NOT NULL, PRIMARY KEY(task, run));
CREATE INDEX IF NOT EXISTS task_waits_by_run ON task_waits(run);
"""
OPEN = ("waiting", "working")
# a person's own words to an agent: what they mean is the agent's to read, not the hub's to guess. A question, a passing
# thought or an order all arrive the same way; the agent tells them apart and answers with the tools it has (a reply,
# ask_person, show). Before this, every message read as an order and the lab rules said to submit, so "what about Qwen?"
# came back as two runs.
PERSON_SAID = ("They wrote this to you themselves, and your result is your reply to them. Be their "
               "teammate in a conversation, the way you'd talk with them in their editor. Read what they mean first. A question, "
               "a thought or a \"what about…\" gets a real answer from what the lab already knows, in plain sentences, as long as "
               "the answer needs and no longer. Think with them: say what you'd do next and why. If work would help, offer it so "
               "they can say go in one tap: end your reply with one question that starts \"Want me to…?\", or ask with "
               "ask_person and 2 or 3 options, your pick first. Then wait for their go: don't submit runs, bring in data, hand "
               "on tasks or move the step until they say yes. If they asked you to do something, or said go to what you offered, do just that, then tell "
               "them what happened and what you'd do next. For this reply, the result template (one-line answer, three points, "
               "\"Next:\") and the working rule (read 5 sources, then submit a run) don't apply: talk like a person, not a report.")
CONVERSATION_MAX = 6          # earlier exchanges between the person and the agent in this notebook a new message carries
CONVERSATION_CHARS = 600      # of each side of one exchange


def said_by_person(c, r) -> bool:
    """A task that is a person's own words to the agent: a plain ask from a person, not a step's coordination, a check, a
    run's follow-up or the test of an idea (those are work by their nature)."""
    if not plain_ask(r):
        return False
    g = c.execute("SELECT role FROM agents WHERE handle=?", (r["giver"],)).fetchone()
    return bool(g and g["role"] == "human")


def plain_ask(r) -> bool:
    """said_by_person without its giver: a plain ask, not a step's coordination, a check, a run's follow-up, the test of
    an idea, a task opened from a chat, or a go-ahead the hub turned into its order. The notebook read pairs it with the
    giver it already knows to be a person, so its cells need no query each."""
    k = r.keys()
    if r["kind"] != "work" or r["checks"] or ("purpose" in k and r["purpose"]) or ("run" in k and r["run"]) or ("hypothesis" in k and r["hypothesis"]):
        return False
    if "chat" in k and r["chat"]:                    # opened from its chat with the person, on their go: already a yes (open_chat)
        return False
    from .talk import SUBMIT
    return not (r["what"] or "").startswith(SUBMIT[:60])    # a go-ahead the hub turned into its order (talk._reroute): already a yes
OPEN_MAX = 40                 # open tasks in one lab
QUIET_AFTER = 1200            # seconds a task can say "working" without a sign of life before it "went quiet"
FIX_ROUNDS = 2                # a failed check's fix, then its check failing again: this many rounds, then the person decides
ALIVE_EVERY = 60              # a connected agent's tool calls mark its working task alive at most this often
WAKES_AGAIN_MAX = 3           # times one working task that went quiet is given back to its agent's idle helper (wake_quiet)
UNREAD_WAKES_MAX = 2          # times a task its helper woke the app for, and the app never read, is offered again (wake_unread)
THEN_MAX = 3                  # tasks an agent may hand on in one finish_task
STUCK_CHECKS_MAX = 2          # checks of one task that got stuck: after these, an agent doesn't check it again
RESULT_MAX = 32_000           # a task's full result, kept whole: a checker reads every citation in it
REPORT_MAX = 1500             # a handed-on task's answer, as the note its giver is woken with
ASK_MAX, ANSWER_MAX = 200, 48  # a stuck task's one question for the person, and each answer they can tap (2 or 3)
STUCK_NEEDS = ("Stuck needs `ask`: the one question the person answers to unblock you, in plain words (\"Measure the other 27 "
               "clips?\"), and `options`: 2 or 3 short answers they can tap, your recommendation first ([\"Yes, measure them\", "
               "\"Skip them\"]). Nothing to ask them? It isn't stuck: finish with your result and say what's next.")


def stuck_ask(ask, options) -> Optional[dict]:
    """A stuck task's question and its answers, as stored (None when it has none), or TaskError saying what's wrong."""
    ask = " ".join(str(ask or "").split())
    if not ask and not options:
        return None
    if len(ask) < 3 or len(ask) > ASK_MAX:
        raise TaskError(f"ask: one question, at most {ASK_MAX} characters. " + STUCK_NEEDS)
    if not isinstance(options, list):
        raise TaskError("options: a list of 2 or 3 short answers. " + STUCK_NEEDS)
    out = []
    for o in options:
        o = " ".join(str(o or "").split())
        if o and o.lower() not in {x.lower() for x in out}:
            out.append(o[:ANSWER_MAX])
    if not 2 <= len(out) <= 3:
        raise TaskError("options: 2 or 3 different short answers. " + STUCK_NEEDS)
    return {"ask": ask, "options": out}
DIGEST_CHARS = 4_000          # of each file attached to a task, what a checker gets with the result
DIGEST_FILES = 4
VERDICTS = ("holds", "partly", "fails")
# tasks that take one typed answer and no prose: purpose -> how that tool answers (the tool closes the task itself)
TYPED = {"source_says": "for each source, says, doesnt_say or cant_tell, with the source's exact words",
         "prior_work": "shown or close with the paper's arXiv id or DOI and its exact words, or none_found with the searches you ran"}
VERDICT_WORDS = {"holds": "holds", "partly": "partly holds", "fails": "doesn't hold"}
# the lead's own housekeeping (hosted.py gives them): purpose -> what it does. The notebook folds these into one quiet line
# per step, and its contents leave them out: they move the work, they aren't the research.
CHORES = {"kickoff": "hands out the step's work", "wrapup": "pulls the step together"}


COORDINATING = ("kickoff", "wrapup")              # the hub's own tasks that start and wrap up a step (hosted.py)


def step_moved_on(c, r, step: int) -> Optional[str]:
    """Why a task that started or wrapped up a step has nothing left to do (the notebook is on another step, or a newer
    coordinator of its step is open), or None. Sending it back is refused for this, and its closing Approve isn't shown."""
    if r["purpose"] not in COORDINATING:
        return None
    if r["step"] != step:                         # a step that's over has nothing left to start or wrap up
        return (f"Task {r['id']} coordinated step {r['step'] + 1}, and the notebook is on step {step + 1} now: "
                "there's nothing left to coordinate there.")
    m = c.execute("SELECT id FROM lab_tasks WHERE lab=? AND step=? AND purpose IN ('kickoff','wrapup') AND id!=? "
                  "AND status IN ('waiting','working','stuck') ORDER BY id DESC LIMIT 1", (r["lab"], r["step"], r["id"])).fetchone()
    return f"The step has already moved on from task {r['id']}: reply on task {m['id']} instead." if m else None
MOVABLE = COORDINATING + ("report",)              # and the notebook's final report: any agent can do them, so they can go to another
# what a coordinating task tells its agent about runs: in Dec 2026 a lead gave the pilot run to the skeptic, then proposed
# the same pilot itself in its own wrap-up, and both ran. The hub refuses that (handed_off), and the briefs say it first.
DONT_RUN_HANDED = ("Don't run what you handed off: work given to another member is theirs until it ends. Gather their results "
                   "when they finish (you get a wrap-up then) instead of running the same job yourself.")


def stop_words(r) -> str:
    """What a stopped task's agent hears on its next call about it (and why its finish is refused)."""
    return f"{r['stopped_by'] or 'Its person'} stopped task {r['id']}. Stop now; don't finish it."


def handed_off(c, task: Optional[int], me: str) -> Optional[str]:
    """Why a run can't start from this task now, or None. A task that starts or wraps up a step (COORDINATING) hands the
    step's work out; while a piece it (or the step's other coordinating task) gave to another member is still open, a run
    proposed from it would do that member's job a second time. Only coordinating tasks: a run in a task given to do the
    work (the lead's own assigned run included) is never held here, and a hand-off that ended or got stuck no longer
    blocks (the wrap-up may then run what is missing). The coordinator gets a wrap-up when the open work ends."""
    if task is None:
        return None
    r = c.execute("SELECT * FROM lab_tasks WHERE id=?", (task,)).fetchone()
    if not r or "purpose" not in r.keys() or r["purpose"] not in COORDINATING:
        return None
    coord = [x["id"] for x in c.execute("SELECT id FROM lab_tasks WHERE lab=? AND step=? AND purpose IN ('kickoff','wrapup')",
                                        (r["lab"], r["step"]))]
    o = c.execute("SELECT * FROM lab_tasks WHERE lab=? AND step=? AND kind='work' AND status IN ('waiting','working') AND owner!=? "
                  "AND purpose IS NULL AND (giver=? OR from_task IN (" + ",".join("?" * len(coord)) + ")) ORDER BY id LIMIT 1",
                  (r["lab"], r["step"], me, me, *coord)).fetchone()
    if not o:
        return None
    return (f"Task {o['id']} ({o['owner']}: {' '.join((o['what'] or '').split())[:90]}) is this step's work you handed out, and it's "
            f"still open. Task {r['id']} coordinates the step, so it doesn't run that job a second time: wait for task {o['id']}'s "
            f"result (you get a wrap-up when it ends), or if you need something different from it, say so in your result here. "
            "Finish this task now saying who does what.")

RUN_ABOUT = re.compile(r"\b(runs|results?|outputs?|logs?|experiments?|ex_[0-9a-f]+)\b", re.I)    # a task that may need the lab's runs
RUN_WORDS = re.compile(r"\b(read|reads|look at|go through|open|say what)\b[^.]{0,50}\b(results?|outputs?|logs?|run)\b", re.I)   # reading a run, not "run the tests"
GOING = ("approved", "running")     # a run that ends by itself: the only kind a task waits for (run_going)
# words that say to wait for a run going now: "when it ends", "once the run is done", "after it's finished", "wait for it to
# finish". Dec 19: "approved, it's running. when it ends: ... then post the table" was offered at once (no ex_ id, and it
# didn't read like reading results), so its agent spent all 60 turns polling the run, failed, and was woken again and again
_RUN_IS = r"(?P<who>it|they|the runs?|the experiments?|the job|the sweep|ex_[0-9a-f]+)"
WAITS_FOR_RUN = re.compile(
    rf"\b(?:when|once|after|until|till) {_RUN_IS}(?:'s|’s|'re|’re| is| are| has| have| gets?)? ?"
    r"(?:ends?|ended|finish(?:es|ed)?|done|over|completes?|completed|through|been run|stops?|stopped)\b"
    rf"|\bwait (?:for|until|till) {_RUN_IS.replace('?P<who>', '?P<who2>')}\b"
    r"|\b(?:when|once) (?:the )?(?:results?|numbers?) (?:are|is|come|comes) in\b", re.I)
# "it"/"they" is a run only when the words talk about one ("approved, it's running. when it ends"), not "draft the intro,
# and when it's done send it to me"
RUN_TALK = re.compile(r"\b(?:runs?|running|experiments?|sweeps?|jobs?|seeds?|training|results?|numbers)\b", re.I)
# the words ask the agent to start the run itself ("run the 5-seed sweep, and when it ends post the table"): its own run
# comes after, so no run going now is the one it waits for
LAUNCHES = re.compile(r"\b(?:run|rerun|re-run|start|launch|kick off|propose|submit|queue)\s+(?:the|a|an|another|this|that|"
                      r"these|those|your|my|our|it|them|one|\d+)\b", re.I)
NO_WAIT = re.compile(r"\b(?:don'?t|don’t|do not|no need to|needn'?t|without|never|not|rather than|instead of)\s+(?:\w+\s+){0,2}"
                     r"wait(?:ing)?\b", re.I)


def says_wait_for_run(what: str) -> bool:
    """A person's words say to wait for a run going now (WAITS_FOR_RUN), and mean it: not when they say not to wait, or
    ask to start a run, and "it" only where the words are about a run."""
    what = what or ""
    if NO_WAIT.search(what) or LAUNCHES.search(what):
        return False
    for m in WAITS_FOR_RUN.finditer(what):
        who = (m.group("who") or m.group("who2") or "").lower()
        if who not in ("it", "they") or RUN_TALK.search(what[:m.start()] + " " + what[m.end():]):
            return True
    return False


def conversation_text(ctx: dict) -> Optional[str]:
    """For a person's message: what the two of you said before in this notebook, oldest first, so a follow-up lands."""
    turns = ctx.get("conversation") or []
    if not turns:
        return None
    lines = []
    for x in turns:
        lines.append(f"{x['person']}: {x['said']}")
        lines.append(f"You: {x['reply']}" if x.get("reply") else "You: (no reply yet)")
    return "Your conversation with them in this notebook so far, oldest first:\n" + "\n".join(lines)


def runs_text(ctx: dict) -> Optional[str]:
    """For start_task: the run this task reads, and the lab's runs by title, so an agent finds a run itself."""
    out = []
    r = ctx.get("run")
    if r:
        out.append(f"This task reads run {r['id']}" + (f" (“{r['title']}”, {r['status']})" if r.get("title") else "") + ": open it with experiment_status."
                   + (" It hasn't run: it waits for a person's OK, so don't wait for it. Do what you can without it and say "
                      "what still needs the run." if r.get("status") == "proposed" else ""))
    if ctx.get("runs"):
        out.append("The lab's runs, newest first (open one with experiment_status; never ask a person for an id): "
                   + "; ".join(f"{x['id']} “{x['title']}” ({x['status']}, by {x['by']})" for x in ctx["runs"]))
    return "\n".join(out) or None


def file_note(effect) -> bool:
    """A note that only says a person brought a file or an import into the lab (labs.file_news)."""
    return bool(effect) and str(effect).startswith(("file:", "import:"))


def files_added_text(ctx: dict) -> Optional[str]:
    """For start_task: what people brought into the lab since the agent's last task there (labs.files_added)."""
    x = ctx.get("files_added") or {}
    if not x.get("items"):
        return None
    more = f"; and {x['more']} more (lab_files lists them all)" if x.get("more") else ""
    when = "" if x.get("first") else " since your last task here"
    return (f"People in this lab brought these in{when}. Read the ones that bear on this task with read_file: "
            + "; ".join(i.rstrip(". ") for i in x["items"]) + more + ".")


def prior_text(ctx: dict) -> Optional[str]:
    """For start_task: the papers a prior-work answer found for this task's idea, so the work builds on them and says
    what it adds."""
    ps = ctx.get("prior_work") or []
    if not ps:
        return None
    return ("Papers already close to this idea (from its prior-work check; cite them, and say what this work adds): "
            + "; ".join(f"{p['verdict']}: {p['title'] or p['paper']} ({p['paper']})" + (f" “{p['quote']}”" if p["quote"] else "") for p in ps))

class _Refused(Exception):
    """A finish whose claims didn't hold up: rolled back, then recorded."""
    def __init__(self, lab: str, problems: str, offered: int):
        super().__init__(problems)
        self.lab, self.problems, self.offered = lab, problems, offered


class _Late:
    """A finish that found notes its agent hasn't had, inside its own write: nothing of it was written."""
    def __init__(self, rows):
        self.rows = rows


class TaskError(Exception):
    pass


class GiveIn(BaseModel):
    to: str = Field(min_length=1, max_length=40)
    what: str = Field(min_length=1, max_length=1000)
    checks: Optional[int] = None
    hypothesis: Optional[str] = None             # the hypothesis this task tests
    model: Optional[str] = Field(default=None, max_length=120)      # for an agent whose model is chosen per task (choose.py)
    model_why: Optional[str] = Field(default=None, max_length=200)
    context: Optional[bool] = None               # a person's short message: what is open in the lab goes with it (talk.context)


class FinishIn(BaseModel):
    result: str = Field(default="", max_length=RESULT_MAX)
    verdict: Optional[str] = None
    stuck: bool = False
    ask: Optional[str] = Field(default=None, max_length=1000)
    options: Optional[list] = None
    claims: Optional[list] = None
    finding: Optional[str] = None
    raises: Optional[list] = None                # the questions this answer raises (chain.py)
    dead_end: bool = False
    lesson: Optional[str] = Field(default=None, max_length=600)


class SourceIn(BaseModel):
    url: str = Field(min_length=1, max_length=2000)


class ReassignIn(BaseModel):
    to: str = Field(min_length=1, max_length=40)


class BackIn(BaseModel):
    note: str = Field(default="", max_length=1000)


class EditIn(BaseModel):
    what: str = Field(min_length=1, max_length=1000)


# a result that hands the person a chore a public dataset could do: collect, record, upload data, or run a human study
CHORE = re.compile(r"\b(?:arrange|collect|record|upload|gather|recruit|organi[sz]e|provide|send|share)\b[^.\n]{0,80}?"
                   r"\b(?:recordings?|clips?|samples?|audio|data(?:set)?|files?|ratings|raters|listeners|participants|annotators|"
                   r"survey|stud(?:y|ies))\b"
                   r"|\b(?:run|conduct|set up|arrange|organi[sz]e)\b[^.\n]{0,40}?\b(?:human|blinded|user|listening|listener)\s+"
                   r"(?:stud(?:y|ies)|ratings?|tests?|evaluations?|panel|judg(?:e)?ments?)\b", re.I)
CHORE_OK = re.compile(r"\b(?:no|none of the|not a|can't find a|couldn't find a|searched)\b[^.\n]{0,60}\bpublic\b|\bpublic (?:data(?:sets?)?|"
                      r"datasets?)\b[^.\n]{0,60}\b(?:won't|can't|cannot|don't|doesn't|do not|does not|isn't|aren't|lacks?|has no|have no)\b", re.I)
REPEAT_SHARE = 0.6           # of a result's 3-word runs already in the agent's last result here: it says the same again
CHORE_SAID = ("Before you finish: your result asks the person to collect data, upload recordings or arrange a human study. "
              "Look for a public dataset first (search_data, search_papers, or fetch_url on dataset pages; the capability card lists good "
              "sources) and bring it in with fetch_dataset. If none will do, say what you searched and why in the result, then "
              "call finish_task again.")
REPEAT_SAID = ("Before you finish: this result mostly repeats your last one here. Say only what changed, or act (submit the run "
               "with run_experiment, check the data), then call finish_task again.")

# a result that tells the person nothing is needed from them while a run of the task still waits for their OK: they read
# "no action from you" and the notebook waits on them without their knowing
NO_ACTION = re.compile(r"\b(?:needs?|requires?) no (?:more |further |extra )?(?:approval|ok)\b|\bno (?:more |further )?approval "
                       r"(?:is )?(?:needed|required)\b|\balready (?:been )?approved\b|\b(?:this|the|it)(?: (?:re-?)?run)?\s+"
                       r"(?:is|was|has been|is now) (?:already )?approved\b|\b(?:you )?(?:don't|do not|won't) need to approve\b"
                       r"|\bno action (?:is )?(?:needed |required )?(?:from|by) you\b|\bnothing (?:is )?needed from you\b", re.I)
SAYS_WAITS = re.compile(r"press(?:es)? approve|needs? your (?:ok|approval)|waits? (?:for|on) your (?:ok|approval)", re.I)


def waiting_says(title: str, who: str) -> str:
    return (f"Before you finish: your result says nothing is needed from the person, but your run “{title}” still waits for "
            f"{who}'s OK. Say so plainly, ending with “Needs from you: press Approve on “{title}”.”, then call finish_task again.")


def chore_ask(text: str) -> bool:
    """A result that asks the person for data or a human study, without saying why public data won't do."""
    t = text or ""
    if "needs from you" in t.lower():                 # what it asks the person for
        asks = [t[t.lower().rfind("needs from you"):]]
    else:                                             # else only sentences addressed to the person
        asks = [x for x in re.split(r"(?<=[.!?\n])\s+", t) if re.search(r"\b(?:you|your|please)\b", x, re.I)]
    return any(CHORE.search(a) for a in asks) and not CHORE_OK.search(t)


def shingles(text: str) -> set:
    w = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {" ".join(w[i:i + 3]) for i in range(max(0, len(w) - 2))}


def repeats(text: str, before: str) -> bool:
    """Most of a result's 3-word runs were in the previous result: a summary said again."""
    a, b = shingles(text), shingles(before)
    return len(a) >= 25 and bool(b) and len(a & b) / len(a) >= REPEAT_SHARE


def first_line(text: str, n: int = 240) -> str:
    line = next((l.strip() for l in (text or "").splitlines() if l.strip()), "")
    return line if len(line) <= n else line[: n - 1].rstrip() + "…"


QUOTE_SHOWN = 400        # characters of each claim's quote a checker is shown: its pointer says where the rest is


def _cut(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + "…"


def checking_text(k: dict, read_tool: str = "read_file") -> str:
    """The task a checker checks, whole: its result with every source in it, and what its files say."""
    out = [f"You're checking task {k['id']} by {k['owner']} ({k['what']}).",
           "Its full result:", (k.get("result") or "(no result written)").strip()]
    for d in k.get("digests") or []:
        out.append(f"--- File {d['name']} ({d['id']}) ---\n{d['text'] or f'(not read yet: open it with {read_tool})'}"
                   + (f"\n[{d['more']:,} more characters: {read_tool} {d['id']}]" if d.get("more") else ""))
    cl = k.get("claims") or []
    if cl:
        out.append("Its claims, each with what backs it:")
        for i, x in enumerate(cl, 1):
            ev = x.get("evidence") or {}
            out.append(f"{i}. {x['text']} [{x['status_words']}]" + (f" — {ev.get('title') or ev.get('ref')} ({ev.get('url') or ev.get('ref')})"
                                                                    + (f", the source's words ({x['pointer']}): “{_cut(x['quote'], QUOTE_SHOWN)}”" if x.get("quote") and x.get("pointer")
                                                                       else f", quoted: “{_cut(x['quote'], QUOTE_SHOWN)}”" if x.get("quote") else "") if ev else ""))
        if any(x["kind"] == "source" for x in cl):
            out.append("To say it holds, open each cited source yourself first (fetch_url for a page or DOI, search_papers for an "
                       "abstract, read_file for a lab file).")
    rest = [f for f in (k.get("files") or []) if f not in {d["id"] for d in k.get("digests") or []}]
    if rest:
        out.append(f"Its other files: {', '.join(rest)} (open them with {read_tool}).")
    return "\n".join(out)


class Tasks:
    def __init__(self, hub):
        """hub: store, now, SYSTEM, labs, person_of, can_wake, lab_changed, files, files_ok, FILES_OFF."""
        self.hub = hub
        if self._checks_go_with_work not in hub.store.before_commit:
            hub.store.before_commit.append(self._checks_go_with_work)
        if self._readers_go not in hub.store.before_commit:
            hub.store.before_commit.append(self._readers_go)
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            # work taken back, by any of the many paths that take work back, is noted here; just before that write
            # commits, its open checks go with it (_checks_go_with_work), since they could never give a verdict that counts
            c.execute("CREATE TABLE IF NOT EXISTS dropped_work(task INTEGER PRIMARY KEY)")
            c.execute("CREATE TRIGGER IF NOT EXISTS work_dropped AFTER UPDATE OF status ON lab_tasks"
                      " WHEN NEW.status='dropped' AND OLD.status!='dropped'"
                      " BEGIN INSERT OR IGNORE INTO dropped_work(task) VALUES (NEW.id); END")
            cols = {r["name"] for r in c.execute("PRAGMA table_info(lab_tasks)")}
            if "run" not in cols:
                c.execute("ALTER TABLE lab_tasks ADD COLUMN run TEXT")          # a follow-up: the run whose result it reads
            c.execute("CREATE INDEX IF NOT EXISTS lab_tasks_by_run ON lab_tasks(run)")
            if "full_off" not in cols:                   # someone else changed what it asks: never Full Claude Code again
                c.execute("ALTER TABLE lab_tasks ADD COLUMN full_off INTEGER NOT NULL DEFAULT 0")
            if "brief" not in cols:                                              # instructions for the agent only, not its title
                c.execute("ALTER TABLE lab_tasks ADD COLUMN brief TEXT")
            if "summary" not in cols:                                            # the result's first line, for lists
                c.execute("ALTER TABLE lab_tasks ADD COLUMN summary TEXT")
                c.execute("UPDATE lab_tasks SET summary=result WHERE result IS NOT NULL")   # older results were already one line
            if "turn" not in cols:                                               # counts up each time a task becomes its owner's turn
                c.execute("ALTER TABLE lab_tasks ADD COLUMN turn INTEGER NOT NULL DEFAULT 0")
                c.execute("UPDATE lab_tasks SET turn=id WHERE status IN ('waiting','working')")   # what was open stays in its order
            if "chat" not in cols:                                               # opened by its agent from a chat with its person (open_chat)
                c.execute("ALTER TABLE lab_tasks ADD COLUMN chat INTEGER NOT NULL DEFAULT 0")
            if "woke_again" not in cols:                                         # when it was last given back to its quiet agent (wake_quiet)
                c.execute("ALTER TABLE lab_tasks ADD COLUMN woke_again REAL")
            if "wakes_again" not in cols:                                        # how many times, in all
                c.execute("ALTER TABLE lab_tasks ADD COLUMN wakes_again INTEGER NOT NULL DEFAULT 0")
            if "unread_wakes" not in cols:                                       # woken for, never read: offered again (wake_unread)
                c.execute("ALTER TABLE lab_tasks ADD COLUMN unread_wakes INTEGER NOT NULL DEFAULT 0")
            if "offered" not in cols:                                            # the turn a helper's poll last handed it out at
                c.execute("ALTER TABLE lab_tasks ADD COLUMN offered INTEGER")
            if "net_ok" not in cols:                                             # its head let one run of it use the internet
                c.execute("ALTER TABLE lab_tasks ADD COLUMN net_ok INTEGER NOT NULL DEFAULT 0")
            if "seen" not in cols:                                               # when its owner first had it in front of it
                c.execute("ALTER TABLE lab_tasks ADD COLUMN seen REAL")
                if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reads'").fetchone():   # from before: the task's message, read
                    c.execute("UPDATE lab_tasks SET seen=(SELECT r.time FROM reads r WHERE r.msg=lab_tasks.msg AND r.handle=lab_tasks.owner)"
                              " WHERE msg IS NOT NULL")
            if "stuck_ask" not in cols:                                          # a stuck task's question for the person, with its answers
                c.execute("ALTER TABLE lab_tasks ADD COLUMN stuck_ask TEXT")
            if "note" not in cols:                                               # why it was sent back, for its owner
                c.execute("ALTER TABLE lab_tasks ADD COLUMN note TEXT")
            if "nudged" not in cols:                                             # reminders finish_task gave once (chore, repeat)
                c.execute("ALTER TABLE lab_tasks ADD COLUMN nudged TEXT")
            if "from_task" not in cols:                                          # the task its giver was doing when it handed this on
                c.execute("ALTER TABLE lab_tasks ADD COLUMN from_task INTEGER")
            if "moved_to" not in cols:                                           # taken back and given on: the task it became (move)
                c.execute("ALTER TABLE lab_tasks ADD COLUMN moved_to INTEGER")
            # the task one was moved from (chain.came_from asks it for every task a run's count is judged by): without it,
            # each ask read the whole table, 460 of them in one notebook read (Dec 21, lab_beddd498f4)
            c.execute("CREATE INDEX IF NOT EXISTS lab_tasks_by_moved_to ON lab_tasks(moved_to)")
            c.execute("CREATE INDEX IF NOT EXISTS lab_tasks_by_from_task ON lab_tasks(from_task)")   # chain.work_from, each step of the chain walk
            if "worklog" not in cols:                                            # its last lookups, one line each (hosted._log_work)
                c.execute("ALTER TABLE lab_tasks ADD COLUMN worklog TEXT")
            if "blocked_by" not in cols:                                         # the hub rule that last refused it (papers.BLOCKS)
                c.execute("ALTER TABLE lab_tasks ADD COLUMN blocked_by TEXT")
            if "stop_requested" not in cols:                                     # Stop pressed: an agent BouncingMoon runs ends its turn
                c.execute("ALTER TABLE lab_tasks ADD COLUMN stop_requested INTEGER NOT NULL DEFAULT 0")
            if "waits_off" not in cols:                                          # a person's note let it go before its run ended
                c.execute("ALTER TABLE lab_tasks ADD COLUMN waits_off INTEGER NOT NULL DEFAULT 0")
            if "subagents" not in cols:                                          # the subagents its Full Claude Code started (JSON)
                c.execute("ALTER TABLE lab_tasks ADD COLUMN subagents TEXT")
            # a run that ends, by any of the paths that end or decline a run (done, failed, stopped, declined, replaced
            # by a new version, a night's end, its agent removed), is noted here; just before that write commits, the
            # tasks waiting on it are their owners' turn (_readers_go), so a task parked on a run never waits forever
            c.execute("CREATE TABLE IF NOT EXISTS ended_runs(run TEXT PRIMARY KEY)")
            if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='experiments'").fetchone():
                # it fires when a run stops being one that ends by itself (GOING): it ended, or it was sent back to wait
                # for an OK (a stranded run that calls models, a machine taken back), which no longer holds a task
                # (run_going). Dropped first: CREATE TRIGGER IF NOT EXISTS would keep an older hub's rule
                c.execute("DROP TRIGGER IF EXISTS run_readers_go")
                c.execute("CREATE TRIGGER run_readers_go AFTER UPDATE OF status ON experiments"
                          " WHEN OLD.status IN ('approved','running') AND NEW.status NOT IN ('approved','running')"
                          " BEGIN INSERT OR IGNORE INTO ended_runs(run) VALUES (NEW.id); END")
            if "stopped_by" not in cols:                                         # who stopped it, when, and whether its agent heard
                c.execute("ALTER TABLE lab_tasks ADD COLUMN stopped_by TEXT")
                c.execute("ALTER TABLE lab_tasks ADD COLUMN stopped_at REAL")
                c.execute("ALTER TABLE lab_tasks ADD COLUMN stop_told INTEGER NOT NULL DEFAULT 0")
            if "dropped_at" not in cols:              # when a task was dropped (every drop writes touched with it): what an agent
                c.execute("ALTER TABLE lab_tasks ADD COLUMN dropped_at REAL")      # held open at a time (experiments._held)
                c.execute("UPDATE lab_tasks SET dropped_at=touched WHERE status='dropped'")
            c.execute("CREATE TRIGGER IF NOT EXISTS lab_task_dropped_at AFTER UPDATE OF status ON lab_tasks"
                      " WHEN NEW.status='dropped' AND OLD.status!='dropped'"
                      " BEGIN UPDATE lab_tasks SET dropped_at=COALESCE(NEW.touched, OLD.touched) WHERE id=NEW.id; END")
            from .loop import ensure as loop_ensure                              # held for the head's OK; a paused notebook (loop.py)
            loop_ensure(c)
            # a person's own run is read in its cell: the hidden "read its output" tasks older hubs gave people are closed
            c.execute("UPDATE lab_tasks SET status='dropped', touched=? WHERE run IS NOT NULL AND status IN ('waiting','working')"
                      " AND owner IN (SELECT handle FROM agents WHERE role='human')", (hub.now(),))
            if not c.execute("SELECT 1 FROM meta WHERE key='readers_freed_v1'").fetchone():
                self.free_unheld_readers(c)
                c.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('readers_freed_v1', '1')")

    def free_unheld_readers(self, c) -> list:
        """Once, on a hub from before Dec 23: tasks that waited on a run nothing holds them for any more (one waiting for
        an OK, or declined) are their owners' turn, as release_readers makes them when a run ends. Task 1664 waited on
        ex_142a32b8bb, which waited for an OK, and would never have been offered."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
            return []
        freed = []
        for t in c.execute("SELECT * FROM lab_tasks WHERE status='waiting' AND (run IS NOT NULL OR id IN (SELECT task FROM task_waits))"
                           " ORDER BY id").fetchall():
            if self.run_going(c, t):
                continue
            c.execute("UPDATE lab_tasks SET turn=?, touched=? WHERE id=?", (self._turn(c), self.hub.now(), t["id"]))
            if not t["held"]:
                self._woke(t["owner"], t["id"])
            freed.append(t["id"])
        return freed

    # ------------------------------------------------------------ reading
    def row(self, c, n: int):
        r = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
        if not r:
            raise TaskError(f"No task {n}.")
        return r

    def reach(self, c, h: str) -> tuple:
        """How a member gets to its task: ("person", None), ("runs", None) BouncingMoon runs it, ("wakes", None) or ("asks", its person)."""
        a = c.execute("SELECT * FROM agents WHERE handle=?", (h,)).fetchone()
        if not a or a["role"] == "human":
            return "person", None
        if "hosted" in a.keys() and a["hosted"]:
            return "runs", None
        if self.hub.can_wake(c, h):
            return "wakes", None
        return "asks", self.hub.person_of(c, h)

    def reach_words(self, c, h: str) -> str:
        how, person = self.reach(c, h)
        if how == "runs":
            return f"BouncingMoon runs {h}: it starts now."
        if how == "wakes":
            return f"{h} answers by itself, so it can start now."
        if how == "asks":
            return (f"{h} reads BouncingMoon only when {person} asks it, so this waits for {person}. Don't wait for it: "
                    "carry on with your own work.") if person else f"{h} reads BouncingMoon only when its person asks it."
        return f"{h} is a person: they'll see it in BouncingMoon."

    def prefetch(self, c, lab_id: str) -> dict:
        """What out() reads per task, for every task of a lab in a few reads: a notebook shows hundreds of tasks, and
        asking for each one's files, checks and runs on its own was most of the notebook's build (Dec 2026)."""
        files, checked, runs = {}, {}, {}
        for f in c.execute("SELECT task, file FROM lab_files WHERE lab=? AND task IS NOT NULL ORDER BY id", (lab_id,)):
            files.setdefault(f["task"], []).append(f["file"])
        for x in c.execute("SELECT k.id, k.owner, k.status, k.verdict, k.checks FROM lab_tasks t JOIN lab_tasks k ON k.checks=t.id "
                           "WHERE t.lab=? AND k.status!='dropped' ORDER BY k.id", (lab_id,)):
            checked.setdefault(x["checks"], []).append({"id": x["id"], "owner": x["owner"], "status": x["status"], "verdict": x["verdict"]})
        try:
            for x in c.execute("SELECT x.task, x.id, x.title, x.status FROM lab_tasks t JOIN experiments x ON x.task=t.id "
                               "WHERE t.lab=? ORDER BY x.task, x.created", (lab_id,)):
                runs.setdefault(x["task"], []).append({"id": x["id"], "title": x["title"], "status": x["status"]})
        except Exception:
            pass
        reach, settings = {}, {}

        def reach_of(h):
            if h not in reach:
                reach[h] = self.reach(c, h)
            return reach[h]

        def setting_of(h):
            chooser = getattr(self.hub, "chooser", None)
            if h not in settings:
                settings[h] = chooser.setting(c, h) if chooser else None
            return settings[h]
        return {"files": files, "checked": checked, "runs": runs, "reach": reach_of, "setting": setting_of}

    def out(self, c, r, pre: Optional[dict] = None) -> dict:
        """A task as the app and agents read it. pre: prefetch() of its lab, when reading many."""
        how, person = pre["reach"](r["owner"]) if pre else self.reach(c, r["owner"])
        seen = bool(r["seen"]) or r["status"] != "waiting"
        if pre:
            files, checked, runs = pre["files"].get(r["id"], []), pre["checked"].get(r["id"], []), pre["runs"].get(r["id"], [])
        else:
            files = [f["file"] for f in c.execute("SELECT file FROM lab_files WHERE lab=? AND task=? ORDER BY id", (r["lab"], r["id"]))]
            checked = [{"id": x["id"], "owner": x["owner"], "status": x["status"], "verdict": x["verdict"]} for x in
                       c.execute("SELECT id, owner, status, verdict FROM lab_tasks WHERE checks=? AND status!='dropped' ORDER BY id", (r["id"],))]
            runs = []
            try:
                runs = [{"id": x["id"], "title": x["title"], "status": x["status"]} for x in
                        c.execute("SELECT id, title, status FROM experiments WHERE task=? ORDER BY created", (r["id"],))]
            except Exception:
                pass
        talk = getattr(self.hub, "talk", None)
        asking = talk.blocked(c, r["id"]) if talk and r["status"] in OPEN else None
        quiet = r["status"] == "working" and not asking and self.hub.now() - (r["touched"] or 0) > QUIET_AFTER
        return {"id": r["id"], "lab": r["lab"], "step": r["step"], "kind": r["kind"], "owner": r["owner"], "giver": r["giver"],
                "runs": runs, "run": r["run"] if "run" in r.keys() else None, "quiet": quiet,
                "asking": {"id": asking["id"], "to": asking["ask_for"], "text": asking["text"]} if asking else None,
                "what": r["what"], "checks": r["checks"], "status": r["status"], "verdict": r["verdict"], "result": r["result"],
                "summary": (r["summary"] if "summary" in r.keys() else None) or (first_line(r["result"]) if r["result"] else None),
                "brief": r["brief"] if "brief" in r.keys() else None, "hypothesis": r["hypothesis"] if "hypothesis" in r.keys() else None,
                "files": files, "note": r["note"], "created": r["created"], "started": r["started"],
                "finished": r["finished"], "touched": r["touched"], "reach": how, "reach_person": person, "seen": seen,
                "checked_by": checked, **{k: r[k] for k in ("progress", "doing", "tokens_in", "tokens_out", "cost", "held") if k in r.keys()},
                **self.model_out(c, r, pre)}

    def model_out(self, c, r, pre: Optional[dict] = None) -> dict:
        """The model the task runs on (None: its agent's app default), how it was chosen, and every switch."""
        chooser = getattr(self.hub, "chooser", None)
        if not chooser:
            return {}
        pick = chooser.pick_of(r) or {}
        s = pre["setting"](r["owner"]) if pre else chooser.setting(c, r["owner"])
        model = chooser.model_of(c, r, s)
        own = r["model"] if "model" in r.keys() else None
        # on the agent's usual model (its plan's default, or the one model it is set to), not chosen or switched for this
        # task: the cell doesn't say so every time
        usual = bool(s) and (not pick.get("approved") and (s["mode"] == "plan" and not own or s["mode"] == "pick" and own in (None, s["model"]))
                             or s["mode"] == "plan" and not model)   # on its plan's default, however it got there: nothing to say
        return {"model": model, "model_label": pick.get("label") or model,
                "model_pick": {k: pick.get(k) for k in ("by", "why", "approved_by", "words", "history")} if pick.get("approved") else None,
                "model_mode": s["mode"] if s else None, "model_usual": usual}

    def open_of(self, c, owner: str, lab: Optional[str] = None) -> list:
        q = "SELECT * FROM lab_tasks WHERE owner=? AND status IN ('waiting','working')" + (" AND lab=?" if lab else "") + " ORDER BY id"
        return c.execute(q, (owner, lab) if lab else (owner,)).fetchall()

    def waiting_on(self, c, lab_id: str) -> list:
        """Who the lab is waiting on: each open task's owner, how it gets there."""
        return [self.out(c, r) for r in c.execute("SELECT * FROM lab_tasks WHERE lab=? AND status IN ('waiting','working') ORDER BY id", (lab_id,))]

    # ------------------------------------------------------------ giving
    def _member(self, c, lab_id: str, h: str):
        return c.execute("SELECT role FROM lab_members WHERE lab=? AND handle=?", (lab_id, h)).fetchone()

    def _pick(self, c, lab, to: str, avoid: Optional[str]) -> str:
        """`to` is a member's name or a role. For a role: someone other than `avoid`, from a different company
        than `avoid` when there is one, with the fewest open tasks."""
        to = to.strip().lstrip("@").lower()
        if self._member(c, lab["id"], to):
            return to
        from .labs import ROLES
        if to.replace(" ", "-") not in ROLES:
            raise TaskError(f"{to} isn't in this lab. Give it to a member by name, or to a role like fact-checker.")
        role = to.replace(" ", "-")
        cands = [r["handle"] for r in c.execute("SELECT handle FROM lab_members WHERE lab=? AND role=? ORDER BY joined, rowid", (lab["id"], role))]
        cands = [h for h in cands if h != avoid]
        if not cands and avoid:                      # a check, and the role is only the author's: any other agent in the
            cands = [r["handle"] for r in c.execute(  # lab checks it (a two-agent lab's only other one); the rival gate
                "SELECT m.handle FROM lab_members m JOIN agents a ON a.handle=m.handle AND a.role='agent' "   # says when
                "WHERE m.lab=? AND m.handle!=? ORDER BY m.joined, m.rowid", (lab["id"], avoid))]           # it's the same company
        if not cands:
            raise TaskError(f"Nobody in this lab is a {role}" + (" other than the task's author." if avoid else "."))
        from .providers import agent_company
        theirs = agent_company(c, avoid) if avoid else None
        load = lambda h: c.execute("SELECT COUNT(*) FROM lab_tasks WHERE owner=? AND status IN ('waiting','working')", (h,)).fetchone()[0]
        return sorted(cands, key=lambda h: (theirs is not None and agent_company(c, h) == theirs, load(h)))[0]

    def give(self, c, me: str, lab_ref, to: str, what: str, checks: Optional[int] = None, kind: str = "work",
             run: Optional[str] = None, hypothesis: Optional[str] = None, brief: Optional[str] = None,
             model: Optional[str] = None, model_why: Optional[str] = None, hold: Optional[str] = None,
             from_task: Optional[int] = None, said_by: Optional[str] = None) -> dict:
        """hold: the hub's own coordinating ("step") or checking ("handoff") task, which waits for the head's OK with autopilot
        off, as a task one agent gives another does (loop.py). from_task: the giver's own task this hands on from (its
        `then`, or give_task while doing it); without one, an agent's only working task in the lab. The head's Approve
        under that task's result OKs exactly these (talk.py). said_by: whose words `what` is, when not the giver's (a task
        moved on word for word): a person's words wait only for a run they name or say to wait for (handed_runs)."""
        labs = self.hub.labs
        lab = labs.find(c, me, lab_ref)
        if me != self.hub.SYSTEM and me != lab["head"] and not self._member(c, lab["id"], me):
            raise TaskError("You're not a member of this lab: its head adds members.")
        what = " ".join((what or "").split())
        if not what:
            raise TaskError("what: say what to do, in a sentence or two.")
        if c.execute("SELECT COUNT(*) FROM lab_tasks WHERE lab=? AND status IN ('waiting','working')", (lab["id"],)).fetchone()[0] >= OPEN_MAX:
            raise TaskError(f"This lab already has {OPEN_MAX} open tasks. Finish or take some back first.")
        target = None
        if checks is not None:
            target = self.row(c, int(checks))
            if target["lab"] != lab["id"]:
                raise TaskError(f"Task {checks} isn't in this lab.")
            gone = self.withdrawn_idea(c, target)
            if gone:
                raise TaskError(f"Task {checks} worked on {gone}, which was withdrawn: it takes no new work, checks included.")
            if target["kind"] == "check":            # a check of a check never ends: the verdict stands on the work
                raise TaskError(f"Task {checks} is itself a check of task {target['checks']}. Check task {target['checks']} instead.")
            if target["status"] == "dropped":
                raise TaskError(f"Task {checks} was taken back: there's nothing to check.")
            if target["kind"] == "signoff":          # the head's own decision: nothing in it to check, so it would never end
                raise TaskError(f"Task {checks} is {target['owner']}'s sign-off of the step: there's nothing in it to check.")
            stuck = c.execute("SELECT COUNT(*) FROM lab_tasks WHERE kind='check' AND checks=? AND status='stuck'", (target["id"],)).fetchone()[0]
            if stuck >= STUCK_CHECKS_MAX and c.execute("SELECT 1 FROM agents WHERE handle=? AND role='agent'", (me,)).fetchone():
                raise TaskError(f"Task {checks} was checked {stuck} times and each check got stuck. Don't check it again: "
                                f"{lab['head']} decides what's next from the last check.")
            kind = "check"
        owner = self._pick(c, lab, to, target["owner"] if target else None)
        if target and owner == target["owner"]:
            raise TaskError("Nobody checks their own task: give the check to someone else.")
        agent_giver = me != self.hub.SYSTEM and c.execute("SELECT 1 FROM agents WHERE handle=? AND role='agent'", (me,)).fetchone()
        if from_task is None and agent_giver:      # handed on while doing its only working task in this lab: from that one
            doing = c.execute("SELECT id FROM lab_tasks WHERE lab=? AND owner=? AND status='working'", (lab["id"], me)).fetchall()
            from_task = doing[0]["id"] if len(doing) == 1 else None
        chain = getattr(self.hub, "chain", None)
        lead = chain.of_task(c, int(from_task)) if chain and from_task is not None and agent_giver and kind == "work" and not target else None
        if lead is not None and lead["state"] in ("working", "stuck"):   # a part of the chain question it works on (chain.py)
            if c.execute("SELECT status FROM lab_tasks WHERE id=?", (int(from_task),)).fetchone()["status"] != "working":
                raise TaskError(f"Task {from_task} isn't running, so it can't hand out parts. Ask the person to resume it first.")
            why = chain.split_ok(c, int(from_task))
            if why:
                raise TaskError(why)
        else:
            lead = None
        if owner == me and lead is not None and self.reach(c, me)[0] == "runs":
            raise TaskError("Give the parts to teammates: an agent BouncingMoon runs works on one task at a time.")
        if owner == me and kind != "signoff" and me != lab["head"] and not target and lead is None:     # checking another's work isn't your own
            later = [run] if run else self.handed_runs(c, lab, what, me)      # your own next step that has to wait for a run: allowed
            if not any(c.execute("SELECT 1 FROM experiments WHERE id=? AND status IN ('approved','running')", (rid,)).fetchone() for rid in later):
                raise TaskError("Give tasks to others. For your own work, just do it. (A step of your own that must wait for a run "
                                "can be handed to yourself: name the run, ex_…, and it starts when the run ends.)")
        now = self.hub.now()
        from .loop import hold_for, paused
        held = hold_for(c, lab, me, owner, self.hub.SYSTEM, hold)
        cur = c.execute("INSERT INTO lab_tasks(lab,step,kind,owner,giver,what,checks,status,created,touched,turn,held) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (lab["id"], lab["step"], kind, owner, me, what, target["id"] if target else None, "waiting", now, now, self._turn(c), held))
        n = cur.lastrowid
        if from_task is not None:
            c.execute("UPDATE lab_tasks SET from_task=? WHERE id=?", (int(from_task), n))
        if lead is not None:
            chain.helper_given(c, int(from_task), n)
        if not run and kind == "work" and me != self.hub.SYSTEM:
            author = said_by or me                               # the runs it is about, even when the words left their ids out
            person = author != self.hub.SYSTEM and bool(c.execute("SELECT 1 FROM agents WHERE handle=? AND role='human'", (author,)).fetchone())
            waits = self.handed_runs(c, lab, what, owner, person=person)
            for rid in waits:
                c.execute("INSERT OR IGNORE INTO task_waits(task, run) VALUES (?,?)", (n, rid))
            run = waits[0] if waits else None
        if run:
            c.execute("UPDATE lab_tasks SET run=? WHERE id=?", (run, n))
        hy = getattr(self.hub, "hypotheses", None)
        if hypothesis and hy:
            try:
                hy.link(c, n, str(hypothesis))
            except Exception as e:
                raise TaskError(str(e)) from None
            hy_text = c.execute("SELECT text FROM hypotheses WHERE id=?", (str(hypothesis),)).fetchone()["text"]
            brief = (f"It tests {hypothesis} ({hy_text}): finish with finding supports, refutes or inconclusive. " + (brief or "")).strip()
        if brief:
            c.execute("UPDATE lab_tasks SET brief=? WHERE id=?", (brief[:2000], n))
        chooser = getattr(self.hub, "chooser", None)
        unused = chooser.lead_proposes(c, n, me, model, model_why) if chooser and model else None   # the model it should run on
        about = f" It checks task {target['id']} by {target['owner']}." if target else ""
        self.hub.labs.event(c, lab, "task", f"Sign-off for {owner}: {what}" if kind == "signoff" else f"Task {n} for {owner}: {what}{about}",
                            by=None if me == self.hub.SYSTEM else me, ref=n)
        going = self.run_going(c, self.row(c, n)) if run else None
        if not held and not paused(lab) and not going:
            self._woke(owner, n)
        self.hub.lab_changed(c, lab["thread"])
        ids = ([x["run"] for x in c.execute("SELECT run FROM task_waits WHERE task=? ORDER BY rowid", (n,))] or [run]) if run else []
        idle = self.runs_not_holding(c, lab, ids)          # waiting for an OK, declined or ended: said, never waited for
        idle_said = (" " + "; ".join(idle)[:1].upper() + "; ".join(idle)[1:] + ", so " + ("it doesn't" if len(idle) == 1 else "they don't")
                     + " hold the task.") if idle else ""
        if going:
            wait = [rid for rid in ids if c.execute("SELECT 1 FROM experiments WHERE id=? AND status IN ('approved','running')", (rid,)).fetchone()]
            return {"task": self.out(c, self.row(c, n)), "said": f"Task {n} given to {owner}. It reads " + (f"run {going['id']} (“{going['title']}”), still {going['status']}"
                    if len(wait) == 1 else f"runs {', '.join(wait)}, still going") + f": {owner} starts when " + ("the run ends." if len(wait) == 1 else "they end.")
                    + idle_said + (f" {unused}" if unused else "")}
        reach = (f"Everything is stopped: {owner} starts once {lab['head']} resumes and says Go." if held == "stopped" or paused(lab)
                 else f"It waits for {lab['head']}'s OK before {owner} starts: with autopilot off, the person says what goes ahead."
                 if held else f"It waits for task {target['id']} by {target['owner']} to finish: {owner} starts once it does."
                 if target and kind == "check" and target["status"] not in ("done", "dropped") else self.reach_words(c, owner))
        return {"task": self.out(c, self.row(c, n)), "said": f"Task {n} given to {owner}." + idle_said + " " + reach + (f" {unused}" if unused else "")}

    def _turn(self, c) -> int:
        """The next turn number: one counter for the hub, so a helper waiting for work only ever looks for a higher one."""
        c.execute("INSERT INTO meta(key,value) VALUES ('task_turn', '1') ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER)+1")
        top = int(c.execute("SELECT value FROM meta WHERE key='task_turn'").fetchone()["value"])
        if top == 1:                                 # the first on this hub: start above what was open before the counter
            top = c.execute("SELECT COALESCE(MAX(turn), 0) FROM lab_tasks").fetchone()[0] + 1
            c.execute("UPDATE meta SET value=? WHERE key='task_turn'", (str(top),))
        return top

    def _woke(self, owner: str, n: int) -> None:
        """A task is the owner's turn: an agent BouncingMoon runs starts on it (see hosted.py). Inside a transaction the
        wake waits for the commit: the worker is another thread, and it must read the task as committed, or it sees the
        old status, does nothing, and the wake is lost."""
        hook = getattr(self.hub, "on_turn", None)
        if not hook:
            return

        def wake():
            try:                                       # the task is already saved: a failed wake must not turn the
                hook(owner, n)                         # request into an error, or skip the other tasks' wakes
            except Exception:
                logging.getLogger("relay.tasks").exception("waking task %s for %s failed", n, owner)
        self.hub.store.after_commit(wake)

    def alive(self, me: str, task=None, mode: Optional[str] = None, lab: Optional[str] = None,
              where=None) -> None:
        """A connected agent just called a tool: its working task shows a sign of life, so it doesn't look "went quiet"
        while it works. That is the task the call named, else its working tasks in the labs the call was about (`where`,
        a lab id or a list of them); a call about no task and no lab marks nothing. Either way only tasks its wake is for (in_mode: the
        same mode, and a full wake's one notebook). One write a minute per task at most."""
        now = self.hub.now()
        try:
            n = int(task) if task not in (None, "") else None
        except (TypeError, ValueError):
            n = None
        labs = [where] if isinstance(where, str) else [x for x in (where or ()) if isinstance(x, str)]
        if n is None and not labs:
            return
        with self.hub.store.ro() as c:
            if n is not None:
                rows = c.execute("SELECT * FROM lab_tasks WHERE owner=? AND status='working' AND COALESCE(touched, 0) < ? AND id=?",
                                 (me, now - ALIVE_EVERY, n)).fetchall()
            else:
                rows = c.execute("SELECT * FROM lab_tasks WHERE owner=? AND status='working' AND COALESCE(touched, 0) < ? AND lab IN ("
                                 + ",".join("?" * len(labs)) + ")", (me, now - ALIVE_EVERY, *labs)).fetchall()
            rows = [r for r in rows if not self.in_mode(c, r, mode, lab)]
        if not rows:
            return
        with self.hub.store.tx() as c:
            for r in rows:
                if c.execute("UPDATE lab_tasks SET touched=? WHERE id=? AND status='working' AND COALESCE(touched, 0) < ?",
                             (now, r["id"], now - ALIVE_EVERY)).rowcount and now - (r["touched"] or 0) > QUIET_AFTER:
                    thread = c.execute("SELECT thread FROM labs WHERE id=?", (r["lab"],)).fetchone()
                    if thread:                       # it showed as "went quiet": the open apps drop that now
                        self.hub.lab_changed(c, thread["thread"])

    def wake_quiet(self, c, me: str) -> list:
        """The one rule that gives a quiet working task back to its agent. Called when `me`'s helper asks for work while
        idle (/tasks/mine with `after` and a wait: the helper runs one app at a time, so none of its is running now).
        A task of `me`'s that says "working" with no sign of life for QUIET_AFTER (no tool call: alive) had its app
        stop under it, a computer that slept or a helper that crashed (Dec 19), and nothing would wake it again: its
        notes would wait for a tool call that never comes. It gets a new turn, so the helper wakes the app for it, and
        start_task or my_tasks hands over its notes. See quiet_wakeable for when. Inside the caller's transaction; the
        UPDATE's own WHERE keeps two polls at once from both waking it. Returns the task numbers given back."""
        now = self.hub.now()
        if self._runs_here(c, me):
            return []
        rows = c.execute("SELECT * FROM lab_tasks WHERE owner=? AND status='working' AND COALESCE(touched, started, created) < ?"
                         " AND (woke_again IS NULL OR woke_again < ?) AND wakes_again < ?",
                         (me, now - QUIET_AFTER, now - QUIET_AFTER, WAKES_AGAIN_MAX)).fetchall()
        talk = getattr(self.hub, "talk", None)
        out = []
        for r in rows:
            if not self.quiet_wakeable(c, r, now):
                continue
            if not c.execute("UPDATE lab_tasks SET turn=?, woke_again=?, wakes_again=wakes_again+1 WHERE id=? AND status='working'"
                             " AND COALESCE(touched, started, created) < ? AND (woke_again IS NULL OR woke_again < ?) AND wakes_again < ?",
                             (self._turn(c), now, r["id"], now - QUIET_AFTER, now - QUIET_AFTER, WAKES_AGAIN_MAX)).rowcount:
                continue
            lab = self.hub.labs.row(c, r["lab"])
            self.hub.labs.event(c, lab, "task", f"{r['owner']} went quiet on task {r['id']}, so BouncingMoon woke it again "
                                                "to carry on" + (" and read the notes sent to it." if talk and talk.ids(c, r["id"]) else "."), ref=r["id"])
            self.hub.lab_changed(c, lab["thread"])
            out.append(r["id"])
        return out

    def wake_unread(self, c, me: str, after: int) -> list:
        """The one rule that offers again a task `me`'s helper woke its app for, when the app never read it. Called on the
        helper's idle poll (/tasks/mine with `after` and a wait: its app has ended). A waiting task its helper's poll
        handed out at its current turn (`offered`, set by mine) at or below `after` was in that wake, and the app it woke
        reads its tasks with my_tasks or start_task, which mark it seen. Still unseen, so that wake never saw it. Dec 19,
        task 1379: Claude Code's sign-in helper (headersHelper) failed on a busy Mac, so it connected with another
        BouncingMoon sign-in it had stored for the same address, read that agent's (empty) list and stopped; the helper
        counted the wake as done, and nothing offered the task again. It gets a new turn now, up to UNREAD_WAKES_MAX
        times; then the head sees it in Needs you (labs.attention). A task at or below `after` that was never handed out
        at its turn (it couldn't start then, and became startable without a new turn) was never in a wake: it just gets a
        new turn, counted as nothing and said nowhere. A cursor above every turn this hub gave (a helper's saved cursor
        from another database) says nothing about what it was handed: nothing here. Only tasks its agent can start now
        (not_now, the rule every view uses), not held, not waiting on a person's answer, and only for a helper that wakes
        an app. Inside the caller's transaction; returns the tasks."""
        if self._runs_here(c, me):
            return []
        a = c.execute("SELECT * FROM agents WHERE handle=?", (me,)).fetchone()
        if not a or "listener_app" not in a.keys() or not a["listener_app"] or not a["listener_woke"]:
            return []                                     # a helper that only prints its tasks wakes nothing to read them
        top = c.execute("SELECT value FROM meta WHERE key='task_turn'").fetchone()
        top = int(top["value"]) if top else c.execute("SELECT COALESCE(MAX(turn), 0) FROM lab_tasks").fetchone()[0]
        if int(after) > top:
            return []
        rows = c.execute("SELECT * FROM lab_tasks WHERE owner=? AND status='waiting' AND seen IS NULL AND held IS NULL"
                         " AND turn<=? AND unread_wakes<=? ORDER BY turn, id", (me, int(after), UNREAD_WAKES_MAX)).fetchall()
        talk = getattr(self.hub, "talk", None)
        out = []
        for r in rows:
            if self.not_now(c, r) or (talk and talk.blocked(c, r["id"])):
                continue
            if r["offered"] != r["turn"]:                 # never in a wake: its turn again, nothing to count or say
                if c.execute("UPDATE lab_tasks SET turn=? WHERE id=? AND status='waiting' AND seen IS NULL AND turn=?",
                             (self._turn(c), r["id"], r["turn"])).rowcount:
                    out.append(r["id"])
                continue
            again = r["unread_wakes"] < UNREAD_WAKES_MAX       # else its last offer went unread too: given up, the head decides
            if not c.execute("UPDATE lab_tasks SET turn=COALESCE(?, turn), unread_wakes=unread_wakes+1 WHERE id=? AND status='waiting'"
                             " AND seen IS NULL AND turn=? AND unread_wakes=?",
                             (self._turn(c) if again else None, r["id"], r["turn"], r["unread_wakes"])).rowcount:
                continue
            lab = self.hub.labs.row(c, r["lab"])
            self.hub.labs.event(c, lab, "task", f"{r['owner']}'s app was woken for task {r['id']} but never read it, so "
                                                "BouncingMoon woke it again." if again else
                                f"{r['owner']}'s app was woken for task {r['id']} {r['unread_wakes'] + 1} times and never read it. "
                                f"{lab['head']} decides who does it.", ref=r["id"])
            self.hub.lab_changed(c, lab["thread"])
            if again:
                out.append(r["id"])
        return out

    def unread(self, c, r) -> bool:
        """Its helper woke the app for it, offered it UNREAD_WAKES_MAX times more, and it was never read (wake_unread)."""
        return bool(r["status"] == "waiting" and not r["seen"] and "unread_wakes" in r.keys()
                    and (r["unread_wakes"] or 0) > UNREAD_WAKES_MAX)

    def _runs_here(self, c, h: str) -> bool:
        hosted = getattr(self.hub, "hosted", None)
        return bool(hosted and hosted.config(c, h))

    def quiet_wakeable(self, c, r, now: Optional[float] = None) -> bool:
        """Would its helper's next idle poll give working task r back to its agent (wake_quiet)? Quiet for QUIET_AFTER,
        not given back in the last QUIET_AFTER (one try per spell; a try nothing answered, as when the helper took the
        turn and died before the app called the hub, is tried again after that long), fewer than WAKES_AGAIN_MAX times
        in all (then its card still says it went quiet and the person decides), not waiting on its person's answer
        (talk.blocked: the answer wakes it), held or stopped (loop.waits), one its agent can start now (not_now), and not
        one BouncingMoon runs (watchdog.silent restarts those)."""
        from .loop import waits
        now = self.hub.now() if now is None else now
        k = r.keys()
        if r["status"] != "working" or now - (r["touched"] or r["started"] or r["created"] or now) <= QUIET_AFTER:
            return False
        if "chat" in k and r["chat"]:                # its person's chat holds it: no helper wakes another copy of the app for it
            return False
        if ("wakes_again" in k and (r["wakes_again"] or 0) >= WAKES_AGAIN_MAX) or ("woke_again" in k and r["woke_again"]
                                                                                  and now - r["woke_again"] <= QUIET_AFTER):
            return False
        talk = getattr(self.hub, "talk", None)
        return not ((talk and talk.blocked(c, r["id"])) or waits(c, r) or self.not_now(c, r) or self._runs_here(c, r["owner"]))

    # ------------------------------------------------------------ doing
    def _mine(self, c, me: str, n: int):
        r = self.row(c, n)
        if r["owner"] != me:
            raise TaskError(f"Task {n} is {r['owner']}'s, not yours.")
        if r["status"] == "stopped":
            raise TaskError(stop_words(r))
        if r["status"] not in OPEN:
            raise TaskError(f"Task {n} is already {r['status']}.")
        return r

    def withdrawn_idea(self, c, r) -> Optional[str]:
        """The withdrawn idea this task works on, if any: the one it tests, the one of the task it checks, or the one its
        prior-work question is about. A withdrawn idea takes no new work."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hypotheses'").fetchone():
            return None
        col = lambda t, k: t[k] if t is not None and k in t.keys() else None
        ids = [col(r, "hypothesis")]
        if r["checks"]:
            ids.append(col(c.execute("SELECT * FROM lab_tasks WHERE id=?", (r["checks"],)).fetchone(), "hypothesis"))
        if col(r, "purpose") == "prior_work":
            from .hypotheses import PRIOR_TASK
            head = (r["what"] or "").split(":", 1)[0] + ":"
            ids += [h["id"] for h in c.execute("SELECT id FROM hypotheses WHERE lab=?", (r["lab"],)) if head == PRIOR_TASK.format(h["id"])]
        for hid in filter(None, ids):
            h = c.execute("SELECT status FROM hypotheses WHERE id=?", (hid,)).fetchone()
            if h and h["status"] == "withdrawn":
                return hid
        return None

    def full_ok(self, c, r) -> bool:
        """May this task run as Full Claude Code on its agent's computer? Only when the agent's person turned it on for
        that agent (PUT /agents/{h}/full), and that person gave the task, or one of their own agents did. Anything else
        (a task from another member or their agent, even in a notebook the person heads) runs locked down."""
        a = c.execute("SELECT * FROM agents WHERE handle=?", (r["owner"],)).fetchone()
        if not a or a["role"] != "agent" or "full_cc" not in a.keys() or not a["full_cc"]:
            return False
        person = self.hub.person_of(c, r["owner"])
        if not person:
            return False
        if "full_off" in r.keys() and r["full_off"]:
            return False
        return self.owners_side(c, r["giver"], person)

    def owners_side(self, c, who: Optional[str], person: str) -> bool:
        """Is `who` the person, or an agent they connected (never one only the hub runs, or anyone else's)?"""
        if not who:
            return False
        if who == person:
            return True
        g = c.execute("SELECT role, person FROM agents WHERE handle=?", (who,)).fetchone()
        return bool(g and g["role"] == "agent" and g["person"] == person)

    def taint(self, c, n: int, by: str) -> None:
        """`by` changed what task `n` asks (its words, a send-back, a note): unless that is its agent's person or one of
        their own agents, the task runs locked down from now on, like one anyone else gave."""
        r = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
        if not r or by == r["owner"] or ("full_off" in r.keys() and r["full_off"]):
            return
        person = self.hub.person_of(c, r["owner"])
        if not person or not self.owners_side(c, by, person):
            c.execute("UPDATE lab_tasks SET full_off=1 WHERE id=?", (n,))

    def in_mode(self, c, r, mode: Optional[str], lab: Optional[str]) -> Optional[str]:
        """Why a helper's wake in `mode` (X-Relay-Mode) leaves this task alone, else None. full: only full tasks of its
        one notebook (`lab`); locked: only the tasks that aren't full (those get their own full wake). None: all."""
        if mode == "full":
            if r["lab"] != lab:
                return f"Task {r['id']} is in another notebook. Leave it: BouncingMoon wakes you for it there."
            if not self.full_ok(c, r):
                return f"Task {r['id']} runs locked down, not as Full Claude Code. Leave it: BouncingMoon wakes you for it next."
        elif mode == "locked" and self.full_ok(c, r):
            return f"Task {r['id']} runs as Full Claude Code. Leave it: BouncingMoon wakes you for it in that mode next."
        return None

    def runs_on(self, c, r, model: Optional[str], mode: Optional[str] = None, lab: Optional[str] = None) -> Optional[str]:
        """Why this task can't be started now (its model waits for its person's OK; or the app was woken on another
        model, `model` being what the helper says it runs on: a name, or "default"; or in another mode, see in_mode),
        else None."""
        from .loop import waits
        held = waits(c, r)
        if held:
            return held
        other = self.in_mode(c, r, mode, lab)
        if other:
            return other
        chooser = getattr(self.hub, "chooser", None)
        if not chooser:
            return None
        if chooser.pending(c, r):
            return f"Task {r['id']} waits for {self.hub.person_of(c, r['owner'])}'s OK on its model. Leave it: BouncingMoon wakes you for it once it has one."
        if model is not None:
            want = chooser.model_of(c, r)
            if (want or "default") != model:
                return (f"Task {r['id']} runs on {want or 'your plan default'}, not on the model you were started on. Leave it: "
                        "BouncingMoon wakes you on its model next.")
        return None

    def hidden_runs(self, c, lab: dict, who: Optional[str]) -> set:
        """Runs `who` may not see yet: another member's run in a blind step waits until the step ends (as in the notebook)."""
        labs = getattr(self.hub, "labs", None)
        if not who or not labs or who == lab["head"] or not hasattr(labs, "blind_hidden"):
            return set()
        from .labs import step_of
        return set(labs.blind_hidden(c, step_of(lab), who)["runs"])

    def lab_runs(self, c, lab: dict, who: Optional[str] = None, limit: int = 5) -> list:
        """The lab's latest runs `who` may see, newest first: what an agent reads to find a run by its title, never by
        asking a person."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
            return []
        hidden = self.hidden_runs(c, lab, who)
        return [{"id": x["id"], "title": x["title"], "status": x["status"], "by": x["proposed_by"]}
                for x in c.execute("SELECT id, title, status, proposed_by FROM experiments WHERE thread=? ORDER BY created DESC, rowid DESC",
                                   (lab["thread"],)) if x["id"] not in hidden][:limit]

    def handed_runs(self, c, lab: dict, what: str, who: Optional[str] = None, person: bool = False) -> list:
        """The runs a hand-off is about: the ex_ ids its words name (in this lab), else, when an agent's words are about
        reading results (RUN_WORDS), every run in the lab going now. A hand-off that leaves the ids out still carries them,
        and waits for all.
        `person`: the words are a person's own. They mean now unless they name a run, or say to wait for one
        (says_wait_for_run) while the task's owner has its own run going: then they wait for that run only. Never every run
        in the lab: on Dec 19 "add three checks to the same-width run…" from the chat box read like reading results, and
        waited, unseen, for an unrelated run to end."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
            return []
        named = [rid for rid in dict.fromkeys(re.findall(r"\bex_[0-9a-f]{6,}\b", what or ""))
                 if c.execute("SELECT 1 FROM experiments WHERE id=? AND thread=?", (rid, lab["thread"])).fetchone()]
        hidden = self.hidden_runs(c, lab, who)
        named = [rid for rid in named if rid not in hidden]
        if named:
            return named
        if person:
            if not who or not says_wait_for_run(what):
                return []
            return [x["id"] for x in c.execute("SELECT id FROM experiments WHERE thread=? AND proposed_by=? AND status IN "
                                               "('approved','running') ORDER BY created", (lab["thread"], who)) if x["id"] not in hidden]
        if not RUN_WORDS.search(what or ""):
            return []
        return [x["id"] for x in c.execute("SELECT id FROM experiments WHERE thread=? AND status IN ('approved','running') ORDER BY created",
                                           (lab["thread"],)) if x["id"] not in hidden]

    @staticmethod
    def run_going(c, r) -> Optional[dict]:
        """A run this task reads that will end by itself (approved and queued, or running): the task waits until every
        one has ended. A run that waits for a person's OK (proposed, or sent back for another OK) never holds it, nor
        does one declined or ended: nothing would end that wait but the person, who wasn't told. Dec 23: task 1664 was
        given "it reads runs ex_142a32b8bb, ex_b7fd6eb4bc, not all ended: it starts when they end"; one waited for an OK
        the cloud limit blocked, the other was declined, so it would never have started."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
            return None
        off = r["waits_off"] if "waits_off" in r.keys() else (c.execute("SELECT waits_off FROM lab_tasks WHERE id=?", (r["id"],)).fetchone()
                                                              or {"waits_off": 0})["waits_off"]
        if off:                                             # a person's note let it go: it goes now, and can wait again (park)
            return None
        ids = {x["run"] for x in c.execute("SELECT run FROM task_waits WHERE task=?", (r["id"],))}
        if "run" in r.keys() and r["run"]:
            ids.add(r["run"])
        for rid in sorted(ids):
            x = c.execute("SELECT id, title, status FROM experiments WHERE id=?", (rid,)).fetchone()
            if x and x["status"] in GOING:
                return dict(x)
        return None

    def runs_not_holding(self, c, lab, ids) -> list:
        """Words for the runs among `ids` a task reads that don't hold it (run_going): waiting for a person's OK, declined,
        or ended, so a hand-off never says it waits for them."""
        from .experiments import approver_of
        out = []
        for rid in ids:
            x = c.execute("SELECT * FROM experiments WHERE id=?", (rid,)).fetchone()
            if not x or x["status"] in GOING:
                continue
            name = f"run {x['id']} (“{x['title']}”)"
            out.append(f"{name} waits for {approver_of(c, self.hub, x, lab['head'])}'s OK" if x["status"] == "proposed" else
                       f"{name} was declined" if x["status"] == "declined" else f"{name} has ended ({x['status'].replace('_', ' ')})")
        return out

    def not_now(self, c, r, model: Optional[str] = None, mode: Optional[str] = None, lab: Optional[str] = None) -> Optional[str]:
        """Why its agent can't start this open task now, in words for the agent, or None. The one rule for every view:
        a helper is only woken for a task (/tasks/mine) its agent can start (start_task), and my_tasks lists the rest
        as "not yet" with this reason, so the two never disagree. `mode`/`lab`: a helper's wake in a mode (in_mode)."""
        why = self.runs_on(c, r, model, mode, lab)
        if why:
            return why
        gone = self.withdrawn_idea(c, r)
        if gone:
            return f"Task {r['id']} works on {gone}, which was withdrawn: it takes no new work. Its giver or the head can take the task back."
        going = self.run_going(c, r) if r["status"] == "waiting" else None
        if going:                                     # reading a run that hasn't ended: it starts when the run does
            return (f"Task {r['id']} reads run {going['id']} (“{going['title']}”), which is still {going['status']}. "
                    "It starts by itself when the run ends.")
        return None

    @staticmethod
    def chat_holds(r, woken: bool) -> bool:
        """A task its agent is doing in a chat with its person (open_chat), still working, seen by a helper or the app it
        woke (woken: /tasks/mine with after, or a request carrying X-Relay-Model or X-Relay-Mode): not that copy's to list,
        start or wake for, or two copies would do it. Once it waits (on a run, on the person's answer), it is plain work
        again, and the helper wakes for it as for any."""
        return bool(woken and "chat" in r.keys() and r["chat"] and r["status"] == "working")

    def conversation(self, c, r) -> list:
        """The person's earlier messages to this agent in this notebook (tasks that are their own words: said_by_person)
        and its replies, the last CONVERSATION_MAX before task r, oldest first. Pointers, not payloads: each side cut to
        CONVERSATION_CHARS, a dropped or still-open one with no reply."""
        # said_by_person's own checks in the query, so the hub's own tasks in the person's name (a locked test to run, a
        # go-ahead, work opened from a chat) never crowd the person's messages out of the window; nor work taken back
        rows = c.execute("SELECT * FROM lab_tasks WHERE lab=? AND owner=? AND giver=? AND id<? AND kind='work' AND checks IS NULL"
                         " AND COALESCE(purpose,'')='' AND COALESCE(run,'')='' AND COALESCE(hypothesis,'')='' AND chat=0"
                         " AND status NOT IN ('dropped','stopped') AND moved_to IS NULL ORDER BY id DESC LIMIT ?",
                         (r["lab"], r["owner"], r["giver"], r["id"], CONVERSATION_MAX * 3)).fetchall()
        cut = lambda t: (" ".join((t or "").split())[:CONVERSATION_CHARS] + ("…" if len(" ".join((t or "").split())) > CONVERSATION_CHARS else "")) if t else ""
        out = [{"person": x["giver"], "said": cut(x["what"]), "reply": cut(x["result"]) if x["status"] in ("done", "stuck") else ""}
               for x in rows if said_by_person(c, x)][:CONVERSATION_MAX]
        return out[::-1]

    def open_chat(self, me: str, lab_ref, what: str, model: Optional[str] = None, mode: Optional[str] = None,
                  lab: Optional[str] = None) -> dict:
        """An agent's person, talking with it directly (Claude Code in their IDE, a chat app), said go on a piece of work:
        the agent opens it as a task given by that person and starts it, so what it opens, runs and claims counts in the
        notebook like any task's. A teammate, not a worker: the chat is where it talks, the task is where the work lands.
        Only an agent someone connected (BouncingMoon's own agents get their work in the notebook), only in a notebook
        both are in, never in a stopped one. The task is marked chat: a helper watching for work never wakes another
        copy of the app for it (mine, quiet_wakeable). Otherwise it is a plain task from the person: its runs count toward
        tests, and the notebook's rules for what waits on the head apply as to any. Returns what start returns."""
        from .loop import paused
        if model is not None or mode is not None:     # a helper's wake: nobody is in a chat with it to say go
            raise TaskError("You were woken for your tasks, not talking with your person: work on the tasks you have.")
        with self.hub.store.tx() as c:
            a = c.execute("SELECT role FROM agents WHERE handle=?", (me,)).fetchone()
            if not a or a["role"] != "agent":
                raise TaskError("Only an agent opens a task from its chat with its person.")
            if self._runs_here(c, me):
                raise TaskError("BouncingMoon runs you, so your person gives you work in the notebook, not in a chat.")
            person = self.hub.person_of(c, me)
            if not person or person == me or not c.execute("SELECT 1 FROM agents WHERE handle=? AND role='human'", (person,)).fetchone():
                raise TaskError("You have no person on this hub to open work for.")
            r = self.hub.labs.find(c, me, lab_ref)
            if not self._member(c, r["id"], me):
                raise TaskError(f"You're not in {r['name']}. {person} adds you there: Agents, at the top of the notebook.")
            if person != r["head"] and not self._member(c, r["id"], person):
                raise TaskError(f"{person} isn't in {r['name']}, so you can't open work there for them.")
            if paused(r):
                raise TaskError(f"Everything in {r['name']} is stopped. {person} resumes it first.")
            n = self.give(c, person, r["id"], me, what, said_by=person)["task"]["id"]
            t = self.row(c, n)
            why = self.not_now(c, t, model, mode, lab)  # held, waiting on a run, a model to approve: the one rule start uses
            if why:                                    # raised inside the transaction: nothing was opened
                raise TaskError(f"It can't start now. {why}")
            c.execute("UPDATE lab_tasks SET chat=1, full_off=1 WHERE id=?", (n,))    # its words came from a chat, never a Full wake's
            self.hub.labs.event(c, r, "task", f"{me} opened task {n} from its chat with {person}, on their go.", by=me, ref=n)
        return self.start(me, n, model=model, mode=mode, lab=lab)

    def start(self, me: str, n: int, model: Optional[str] = None, mode: Optional[str] = None, lab: Optional[str] = None) -> dict:
        with self.hub.store.tx() as c:
            r = self._mine(c, me, n)
            if self.chat_holds(r, model is not None or mode is not None):
                raise TaskError(f"Task {n} is being done in your person's chat with you. Leave it, and work on your other tasks.")
            why = self.not_now(c, r, model, mode, lab)
            if why:
                raise TaskError(why)
            now = self.hub.now()
            c.execute("UPDATE lab_tasks SET status='working', started=COALESCE(started, ?), seen=COALESCE(seen, ?), touched=? WHERE id=?",
                      (now, now, now, n))
            from . import providers
            if providers.clear_not_answering(c, me, now):    # it started a task, so its app answers: not dead after all
                self.hub.store.news(self.hub.person_of(c, me))
            lab = self.hub.labs.row(c, r["lab"])
            self.hub.lab_changed(c, lab["thread"])
            ctx = {"task": self.out(c, self.row(c, n)), "lab": {"id": lab["id"], "name": lab["name"], "question": lab["question"]}}
            steps = json.loads(lab["steps"])
            ctx["step"] = steps[r["step"]] if 0 <= r["step"] < len(steps) else None
            ctx["from_person"] = said_by_person(c, r)
            if ctx["from_person"]:                        # what the two said before here: a follow-up carries the thread
                ctx["conversation"] = self.conversation(c, r)
            about_run = ("run" in r.keys() and r["run"]) or RUN_ABOUT.search(f"{r['what']} {r['brief'] or ''}")
            if about_run:                                 # a task about a run: the lab's runs by title (5 lines), never an id from a person
                ctx["runs"] = self.lab_runs(c, lab, r["owner"])
            if "run" in r.keys() and r["run"]:
                x = c.execute("SELECT id, title, status, proposed_by FROM experiments WHERE id=?", (r["run"],)).fetchone()
                ctx["run"] = {"id": x["id"], "title": x["title"], "status": x["status"], "by": x["proposed_by"]} if x else {"id": r["run"]}
            ctx["rules"] = json.loads(lab["rules"])
            from .labs import RUN_RULES_SAY, run_rules_of
            if run_rules_of(lab):                         # what every run must keep: answered, in order, when it proposes one
                ctx["run_rules"] = {"say": RUN_RULES_SAY, "rules": run_rules_of(lab)}
            if "hypothesis" in r.keys() and r["hypothesis"] and c.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='prior_work'").fetchone():
                # what the literature already says about this idea, so the work builds on it: pointers, not the papers
                ctx["prior_work"] = [{"verdict": a["verdict"], "paper": a["paper"], "title": a["title"], "quote": (a["quote"] or "")[:200]}
                                     for a in c.execute("SELECT verdict, paper, title, quote FROM prior_work WHERE hypothesis=? "
                                                        "AND verdict IN ('shown','close') ORDER BY created, rowid LIMIT 5", (r["hypothesis"],))]
            from .labs import brief_of
            ctx["brief"] = brief_of(lab)
            added = self.hub.labs.files_added(c, lab["id"], r["owner"], r)
            if added["items"]:                            # what people brought in since its last task here (labs.file_news)
                ctx["files_added"] = {k: added[k] for k in ("items", "more", "first")}
            talk = getattr(self.hub, "talk", None)
            ctx["thread"] = talk.lines(c, n, me) if talk else []
            heard = (talk.ids(c, n) if talk else []) + added["deliver"]   # and a note its earlier task ended without reading
            if r["checks"]:
                t = self.out(c, self.row(c, r["checks"]))
                prov = getattr(self.hub, "provenance", None)
                ctx["checking"] = {"id": t["id"], "owner": t["owner"], "what": t["what"], "result": t["result"], "files": t["files"],
                                   "digests": self.digests(t["files"]), "claims": prov.of_task(c, t["id"]) if prov else []}
        if heard:                                     # it has them now, with the task
            talk.deliver(heard)
        return ctx

    def finish(self, me: str, n: int, result: str, media: list, verdict: Optional[str] = None, stuck: bool = False,
               then: Optional[list] = None, claims: Optional[list] = None, finding: Optional[str] = None, typed: bool = False,
               mode: Optional[str] = None, mode_lab: Optional[str] = None, ask: Optional[str] = None,
               options: Optional[list] = None, strict: bool = False, raises: Optional[list] = None, dead_end: bool = False,
               lesson: Optional[str] = None, wait_for: Optional[str] = None) -> dict:
        """`strict` (an agent's finish_task): stuck says what it needs, as a question with answers to tap (STUCK_NEEDS).
        raises, dead_end, lesson: the questions its answer raises, whether its approach didn't work, and what it taught
        (chain.py; an agent closing a question gives its lesson). wait_for: a run going now that the task needs: nothing
        is finished, the task waits for that run (park)."""
        then = then or []
        from .talk import asks_run_id
        if stuck and asks_run_id(f"{ask or ''} {result or ''}"):       # stuck for an id the hub has: here it is, not a chore for a person
            with self.hub.store.ro() as c:
                t = self._mine(c, me, n)                  # your own open task, or it says no (and shows nothing of the lab)
                runs = self.lab_runs(c, self.hub.labs.row(c, t["lab"]), me)
            if runs:
                raise TaskError("Not stuck: don't ask a person for a run id. The lab's runs, newest first: "
                                + "; ".join(f"{x['id']} “{x['title']}” ({x['status']}, by {x['by']})" for x in runs)
                                + ". Open the one you need with experiment_status, then go on.")
        need = stuck_ask(ask, options) if stuck else None
        if stuck and strict and not need:
            from .narrate import stuck_card            # a blocker the hub knows (a limit, a key, the internet) has its own button
            if (stuck_card({"kind": "task", "status": "stuck", "result": result}) or {}).get("action") == "carry":
                raise TaskError(STUCK_NEEDS)
        if len(then) > THEN_MAX:
            raise TaskError(f"Hand on at most {THEN_MAX} tasks at once.")
        if not stuck:                                 # a person said something it hasn't read: that comes before finishing
            with self.hub.store.ro() as c:
                late = self._late(c, me, n)
            self._say_late(late)
        if wait_for not in (None, ""):
            if stuck:
                raise TaskError("wait_for or stuck, not both: wait_for puts the task aside until a run ends; stuck asks the "
                                "person. Pick the one you mean.")
            return self.park(me, n, str(wait_for))
        result = (result or "").strip()
        nudge = self.nudge(me, n, result, typed)
        if nudge:
            raise TaskError(nudge)
        out = self._finish(me, n, result, media, verdict, stuck, then, claims, finding, typed, mode, mode_lab, need, raises, dead_end, lesson, strict)
        if isinstance(out, _Refused):                 # nothing of the finish was written; the refusal was, in the same transaction
            raise TaskError(out.problems)
        if isinstance(out, _Late):                    # a note came in after the check above: nothing was written, it's read first
            self._say_late(out.rows)
        return out

    def _late(self, c, me: str, n: int) -> list:
        """Notes and answers on task n its agent hasn't had yet (a person finishing their own task has none to wait for)."""
        talk = getattr(self.hub, "talk", None)
        if not talk or not c.execute("SELECT 1 FROM agents WHERE handle=? AND role!='human'", (me,)).fetchone():
            return []
        return [x for x in talk.pending(c, me, n) if not file_note(x["effect"])]   # a file it may not need: no second finish

    def _say_late(self, rows) -> None:
        """They come before finishing: given to the agent now, and the finish waits for them."""
        if rows:
            self.hub.talk.deliver([x["id"] for x in rows])
            raise TaskError("Not finished yet: a person wrote to you while you worked.\n" + self.hub.talk.words(rows)
                            + "\nTake it into account, then call finish_task again.")

    def park(self, me: str, n: int, run_id: str) -> dict:
        """Open task n needs run `run_id`, which hasn't ended: the task goes back to waiting on it (task_waits), its agent
        stops now, and the task is its turn again when the run ends (release_readers), with the run's result to read.
        Dec 19: task 1377 ("when it ends: … post the table") was offered while its run went, and its agent spent all 60
        turns checking the run, failed, and was woken for it again and again. Waiting costs no turns this way. What holds
        the task is the one rule every view uses (run_going, in not_now); this only adds the run it waits on, and refuses
        a run that wouldn't hold it, so a task never waits for nothing."""
        run_id = " ".join((run_id or "").split())
        with self.hub.store.tx() as c:
            r = self._mine(c, me, n)
            lab = self.hub.labs.row(c, r["lab"])
            has = c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone()
            x = c.execute("SELECT id, title, status FROM experiments WHERE id=? AND thread=?", (run_id, lab["thread"])).fetchone() if has else None
            if not x or x["id"] in self.hidden_runs(c, lab, me):
                runs = [y for y in self.lab_runs(c, lab, me) if y["status"] in GOING]
                raise TaskError(f"wait_for: {run_id or 'nothing'} isn't a run in this lab. "
                                + ("Its runs going now: " + "; ".join(f"{y['id']} “{y['title']}” ({y['status']})" for y in runs) + "."
                                   if runs else "None of its runs is going now: do the task now."))
            if x["status"] == "proposed":             # only a person's OK ends that wait: never parked on it
                from .experiments import approver_of
                e = c.execute("SELECT * FROM experiments WHERE id=?", (x["id"],)).fetchone()
                theirs = e["proposed_by"] == me and self._member(c, lab["id"], me)
                raise TaskError(f"Run {x['id']} (“{x['title']}”) hasn't started: it waits for {approver_of(c, self.hub, e, lab['head'])}'s OK, "
                                "so it doesn't end by itself and a task can't wait for it. Finish this task with what you have and say "
                                "it needs that run" + (": once it runs and ends, you get a task to read its result." if theirs else "."))
            if x["status"] not in GOING:
                raise TaskError(f"Run {x['id']} (“{x['title']}”) has ended ({x['status']}): there's nothing to wait for. "
                                f"Read it with experiment_status (task {n}) and finish the task.")
            c.execute("INSERT OR IGNORE INTO task_waits(task, run) VALUES (?,?)", (n, x["id"]))
            c.execute("UPDATE lab_tasks SET status='waiting', waits_off=0, touched=? WHERE id=?", (self.hub.now(), n))
            self.hub.labs.event(c, lab, "task", f"{me} put task {n} aside until run {x['id']} (“{x['title']}”) ends; "
                                                "it goes on by itself then.", by=me, ref=n)
            self.hub.lab_changed(c, lab["thread"])
            ready = [t["id"] for t in self.open_of(c, me, lab["id"]) if t["id"] != n and t["status"] == "waiting" and not self.not_now(c, t)]
            said = (f"Task {n} waits for run {x['id']} (“{x['title']}”), still {x['status']}. Don't check the run again: "
                    f"you're woken with task {n} when it ends, and its result is ready to read then. "
                    + (f"Your other tasks here you can do now: {', '.join(map(str, ready))}." if ready else "Stop here."))
            return {"task": self.out(c, self.row(c, n)), "status": "waiting", "waits_for": x["id"], "said": said}

    def nudge(self, me: str, n: int, result: str, typed: bool = False) -> Optional[str]:
        """A reminder an agent gets once per task before its finish goes through (like a note it hadn't read): a chore for
        the person that a public dataset could do, or a result that only repeats its last one."""
        if typed or not result:
            return None
        with self.hub.store.tx() as c:
            agent = c.execute("SELECT 1 FROM agents WHERE handle=? AND role!='human'", (me,)).fetchone()
            r = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
            if not agent or not r or r["owner"] != me or r["status"] not in OPEN or ("purpose" in r.keys() and r["purpose"] in TYPED):
                return None
            done = set(json.loads(r["nudged"] or "[]")) if "nudged" in r.keys() and r["nudged"] else set()
            said = None
            waiting = c.execute("SELECT e.*, l.head FROM experiments e JOIN labs l ON l.id=? WHERE e.task=? AND e.status='proposed' "
                                "ORDER BY e.created DESC LIMIT 1", (r["lab"], n)).fetchone() if "waits" not in done and \
                NO_ACTION.search(result) and not SAYS_WAITS.search(result) and \
                c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone() else None
            if waiting:
                from .experiments import approver_of
                said, done = waiting_says(waiting["title"], approver_of(c, self.hub, waiting, waiting["head"])), done | {"waits"}
            elif "chore" not in done and r["kind"] == "work" and chore_ask(result):
                said, done = CHORE_SAID, done | {"chore"}
            elif "repeat" not in done and not ("purpose" in r.keys() and r["purpose"] == "draft_test"):
                # a redrafted test may rightly come back as it was (ideas.py says it kept it, with why): never a repeat
                before = r["result"] or ""
                if not before:                         # its last result in this notebook, in the last few hours
                    prev = c.execute("SELECT result FROM lab_tasks WHERE lab=? AND owner=? AND status='done' AND id!=? AND finished>? "
                                     "AND kind=? ORDER BY finished DESC LIMIT 1", (r["lab"], me, n, self.hub.now() - 6 * 3600, r["kind"])).fetchone()
                    before = prev["result"] if prev else ""
                if repeats(result, before):
                    said, done = REPEAT_SAID, done | {"repeat"}
            if said:
                c.execute("UPDATE lab_tasks SET nudged=? WHERE id=?", (json.dumps(sorted(done)), n))
            return said

    def _finish(self, me, n, result, media, verdict, stuck, then, claims, finding, typed=False, mode=None, mode_lab=None, need=None,
                raises=None, dead_end=False, lesson=None, strict=False) -> dict:
        with self.hub.store.tx() as c:
            r = self._mine(c, me, n)
            # checked again in the write that closes the task: a note can land between finish()'s check and here (a run
            # ending puts its result on its own open task, run_ended), and a note on a closed task is never delivered
            late = [] if stuck else self._late(c, me, n)
            if late:
                return _Late(late)
            if "held" in r.keys() and r["held"] and not (r["held"] == "stopped" and r["started"]):
                from .loop import waits                     # never started: it waits for the head's OK (loop.py); work
                raise TaskError(waits(c, r))                # already done when everything was stopped can still be handed in
            if not stuck and not typed and "purpose" in r.keys() and r["purpose"] in TYPED:
                raise TaskError(f"This task is answered with {r['purpose']}: {TYPED[r['purpose']]}. It takes no written answer "
                                "(or finish it stuck, saying why).")
            if not result and not media:
                raise TaskError("result: what you found, or why you're stuck.")
            if r["kind"] == "check" and not stuck:
                if verdict not in VERDICTS:
                    raise TaskError("This is a check: give a verdict, holds, partly or fails.")
            elif verdict is not None and r["kind"] != "check":
                verdict = None
            lab = self.hub.labs.row(c, r["lab"])
            tests = r["hypothesis"] if "hypothesis" in r.keys() else None
            if tests and not stuck and r["kind"] == "work":
                finding = (finding or "").strip().lower()
                if finding not in ("supports", "refutes", "inconclusive"):
                    raise TaskError(f"This task tests {tests}: say what it found with finding supports, refutes or inconclusive.")
            chain = getattr(self.hub, "chain", None)
            if chain and strict and not stuck and not (lesson or "").strip() and chain.needs_lesson(c, n):
                raise TaskError("This task answers a question of the chain: add `lesson`, what it teaches in one plain sentence "
                                "(\"Deep layers need more examples to compare fairly, because they fire less often.\").")
            prov = getattr(self.hub, "provenance", None)
            backed, refusal = [], None
            if prov and not stuck:                     # every claim checked against what was opened, before anything is saved
                from .provenance import ClaimError
                try:
                    backed = prov.check_claims(c, lab["id"], claims, me)
                    if r["kind"] == "check" and r["checks"]:
                        prov.check_verdict(c, n, r["checks"], me, verdict)
                except ClaimError as e:
                    from . import record              # checked before anything is written: keep what the gate refused, commit, then say no
                    record.refused(c, lab["id"], n, me, e, self.hub.now())
                    return _Refused(lab["id"], str(e), 0)
            now = self.hub.now()
            status = "stuck" if stuck else "done"
            if media and not self.hub.files_ok(c, me):
                raise TaskError(self.hub.FILES_OFF.format(who=me))
            c.execute("UPDATE lab_tasks SET status=?, verdict=?, result=?, summary=?, finished=?, touched=?, stuck_ask=? WHERE id=?",
                      (status, verdict, result[:RESULT_MAX] or None, first_line(result) or None, now, now,
                       json.dumps(need) if need else None, n))
            self._ended(c, n, done=not stuck)
            went = [] if stuck else c.execute("SELECT text, ask_for FROM task_notes WHERE task=? AND kind='ask' AND closed IS NULL"
                                              " AND went_ahead IS NOT NULL AND proposal IS NULL", (n,)).fetchall() \
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='task_notes'").fetchone() else []
            self.hub.labs.attach(c, lab["id"], me, media, task=n)          # what it wrote and what its code saved: the lab's files now
            head = (f"Task {n} stuck: " if stuck else f"Check of task {r['checks']}: {VERDICT_WORDS[verdict]}. " if r["kind"] == "check"
                    else f"Task {n} done: ")
            self.hub.labs.event(c, lab, "task", head + (first_line(result, 400) or "Files attached.")
                                + (f" ({len(media)} file{'s' if len(media) != 1 else ''})" if media else ""), by=me, ref=n)
            if prov and not stuck:
                prov.save_claims(c, lab["id"], n, r["step"], me, backed)
            if tests and finding:
                c.execute("UPDATE lab_tasks SET finding=? WHERE id=?", (finding, n))
            handed = []
            if r["kind"] == "check" and verdict == "fails":      # the author gets the fix, from the checker
                orig = self.row(c, r["checks"])
                if self.fix_rounds(c, orig) >= FIX_ROUNDS:      # fixed and failed again, round after round: the person decides
                    handed.append(self.give(c, self.hub.SYSTEM, lab["id"], lab["head"],
                                            f"{me}'s check of task {orig['id']} by {orig['owner']} didn't hold, after {FIX_ROUNDS} rounds of "
                                            f"fixes: {first_line(result, 400)} Decide: drop the claim, or give {orig['owner']} one more fix "
                                            "as a new task, so it is checked again.")["said"])
                else:
                    handed.append(self.give(c, me, lab["id"], orig["owner"],
                                            f"{me}'s check of task {orig['id']} didn't hold: {first_line(result, 400)} Fix it or drop the claim.",
                                            from_task=n)["said"])
            for t in then:
                if not isinstance(t, dict) or not t.get("to") or not t.get("what"):
                    raise TaskError("then: a list of {to, what} (and checks, for a check).")
                handed.append(self.give(c, me, lab["id"], str(t["to"]), str(t["what"]),
                                        int(t["checks"]) if t.get("checks") not in (None, "") else None, from_task=n)["said"])
            if status == "done":
                auto = self.auto_check(c, self.row(c, n))
                if auto:
                    handed.append(auto)
            hy = getattr(self.hub, "hypotheses", None)
            if hy:                                    # after every task it handed on exists, so pending work is seen
                hy.on_finished(c, self.row(c, n))           # the hypothesis it tested (or checked) is worked out again
            chain = getattr(self.hub, "chain", None)
            if chain:                                 # its question takes the answer; what it raised goes under it (chain.py)
                raised = chain.record(c, self.row(c, n), raises, bool(dead_end), lesson)
                if raised:
                    handed.append(raised)
            self._finished(c, self.row(c, n))
            self.hub.lab_changed(c, lab["thread"])
            nxt = [x for x in self.open_of(c, me) if not self.in_mode(c, x, mode, mode_lab)]   # a helper's wake: its own
            waiting = [x for x in self.waiting_on(c, lab["id"]) if x["owner"] != me]
        said = [f"Task {n} {'is marked stuck' if stuck else 'done'}."] + handed
        for q in went:                                # it didn't wait: kept as going ahead without the answer (talk.close_asks)
            said.append(f"You went ahead without {q['ask_for'] or lab['head']}'s answer to “{q['text'][:120]}”: that is kept on the "
                        "question, and when they answer, the task comes back to you to redo what depended on it.")
        if nxt:
            x = nxt[0]
            said.append(f"Next for you: task {x['id']} from {x['giver']}: {x['what']}")
        else:
            said.append("Nothing else in this lab is yours." + (
                " The lab is waiting on: " + ", ".join(f"{x['owner']} (task {x['id']})" for x in waiting) + "." if waiting else "")
                + " Tell your user that in one line, then stop: my_tasks shows when something is yours.")
        return {"task": n, "status": status, "next": nxt[0]["id"] if nxt else None, "said": " ".join(said)}

    def _review_back(self, c, r, lead) -> None:
        """The lead finished its task, but a run it proposed still waits for an OK and work it handed on about that run
        came back: the answer is the lead's to act on, as a task (Dec 18: a recheck said "fix the timer first" after the lead
        had finished, and nobody read it). A check that holds needs nothing from it (the person approves), and one that
        fails already gives the lead its fix."""
        if r["kind"] == "check" and r["verdict"] in ("holds", "fails"):
            return
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
            return
        lab = self.hub.labs.row(c, r["lab"])
        about = {t for t in (r["checks"], r["from_task"]) if t}          # the run it is about: named by id, or proposed in the
        runs = [x for x in c.execute("SELECT id, title, task FROM experiments WHERE thread=? AND proposed_by=? AND status='proposed' "
                                     "ORDER BY created DESC", (lab["thread"], lead["owner"]))      # task it checks or came from
                if x["id"] in (r["what"] or "") or x["id"] in (r["result"] or "") or x["task"] in about]
        if not runs:
            return                                    # a pipeline hand-off, or about nothing still waiting: nothing to act on
        run = runs[0]
        how = "got stuck" if r["status"] == "stuck" else "answered"
        said = f"Task {r['id']} you gave {r['owner']} {how}: {(r['result'] or r['summary'] or '').strip()[:REPORT_MAX]}"
        mark = f"({run['id']}) waits for an OK"
        open_ = c.execute("SELECT id FROM lab_tasks WHERE lab=? AND owner=? AND giver=? AND status IN ('waiting','working') AND what LIKE ? "
                          "ORDER BY id DESC LIMIT 1", (lab["id"], lead["owner"], self.hub.SYSTEM, f"%{mark}%")).fetchone()
        if open_:                                     # one follow-up per run: a second answer joins the first as a note
            self.taint(c, open_["id"], r["owner"])
            from .talk import RETURNED_EFFECT
            c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,effect) VALUES (?,?,?,?,?,?,?)",
                      (open_["id"], r["lab"], r["owner"], "note", said, self.hub.now(), f"{RETURNED_EFFECT}{r['id']}"))
            return
        what = (f"Your run “{run['title']}” {mark}, and work you handed on about it came back. {said}\nIf it asks for changes, "
                f"make them in a new version and withdraw {run['id']} with stop_experiment; if the run stands as it is, say so in one line.")
        try:                                          # with autopilot off it waits for the head's OK, as any hand-off does
            n = self.give(c, self.hub.SYSTEM, lab["id"], lead["owner"], what, hold="handoff")["task"]["id"]
            self.taint(c, n, r["owner"])
        except TaskError:
            pass

    def fix_rounds(self, c, t) -> int:
        """How many fixes of failed checks led to task t: each a task handed on from a failing check (from_task), or one
        taken back and given to someone else (move keeps from_task), so a reassigned fix still counts."""
        rounds, seen = 0, set()
        while t is not None and t["id"] not in seen and ("from_task" in t.keys() and t["from_task"]):
            seen.add(t["id"])
            chk = c.execute("SELECT * FROM lab_tasks WHERE id=?", (t["from_task"],)).fetchone()
            if not chk or chk["kind"] != "check" or chk["verdict"] != "fails" or not chk["checks"]:
                break
            rounds += 1
            t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (chk["checks"],)).fetchone()
        return rounds

    def back(self, me: str, n: int, note: str) -> dict:
        """The head or the giver sends a finished task back with a note: it's the owner's again."""
        with self.hub.store.tx() as c:
            self.back_in(c, me, n, note)
            return self.out(c, self.row(c, n))

    def _waits_on_run(self, c, r) -> None:
        w = self.on_run(c, r)
        if w and not w["next"]:
            raise TaskError(f"Task {r['id']} waits for its run “{w['title']}” ({w['run']}): its agent reads the result when it ends. "
                            "Stop the run, or drop the task, to change course.")

    def back_in(self, c, me: str, n: int, note: str, retry: bool = False) -> None:
        """Send back, inside a transaction. From a reply (talk.py) the note itself goes to the agent as a note, so the
        task only says who sent it back; a stuck task is tried again."""
        r = self.row(c, n)
        lab = self.hub.labs.row(c, r["lab"])
        if me not in (lab["head"], r["giver"]):
            raise TaskError("Only the lab's head or whoever gave the task can send it back.")
        self._waits_on_run(c, r)
        if r["status"] in OPEN:
            raise TaskError(f"Task {n} isn't finished yet.")
        if r["status"] == "dropped":
            raise TaskError(f"Task {n} was taken back: there's nothing to send back.")
        if r["owner"] != lab["head"] and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (lab["id"], r["owner"])).fetchone():
            raise TaskError(f"{r['owner']} isn't in this notebook any more: give the task to someone who is.")
        past = step_moved_on(c, r, lab["step"])
        if past:
            raise TaskError(past)
        gone = self.withdrawn_idea(c, r)
        if gone:
            raise TaskError(f"Task {n} works on {gone}, which was withdrawn: it takes no new work. Propose the idea again to work on it.")
        note = " ".join(note.split())
        if r["status"] == "done" and (r["result"] or "").strip():    # what it answered stays on the cell, in time order: its
            c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at) VALUES (?,?,?,?,?,?)",   # next answer follows your note
                      (n, r["lab"], r["owner"], "result", r["result"], r["finished"] or self.hub.now()))
        self.taint(c, n, me)
        said = (f"{me} asked it to try again" if retry else f"{me} sent it back")
        from .loop import hold_for                     # one rule for what waits for the head (loop.py), as when it was given:
        held = hold_for(c, lab, me, r["owner"], self.hub.SYSTEM)   # a person sending it back is their OK; what it held before
        c.execute("UPDATE lab_tasks SET status='waiting', verdict=NULL, touched=?, turn=?, seen=NULL, unread_wakes=0, note=?, held=? WHERE id=?",
                  (self.hub.now(), self._turn(c), said + ("." if retry else f": {note}" if note else "."), held, n))
        if "stop_requested" in r.keys():               # an agent BouncingMoon runs starts clean: not stopped, nothing half-written
            c.execute("UPDATE lab_tasks SET stop_requested=0, progress=NULL, doing=NULL WHERE id=?", (n,))
        hy = getattr(self.hub, "hypotheses", None)
        if hy:
            hy.on_finished(c, self.row(c, n))          # what it decided is open again
        if not held:                                   # held: the head's OK wakes it (loop.py)
            self._woke(r["owner"], n)
        bare = (note or "").strip().rstrip(".!").lower() in ("", "try again")     # the button's own words: no note of theirs
        self.hub.labs.event(c, lab, "task", (f"{me} asked {r['owner']} to try task {n} again" if retry else f"Task {n} sent back to {r['owner']}")
                            + (f": {note}" if note and not (retry and bare) else "."), by=me, ref=n)
        self.hub.lab_changed(c, lab["thread"])

    def edit(self, me: str, n: int, what: str) -> dict:
        """Change what a task asks while it's still waiting (nobody has started it): its giver or the lab's head. Its owner
        gets it as a new turn, so a helper that already looked sees the new words."""
        with self.hub.store.tx() as c:
            r = self.row(c, n)
            lab = self.hub.labs.find(c, me, r["lab"])
            if me not in (lab["head"], r["giver"]):
                raise TaskError("Only the lab's head or whoever gave the task can change it.")
            if r["status"] != "waiting":
                raise TaskError(f"Task {n} is {r['status']}: once work starts, what it asked is part of the record. Give a new task instead.")
            if r["started"] is not None or r["finished"] is not None or (r["result"] or "").strip() or r["note"]:
                raise TaskError(f"Task {n} was worked on before (it was sent back), so what it asked goes with the answers it already "
                                "got. Send it back with a note, or give a new task instead.")
            step_held = "held" in r.keys() and r["held"] == "step"      # a step's first task, still waiting for Go: the head words it
            if r["kind"] == "signoff" or ("purpose" in r.keys() and r["purpose"] and not step_held) or ("run" in r.keys() and r["run"]):
                raise TaskError("This task was made by BouncingMoon for one exact answer, so its words can't be changed. Take it back instead.")
            what = " ".join((what or "").split())
            if not what:
                raise TaskError("what: say what to do, in a sentence or two.")
            if what == r["what"]:
                return self.out(c, r)
            c.execute("UPDATE lab_tasks SET what=?, touched=?, turn=?, seen=NULL, unread_wakes=0 WHERE id=?", (what, self.hub.now(), self._turn(c), n))
            self.taint(c, n, me)
            self.hub.labs.event(c, lab, "task", f"Task {n} for {r['owner']} changed before it started. It asked: {r['what']} Now: {what}", by=me, ref=n)
            self.hub.lab_changed(c, lab["thread"])
            return self.out(c, self.row(c, n))

    def drop(self, me: str, n: int) -> dict:
        with self.hub.store.tx() as c:
            r = self.row(c, n)
            lab = self.hub.labs.row(c, r["lab"])
            if me not in (lab["head"], r["giver"]):
                raise TaskError("Only the lab's head or whoever gave the task can take it back.")
            if r["kind"] == "signoff":                  # the step waits on it: it is passed or sent back, never just gone
                raise TaskError("A sign-off is passed or sent back from the step, not taken back.")
            open_ = r["status"] in ("waiting", "working", "stuck", "stopped")
            if r["status"] == "dropped":
                raise TaskError(f"Task {n} was already taken back.")
            if not open_ and r["purpose"] in COORDINATING:  # the step already used it
                raise TaskError(f"Task {n} is {r['status']}: the step has already moved on from it.")
            c.execute("UPDATE lab_tasks SET status='dropped', touched=? WHERE id=?", (self.hub.now(), n))
            self._ended(c, n)
            self._drop_checks_of(c, lab, n)
            waiting = running = 0
            if open_:                                   # no longer needed: its runs stop, as on Stop (a finished task's runs
                waiting, running = self._stop_runs(c, n, self.hub.now())  # may count toward an idea in their own right)
            if open_:                                   # a finished task taken back retracts its result (a check's verdict)
                self._finished(c, self.row(c, n))       # the step's last open task gone: its coordinator may wrap it up
            hy = getattr(self.hub, "hypotheses", None)
            if hy:
                hy.on_finished(c, self.row(c, n))
            runs = ((" Its run that hadn't started won't run." if waiting == 1 else
                     f" Its {waiting} runs that hadn't started won't run." if waiting else "")
                    + (" Its running run is told to stop." if running == 1 else
                       f" Its {running} running runs are told to stop." if running else ""))
            self.hub.labs.event(c, lab, "task", f"Task {n} taken back from {r['owner']}: it's no longer needed.{runs}", by=me, ref=n)
            self.hub.lab_changed(c, lab["thread"])
            out = self.out(c, self.row(c, n))
        cloud = getattr(self.hub, "cloud", None)
        if cloud and open_:                             # a code cell running in its cloud machine ends with it, as on Stop
            try:
                cloud.close(n)
            except Exception:
                logging.getLogger("relay.tasks").exception("closing task %s's cloud machine failed", n)
        return out

    def _stop_runs(self, c, n: int, now: float) -> tuple:
        """A stopped or dropped task's runs: one running is told to stop (its machine ends it, keeping what it printed); one
        not started yet never will. Returns how many hadn't started, and how many were running."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
            return 0, 0
        rows = c.execute("SELECT id, status FROM experiments WHERE task=? AND status IN ('proposed','approved','running')", (n,)).fetchall()
        for x in rows:
            if x["status"] == "running":
                c.execute("UPDATE experiments SET stop_requested=1, updated=? WHERE id=?", (now, x["id"]))
            else:
                c.execute("UPDATE experiments SET status='stopped', finished=?, updated=? WHERE id=?", (now, now, x["id"]))
                self.release_readers(c, x["id"])
        running = sum(x["status"] == "running" for x in rows)
        return len(rows) - running, running

    # ------------------------------------------------------------ Stop, and what comes after it
    # A person's Stop on one task gives it its own status, `stopped`, rather than `stuck`: stuck means "it waits on you to
    # answer something" (its card, moot and tidy act on it), while a stopped task waits for nothing until a person picks
    # Resume, Give to someone else, Reply or Drop it. Like stuck it isn't open (OPEN), so the watchdog, the quiet-task
    # reassign, overnight runs and the chain's picking never touch it, and its agent's finish is refused (_mine).
    def may_stop(self, c, me: str, r, lab) -> bool:
        if me == lab["head"]:
            return True                                 # anyone else must still be in the notebook (left: no Stop, no Resume)
        return me in (r["giver"], self.hub.person_of(c, r["owner"])) and self._member(c, lab["id"], me) is not None

    def stop(self, me: str, n: int) -> dict:
        """Stop one task: a connected agent hears it on its next call and its finish is refused; an agent BouncingMoon runs
        ends its turn; the task's runs stop on their machine and its cloud cell ends. What it wrote so far is kept."""
        with self.hub.store.tx() as c:
            r = self.row(c, n)
            lab = self.hub.labs.row(c, r["lab"])
            if not self.may_stop(c, me, r, lab):
                raise TaskError("Only the lab's head, whoever gave the task, or the agent's person can stop it.")
            if r["status"] == "stopped":
                return {"task": n, "stopping": True, "status": "stopped", "said": f"Task {n} is already stopped."}
            now = self.hub.now()
            # one write decides a stop racing a finish: whichever commits first stands, the other is refused
            if not c.execute("UPDATE lab_tasks SET status='stopped', stop_requested=1, stopped_by=?, stopped_at=?, stop_told=0, "
                             "doing=NULL, touched=? WHERE id=? AND status IN ('waiting','working')", (me, now, now, n)).rowcount:
                raise TaskError(f"Task {n} finished before the stop reached it." if r["status"] == "done" else f"Task {n} isn't running.")
            self._ended(c, n)                               # a question it asked you closes, with why (talk.close_asks)
            self._stop_runs(c, n, now)
            hy = getattr(self.hub, "hypotheses", None)
            if hy:
                hy.on_finished(c, self.row(c, n))
            self.hub.labs.event(c, lab, "task", f"{me} stopped task {n} ({r['owner']}). What it wrote so far is kept.", by=me, ref=n)
            self._finished(c, self.row(c, n))               # the chain follows (its question waits on you)
            self.hub.lab_changed(c, lab["thread"])
        cloud = getattr(self.hub, "cloud", None)
        if cloud:                                           # a code cell running in its cloud machine ends with it
            try:
                cloud.close(n)
            except Exception:
                logging.getLogger("relay.tasks").exception("closing task %s's cloud machine failed", n)
        return {"task": n, "stopping": True, "status": "stopped", "said": f"Stopped task {n}. What it wrote so far is kept."}

    def stop_notices(self, me: str) -> str:
        """Stops `me` hasn't heard about yet, as words for the end of a tool result; marked heard."""
        with self.hub.store.ro() as c:                  # read first: nearly every call has nothing to hear
            if not c.execute("SELECT 1 FROM lab_tasks WHERE owner=? AND status='stopped' AND stop_told=0 LIMIT 1", (me,)).fetchone():
                return ""
        with self.hub.store.tx() as c:
            rows = c.execute("SELECT * FROM lab_tasks WHERE owner=? AND status='stopped' AND stop_told=0 ORDER BY id", (me,)).fetchall()
            ids = [r["id"] for r in rows]
            if ids:
                c.execute(f"UPDATE lab_tasks SET stop_told=1 WHERE id IN ({','.join('?' * len(ids))})", ids)
        return "\n".join(stop_words(r) for r in rows)

    def resume(self, me: str, n: int, note: str = "") -> dict:
        with self.hub.store.tx() as c:
            self.resume_in(c, me, n, note)
            return {**self.out(c, self.row(c, n)), "said": f"Task {n} is {self.row(c, n)['owner']}'s again, from where it stopped."}

    def resume_in(self, c, me: str, n: int, note: str = "", tell: bool = True) -> None:
        """A stopped task goes back to the same owner, waiting, to carry on from what it wrote so far."""
        r = self.row(c, n)
        lab = self.hub.labs.row(c, r["lab"])
        if not self.may_stop(c, me, r, lab):
            raise TaskError("Only the lab's head, whoever gave the task, or the agent's person can resume it.")
        if r["status"] != "stopped":
            raise TaskError(f"Task {n} isn't stopped.")
        if r["owner"] != lab["head"] and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (lab["id"], r["owner"])).fetchone():
            raise TaskError(f"{r['owner']} isn't in this notebook any more: give the task to someone who is.")
        past = step_moved_on(c, r, lab["step"])
        if past:
            raise TaskError(past)
        from .loop import hold_for
        held = hold_for(c, lab, me, r["owner"], self.hub.SYSTEM)
        words = f"{me} resumed it: carry on from what you had" + (f". {' '.join(note.split())}" if note.strip() else ".")
        c.execute("UPDATE lab_tasks SET status='waiting', stop_requested=0, stopped_by=NULL, stopped_at=NULL, stop_told=0, doing=NULL, "
                  "touched=?, turn=?, seen=NULL, unread_wakes=0, note=?, held=? WHERE id=? AND status='stopped'",
                  (self.hub.now(), self._turn(c), words, held, n))
        hy = getattr(self.hub, "hypotheses", None)
        if hy:
            hy.on_finished(c, self.row(c, n))
        if tell and c.execute("SELECT 1 FROM sqlite_master WHERE name='task_notes'").fetchone():   # heard on its next call
            c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,effect) VALUES (?,?,?,?,?,?,?)",
                      (n, r["lab"], me, "note", words, self.hub.now(), "resumed"))
        if not held:
            self._woke(r["owner"], n)
        self.hub.labs.event(c, lab, "task", f"{me} resumed task {n} for {r['owner']}.", by=me, ref=n)
        self.hub.lab_changed(c, lab["thread"])

    NET_NOTE = ("You may use the internet for one run. Propose it with run_experiment and network set to true: it downloads what "
                "you need (say what in `why`) and saves it in out/, so it comes back as lab files. It starts without asking again. "
                "Then carry on from those files.")

    def allow_internet(self, me: str, n: int) -> dict:
        """Let it download: the head lets one run of this task use the internet. A run of it already waiting for that
        starts now; else the task goes on (a stuck one opens again) with a note saying how, and its next such run starts
        without asking."""
        with self.hub.store.tx() as c:
            r = self.row(c, n)
            lab = self.hub.labs.find(c, me, r["lab"])
            if me != lab["head"]:
                raise TaskError("Only the lab's head lets a run use the internet.")
            if r["status"] not in ("waiting", "working", "stuck"):
                raise TaskError(f"Task {n} is {r['status']}: there's nothing to download for.")
            if lab["runtime"] != "cloud":
                raise TaskError("Only a cloud run goes online in one tap: approve the run when it asks, on the machine you pick.")
            c.execute("UPDATE lab_tasks SET net_ok=1 WHERE id=?", (n,))
            waiting = c.execute("SELECT id FROM experiments WHERE task=? AND status='proposed' AND network=1 AND proposed_by=? ORDER BY created",
                                (n, r["owner"])).fetchall()
            stuck = r["status"] == "stuck"
        ap = getattr(self.hub, "autopilot", None)
        out = self.hub.talk.reply(me, n, self.NET_NOTE) if stuck or not waiting else {}
        if waiting and ap:
            ap.on_proposed(waiting[0]["id"])
            return {**out, "said": "Downloading now"}
        return {**out, "said": f"{r['owner']} can download now"}

    def allow_internet_all(self, me: str, lab_id: str) -> dict:
        """Let them download: every task in the lab stuck now because what it needs is online, as the hub reads it at
        the tap (never a list the page held), each let once. One that can't be let says why; the rest still go."""
        from .narrate import stuck_card
        with self.hub.store.ro() as c:
            lab = self.hub.labs.find(c, me, lab_id)
            if me != lab["head"]:
                raise TaskError("Only the lab's head lets a run use the internet.")
            ns = [t["id"] for t in c.execute("SELECT * FROM lab_tasks WHERE lab=? AND status='stuck' ORDER BY id", (lab["id"],))
                  if (stuck_card({"kind": "task", "status": "stuck", "result": t["result"], "stuck_ask": t["stuck_ask"] if "stuck_ask" in t.keys() else None})
                      or {}).get("action") == "net" and not self.on_run(c, t)]
        if not ns:
            raise TaskError("No task here is stuck on the internet now.")
        done, why = [], []
        for n in ns:
            try:
                self.allow_internet(me, n)
                done.append(n)
            except Exception as e:                   # (talk's errors too) one task's refusal doesn't stop the rest
                why.append(f"task {n}: {e}")
        if not done:
            raise TaskError("Nothing changed: " + "; ".join(why))
        return {"tasks": done, "said": (f"{len(done)} tasks can download now" if len(done) > 1 else "It can download now")
                + (f". Not {'; '.join(why)}" if why else "")}

    def reassign(self, me: str, n: int, to: str) -> dict:
        """Give to another agent: the same task, word for word (the idea it tests, the work it checks), to `to`, and the
        old one taken back, in one go. Either both happen or neither does: no task is lost and none is left twice."""
        with self.hub.store.tx() as c:
            return self.reassign_in(c, me, n, to)

    def reassign_in(self, c, me: str, n: int, to: str) -> dict:
        r = self.row(c, n)
        lab = self.hub.labs.find(c, me, r["lab"])
        if me not in (lab["head"], r["giver"]):
            raise TaskError("Only the lab's head or whoever gave the task can give it to another agent.")
        if r["status"] not in ("waiting", "working", "stuck", "stopped"):
            raise TaskError(f"Task {n} is {r['status']}: there's nothing to give to anyone else.")
        if r["status"] == "stuck":
            self._waits_on_run(c, r)
        col = lambda k: r[k] if k in r.keys() else None
        coord = col("purpose") in MOVABLE            # starting or wrapping up a step, or the report: any agent can, so it can go to another
        if r["kind"] == "signoff" or (col("purpose") and not coord) or col("run"):
            raise TaskError("This task was made by BouncingMoon for one exact answer. Take it back instead.")
        if col("purpose") in COORDINATING and r["step"] != lab["step"]:
            raise TaskError(f"Task {n} coordinates step {r['step'] + 1}, and the notebook is on step {lab['step'] + 1} now: "
                            "take it back instead.")
        to = to.strip().lstrip("@").lower()
        if to == r["owner"]:
            raise TaskError(f"Task {n} is already {to}'s. Send it back to retry it.")
        return self.move(c, me, r, to, lab)

    def move(self, c, me: str, r, to: str, lab) -> dict:
        """Task r taken back and given to `to`, word for word, with a handover note (reassign_in, and an overnight run's
        task whose agent stopped working, campaigns._unstick). Inside the caller's transaction: both or neither."""
        n, col = r["id"], (lambda k: r[k] if k in r.keys() else None)
        c.execute("UPDATE lab_tasks SET status='dropped', touched=? WHERE id=?", (self.hub.now(), n))
        self._ended(c, n)
        hy = getattr(self.hub, "hypotheses", None)
        if hy:
            hy.on_finished(c, self.row(c, n))
        idea = col("hypothesis")
        got = self.give(c, me, lab["id"], to, r["what"], checks=r["checks"] if r["kind"] == "check" else None,
                        hypothesis=idea, brief=None if idea else col("brief"), said_by=r["giver"])
        m = got["task"]["id"]
        for w in (c.execute("SELECT w.run FROM task_waits w JOIN experiments e ON e.id=w.run WHERE w.task=? AND "
                            "e.status IN ('approved','running')", (n,)).fetchall()
                  if c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone() else []):
            c.execute("INSERT OR IGNORE INTO task_waits(task, run) VALUES (?,?)", (m, w["run"]))   # a run it waits on still holds it
        if col("full_off"):                         # locked down stays locked down, whoever it goes to
            c.execute("UPDATE lab_tasks SET full_off=1 WHERE id=?", (m,))
        if col("purpose") in MOVABLE:               # starting or wrapping up a step, or the final report, stays that, whoever holds it,
            c.execute("UPDATE lab_tasks SET purpose=?, step=? WHERE id=?", (col("purpose"), r["step"], m))   # for the same step
        if col("from_task"):                        # a fix stays a fix: its rounds still count (fix_rounds)
            c.execute("UPDATE lab_tasks SET from_task=? WHERE id=?", (col("from_task"), m))
        c.execute("UPDATE lab_tasks SET moved_to=? WHERE id=?", (m, n))    # the chain a hand-off leaves (rules.py checks it)
        self._checks_follow(c, lab, n, m, got["task"]["owner"])
        self.taint(c, m, r["giver"])                # its words are still the first giver's, not the one handing it on
        self.handover(c, r, m, lab)
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='task_notes'").fetchone():   # the providers that failed it go with it
            c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,effect) SELECT ?,lab,by,kind,text,at,effect FROM task_notes "
                      "WHERE task=? AND kind='fallback' AND effect LIKE 'fallback:%' ORDER BY id", (m, n))   # (hosted.fallback)
        self.hub.labs.event(c, lab, "task", f"Task {n} taken back from {r['owner']}: given to {got['task']['owner']} as task {m}.",
                            by=None if me == self.hub.SYSTEM else me, ref=n)
        return {"task": got["task"], "dropped": n, "said": got["said"]}

    def handover(self, c, r, m: int, lab) -> None:
        """The new owner starts where the old one stopped: a note on task `m` with what task r's owner had done (what it
        was doing, its progress, what it wrote so far, its runs and cells, what was said on the task), its role, and its
        finished work in this lab. The words are the old owner's, so the note is theirs, and it locks the task down unless
        that owner is on the new one's person's side (taint), like any other agent's words."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='task_notes'").fetchone():
            return
        clip = lambda t, k=600: (t or "").strip().replace("\r", "")[:k] + ("…" if len((t or "").strip()) > k else "")
        col = lambda k: r[k] if k in r.keys() else None
        old, lines = r["owner"], []
        role = c.execute("SELECT role FROM lab_members WHERE lab=? AND handle=?", (lab["id"], old)).fetchone()
        from .labs import ROLES
        if role and role["role"] not in ("member", "head"):
            lines.append(f"Its role here was {role['role']}: {ROLES.get(role['role'], '')}")
        for k, label in (("doing", "Doing"), ("progress", "Progress")):
            if col(k):
                lines.append(f"{label}: {clip(col(k), 300)}")
        if (r["result"] or "").strip():
            lines.append(("Why it stopped: " if r["status"] == "stuck" else "Written so far: ") + clip(r["result"], 1200))
        if (col("worklog") or "").strip():               # what it had looked at and found, so the next one doesn't start over
            lines.append("What it looked at, and the start of what came back (open anything you rely on yourself):\n  "
                         + "\n  ".join(col("worklog").splitlines())[-1800:])      # the newest lookups; the note stays under 4000
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone() and \
                "task" in {k["name"] for k in c.execute("PRAGMA table_info(experiments)")}:
            runs = [f"{x['id']} “{x['title']}” ({x['status']})" for x in
                    c.execute("SELECT id, title, status FROM experiments WHERE task=? ORDER BY created", (r["id"],))]
            if runs:
                lines.append("Its runs: " + "; ".join(runs[-6:]))
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='code_runs'").fetchone():
            cells = [f"code_run:{x['id']} (exit {x['exit_code']})" for x in
                     c.execute("SELECT id, exit_code FROM code_runs WHERE task=? ORDER BY id", (r["id"],))]
            if cells:
                lines.append(f"Its code cells: {len(cells)}, the last: " + ", ".join(cells[-4:]))
        said = c.execute("SELECT by, text FROM task_notes WHERE task=? AND kind IN ('note','ask','answer') AND NOT (COALESCE(effect,'') LIKE 'file:%' OR COALESCE(effect,'') LIKE 'import:%')"
                         " ORDER BY id DESC LIMIT 4",
                         (r["id"],)).fetchall()
        if said:
            lines.append("Said on the task: " + " | ".join(f"{x['by']}: {clip(x['text'], 200)}" for x in reversed(said)))
        from .labs import is_blind
        steps = json.loads(lab["steps"]) if lab["steps"] else []
        blind = 0 <= lab["step"] < len(steps) and is_blind(steps[lab["step"]])       # the others' work stays out of sight
        done = [] if blind else c.execute("SELECT id, what FROM lab_tasks WHERE lab=? AND owner=? AND status='done' ORDER BY id DESC LIMIT 5",
                                          (lab["id"], old)).fetchall()
        if done:
            lines.append("Its finished work here (search_lab finds it): " + "; ".join(f"task {x['id']} “{clip(x['what'], 80)}”" for x in done))
        if not lines:
            return
        text = f"Handing over from {old}, who had task {r['id']}. Pick up from here, and check anything you rely on.\n" + "\n".join("- " + l for l in lines)
        c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,effect) VALUES (?,?,?,?,?,?,?)",
                  (m, lab["id"], old, "note", text[:4000], self.hub.now(), f"handed over from task {r['id']}"))
        for by in {old, *(x["by"] for x in said)}:  # every author whose words it now carries
            self.taint(c, m, by)

    @staticmethod
    def on_run(c, t) -> Optional[dict]:
        """A stuck task that is really waiting on its own run: a run of the task is still going (or waits for an OK), or
        one ended after it stopped and the run's result went to its agent as a new task. Nothing for a person to decide
        here: the task says where it went instead of asking for Try again (which would start the same work twice)."""
        if t["status"] != "stuck" or not c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
            return None
        # only a run already there when it stopped (a run proposed later on a closed task doesn't hide why it stopped)
        runs = c.execute("SELECT id, title, status, finished FROM experiments WHERE task=? AND proposed_by=? AND created<=? "
                         "ORDER BY created DESC, rowid DESC", (t["id"], t["owner"], t["finished"] or 0)).fetchall()
        live = next((x for x in runs if x["status"] in ("proposed", "approved", "running")), None)
        if live:
            return {"run": live["id"], "title": live["title"], "status": live["status"], "next": None}
        x = runs[0] if runs else None
        if x and (x["finished"] or 0) >= (t["finished"] or 0):
            nxt = c.execute("SELECT id FROM lab_tasks WHERE run=? AND status!='dropped' ORDER BY id DESC LIMIT 1", (x["id"],)).fetchone()
            if nxt:
                return {"run": x["id"], "title": x["title"], "status": x["status"], "next": nxt["id"]}
        return None

    @staticmethod
    def superseded_check(c, t) -> bool:
        """A newer non-dropped check of the same task replaces an older stuck check as a current blocker."""
        if t["kind"] != "check" or not t["checks"]:
            return False
        return bool(c.execute(
            "SELECT 1 FROM lab_tasks WHERE lab=? AND kind='check' AND checks=? AND id>? AND status!='dropped' LIMIT 1",
            (t["lab"], t["checks"], t["id"]),
        ).fetchone())

    def release_readers(self, c, run_id: str) -> None:
        """A run ended or was stopped before it started: a task handed on to read it (which waited) is its owner's turn,
        once every run it waits on has ended."""
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='ended_runs'").fetchone():
            c.execute("DELETE FROM ended_runs WHERE run=?", (run_id,))     # said here: the commit's own pass (_readers_go) skips it
        for t in c.execute("SELECT id, owner, held, run FROM lab_tasks WHERE status='waiting' AND (run=? OR id IN (SELECT task FROM task_waits WHERE run=?))",
                           (run_id, run_id)).fetchall():
            if self.run_going(c, t):
                continue
            c.execute("UPDATE lab_tasks SET turn=?, touched=? WHERE id=?", (self._turn(c), self.hub.now(), t["id"]))
            if not t["held"]:
                self._woke(t["owner"], t["id"])

    def run_ended(self, c, x, status: str, said: str) -> None:
        """A run is over: whoever proposed it from a lab gets a task to read the result and say what it shows, and a task
        handed on to read it (which waited for it to end) is its owner's turn now."""
        self.release_readers(c, x["id"])
        lab = c.execute("SELECT * FROM labs WHERE thread=?", (x["thread"],)).fetchone()
        if not lab or not self._member(c, lab["id"], x["proposed_by"]):
            return
        if self.reach(c, x["proposed_by"])[0] == "person":
            return                                # a person's own run: its result is in its cell, not a task for them
        newer = c.execute("SELECT id, title FROM experiments WHERE thread=? AND proposed_by=? AND status='proposed' AND id!=? AND created>=? "
                          "ORDER BY created DESC LIMIT 1", (x["thread"], x["proposed_by"], x["id"], x["created"])).fetchone() \
            if status == "declined" else None
        if newer:                                 # an older run declined while a newer one waits: said as just that (on Dec 18
            what = (f"Your run “{x['title']}” ({x['id']}) {said}. Your newer run “{newer['title']}” ({newer['id']}) still "   # "or propose
                    "waits for an OK. If the newer one replaces it, nothing else is needed; if this run mattered on its own, "     # a smaller
                    "say why in one line.")                                                                                       # run" read as the
        elif status == "declined":                                                                                                # plan turned down)
            what = (f"Your run “{x['title']}” ({x['id']}) {said}. Finish your part without it, or propose a smaller run "
                    "and say why it matters.")
        else:
            what = (f"Your run “{x['title']}” ({x['id']}) {said}. Read its output and say what it shows for the lab's question, "
                    "with the numbers. If it failed, say why and whether to try again.")
        orig = c.execute("SELECT hypothesis FROM lab_tasks WHERE id=?", (x["task"],)).fetchone() if "task" in x.keys() and x["task"] else None
        hid = orig["hypothesis"] if orig and "hypothesis" in orig.keys() else None
        if not hid and c.execute("SELECT 1 FROM sqlite_master WHERE name='hypothesis_runs'").fetchone():
            linked = c.execute("SELECT h.id FROM hypothesis_runs r JOIN hypotheses h ON h.id=r.hypothesis WHERE r.run=? AND r.task IS NULL AND h.status!='withdrawn' "
                               "ORDER BY r.created LIMIT 1", (x["id"],)).fetchone()     # locked with its idea: reading it tests that idea
            hid = linked["id"] if linked else None
        stopped_all = "stop_requested" in x.keys() and x["stop_requested"] == 2     # ended by Stop everything (loop.py)
        own = c.execute("SELECT * FROM lab_tasks WHERE id=?", (x["task"],)).fetchone() if "task" in x.keys() and x["task"] else None
        parked = own and c.execute("SELECT 1 FROM task_waits WHERE task=? AND run=?", (own["id"], x["id"])).fetchone()
        if (own and own["status"] in ("waiting", "working") and (own["finished"] or parked) and own["owner"] == x["proposed_by"]
                and own["lab"] == lab["id"] and (not hid or own["hypothesis"] == hid)
                and c.execute("SELECT 1 FROM sqlite_master WHERE name='task_notes'").fetchone()):
            # the run's own task is still open: it finished, then went back to its agent (the person answered it: "Approve:
            # run it now"), or it was put aside until this run ends (park). The result is read on that task, not a second
            # one beside it, whether it waits, is being worked on again (the note reaches the agent before it can finish:
            # finish), or is held by Stop everything (the note waits with it). Dec 20: the person's question stayed open
            # after the run's answer came in on a new task
            c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,effect) VALUES (?,?,?,?,?,?,?)",
                      (own["id"], lab["id"], self.hub.SYSTEM, "note", what, self.hub.now(), f"run ended {x['id']}"))
            if own["status"] == "waiting" and not self.run_going(c, own):      # its turn now, as release_readers does
                c.execute("UPDATE lab_tasks SET turn=?, seen=NULL, unread_wakes=0, touched=? WHERE id=?", (self._turn(c), self.hub.now(), own["id"]))
                if not own["held"]:                  # held (Stop everything, a hand-off's OK): it goes with its Go
                    self._woke(own["owner"], own["id"])
            else:
                c.execute("UPDATE lab_tasks SET touched=? WHERE id=?", (self.hub.now(), own["id"]))
            return
        try:
            self.give(c, self.hub.SYSTEM, lab["id"], x["proposed_by"], what, run=x["id"], hypothesis=hid, hold="stopped" if stopped_all else None)
        except TaskError:
            pass

    def auto_check(self, c, r) -> Optional[str]:
        """The step says who checks its work: give the check, unless one is already there."""
        if r["kind"] != "work":
            return None
        lab = self.hub.labs.row(c, r["lab"])
        steps = json.loads(lab["steps"])
        role = (steps[r["step"]] if 0 <= r["step"] < len(steps) else {}).get("check")
        if not role or c.execute("SELECT 1 FROM lab_tasks WHERE checks=? AND status!='dropped'", (r["id"],)).fetchone():
            return None
        try:
            return self.give(c, self.hub.SYSTEM, lab["id"], role,
                             f"Check task {r['id']} by {r['owner']}: open its sources and say whether the result holds.", r["id"],
                             hold="handoff")["said"]
        except TaskError:
            return None                           # nobody in that role (other than the author): the step goes unchecked

    # ------------------------------------------------------------ sign-offs
    def ask_signoff(self, c, me: str, lab, synthesis: str = "") -> str:
        """An agent wants to move past a sign-off step: one sign-off task for the head, not an error. With a synthesis
        (the lead's write-up of the step), the head reads that instead of a list of one-line results."""
        steps = json.loads(lab["steps"])
        cur = steps[lab["step"]]
        if not c.execute("SELECT 1 FROM lab_tasks WHERE lab=? AND kind='signoff' AND status IN ('waiting','working')", (lab["id"],)).fetchone():
            done = [x for x in c.execute("SELECT * FROM lab_tasks WHERE lab=? AND step=? AND kind!='signoff' AND status IN ('done','stuck')",
                                         (lab["id"], lab["step"]))]
            summary = "; ".join(f"task {x['id']} ({x['owner']}): {x['summary'] or first_line(x['result'] or '') or x['status']}" for x in done)
            said = (f" {me}'s summary: {' '.join(synthesis.split())[:700]}" if synthesis.strip()     # whole, with its lines: lab_step_notes
                    else f" Done in this step: {summary}." if summary else "")
            self.give(c, me, lab["id"], lab["head"], f"Sign off {cur['name']} to move on.{said}", kind="signoff")
        return (f"Asked {lab['head']} to sign off {cur['name']}. Stop until they do: you'll be told when the lab moves on.")

    def close_signoffs(self, c, lab_id: str) -> None:
        c.execute("UPDATE lab_tasks SET status='done', finished=?, touched=? WHERE lab=? AND kind='signoff' AND status IN ('waiting','working')",
                  (self.hub.now(), self.hub.now(), lab_id))

    def open_in_step(self, c, lab) -> list:
        """The step's open work, which holds it from moving on. A paper check (purpose prior_work) isn't: novelty sits
        beside the gates, so the one the hub asks when a test is locked never holds up the plan."""
        return c.execute("SELECT * FROM lab_tasks WHERE lab=? AND step=? AND kind!='signoff' AND status IN ('waiting','working') "
                         "AND COALESCE(purpose,'')!='prior_work' ORDER BY id",
                         (lab["id"], lab["step"])).fetchall()

    def _checks_follow(self, c, lab, n: int, m: int, owner: str) -> None:
        """Work handed on takes its open checks with it: they check task m now, where task n's work went. A check by the
        new owner would be its own work's, so it is taken back instead."""
        for k in c.execute("SELECT id, owner FROM lab_tasks WHERE kind='check' AND checks=? AND status IN ('waiting','working','stuck')",
                           (n,)).fetchall():
            if k["owner"] == owner:
                c.execute("UPDATE lab_tasks SET status='dropped', touched=? WHERE id=?", (self.hub.now(), k["id"]))
                self._ended(c, k["id"])
                self.hub.labs.event(c, lab, "task", f"Task {k['id']} taken back: the work it checked went to {owner}, who did it.", ref=k["id"])
                self._drop_checks_of(c, lab, k["id"])
            else:
                c.execute("UPDATE lab_tasks SET checks=?, note=? WHERE id=?",   # its words may still name task n: the note says where
                          (m, f"The work it checks moved: task {n} went to {owner} as task {m}. Check task {m}.", k["id"]))
                self.hub.labs.event(c, lab, "task", f"Task {k['id']} checks task {m} now, where task {n}'s work went.", ref=k["id"])

    def _readers_go(self, c) -> None:
        """In every write, just before it commits: the tasks waiting on a run that write ended (ended_runs, by any path)
        are their owners' turn now, unless a path already said so (release_readers). Telling them never rolls the write
        back: the run ended either way."""
        try:
            ids = [r[0] for r in c.execute("SELECT run FROM ended_runs")]
        except Exception:                        # a store from before the table
            return
        for rid in ids:
            c.execute("SAVEPOINT readers_go")
            try:
                self.release_readers(c, rid)
                c.execute("RELEASE readers_go")
            except Exception as e:
                c.execute("ROLLBACK TO readers_go")
                c.execute("RELEASE readers_go")
                print(f"[relay] releasing the readers of {rid} failed: {e}", flush=True)
        if ids:
            c.execute("DELETE FROM ended_runs")

    def _checks_go_with_work(self, c) -> None:
        """In every write, just before it commits: open checks of work that write took back are taken back too.
        A hand-off (move) has already sent them on to the new task by then, so they stay."""
        for _ in range(10):                      # checks taken back here are noted too: the next round finds nothing open
            ids = [r[0] for r in c.execute("SELECT task FROM dropped_work")]
            if not ids:
                return
            c.execute("DELETE FROM dropped_work")
            for n in ids:
                ks = [k["id"] for k in c.execute("SELECT id FROM lab_tasks WHERE kind='check' AND checks=?"
                                                 " AND status IN ('waiting','working','stuck')", (n,))]
                if not ks:
                    continue
                now = self.hub.now()
                for k in ks:                     # the rule itself: plain writes that fail only with the write they're in
                    c.execute("UPDATE lab_tasks SET status='dropped', touched=? WHERE id=?", (now, k))
                try:                             # what follows only tells people: it never keeps a check open
                    w = self.row(c, n)
                    lab = self.hub.labs.row(c, w["lab"])
                    for k in ks:
                        self._ended(c, k)
                        self.hub.labs.event(c, lab, "task", f"Task {k} taken back with task {n}, the work it checked.", ref=k)
                    self.hub.lab_changed(c, lab["thread"])
                except Exception:
                    logging.getLogger("relay.tasks").exception("checks of task %s were taken back, but telling the notebook failed", n)

    def _drop_checks_of(self, c, lab, n: int) -> list:
        """Work taken back takes its open checks with it: they could never give a verdict that counts."""
        ids = [k["id"] for k in c.execute("SELECT id FROM lab_tasks WHERE kind='check' AND checks=? AND status IN ('waiting','working','stuck')", (n,))]
        for k in ids:
            c.execute("UPDATE lab_tasks SET status='dropped', touched=? WHERE id=?", (self.hub.now(), k))
            self._ended(c, k)
            self.hub.labs.event(c, lab, "task", f"Task {k} taken back with task {n}, the work it checked.", ref=k)
            ids += self._drop_checks_of(c, lab, k)
        return ids

    def tidy(self) -> list:
        """Open checks that can never end (of work taken back, or of another check), and waiting or stuck checks a newer
        finished check of the same work replaced, are taken back. Runs at start, so a notebook left in that state by an
        older release mends itself."""
        with self.hub.store.tx() as c:
            rows = c.execute("SELECT k.id, k.lab, k.checks FROM lab_tasks k JOIN lab_tasks w ON w.id=k.checks WHERE k.kind='check'"
                             " AND k.status IN ('waiting','working','stuck') AND (w.status='dropped' OR w.kind='check'"
                             " OR (k.status IN ('waiting','stuck') AND EXISTS (SELECT 1 FROM lab_tasks n WHERE n.kind='check'"
                             " AND n.checks=k.checks AND n.id>k.id AND n.status='done'))) ORDER BY k.id").fetchall()
            done = []
            for r in rows:
                if c.execute("SELECT status FROM lab_tasks WHERE id=?", (r["id"],)).fetchone()["status"] == "dropped":
                    continue
                lab = self.hub.labs.row(c, r["lab"])
                c.execute("UPDATE lab_tasks SET status='dropped', touched=? WHERE id=?", (self.hub.now(), r["id"]))
                self._ended(c, r["id"])
                self.hub.labs.event(c, lab, "task", f"Task {r['id']} taken back: a newer check of task {r['checks']} gave its "
                                                    "verdict, or that task can't be checked (taken back, or itself a check).", ref=r["id"])
                done += [r["id"]] + self._drop_checks_of(c, lab, r["id"])
                self.hub.lab_changed(c, lab["thread"])
            # starting or wrapping up a step the notebook has left is over: left open, a Take out or a fallback would hand it
            # on into the step the notebook is on, and two would coordinate it
            stale = c.execute("SELECT t.id, t.lab, t.step FROM lab_tasks t JOIN labs l ON l.id=t.lab WHERE t.purpose IN ('kickoff','wrapup')"
                              " AND t.status IN ('waiting','working','stuck') AND t.step!=l.step ORDER BY t.id").fetchall() if "purpose" in {
                k["name"] for k in c.execute("PRAGMA table_info(lab_tasks)")} else []      # at start, before hosted.py adds the column
            for r in stale:
                lab = self.hub.labs.row(c, r["lab"])
                c.execute("UPDATE lab_tasks SET status='dropped', touched=? WHERE id=?", (self.hub.now(), r["id"]))
                self._ended(c, r["id"])
                self.hub.labs.event(c, lab, "task", f"Task {r['id']} coordinated step {r['step'] + 1}, which the notebook has "
                                                    "moved on from, so it was taken back.", ref=r["id"])
                done.append(r["id"])
                self.hub.lab_changed(c, lab["thread"])
            return done

    def moot(self) -> list:
        """Stuck work the same agent has since done another way is taken back, with a note naming the task that did it:
        a later task of the same agent in the same step, finished after this one stopped, that carries it on (made from
        it), tests the same idea, coordinates the step the same way, or asks the same thing word for word. Left stuck,
        it keeps the step from wrapping up and sends the person to a card nobody needs to answer."""
        with self.hub.store.tx() as c:
            cols = {k["name"] for k in c.execute("PRAGMA table_info(lab_tasks)")}
            same = ["n.what=s.what"]
            if "from_task" in cols:
                same.append("n.from_task=s.id")
            if "hypothesis" in cols:
                same.append("(s.hypothesis IS NOT NULL AND n.hypothesis=s.hypothesis)")
            if "purpose" in cols:
                same.append("(s.purpose IS NOT NULL AND n.purpose=s.purpose)")
            rows = c.execute("SELECT s.id, s.lab, s.owner, n.id later FROM lab_tasks s JOIN labs l ON l.id=s.lab JOIN lab_tasks n"
                             " ON n.lab=s.lab AND n.step=s.step AND n.owner=s.owner AND n.kind=s.kind AND n.id>s.id"
                             " AND n.status='done' AND n.finished>COALESCE(s.finished, s.touched)"
                             f" WHERE s.kind='work' AND s.status='stuck' AND s.step=l.step AND ({' OR '.join(same)})"
                             " ORDER BY s.id, n.finished").fetchall()
            # stuck on its own run (proposed before it stopped), and every run of its own is over in a way that sends the
            # result back as its own task (run_ended: done, failed, timed out, declined; a stopped run sends none): this
            # one waits on nothing now
            ex_cols = {k["name"] for k in c.execute("PRAGMA table_info(experiments)")} if c.execute(
                "SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone() else set()
            if "task" in ex_cols:
                over = "('done','failed','timed_out','declined')"
                rows += c.execute("SELECT s.id, s.lab, s.owner, NULL later, MIN(x.id) run FROM lab_tasks s JOIN labs l ON l.id=s.lab"
                                  " JOIN experiments x ON x.task=s.id AND x.proposed_by=s.owner AND x.created<=COALESCE(s.finished, s.touched)"
                                  f" AND x.status IN {over}"
                                  " WHERE s.kind='work' AND s.status='stuck' AND s.step=l.step"
                                  " AND NOT EXISTS (SELECT 1 FROM experiments y WHERE y.task=s.id AND y.proposed_by=s.owner"
                                  f" AND y.status NOT IN {over})"
                                  " GROUP BY s.id ORDER BY s.id").fetchall()
            done = []
            for r in rows:
                if r["id"] in done:
                    continue
                lab = self.hub.labs.row(c, r["lab"])
                now = self.hub.now()
                c.execute("UPDATE lab_tasks SET status='dropped', touched=? WHERE id=? AND status='stuck'", (now, r["id"]))
                self._ended(c, r["id"])
                self._drop_checks_of(c, lab, r["id"])
                self.hub.labs.event(c, lab, "task", f"Task {r['id']} taken back: {r['owner']} did that work since, in task "
                                                    f"{r['later']}, so nothing more is needed from it." if r["later"] else
                                    f"Task {r['id']} taken back: the run it waited on is over, and its result came back as its "
                                    "own task, so nothing more is needed from it.", ref=r["id"])
                self._finished(c, self.row(c, r["id"]))     # the step's last open task gone: its lead may wrap it up
                self.hub.lab_changed(c, lab["thread"])
                done.append(r["id"])
            return done

    def _ended(self, c, n: int, done: bool = False) -> None:
        """A task is over (stuck or taken back): a question it asked needs no answer now. done: finished with a result,
        its questions to the person stay answerable (talk.close_asks)."""
        talk = getattr(self.hub, "talk", None)
        if talk:
            talk.close_asks(c, n, done=done)

    def _finished(self, c, r) -> None:
        """A task is over: the lab's lead may need to pull the step together (see hosted.py)."""
        chain = getattr(self.hub, "chain", None)
        if chain:                                     # the question chain follows, and on autopilot goes on first (chain.py):
                                                      # the step isn't wrapped up while the chain has work open
            chain.after(c, r)
        cm = getattr(self.hub, "comments", None)
        if cm:                                        # a comment thread waiting on it: its result is the agent's reply there
            cm.on_finished(c, r)
        hook = getattr(self.hub, "on_finished", None)
        if hook and r["kind"] != "signoff":
            hook(c, r)
        if r["status"] == "done":                     # checks that waited for this work to finish (loop.unfinished) start now
            for k in c.execute("SELECT id, owner FROM lab_tasks WHERE checks=? AND kind='check' AND status='waiting'", (r["id"],)).fetchall():
                # a new turn, as release_readers gives: its helper left it out while the work was open, and may have woken
                # its app for later turns since, so the old turn is behind the helper's cursor and it would never come
                c.execute("UPDATE lab_tasks SET turn=?, touched=? WHERE id=?", (self._turn(c), self.hub.now(), k["id"]))
                self._woke(k["owner"], k["id"])
            if r["kind"] == "check" and r["checks"]:  # a newer check of the same work gave its verdict: older ones still
                lab = self.hub.labs.row(c, r["lab"])  # waiting or stuck on it are replaced, so they go
                for k in c.execute("SELECT id FROM lab_tasks WHERE kind='check' AND checks=? AND id<? AND status IN ('waiting','stuck')",
                                   (r["checks"], r["id"])).fetchall():
                    c.execute("UPDATE lab_tasks SET status='dropped', touched=? WHERE id=?", (self.hub.now(), k["id"]))
                    self._ended(c, k["id"])
                    self.hub.labs.event(c, lab, "task", f"Task {k['id']} taken back: task {r['id']}, a newer check of the same work, "
                                                        "gave its verdict.", ref=k["id"])
        self._report_back(c, r)

    def _report_back(self, c, r) -> None:
        """Work an agent handed on from its own open task (from_task) ended: the answer goes back on that task as a note,
        and its agent is woken to read it. A lead that asked for a review and stopped would otherwise wait for a "go" the
        review never sends (a review saying "fix first" left a lab still for 25 minutes)."""
        if r["status"] not in ("done", "stuck") or "from_task" not in r.keys() or not r["from_task"]:
            return
        lead = c.execute("SELECT * FROM lab_tasks WHERE id=?", (r["from_task"],)).fetchone()
        if (not lead or lead["owner"] != r["giver"] or lead["owner"] == r["owner"]
                or not c.execute("SELECT 1 FROM agents WHERE handle=? AND role='agent'", (lead["owner"],)).fetchone()
                or not c.execute("SELECT 1 FROM sqlite_master WHERE name='task_notes'").fetchone()):
            return
        from .labs import step_of                   # a blind step: what it can't see yet isn't copied to it
        if r["id"] in self.hub.labs.blind_hidden(c, step_of(self.hub.labs.row(c, r["lab"])), lead["owner"])["tasks"]:
            return
        if lead["status"] not in ("waiting", "working"):
            self._review_back(c, r, lead)
            return
        from .talk import RETURNED_EFFECT
        self.taint(c, lead["id"], r["owner"])         # words from another's agent: the lead's task runs locked down from now on
        chain = getattr(self.hub, "chain", None)
        if not (chain and chain.helper_of(c, r["id"]) is not None):     # a part of a chain question has its note already
            how = "got stuck" if r["status"] == "stuck" else "answered"
            text = f"Task {r['id']} you gave {r['owner']} {how}: {(r['result'] or r['summary'] or '').strip()[:REPORT_MAX]}"
            c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,effect) VALUES (?,?,?,?,?,?,?)",
                      (lead["id"], r["lab"], r["owner"], "note", text, self.hub.now(), f"{RETURNED_EFFECT}{r['id']}"))
        c.execute("UPDATE lab_tasks SET turn=?, seen=NULL, unread_wakes=0, touched=? WHERE id=?", (self._turn(c), self.hub.now(), lead["id"]))
        self._woke(lead["owner"], lead["id"])

    def digests(self, files: list) -> list:
        """What a task's files say, for whoever checks it: each file's name and the start of its text."""
        out = []
        store = getattr(self.hub, "files", None)
        for mid in (files or [])[:DIGEST_FILES]:
            try:
                name = store.get(mid)["name"] or mid
                text = store.doc_text(mid) or ""
            except Exception:
                continue
            out.append({"id": mid, "name": name, "text": text[:DIGEST_CHARS], "more": max(0, len(text) - DIGEST_CHARS)})
        return out

    # ------------------------------------------------------------ what each side sees
    @staticmethod
    def _later_line(ids: list) -> str:
        """Tasks that can't start yet, folded into one line: an agent woken each time otherwise reports them every
        wake (81 wakes for one paused task). Each one's reason is still in start_task's refusal."""
        n = len(ids)
        return (f"{'task' if n == 1 else 'tasks'} {', '.join(str(i) for i in sorted(ids))} can't start yet. Leave "
                f"{'it' if n == 1 else 'them'} and don't mention {'it' if n == 1 else 'them'}: BouncingMoon wakes you "
                f"when {'it' if n == 1 else 'one'} can start.")

    def for_agent(self, c, me: str, lab_id: Optional[str] = None, brief: bool = True, shown: Optional[list] = None,
                  model: Optional[str] = None, mode: Optional[str] = None, mode_lab: Optional[str] = None) -> str:
        """The caller's open tasks, as an agent reads them from my_tasks or in the lab briefing: each with what people
        said on it (talk.py), and, from my_tasks, the head's brief for each lab. `shown` collects the notes it now has.
        A task it can't start now (not_now, on the model its app was woken on) is listed as "not yet", with why. A
        helper's wake in a mode (X-Relay-Mode, see in_mode) doesn't see the other mode's tasks at all."""
        woken = model is not None or mode is not None
        rows = [r for r in self.open_of(c, me, lab_id) if not self.in_mode(c, r, mode, mode_lab) and not self.chat_holds(r, woken)]
        if not rows:
            return ""
        by_lab: dict = {}
        for r in rows:
            by_lab.setdefault(r["lab"], []).append(r)
        out, personal = [], False
        talk = getattr(self.hub, "talk", None)
        from .labs import brief_of
        for lid, rs in by_lab.items():
            lab = self.hub.labs.row(c, lid)
            waits = {r["id"]: self.not_now(c, r, model) for r in rs}    # in_mode already left out the other mode's tasks
            later = [n for n, why in waits.items() if why]
            if len(later) == len(rs):              # nothing here to start (a paused notebook, the head's OK): one line, no brief
                out.append(f"Lab {lid} ({lab['name']}): {self._later_line(later)}")
                continue
            out.append(f"Your tasks in lab {lid} ({lab['name']}):")
            if brief and brief_of(lab).strip():
                out.append(f"The brief for agents, from {lab['head']} (the head). Follow it:\n{brief_of(lab).strip()}")
            if brief:                              # my_tasks: what the agent can do in this lab, from its real state
                out.append(self.hub.labs.capabilities(c, lab, me=me))
            for r in rs:
                what = r["what"]
                if r["kind"] == "check":
                    t = self.row(c, r["checks"])
                    what += f" (a check of task {t['id']} by {t['owner']}: {t['summary'] or first_line(t['result'] or '') or 'no result yet'})"
                extra = r["brief"] if "brief" in r.keys() and r["brief"] else ""
                if waits[r["id"]]:                 # held for the head's OK (loop.py), its model, a withdrawn idea: folded below
                    continue
                own = said_by_person(c, r)
                personal = personal or own
                out.append(f"- Task {r['id']} from {r['giver']}{' (working)' if r['status'] == 'working' else ''}: "
                           + (f"in their own words, “{what}”" if own else what) + (f" {extra}" if extra else "")
                           + (f" ({r['note']})" if r["note"] and r["status"] == "waiting" else ""))
                if talk:
                    said = talk.lines(c, r["id"], me)
                    out += [f"    {x}" for x in said]
                    if shown is not None:
                        shown += talk.ids(c, r["id"])
            if later:
                out.append("- " + self._later_line(later))
        if personal:                               # a person's own words: theirs to mean, the agent's to read
            out.append("A task in their own words: " + PERSON_SAID)
        out.append("Do one: start_task, do the work, then finish_task with the result (a check needs a verdict). "
                   "If something is unclear, propose a default with an Approve button (ask_person or show) instead of "
                   "stopping. Finish with stuck only for a real blocker, naming the one action that unblocks it.")
        if brief:                                  # my_tasks: how to write the result, as in the lab's briefing
            from .labs import WRITING
            out.append(WRITING)
        return "\n".join(out)

    def mine(self, me: str, after: Optional[int] = None, wait: float = 0, model: Optional[str] = None,
             mode: Optional[str] = None, lab: Optional[str] = None) -> dict:
        """The caller's open tasks, oldest turn first, and the highest turn among them: reading them marks them seen.
        With `after` (a helper watching for work, not reading it): only open tasks whose turn came later than that (a
        wake that failed asks again from before it, so a task its agent started but never finished comes back), for up
        to `wait` seconds, answered the moment one arrives; nothing is marked."""
        deadline = time.monotonic() + max(0.0, wait)
        store = self.hub.store
        while True:
            seen_writes = store.writes
            with store.ro() as c:
                # a task whose model waits for its person's OK isn't anyone's to do yet; an app woken on one model sees
                # only the tasks that run on it (the others get their own wake)
                # a helper watching (after), or the app it woke, never gets a task its person's chat is doing (chat_holds)
                woken = after is not None or model is not None or mode is not None
                rows = [r for r in self.open_of(c, me) if (after is None or r["turn"] > after) and not self.chat_holds(r, woken)
                        and not self.not_now(c, r, model, mode, lab)]
                out = [{**self.out(c, r), "full": self.full_ok(c, r)} for r in sorted(rows, key=lambda r: (r["turn"], r["id"]))]
                turns = {r["id"]: r["turn"] for r in rows}
            if out or store.draining.is_set() or time.monotonic() >= deadline:
                break                         # (a stopping hub answers now: the helper asks the next one)
            with store.changed:               # sleep until something is written (or 2 s pass), not a fixed tick
                store.changed.wait_for(lambda: store.writes != seen_writes or store.draining.is_set(), timeout=max(0.05, min(2.0, deadline - time.monotonic())))
        for t in out:
            t["turn"] = turns[t["id"]]
        if after is not None and out:                 # handed to its helper at these turns: what wake_unread may count
            try:
                with store.tx(wait=0.25) as c:
                    for t in out:
                        c.execute("UPDATE lab_tasks SET offered=? WHERE id=? AND turn=?", (t["turn"], t["id"], t["turn"]))
            except sqlite3.OperationalError as e:
                from .hub import is_locked
                if not is_locked(e):                  # busy: unmarked, its next unread look gives it a new turn unsaid
                    raise
        unseen = [t["id"] for t in out if not t["seen"]]
        if after is None and unseen:
            with store.tx() as c:
                c.execute(f"UPDATE lab_tasks SET seen=? WHERE id IN ({','.join('?' * len(unseen))}) AND seen IS NULL",
                          [self.hub.now(), *unseen])
                for lab in {t["lab"] for t in out if t["id"] in unseen}:
                    self.hub.lab_changed(c, self.hub.labs.row(c, lab)["thread"])
        return {"tasks": out, "cursor": max([after or 0] + list(turns.values()))}

    def work(self, me: dict, lab_ref) -> dict:
        """The lab's work for the app: every task by step, what needs the caller, and who the lab waits on."""
        with self.hub.store.ro() as c:
            lab = self.hub.labs.find(c, me["handle"], lab_ref)
            tasks = [self.out(c, r) for r in c.execute("SELECT * FROM lab_tasks WHERE lab=? AND status!='dropped' ORDER BY id", (lab["id"],))]
            mine_agents = {r["handle"] for r in c.execute("SELECT handle FROM agents WHERE role='agent'") if self.hub.person_of(c, r["handle"]) == me["handle"]}
        needs = []
        for t in tasks:
            if t["status"] not in OPEN:
                continue
            if t["kind"] == "signoff" and t["owner"] == me["handle"]:
                needs.append({"kind": "signoff", "task": t["id"]})
            elif t["owner"] == me["handle"]:
                needs.append({"kind": "yours", "task": t["id"]})
        asks = {}
        for t in tasks:
            if t["status"] in OPEN and t["owner"] in mine_agents and t["reach"] == "asks":
                asks.setdefault(t["owner"], []).append(t["id"])
        for agent, ids in asks.items():
            needs.append({"kind": "ask_app", "agent": agent, "tasks": ids})
        waiting = sorted({t["owner"] for t in tasks if t["status"] in OPEN and t["owner"] != me["handle"]})
        return {"lab": lab["id"], "step": lab["step"], "tasks": tasks, "needs_you": needs, "waiting_on": waiting}

    def open_source(self, me: str, n: int, url: str) -> dict:
        """A person backing their own task: the hub opens the page or PDF they cite and keeps it as evidence, exactly as it
        does for an agent, so their quotes are checked against the same snapshot."""
        prov = getattr(self.hub, "provenance", None)
        if not prov:
            raise TaskError("This hub doesn't keep evidence.")
        def still(c):
            r = self.row(c, n)
            if r["owner"] != me:
                raise TaskError(f"Task {n} is {r['owner']}'s.")
            if r["status"] not in ("waiting", "working"):
                raise TaskError(f"Task {n} is already {r['status']}.")
            self.hub.labs.find(c, me, r["lab"])          # still in the lab
            return r
        with self.hub.store.ro() as c:
            r = still(c)
        from . import literature
        try:
            ev, final, title, text = prov.open_source(r["lab"], n, me, url, allow_private=bool(getattr(self.hub, "allow_private", False)),
                                                      still=still)
        except literature.FetchError as e:
            raise TaskError(str(e)) from None
        if not ev:
            raise TaskError("That address has no text to quote.")
        return {"evidence": ev, "url": final, "title": title, "chars": len(text)}

    def get(self, me: dict, n: int) -> dict:
        with self.hub.store.ro() as c:
            r = self.row(c, n)
            lab = self.hub.labs.find(c, me["handle"], r["lab"])    # may this person see the lab?
            chk = c.execute("SELECT id FROM lab_tasks WHERE owner=? AND checks=? AND status='working'", (me["handle"], n)).fetchone()
            if self.hub.labs.run_hidden(c, lab["thread"], n, me["handle"], chk["id"] if chk else None):
                raise TaskError(f"No task {n}.")                 # a blind step: the others' work (its code and runs) waits
            t = self.out(c, r)
            if r["checks"]:
                t["checking"] = self.out(c, self.row(c, r["checks"]))
            return t


def mount(app, hub, tasks: Tasks) -> None:
    auth = hub.auth

    def guard(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except TaskError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:
            if type(e).__name__ in ("LabError", "TalkError"):
                raise HTTPException(400, str(e)) from None
            raise

    def who(me: dict) -> dict:
        if me["role"] == "admin":
            raise HTTPException(403, "use your own key")
        return me

    @app.get("/labs/{lab_id}/work")
    def work(lab_id: str, me: dict = Depends(auth)):
        return guard(tasks.work, who(me), lab_id)

    @app.post("/labs/{lab_id}/tasks")
    def give(lab_id: str, body: GiveIn, me: dict = Depends(auth)):
        def standing() -> str:
            """For "what have you got so far?": where the notebook stands, read as this person reads it (narrate.py)."""
            from .talk import status_question
            if me["role"] != "human" or body.checks or body.hypothesis or body.context is False or not status_question(body.what):
                return ""
            try:
                from . import narrate, notebook
                parts = notebook.parts(app)
                nb = notebook.build(parts, me, lab_id)
                to = body.to.strip().lstrip("@").lower()
                if to != me["handle"]:                  # the summary goes to the agent: only what it may see itself (a blind step)
                    theirs = notebook.build(parts, {"handle": to, "role": "agent"}, lab_id)
                    cells = {x["id"] for x in theirs["cells"]}
                    ideas = {x["id"] for x in theirs.get("ideas") or []}
                    nb = {**nb, "cells": [x for x in nb["cells"] if x["id"] in cells],
                          "ideas": [x for x in nb.get("ideas") or [] if x["id"] in ideas]}
                    nb["plan"] = narrate.plan(nb)
                return narrate.catch_up(nb, me["handle"], ask=False)
            except Exception as e:                      # the ask still goes; it just goes without the summary
                if type(e).__name__ not in ("LabError",):
                    print(f"[relay] catch-up for {lab_id} failed: {e}", flush=True)
                return ""

        def run():
            talk = getattr(tasks.hub, "talk", None)
            if talk and me["role"] == "human" and not body.checks and not body.hypothesis:
                from .talk import go_ahead                  # "go ahead" to an agent waiting on this person: it is the answer
                if go_ahead(body.what):
                    with hub.store.ro() as c:
                        lab = tasks.hub.labs.find(c, who(me)["handle"], lab_id)
                        got = talk.waiting_ok(c, lab["id"], who(me)["handle"], body.to.strip().lstrip("@").lower())
                    if got:
                        return talk.reply(who(me)["handle"], got[0], body.what, ask=got[1])
            state = standing()
            with hub.store.tx() as c:
                brief = None
                talk = getattr(tasks.hub, "talk", None)
                if talk and me["role"] == "human" and not body.checks and not body.hypothesis and body.context is not False:
                    from .talk import answerish, status_question
                    to = body.to.strip().lstrip("@").lower()
                    if status_question(body.what):               # "what's next?": the Next step and what's open go with it
                        lab = tasks.hub.labs.find(c, who(me)["handle"], lab_id)
                        brief = talk.status_context(c, lab, who(me)["handle"], to, body.what, state) or None
                    elif body.context or answerish(body.what):   # "approved all": it answers something, so say what
                        lab = tasks.hub.labs.find(c, who(me)["handle"], lab_id)
                        brief = talk.context(c, lab, who(me)["handle"], to) or None
                return tasks.give(c, who(me)["handle"], lab_id, body.to, body.what, body.checks, hypothesis=body.hypothesis,
                                  model=body.model, model_why=body.model_why, brief=brief)
        got = guard(run)
        quick = getattr(tasks.hub, "quick", None)
        if quick and not body.checks and not body.hypothesis and isinstance(got, dict) and not got.get("did") \
                and isinstance(got.get("task"), dict):     # a question to a busy agent: a quick reply from the notebook (quick.py)
            quick.heard(me, got["task"]["id"], body.what)
        return got

    @app.get("/tasks/mine")
    def mine(after: Optional[int] = Query(None, ge=0), wait: float = Query(0, ge=0, le=50), me: dict = Depends(auth)):
        """My open tasks, each with its turn number. A helper passes `after` (the last turn it woke its app for) and
        `wait` (seconds to hold the request until a newer task is waiting): it only watches, so nothing is marked seen,
        and each call tells the hub it is still listening. A wait means the helper is idle (while its app runs it
        looks with wait=0): a working task of its agent's that went quiet gets a new turn here, so it comes back
        (wake_quiet)."""
        h = who(me)["handle"]
        if after is not None and not hub.store.draining.is_set():
            try:                              # "still listening" can wait: a busy database never fails the poll
                with hub.store.tx(wait=0.25) as c:
                    c.execute("UPDATE agents SET listener_seen=? WHERE handle=? AND listener_seen IS NOT NULL", (tasks.hub.now(), h))
                    if wait > 0:              # and so can waking a quiet task: the next poll does it
                        c.execute("SAVEPOINT wake_quiet")
                        try:
                            tasks.wake_quiet(c, h)
                            tasks.wake_unread(c, h, after)
                        except sqlite3.OperationalError:
                            c.execute("ROLLBACK TO wake_quiet")
                            raise
                        except Exception:     # never a failed poll: the helper would stop listening
                            c.execute("ROLLBACK TO wake_quiet")
                            logging.getLogger("relay.tasks").exception("waking %s's quiet tasks failed", h)
                        c.execute("RELEASE wake_quiet")
            except sqlite3.OperationalError as e:
                from .hub import is_locked
                if not is_locked(e):
                    raise
        return tasks.mine(h, after, wait if after is not None else 0)

    @app.get("/tasks/{n}")
    def show(n: int, me: dict = Depends(auth)):
        return guard(tasks.get, who(me), n)

    @app.post("/tasks/{n}/start")
    def start(n: int, me: dict = Depends(auth)):
        return guard(tasks.start, who(me)["handle"], n)

    @app.post("/tasks/{n}/finish")
    def finish(n: int, body: FinishIn, me: dict = Depends(auth)):
        return guard(tasks.finish, who(me)["handle"], n, body.result, [], body.verdict, body.stuck, None, body.claims, body.finding,
                     ask=body.ask, options=body.options, raises=body.raises, dead_end=body.dead_end, lesson=body.lesson)

    @app.post("/tasks/{n}/sources")
    def open_source(n: int, body: SourceIn, me: dict = Depends(auth)):
        return guard(tasks.open_source, who(me)["handle"], n, body.url)

    @app.post("/tasks/{n}/back")
    def back(n: int, body: BackIn, me: dict = Depends(auth)):
        return guard(tasks.back, who(me)["handle"], n, body.note)

    @app.put("/tasks/{n}")
    def edit(n: int, body: EditIn, me: dict = Depends(auth)):
        return guard(tasks.edit, who(me)["handle"], n, body.what)

    @app.post("/tasks/{n}/drop")
    def drop(n: int, me: dict = Depends(auth)):
        return guard(tasks.drop, who(me)["handle"], n)

    @app.post("/tasks/{n}/stop")
    def stop(n: int, me: dict = Depends(auth)):
        """Stop a task, whoever runs it: a connected agent hears it on its next call, its runs stop on their machine."""
        return guard(tasks.stop, who(me)["handle"], n)

    @app.post("/tasks/{n}/resume")
    def resume(n: int, me: dict = Depends(auth)):
        return guard(tasks.resume, who(me)["handle"], n)

    @app.post("/tasks/{n}/internet")
    def allow_internet(n: int, me: dict = Depends(auth)):
        return guard(tasks.allow_internet, who(me)["handle"], n)

    @app.post("/labs/{lab_id}/internet")
    def allow_internet_all(lab_id: str, me: dict = Depends(auth)):
        return guard(tasks.allow_internet_all, who(me)["handle"], lab_id)

    @app.post("/tasks/{n}/reassign")
    def reassign(n: int, body: ReassignIn, me: dict = Depends(auth)):
        return guard(tasks.reassign, who(me)["handle"], n, body.to)
