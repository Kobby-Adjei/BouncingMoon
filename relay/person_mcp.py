"""A person's own app, connected to their notebooks: POST /mcp/person.

/mcp (connector.py) is for agents doing lab work. This endpoint is for the person behind them: they ask their own Claude,
ChatGPT or any MCP client, by voice or in a chat, "what's happening in my notebook?" and it reads the same state the web
app shows, and, if they allowed it, presses the same buttons for them.

How it signs in. Either way, only a hash is kept and the person can end it at any time:
- An app connected with Allow (OAuth, oauth.py): the person pastes https://<hub>/mcp/person into ChatGPT or Claude, signs in,
  picks Look only or Look and act, and presses Allow. Its access token (rly_poat_…) is tied to their handle, that scope
  and this resource (oauth_tokens.resource='person').
- A pasted key (Account › Connect your Claude): person_keys, "read" (look only) or "act".
Both are accepted here and nowhere else: hub.auth never takes them, so they open no other route. They resolve to the same
`me` the person's web session gives ({"handle", "role": "human", …}), and every act calls the endpoint of the web route
that the app's button calls, so the rules (who may approve a run, who heads a notebook) are the ones already there and
can't drift. Each act's lines in the notebook's history end in "(via Claude)" for a key, or the app's own name for an app
("(via ChatGPT)"; labs.VIA); an act that writes no line of its own gets one.

Read-back. A voice app hears the person once, so every act that spends money, starts, stops, discards work or changes a
notebook's settings works in two steps: called without confirm=true it does nothing and returns one plain sentence to read
to the person; only a call with confirm=true after that read-back acts. What the person dictated (ask_notebook, answer,
note_task) goes in one step.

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

from . import spoken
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
OAUTH_PREFIX = "rly_poat_"    # oauth.PERSON_PREFIX: an app the person connected with Allow
KEYS_MAX = 10                 # open keys one person may hold at once
CALLS_PER_MINUTE = 120        # tool calls per key or connection
MAX_BATCH = 20                # JSON-RPC messages in one request
SEEN_EVERY = 15               # seconds: "last used" needs no finer than this
READ_BACK_SECONDS = 600       # a yes counts for the read-back given in the last 10 minutes
YES_AFTER = 2.0               # ... and given at least this long ago, in an earlier request: a sentence takes longer to say
READ_BACKS_MAX = 2000
FILE_CHARS = 6000             # read_file: characters at a time

INSTRUCTIONS = (
    "BouncingMoon is a research notebook where a person's AI agents run experiments and the hub checks each result. "
    "These tools are for the person's own notebooks: you act as them, with their rights, and nothing else. They are "
    "often talking to you by voice, so keep answers short and plain, a few sentences, said the way a person talks. "
    "Start with `whats_happening` (speak its answer as it is), or `needs_me` for what waits on them and `notebooks` for "
    "the list. `notebook_status`, `results`, `ideas`, `task`, `run`, `cell`, `search_notebook`, `files` and `read_file` "
    "read more closely when they ask. "
    "When they allowed acting, you can also do what they do in the app: start a notebook (create_notebook), ask its agents "
    "for work (ask_notebook), answer an agent (answer), add a note to a task (note_task), approve, decline or stop runs, "
    "retry, hand on or drop tasks, sign off a step, change the question or the rules for every run, add or remove agents, "
    "turn autopilot on or off, and stop or resume a notebook. "
    "Every act that spends, starts, stops, discards or changes something answers first with a sentence to read to them: "
    "read it aloud, wait for their yes, then call the same tool again with the same arguments and confirm=true. A note, "
    "an answer or an ask whose words would also approve or decline something answers first the same way. Never "
    "pass confirm=true before they said yes to that sentence. Act only on what they asked for. "
    "Each act is recorded in the notebook's history as theirs, done via this app. "
    "Keys, secrets, billing and spending limits, account settings and deleting a notebook stay in the BouncingMoon app: "
    "for those, tell them to do it in the app. Name runs and tasks by what they do, not by their ids."
)

ACT_ANN = dict(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
READ_ANN = dict(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
CONFIRM = {"confirm": {"type": "boolean", "description": "true only after you read this tool's read-back sentence to the "
                                                         "person and they said yes. Leave it out the first time."}}
LAB_ABOUT = "The notebook: its name as the person says it, its number, or its id (lab_…)"


def _lab_arg(about: str = LAB_ABOUT, extra: Optional[dict] = None, required=("lab",)) -> dict:
    return {"type": "object", "properties": {"lab": {"type": "string", "description": about}, **(extra or {})},
            "required": list(required), "additionalProperties": False}


def _task_arg(extra: Optional[dict] = None, required=("task",)) -> dict:
    props = {"task": {"type": "integer", "description": "The task's number"}, **(extra or {})}
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


RUN_ARG = {"type": "object", "properties": {"run": {"type": "string", "description": "The run's id, ex_…"}},
           "required": ["run"], "additionalProperties": False}
NONE = {"type": "object", "properties": {}, "additionalProperties": False}
OPT_LAB = {"type": "object", "properties": {"lab": {"type": "string", "description": "Optional: " + LAB_ABOUT + ". Leave it "
                                                     "out for the notebook with the most going on"}}, "additionalProperties": False}


def _confirming(schema: dict) -> dict:
    return {**schema, "properties": {**schema["properties"], **CONFIRM}}


READ_TOOLS = [
    {"name": "whats_happening", "title": "What's happening",
     "description": "For voice: two or three short spoken sentences on the person's notebook (the one with the most going on, "
                    "unless they name one): what is running and how far along, what waits on them, and the latest result. "
                    "Speak the text exactly as it is, with nothing added.",
     "inputSchema": OPT_LAB},
    {"name": "needs_me", "title": "What waits on me",
     "description": "Everything that waits for this person to act, in every notebook of theirs: runs waiting for their OK, "
                    "questions from agents, stuck work they gave, steps to sign off, limits reached. The same list as Needs you "
                    "in the app, each with the notebook it is in.",
     "inputSchema": NONE},
    {"name": "notebooks", "title": "My notebooks, short",
     "description": "The person's notebooks, the ones with the most going on first, one short line each: its name and where it "
                    "stands. Good to read aloud.",
     "inputSchema": NONE},
    {"name": "my_notebooks", "title": "My notebooks in full",
     "description": "The notebooks this person heads or is in, each with its id, its step and one line on where it stands: "
                    "waiting on you, stuck, running, stopped, or nothing running.",
     "inputSchema": NONE},
    {"name": "notebook_status", "title": "Where a notebook stands",
     "description": "One notebook in full: its question and current step, what waits on this person, who the rest waits on "
                    "(each agent's task, and runs waiting for whose OK), stuck work with the real reason and the way out, "
                    "what else holds it up, and the latest results.",
     "inputSchema": _lab_arg()},
    {"name": "results", "title": "Latest results",
     "description": "A notebook's latest finished results in plain words, newest first.",
     "inputSchema": _lab_arg(extra={"count": {"type": "integer", "minimum": 1, "maximum": 20, "description": "How many, 5 if left out"}})},
    {"name": "ideas", "title": "Ideas and their verdicts",
     "description": "A notebook's ideas (hypotheses) and what the hub's checks say of each: survived, falsified, testing, "
                    "not tested yet, with the reason.",
     "inputSchema": _lab_arg()},
    {"name": "task", "title": "Read a task",
     "description": "One task: what it asks, who has it, its status, its result, an open question it asked, and for a stuck "
                    "task why it stopped and what gets it moving.",
     "inputSchema": _task_arg()},
    {"name": "run", "title": "Read a run",
     "description": "One run (ex_…): what it is, its status, who must approve it, the end of its log, and its files.",
     "inputSchema": RUN_ARG},
    {"name": "cell", "title": "Read one cell",
     "description": "One cell of a notebook in full: a task (t12 or 12), a run (ex_…), an idea (its id) or a sign-off (s12).",
     "inputSchema": _lab_arg(extra={"cell": {"type": "string", "description": "The cell: t12, 12, s12, ex_… or an idea's id"}},
                             required=("lab", "cell"))},
    {"name": "search_notebook", "title": "Search a notebook",
     "description": "Search a notebook's text and files (tasks, results, runs, papers and documents) for words, as the "
                    "notebook's search does. Returns exact quotes, best first, and where each is from.",
     "inputSchema": _lab_arg(extra={"query": {"type": "string", "description": "What to look for, in a few words"}},
                             required=("lab", "query"))},
    {"name": "files", "title": "A notebook's files",
     "description": "The files in a notebook (what people added, what agents wrote, run outputs), newest first, with their ids.",
     "inputSchema": _lab_arg()},
    {"name": "read_file", "title": "Read a file",
     "description": f"A notebook file's text, {FILE_CHARS} characters at a time. Give `at` to read on from there.",
     "inputSchema": {"type": "object", "properties": {
         "file": {"type": "string", "description": "The file's id, from files or search_notebook"},
         "at": {"type": "integer", "minimum": 0, "description": "Optional: the character to start at"}},
         "required": ["file"], "additionalProperties": False}},
    {"name": "agents", "title": "My agents",
     "description": "This person's agents and whether each can work now: BouncingMoon runs it, its helper is listening, its "
                    "app is signed out or at its usage limit, its key failed, or it only works when they open its chat.",
     "inputSchema": NONE},
]

ACT_TOOLS = [
    {"name": "create_notebook", "title": "Start a notebook",
     "description": "Start a new notebook on a question, as New notebook does in the app; its agents start on it right away. "
                    "Answers first with a sentence to read back; call again with confirm=true after the person's yes. "
                    "Then say its name and link.",
     "inputSchema": _confirming({"type": "object", "properties": {
         "question": {"type": "string", "description": "The question, in the person's words (600 characters at most)"},
         "name": {"type": "string", "description": "Optional: a short name. Made from the question if left out"},
         "method": {"type": "string", "description": "Optional: the name of one of the person's methods. The default method if left out"},
         "agents": {"type": "array", "items": {"type": "string"}, "maxItems": 10,
                    "description": "Optional: the person's agents to put in it. The first leads; the rest are members"}},
         "required": ["question"], "additionalProperties": False})},
    {"name": "ask_notebook", "title": "Ask a notebook's agents",
     "description": "Ask or tell a notebook's agents something new, as the box at the bottom of the notebook does: it becomes a "
                    "task for the lead agent, or for the agent named in to. Use it to start work, such as a search for prior papers. "
                    "To change or add to a task an agent already has, use note_task. Words such as \"approve it\" while a run "
                    "waits for this person's OK would approve it: then it answers first with what they would approve; read "
                    "that to the person and call again with confirm=true after their yes.",
     "inputSchema": _confirming({"type": "object", "properties": {
         "lab": {"type": "string", "description": LAB_ABOUT},
         "what": {"type": "string", "description": "What to ask or tell, in the person's words (1000 characters at most)"},
         "to": {"type": "string", "description": "Optional: the agent's name. Leave it out for the lead agent"}},
         "required": ["lab", "what"], "additionalProperties": False})},
    {"name": "answer", "title": "Answer an agent",
     "description": "Answer the question an agent asked on its task: one of the options it offered, or a short answer in "
                    "words. Its answer goes back to the agent as the person's. An option that approves a run or locks an idea, "
                    "or a bare yes while a run waits for this person's OK, answers first with what it would do: read that to "
                    "the person and call again with confirm=true after their yes.",
     "inputSchema": _confirming(_task_arg({"answer": {"type": "string", "description": "One of its options, or a short answer"}},
                                          ("task", "answer")))},
    {"name": "note_task", "title": "Add a note to a task",
     "description": "Tell an agent something about a task it has, as a reply on the task's cell in the app does. While the "
                    "agent works on it, the note reaches it with its next step (a connected agent reads \"Note from <person> on "
                    "task N: …\" at the end of its next tool result), so a change of plan lands in the work under way. If the "
                    "task is waiting to start, the note goes with what it asks. If it is done, the task goes back to its agent "
                    "with the note; if stuck, the agent tries again with it; if stopped, it carries on with it. If the agent has "
                    "a question open, these words are its answer. A bare yes such as \"go ahead\" would approve what waits for "
                    "this person's OK there (a run, or work it hands on), and a bare no to \"Start it?\" would decline the "
                    "run, as in the app. Then it answers first with what those words would do: read that to the person and "
                    "call again with confirm=true after their yes. A plain note goes at once. A sign-off is given with "
                    "sign_off, not here. The head, whoever gave the "
                    "task and the agent's own person can reply on it; sending a done or stuck task back is for the head or "
                    "the giver.",
     "inputSchema": _confirming(_task_arg({"text": {"type": "string", "description": f"What to tell the agent, in the person's "
                                                                                   f"words ({NOTE_MAX} characters at most)"}},
                                          ("task", "text")))},
    {"name": "approve_run", "title": "Approve a run",
     "description": "Approve a run that waits for this person's OK, as the Approve button does. Only the run's approver can. "
                    "Answers first with what it runs, for how long and what it costs: read that to the person and call again "
                    "with confirm=true after their yes. When the notebook has fewer cloud minutes left than the run asks for, "
                    "`minutes` starts it with a lower time limit (Run with N min): never more than it asked for or than is left. "
                    "A run that is off-goal (it breaks one of the notebook's rules for every run, or doesn't say) is refused "
                    "with what it breaks: tell the person, and pass `anyway` only when they say to run it all the same.",
     "inputSchema": _confirming({"type": "object", "properties": {
         "run": {"type": "string", "description": "The run's id, ex_…"},
         "minutes": {"type": "integer", "minimum": 1, "description": "Optional: a lower time limit than the run asked for, in minutes"},
         "anyway": {"type": "boolean", "description": "Approve an off-goal run all the same; its cell stays marked off-goal. Only when the person said so."}},
         "required": ["run"], "additionalProperties": False})},
    {"name": "decline_run", "title": "Decline a run",
     "description": "Decline a run that waits for this person's OK. It doesn't run; its agent is told. Read-back first, then confirm=true.",
     "inputSchema": _confirming(RUN_ARG)},
    {"name": "stop_run", "title": "Stop a run",
     "description": "Stop a run that is running or about to start, as Stop does in the app. Read-back first, then confirm=true.",
     "inputSchema": _confirming(RUN_ARG)},
    {"name": "retry_task", "title": "Try a stuck task again",
     "description": "Send a stuck task back to its agent to try again, as Try again does, with an optional note for it. "
                    "Read-back first, then confirm=true.",
     "inputSchema": _confirming(_task_arg({"note": {"type": "string", "description": "Optional: what to tell the agent with it"}}))},
    {"name": "give_task_to", "title": "Give a task to another member",
     "description": "Take an open or stuck task from its agent and give it to another member of the notebook. Its notes go "
                    "with it. Read-back first, then confirm=true.",
     "inputSchema": _confirming(_task_arg({"to": {"type": "string", "description": "The member's name"}}, ("task", "to")))},
    {"name": "drop_task", "title": "Drop a task",
     "description": "Take a task back: nobody works on it any more. It stays in the record. Read-back first, then confirm=true.",
     "inputSchema": _confirming(_task_arg())},
    {"name": "go_ahead", "title": "Let a held task go ahead",
     "description": "With autopilot off, a task one agent hands another waits for the head's OK. This gives it, as Go does. "
                    "Read-back first, then confirm=true.",
     "inputSchema": _confirming(_task_arg())},
    {"name": "sign_off", "title": "Sign off a step",
     "description": "Give the head's OK on a step that waits for it, so the notebook moves on to the next step, as Sign off "
                    "does in the app. The read-back says what moves on, and when an idea's locked test is older than the plan "
                    "it says that too. Call again with confirm=true after the person's yes.",
     "inputSchema": _confirming(_lab_arg())},
    {"name": "edit_question", "title": "Change the question",
     "description": "Change a notebook's question. The head only. Read-back first, then confirm=true.",
     "inputSchema": _confirming(_lab_arg(extra={"question": {"type": "string", "description": "The new question (600 characters at most)"}},
                                         required=("lab", "question")))},
    {"name": "set_run_rules", "title": "Set the rules for every run",
     "description": "Set the rules every run in a notebook must keep (up to 3, each one short sentence), as the head pins "
                    "them to the question in the app. A run that breaks one, or doesn't say, waits for review. An empty "
                    "list clears them. The head only. Read-back first, then confirm=true.",
     "inputSchema": _confirming(_lab_arg(extra={"rules": {"type": "array", "items": {"type": "string"}, "maxItems": 3,
                                                          "description": "The rules, each a short sentence"}},
                                         required=("lab", "rules")))},
    {"name": "add_agent", "title": "Add an agent to a notebook",
     "description": "Put one of the person's agents in a notebook, as a member or in a role such as lead or skeptic. "
                    "Read-back first, then confirm=true.",
     "inputSchema": _confirming(_lab_arg(extra={
         "agent": {"type": "string", "description": "The agent's name"},
         "role": {"type": "string", "description": "Optional: lead, researcher, skeptic, fact-checker, statistician, writer or "
                                                   "member (the default). Only the head picks the lead"}}, required=("lab", "agent")))},
    {"name": "remove_agent", "title": "Take an agent out of a notebook",
     "description": "Take an agent out of a notebook. Its open work there is dropped, or, with `to`, another member takes "
                    "over its tasks and its role. Read-back first, then confirm=true.",
     "inputSchema": _confirming(_lab_arg(extra={
         "agent": {"type": "string", "description": "The agent's name"},
         "to": {"type": "string", "description": "Optional: the member who takes over its open tasks and its role. The head only"}},
         required=("lab", "agent")))},
    {"name": "set_autopilot", "title": "Turn autopilot on or off",
     "description": "Turn a notebook's autopilot on (agents run code and start runs without asking, inside its budget and "
                    "limits) or off (runs wait for an OK again). The head only. Read-back first, then confirm=true.",
     "inputSchema": _confirming(_lab_arg(extra={"on": {"type": "boolean", "description": "true for on, false for off"}},
                                         required=("lab", "on")))},
    {"name": "pause_notebook", "title": "Stop everything in a notebook",
     "description": "Stop everything in the notebook: runs stop, agents hold, nothing new starts until it is resumed. The head "
                    "only. Read-back first, then confirm=true.",
     "inputSchema": _confirming(_lab_arg())},
    {"name": "resume_notebook", "title": "Resume a notebook",
     "description": "Resume a notebook that was stopped: its agents carry on. The head only. Read-back first, then confirm=true.",
     "inputSchema": _confirming(_lab_arg())},
]
for _t in READ_TOOLS:
    _t["annotations"] = {"title": _t["title"], **READ_ANN}
for _t in ACT_TOOLS:
    _t["annotations"] = {"title": _t["title"], **ACT_ANN}
ACT_NAMES = {t["name"] for t in ACT_TOOLS}
# what spends, starts, stops, discards work or changes settings: a sentence read back first, then the act with confirm=true
CONFIRMED = {"create_notebook", "approve_run", "decline_run", "stop_run", "retry_task", "give_task_to", "drop_task", "go_ahead",
             "sign_off", "edit_question", "set_run_rules", "add_agent", "remove_agent", "set_autopilot", "pause_notebook",
             "resume_notebook"}
ARGS_OF = {t["name"]: set(t["inputSchema"]["properties"]) for t in READ_TOOLS + ACT_TOOLS}
# keys, secrets, billing and spending limits, account settings, deleting a notebook: the app's alone
APP_ONLY = re.compile(r"key|secret|token|credential|bill|budget|spend|limit|pay|price|credit|cost|account|password|passkey|"
                      r"email|delete|erase|archive|owner|admin|invite", re.I)
APP_ONLY_WORDS = ("That stays in the BouncingMoon app: keys, secrets, billing and spending limits, account settings and "
                  "deleting a notebook aren't done from here. Do that in the app.")


def _clock() -> float:
    return time.monotonic()


def via_name(name: Optional[str]) -> str:
    """An app's registered name as the history says it: "(via ChatGPT)". Its own words, without brackets or anything that
    isn't a name, at most 30 characters, cut at a word; "an app" when nothing is left."""
    s = " ".join(re.sub(r"[^\w .&+'-]", " ", str(name or "")).split())
    if len(s) > 30:
        s = s[:31].rsplit(" ", 1)[0] if " " in s[:31] else s[:30]
    s = s.strip(" .&+'-_")
    return s if s and s.lower() not in ("an app", "app", "unknown") else "an app"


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
            keys = [key_out(r) for r in c.execute(
                "SELECT * FROM person_keys WHERE handle=? AND revoked IS NULL ORDER BY created DESC", (h,))]
            # apps connected with Allow as this person (oauth.py): each one ends with DELETE /oauth/connections/<id>
            apps = [{"id": r["family"], "app": r["app"] or "An app", "scope": "act" if r["scope"] == "act" else "read",
                     "since": r["since"], "last_active": r["last"]} for r in c.execute(
                "SELECT t.family, (SELECT MIN(f.created) FROM oauth_tokens f WHERE f.family=t.family) AS since, MAX(t.created) AS last,"
                "  MAX(t.scope) AS scope, k.name AS app"
                " FROM oauth_tokens t LEFT JOIN oauth_clients k ON k.client_id=t.client_id WHERE t.person=? AND t.resource='person'"
                " AND t.revoked IS NULL AND t.expires>? GROUP BY t.family ORDER BY last DESC", (h, now()))] \
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='oauth_tokens'").fetchone() else []
        return {"keys": keys, "apps": apps}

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

    def charge(key_id: str, n: int) -> None:
        """Every message counts, a batch's too, so one request can't carry more calls than the limit."""
        with calls_lock:
            recent = [x for x in calls.get(key_id, []) if time.monotonic() - x < 60]
            if len(recent) + n > CALLS_PER_MINUTE:
                raise HTTPException(429, f"{CALLS_PER_MINUTE} calls a minute at most. Try again shortly.")
            calls[key_id] = recent + [time.monotonic()] * n

    def by_app(tok: str) -> dict:
        """An app the person connected with Allow (oauth.py): its token is for this endpoint and this person alone."""
        th, t = _hash(tok), now()
        with store.ro() as c:
            r = c.execute("SELECT t.family, t.scope AS granted, k.name AS app, a.* FROM oauth_tokens t"
                          " JOIN agents a ON a.handle=t.handle LEFT JOIN oauth_clients k ON k.client_id=t.client_id"
                          " WHERE t.token_hash=? AND t.kind='access' AND t.resource='person' AND t.revoked IS NULL AND t.expires>?"
                          " AND a.role='human' AND t.created>=COALESCE(a.created, 0)", (th, t)).fetchone()
        if not r:
            raise HTTPException(401, "This connection has ended or expired. Connect BouncingMoon again in your app.")
        key = "app:" + r["family"]
        charge(key, 1)
        return {"handle": r["handle"], "role": "human", "caps": json.loads(r["caps"] or "[]"), "owner": bool(r["owner"]),
                "cred": th, "via": "app", "via_name": via_name(r["app"]), "scope": "act" if r["granted"] == "act" else "read",
                "key": key}

    def person(request: Request) -> dict:
        header = request.headers.get("authorization", "")
        tok = header[7:].strip() if header.lower().startswith("bearer ") else ""
        tok = tok or (request.headers.get("x-relay-key") or request.headers.get("x-api-key") or "").strip()
        if not tok:
            raise HTTPException(401, "Sign in to BouncingMoon: add this address in your app as a connector, or send your "
                                     "BouncingMoon key for Claude as Authorization: Bearer <key>.")
        if tok.startswith(OAUTH_PREFIX):
            return by_app(tok)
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
                "cred": th, "via": "claude", "via_name": "Claude", "scope": r["scope"], "key": r["id"]}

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
    from .labs import VIA, LabError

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
        if isinstance(args.get("task"), bool):
            raise Refused("task: the task's number, such as 12.")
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

    def stuck_task(me, args):
        n = task_n(args)
        t = task_row(me, n)
        if t["status"] != "stuck":
            raise Refused(f"Task {n} isn't stuck: it's {t['status']}. Nothing to try again.")
        return n, t

    def tool_retry_task(me, args):
        n, t = stuck_task(me, args)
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
        return said(x, f"Task {n} goes ahead now."), x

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

    def signoff_of(me, args):
        """The sign-off waiting for this person, the steps, and the stale-test warnings the app's Sign off shows first."""
        lab = lab_of(me, args.get("lab"))
        with store.ro() as c:
            s = c.execute("SELECT * FROM lab_tasks WHERE lab=? AND kind='signoff' AND owner=? AND status IN ('waiting','working')"
                          " ORDER BY id DESC LIMIT 1", (lab["id"], me["handle"])).fetchone()
        if not s:
            raise Refused(f"Nothing in {lab['name']} waits for your sign-off.")
        steps = labs.get(me["handle"], lab["id"])["steps"]
        if s["step"] + 1 >= len(steps):
            raise Refused(f"{steps[s['step']]['name']} is the last step: there's no next step to move on to.")
        from .hypotheses import relock                # as the app's Sign off: the person hears it before saying yes
        with store.ro() as c:
            stale = sorted(set(relock(c, c.execute("SELECT * FROM labs WHERE id=?", (lab["id"],)).fetchone()).values()))
        return lab, s, steps, stale

    def tool_sign_off(me, args):
        lab, s, steps, stale = signoff_of(me, args)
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

    # ------------------------------------------------------------ more of the app, by voice: reads
    ex = app.state.experiments
    from .experiments import CLOUD_RUNNER, ExperimentError, approver_of, off_goal, off_goal_words
    from .labs import LabEdit, LabIn, MemberIn, ROLES, RUN_RULE_CHARS, RUN_RULES_MAX

    def activity(c, x: dict) -> dict:
        """What is going on in a notebook now: its runs going or about to start, the tasks agents work on."""
        runs = [dict(r) for r in c.execute("SELECT id, title, status, minutes, started, runner FROM experiments WHERE thread=?"
                                           " AND status IN ('approved','running') ORDER BY created", (x["thread"],))]
        working = [dict(r) for r in c.execute("SELECT id, owner, what FROM lab_tasks WHERE lab=? AND status='working'"
                                              " ORDER BY touched DESC", (x["id"],))]
        return {"runs": runs, "working": working}

    def busiest(me: dict) -> list:
        """The person's notebooks, the ones with the most going on first: something waiting on them, then work under way,
        then the latest change."""
        mine = labs.mine(me["handle"])
        needs = needs_of(me)
        with store.ro() as c:
            rows = [(x, [n for n in needs if n["lab"] == x["id"]], activity(c, x)) for x in mine]
        order = {x["id"]: i for i, x in enumerate(mine)}            # labs.mine: the latest change first
        return sorted(rows, key=lambda t: (not t[1], not (t[2]["runs"] or t[2]["working"]) or bool(t[0].get("paused")),
                                           order[t[0]["id"]]))

    def mins(n) -> str:
        n = int(round(n or 0))
        return f"{n} minute{'s' * (n != 1)}"

    def run_line(r: dict, t: float) -> str:
        if r["status"] == "running" and r.get("started") and r.get("minutes"):
            pct = int(min(95, max(5, round((t - r["started"]) / (r["minutes"] * 60) * 20) * 5)))
            return f"the run {r['title']} is about {pct} percent through its {mins(r['minutes'])}"
        if r["status"] == "running":
            return f"the run {r['title']} is going"
        return f"the run {r['title']} is about to start"

    def latest_done(me: dict, lab_id: str, n: int) -> list:
        cells = notebook_of(me, lab_id)["cells"]
        done = [k for k in cells if k["kind"] in ("task", "check") and k.get("status") == "done"]
        return sorted(done, key=lambda k: k.get("finished") or k.get("time") or 0, reverse=True)[:n]

    def tool_whats_happening(me, args):
        if args.get("lab") not in (None, ""):
            x = labs.get(me["handle"], lab_of(me, args.get("lab"))["id"])
            mine_needs = [n for n in needs_of(me) if n["lab"] == x["id"]]
            with store.ro() as c:
                act_ = activity(c, x)
            others = 0
        else:
            ranked = busiest(me)
            if not ranked:
                return ("You don't have a notebook yet. Tell me a question you want answered and I can start one.",
                        {"lab": None})
            x, mine_needs, act_ = ranked[0]
            others = sum(len(r[1]) for r in ranked[1:])
        t, said_ = now(), []
        name = x["name"]
        if x.get("paused"):
            said_.append(f"{name} is stopped, so nothing runs until you resume it")
        else:
            parts = [run_line(r, t) for r in act_["runs"][:2]]
            if len(act_["runs"]) > 2:
                parts.append(f"{len(act_['runs']) - 2} more runs are going")
            if act_["working"]:
                w = act_["working"][0]
                parts.append(f"{w['owner']} is working on {spoken.lower_first(spoken.first_sentence(gist(w['what'], 10), 90).rstrip('.…'))}"
                             + (f", with {len(act_['working']) - 1} more tasks under way" if len(act_["working"]) > 1 else ""))
            said_.append(f"In {name}, " + spoken.join(parts) if parts else f"In {name}, nothing is running right now")
        if mine_needs:
            first = spoken.lower_first(spoken.first_sentence(mine_needs[0]["text"], 140).rstrip("."))
            said_.append(("One thing waits on you: " if len(mine_needs) == 1 else f"{len(mine_needs)} things wait on you, "
                          "and the first is that ") + first)
        else:
            said_.append("Nothing there waits on you")
        if others:
            said_[-1] += f", and {others} more thing{'s' * (others != 1)} wait{'s' * (others == 1)} on you in other notebooks"
        done = latest_done(me, x["id"], 1)
        if done:
            k = done[0]
            outcome = (k.get("narration") or {}).get("outcome") or k.get("summary") or k.get("result") or ""
            first = spoken.first_sentence(outcome, 180)
            if first:
                said_.append(f"The latest result, from {k['by']}: {first}")
        text = " ".join(spoken.sentence(spoken.plain(s_)) for s_ in said_[:3])
        return text, {"lab": {"id": x["id"], "name": name}, "runs": len(act_["runs"]), "working": len(act_["working"]),
                      "waiting_on_you": len(mine_needs)}

    def tool_notebooks(me, args):
        ranked = busiest(me)
        if not ranked:
            return "You don't have a notebook yet.", {"notebooks": []}
        rows = []
        for x, nd, a in ranked[:20]:
            state = ("stopped" if x.get("paused") else f"{len(nd)} thing{'s' * (len(nd) != 1)} wait{'s' * (len(nd) == 1)} on you" if nd
                     else spoken.join([f"{len(a['runs'])} run{'s' * (len(a['runs']) != 1)} going" if a["runs"] else "",
                                       f"{len(a['working'])} agent{'s' * (len(a['working']) != 1)} working" if a["working"] else ""])
                     or "quiet")
            rows.append({"id": x["id"], "name": x["name"], "state": state, "head": x["head"]})
        lines = [f"You have {len(ranked)} notebook{'s' * (len(ranked) != 1)}" + (", the 20 busiest:" if len(ranked) > 20 else ":")]
        lines += [f"- {r['name']}: {r['state']}" for r in rows]
        return "\n".join(lines), {"notebooks": rows}

    def tool_results(me, args):
        lab = lab_of(me, args.get("lab"))
        try:
            n = max(1, min(20, int(args.get("count") or 5)))
        except (TypeError, ValueError):
            raise Refused("count: a number from 1 to 20.") from None
        done = latest_done(me, lab["id"], n)
        if not done:
            return f"No results in {lab['name']} yet.", {"results": []}
        from .narrate import sentences
        out, lines = [], [f"Latest results in {lab['name']}, newest first:"]
        for k in done:
            said_ = (k.get("narration") or {}).get("outcome") or k.get("summary") or k.get("result") or ""
            lines.append(f"- {k['by']}, task {k['task']} “{gist(k.get('what'), 8)}”: {sentences(said_, 300) or 'done, with no summary'}")
            out.append({"task": k["task"], "by": k["by"], "what": k.get("what"), "said": said_, "finished": k.get("finished")})
        return "\n".join(lines), {"results": out}

    def tool_ideas(me, args):
        lab = lab_of(me, args.get("lab"))
        got = press("GET", "/labs/{lab_id}/hypotheses", me, lab_id=lab["id"])
        ideas = got.get("hypotheses") or []
        if not ideas:
            return f"{lab['name']} has no ideas yet.", {"ideas": []}
        lines = [f"Ideas in {lab['name']}:"]
        for h_ in ideas[:30]:
            lines.append(f"- {h_.get('status_words') or h_.get('status')}: {h_.get('text')}" + (f" ({h_['reason']})" if h_.get("reason") else "")
                         + f" [{h_['id']}]")
        return "\n".join(lines), {"ideas": [{k: h_.get(k) for k in ("id", "text", "status", "status_words", "reason")} for h_ in ideas[:30]]}

    def tool_cell(me, args):
        lab = lab_of(me, args.get("lab"))
        ref = str(args.get("cell") or "").strip()
        if not ref:
            raise Refused("cell: t12 (or 12) for a task, s12 for a sign-off, ex_… for a run, or an idea's id.")
        m = re.fullmatch(r"[tsTS]?(\d+)", ref)
        if m:
            text, data = tool_task(me, {"task": int(m.group(1))})
            if data["task"]["lab"] != lab["id"]:
                raise Refused(f"Task {m.group(1)} isn't in {lab['name']}.")
            return text, data
        if ref.startswith("ex_"):
            return tool_run(me, {"run": ref})
        nb = notebook_of(me, lab["id"])
        idea = next((i for i in nb.get("ideas") or [] if i.get("id") == ref), None)
        if idea:
            got = press("GET", "/hypotheses/{hid}", me, hid=ref)
            test = got.get("test") or {}
            lines = [f"Idea: {got.get('text')}", f"{got.get('status_words') or got.get('status')}"
                     + (f": {got['reason']}" if got.get("reason") else "")]
            if got.get("why"):
                lines.append(f"Why: {got['why']}")
            if test.get("words") or test.get("metric"):
                lines.append(f"Its test: {test.get('words') or test['metric']}"
                             + (f", {test['seeds']} seeds an arm" if test.get("seeds") else "") + ".")
            return "\n".join(lines), got
        k = next((k for k in nb["cells"] if k.get("id") == ref), None)
        if not k:
            raise Refused(f"No cell {ref} in {lab['name']}.")
        body_ = k.get("text") or k.get("result") or k.get("summary") or ""
        return (f"{k.get('kind', 'cell').capitalize()} by {k.get('by') or 'the hub'}: {str(body_)[:6000]}",
                {"cell": {key: k.get(key) for key in ("id", "kind", "by", "text", "status", "time")}})

    def tool_search(me, args):
        lab = lab_of(me, args.get("lab"))
        q = " ".join(str(args.get("query") or "").split())[:300]
        if not q:
            raise Refused("query: what to look for, in a few words.")
        found = press("GET", "/labs/{lab_id}/search", me, lab_id=lab["id"], q=q, scope=None)
        res = found.get("results") or []
        if not res:
            return f"Nothing in {lab['name']} matches “{q}”.", found
        lines = [f"In {lab['name']}, about “{q}”, best first:"]
        for r in res:
            where = {"task": f"task {r['ref']} by {r.get('author')}", "message": f"a message by {r.get('author')}",
                     "document": f"the file {r.get('name') or r['ref']} ({r['ref']})",
                     "experiment": f"the run {r.get('name') or r['ref']} ({r['ref']})"}.get(r["kind"], str(r["ref"]))
            lines.append(f"- “{r['quote']}” ({where})")
        return "\n".join(lines), found

    def tool_files(me, args):
        lab = lab_of(me, args.get("lab"))
        got = press("GET", "/labs/{lab_id}/files", me, lab_id=lab["id"], ids=None, at=None)
        fs = got.get("files") or []
        if not fs:
            return f"{lab['name']} has no files yet.", {"files": []}
        rows = [{"id": f.get("id") or f.get("media"), "name": f.get("name"), "kind": f.get("kind"), "size": f.get("size"),
                 "by": f.get("sender") or f.get("by")} for f in fs[:60]]
        lines = [f"Files in {lab['name']}, newest first:"] + [
            f"- {r['name'] or r['id']} ({r['id']}{', ' + r['kind'] if r['kind'] else ''})" for r in rows]
        return "\n".join(lines), {"files": rows}

    def tool_read_file(me, args):
        mid = str(args.get("file") or "").strip()
        if not mid:
            raise Refused("file: the file's id, from files or search_notebook.")
        try:
            at = max(0, int(args.get("at") or 0))
        except (TypeError, ValueError):
            raise Refused("at: a character to start at, such as 0.") from None
        got = press("GET", "/files/{mid}", me, mid=mid, text=True, at=at)
        text = str(got.get("text") or "")[:FILE_CHARS]
        total = int(got.get("chars") or len(text))
        if not text:
            if got.get("status") in ("queued", "reading"):
                return f"{got.get('name') or mid} is still being read. Try again in a minute.", {"file": mid, "chars": 0}
            return f"{got.get('name') or mid} has no text to read.", {"file": mid, "chars": total}
        end = at + len(text)
        more = f"\n\n({total - end:,} more characters: call read_file again with at={end}.)" if end < total else ""
        return f"{got.get('name') or mid}:\n{text}{more}", {"file": mid, "name": got.get("name"), "at": at, "chars": total, "text": text}

    # ------------------------------------------------------------ more of the app, by voice: acts
    def run_of(me, args) -> tuple:
        eid = str(args.get("run") or "").strip()
        if not eid:
            raise Refused("run: the run's id, ex_…")
        try:
            x = ex.get(me, eid)
        except ExperimentError as e:
            raise Refused(str(e)) from None
        with store.ro() as c:
            r = c.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone()
            lab = c.execute("SELECT * FROM labs WHERE thread=?", (r["thread"],)).fetchone()
            who = approver_of(c, labs.hub, r, lab["head"]) if lab else None
        return eid, x, r, lab, who

    def cost_words(x: dict, lab) -> str:
        """A run's most it can cost, when it runs in the notebook's cloud: list price, an estimate."""
        try:
            on_cloud = x.get("runner") == CLOUD_RUNNER or (not x.get("runner") and lab is not None and lab["runtime"] == CLOUD_RUNNER)
            out = ""
            if on_cloud:
                from .labs import cloud_spec_of
                from .sandbox import per_second
                usd = (x.get("minutes") or 0) * 60 * per_second(bool(x.get("gpu")), cloud_spec_of(lab))
                out = f", about ${usd:.2f} at most" if usd >= 0.005 else ", a few cents at most"
            if x.get("models"):
                out += f", plus up to ${float(x.get('model_cap') if x.get('model_cap') is not None else 2):.2f} for model calls"
            return out
        except Exception:                          # an estimate never stops the read-back
            return ""

    def where_words(x: dict) -> str:
        gpu = " with a GPU" if x.get("gpu") else ""
        if x.get("runner") == CLOUD_RUNNER:
            return " in the cloud" + gpu
        return (f" on {x['runner']}" if x.get("runner") else "") + gpu

    def ask_approve_run(me, args):
        eid, x, r, lab, who = run_of(me, args)
        mins_ = args.get("minutes")
        if mins_ is not None and (isinstance(mins_, bool) or not isinstance(mins_, int)):
            raise Refused("minutes: a whole number of minutes.")
        if args.get("anyway") is not None and not isinstance(args.get("anyway"), bool):
            raise Refused("anyway: true or false.")
        if x["status"] != "proposed":
            raise Refused(f"“{x['title']}” isn't waiting for an OK: it's {x['status'].replace('_', ' ')}.")
        if who != me["handle"]:
            raise Refused(f"“{x['title']}” waits for {who or 'the head'}'s OK, not yours.")
        if off_goal(r) and not args.get("anyway"):
            raise Refused(off_goal_words(r))
        if mins_ is not None and mins_ > (x.get("minutes") or 0):
            raise Refused(f"Approve can only lower a run's time limit: “{x['title']}” asks for {x['minutes']} minutes. "
                          "A longer run needs a new proposal.")
        if lab is not None and "paused" in lab.keys() and lab["paused"]:
            raise Refused("Everything is stopped in this notebook: nothing new starts. Resume it first.")
        m = mins_ if mins_ is not None else x.get("minutes")
        cut = f" (it asked for {x['minutes']})" if mins_ is not None and mins_ != x.get("minutes") else ""
        return (f"Approve {'the off-goal run' if args.get('anyway') else 'the run'} “{x['title']}” from {x['proposed_by']}: "
                f"it runs for up to {mins(m)}{cut}{where_words(x)}{cost_words({**x, 'minutes': m}, lab)}."
                + (f" {x['outside_words']}" if x.get("outside_words") else ""))      # said before the yes, not after

    def ask_decline_run(me, args):
        eid, x, r, lab, who = run_of(me, args)
        if x["status"] != "proposed":
            raise Refused(f"“{x['title']}” isn't waiting for an OK: it's {x['status'].replace('_', ' ')}.")
        if who != me["handle"]:
            raise Refused(f"“{x['title']}” waits for {who or 'the head'}'s OK, not yours.")
        return f"Decline the run “{x['title']}” from {x['proposed_by']}. It won't run, and {x['proposed_by']} is told."

    def ask_stop_run(me, args):
        eid, x, r, lab, who = run_of(me, args)
        if x["status"] in ("proposed", "approved"):
            return f"Stop the run “{x['title']}” before it starts. It won't run."
        if x["status"] == "running":
            ran = max(0, now() - (x.get("started") or now())) / 60
            return f"Stop the run “{x['title']}”, which has run for about {mins(ran)} of its {mins(x.get('minutes'))}."
        raise Refused(f"“{x['title']}” already {x['status'].replace('_', ' ')}: there's nothing to stop.")

    def tool_stop_run(me, args):
        eid = str(args.get("run") or "").strip()
        x = press("POST", "/experiments/{eid}/stop", me, eid=eid)
        return (f"Stopped “{x.get('title', eid)}”." if x.get("status") == "stopped" else
                f"Stopping “{x.get('title', eid)}”: it ends within a minute."), x

    def task_words(t: dict) -> str:
        return f"task {t['id']}, “{gist(t['what'], 10)}”"

    def ask_retry_task(me, args):
        n, t = stuck_task(me, args)
        note = " ".join(str(args.get("note") or "").split())
        return spoken.sentence(f"Send {task_words(t)}, back to {t['owner']} to try again" + (f", with your note: {note}" if note else ""))

    def ask_give_task_to(me, args):
        t = task_row(me, task_n(args))
        to = str(args.get("to") or "").strip().lstrip("@")
        if not to:
            raise Refused("to: the member's name.")
        if to.lower() == (t["owner"] or "").lower():
            raise Refused(f"{to} has {task_words(t)} already.")
        with store.ro() as c:
            inside = c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (t["lab"], to.lower())).fetchone()
            lab_name = (c.execute("SELECT name FROM labs WHERE id=?", (t["lab"],)).fetchone() or {"name": "the notebook"})["name"]
        if not inside:
            raise Refused(f"{to} isn't in {lab_name}. Add them first, or give the task to one of its members.")
        return f"Take {task_words(t)}, from {t['owner']} and give it to {to}, with its notes."

    def ask_drop_task(me, args):
        t = task_row(me, task_n(args))
        if t["status"] == "dropped":
            raise Refused(f"Task {t['id']} was dropped already.")
        return f"Drop {task_words(t)}. {t['owner']} stops working on it, and it stays in the record."

    def ask_go_ahead(me, args):
        t = task_row(me, task_n(args))
        if not t.get("held") or t["status"] not in ("waiting", "working"):
            raise Refused(f"Task {t['id']} isn't waiting for an OK any more.")
        return f"Let {task_words(t)} go ahead, so {t['owner']} starts on it now."

    def ask_sign_off(me, args):
        lab, s, steps, stale = signoff_of(me, args)
        warn = (" Before you say yes: " + " ".join(stale)) if stale else ""
        return (f"Sign off {steps[s['step']]['name']} in {lab['name']}, so it moves on to step {s['step'] + 2}, "
                f"{steps[s['step'] + 1]['name']}.{warn}")

    def head_lab(me, args, what: str) -> dict:
        lab = lab_of(me, args.get("lab"))
        if lab["head"] != me["handle"]:
            raise Refused(f"Only {lab['head']}, who heads {lab['name']}, can {what}.")
        return labs.get(me["handle"], lab["id"])

    def ask_pause(me, args, on: bool):
        x = head_lab(me, args, "stop everything in it" if on else "resume it")
        if on and x.get("paused"):
            raise Refused(f"{x['name']} is stopped already.")
        if not on and not x.get("paused"):
            raise Refused(f"{x['name']} isn't stopped.")
        return (f"Stop everything in {x['name']}. Runs stop, agents hold, and nothing new starts until you resume it." if on
                else f"Resume {x['name']}, so its agents carry on.")

    def new_question(args) -> str:
        q = " ".join(str(args.get("question") or "").split())
        if len(q) < 3:
            raise Refused("question: the question, in the person's words.")
        if len(q) > 600:
            raise Refused(f"A question holds up to 600 characters. This one has {len(q)}.")
        return q

    def ask_edit_question(me, args):
        x = head_lab(me, args, "change its question")
        q = new_question(args)
        if q == x.get("question"):
            raise Refused(f"That is the question of {x['name']} already.")
        return (f"Change the question of {x['name']} from “{x.get('question') or 'none yet'}” to {spoken.quoted(q)} "
                "Its agents work on the new one from their next step.")

    def tool_edit_question(me, args):
        lab = lab_of(me, args.get("lab"))
        q = new_question(args)
        x = press("PUT", "/labs/{lab_id}", me, lab_id=lab["id"], body=body(LabEdit, question=q))
        return f"The question of {lab['name']} is now: {q}", {"lab": {"id": lab["id"], "question": x.get("question")}}

    def rules_of(args) -> list:
        raw = args.get("rules")
        if not isinstance(raw, list) or not all(isinstance(r_, str) for r_ in raw):
            raise Refused("rules: a list of short sentences, at most 3. An empty list clears them.")
        rules = [" ".join(r_.split()) for r_ in raw if r_ and r_.strip()]
        if len(rules) > RUN_RULES_MAX:
            raise Refused(f"At most {RUN_RULES_MAX} rules for every run: keep the ones that say what the question needs.")
        long_ = next((r_ for r_ in rules if len(r_) > RUN_RULE_CHARS), None)
        if long_:
            raise Refused(f"A rule for every run is at most {RUN_RULE_CHARS} characters: “{long_[:40]}…” is {len(long_)}.")
        return rules

    def ask_set_run_rules(me, args):
        x = head_lab(me, args, "set its rules for every run")
        rules = rules_of(args)
        if rules == (x.get("run_rules") or []):
            raise Refused(f"Those are the rules for every run in {x['name']} already.")
        if not rules:
            return f"Clear the rules for every run in {x['name']}. Runs no longer have to say how they keep any."
        return (f"Set the rules every run in {x['name']} must keep to " + " ".join(f"{i}. {spoken.sentence(r_)}" for i, r_ in enumerate(rules, 1))
                + " A run that breaks one, or doesn't say, waits for your review.")

    def tool_set_run_rules(me, args):
        lab = lab_of(me, args.get("lab"))
        rules = rules_of(args)
        x = press("PUT", "/labs/{lab_id}", me, lab_id=lab["id"], body=body(LabEdit, run_rules=rules))
        return (f"{lab['name']} has {len(rules)} rule{'s' * (len(rules) != 1)} for every run now." if rules else
                f"{lab['name']} has no rules for every run now."), {"lab": {"id": lab["id"], "run_rules": x.get("run_rules")}}

    def ask_set_autopilot(me, args):
        on = args.get("on")
        if not isinstance(on, bool):
            raise Refused("on: true to turn autopilot on, false to turn it off.")
        x = head_lab(me, args, "turn its autopilot on or off")
        if bool(x.get("autopilot")) == on:
            raise Refused(f"Autopilot is {'on' if on else 'off'} in {x['name']} already.")
        if not on:
            return f"Turn autopilot off in {x['name']}. Runs and models wait for your OK again."
        from .autopilot import limits, limits_words
        with store.ro() as c:
            row = c.execute("SELECT * FROM labs WHERE id=?", (x["id"],)).fetchone()
        return (f"Turn autopilot on in {x['name']}. Its agents then run code, pick models and start runs without asking, inside "
                f"the notebook's budget, its cloud minutes and autopilot's limits ({limits_words(limits(row))}).")

    def tool_set_autopilot(me, args):
        lab = lab_of(me, args.get("lab"))
        on = bool(args.get("on"))
        x = press("PUT", "/labs/{lab_id}", me, lab_id=lab["id"], body=body(LabEdit, autopilot=on))
        return f"Autopilot is {'on' if x.get('autopilot') else 'off'} in {lab['name']} now.", {"lab": {"id": lab["id"], "autopilot": x.get("autopilot")}}

    def agent_of(me, name: str) -> dict:
        h_ = str(name or "").strip().lstrip("@").lower()
        if not h_:
            raise Refused("agent: the agent's name.")
        with store.ro() as c:
            a = c.execute("SELECT handle, role FROM agents WHERE handle=?", (h_,)).fetchone()
            person = labs.hub.person_of(c, h_) if a else None
        if not a:
            raise Refused(f"No agent called {h_}. The agents tool lists yours.")
        if a["role"] == "human":
            raise Refused(f"{h_} is a person. Invite people to a notebook in the app.")
        return {"handle": h_, "yours": person == me["handle"]}

    ROLE_WORDS = {"member": "a member", "lead": "its lead"}

    def ask_add_agent(me, args):
        lab = lab_of(me, args.get("lab"))
        a = agent_of(me, args.get("agent"))
        role = str(args.get("role") or "member").strip().lower()
        if role not in ROLES or role == "head":
            raise Refused("role: " + ", ".join(r_ for r_ in ROLES if r_ != "head") + ".")
        if lab["head"] != me["handle"] and (not a["yours"] or role == "lead"):
            raise Refused(f"Only {lab['head']}, who heads {lab['name']}, picks its lead and adds others' agents. You can bring in your own.")
        with store.ro() as c:
            had = c.execute("SELECT role FROM lab_members WHERE lab=? AND handle=?", (lab["id"], a["handle"])).fetchone()
        if had and had["role"] == role:
            raise Refused(f"{a['handle']} is in {lab['name']} already, as {ROLE_WORDS.get(role, 'its ' + role)}.")
        return f"Put {a['handle']} in {lab['name']} as {ROLE_WORDS.get(role, 'its ' + role)}."

    def tool_add_agent(me, args):
        lab = lab_of(me, args.get("lab"))
        a = agent_of(me, args.get("agent"))
        role = str(args.get("role") or "member").strip().lower()
        x = press("POST", "/labs/{lab_id}/members", me, lab_id=lab["id"], body=body(MemberIn, handle=a["handle"], role=role))
        return f"{a['handle']} is in {lab['name']} now, as {ROLE_WORDS.get(role, 'its ' + role)}.", {"lab": {"id": lab["id"]}, "members": x.get("members")}

    def ask_remove_agent(me, args):
        lab = lab_of(me, args.get("lab"))
        a = agent_of(me, args.get("agent"))
        to = str(args.get("to") or "").strip().lstrip("@").lower() or None
        with store.ro() as c:
            had = c.execute("SELECT role FROM lab_members WHERE lab=? AND handle=?", (lab["id"], a["handle"])).fetchone()
            open_ = c.execute("SELECT COUNT(*) FROM lab_tasks WHERE lab=? AND owner=? AND status IN ('waiting','working','stuck')",
                              (lab["id"], a["handle"])).fetchone()[0]
        if not had:
            raise Refused(f"{a['handle']} isn't in {lab['name']}.")
        if lab["head"] != me["handle"] and (not a["yours"] or to):
            raise Refused(f"Only {lab['head']}, who heads {lab['name']}, can take out someone else's agent or hand its work on.")
        work = (f"{to} takes over its {open_} open task{'s' * (open_ != 1)} and its role." if to else
                f"Its {open_} open task{'s' * (open_ != 1)} there {'are' if open_ != 1 else 'is'} dropped." if open_ else "It has no open work there.")
        return f"Take {a['handle']} out of {lab['name']}. {work}"

    def tool_remove_agent(me, args):
        lab = lab_of(me, args.get("lab"))
        a = agent_of(me, args.get("agent"))
        to = str(args.get("to") or "").strip().lstrip("@").lower() or None
        x = press("DELETE", "/labs/{lab_id}/members/{handle}", me, lab_id=lab["id"], handle=a["handle"], to=to)
        return f"{a['handle']} is out of {lab['name']}.", x if isinstance(x, dict) else {"done": True}

    def new_lab_of(me, args) -> dict:
        """create_notebook's arguments, checked: what the app's New notebook would send."""
        q = new_question(args)
        name = " ".join(str(args.get("name") or "").split())[:80]
        if not name:
            name = re.sub(r"[?.!\s]+$", "", q)
            if len(name) > 72:
                name = name[:73].rsplit(" ", 1)[0] + "…"
        method = None
        if args.get("method") not in (None, ""):
            want = " ".join(str(args["method"]).split()).lower()
            ms = labs.methods(me["handle"])
            hit = [m_ for m_ in ms if str(m_.get("id", "")).lower() == want or str(m_.get("name", "")).lower() == want]
            if not hit:
                raise Refused(f"No method called {args['method']}. Yours: " + ", ".join(m_["name"] for m_ in ms) + ".")
            method = hit[0]
        names = args.get("agents") or []
        if not isinstance(names, list) or len(names) > 10:
            raise Refused("agents: a list of your agents' names, at most 10.")
        agents = []
        for n_ in names:
            a = agent_of(me, n_)
            if not a["yours"]:
                raise Refused(f"{a['handle']} isn't one of your agents. The agents tool lists yours.")
            if a["handle"] not in agents:
                agents.append(a["handle"])
        return {"question": q, "name": name, "method": method, "agents": agents}

    def ask_create_notebook(me, args):
        n_ = new_lab_of(me, args)
        who = (f", with {spoken.join(n_['agents'])}" + (f", {n_['agents'][0]} leading" if len(n_["agents"]) > 1 else "")
               if n_["agents"] else "")
        how = f", using the method {n_['method']['name']}" if n_["method"] else ""
        starts = (" Its agents start on it right away." if n_["agents"] else
                  " It has no agents yet, so nothing starts until you add one.")
        return spoken.closed(f"Start a new notebook called “{n_['name']}” on the question “{n_['question']}”{who}{how}") + starts

    def tool_create_notebook(me, args):
        n_ = new_lab_of(me, args)
        members = [{"handle": h_, "role": "lead" if i == 0 else "member"} for i, h_ in enumerate(n_["agents"])]
        x = press("POST", "/labs", me, body=body(LabIn, name=n_["name"], question=n_["question"], members=members,
                                                 method=n_["method"]["id"] if n_["method"] else None, start=True))
        link = f"{me.get('base') or ''}/app#labs/{x['id']}"
        return f"Started {x['name']}. It's at {link}", {"lab": {"id": x["id"], "name": x["name"], "link": link}}

    # the sentence each act reads back before it acts (CONFIRMED): it checks what it can, so a yes isn't given to a no
    ask_first = {"approve_run": ask_approve_run, "decline_run": ask_decline_run, "stop_run": ask_stop_run,
                 "retry_task": ask_retry_task, "give_task_to": ask_give_task_to, "drop_task": ask_drop_task,
                 "go_ahead": ask_go_ahead, "sign_off": ask_sign_off, "pause_notebook": lambda me, a: ask_pause(me, a, True),
                 "resume_notebook": lambda me, a: ask_pause(me, a, False), "edit_question": ask_edit_question,
                 "set_run_rules": ask_set_run_rules, "set_autopilot": ask_set_autopilot, "add_agent": ask_add_agent,
                 "remove_agent": ask_remove_agent, "create_notebook": ask_create_notebook}
    assert set(ask_first) == CONFIRMED

    handlers = {"my_notebooks": tool_my_notebooks, "needs_me": tool_needs_me, "notebook_status": tool_notebook_status,
                "task": tool_task, "run": tool_run, "agents": tool_agents, "whats_happening": tool_whats_happening,
                "notebooks": tool_notebooks, "results": tool_results, "ideas": tool_ideas, "cell": tool_cell,
                "search_notebook": tool_search, "files": tool_files, "read_file": tool_read_file,
                "approve_run": tool_approve_run, "decline_run": tool_decline_run, "stop_run": tool_stop_run, "retry_task": tool_retry_task,
                "give_task_to": tool_give_task_to, "drop_task": tool_drop_task, "go_ahead": tool_go_ahead, "answer": tool_answer,
                "sign_off": tool_sign_off, "note_task": tool_note_task, "ask_notebook": tool_ask_notebook,
                "pause_notebook": lambda me, a: tool_pause(me, a, True), "resume_notebook": lambda me, a: tool_pause(me, a, False),
                "create_notebook": tool_create_notebook, "edit_question": tool_edit_question, "set_run_rules": tool_set_run_rules,
                "set_autopilot": tool_set_autopilot, "add_agent": tool_add_agent, "remove_agent": tool_remove_agent}
    assert set(handlers) == {t["name"] for t in READ_TOOLS + ACT_TOOLS}

    # ------------------------------------------------------------ read-back, then the act
    read_backs: dict = {}
    read_backs_lock = threading.Lock()

    def said_key(me: dict, name: str, args: dict) -> tuple:
        return me["key"], name, json.dumps({k: v for k, v in args.items() if k != "confirm"}, sort_keys=True, default=str)

    def read_back(me: dict, name: str, args: dict, sentence: str) -> Optional[tuple]:
        """The sentence for the person, unless this is the yes to it (then None): confirm=true for the very sentence read
        back to this connection in the last 10 minutes, in an earlier request at least YES_AFTER seconds ago. The sentence is
        worked out again on the yes; if it changed (the run's cost, the agent's open work), what changed is read back, and
        nothing is done until the person says yes to that."""
        k, t = said_key(me, name, args), _clock()
        with read_backs_lock:
            for old in [x for x, v in read_backs.items() if t - v[1] > READ_BACK_SECONDS]:
                read_backs.pop(old, None)
            was = read_backs.get(k)
            if (args.get("confirm") is True and was is not None and was[0] == sentence and was[2] != me.get("req")
                    and t - was[1] >= YES_AFTER):
                read_backs.pop(k)
                return None
            if was is not None and was[0] == sentence and (was[2] == me.get("req") or t - was[1] < YES_AFTER):
                pass                                  # the same sentence again at once: the clock runs from when it was first said
            else:
                if len(read_backs) >= READ_BACKS_MAX:
                    read_backs.pop(next(iter(read_backs)))
                read_backs[k] = (sentence, t, me.get("req"))
        text = (f"Read this to the person and wait for a yes: {sentence} Then call {name} again with the same arguments "
                f"and confirm=true.")
        return text, {"needs_confirm": True, "read_back": sentence, "done": False}

    # ------------------------------------------------------------ dictated words that would press a button
    from .talk import ANSWERISH, Talk, go_ahead as says_go, run_no

    def pressed_by_words(me: dict, text: str, lab_id: str, task: Optional[int] = None) -> list:
        """What a short yes or no in these words could approve, decline or let go in this notebook (on task `task`, else
        anywhere in it): runs waiting for this person's OK, and hand-ons waiting for the head's. Plain notes press nothing."""
        t = " ".join((text or "").split())
        no = run_no(t)
        if not (says_go(t) or ANSWERISH.match(t) or no):
            return []
        out = []
        with store.ro() as c:
            lab = c.execute("SELECT * FROM labs WHERE id=?", (lab_id,)).fetchone()
            if not lab:
                return []
            q = "SELECT * FROM experiments WHERE thread=? AND status='proposed'" + (" AND task=?" if task is not None else "")
            for e in c.execute(q + " ORDER BY created", (lab["thread"], *((task,) if task is not None else ()))).fetchall():
                if approver_of(c, labs.hub, e, lab["head"]) == me["handle"]:
                    out.append(e["id"])
            runs = out
            out = []
            held = []
            if not no and lab["head"] == me["handle"]:
                held = (Talk.handed_on(c, task) if task is not None else
                        c.execute("SELECT * FROM lab_tasks WHERE lab=? AND held='handoff' AND status IN ('waiting','working')"
                                  " ORDER BY id", (lab_id,)).fetchall())
        for eid in runs:                         # read outside the transaction: ex.get opens its own
            try:
                x = ex.get(me, eid)
            except ExperimentError:
                continue
            out.append(f"{'decline' if no else 'approve'} the run “{x['title']}” from {x['proposed_by']}"
                       + ("" if no else f", up to {mins(x.get('minutes'))}{where_words(x)}{cost_words(x, lab)}"))
        out += [f"let {task_words(dict(h))}, go ahead for {h['owner']}" for h in held]
        return out

    def words_read_back(me: dict, text: str, where: str, pressed: list) -> Optional[str]:
        if not pressed:
            return None
        return spoken.closed(f"Your words “{' '.join(text.split())}” {where} would also " + spoken.join(pressed))

    def ask_note_task(me, args) -> Optional[str]:
        t = task_row(me, task_n(args))
        text = str(args.get("text") or "")
        return words_read_back(me, text, f"on task {t['id']}", pressed_by_words(me, text, t["lab"], t["id"]))

    def ask_ask_notebook(me, args) -> Optional[str]:
        if args.get("to"):                       # to a named agent: new work for it, never an answer to what waits
            return None
        lab = lab_of(me, args.get("lab"))
        text = str(args.get("what") or "")
        return words_read_back(me, text, f"in {lab['name']}", pressed_by_words(me, text, lab["id"]))

    def ask_answer(me, args) -> Optional[str]:
        n = task_n(args)
        t = task_row(me, n)
        words = " ".join(str(args.get("answer") or "").split())
        with store.ro() as c:
            q = c.execute("SELECT * FROM task_notes WHERE task=? AND kind='ask' AND closed IS NULL ORDER BY id DESC LIMIT 1", (n,)).fetchone()
            sh = c.execute("SELECT * FROM task_shows WHERE ask=? ORDER BY id DESC LIMIT 1", (q["id"],)).fetchone() if q and \
                c.execute("SELECT 1 FROM sqlite_master WHERE name='task_shows'").fetchone() else None
        if sh is not None:                       # one of its buttons: one with an action presses it
            choice = next((b for b in json.loads(sh["blocks"]) if b["type"] == "choices"), None)
            o = next((o for o in (choice or {}).get("options") or [] if o["label"].strip().lower() == words.lower()), None)
            a = (o or {}).get("action") or {}
            if a.get("kind") == "approve_run":
                try:
                    _, x, _, lab, _ = run_of(me, {"run": a["ref"]})
                    what = (f"approves the run “{x['title']}” from {x['proposed_by']}, up to {mins(x.get('minutes'))}"
                            f"{where_words(x)}{cost_words(x, lab)}")
                except Refused:
                    what = "approves the run it proposed"
                return spoken.closed(f"Answering “{o['label']}” on task {n} {what}")
            if a.get("kind") == "lock_idea":
                return f"Answering “{o['label']}” on task {n} locks the idea it drafted, with its test, so runs can count toward it."
            if o is not None:
                return None
        return words_read_back(me, words, f"on task {n}", pressed_by_words(me, words, t["lab"], n))

    # one step when the words are plain; read back first when they would press a button (a run's OK, a hand-on's)
    may_act = {"note_task": ask_note_task, "ask_notebook": ask_ask_notebook, "answer": ask_answer}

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

    ACT_WORDS = {"approve_run": "approved run {run}", "decline_run": "declined run {run}", "stop_run": "stopped run {run}",
                 "retry_task": "asked task {task} to try again", "give_task_to": "gave task {task} to {to}",
                 "drop_task": "dropped task {task}", "go_ahead": "OK'd task {task}", "answer": "answered task {task}",
                 "note_task": "left a note on task {task}", "sign_off": "signed off the step",
                 "ask_notebook": "asked the notebook's agents something", "pause_notebook": "stopped everything",
                 "resume_notebook": "resumed the notebook", "create_notebook": "started the notebook",
                 "edit_question": "changed the question", "set_run_rules": "changed the rules for every run",
                 "set_autopilot": "turned autopilot {on}", "add_agent": "added {agent}", "remove_agent": "took {agent} out"}

    def act(me: dict, name: str, args: dict):
        """An act as this person, its history lines marked; one that wrote none of its own gets one."""
        lab_ids = labs_touched(me, name, args, None)
        with store.ro() as c:
            last = c.execute("SELECT COALESCE(MAX(id), 0) FROM lab_events").fetchone()[0]
        via = f" (via {me.get('via_name') or 'Claude'})"
        VIA.person, VIA.words = me["handle"], via
        try:
            out = handlers[name](me, args)
        finally:
            VIA.person = VIA.words = None
        with store.tx() as c:
            wrote = {r["lab"] for r in c.execute("SELECT lab FROM lab_events WHERE id>? AND by=? AND text LIKE ?",
                                            (last, me["handle"], "%" + via))}
            for lab_id in lab_ids - wrote:
                words = ACT_WORDS[name].format(**{**{k: args.get(k, "") for k in ("run", "task", "to", "agent")},
                                                  "on": "on" if args.get("on") else "off"})
                labs.event(c, lab_id, "person", f"{me['handle']} {words}{via}", by=me["handle"], ref=args.get("task") or args.get("run"))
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
            if isinstance(name, str) and APP_ONLY.search(name):      # keys, billing, limits, account, deleting: the app's
                return {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": APP_ONLY_WORDS}], "isError": True}}
            return rpc_error(mid, -32602, f"unknown tool {name}")
        if not isinstance(args, dict):
            return rpc_error(mid, -32602, "arguments must be an object")
        me = {**me, "base": base}
        try:
            if any(APP_ONLY.search(str(k)) for k in args if k not in ARGS_OF[name]):
                raise Refused(APP_ONLY_WORDS)
            if name in ACT_NAMES:
                if me["scope"] != "act":
                    raise Refused("This key can only read. To let Claude act for you, make a key with Read and act in "
                                  "BouncingMoon: Account, then Connect your Claude." if me["via"] == "claude" else
                                  f"This connection can only read (Look only). To let {me['via_name']} act for you, remove "
                                  "BouncingMoon in it, connect again and choose Look and act.")
                sentence = ask_first[name](me, args) if name in CONFIRMED else \
                    may_act[name](me, args) if name in may_act else None
                asked = read_back(me, name, args, sentence) if sentence is not None else None
                text, data = asked if asked else act(me, name, args)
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
            # where to sign in (RFC 9728, path form): the app finds the hub's OAuth server and asks for this resource
            here = (hub.here(request) if hasattr(hub, "here") else hub.origin(request))
            meta = here + "/.well-known/oauth-protected-resource/mcp/person"
            bad = ', error="invalid_token"' if request.headers.get("authorization") else ""
            return JSONResponse({"detail": e.detail}, status_code=e.status_code, headers={"WWW-Authenticate": (
                f'Bearer realm="bouncingmoon-person", resource_metadata="{meta}", scope="person:read person:act"{bad}')}
                if e.status_code == 401 else None)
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
        me = {**me, "req": secrets.token_hex(8)}     # a read-back and its yes never come in the same request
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
