"""Quick answers: a person's question to a busy agent gets a short reply from the notebook's own record, in seconds.

A person asks an agent something in the notebook's box ("what accuracy did the baseline get?") while the agent works
on something long. The question waits for the agent's next tool call or its next task, so the person waits minutes.
Here, when the agent it's for is busy (or nobody picks it up within WAIT seconds), the hub writes a short reply on the
same task, in the agent's name, from a small model reading a digest of this notebook: its step, recent results and
claims, its runs and their state, and what was said lately. Nothing new in the app: the reply sits in the task's thread
like any other line, and starts "From the notebook so far:".

What it never does:
- invent: the digest's lines are numbered, and the model answers in one short sentence plus the numbers of the lines
  it rests on. A reply that cites no real line, or names a figure none of its lines (or the question) holds, is taken
  as a PASS. The cited lines are shown verbatim under the sentence, so the person sees what it rests on. A PASS says
  plainly that the question goes on to the agent.
- act: only questions get one (a cheap, fixed classifier, no model). "Run it again", "stop", "change the seeds",
  "go ahead" go to the agent as they always did. It never starts, stops, approves or answers an agent's ask.
- replace the agent: the question still reaches the agent exactly as before, and the agent's own answer follows in the
  same thread. If the agent picks the question up, or answers, before the quick reply is ready, it is dropped.
- spend what isn't the person's: the notebook head's own key, a small model, short replies (OUT_MAX tokens), one reply
  per message, a few a minute per notebook, inside the notebook's spending limit and tonight's budget. No usable key:
  nothing happens. Hub keys are never used. Each call reserves its worst case first, in one transaction, the way a
  run's calls do (modelcalls.hold: a pending model_calls row, as quick:<task>), and is settled when it comes back; a
  hub restart mid-call keeps it at its reservation. So it counts against the limit and shows in the head's costs.
- pile up: the rate cap, PENDING_MAX waiting per notebook and WORKERS_MAX live across the hub are checked before a
  worker starts; past any of them the question just goes to the agent as before.

Pointers, not payloads: the digest is a few short lines with task numbers and run ids, rebuilt only when the notebook
changed (a signature of a few MAX() reads), and only ever of this one notebook (a subnotebook's digest is its own).
In a blind step it holds only what the agent and the person could both see.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from collections import OrderedDict, deque
from typing import Optional

PREFIX = "From the notebook so far:"
PASSED = "Nothing in the notebook answers that yet, so I'm passing your question on. My own answer follows here."
WAIT = 8.0                 # seconds an idle agent has to pick a question up before the quick reply is made
OUT_MAX = 300              # output tokens of one reply
DIGEST_MAX = 3500          # characters of the digest
QUESTION_MAX = 400         # a longer message reads as a task of its own, not a quick question
PER_MINUTE = 3             # quick replies one notebook gets a minute
PER_HOUR = 30
PENDING_MAX = 3            # quick replies one notebook may have under way at once
WORKERS_MAX = 4            # quick-reply workers alive across the hub at once
CITE_MAX = 3               # digest lines shown under one reply
KEY_REST = 600.0           # seconds a key that failed (refused, out of credit) isn't tried again for quick replies
CACHE_MAX = 64
# the small model each company's key gets, in the order tried (the addressed agent's own company first)
CHEAP = OrderedDict([("claude", "claude-haiku-5-5"), ("gemini", "gemini-3.1-flash-lite"), ("openai", "gpt-6-luna")])

SYSTEM = ("You are {agent}, an AI agent working in a research notebook. You are busy on other work, and the person just "
          "asked you something. Answer from the notebook digest below and nothing else.\n"
          "Rules:\n"
          "- Use only facts written in the digest. Never guess, estimate or invent a result, number, run, file or source.\n"
          "- Don't start, promise, plan, approve or change anything, and don't answer a question the work asked the person.\n"
          "- Answer in exactly this form, two lines:\n"
          "ANSWER: one short plain sentence, to the person as \"you\"\n"
          "LINES: the numbers of the digest lines the sentence rests on, like 3, 7\n"
          "- If the digest doesn't answer the question, reply with exactly: PASS")

# ---------------------------------------------------------------- a question, or something to do
ASK_START = re.compile(r"^(?:(?:so|ok|okay|and|hey|hi|but|also|quick question|btw)[,!:]?\s+)*(?:what|what's|whats|why|how|"
                       r"when|where|which|who|whose|whom|is|are|was|were|did|does|do|has|have|had|any|anything|tell me|"
                       r"remind me|explain|describe|summari[sz]e|recap|status)\b", re.I)
# "can you …" is a question when it asks to be told something, and a request when it asks for work
POLITE = re.compile(r"^(?:please\s+)?(?:can|could|would|will)\s+(?:you|u)\s+(\w+)", re.I)
TELL = {"tell", "explain", "remind", "say", "summarise", "summarize", "recap", "describe", "clarify", "confirm", "share"}
DO = re.compile(r"^(?:(?:then|and|also|next|now|after that|so|ok|okay)[,]?\s+)*(?:please\s+|pls\s+|kindly\s+)?(?:stop|cancel|pause|halt|abort|kill|change|switch|set|remove|delete|drop|"
                r"rename|skip|move|approve|reject|undo|revert|don't|dont|do not|never|always|keep|let's|lets|let us|go|ok|"
                r"okay|yes|no|run|rerun|submit|launch|start|do|try|test|fetch|download|use|make|build|write|draft|add|"
                r"compute|measure|redo|retry|repeat|propose|check|inspect|look|find|search|read|open|plot|train|fix)\b", re.I)


# an instruction after a clause break anywhere in the message ("status; rerun the baseline", "what's left, then stop")
DO_ANY = re.compile(r"(?:[;:,\u2013\u2014]|\s-|\b(?:and|then|also|but|after that))\s*(?:please\s+|pls\s+)?(?:stop|cancel|pause|halt|"
                    r"abort|kill|change|switch|set|remove|delete|drop|rename|skip|move|approve|reject|undo|revert|don't|dont|"
                    r"do not|let's|lets|run|rerun|submit|launch|start|try|test|fetch|download|use|make|build|write|draft|add|"
                    r"compute|measure|redo|retry|repeat|propose|inspect|plot|train|fix)\b", re.I)


def question(text: str) -> bool:
    """Does this message only ask (no model): a question the notebook may answer, and no instruction in it. The whole
    message is read for action words first: a status question with an instruction in it is an instruction."""
    from .talk import actionish, go_ahead, status_question
    t = " ".join((text or "").split())
    if not t or len(t) > QUESTION_MAX or go_ahead(t) or DO_ANY.search(t):
        return False
    asked = False
    for s in re.split(r"(?<=[.?!;])\s+|\n", t):
        s = s.strip()
        if not s:
            continue
        m = POLITE.match(s)
        if m:
            if m.group(1).lower() not in TELL:
                return False                           # "can you rerun it with 5 seeds?": a request
            asked = True
            continue
        if actionish(s) or DO.match(s):
            return False
        if s.endswith("?") or ASK_START.match(s):
            asked = True
    return asked or status_question(t)


def numbers(text: str) -> set:
    return {x.rstrip(".").lstrip("0") or "0" for x in re.findall(r"\d+(?:\.\d+)?", text or "")}


def request(provider: str, model: str, system: str, user: str) -> tuple:
    """(body, path) of one plain text call, in each provider's own shape: the shapes bm.model sends (modelcalls.HELPER),
    text only, OUT_MAX tokens out."""
    if provider == "claude":
        return {"model": model, "max_tokens": OUT_MAX, "system": system, "messages": [{"role": "user", "content": user}]}, "v1/messages"
    if provider == "gemini":
        return ({"contents": [{"role": "user", "parts": [{"text": user}]}], "systemInstruction": {"parts": [{"text": system}]},
                 "generationConfig": {"maxOutputTokens": OUT_MAX}}, f"v1beta/models/{model}:generateContent")
    return ({"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
             "max_completion_tokens" if provider == "openai" else "max_tokens": OUT_MAX}, "v1/chat/completions")


def text_of(provider: str, reply) -> str:
    try:
        if provider == "gemini":
            return "".join(p.get("text", "") for p in reply["candidates"][0]["content"].get("parts") or [] if not p.get("thought"))
        if provider == "claude":
            return "".join(b.get("text", "") for b in reply.get("content") or [] if b.get("type") == "text")
        return reply["choices"][0]["message"].get("content") or ""
    except (KeyError, IndexError, TypeError, AttributeError):
        return ""


def numbered(lines: list) -> str:
    return "\n".join(f"[{i}] {x}" for i, x in enumerate(lines, 1))


def parse(text: str, n: int) -> Optional[tuple]:
    """(the one sentence, the cited line numbers that exist, at most CITE_MAX) from "ANSWER: …\nLINES: 3, 7", or None:
    PASS, no answer, or no real line cited."""
    t = (text or "").strip()
    if not t or t.upper().startswith("PASS"):
        return None
    m = re.search(r"ANSWER:\s*(.+?)\s*(?:\n|LINES:|$)", t, re.I | re.S)
    k = re.search(r"LINES?:\s*([^\n]*)", t, re.I)
    if not m or not k:
        return None
    sentence = " ".join(m.group(1).split())
    if sentence.startswith(PREFIX):
        sentence = sentence[len(PREFIX):].strip()
    first = re.match(r"(.+?[.!?])(?:\s|$)", sentence)
    sentence = (first.group(1) if first else sentence)[:300]
    ids = []
    for x in re.findall(r"\d+", k.group(1)):
        i = int(x)
        if 1 <= i <= n and i not in ids:
            ids.append(i)
    if not sentence or sentence.upper().startswith("PASS") or not ids:
        return None
    return sentence, ids[:CITE_MAX]


def gist(text, n: int = 200) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0] + "…"


class Quick:
    def __init__(self, hub, enabled: Optional[bool] = None):
        """hub: store, now, vault, labs, tasks, modelcalls, lab_changed, SYSTEM, nights (optional), hosted (optional)."""
        self.hub = hub
        self.enabled = enabled if enabled is not None else os.environ.get("RELAY_QUICK", "1") != "0"
        self.sync = False                  # tests: the reply is made in the request, with no wait
        self.wait = WAIT
        self.sleep = time.sleep            # tests: what happens while an idle agent has its few seconds
        self.cache: OrderedDict = OrderedDict()
        self.made: dict = {}               # lab -> deque of reply times
        self.locks: dict = {}
        self.resting: dict = {}            # key id -> until
        self.pending: dict = {}            # lab -> quick replies under way
        self.live = 0                      # quick-reply workers alive
        self.guard = threading.Lock()

    # ------------------------------------------------------------ heard: a person's message, just recorded
    def heard(self, me: dict, task: int, text: str, note: Optional[int] = None) -> bool:
        """A person's message to an agent was recorded: a new task (note None) or a note on its open task. A question
        gets a quick reply when the agent is busy or doesn't pick it up. Never raises: the message went as before."""
        try:
            if not self.enabled or (me or {}).get("role") != "human" or not question(text):
                return False
            with self.hub.store.ro() as c:
                r = c.execute("SELECT lab FROM lab_tasks WHERE id=?", (int(task),)).fetchone()
            if not r:
                return False
            lab = r["lab"]
            with self.guard:                            # bounded before anything starts: else it goes as before
                if not self._room_locked(lab) or self.pending.get(lab, 0) >= PENDING_MAX or self.live >= WORKERS_MAX:
                    return False
                self.pending[lab] = self.pending.get(lab, 0) + 1
                self.live += 1
            job = {"by": me["handle"], "task": int(task), "note": note, "text": " ".join(text.split()), "at": self.hub.now(),
                   "lab": lab}
            if self.sync:
                self.run(job)
            else:
                try:
                    threading.Thread(target=self.run, args=(job,), daemon=True, name=f"quick-{task}").start()
                except Exception:
                    self._done(job)
                    raise
            return True
        except Exception as e:                          # the message is the person's; a quick reply is only a courtesy
            print(f"[relay] quick answer for task {task} failed: {type(e).__name__}: {e}", flush=True)
            return False

    def run(self, job: dict) -> Optional[str]:
        try:
            return self._run(job)
        except Exception as e:
            print(f"[relay] quick answer for task {job.get('task')} failed: {type(e).__name__}: {e}", flush=True)
            return None
        finally:
            self._done(job)

    def _done(self, job: dict) -> None:
        lab = job.get("lab")
        if lab is None:                                 # a job run by hand (tests): never counted in
            return
        with self.guard:
            self.pending[lab] = max(0, self.pending.get(lab, 0) - 1)
            self.live = max(0, self.live - 1)
        job["lab"] = None

    # ------------------------------------------------------------ the reply
    def _state(self, c, job: dict) -> Optional[dict]:
        """The task, its lab and its agent, when a quick reply is still wanted; None when not (and why is in `job`)."""
        t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (job["task"],)).fetchone()
        if not t or t["status"] not in ("waiting", "working"):
            return None
        a = c.execute("SELECT * FROM agents WHERE handle=?", (t["owner"],)).fetchone()
        if not a or a["role"] == "human" or t["owner"] == getattr(self.hub, "SYSTEM", None):
            return None                                 # a person, or the hub's own work: nobody to speak for
        if (job["note"] is None or job.get("was") == "waiting") and t["status"] != "waiting":
            return None                                 # the agent picked the question up: its answer is coming
        if c.execute("SELECT 1 FROM task_notes WHERE task=? AND kind='quick' AND answers IS ?", (t["id"], job["note"])).fetchone():
            return None                                 # one reply per message
        since = job["note"] or 0
        if job["note"] is not None and c.execute("SELECT 1 FROM task_notes WHERE task=? AND id>? AND by=? AND kind!='quick'",
                                                 (t["id"], since, t["owner"])).fetchone():
            return None                                 # the agent said something since: it answers itself
        lab = c.execute("SELECT * FROM labs WHERE id=?", (t["lab"],)).fetchone()
        if not lab or ("paused" in lab.keys() and lab["paused"]):
            return None                                 # Stop everything: nothing new is spent
        return {"t": t, "lab": lab, "agent": t["owner"]}

    def busy(self, c, t) -> bool:
        """The agent is on something else now: a working task other than this one, anywhere."""
        if t["status"] == "working":
            return True
        return bool(c.execute("SELECT 1 FROM lab_tasks WHERE owner=? AND status='working' AND id!=? LIMIT 1",
                              (t["owner"], t["id"])).fetchone())

    def _run(self, job: dict) -> Optional[str]:
        hub = self.hub
        with hub.store.ro() as c:
            st = self._state(c, job)
            if not st:
                return None
            wait = not self.busy(c, st["t"])
            job["was"] = st["t"]["status"]
        if wait and self.wait > 0:                      # idle: it has a few seconds to pick the question up itself
            self.sleep(self.wait)
        lab_id = st["lab"]["id"]
        with self.guard:
            lock = self.locks.setdefault(lab_id, threading.Lock())
        with lock:                                      # several questions in a row: one at a time, in order
            with hub.store.ro() as c:
                st = self._state(c, job)
                if not st:
                    return None
                lab, t, agent = st["lab"], st["t"], st["agent"]
                if not self._room(lab_id):
                    return None
                pick = self._key(c, lab, agent)
                if not pick:
                    return None                         # no usable key of the head's: today's behaviour
                lines = self.digest(c, lab, agent, job["by"])
            provider, model, key, kid = pick
            system = SYSTEM.format(agent=agent)
            user = f"Notebook digest:\n{numbered(lines)}\n\nThe person's question:\n{job['text']}"
            text = self._ask(lab, t, provider, model, key, kid, system, user)
            if text is None:
                return None
            reply = self._words(text, lines, job["text"])
            with hub.store.tx() as c:                   # the agent may have answered meanwhile: then it's dropped
                st = self._state(c, job)
                if not st:
                    return None
                c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,delivered,answers) VALUES (?,?,?,?,?,?,?,?)",
                          (t["id"], lab_id, agent, "quick", reply, hub.now(), hub.now(), job["note"]))
                hub.lab_changed(c, lab["thread"])
            return reply

    def _words(self, text: str, lines: list, asked: str) -> str:
        """The model's words as the reply: one sentence, and under it, verbatim, the digest lines it cites. PASS, no
        valid line cited, or a figure none of the cited lines (or the question) holds: the plain pass-on."""
        got = parse(text, len(lines))
        if not got:
            return PASSED
        sentence, ids = got
        cited = [lines[i - 1] for i in ids]
        if {x for x in numbers(sentence) - numbers(" ".join(cited)) - numbers(asked) if not (x.isdigit() and int(x) <= 10)}:
            return PASSED                               # a figure its lines don't hold: never shown as a result (a small count may be)
        return f"{PREFIX} {sentence}\n" + "\n".join(f"“{x}”" for x in cited)

    def _room(self, lab_id: str) -> bool:
        with self.guard:
            return self._room_locked(lab_id)

    def _room_locked(self, lab_id: str) -> bool:
        now = time.monotonic()
        q = self.made.setdefault(lab_id, deque())
        while q and now - q[0] > 3600:
            q.popleft()
        return sum(1 for x in q if now - x <= 60) < PER_MINUTE and len(q) < PER_HOUR

    def _key(self, c, lab, agent: str) -> Optional[tuple]:
        """(provider, model, key, key id): the head's own key for a small model, the agent's own company first. Keys
        resting after a refusal (here, or as the vault marks them) are passed over."""
        hub, head, now = self.hub, lab["head"], self.hub.now()
        from .hosted import PROVIDERS
        order = list(CHEAP)
        hosted = getattr(hub, "hosted", None)
        cfg = hosted.config(c, agent) if hosted else None
        if cfg and cfg.get("provider") in CHEAP:
            order.remove(cfg["provider"])
            order.insert(0, cfg["provider"])
        for p in order:
            r = hub.vault.meta(c, head, PROVIDERS[p]["key"])
            if not r:
                continue
            keys = r.keys()
            if ("fault" in keys and r["fault"] in ("auth", "credit")) or ("rest_until" in keys and (r["rest_until"] or 0) > now):
                continue
            if self.resting.get(r["id"], 0) > time.monotonic():
                continue
            try:
                key = hub.vault._open(r)
            except Exception:
                continue
            return p, CHEAP[p], key, r["id"]
        return None

    def _ask(self, lab, t, provider: str, model: str, key: str, kid, system: str, user: str) -> Optional[str]:
        """One call through the hub's model path: its worst case reserved first, in one transaction, against the
        notebook's limit and tonight's budget (modelcalls.hold, as a run's call is), then sent (ModelCalls._forward),
        then settled at what the provider reports (ModelCalls._settle). The reply's text, or None."""
        from . import modelcalls as mc
        hub = self.hub
        body, path = request(provider, model, system, user)
        data = json.dumps(body).encode()
        worst = mc.cost_of(model, (len(system) + len(user)) // 3 + 50, OUT_MAX)
        try:
            with hub.store.tx() as c:
                fresh = c.execute("SELECT * FROM labs WHERE id=?", (lab["id"],)).fetchone()
                row = mc.hold(c, getattr(hub, "nights", None), fresh, f"quick:{t['id']}", provider, model, path, len(data),
                              hashlib.sha256(data).hexdigest(), worst, OUT_MAX, hub.now())
        except mc.Refused:
            return None                                 # past the limit or tonight's budget: as today
        with self.guard:                                # counted when made: a reply dropped later still cost a call
            self.made.setdefault(lab["id"], deque()).append(time.monotonic())
        ctx, started = {"thread": lab["thread"]}, time.monotonic()
        try:
            status, out = hub.modelcalls._forward(provider, path, key, data)
        except mc.NotSent as e:
            hub.modelcalls._settle(ctx, row, "unsent", 502, 0.0, error=mc.scrub(str(e), key)[:200], started=started)
            return None
        except Exception as e:                          # it may have got there: kept at its most, as a run's would be
            hub.modelcalls._settle(ctx, row, "uncertain", 502, worst, error=f"{type(e).__name__}: {mc.scrub(str(e), key)[:200]}",
                                   started=started)
            return None
        out = mc.scrub_bytes(out or b"", key)
        try:
            reply = json.loads(out)
        except ValueError:
            reply = None
        if not 200 <= status < 300:
            err = mc.scrub(out[:300].decode("utf-8", "replace"), key)
            hub.modelcalls._settle(ctx, row, "failed", status, 0.0, response=out, error=err, started=started)
            from .hosted import classify
            if classify("", err) in ("auth", "credit"):
                self.resting[kid] = time.monotonic() + KEY_REST
            return None
        got = mc.usage_of(provider, reply)
        if got is None:
            hub.modelcalls._settle(ctx, row, "uncertain", status, worst, response=out, started=started,
                                   error="The reply didn't say what it used, so it counts at its most.")
        else:
            hub.modelcalls._settle(ctx, row, "done", status, mc.cost_of(model, *got, cached=mc.cached_of(provider, reply)),
                                   tokens=got, response=out, started=started)
        return text_of(provider, reply) or None

    # ------------------------------------------------------------ the digest
    def _sig(self, c, lab) -> tuple:
        one = lambda q, *a: (c.execute(q, a).fetchone() or [None])[0]
        has = lambda n: bool(c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (n,)).fetchone())
        return (lab["updated"], lab["step"], one("SELECT MAX(touched) FROM lab_tasks WHERE lab=?", lab["id"]),
                one("SELECT MAX(id) FROM task_notes WHERE lab=?", lab["id"]),
                one("SELECT MAX(updated) FROM experiments WHERE thread=?", lab["thread"]) if has("experiments") else None,
                one("SELECT COUNT(*) FROM claims WHERE lab=?", lab["id"]) if has("claims") else None,
                one("SELECT MAX(said_at) FROM narration WHERE lab=?", lab["id"]) if has("narration") else None)

    def digest(self, c, lab, agent: str, person: str) -> list:
        """A few short lines on this notebook, each standing on its own with its pointer (task N, ex_…, a claim's id), as
        both the agent and the person may see it; cached until it changes."""
        key = (lab["id"], agent, person)
        sig = self._sig(c, lab)
        hit = self.cache.get(key)
        if hit and hit[0] == sig:
            self.cache.move_to_end(key)
            return hit[1]
        lines = self._build(c, lab, agent, person)
        self.cache[key] = (sig, lines)
        while len(self.cache) > CACHE_MAX:
            self.cache.popitem(last=False)
        return lines

    def _build(self, c, lab, agent: str, person: str) -> list:
        from .labs import step_of
        has = lambda n: bool(c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (n,)).fetchone())
        hide_t, hide_r = set(), set()
        labs = getattr(self.hub, "labs", None)
        if labs:
            sd = step_of(lab)
            for who in {agent, person} - {lab["head"]} | {agent}:
                h = labs.blind_hidden(c, sd, who)
                hide_t |= h["tasks"]
                hide_r |= h["runs"]
        out = [f"Notebook: {gist(lab['name'], 80)}"]
        if lab["question"]:
            out.append(f"Question: {gist(lab['question'], 240)}")
        steps = json.loads(lab["steps"] or "[]")
        if 0 <= lab["step"] < len(steps):
            out.append(f"Current step: {lab['step'] + 1} of {len(steps)}, {gist(steps[lab['step']].get('name'), 60)}")
        if has("narration"):
            w = c.execute("SELECT by, say FROM narration WHERE lab=? AND ref='where'", (lab["id"],)).fetchone()
            if w and w["say"]:
                out.append(f"Where we are ({w['by']}): {gist(w['say'], 400)}")
        cols = {r["name"] for r in c.execute("PRAGMA table_info(lab_tasks)")}
        doing = "doing" if "doing" in cols else "NULL AS doing"
        now = [t for t in c.execute(f"SELECT id, owner, status, what, {doing} FROM lab_tasks WHERE lab=? AND status IN ('working','waiting')"
                                    " ORDER BY status='working' DESC, id DESC LIMIT 8", (lab["id"],)) if t["id"] not in hide_t]
        if now:
            out += [f"Open task {t['id']} ({t['owner']}, {t['status']}): {gist(t['what'], 120)}"
                    + (f" (now: {gist(t['doing'], 60)})" if t["doing"] else "") for t in now[:6]]
        done = [t for t in c.execute("SELECT id, owner, status, verdict, result FROM lab_tasks WHERE lab=? AND status IN ('done','stuck')"
                                     " ORDER BY COALESCE(finished, touched) DESC LIMIT 10", (lab["id"],)) if t["id"] not in hide_t]
        if done:
            out += [f"Result of task {t['id']} ({t['owner']}, {t['status']}" + (f", {t['verdict']}" if t["verdict"] else "") + ")"
                    + f": {gist(t['result'], 220)}" for t in done[:5]]
        if has("claims"):
            cl = [x for x in c.execute("SELECT id, task, by, text, kind, evidence, status FROM claims WHERE lab=? ORDER BY created DESC LIMIT 12",
                                       (lab["id"],)) if x["task"] not in hide_t]
            if cl:
                out += [f"Claim {x['id']} ({x['kind']}, {x['status']}, task {x['task']}): {gist(x['text'], 160)}"
                        + (f" [evidence {gist(x['evidence'], 40)}]" if x["evidence"] else "") for x in cl[:6]]
        if has("experiments"):
            ecols = {r["name"] for r in c.execute("PRAGMA table_info(experiments)")}
            tcol = "task" if "task" in ecols else "NULL AS task"
            runs = [x for x in c.execute(f"SELECT id, title, status, exit_code, error, {tcol} FROM experiments WHERE thread=?"
                                         " ORDER BY status IN ('running','approved','queued','proposed') DESC, updated DESC LIMIT 10",
                                         (lab["thread"],)) if x["id"] not in hide_r and x["task"] not in hide_t]
            if runs:
                out += [f"Run {x['id']} ({gist(x['title'], 80)}): {x['status']}"
                        + (f", exit {x['exit_code']}" if x["exit_code"] is not None else "")
                        + (f", error: {gist(x['error'], 100)}" if x["error"] else "") for x in runs[:5]]
        said = [x for x in c.execute("SELECT task, by, kind, text FROM task_notes WHERE lab=? AND kind IN ('note','ask','answer') AND NOT (COALESCE(effect,'') LIKE 'file:%' OR COALESCE(effect,'') LIKE 'import:%')"
                                     " ORDER BY id DESC LIMIT 12", (lab["id"],)) if x["task"] not in hide_t]
        if said:
            out += [f"{x['by']} {'asked' if x['kind'] == 'ask' else 'answered' if x['kind'] == 'answer' else 'said'}"
                    f" on task {x['task']}: {gist(x['text'], 140)}" for x in said[:6]]
        kept, size = [], 0
        for x in out:                                   # whole lines only, up to DIGEST_MAX characters
            size += len(x) + 6
            if size > DIGEST_MAX:
                break
            kept.append(x)
        return kept
