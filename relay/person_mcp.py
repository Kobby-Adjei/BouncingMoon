"""A person's own Claude, connected to their notebooks: POST /mcp/person.

/mcp (connector.py) is for agents doing lab work. This endpoint is for the person behind them: they ask their own Claude
(Claude Code, Claude desktop, any app that sends a header) "why is my notebook stuck?" and it reads the same state the web
app shows, and, if they allowed it, presses the same buttons for them.

The key. A person makes one in the app (Account › Connect your Claude), sees it once, and can revoke it. Only its sha256 is
kept (person_keys), as for agents' keys. Each key is "read" (look only) or "act" (look, and do what the person could do in
the app). The key is accepted here and nowhere else: hub.auth never knows it, so it opens no other route, agent-only,
admin-only or otherwise. It resolves to the same `me` the person's web session gives ({"handle", "role": "human", …}), and
every act calls the endpoint of the web route that the app's button calls, so the rules (who may approve a run, who heads
a notebook) are the ones already there and can't drift. Each act's lines in the notebook's history end in "(via Claude)"
(labs.VIA); an act that writes no line of its own gets one.

Transport and protocol as connector.py: Streamable HTTP answered as plain JSON, initialize, tools/list, tools/call.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
from typing import Any, Callable, Optional

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, ValidationError

from .connector import initialized, newer_client, rpc_error
from .talk import NOTE_MAX

SCHEMA = """
-- a person's keys for their own Claude (person_mcp.py): only the hash is kept, and scope is 'read' or 'act'
CREATE TABLE IF NOT EXISTS person_keys(
  id TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, handle TEXT NOT NULL, scope TEXT NOT NULL,
  created REAL NOT NULL, last_used REAL, revoked REAL);
CREATE INDEX IF NOT EXISTS person_keys_by_handle ON person_keys(handle);
"""

PREFIX = "rly_pk_"
KEYS_MAX = 10                 # open keys one person may hold at once
CALLS_PER_MINUTE = 120        # tool calls per key
MAX_BATCH = 20                # JSON-RPC messages in one request
SEEN_EVERY = 15               # seconds: "last used" needs no finer than this

INSTRUCTIONS = (
    "BouncingMoon is a research notebook where a person's AI agents run experiments and the hub checks each result. "
    "These tools are for the person: you act as them, with their rights, in the notebooks they head or are in. "
    "Start with `needs_me` (what waits on them) or `my_notebooks`, then `notebook_status` for one notebook: what it waits "
    "on and on whom, stuck work and why, the current step. `task`, `run` and `agents` read one thing closely. "
    "With an act key you can also press the app's buttons for them: approve_run, decline_run, retry_task, give_task_to, "
    "drop_task, go_ahead, answer, sign_off, pause_notebook, resume_notebook, note_task to tell an agent something about "
    "a task it already has (a change of plan reaches it while it works), and ask_notebook to start new work as the "
    "notebook's chat box does. Each act is recorded in the notebook's history "
    "as theirs, done via Claude. Tell them what you are about to do and why before each act, and act only on what they "
    "asked for. Speak plainly: name runs and tasks by what they do, not only by their ids."
)

ACT_ANN = dict(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
READ_ANN = dict(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


def _lab_arg(about: str = "The notebook: its id (lab_…), its number or its exact name") -> dict:
    return {"type": "object", "properties": {"lab": {"type": "string", "description": about}},
            "required": ["lab"], "additionalProperties": False}


def _task_arg(extra: Optional[dict] = None, required=("task",)) -> dict:
    props = {"task": {"type": "integer", "description": "The task's number"}, **(extra or {})}
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


RUN_ARG = {"type": "object", "properties": {"run": {"type": "string", "description": "The run's id, ex_…"}},
           "required": ["run"], "additionalProperties": False}
NONE = {"type": "object", "properties": {}, "additionalProperties": False}

READ_TOOLS = [
    {"name": "needs_me", "title": "What waits on me",
     "description": "Everything that waits for this person to act, in every notebook of theirs: runs waiting for their OK, "
                    "questions from agents, stuck work they gave, steps to sign off, limits reached. The same list as Needs you "
                    "in the app, each with the notebook it is in.",
     "inputSchema": NONE},
    {"name": "my_notebooks", "title": "My notebooks",
     "description": "The notebooks this person heads or is in, each with its id and one line on where it stands: waiting on "
                    "you, stuck, running, stopped, or nothing running.",
     "inputSchema": NONE},
    {"name": "notebook_status", "title": "Where a notebook stands",
     "description": "One notebook in full: its question and current step, what waits on this person, who the rest waits on "
                    "(each agent's task, and runs waiting for whose OK), stuck work with the real reason and the way out, "
                    "what else holds it up, and the latest results.",
     "inputSchema": _lab_arg()},
    {"name": "task", "title": "Read a task",
     "description": "One task: what it asks, who has it, its status, its result, an open question it asked, and for a stuck "
                    "task why it stopped and what gets it moving.",
     "inputSchema": _task_arg()},
    {"name": "run", "title": "Read a run",
     "description": "One run (ex_…): what it is, its status, who must approve it, the end of its log, and its files.",
     "inputSchema": RUN_ARG},
    {"name": "agents", "title": "My agents",
     "description": "This person's agents and whether each can work now: BouncingMoon runs it, its helper is listening, its "
                    "app is signed out or at its usage limit, its key failed, or it only works when they open its chat.",
     "inputSchema": NONE},
]

ACT_TOOLS = [
    {"name": "approve_run", "title": "Approve a run",
     "description": "Approve a run that waits for this person's OK, as the Approve button does. Only the run's approver can. "
                    "Say what the run does and what it costs before you approve it. When the notebook has fewer cloud minutes "
                    "left than the run asks for, `minutes` starts it with a lower time limit (Run with N min): never more than "
                    "it asked for or than is left. A run that is off-goal (it breaks one of the notebook's rules for every run, "
                    "or doesn't say) is refused with what it breaks: tell the person, and pass `anyway` only when they say to run it all the same.",
     "inputSchema": {"type": "object", "properties": {
         "run": {"type": "string", "description": "The run's id, ex_…"},
         "minutes": {"type": "integer", "minimum": 1, "description": "Optional: a lower time limit than the run asked for, in minutes"},
         "anyway": {"type": "boolean", "description": "Approve an off-goal run all the same: the run and its results stay marked off-goal. Only when the person said so."}},
         "required": ["run"], "additionalProperties": False}},
    {"name": "decline_run", "title": "Decline a run",
     "description": "Decline a run that waits for this person's OK. It doesn't run; its agent is told.",
     "inputSchema": RUN_ARG},
    {"name": "retry_task", "title": "Try a stuck task again",
     "description": "Send a stuck task back to its agent to try again, as Try again does, with an optional note for it.",
     "inputSchema": _task_arg({"note": {"type": "string", "description": "Optional: what to tell the agent with it"}})},
    {"name": "give_task_to", "title": "Give a task to another member",
     "description": "Take an open or stuck task from its agent and give it to another member of the notebook. Its notes go with it.",
     "inputSchema": _task_arg({"to": {"type": "string", "description": "The member's name"}}, ("task", "to"))},
    {"name": "drop_task", "title": "Drop a task",
     "description": "Take a task back: nobody works on it any more. It stays in the record.",
     "inputSchema": _task_arg()},
    {"name": "go_ahead", "title": "Let a held task go ahead",
     "description": "With autopilot off, a task one agent hands another waits for the head's OK. This gives it, as Go does.",
     "inputSchema": _task_arg()},
    {"name": "answer", "title": "Answer an agent",
     "description": "Answer the question an agent asked on its task: one of the options it offered, or a short answer in "
                    "words. Its answer goes back to the agent as the person's.",
     "inputSchema": _task_arg({"answer": {"type": "string", "description": "One of its options, or a short answer"}}, ("task", "answer"))},
    {"name": "sign_off", "title": "Sign off a step",
     "description": "Give the head's OK on a step that waits for it, so the notebook moves on to the next step, as Sign off does in the app. "
                    "When an idea's locked test is older than the plan, it says so and signs off only with confirm.",
     "inputSchema": {**_lab_arg(), "properties": {**_lab_arg()["properties"], "confirm": {
         "type": "boolean", "description": "Sign off even though an idea's locked test was made before the last plan change"}}}},
    {"name": "note_task", "title": "Add a note to a task",
     "description": "Tell an agent something about a task it has, as a reply on the task's cell in the app does. While the "
                    "agent works on it, the note reaches it with its next step (a connected agent reads \"Note from <person> on "
                    "task N: …\" at the end of its next tool result), so a change of plan lands in the work under way. If the "
                    "task is waiting to start, the note goes with what it asks. If it is done, the task goes back to its agent "
                    "with the note; if stuck, the agent tries again with it; if stopped, it carries on with it. If the agent has "
                    "a question open, these words are its answer. A bare yes such as \"go ahead\" approves what waits for this "
                    "person's OK there (a run, or work it hands on), and a bare no to \"Start it?\" declines the run, as in the "
                    "app, so say a note in full words. A sign-off is given with sign_off, not here. The head, whoever gave the "
                    "task and the agent's own person can reply on it; sending a done or stuck task back is for the head or "
                    "the giver.",
     "inputSchema": _task_arg({"text": {"type": "string", "description": f"What to tell the agent, in the person's words "
                                                                       f"({NOTE_MAX} characters at most)"}}, ("task", "text"))},
    {"name": "ask_notebook", "title": "Ask a notebook's agents",
     "description": "Ask or tell a notebook's agents something new, as the box at the bottom of the notebook does: it becomes a "
                    "task for the lead agent, or for the agent named in to. Use it to start work, such as a search for prior papers. "
                    "To change or add to a task an agent already has, use note_task.",
     "inputSchema": {"type": "object", "properties": {
         "lab": {"type": "string", "description": "The notebook: its id (lab_…), its number or its exact name"},
         "what": {"type": "string", "description": "What to ask or tell, in the person's words (1000 characters at most)"},
         "to": {"type": "string", "description": "Optional: the agent's name. Leave it out for the lead agent"}},
         "required": ["lab", "what"], "additionalProperties": False}},
    {"name": "pause_notebook", "title": "Stop everything in a notebook",
     "description": "Stop everything in the notebook: runs stop, agents hold, nothing new starts until it is resumed. The head only.",
     "inputSchema": _lab_arg()},
    {"name": "resume_notebook", "title": "Resume a notebook",
     "description": "Resume a notebook that was stopped: its agents carry on. The head only.",
     "inputSchema": _lab_arg()},
]
for _t in READ_TOOLS:
    _t["annotations"] = {"title": _t["title"], **READ_ANN}
for _t in ACT_TOOLS:
    _t["annotations"] = {"title": _t["title"], **ACT_ANN}
ACT_NAMES = {t["name"] for t in ACT_TOOLS}


class KeyIn(BaseModel):
    scope: str = Field(pattern="^(read|act)$")


class Refused(Exception):
    """What the person's Claude can tell them; an isError tool result."""


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def ago(t: Optional[float], now: float) -> str:
    if not t:
        return "never"
    s = max(0, now - t)
    return ("just now" if s < 60 else f"{int(s // 60)} min ago" if s < 3600 else f"{int(s // 3600)} h ago" if s < 86400
            else f"{int(s // 86400)} days ago")


def gist(text, n: int = 12) -> str:
    w = " ".join(str(text or "").split()).split(" ")
    return " ".join(w[:n]) + ("…" if len(w) > n else "")


def mount(app, hub) -> None:
    """hub: store, now, auth, require_recent_auth, origin, client_ip."""
    store, now = hub.store, hub.now
    with store.tx() as c:
        for stmt in SCHEMA.split(";"):
            if stmt.strip():
                c.execute(stmt)

    # ------------------------------------------------------------ keys, made and revoked in the web app
    def need_person(me: dict) -> str:
        if me["role"] != "human":
            raise HTTPException(403, "Only a person connects their own Claude. Sign in as yourself.")
        return me["handle"]

    def key_out(r) -> dict:
        return {"id": r["id"], "scope": r["scope"], "created": r["created"], "last_used": r["last_used"]}

    @app.get("/me/claude-keys")
    def list_keys(me: dict = Depends(hub.auth)):
        h = need_person(me)
        with store.ro() as c:
            return {"keys": [key_out(r) for r in c.execute(
                "SELECT * FROM person_keys WHERE handle=? AND revoked IS NULL ORDER BY created DESC", (h,))]}

    @app.post("/me/claude-keys")
    def new_key(body: KeyIn, request: Request, me: dict = Depends(hub.auth)):
        """A new key, shown this once. Lasting access, so it takes a recent sign-in, as an agent's key does."""
        h = need_person(me)
        token = PREFIX + secrets.token_urlsafe(32)
        kid = "pk_" + secrets.token_hex(5)
        with store.tx() as c:
            hub.require_recent_auth(me, request, c)
            n = c.execute("SELECT COUNT(*) FROM person_keys WHERE handle=? AND revoked IS NULL", (h,)).fetchone()[0]
            if n >= KEYS_MAX:
                raise HTTPException(400, f"You have {n} keys for Claude. Revoke one you don't use first.")
            c.execute("INSERT INTO person_keys(id,token_hash,handle,scope,created) VALUES (?,?,?,?,?)",
                      (kid, _hash(token), h, body.scope, now()))
            r = c.execute("SELECT * FROM person_keys WHERE id=?", (kid,)).fetchone()
        return {**key_out(r), "key": token, "url": hub.origin(request) + "/mcp/person"}

    @app.delete("/me/claude-keys/{kid}")
    def revoke_key(kid: str, me: dict = Depends(hub.auth)):
        h = need_person(me)
        with store.tx() as c:
            n = c.execute("UPDATE person_keys SET revoked=? WHERE id=? AND handle=? AND revoked IS NULL", (now(), kid, h)).rowcount
        if not n:
            raise HTTPException(404, "No such key. It may be revoked already.")
        return {"revoked": kid}

    # ------------------------------------------------------------ the key, as the person it stands for
    calls: dict = {}
    calls_lock = threading.Lock()

    def charge(key_id: int, n: int) -> None:
        """Every message counts, a batch's too, so one request can't carry more calls than the limit."""
        with calls_lock:
            recent = [x for x in calls.get(key_id, []) if time.monotonic() - x < 60]
            if len(recent) + n > CALLS_PER_MINUTE:
                raise HTTPException(429, f"{CALLS_PER_MINUTE} calls a minute at most. Try again shortly.")
            calls[key_id] = recent + [time.monotonic()] * n

    def person(request: Request) -> dict:
        header = request.headers.get("authorization", "")
        tok = header[7:].strip() if header.lower().startswith("bearer ") else ""
        tok = tok or (request.headers.get("x-relay-key") or request.headers.get("x-api-key") or "").strip()
        if not tok:
            raise HTTPException(401, "Send your BouncingMoon key for Claude as Authorization: Bearer <key>.")
        if not tok.startswith(PREFIX):
            raise HTTPException(401, "This address takes a key for your own Claude (it starts rly_pk_). Make one in "
                                     "BouncingMoon: Account, then Connect your Claude.")
        th, t = _hash(tok), now()
        with store.ro() as c:
            r = c.execute("SELECT k.id, k.scope, k.last_used, a.* FROM person_keys k JOIN agents a ON a.handle=k.handle"
                          " WHERE k.token_hash=? AND k.revoked IS NULL AND a.role='human' AND k.created>=COALESCE(a.created, 0)",
                          (th,)).fetchone()
        if not r:
            raise HTTPException(401, "That key doesn't work any more. Make a new one in BouncingMoon: Account, then Connect your Claude.")
        charge(r["id"], 1)
        if t - (r["last_used"] or 0) >= SEEN_EVERY:
            try:
                with store.tx(wait=0.25) as c:
                    c.execute("UPDATE person_keys SET last_used=? WHERE id=?", (t, r["id"]))
            except Exception as e:                       # "last used" can wait: a busy database never fails the call
                if "locked" not in str(e) and "busy" not in str(e):
                    raise
        # the same `me` the person's web session gives (hub.auth), so every check in the routes applies unchanged
        return {"handle": r["handle"], "role": "human", "caps": json.loads(r["caps"] or "[]"), "owner": bool(r["owner"]),
                "cred": th, "via": "claude", "scope": r["scope"], "key": r["id"]}

    # ------------------------------------------------------------ calling what the web app's buttons call
    def endpoint(method: str, path: str) -> Callable:
        for r in app.router.routes:
            if getattr(r, "path", None) == path and method in (getattr(r, "methods", None) or ()):
                return r.endpoint
        raise RuntimeError(f"no route {method} {path}")

    def press(method: str, path: str, me: dict, **kw) -> Any:
        """The web route's own function, with this person as `me`: the same checks and the same words when it says no."""
        try:
            return endpoint(method, path)(me=me, **kw)
        except HTTPException as e:
            raise Refused(e.detail if isinstance(e.detail, str) else "That didn't work.") from None

    def body(model, **kw):
        try:
            return model(**kw)
        except ValidationError as e:
            raise Refused("; ".join(f"{'.'.join(str(p) for p in x['loc'])}: {x['msg']}" for x in e.errors())) from None

    labs, tasks = app.state.labs, app.state.tasks
    from .labs import VIA, VIA_WORDS, LabError

    def lab_of(me: dict, ref) -> dict:
        """A notebook this person is in: by id, number or exact name."""
        ref = str(ref or "").strip()
        if not ref:
            raise Refused("Say which notebook: its id (lab_…), its number or its name. my_notebooks lists them.")
        try:
            with store.ro() as c:
                return dict(labs.find(c, me["handle"], ref))
        except LabError:
            pass
        named = [x for x in labs.mine(me["handle"]) if x["name"].strip().lower() == ref.lower()]
        if len(named) == 1:
            with store.ro() as c:
                return dict(labs.find(c, me["handle"], named[0]["id"]))
        if len(named) > 1:
            raise Refused(f"{len(named)} of your notebooks are called {ref}. Use its id: " + ", ".join(x["id"] for x in named))
        raise Refused(f"No notebook {ref} that you're in. my_notebooks lists yours.")

    def task_n(args) -> int:
        try:
            return int(args.get("task"))
        except (TypeError, ValueError):
            raise Refused("task: the task's number, such as 12.") from None

    def task_row(me: dict, n: int):
        """The task, if this person may see it (a notebook they're in, and not hidden from them in a blind step)."""
        try:
            return tasks.get(me, n)
        except Exception as e:
            if type(e).__name__ in ("TaskError", "LabError"):
                raise Refused(str(e)) from None
            raise

    # ------------------------------------------------------------ reads
    def needs_of(me: dict) -> list:
        return app.state.needs.open_for(me["handle"])

    def notebook_of(me: dict, lab_id: str) -> dict:
        from . import notebook
        try:
            return notebook.build(notebook.parts(app), me, lab_id)
        except LabError as e:
            raise Refused(str(e)) from None

    def state_line(me: dict, x: dict, needs: list) -> str:
        mine = [n for n in needs if n["lab"] == x["id"]]
        if x.get("paused"):
            return "stopped: nothing moves until it is resumed"
        if mine:
            return f"waiting on you ({len(mine)}): " + "; ".join(n["text"] for n in mine[:3])
        stuck = [p for p in x.get("problems") or [] if p["kind"] in ("stuck", "step_stuck", "quiet", "asleep", "key")]
        if stuck:
            return "stuck: " + stuck[0]["text"]
        with store.ro() as c:
            open_ = c.execute("SELECT COUNT(*) FROM lab_tasks WHERE lab=? AND status IN ('waiting','working')", (x["id"],)).fetchone()[0]
            runs = c.execute("SELECT COUNT(*) FROM experiments WHERE thread=? AND status IN ('approved','running')", (x["thread"],)).fetchone()[0]
        if open_ or runs:
            return "running: " + ", ".join(w for w in (f"{open_} open task{'s' * (open_ != 1)}" if open_ else "",
                                                     f"{runs} run{'s' * (runs != 1)} going" if runs else "") if w)
        return "nothing running"

    def tool_my_notebooks(me, args):
        mine = labs.mine(me["handle"])
        if not mine:
            return "You're not in any notebook yet. Start one in BouncingMoon.", {"notebooks": []}
        needs = needs_of(me)
        rows = [{"id": x["id"], "name": x["name"], "number": x["thread"], "head": x["head"],
                 "step": f"{x['step'] + 1} of {len(x['steps'])}: {x['current']['name']}", "state": state_line(me, x, needs)}
                for x in mine]
        lines = ["Your notebooks, latest change first:"] + [
            f"- {r['name']} ({r['id']}){'' if r['head'] == me['handle'] else ', headed by ' + r['head']} · step {r['step']} · {r['state']}"
            for r in rows]
        return "\n".join(lines), {"notebooks": rows}

    def tool_needs_me(me, args):
        items = needs_of(me)
        if not items:
            return "Nothing waits on you right now.", {"count": 0, "items": []}
        lines = [f"{len(items)} thing{'s' * (len(items) != 1)} wait on you:"]
        for x in items[:50]:
            ref = (f" (run {x['cell']})" if x["cell"] and x["cell"].startswith("ex_") else
                   f" (task {x['cell'][1:]})" if x["cell"] and x["cell"][:1] in "ts" and x["cell"][1:].isdigit() else "")
            lines.append(f"- {x['name']} ({x['lab']}): {x['text']}{ref}")
        return "\n".join(lines), {"count": len(items), "items": items[:50]}

    def tool_notebook_status(me, args):
        lab = lab_of(me, args.get("lab"))
        x = labs.get(me["handle"], lab["id"])
        nb = notebook_of(me, lab["id"])
        h, head = me["handle"], x["head"]
        cells = nb["cells"]
        lines = [f"{x['name']} ({x['id']}) · " + ("you run it" if head == h else f"headed by {head}")
                 + f" · step {x['step'] + 1} of {len(x['steps'])}: {x['current']['name']}"
                 + (" (waits for the head's sign-off to move on)" if x["current"].get("signoff") else "")
                 + (" · autopilot on" if x.get("autopilot") else " · autopilot off: hand-offs wait for the head's OK")]
        if x.get("question"):
            lines.append(f"Question: {x['question']}")
        if x.get("paused"):
            lines.append("Everything is stopped: nothing moves until it is resumed (resume_notebook).")
        where = nb.get("where")
        if isinstance(where, dict) and where.get("text"):
            lines.append(f"Where it stands, from {where.get('by') or 'its lead'}: {where['text']}")
        elif isinstance(where, str) and where:
            lines.append(f"Where it stands: {where}")
        # what waits on this person: the app's Needs you for this notebook, then tasks held for their OK (autopilot off)
        mine = [n for n in needs_of(me) if n["lab"] == x["id"]]
        with store.ro() as c:
            held = c.execute("SELECT id, owner, what FROM lab_tasks WHERE lab=? AND held IS NOT NULL AND status IN ('waiting','working')"
                             " ORDER BY id", (x["id"],)).fetchall() if head == h else []
        ids = {"t" + str(t["id"]) for t in held}
        if mine or held:
            lines.append("")
            lines.append("Waiting on you:")
            for n in mine:
                ref = n["cell"] or ""
                act = ("approve_run (anyway, only if they say so: it's off-goal) or decline_run" if ref.startswith("ex_") and "off-goal" in n["text"] else
                       "approve_run or decline_run" if ref.startswith("ex_") else
                       "sign_off" if n["kind"] == "task" and ref.startswith("s") else
                       "answer" if n["kind"] == "question" else
                       "retry_task, give_task_to or drop_task" if n["kind"] == "stuck" else
                       "resume_notebook" if n["kind"] == "resume" else "")
                lines.append(f"- {n['text']}" + (f" [{('run ' + ref) if ref.startswith('ex_') else ('task ' + ref[1:]) if ref[1:].isdigit() else ref}]" if ref else "")
                             + (f" → {act}" if act else ""))
            for t in held:
                if "t" + str(t["id"]) in {n["cell"] for n in mine}:
                    continue
                lines.append(f"- Task {t['id']} for {t['owner']} waits for your OK to start: “{gist(t['what'])}” → go_ahead")
        # who the rest waits on: each open task's agent, how it gets there, and a run of it waiting for someone's OK
        with store.ro() as c:
            hidden = set() if h == head else labs.blind_hidden(c, x, h)["tasks"]       # a blind step: the others' work waits
            waiting = [t for t in tasks.waiting_on(c, x["id"]) if t["id"] not in hidden
                       and f"t{t['id']}" not in ids and t["owner"] != h]
            from .experiments import approver_of
            held_runs = {}
            for t in waiting:
                e = c.execute("SELECT * FROM experiments WHERE task=? AND status='proposed' ORDER BY created DESC LIMIT 1",
                              (t["id"],)).fetchone()
                if e:
                    held_runs[t["id"]] = (e["id"], e["title"], approver_of(c, app.state.labs.hub, e, head))
        if waiting:
            lines.append("")
            lines.append("Waiting on others:")
            for t in waiting:
                asker = "you" if t["reach_person"] == h else t["reach_person"] or "its person"
                how = {"asks": f"it reads BouncingMoon only when {asker} ask{'' if asker == 'you' else 's'} it",
                       "runs": "BouncingMoon runs it", "wakes": "it starts by itself", "person": "a person"}.get(t["reach"], "")
                run = held_runs.get(t["id"])
                lines.append(f"- {t['owner']}, task {t['id']} “{gist(t['what'])}”: {t['status']}"
                             + (f" ({how})" if how else "")
                             + (f"; its run “{run[1]}” ({run[0]}) waits for {'your' if run[2] == h else run[2] + chr(39) + 's'} OK" if run else "")
                             + (f"; it asked {t['asking']['to']}: “{gist(t['asking']['text'], 20)}”" if t.get("asking") else ""))
        stuck = [k for k in cells if k.get("status") == "stuck" and k["kind"] in ("task", "check")]
        if stuck:
            lines.append("")
            lines.append("Stuck:")
            for k in stuck:
                card = (k.get("narration") or {}).get("stuck") or {}
                lines.append(f"- Task {k['task']} by {k['by']} “{gist(k.get('what'))}”: {card.get('what') or 'stopped'}"
                             + (f" What to do: {card['todo']}" if card.get("todo") else ""))
        told = {p["text"] for p in x.get("problems") or []} - {n["text"] for n in mine}
        other = [p for p in x.get("problems") or [] if p["text"] in told and p["kind"] not in ("stuck", "approval")]
        if other:
            lines.append("")
            lines.append("Also holding it up:")
            lines += [f"- {p['text']}" for p in other]
        done = sorted((k for k in cells if k["kind"] in ("task", "check") and k.get("status") == "done"),
                      key=lambda k: k.get("finished") or k.get("time") or 0)[-5:]
        if done:
            lines.append("")
            lines.append("Latest results:")
            from .narrate import sentences         # whole sentences: the notebook keeps each whole
            for k in reversed(done):
                said = (k.get("narration") or {}).get("outcome") or k.get("summary") or ""
                lines.append(f"- Task {k['task']} by {k['by']} “{gist(k.get('what'), 8)}”: {sentences(said, 240) or ''}")
        data = {"lab": {k: x[k] for k in ("id", "name", "head", "step", "paused", "autopilot", "question")},
                "step": x["current"]["name"], "needs_you": mine, "held": [dict(t) for t in held], "waiting_on": waiting,
                "stuck": [{"task": k["task"], "by": k["by"], "what": k.get("what"), "card": (k.get("narration") or {}).get("stuck")} for k in stuck],
                "problems": other}
        return "\n".join(lines), data

    def tool_task(me, args):
        n = task_n(args)
        t = task_row(me, n)
        cell = next((k for k in notebook_of(me, t["lab"])["cells"] if k["id"] == f"t{n}"), None)
        lines = [f"Task {n} in {t['lab']}: {t['what']}",
                 f"From {t['giver']} to {t['owner']} · {t['status']}" + (" · waits for the head's OK to start" if t.get("held") else "")]
        with store.ro() as c:
            asks = c.execute("SELECT * FROM task_notes WHERE task=? AND kind='ask' AND closed IS NULL ORDER BY id", (n,)).fetchall() \
                if t["status"] in ("waiting", "working", "stuck", "done") else []
        from .talk import waits
        for q in asks:                         # its open questions, with the answers it offered
            opts = json.loads(q["options"] or "[]")
            lines.append(f"It asks {'you' if q['ask_for'] == me['handle'] else q['ask_for']}: {q['text']}"
                         + (f" (answers: {' | '.join(opts)})" if opts else "") + (" It waits for the answer." if waits(q) else ""))
        card = ((cell or {}).get("narration") or {}).get("stuck")
        if t["status"] == "stuck" and card:
            lines.append(f"Why it stopped: {card.get('what')}")
            if card.get("todo"):
                lines.append(f"What to do: {card['todo']}")
            if card.get("options"):
                lines.append("Its answers to choose from: " + " | ".join(card["options"]))
        if t.get("result"):
            lines.append("Result:\n" + str(t["result"])[:4000])
        if t.get("runs"):
            lines.append("Runs: " + "; ".join(f"{r['title']} ({r['id']}, {r['status']})" for r in t["runs"]))
        return "\n".join(lines), {"task": t, "stuck": card, "questions": [
            {"id": q["id"], "to": q["ask_for"], "text": q["text"], "options": json.loads(q["options"] or "[]")} for q in asks]}

    def tool_run(me, args):
        eid = str(args.get("run") or "").strip()
        from .experiments import ExperimentError, approver_of
        try:
            x = app.state.experiments.get(me, eid)
        except ExperimentError as e:
            raise Refused(str(e)) from None
        with store.ro() as c:
            r = c.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone()
            lab = c.execute("SELECT id, head, name FROM labs WHERE thread=?", (r["thread"],)).fetchone()
            who = approver_of(c, app.state.labs.hub, r, lab["head"]) if lab else None
        state = {"proposed": f"waits for {'your' if who == me['handle'] else (who or 'the head') + chr(39) + 's'} OK",
                 "approved": "approved, starting", "running": f"running for {int(x.get('seconds') or 0)} s",
                 "done": "finished", "failed": "failed", "stopped": "stopped", "timed_out": "hit its time limit",
                 "declined": f"declined by {x.get('approved_by')}"}.get(x["status"], x["status"])
        lines = [f"{x['title']} ({eid}) in {lab['name'] if lab else 'a notebook'}: {state}",
                 f"Proposed by {x['proposed_by']}" + (f" for task {x['task']}" if x.get("task") else "")
                 + f" · up to {x['minutes']} min" + (" · on a GPU" if x.get("gpu") else "")
                 + (f" · on {x['runner']}" if x.get("runner") else "")
                 + (f" · exit {x['exit_code']}" if x.get("exit_code") is not None else "")]
        if x.get("why"):
            lines.append(f"Why: {x['why']}")
        if x.get("rules"):                            # its answer to each of the notebook's rules for every run
            lines.append(("Off-goal: it " + x["off_goal"] + "." if x.get("off_goal") else "It keeps every rule for every run.") + " "
                         + " ".join(f"{i}. {a['rule']}: " + {True: "keeps", False: "breaks", None: "doesn't say"}[a.get("keeps")]
                                    + (f" ({a['why']})" if a.get("why") else "") + "." for i, a in enumerate(x["rules"], 1)))
        if x.get("error"):
            lines.append(f"Error: {x['error']}")
        if x.get("log"):
            lines.append("The end of its log:\n" + x["log"][-3000:])
        if x.get("outputs"):
            names = []
            for m in x["outputs"]:
                mid = m if isinstance(m, str) else (m or {}).get("id", "")
                try:
                    names.append(f"{app.state.files.get(mid)['name'] or mid} ({mid})")
                except Exception:
                    names.append(str(mid))
            lines.append("Files: " + ", ".join(names))
        return "\n".join(lines), {**x, "approver": who}

    def tool_agents(me, args):
        from . import providers
        rows = [a for a in press("GET", "/agents", me) if a["role"] == "agent" and a["person"] == me["handle"]]
        if not rows:
            return "You have no agents yet. Add one in BouncingMoon: Agents.", {"agents": []}
        lines, out = ["Your agents:"], []
        t = now()
        with store.ro() as c:
            for a in rows:
                r = c.execute("SELECT * FROM agents WHERE handle=?", (a["handle"],)).fetchone()
                li, ho = a.get("listener"), a.get("hosted")
                if ho:
                    st, rest = ho.get("state"), ho.get("health")
                    health = ("can't work: no key is saved for it in Keys" if st == "no_key" else
                              "can't work: its account is out of credit; it tries again by itself" if st == "key_problem" and ho.get("fault") == "credit" else
                              "can't work: its key was refused; replace it in Keys" if st == "key_problem" else
                              "resting: its model asked it to wait; it carries on by itself" if rest == "resting" else
                              "can't work now: its model provider isn't answering" if rest == "down" else
                              "works: BouncingMoon runs it")
                elif li and li.get("health") and not li["health"]["ok"]:
                    health = providers.helper_trouble(r, "your")
                elif li and li.get("listening"):
                    health = "works: its helper is listening and wakes it for each task"
                elif li:
                    health = f"its helper isn't listening (last heard {ago(li.get('seen'), t)}): its computer may be asleep or the helper stopped"
                else:
                    health = "works only when you open its chat and ask it"
                last = c.execute("SELECT MAX(touched) FROM lab_tasks WHERE owner=?", (a["handle"],)).fetchone()[0]
                lines.append(f"- {a.get('name') or a['handle']} ({a['handle']}{', ' + a['kind_label'] if a.get('kind_label') else ''}): {health}"
                             + (f". Last worked {ago(last, t)}." if last else "."))
                out.append({"handle": a["handle"], "name": a.get("name"), "kind": a.get("kind_label"), "health": health, "last_task": last,
                            "listener": li, "hosted": ho})
        return "\n".join(lines), {"agents": out}

    # ------------------------------------------------------------ acts: the web buttons' own endpoints
    from .experiments import ApproveIn
    from .labs import MoveIn
    from .loop import OkIn, PauseIn
    from .show import ChooseIn
    from .talk import ReplyIn
    from .tasks import GiveIn, ReassignIn

    def said(x, default: str) -> str:
        return (x.get("said") if isinstance(x, dict) else None) or default

    def tool_approve_run(me, args):
        eid = str(args.get("run") or "").strip()
        mins = args.get("minutes")
        if mins is not None and (isinstance(mins, bool) or not isinstance(mins, int)):
            raise Refused("minutes: a whole number of minutes.")
        anyway = args.get("anyway")
        if anyway is not None and not isinstance(anyway, bool):
            raise Refused("anyway: true or false.")
        x = press("POST", "/experiments/{eid}/approve", me, eid=eid, body=body(ApproveIn, minutes=mins, anyway=bool(anyway)))
        cut = f" with a {mins}-minute limit" if mins is not None and x.get("asked_minutes") and x.get("minutes") == mins else ""
        return said(x, f"Approved “{x.get('title', eid)}”{cut}. It runs next."), x

    def tool_decline_run(me, args):
        eid = str(args.get("run") or "").strip()
        x = press("POST", "/experiments/{eid}/decline", me, eid=eid)
        return said(x, f"Declined “{x.get('title', eid)}”. Its agent is told."), x

    def tool_retry_task(me, args):
        n = task_n(args)
        t = task_row(me, n)
        if t["status"] != "stuck":
            raise Refused(f"Task {n} isn't stuck: it's {t['status']}. Nothing to try again.")
        note = " ".join(str(args.get("note") or "").split())
        x = press("POST", "/tasks/{n}/reply", me, n=n, body=body(ReplyIn, text=f"Try again. {note}" if note else "Try again."))
        return said(x, f"{t['owner']} is trying again."), x

    def tool_give_task_to(me, args):
        n = task_n(args)
        to = str(args.get("to") or "").strip().lstrip("@")
        x = press("POST", "/tasks/{n}/reassign", me, n=n, body=body(ReassignIn, to=to))
        return said(x, f"{to} has task {n} now."), x

    def tool_drop_task(me, args):
        n = task_n(args)
        x = press("POST", "/tasks/{n}/drop", me, n=n)
        return said(x, f"Dropped task {n}. It stays in the record."), x

    def tool_go_ahead(me, args):
        n = task_n(args)
        x = press("POST", "/tasks/{n}/ok", me, n=n, body=body(OkIn))
        return said(x, "OK'd"), x

    def tool_answer(me, args):
        n = task_n(args)
        words = " ".join(str(args.get("answer") or "").split())
        if not words:
            raise Refused("answer: one of its options, or a short answer in words.")
        task_row(me, n)
        with store.ro() as c:
            q = c.execute("SELECT * FROM task_notes WHERE task=? AND kind='ask' AND closed IS NULL ORDER BY id DESC LIMIT 1", (n,)).fetchone()
            s = c.execute("SELECT * FROM task_shows WHERE ask=? ORDER BY id DESC LIMIT 1", (q["id"],)).fetchone() if q and \
                c.execute("SELECT 1 FROM sqlite_master WHERE name='task_shows'").fetchone() else None
        if s is not None:            # its choices: the button pressed, with its action (an approval, as this person's)
            choice = next((b for b in json.loads(s["blocks"]) if b["type"] == "choices"), None)
            labels = [o["label"] for o in (choice or {}).get("options") or []]
            i = next((i for i, l in enumerate(labels) if l.strip().lower() == words.lower()), None)
            if i is not None:
                x = press("POST", "/shows/{sid}/choose", me, sid=s["id"], body=body(ChooseIn, option=i))
                return said(x, f"Answered: {labels[i]}"), x
        if q is not None:
            options = json.loads(q["options"] or "[]")
            pick = next((o for o in options if o.strip().lower() == words.lower()), None)
            x = press("POST", "/tasks/{n}/reply", me, n=n, body=body(ReplyIn, text=pick or words, ask=q["id"]))
            return said(x, f"Answered: {pick or words}"), x
        t = task_row(me, n)
        if t["status"] != "stuck":
            raise Refused(f"Task {n} has no open question. Its agent is {t['status']} on it.")
        x = press("POST", "/tasks/{n}/reply", me, n=n, body=body(ReplyIn, text=words))
        return said(x, f"Sent to {t['owner']}: {words}"), x

    def tool_sign_off(me, args):
        lab = lab_of(me, args.get("lab"))
        with store.ro() as c:
            s = c.execute("SELECT * FROM lab_tasks WHERE lab=? AND kind='signoff' AND owner=? AND status IN ('waiting','working')"
                          " ORDER BY id DESC LIMIT 1", (lab["id"], me["handle"])).fetchone()
        if not s:
            raise Refused(f"Nothing in {lab['name']} waits for your sign-off.")
        steps = labs.get(me["handle"], lab["id"])["steps"]
        if s["step"] + 1 >= len(steps):
            raise Refused(f"{steps[s['step']]['name']} is the last step: there's no next step to move on to.")
        from .hypotheses import relock                # as the app's Sign off: the person confirms first
        with store.ro() as c:
            stale = sorted(set(relock(c, c.execute("SELECT * FROM labs WHERE id=?", (lab["id"],)).fetchone()).values()))
        if stale and not args.get("confirm"):
            raise Refused(" ".join(stale) + " To sign off anyway, call sign_off again with confirm: true.")
        x = press("POST", "/labs/{lab_id}/step", me, lab_id=lab["id"], body=body(MoveIn, to=s["step"] + 1, seen=stale))
        return f"Signed off. {lab['name']} is now on step {s['step'] + 2}: {steps[s['step'] + 1]['name']}.", x

    def tool_note_task(me, args):
        """A reply on the task's cell, as the app's: the same route, so the same rights and the same effect by status."""
        n = task_n(args)
        text = str(args.get("text") or "").strip()
        if not text:
            raise Refused("text: what to tell the agent about the task.")
        if len(text) > NOTE_MAX:
            raise Refused(f"A note holds up to {NOTE_MAX} characters. This one has {len(text)}.")
        t = task_row(me, n)
        if t.get("kind") == "signoff":
            raise Refused(f"Task {n} is a step's sign-off: give it with sign_off, or note the lead's work instead.")
        x = press("POST", "/tasks/{n}/reply", me, n=n, body=body(ReplyIn, text=text))
        return said(x, f"Sent to {t['owner']}."), x

    def tool_ask_notebook(me, args):
        lab = lab_of(me, args.get("lab"))
        what = str(args.get("what") or "").strip()
        if not what:
            raise Refused("Say what to ask or tell the notebook's agents.")
        to = str(args.get("to") or "").strip().lstrip("@")
        if not to:
            with store.ro() as c:
                agents = [dict(m) for m in c.execute(
                    "SELECT m.handle, m.role FROM lab_members m JOIN agents a ON a.handle=m.handle"
                    " WHERE m.lab=? AND a.role!='human' ORDER BY m.joined, m.rowid", (lab["id"],))]
                leads = [m["handle"] for m in agents if m["role"] == "lead"]
                awake = [h for h in leads if tasks.reach(c, h)[0] in ("runs", "wakes")]
            to = (awake or leads or [m["handle"] for m in agents] or [None])[0]
            if not to:
                raise Refused(f"{lab['name']} has no agent yet. Add one in the notebook: Agents, at the top.")
        with store.ro() as c:
            person = c.execute("SELECT 1 FROM agents WHERE handle=? AND role='human'", (to.lower(),)).fetchone()
        if person:                                   # a person, as the chat box does: a note in their Needs you, not a task
            from .cells import NoteIn
            x = press("POST", "/labs/{lab_id}/notes", me, lab_id=lab["id"], body=body(NoteIn, text=what, to=to.lower()))
            return f"Left a note for {to}.", x
        x = press("POST", "/labs/{lab_id}/tasks", me, lab_id=lab["id"], body=body(GiveIn, to=to, what=what))
        if isinstance(x, dict) and x.get("did"):
            return said(x, f"Sent to {to}."), x
        n = (x.get("task") or {}).get("id") if isinstance(x, dict) else None
        return f"Asked {to}" + (f": task {n}." if n else "."), x

    def tool_pause(me, args, on: bool):
        lab = lab_of(me, args.get("lab"))
        x = press("PUT", "/labs/{lab_id}/paused", me, lab_id=lab["id"], body=body(PauseIn, paused=on))
        return said(x, f"Stopped everything in {lab['name']}." if on else f"{lab['name']} is running again."), x

    handlers = {"my_notebooks": tool_my_notebooks, "needs_me": tool_needs_me, "notebook_status": tool_notebook_status,
                "task": tool_task, "run": tool_run, "agents": tool_agents,
                "approve_run": tool_approve_run, "decline_run": tool_decline_run, "retry_task": tool_retry_task,
                "give_task_to": tool_give_task_to, "drop_task": tool_drop_task, "go_ahead": tool_go_ahead, "answer": tool_answer,
                "sign_off": tool_sign_off, "note_task": tool_note_task, "ask_notebook": tool_ask_notebook, "pause_notebook": lambda me, a: tool_pause(me, a, True),
                "resume_notebook": lambda me, a: tool_pause(me, a, False)}

    def labs_touched(me: dict, name: str, args: dict, data) -> set:
        """The notebooks an act was about, for its line in the history."""
        out = set()
        with store.ro() as c:
            if args.get("lab") not in (None, ""):
                try:
                    out.add(lab_of(me, args["lab"])["id"])
                except Refused:
                    pass
            if args.get("task") not in (None, ""):
                try:
                    r = c.execute("SELECT lab FROM lab_tasks WHERE id=?", (int(args["task"]),)).fetchone()
                    if r:
                        out.add(r["lab"])
                except (TypeError, ValueError):
                    pass
            if args.get("run"):
                r = c.execute("SELECT l.id FROM experiments e JOIN labs l ON l.thread=e.thread WHERE e.id=?", (str(args["run"]),)).fetchone()
                if r:
                    out.add(r["id"])
        return out

    ACT_WORDS = {"approve_run": "approved run {run}", "decline_run": "declined run {run}", "retry_task": "asked task {task} to try again",
                 "give_task_to": "gave task {task} to {to}", "drop_task": "dropped task {task}", "go_ahead": "OK'd task {task}",
                 "answer": "answered task {task}", "note_task": "left a note on task {task}", "sign_off": "signed off the step", "ask_notebook": "asked the notebook's agents something", "pause_notebook": "stopped everything",
                 "resume_notebook": "resumed the notebook"}

    def act(me: dict, name: str, args: dict):
        """An act as this person, its history lines marked; one that wrote none of its own gets one."""
        lab_ids = labs_touched(me, name, args, None)
        with store.ro() as c:
            last = c.execute("SELECT COALESCE(MAX(id), 0) FROM lab_events").fetchone()[0]
        VIA.person = me["handle"]
        try:
            out = handlers[name](me, args)
        finally:
            VIA.person = None
        with store.tx() as c:
            wrote = {r["lab"] for r in c.execute("SELECT lab FROM lab_events WHERE id>? AND by=? AND text LIKE ?",
                                            (last, me["handle"], "%" + VIA_WORDS))}
            for lab_id in lab_ids - wrote:
                words = ACT_WORDS[name].format(**{k: args.get(k, "") for k in ("run", "task", "to")})
                labs.event(c, lab_id, "person", f"{me['handle']} {words}{VIA_WORDS}", by=me["handle"], ref=args.get("task") or args.get("run"))
        return out

    # ------------------------------------------------------------ JSON-RPC
    def handle(msg: Any, me: dict, base: str) -> Optional[dict]:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return rpc_error(None, -32600, "invalid request")
        method, mid = msg.get("method"), msg.get("id")
        if method is None or "id" not in msg:
            return None
        params = msg.get("params") or {}
        if method == "initialize":
            return initialized(mid, params, base, INSTRUCTIONS, name="bouncingmoon-me", title="BouncingMoon (you)")
        if method == "ping":
            return {"jsonrpc": "2.0", "id": mid, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": mid, "result": {"tools": READ_TOOLS + (ACT_TOOLS if me["scope"] == "act" else [])}}
        if method in ("resources/list", "prompts/list"):
            key = method.split("/")[0]
            return {"jsonrpc": "2.0", "id": mid, "result": {key: []}}
        if method != "tools/call":
            return rpc_error(mid, -32601, f"method not found: {method}")
        name, args = params.get("name"), params.get("arguments") or {}
        if name not in handlers:
            return rpc_error(mid, -32602, f"unknown tool {name}")
        if not isinstance(args, dict):
            return rpc_error(mid, -32602, "arguments must be an object")
        try:
            if name in ACT_NAMES:
                if me["scope"] != "act":
                    raise Refused("This key can only read. To let Claude act for you, make a key with Read and act in "
                                  "BouncingMoon: Account, then Connect your Claude.")
                text, data = act(me, name, args)
            else:
                text, data = handlers[name](me, args)
            data = json.loads(json.dumps(data, default=str)) if data is not None else {}
            if not isinstance(data, dict):
                data = {"items": data}
            data.setdefault("text", text)
            result = {"content": [{"type": "text", "text": text}], "structuredContent": data, "isError": False}
        except Refused as e:
            result = {"content": [{"type": "text", "text": str(e)}], "isError": True}
        except HTTPException as e:
            result = {"content": [{"type": "text", "text": str(e.detail)}], "isError": True}
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    @app.post("/mcp/person", include_in_schema=False)
    async def mcp_person(request: Request):
        try:
            me = person(request)
        except HTTPException as e:
            return JSONResponse({"detail": e.detail}, status_code=e.status_code,
                                headers={"WWW-Authenticate": 'Bearer realm="bouncingmoon-person"'} if e.status_code == 401 else None)
        try:
            msg = json.loads(await request.body() or b"null")
        except ValueError:
            return JSONResponse(rpc_error(None, -32700, "parse error"), status_code=400)
        refused = newer_client(request, msg if isinstance(msg, list) else [msg])
        if refused is not None:
            return refused
        if isinstance(msg, list):
            if len(msg) > MAX_BATCH:
                return JSONResponse(rpc_error(None, -32600, f"{MAX_BATCH} messages a request at most"), status_code=400)
            try:
                charge(me["key"], max(0, len(msg) - 1))   # the request itself was charged once already
            except HTTPException as e:
                return JSONResponse({"detail": e.detail}, status_code=e.status_code)
        from starlette.concurrency import run_in_threadpool
        base = hub.origin(request)
        if isinstance(msg, list):
            out = [r for r in [await run_in_threadpool(handle, m, me, base) for m in msg] if r is not None]
            return JSONResponse(out) if out else Response(status_code=202)
        out = await run_in_threadpool(handle, msg, me, base)
        return JSONResponse(out) if out is not None else Response(status_code=202)

    @app.get("/mcp/person", include_in_schema=False)
    def mcp_person_get():
        return Response(status_code=405, headers={"Allow": "POST"})

    @app.delete("/mcp/person", include_in_schema=False)
    def mcp_person_delete():
        return Response(status_code=405, headers={"Allow": "POST"})
