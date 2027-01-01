"""Narration: what each step of the work is for, and what came of it, in one plain line each.

A person watching agents work wants a colleague's running commentary ("first we get the audio and split it", "38 are
fine, 2 are mostly silence, swapping them"), with the code and its output underneath for when they want to look. This
module keeps those lines, and works out the rest from the record:

- an intent: the `say` an agent gives when it starts a piece of work (run_code, run_experiment, give_task,
  inspect_data), kept with the record it made;
- an outcome: the `say` on finish_task (the task's line), or narrate's line on the run it last made, kept whole (a
  short view cuts it at a sentence end, and the whole of it is one press away);
- when an agent gave none, a line worked out from the record itself ("Done in 1 min", "Failed: data/21070.wav isn't on
  the run machine (FileNotFoundError)"), so no step is ever left without words;
- the plan: the notebook's steps with the work in the current one (done, working, failed with why, waiting), taken
  from the records the notebook already holds, never a made-up checklist;
- the catch-up: where things stand, in a few lines, for the lead to answer "what have you got so far?" from.

Every line is the record's or the agent's own words: nothing here is written by a model.

    narration(lab, ref, by, say, outcome, said_at, outcome_at)    ref: task:N, code_run:N, ex_…, d<N>, live:N
"""
from __future__ import annotations

import math
import json
import re
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS narration(
  lab TEXT NOT NULL, ref TEXT NOT NULL, by TEXT NOT NULL, say TEXT, outcome TEXT, said_at REAL, outcome_at REAL,
  PRIMARY KEY(lab, ref));
"""
SAY_MAX = 200                 # characters in one line: what an agent is about to do (an outcome is kept whole)
OUTCOME_MAX = 2000            # characters in an outcome: kept whole up to this, past it cut at a sentence end, never mid-word
WHERE_MAX = 500               # characters in the lead's three lines: asked for under 400, kept whole up to this, never cut
SAY_TOOLS = ("run_code", "run_experiment", "give_task", "inspect_data")      # tools that start work: they take `say`
PLAN_ITEMS = 8                # items listed under the current step
SAY_DESCRIPTION = ("One short line to the person, before this runs: what you're doing for them and why, said to them as "
                   "\"you\", like a colleague at their desk (\"Checking your 40 clips are usable\"). No IDs, no jargon.")
OUTCOME_DESCRIPTION = ("How it went, said to the person as \"you\". Lead with the number in one short sentence (\"38 of your 40 "
                       "clips are fine.\"), then at most one more sentence on what it means or what's next (\"The other 2 are "
                       "mostly silence, so I'm swapping them.\"). No IDs.")
FINISH_SAY_DESCRIPTION = ("How this task went, said to the person as \"you\". Lead with the number or the finding in one short sentence "
                          "(\"I found 3 papers for you.\"), then at most one more (\"None tested a 1B model.\"). It heads your cell; "
                          "`result` sits under it.")
WHERE_DESCRIPTION = ("Lead only. Update the moon strip above the typing box after a meaningful change. Use three short lines, "
                     "under 400 characters total: 'Where we are: …', 'Who did what: …', and 'What happens next: …'. "
                     "Use a newline between lines. The notebook already shows its research question above them. Write in plain "
                     "English for someone joining now. Name the people or agents whose work mattered and explain why the next "
                     "step matters, who will take it, and whether it needs the person's decision.")
NARRATE_DESCRIPTION = ("Tell the person what the run or check you just did showed, said to them as \"you\": the number first, in one "
                       "short sentence, then at most one more (\"38 of your 40 clips are fine. The other 2 are mostly silence, so I'm "
                       "swapping them.\"). It's written under that step in the notebook, whole. "
                       "Use it after a run whose result matters; `of` names the run (code_run:N or ex_…) when it isn't your last one. "
                       "For a result, blocker, change of plan, or upcoming decision, record what changed in `say` so the lead "
                       "can use it. The lead publishes `where` from the recorded findings before advancing the plan or asking for a decision.")
RULE = ("Talk to the person, not about them: everything you write for them (say, narrate, your notes, questions and results) "
        "is addressed to them as \"you\", plainly, like a colleague at their desk. Never write about them in the third person, "
        "and never talk to other agents over their head. Narrate as you go: give `say` (one short line: \"Checking your 40 "
        "clips are usable\") when you run code, propose a run, inspect data or hand on a task; after a run that matters, tell "
        "them what it showed with narrate (\"38 of your clips are fine; 2 are mostly silence, so I'm swapping them\"); and give "
        "finish_task a `say` line too. No IDs, no jargon, no rhetorical questions. With autopilot off, a task you hand to "
        "another agent waits for the person's OK: say in its `say` why it's worth their OK. "
        "When you have a result, blocker, or proposed change that affects the plan, record it with `narrate` and tell the "
        "notebook lead in your handoff or task result, with the evidence. If you're the lead, read the team's updates and "
        "refresh `narrate.where` at the first plan and whenever a finding, blocker, decision, or next step changes. "
        "Use the three lines in the tool description. Say what remains uncertain and wait for approval where required. "
        "The notebook ends in a report the person can read and share: at its last step (or when they ask for the write-up), "
        "its lead writes it as report.md in finish_task's `files`. A title (# …), then in plain words: what we asked, what we "
        "found (each claim with its source or run), what held up under checks and what didn't, and what's next. Write it for "
        "someone who wasn't there; the person may ask for a paper or a page instead, and then that's its shape. "
        "Before writing it, propose what goes in with ask_person, Approve first among the options: each table (which runs or "
        "numbers it compares) and each chart (what it plots, from which run), and anything you'd leave out. A table for every "
        "comparison of numbers; a chart only where a trend or many arms read better as a picture, never for decoration. "
        "Make a chart with run_code, saving it as a .png under out/ (it becomes a lab file), and put it in report.md as "
        "![what it shows](its file name). If they add or drop something, do that.")


def _plain(text) -> str:
    t = " ".join(str(text or "").split()).replace("**", "").replace("`", "").strip()
    return re.sub(r"^#{1,6}\s+", "", t)


def line(text) -> Optional[str]:
    """One plain line: whitespace folded, markdown marks gone, cut at SAY_MAX."""
    t = _plain(text)
    if not t:
        return None
    return t if len(t) <= SAY_MAX else t[:SAY_MAX - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def whole(text) -> Optional[str]:
    """An outcome, kept whole: whitespace folded and markdown marks gone like a line, but not cut at SAY_MAX. Past
    OUTCOME_MAX it ends at a sentence end (sentences); a short view of it does the same, and the whole stays here."""
    t = _plain(text)
    return (t if len(t) <= OUTCOME_MAX else sentences(t, OUTCOME_MAX)) if t else None


def first_line(text) -> Optional[str]:
    for ln in str(text or "").splitlines():
        if ln.strip() and not ln.strip().startswith(("```", "---")):
            return line(ln)
    return None


def duration(sec) -> str:
    if sec is None:
        return ""
    sec = max(0.0, float(sec))
    if sec < 60:
        return f"{max(1, round(sec))} s"
    if sec < 3600:
        return f"{round(sec / 60)} min"
    return f"{sec / 3600:.1f} h"


TMP_PATH = re.compile(r"(?:/private)?/(?:tmp|var/folders/[^\s\"']+?/T|sandbox|workspace|work|root/run|home/[^\s/\"']+/run)/(?:[^\s\"':]*?/)?(?=(?:data|out)/)")
QUOTED = re.compile(r"['\"]([^'\"]{1,160})['\"]")
PLAIN = {                     # an exception, said plainly: {thing} is what it named
    "FileNotFoundError": "{thing} isn't on the run machine",
    "ModuleNotFoundError": "the package {thing} isn't installed",
    "ImportError": "a package didn't load",
    "MemoryError": "it ran out of memory",
    "KeyError": "{thing} wasn't in the data",
    "ZeroDivisionError": "it divided by zero",
    "PermissionError": "it wasn't allowed to open {thing}",
    "TimeoutError": "something it waited on timed out",
}


def cause(text: str, error: Optional[str] = None) -> Optional[str]:
    """Why a run failed, in one line: the last line of its traceback (or its error), said plainly when it's a common one,
    with the exception's name after it."""
    text = str(text or "")
    at = text.rfind("Traceback (most recent call last):")
    lines = [ln.strip() for ln in (text[at:] if at >= 0 else "").splitlines() if ln.strip()]
    last = lines[-1] if len(lines) > 1 else (str(error or "").strip().splitlines() or [""])[-1].strip()
    if not last:
        tail = [ln.strip() for ln in text.splitlines() if ln.strip()]
        last = tail[-1] if tail else ""
    last = TMP_PATH.sub("", last)
    if not last:
        return None
    m = re.match(r"^([A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt|Warning))\s*:?\s*(.*)$", last)
    if not m:
        return line(last)
    kind, msg = m.group(1).split(".")[-1], m.group(2).strip()
    q = QUOTED.findall(msg)
    thing = q[-1] if q else None
    if kind in PLAIN and ("{thing}" not in PLAIN[kind] or thing):
        return line(PLAIN[kind].format(thing=thing) + f" ({kind})")
    if thing and kind in ("OSError", "IsADirectoryError", "NotADirectoryError"):
        return line(f"{kind} {thing}")
    return line(f"{kind}: {msg}" if msg else kind)


# ---------------------------------------------------------------- the line each cell gets
def intent_of(x: dict) -> Optional[str]:
    """What the step was for, from the record, when the agent didn't say."""
    k = x["kind"]
    if k in ("task", "check"):
        if x.get("chore"):
            from .tasks import CHORES
            return line(f"Coordinating this step: {CHORES.get(x.get('purpose'), 'the work')}".rstrip(".") + ".")
        if k == "check":
            return line(f"Checking {x.get('of_by') or 'the'}'s work".replace("the's", "the") + (f": {first_line(x.get('what'))}" if x.get("what") else ""))
        return first_line(x.get("what"))
    if k == "run":
        top = next((ln.strip().lstrip("#").strip() for ln in str(x.get("code") or "").splitlines()
                    if ln.strip().startswith("#") and len(ln.strip()) > 3 and not ln.strip().startswith("#!")), None)
        return line(top) if top else "Ran code"
    if k == "experiment":
        title = x.get("title") if x.get("title") and x.get("title") != "Code cell" else None
        return line(("Pilot: " if x.get("pilot") else "") + (title or "Running code"))
    if k == "datacheck":
        return line(f"Checking {x.get('friendly') or x.get('name') or 'a file'}")
    return None


def open_asks(x: dict) -> list:
    """The questions a task has open for a person (ask_person, and show's choices), while it's still open."""
    if x.get("status") not in ("waiting", "working"):
        return []
    return [t for t in x.get("thread") or [] if t.get("kind") == "ask" and t.get("open") and not t.get("settled")]


# ---------------------------------------------------------------- a task that stopped: what happened, what to do, one button
LIMIT_RX = (("budget", re.compile(r"spending limit \(\$(\d+(?:\.\d+)?)\)")), ("night", re.compile(r"overnight run reached its AI budget|night's AI budget")),
            ("cloud", re.compile(r"(\d+) minutes of cloud time|cloud time limit")), ("credit", re.compile(r"out of credit or over its limit")))


def limit_of(result) -> Optional[str]:
    """Which limit a stuck task stopped at (the notebook's budget, tonight's, its cloud time, the provider's credit), if any."""
    for kind, rx in LIMIT_RX:
        if rx.search(str(result or "")):
            return kind
    return None


def dollars(v) -> str:
    v = float(v or 0)
    return f"${v:.0f}" if abs(v - round(v)) < 0.005 else f"${v:.2f}"


def stuck_card(x: dict, lab: Optional[dict] = None) -> Optional[dict]:
    """A stuck task in the same three parts every time: one sentence on what happened, one on what to do, and the
    action for the one primary button (and a second where it applies). State paused (amber) when it stopped at a limit,
    else fail (red). Actions, drawn by the app: retry (Try again), raise (raise the budget, then try again), budget
    (Change budget), keys (Fix it in Keys), reply (Reply), assign (reply with instructions), cloud (raise the cloud time,
    then try again), split (do it in smaller steps), net (Let it download: one run of the task may use the internet)."""
    if x.get("kind") not in ("task", "check") or x.get("status") != "stuck":
        return None
    need = x.get("stuck_ask")
    if isinstance(need, str):
        try:
            need = json.loads(need)
        except ValueError:
            need = None
    res0 = str(x.get("result") or "")
    # its app can't use the tool the data gate needs (a helper on someone's computer has no inspect_data): no answer of
    # the person's changes that, so this comes before its own question, and the way out is an agent that has the tool
    if "inspect_data" in res0 and re.search(r"blocks?|can't|cannot|couldn't|unavailable|disabled", res0, re.I) and not re.search(r"\bopened\b[^.]{0,60}inspect_data", res0):
        return {"state": "fail", "what": "Stuck: this checker can't open the data.",
                "todo": "Give it to a checker whose runtime has inspect_data enabled.",
                "action": "assign", "alt": None, "tool": "inspect_data",
                "prompt": "Use inspect_data to open the data this task needs, then finish the task. If you still can't access it, explain why."}
    # asked and answered, and stuck again: another try won't change it (each answer only sent it back to the same agent)
    tries = sum(1 for t in x.get("thread") or [] if t.get("effect") == "try again")
    if tries >= 2:
        why = line(need["ask"]) if need and need.get("ask") else first_line(res0) or "it stopped again"
        why = re.sub(r"\s*Try again\b.*$", "", why).strip() or "it stopped again"   # the card says another try won't help
        return {"state": "need", "what": f"Stuck again after {tries} tries: {why}", "todo": "Another try won't change it. Give it to another agent, or drop it.",
                "action": "give", "alt": "reply", "prompt": "The last agent kept stopping on this. Pick up from its notes and finish it another way."}
    if need and need.get("ask") and need.get("options"):   # it said what it needs: its question, and its answers as buttons
        return {"state": "need", "what": line(need["ask"]), "todo": None, "action": "answer", "alt": None,
                "ask": need["ask"], "options": need["options"][:3]}
    lab, res = lab or {}, str(x.get("result") or "")
    th = x.get("thread") or []
    last = max((i for i, t in enumerate(th) if str(t.get("effect") or "").startswith("handto:") and t.get("kind") == "fallback"), default=-1)
    if last >= 0 and not any(t.get("effect") == "try again" for t in th[last + 1:]):
        to, _, cause = th[last]["effect"].split(":", 1)[1].partition(":")
        if cause == "steps+":                  # it used all its steps, and got somewhere: carrying on is the first way out
            return {"state": "fail", "what": line(first_line(res) or "It used all its steps without finishing."),
                    "todo": f"It got somewhere: try again and it carries on, or give it to {to}.", "action": "retry", "alt": "handto", "to": to,
                    "prompt": "The last agent used all its steps on this without finishing. Pick up from its notes and finish it."}
        if cause == "steps":                   # it used all its steps without finishing; another agent here can take it (hosted._tired)
            return {"state": "fail", "what": line(first_line(res) or "It used all its steps without finishing."),
                    "todo": f"{to} can take it from here.", "action": "handto", "alt": "retry", "to": to,
                    "prompt": "The last agent used all its steps on this without finishing. Pick up from its notes and finish it."}
        # its model provider failed; another agent here runs on one that works (hosted._down)
        return {"state": "paused" if limit_of(res) == "credit" else "fail", "what": line(first_line(res) or "Its model provider failed."),
                "todo": f"{to} can take it on another provider.", "action": "handto", "alt": "retry", "to": to,
                "prompt": "Its model provider stopped answering. Pick up from its notes and finish it."}
    kind = limit_of(res)
    if kind == "budget":
        was = float(LIMIT_RX[0][1].search(res).group(1))
        budget, spent = lab.get("budget"), float(lab.get("spent") or 0)
        what = f"Paused: this notebook spent its {dollars(was)} budget."
        if budget is not None and float(budget) > spent + 0.005:
            return {"state": "paused", "what": what, "todo": f"The budget is now {dollars(budget)}, so {dollars(float(budget) - spent)} is left.",
                    "action": "keep", "alt": None, "limit": "budget"}
        return {"state": "paused", "what": what, "todo": f"{dollars(spent)} of {dollars(budget or was)} is spent: add to the budget and it carries on.",
                "action": "keep", "alt": None, "limit": "budget"}
    if kind == "night":
        return {"state": "paused", "what": "Paused: tonight's overnight run spent its AI budget.",
                "todo": "Try again now, on the notebook's own budget, or leave it for the morning.", "action": "retry", "alt": None}
    if kind == "cloud":
        limit, used = lab.get("cloud_limit"), round(float(lab.get("cloud_seconds") or 0) / 60)
        what = "Paused: this notebook used its cloud time" + (f" ({limit} minutes)." if limit else ".")
        if limit and limit > used:
            return {"state": "paused", "what": what, "todo": f"The limit is now {limit} minutes, so {limit - used} are left.", "action": "keep", "alt": None, "limit": "cloud_limit"}
        return {"state": "paused", "what": what, "todo": "Add cloud minutes and it carries on.", "action": "keep", "alt": None, "limit": "cloud_limit"}
    if kind == "credit":
        m = re.search(r"Check billing at (\S+?)[,.]?(?:\s|$)", res)
        return {"state": "paused", "what": "Paused: the model provider's account is out of credit.",
                "todo": f"Add credit{' at ' + m.group(1) if m else ''}, then try again.", "action": "retry", "alt": None}
    m = re.search(r"has no (.+?) key in Keys", res)
    if m:
        return {"state": "fail", "what": f"Stopped: there's no {m.group(1)} key in Keys.", "todo": "Add one in Keys, then try again.", "action": "keys", "alt": "retry"}
    m = re.search(r"^(.+?) didn't accept .+?'s key", res)
    if m:
        return {"state": "fail", "what": f"Stopped: {m.group(1)} didn't accept the key.", "todo": "Replace it in Keys, then try again.", "action": "keys", "alt": "retry"}
    if res.startswith("Stopped before it finished"):
        return {"state": "fail", "what": "Stopped before it finished.", "todo": "Try again, or give it to another agent.", "action": "retry", "alt": "reply"}
    m = re.search(r"made the same call (\d+) times", res)
    if m:
        return {"state": "fail", "what": f"Stopped: it made the same call {m.group(1)} times in a row.", "todo": "Try again with a hint, or give it to another agent.",
                "action": "reply", "alt": "retry"}
    m = re.search(r"ran past its (\d+)-minute time limit (\d+) times", res)
    if m:                                     # the helper's wake ran out of time again and again (cli._timed_out)
        return {"state": "fail", "what": f"Stopped: it ran out of time {m.group(2)} times in a row ({m.group(1)} minutes each).",
                "todo": "The task is too big for one go. Have it done in smaller steps, or give it to another agent.",
                "action": "split", "alt": "give",
                "prompt": "The last agent kept running out of time on this. Pick up from its notes and finish it in smaller steps."}
    m = re.search(r"Stopped after (\d+) steps", res)
    if m:
        return {"state": "fail", "what": f"Stopped: {m.group(1)} steps without finishing.", "todo": "Try again with a hint, or split the task.", "action": "reply", "alt": "retry"}
    if re.search(r"declined this task", res):
        return {"state": "fail", "what": line(first_line(res)), "todo": "Reword it, or give it to another agent.", "action": "reply", "alt": None}
    if res.startswith("BouncingMoon hit an error running this"):    # the hub's own failure (hosted.py), not the agent's report
        return {"state": "fail", "what": "Failed: BouncingMoon hit an error running this.", "todo": "Try again. If it fails again, give it to another agent.",
                "action": "retry", "alt": "give", "prompt": "The last agent hit an error on this. Pick up from its notes and finish it."}
    if re.search(r"couldn't run|couldn't switch models|API said", res):
        return {"state": "fail", "what": line("Failed: " + (first_line(res) or "it couldn't run")), "todo": "Try again; if it keeps happening, tell the notebook's head.",
                "action": "retry", "alt": None}
    if NET_RX.search(res):                    # what it needs is online and runs can't reach it: trying again changes nothing
        return {"state": "fail", "what": line("Stuck: " + (first_line(res) or "what it needs is online")), "todo": "Runs have no internet. Let one run download it.",
                "action": "net", "alt": "reply"}
    m = PICK_RX.search(res[:1200])
    if m:                                     # it stopped on a choice it already made a pick for: that pick is one tap
        pick = re.split(r"[.,;:](?:\s|$)", m.group(1))[0]     # a sentence ends the name; "v1.2" stays whole
        return {"state": "need", "what": line(first_line(res) or f"It recommends {pick}."), "todo": f"Go with {pick}, or reply with another choice.",
                "action": "pick", "alt": "reply", "pick": pick}
    if ("audio" in res.lower() and "measurement" in res.lower()
            and ("verdict" in res.lower() or "combined audio check" in res.lower())
            and re.search(r"blocks?|requires?", res, re.I)):
        return {"state": "fail", "what": "Stuck: Relay needs an opened data-check record, not just measurements.",
                "todo": "Ask it to open the original combined audio with inspect_data, then give the verdict.",
                "action": "inspect", "alt": None,
                "prompt": "Use inspect_data on the original combined audio to create the data-check record, then submit the verdict. Saved measurements alone don't count."}
    # it stopped with a report and no question (often a result, not a blocker): what it said, whole sentences, and one
    # tap to let it take the next step itself; Reply to steer it is second
    return {"state": "need", "what": sentences(res) or "It stopped without saying why.", "todo": "It didn't ask you anything.",
            "action": "carry", "alt": "reply"}


def sentences(text, n: int = 160) -> Optional[str]:
    """The first whole sentences of text that fit in n characters, never cut mid-word (one long sentence ends in …)."""
    t = " ".join(str(text or "").replace("**", "").replace("`", "").split())
    t = re.sub(r"^#{1,6}\s+", "", t)
    t = re.sub(r"(?:^|\s)[-•*]\s+(?=\S)", " ", t).strip()     # list marks: their items read as sentences
    if not t:
        return None
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"“(])", t)
    out = ""
    for s in parts:
        if len(out) + len(s) + (1 if out else 0) > n:
            break
        out = f"{out} {s}" if out else s
    if out:
        return out
    return t[:n - 1].rsplit(" ", 1)[0].rstrip(",;:-–") + "…"


# "I recommend FSD50K because…": a named thing (capitalised, or with a digit) it picked, up to four words
PICK_RX = re.compile(r"\b(?i:I(?:'d| would)? recommend|I suggest|I'd go with|my (?:pick|recommendation) is|recommended)\s*:?\s+(?i:using\s+|we use\s+|going with\s+)?(?i:the\s+)?"
                     r"([A-Z0-9][\w\-.+/]*(?:\s+[A-Z0-9][\w\-.+/]*){0,3})")


def approved_card(x: dict, card: Optional[dict]) -> Optional[dict]:
    """A task that stopped after a person explicitly approved what it asked to do ("Approve switching to …?" answered
    Approve), with nothing said since: "Reply with what it needs" doesn't fit, it has what it needs. Go ahead sends it
    back with the question and the answer quoted (the app's reply); Reply stays the second choice. Only the plain
    stuck card, only a task (a check's reply is routed elsewhere), only a person's answer (not autopilot's, not a model
    proposal), and only when the latest answer on the task is that approval."""
    if not card or card.get("action") not in ("reply", "carry") or x.get("kind") != "task":
        return card
    from .talk import go_ahead
    th, done = x.get("thread") or [], x.get("finished") or 0
    answers = [y for y in th if y.get("kind") == "answer"]
    if not answers:
        return card
    a = answers[-1]                                   # the latest decision stands
    q = next((y for y in th if y.get("kind") == "ask" and y.get("answer") == a.get("id")), None)
    said = (a.get("text") or "").strip()
    if (not q or q.get("proposal") or a.get("by") in (None, "relay") or (a.get("at") or 0) > done
            or not (re.match(r"approve", said, re.I) or (go_ahead(said) and re.match(r"\s*approve", q.get("text") or "", re.I)))):
        return card
    if any(y.get("kind") == "note" and (y.get("id") or 0) > (a.get("id") or 0)
           and not re.match(r"(file|import):", y.get("effect") or "") for y in th):
        return card                                   # something said since: that comes first
    return {**card, "todo": "You approved its plan. It hasn't done it yet.", "action": "ahead", "alt": "reply",
            "approved": " ".join((q.get("text") or "").split())[:600], "answer": said[:300], "approver": a.get("by")}


def run_card(x: dict) -> Optional[dict]:
    """A task "stuck" only on its own run (tasks.on_run): no Try again, which would start the same work twice. While
    the run goes, amber, and the run is one tap away; once it ended, grey: the result went on as a new task."""
    r = x.get("on_run") if x.get("kind") in ("task", "check") and x.get("status") == "stuck" else None
    if not r:
        return None
    who = x.get("by") or "Its agent"
    if r["next"]:
        return {"state": "plain", "what": f"Its run “{line(r['title'])}” ended.", "todo": f"{who} reads the result in task {r['next']}.",
                "action": "next", "alt": None, "run": r["run"], "next": r["next"]}
    if r["status"] == "proposed":
        return {"state": "need", "what": f"Waiting for its run “{line(r['title'])}”.", "todo": "The run waits for your OK.",
                "action": "run", "alt": None, "run": r["run"]}
    return {"state": "work", "what": f"Waiting for its run “{line(r['title'])}”.", "todo": f"{who} reads the result when it ends.",
            "action": "run", "alt": None, "run": r["run"]}


NET_RX = re.compile(r"no internet|without internet|internet[- ]enabled|need(?:s)? the internet|can't reach the lab|over the 50 ?MB|"
                    r"50 ?MB (?:fetch |file )?limit|name resolution|URLError|urlopen error|network is unreachable|too (?:big|large) to fetch", re.I)


def blocked(nb: dict, head: bool = True) -> Optional[dict]:
    """The notebook is held at a limit (its budget or its cloud minutes): the way out, already worked out from real
    numbers, to lead with. `to` is the limit to set: what's spent so far plus what the planned work still needs (each
    waiting or running run's model cap, less what it has used; each paused task about what its agent's tasks cost),
    rounded up to whole dollars (or minutes); `headline` is the one button ("Add $5 and keep going"), `detail` the small
    line under it, from the record ("claude-researcher used $4.55 thinking, runs used $0.25"), `tasks` the paused work
    that carries on when it's pressed. head: the reader is the notebook's head, the one who sees where the money went
    (Narration.spend); anyone else gets the totals only."""
    lab, cells = nb["lab"], nb["cells"]
    paused = {"budget": [], "cloud_limit": []}
    for x in cells:
        card = (x.get("narration") or {}).get("stuck") or {}
        if card.get("action") == "keep":
            paused[card["limit"]].append(x)
    budget, spent = lab.get("budget"), float(lab.get("spent") or 0)
    at_budget = budget is not None and spent >= float(budget) - 0.005
    if budget is not None and (paused["budget"] or at_budget):
        tasks = [x for x in cells if x["kind"] in ("task", "check")]
        thinking = {}
        for x in tasks:
            if x.get("cost"):
                thinking[x["by"]] = thinking.get(x["by"], 0) + float(x["cost"])
        runs_used = max(0.0, spent - sum(thinking.values()))
        ahead_runs = [x for x in cells if x["kind"] == "experiment" and x.get("status") in ("proposed", "approved", "running") and x.get("models")]
        run_need = sum(max(0.0, float(x["model_cap"] if x.get("model_cap") is not None else 2) - float((x.get("model_calls") or {}).get("cost") or 0)) for x in ahead_runs)
        done_cost = sorted(float(x["cost"]) for x in tasks if x.get("status") == "done" and x.get("cost"))
        per_task = done_cost[len(done_cost) // 2] if done_cost else max([float(x.get("cost") or 0) for x in paused["budget"]] + [0.5])
        task_need = per_task * len(paused["budget"])
        need = run_need + task_need
        to = max(math.ceil(spent + need + 0.01), math.floor(float(budget)) + 1)
        if float(budget) >= spent + need - 0.005:      # raised since: enough is left, it only has to carry on
            to = float(budget)
        add = to - float(budget)
        names = [f"“{x['title']}”" for x in ahead_runs[:2]] + (["the paused task" + ("s" if len(paused["budget"]) > 1 else "")] if paused["budget"] else [])
        who = [f"{h} used {dollars(v)} thinking" for h, v in sorted(thinking.items(), key=lambda kv: -kv[1])[:3]] if head else []
        if head and runs_used >= 0.005:
            who.append(f"runs used {dollars(runs_used)}")
        detail = (f"{', '.join(names[:-1]) + ' and ' + names[-1] if len(names) > 1 else names[0]} {'needs' if len(names) == 1 and not names[0].endswith('tasks') else 'need'} "
                  f"about {dollars(need)} more. " if names else "") + (f"{', '.join(who)}." if who else f"{dollars(spent)} of {dollars(budget)} is spent.")
        return {"limit": "budget", "was": budget, "to": to, "add": add, "headline": f"Add {dollars(add)} and keep going" if add > 0 else "Keep going",
                "detail": line(detail[0].upper() + detail[1:]) if detail else None, "done": f"Budget {dollars(to)} · continuing",
                "tasks": [x["id"] for x in paused["budget"]], "spent": spent}
    limit = lab.get("cloud_limit")
    if limit is not None and paused["cloud_limit"]:
        used = math.ceil(float(lab.get("cloud_seconds") or 0) / 60)
        ahead = [x for x in cells if x["kind"] == "experiment" and x.get("status") in ("proposed", "approved", "running")]
        need = sum(int(x.get("minutes") or 10) for x in ahead) or 10 * len(paused["cloud_limit"])
        to = max(used + need, int(limit) + 1) if used >= int(limit) else int(limit)
        add = to - int(limit)
        return {"limit": "cloud_limit", "was": limit, "to": to, "add": add, "headline": f"Add {add} minutes and keep going" if add > 0 else "Keep going",
                "detail": f"The planned runs need about {need} minutes. {used} of {limit} are used.", "done": f"Cloud time {to} min · continuing",
                "tasks": [x["id"] for x in paused["cloud_limit"]], "spent": used}
    return None


def state_of(x: dict) -> str:
    """The colour meaning of a step (docs/colour.md): need (waits on a person), work (running now), paused (stopped at a
    limit), ok (done and held up), fail (failed, or didn't hold), plain (anything else)."""
    k, st = x["kind"], x.get("status")
    if k in ("task", "check"):
        if x.get("asking") or (x.get("closing_ask") and not x["closing_ask"].get("settled")) or open_asks(x) or x.get("hold"):
            return "need"
        if st == "working":
            return "work"
        if st == "stopped":                       # a person stopped it: grey, it waits for nothing until they pick what's next
            return "paused"
        if st == "stuck":
            card = stuck_card(x) or {}
            return card.get("state") or ("paused" if limit_of(x.get("result")) else "fail")
        if st == "done":
            return "fail" if k == "check" and x.get("verdict") == "fails" else "ok"
        return "plain"
    if k == "run":
        if x.get("rerun") and x["rerun"].get("status") == "running":
            return "work"
        return "ok" if x.get("exit_code") == 0 else "fail"
    if k == "experiment":
        return {"proposed": "need", "approved": "work", "running": "work", "done": "ok" if x.get("exit_code") in (0, None) else "fail",
                "failed": "fail", "timed_out": "fail"}.get(st, "plain")
    if k == "datacheck":
        return "fail" if x.get("check") == "error" else "ok"
    return "plain"


QUIET = 120                    # seconds without output before a running run says it is quiet


def progress(x: dict) -> Optional[str]:
    """A run going now, in real numbers only: "Pilot running · 1 min · 3 model calls · $0.04 of $2.00"."""
    if x["kind"] != "experiment" or x.get("status") not in ("approved", "running"):
        return None
    if x["status"] == "approved":
        return "Queued for the machine"
    bits = [("Pilot running" if x.get("pilot") else "Running")]
    if x.get("seconds") is not None:
        bits.append(duration(x["seconds"]) + (f" of {x['minutes']} min" if x.get("minutes") else ""))
    if (x.get("quiet") or 0) >= QUIET:            # nothing printed for a while: it may work without printing, or be stuck
        bits.append(f"quiet for {duration(x['quiet'])}")
    mc = x.get("model_calls")
    if mc:
        bits.append(f"{mc['calls']} model call{'s' if mc['calls'] != 1 else ''}" + (f" · ${mc['cost']:.2f} of ${float(x['model_cap'] if x.get('model_cap') is not None else 2):.2f}" if x.get("models") else ""))
    return " · ".join(bits)


def fallback(x: dict) -> Optional[str]:
    """How a step went, from its record, when the agent didn't say. Never empty for a step that has run or is running."""
    k, st = x["kind"], x.get("status")
    if k in ("task", "check"):
        if st == "done":
            summary = first_line(x.get("result"))
            if k == "check":
                from .tasks import VERDICT_WORDS
                v = VERDICT_WORDS.get(x.get("verdict") or "")
                return line(f"It {v}" + (f": {summary}" if summary else ".")) if v else summary or "Checked."
            return summary or (f"Done in {duration(x['seconds'])}" if x.get("seconds") is not None else "Done")
        if st == "stuck":
            return line("Stuck: " + (first_line(x.get("result")) or "it says why below"))
        if st == "stopped":
            return line(f"Stopped by {x.get('stopped_by') or 'a person'}. What it wrote so far is kept.")
        if st == "working":
            if x.get("asking"):
                return line(f"Waiting for {x['asking'].get('to')}'s answer")
            return line(x.get("doing") or "Working")
        if x.get("hold"):
            return "Waits for your OK to start"
        return line(x.get("doing")) if x.get("doing") == "Paused" else "Waiting to start"
    if k == "run":
        rr = x.get("rerun") or {}
        if rr.get("status") == "failed" and rr.get("machine") == "gone":    # folded, the cell still says why its button changed
            return "Its machine image is gone: it can run again on a rebuilt machine"
        if x.get("exit_code") == 0:
            done = f"Done in {duration(x.get('seconds'))}" if x.get("seconds") is not None else "Done"
            if rr.get("status") == "done":
                on = " on a rebuilt machine" if rr.get("machine") == "rebuilt" else ""
                return done + f" · ran again{on}: " + ("the same output" if rr.get("same") else "the output differs")
            return done
        return line("Failed: " + (cause(x.get("stderr") or "", None) or cause(x.get("stdout") or "") or f"exit code {x.get('exit_code')}"))
    if k == "experiment":
        if st == "proposed":
            return "Waits for an OK to run"
        if st in ("approved", "running"):
            return progress(x)
        if st == "done":
            if x.get("exit_code") not in (0, None):
                return line("Failed: " + (cause(x.get("log") or "", x.get("error")) or f"exit code {x.get('exit_code')}"))
            return f"Done in {duration(x.get('seconds'))}" if x.get("seconds") is not None else "Done"
        if st == "timed_out":
            return line(f"Stopped at its {x.get('minutes')}-minute limit" if x.get("minutes") else "Stopped at its time limit")
        if st == "failed":
            return line("Failed: " + (cause(x.get("log") or "", x.get("error")) or "it says why below"))
        if st == "stopped":
            return "Stopped" + (f" after {duration(x['seconds'])}" if x.get("seconds") else " before it ran")
        if st == "declined":
            return "Declined: it didn't run"
        return None
    if k == "datacheck":
        if x.get("check") == "error":
            return "Couldn't be read"
        warn = next((ln for ln in str(x.get("words") or "").splitlines() if ln.startswith("Watch out")), None)
        return line(warn) if warn else "Looks fine"
    return None


HELD_STOPPED = "Held: everything is stopped"


def attach(cells: list, said: dict, lab: Optional[dict] = None) -> None:
    """Give every step-like cell (and each earlier version of a code cell) its `narration`: intent, outcome, whether
    the agent gave each (and who said a given intent, when not the cell's own agent: a task's giver), its state,
    progress while it runs, and what happens next when it failed."""
    def ref_of(x):
        return {"task": lambda: f"task:{x['task']}", "check": lambda: f"task:{x['task']}", "run": lambda: x["ref"],
                "experiment": lambda: x["ref"], "datacheck": lambda: x["id"]}.get(x["kind"], lambda: None)()
    code = []
    for x in cells:
        for v in [x, *(x.get("versions") or [])]:
            if v["kind"] in ("run", "experiment"):
                code.append(v)
    code.sort(key=lambda v: v.get("time") or 0)
    tasks = {x["task"]: x for x in cells if x["kind"] in ("task", "check")}
    near = {}                                     # what may come after a run: by the run it replaces or varies, and by task
    for i, w in enumerate(code):
        for key in (("ref", w.get("replaces")), ("ref", w.get("from_run")), ("task", w.get("task"))):
            if key[1] is not None:
                near.setdefault(key, []).append(i)
    for x in cells:
        for v in [x, *(x.get("versions") or [])]:
            ref = ref_of(v)
            if not ref:
                continue
            s = said.get(ref) or {}
            given_i, given_o = line(s.get("say")), whole(s.get("outcome"))
            st = state_of(v)
            out = given_o
            if v["kind"] == "experiment" and v.get("status") in ("approved", "running", "proposed"):
                out = None                        # an outcome line is for a step that ended: while it runs, its progress
            if v["kind"] in ("task", "check") and v.get("status") not in ("done", "stuck"):
                out = given_o if v.get("status") == "working" and given_o and not v.get("asking") else None
            elif v["kind"] in ("task", "check") and given_o and (s.get("outcome_at") or 0) < (v.get("finished") or 0):
                out = None                        # a line from while it worked, even a moment before: its finish says how it ended
            n = {"intent": given_i or intent_of(v), "intent_given": bool(given_i), "outcome": out or fallback(v),
                 "outcome_given": bool(out), "state": st, "progress": progress(v), "next": None}
            if given_i and s.get("by") and s["by"] != v.get("by"):
                n["intent_by"] = s["by"]          # someone else said it (a task's giver): only then, as thousands of cells ride in the list read
            if st == "fail" and v["kind"] in ("run", "experiment"):
                n["next"] = next_after(v, code, said, tasks, near)
            card = run_card(v) or approved_card(v, stuck_card(v, lab))
            if card:                              # stopped: what happened, what to do (its own words stay under Show work)
                n.update(state=card["state"], outcome=card["what"], outcome_given=False, next=card["todo"], stuck=card)
            if v["kind"] in ("task", "check") and v.get("hold") and lab and lab.get("paused"):
                n.update(state="plain", outcome=HELD_STOPPED, outcome_given=False)      # nothing to do but Resume: grey, not "needs you"
            v["narration"] = n


def attach_live(cells: list, said: dict, parents: dict) -> None:
    """Latest words from each working task's owner, including narration kept before live lines existed."""
    tasks = {x["task"]: x for x in cells if x["kind"] in ("task", "check") and x["status"] == "working"}

    def take(task, ref):
        x, s = tasks.get(task), said.get(ref)
        if not x or not s or s["by"] != x["by"]:
            return
        for words, when in (("say", "said_at"), ("outcome", "outcome_at")):
            at = s[when] or 0
            if s[words] and at >= (x.get("finished") or x["time"]) and at >= (x.get("live") or {}).get("at", 0):
                x["live"] = {"text": s[words], "at": at}

    for x in cells:
        for v in [x, *x.get("versions", [])]:
            task, kind = v.get("task"), v["kind"]
            if kind in ("task", "check"):
                take(task, f"task:{task}")
                take(parents.get(task), f"task:{task}")
            elif kind in ("run", "experiment", "datacheck"):
                take(task, v.get("ref", v["id"]))
    for task, x in tasks.items():
        take(task, f"live:{task}")
        x.setdefault("live", None)


def next_after(v: dict, code: list, said: dict, tasks: dict, near: Optional[dict] = None) -> Optional[str]:
    """What happens after a failed run, when something is queued: a newer version or a later run of the same task (its
    own words when it gave them), or the task's agent still on it. near: attach's index of `code` (by the run each
    replaces or varies, and by task), so a notebook with thousands of runs doesn't read all of them for each failure."""
    if near is None:
        idx = range(len(code))
    else:
        idx = sorted(set(near.get(("ref", v["ref"]), [])) | set(near.get(("task", v.get("task")), []) if v.get("task") is not None else ()))
    later = [w for w in (code[i] for i in idx) if w is not v and (w.get("time") or 0) >= (v.get("time") or 0)
             and (w.get("replaces") == v["ref"] or w.get("from_run") == v["ref"] or (v.get("task") is not None and w.get("task") == v.get("task")))]
    if later:
        w = later[0]
        s = line((said.get(w["ref"]) or {}).get("say")) or intent_of(w)
        going = w["kind"] == "run" or w.get("status") in ("proposed", "approved", "running", "done")
        if going:
            again = w.get("replaces") == v["ref"]
            return line(("Trying again: " if again else "Next: ") + (s[0].lower() + s[1:] if s and s[:2] != s[:2].upper() else s or "another run"))
    t = tasks.get(v.get("task"))
    if t and t.get("status") == "working":
        return line(f"{t['by']} is still on it" + (f": {t['doing'][0].lower() + t['doing'][1:]}" if t.get("doing") else ""))
    return None


# ---------------------------------------------------------------- the plan: the notebook's steps, with the work in this one
def _item(x: dict, label: dict) -> dict:
    n = x.get("narration") or {}
    words = n.get("intent") or x.get("title") or x.get("what") or ""
    why = None
    if n.get("state") in ("fail", "paused"):
        why = n.get("outcome")
    elif n.get("state") == "work":
        why = n.get("progress") or (n.get("outcome") if x["kind"] in ("task", "check") else None)
    waits = None
    if x.get("hold"):
        why = HELD_STOPPED if n.get("outcome") == HELD_STOPPED else "waits for your OK to start"
    if n.get("state") == "need" and x["kind"] in ("task", "check"):
        q = (open_asks(x) or [None])[-1]
        waits = (x.get("asking") or {}).get("to") or (q or {}).get("to")
        if q:
            why = line(q.get("text"))
    # why: an outcome is kept whole now (whole), so the plan's row keeps it to its first sentences
    return {"cell": x["id"], "kind": x["kind"], "by": x.get("by"), "text": line(words) or "", "state": n.get("state") or "plain",
            "why": sentences(why, SAY_MAX) if why else why, "next": n.get("next"), "waits_on": waits, "time": x.get("time") or 0}


def plan(nb: dict) -> dict:
    """The notebook's steps, each done, current or next, and under the current one the real work in it: each task, run,
    data check (grouped per task) and idea, with its state and, for a failure, why and what's next."""
    lab, cells = nb["lab"], nb["cells"]
    steps, at = lab.get("steps") or [], lab.get("step") or 0
    labels = nb.get("labels") or {}
    items, checks = [], {}
    for x in cells:
        if x.get("step") != at or x.get("chore") or x["kind"] not in ("task", "check", "run", "experiment", "datacheck"):
            continue
        if x["kind"] == "datacheck":              # forty clips checked in one go are one step of the work
            key = (x.get("task"), x.get("by"))
            g = checks.get(key)
            if not g:
                g = checks[key] = _item(x, labels)
                g.update(n=0, bad=0)
                items.append(g)
            g["n"] += 1
            g["bad"] += (x.get("narration") or {}).get("state") == "fail" or "Watch out" in str(x.get("words") or "")
            continue
        items.append(_item(x, labels))
    for g in checks.values():
        g["text"] = line((g["text"] if g["n"] == 1 else f"Checked {g['n']} files")) or ""
        if g["n"] > 1:
            g["why"] = f"{g['bad']} to look at" if g["bad"] else "all look fine"
        g.pop("n"), g.pop("bad")
    for x in nb.get("ideas") or []:
        if x.get("status") == "withdrawn":
            continue
        st = {"survived": "ok", "falsified": "fail", "testing": "work", "inconclusive": "plain"}.get(x.get("status"), "plain")
        code = (x.get("gates") or {}).get("code") or {}
        if code.get("why") == "wrong_way" and st != "fail":
            st = "fail"
        why = {"survived": "held up", "falsified": "didn't hold", "inconclusive": "not settled", "testing": "being tested",
               "untested": "no test run yet" if x.get("test") else "no locked test yet"}.get(x.get("status"))
        if x.get("not_tested") and x.get("status") == "inconclusive":     # stopped before any result (hypotheses.not_tested)
            why = "not tested yet"
        items.append({"cell": x["id"], "kind": "idea", "by": x.get("by"), "text": line(f"{x.get('label')}: {x.get('text')}") or "",
                      "state": st, "why": "didn't hold" if code.get("why") == "wrong_way" else why, "next": None, "waits_on": None,
                      "time": x.get("created") or 0})
    rank = {"need": 0, "work": 1, "paused": 2, "fail": 2, "plain": 3, "ok": 4}
    shown = sorted(items, key=lambda i: (rank.get(i["state"], 5), -i["time"]))[:PLAN_ITEMS]
    shown.sort(key=lambda i: i["time"])
    out = []
    for i, s in enumerate(steps):
        here = i == at
        row = {"n": i + 1, "name": s.get("name"), "state": "done" if i < at else "current" if here else "next"}
        if i < at:
            done = [x for x in cells if x.get("step") == i and x["kind"] in ("task", "experiment", "run") and not x.get("chore")]
            row["count"] = len(done)
        if here:
            row["items"] = shown
            row["more"] = max(0, len(items) - len(shown))
        out.append(row)
    return {"steps": out, "at": at, "counts": {k: sum(1 for i in items if i["state"] == k) for k in rank}}


# ---------------------------------------------------------------- the catch-up: where things stand, for the lead
def catch_up(nb: dict, viewer: str, ask: bool = True) -> str:
    """What the notebook knows, what failed, what's moving and what needs the person, in short lines from its records:
    the lead answers "what have you got so far?" from this, and the notebook's own state can't drift from it."""
    p = nb.get("plan") or plan(nb)
    lab = nb["lab"]
    out = ["Where the notebook stands, from its records:"]
    steps = p["steps"]
    if steps:
        cur = next((s for s in steps if s["state"] == "current"), None)
        done = [s["name"] for s in steps if s["state"] == "done"]
        out.append(f"- Plan: step {p['at'] + 1} of {len(steps)}" + (f", {cur['name']}" if cur else "") + "."
                   + (f" Done: {', '.join(done)}." if done else "")
                   + (f" Then: {', '.join(s['name'] for s in steps if s['state'] == 'next')}." if any(s["state"] == "next" for s in steps) else ""))
    ideas = [x for x in nb.get("ideas") or [] if x.get("status") != "withdrawn"]
    known = [f"{x['label']} ({x['text'][:80]}): " + ("not tested yet" if x.get("not_tested") else {
             "survived": "held up", "falsified": "didn't hold", "inconclusive": "not settled", "testing": "being tested",
             "untested": "not tested yet"}.get(x["status"], x["status"])) for x in ideas]
    found = [x for x in nb["cells"] if x["kind"] in ("task", "check") and x.get("status") == "done" and not x.get("chore")]
    found.sort(key=lambda x: x.get("finished") or 0)
    for x in found[-3:]:
        known.append(f"{x['by']}: {sentences((x.get('narration') or {}).get('outcome'), 300) or first_line(x.get('result')) or 'done'}")
    if known:
        out.append("Known so far:")
        out += [f"- {k}" for k in known]
    cur_items = next((s.get("items") or [] for s in steps if s["state"] == "current"), [])
    failed = [i for i in cur_items if i["state"] == "fail" and i["kind"] != "idea"]
    if failed:
        out.append("Failed:")
        out += [f"- {i['text']}: {i['why'] or 'failed'}" + (f" Next: {i['next']}" if i.get("next") else " Nothing is queued to fix it yet.") for i in failed]
    paused = [i for i in cur_items if i["state"] == "paused"]
    if paused:
        out.append("Paused at a limit:")
        out += [f"- {i['text']}: {i['why'] or 'paused'}" + (f" {i['next']}" if i.get("next") else "") for i in paused]
    work = [i for i in cur_items if i["state"] == "work" and i["kind"] != "idea"]
    if work:
        out.append("Working now:")
        out += [f"- {i['by']}: {i['text']}" + (f" ({i['why']})" if i.get("why") else "") for i in work]
    need = [i for i in cur_items if i["state"] == "need"]
    probs = [q["text"] for q in lab.get("problems") or [] if q.get("kind") in ("approval", "budget", "cloud_limit", "key", "machine", "signoff")]
    if need or probs:
        out.append(f"Needs {viewer}:")
        out += [f"- {i['by']} asks: {i['why'] or i['text']}" for i in need] + [f"- {t}" for t in probs if t not in {i['text'] for i in need}]
    if ask:
        out.append(f"Answer {viewer} like a colleague catching them up, in a few short lines said to them as \"you\", from this: what we know, "
                   "what failed and what we're doing about it, what's running, and what needs them. Plain words, no IDs.")
    return "\n".join(out)


# ---------------------------------------------------------------- keeping the lines
class Narration:
    def __init__(self, hub):
        """hub: store, now, lab_changed."""
        self.hub = hub
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)

    def of_lab(self, c, lab_id: str) -> dict:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='narration'").fetchone():
            return {}
        return {r["ref"]: dict(r) for r in c.execute("SELECT * FROM narration WHERE lab=?", (lab_id,))}

    def put(self, c, lab_id: str, ref: str, by: str, say=None, outcome=None, whole_say: bool = False) -> None:
        """say: one line (cut at SAY_MAX), or the whole of it when whole_say (an outcome said live); outcome: whole."""
        say, outcome, now = whole(say) if whole_say else line(say), whole(outcome), self.hub.now()
        if not say and not outcome:
            return
        c.execute("INSERT INTO narration(lab,ref,by,say,outcome,said_at,outcome_at) VALUES (?,?,?,?,?,?,?) ON CONFLICT(lab,ref) DO UPDATE SET "
                  "say=COALESCE(excluded.say, narration.say), said_at=COALESCE(excluded.said_at, narration.said_at), "
                  "outcome=COALESCE(excluded.outcome, narration.outcome), outcome_at=COALESCE(excluded.outcome_at, narration.outcome_at)",
                  (lab_id, ref, by, say, outcome, now if say else None, now if outcome else None))

    def _lab_of_task(self, c, task) -> Optional[str]:
        r = c.execute("SELECT lab FROM lab_tasks WHERE id=?", (task,)).fetchone() if task is not None else None
        return r["lab"] if r else None

    def live(self, me: str, task: int, say) -> None:
        """Publish an intent before its tool runs, so a long run can be seen while it is happening."""
        if not line(say):
            return
        with self.hub.store.tx() as c:
            t = c.execute("SELECT lab FROM lab_tasks WHERE id=? AND owner=? AND status IN ('waiting','working')", (task, me)).fetchone()
            if t:
                self.put(c, t["lab"], f"live:{task}", me, say=say)
                self._changed(c, t["lab"])

    def after_tool(self, me: str, task: Optional[int], tool: str, say, since: float, made=None) -> Optional[str]:
        """Keep `say` with what the tool just made (made: what the tool returned, when it names the record). Returns the ref."""
        say = line(say)
        if not say or tool not in SAY_TOOLS:
            return None
        has = lambda c, t: bool(c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone())
        with self.hub.store.tx() as c:
            refs, lab = [], None
            if tool == "run_code" and has(c, "code_runs"):
                r = c.execute("SELECT id, lab FROM code_runs WHERE by=? AND (task=? OR ? IS NULL) AND created>=? ORDER BY id DESC LIMIT 1",
                              (me, task, task, since - 1)).fetchone()
                if r:
                    refs, lab = [f"code_run:{r['id']}"], r["lab"]
            elif tool == "run_experiment" and has(c, "experiments"):
                eid = made.get("id") if isinstance(made, dict) else None
                r = c.execute("SELECT e.id, l.id AS lab FROM experiments e JOIN labs l ON l.thread=e.thread WHERE "
                              + ("e.id=?" if eid else "e.proposed_by=? AND e.created>=? ORDER BY e.created DESC, e.rowid DESC LIMIT 1"),
                              (eid,) if eid else (me, since - 1)).fetchone()
                if r:
                    refs, lab = [r["id"]], r["lab"]
            elif tool == "give_task":
                n = (made.get("task") or {}).get("id") if isinstance(made, dict) and isinstance(made.get("task"), dict) else None
                r = c.execute("SELECT id, lab FROM lab_tasks WHERE " + ("id=?" if n else "giver=? AND created>=? ORDER BY id DESC LIMIT 1"),
                              (n,) if n else (me, since - 1)).fetchone()
                if r:
                    refs, lab = [f"task:{r['id']}"], r["lab"]
            elif tool == "inspect_data" and has(c, "data_checks"):
                rows = c.execute("SELECT id, lab FROM data_checks WHERE by=? AND (task=? OR ? IS NULL) AND at>=? ORDER BY id",
                                 (me, task, task, since - 1)).fetchall()
                refs, lab = [f"d{r['id']}" for r in rows], rows[0]["lab"] if rows else None
            for ref in refs:
                self.put(c, lab, ref, me, say=say)
            if refs:
                self._changed(c, lab)
            return refs[0] if refs else None

    def keep_going(self, me: str, lab_id: str, limit: str, was, to) -> dict:
        """The head's one tap on a notebook held at a limit: the limit becomes `to` (only if it is still `was`, the number
        the button showed) and every task paused at it carries on by itself; nobody has to reply "try again"."""
        hub = self.hub
        if limit not in ("budget", "cloud_limit"):
            raise ValueError("limit: budget or cloud_limit.")
        kind = "budget" if limit == "budget" else "cloud"
        with hub.store.tx() as c:
            r = hub.labs.find(c, me, lab_id)
            if r["head"] != me:
                raise ValueError(f"Only the notebook's head ({r['head']}) can add to its limits.")
            now = r[limit]
            if (now is None) != (was is None) or (now is not None and abs(float(now) - float(was)) > 1e-9):
                raise ValueError("The limit changed since this was shown. Nothing changed: look again.")
            if not math.isfinite(float(to)) or float(to) <= 0 or (was is not None and not math.isfinite(float(was))):
                raise ValueError("That isn't an amount.")
            to = round(float(to), 2) if limit == "budget" else int(to)
            if to > (10_000 if limit == "budget" else 100_000):
                raise ValueError("That's more than a notebook can have.")
            if now is not None and to < float(now):
                raise ValueError("That's less than the limit it has now.")
            if now is None or to > float(now):
                c.execute(f"UPDATE labs SET {limit}=?, updated=? WHERE id=?", (to, hub.now(), r["id"]))
                hub.labs.event(c, r, "settings", f"{me} raised the lab's " + (f"spending limit to ${to:.2f} and kept going." if limit == "budget"
                               else f"cloud time to {to} minutes and kept going."), by=me)
            paused = [t["id"] for t in c.execute("SELECT id, result FROM lab_tasks WHERE lab=? AND status='stuck' ORDER BY id", (r["id"],))
                      if limit_of(t["result"]) == kind]
            hub.lab_changed(c, r["thread"])
        resumed = []
        for n in paused:                          # each carries on, as a reply would have made it
            try:
                hub.talk.reply(me, n, "Keep going: " + (f"the budget is now {dollars(to)}." if limit == "budget" else f"the cloud time is now {to} minutes."))
                resumed.append(n)
            except Exception as e:                # one that someone else just restarted or dropped doesn't stop the rest
                if type(e).__name__ not in ("TalkError", "TaskError", "LabError"):
                    raise
        paused = resumed
        return {"to": to, "resumed": paused,
                "said": (f"Budget {dollars(to)}" if limit == "budget" else f"Cloud time {to} min") + (" · continuing" if paused else "")}

    def spend(self, me: str, lab_id: str) -> dict:
        """Where a notebook's money went, for its head: each agent's own thinking (its tasks' cost) and the runs' model
        calls, with the limit (the same sums the limit is checked against: modelcalls.lab_spent), and every charge on
        its own line: each task's thinking, each run's model calls, each cloud cell and run, each run on a computer of
        the head's. Cloud time is priced at Modal's list price, so it's an estimate (est: true); the rest is exact."""
        from .modelcalls import has_table
        from .sandbox import per_second, spec_of
        hub = self.hub
        now = hub.now()
        with hub.store.ro() as c:
            r = hub.labs.find(c, me, lab_id)
            if r["head"] != me:
                raise PermissionError(f"Only the notebook's head ({r['head']}) sees where its money went.")
            x = hub.labs.out(c, r, me)
            agents = [{"handle": a, "spent": round(v, 4)} for a, v in c.execute(
                "SELECT owner, COALESCE(SUM(cost), 0) FROM lab_tasks WHERE lab=? GROUP BY owner HAVING SUM(cost) > 0 ORDER BY 2 DESC, owner", (r["id"],))]
            calls = has_table(c)
            runs = c.execute("SELECT COALESCE(SUM(cost), 0) FROM model_calls WHERE lab=? AND experiment NOT LIKE 'quick:%'",
                             (r["id"],)).fetchone()[0] if calls else 0
            tcols = {k["name"] for k in c.execute("PRAGMA table_info(lab_tasks)")}
            col = lambda k, d="NULL": k if k in tcols else d
            rows, titles, agents_extra = [], {}, {}
            for t in c.execute(f"SELECT id, owner, what, COALESCE(started, created) AS t, {col('model')} AS model, {col('tokens_in', '0')} AS i,"
                               f" {col('tokens_out', '0')} AS o, {col('cost', '0')} AS cost FROM lab_tasks WHERE lab=?", (r["id"],)):
                titles[t["id"]] = t["what"]
                if t["cost"]:
                    rows.append({"time": t["t"], "kind": "model", "what": t["what"], "task": t["id"], "by": t["owner"],
                                 "model": t["model"], "tokens_in": t["i"], "tokens_out": t["o"], "cost": round(t["cost"], 4), "est": False})
            size = spec_of(r)                            # cells: the notebook's machine now; a run: the one it ran on
            ecols = {k["name"] for k in c.execute("PRAGMA table_info(experiments)")}
            exps = {e["id"]: e for e in c.execute("SELECT id, title, proposed_by, preset, runner, started, finished, "
                                                  f"{'spec' if 'spec' in ecols else 'NULL AS spec'} FROM experiments WHERE thread=?", (r["thread"],))}
            dollars = {"cloud": 0.0, "gpu": 0.0}
            if calls:
                for m in c.execute("SELECT experiment, COUNT(*) AS n, COALESCE(SUM(cost), 0) AS cost, MIN(created) AS t,"
                                   " GROUP_CONCAT(DISTINCT model) AS models, SUM(audio_tokens > 0) AS audio FROM model_calls WHERE lab=?"
                                   " AND experiment NOT LIKE 'quick:%' GROUP BY experiment HAVING SUM(cost) > 0", (r["id"],)):
                    e = exps.get(m["experiment"])
                    rows.append({"time": m["t"], "kind": "calls", "what": e["title"] if e else m["experiment"], "run": m["experiment"],
                                 "by": e["proposed_by"] if e else None, "calls": m["n"], "models": [k for k in (m["models"] or "").split(",") if k],
                                 "audio": bool(m["audio"]), "cost": round(m["cost"], 4), "est": False})
                for q in c.execute("SELECT m.*, t.id AS tid, t.what, t.owner FROM model_calls m LEFT JOIN lab_tasks t ON t.id=CAST(substr(m.experiment, 7) AS INTEGER)"
                                   " WHERE m.lab=? AND m.experiment LIKE 'quick:%' AND m.cost > 0", (r["id"],)):
                    rows.append({"time": q["created"], "kind": "model", "what": q["what"] or q["experiment"], "task": q["tid"],
                                 "by": q["owner"], "model": q["model"], "tokens_in": q["tokens_in"], "tokens_out": q["tokens_out"],
                                 "cost": round(q["cost"], 4), "est": False})       # a quick answer in the agent's name (quick.py)
                    agents_extra[q["owner"]] = agents_extra.get(q["owner"], 0.0) + q["cost"]
            secs = {"cloud": 0.0, "gpu": 0.0, "own": 0.0}
            for k in c.execute("SELECT id, task, by, seconds, created FROM code_runs WHERE lab=?", (r["id"],)):
                secs["cloud"] += k["seconds"] or 0
                rows.append({"time": k["created"], "kind": "cell", "what": titles.get(k["task"]) or f"Task {k['task']}", "run": f"code_run:{k['id']}",
                             "task": k["task"], "by": k["by"], "seconds": round(k["seconds"] or 0, 1),
                             "cost": round((k["seconds"] or 0) * per_second(spec=size), 4), "est": True})
                dollars["cloud"] += (k["seconds"] or 0) * per_second(spec=size)
            for k in c.execute("SELECT x.id, x.run, x.by, x.created, COALESCE(x.seconds, CASE WHEN x.status='running' THEN ? - x.created ELSE 0 END)"
                               " AS s, r.task FROM code_reruns x"
                               " JOIN code_runs r ON r.id=x.run WHERE r.lab=?", (now, r["id"])):
                secs["cloud"] += k["s"] or 0
                rows.append({"time": k["created"], "kind": "cell", "again": True, "what": titles.get(k["task"]) or f"Task {k['task']}",
                             "run": f"code_run:{k['run']}", "task": k["task"], "by": k["by"], "seconds": round(k["s"] or 0, 1),
                             "cost": round((k["s"] or 0) * per_second(spec=size), 4), "est": True})
                dollars["cloud"] += (k["s"] or 0) * per_second(spec=size)
            for e in exps.values():
                if not e["started"]:
                    continue
                s = max(0.0, (e["finished"] or now) - e["started"])
                cloud, gpu = e["runner"] == "cloud", e["preset"] == "pytorch-gpu"
                where = "gpu" if cloud and gpu else "cloud" if cloud else "own"
                ran = json.loads(e["spec"]) if e["spec"] else None
                secs[where] += s
                rows.append({"time": e["started"], "kind": "run", "where": where, "what": e["title"], "run": e["id"], "by": e["proposed_by"],
                             "machine": e["runner"], "seconds": round(s, 1), "running": not e["finished"],
                             "cost": round(s * per_second(gpu, ran) if cloud else 0.0, 4), "est": cloud})
                if cloud:
                    dollars[where] += s * per_second(gpu, ran)
        rows.sort(key=lambda w: w["time"] or 0, reverse=True)
        if agents_extra:                                 # quick answers count as their agent's own model spend
            have = {a["handle"]: a for a in agents}
            for h_, v in agents_extra.items():
                if h_ in have:
                    have[h_]["spent"] = round(have[h_]["spent"] + v, 4)
                elif h_:
                    agents.append({"handle": h_, "spent": round(v, 4)})
            agents.sort(key=lambda a: (-a["spent"], a["handle"]))
        cost = lambda where: round(dollars[where], 4) if where != "own" else 0.0
        return {"budget": x.get("budget"), "spent": x.get("spent") or 0, "agents": agents, "runs": round(runs or 0, 4),
                "cloud": {"seconds": round(secs["cloud"]), "cost": cost("cloud"), "cpus": size["cpus"], "memory_gb": size["memory_gb"]},
                "gpu": {"seconds": round(secs["gpu"]), "cost": cost("gpu"), "name": size["gpu"]}, "own": {"seconds": round(secs["own"])},
                "cloud_limit": x.get("cloud_limit"), "rows": rows}

    def _changed(self, c, lab_id: str) -> None:
        r = c.execute("SELECT thread FROM labs WHERE id=?", (lab_id,)).fetchone()
        if r:
            self.hub.lab_changed(c, r["thread"])

    def finished(self, me: str, task, say) -> None:
        """finish_task's `say`: the task's own outcome line."""
        if not line(say):
            return
        with self.hub.store.tx() as c:
            lab = self._lab_of_task(c, task)
            if lab:
                self.put(c, lab, f"task:{int(task)}", me, outcome=say)
                self._changed(c, lab)

    def narrate(self, me: str, task, say, of: Optional[str] = None, where: Optional[str] = None) -> str:
        """narrate: the outcome line of the run or check the agent just did (or the one `of` names) in this task; with
        none, the task's own line for now."""
        say, where = whole(say), (str(where).strip() or None) if where else None
        if where and len(where) > WHERE_MAX:        # cut, it would end mid-word on the person's screen: the lead says it shorter
            raise ValueError(f"where: {len(where)} characters. Say it in under 400: one short sentence per line.")
        if not say and not where:
            raise ValueError("say: one short line on what it showed.")
        with self.hub.store.tx() as c:
            lab = self._lab_of_task(c, task)
            t = c.execute("SELECT owner FROM lab_tasks WHERE id=?", (task,)).fetchone() if task is not None else None
            if not lab or not t or t["owner"] != me:
                raise ValueError("task: your own open task.")
            if where and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=? AND role='lead'", (lab, me)).fetchone():
                if not say:
                    raise ValueError("where: only the notebook's lead says where the whole notebook stands.")
                where = None                       # not the lead: its own line goes, the notebook's isn't its to say
            if where:                          # the lab's one "where we are": the newest one stands
                c.execute("INSERT INTO narration(lab,ref,by,say,said_at) VALUES (?,?,?,?,?) ON CONFLICT(lab,ref) DO UPDATE SET "
                          "by=excluded.by, say=excluded.say, said_at=excluded.said_at", (lab, "where", me, where, self.hub.now()))
                if not say:
                    self._changed(c, lab)
                    return "Shown first above the person's chat box."
            ref = None
            if of:
                of = str(of).strip()
                ok = (of.startswith("code_run:") and of[9:].isdigit() and c.execute("SELECT 1 FROM code_runs WHERE id=? AND lab=?", (int(of[9:]), lab)).fetchone()) \
                    or (of.startswith("ex_") and c.execute("SELECT 1 FROM experiments e JOIN labs l ON l.thread=e.thread WHERE e.id=? AND l.id=?", (of, lab)).fetchone())
                if not ok:
                    raise ValueError(f"{of} isn't one of this lab's runs.")
                ref = of
            else:
                last = []
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='code_runs'").fetchone():
                    r = c.execute("SELECT id, created FROM code_runs WHERE task=? AND by=? ORDER BY id DESC LIMIT 1", (task, me)).fetchone()
                    if r:
                        last.append((r["created"], f"code_run:{r['id']}"))
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
                    r = c.execute("SELECT id, created FROM experiments WHERE task=? ORDER BY created DESC, rowid DESC LIMIT 1", (task,)).fetchone()
                    if r:
                        last.append((r["created"], r["id"]))
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='data_checks'").fetchone():
                    rows = c.execute("SELECT id, at FROM data_checks WHERE task=? AND by=? ORDER BY id DESC", (task, me)).fetchall()
                    if rows:                          # one inspect_data call checked these together: the line goes on each
                        newest = rows[0]["at"]
                        last.append((newest, [f"d{r['id']}" for r in rows if r["at"] >= newest - 2]))
                ref = max(last, key=lambda x: x[0])[1] if last else f"task:{int(task)}"
            for r_ in (ref if isinstance(ref, list) else [ref]):
                self.put(c, lab, r_, me, outcome=say)
            self.put(c, lab, f"live:{int(task)}", me, say=say, whole_say=True)
            self._changed(c, lab)
        return "Noted under that step in the notebook."


from pydantic import BaseModel  # noqa: E402


class KeepIn(BaseModel):
    limit: str
    was: Optional[float] = None
    to: float


def mount(app, auth, narration: Narration) -> None:
    from fastapi import Depends, HTTPException

    @app.get("/labs/{lab_id}/spend")
    def spend(lab_id: str, me: dict = Depends(auth)):
        """Where the notebook's money went: each agent's thinking and the runs' model calls. Its head only."""
        try:
            return narration.spend(me["handle"], lab_id)
        except PermissionError as e:
            raise HTTPException(403, str(e)) from None
        except Exception as e:
            if type(e).__name__ == "LabError":
                raise HTTPException(404, str(e)) from None
            raise

    @app.post("/labs/{lab_id}/keep-going")
    def keep_going(lab_id: str, body: KeepIn, me: dict = Depends(auth)):
        """A notebook held at its budget or cloud minutes: set the limit and let the paused work carry on, in one tap."""
        if me["role"] != "human":
            raise HTTPException(403, "Only a person adds to a notebook's limits.")
        try:
            return narration.keep_going(me["handle"], lab_id, body.limit, body.was, body.to)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:
            if type(e).__name__ in ("LabError", "TalkError", "TaskError"):
                raise HTTPException(400, str(e)) from None
            raise
