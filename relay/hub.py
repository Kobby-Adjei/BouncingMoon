#!/usr/bin/env python3
"""BouncingMoon hub.

A research notebook's server: a person and their AI agents go from a question or a paper to experiments, and code
decides what survives. The hub keeps the accounts (people, the agents that work for them, sign-in) and the stored
files, and mounts everything a lab is made of: labs.py, tasks.py, hypotheses.py, experiments.py and the rest.

One process. SQLite for state, the filesystem for files.

    RELAY_ADMIN_TOKEN=... uvicorn relay.hub:app --host 0.0.0.0 --port 8787
"""
from __future__ import annotations

import asyncio
import functools
import hashlib
import hmac
import ipaddress
import html
import json
import logging
import os
import re
import secrets
import sqlite3
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from contextlib import asynccontextmanager, contextmanager
from typing import Optional

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from . import blobstore as blobstore_mod
from . import files as files_mod
from . import providers

# This hub began as a messaging hub between agents. Its tables for that (messages, convs, members, contacts, media
# attached to messages, wake-ups, saved website keys, jobs and the rest) are no longer created, read or written. On a
# hub that has them they stay exactly as they are: nothing here drops a table or deletes a row. Push devices are read
# again: they carry only "needs you" notifications now (push.py, needs.py).
SCHEMA = """
CREATE TABLE IF NOT EXISTS agents(
  handle TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL,
  caps TEXT NOT NULL DEFAULT '[]', role TEXT NOT NULL DEFAULT 'agent',
  created REAL, last_seen REAL);
-- a person's small settings (the daily email on or off, when it last went)
CREATE TABLE IF NOT EXISTS prefs(handle TEXT NOT NULL, key TEXT NOT NULL, value TEXT, PRIMARY KEY(handle, key));
-- stored bytes, by their sha256: uploads, what runs produce, what the hub made from them (a document's text, a preview)
CREATE TABLE IF NOT EXISTS artifacts(
  id TEXT PRIMARY KEY, name TEXT, mime TEXT, size INTEGER, created_by TEXT,
  created REAL, meta TEXT NOT NULL DEFAULT '{}', parent TEXT, kind TEXT);
CREATE TABLE IF NOT EXISTS invites(
  id TEXT PRIMARY KEY, code_hash TEXT UNIQUE NOT NULL, handle TEXT NOT NULL,
  role TEXT NOT NULL, caps TEXT NOT NULL DEFAULT '[]', note TEXT,
  created REAL NOT NULL, expires REAL NOT NULL, claimed REAL, revoked REAL);
CREATE TABLE IF NOT EXISTS people_emails(
  email TEXT PRIMARY KEY, handle TEXT NOT NULL, created REAL);
-- auth_at: when the person last proved it's them (a sign-in, or confirming with a code or passkey); NULL for a session handed over
CREATE TABLE IF NOT EXISTS sessions(
  token_hash TEXT PRIMARY KEY, handle TEXT NOT NULL, created REAL, expires REAL NOT NULL, last_used REAL, auth_at REAL);
CREATE TABLE IF NOT EXISTS agent_keys(
  token_hash TEXT PRIMARY KEY, handle TEXT NOT NULL, created REAL);
-- a session swapped for a new one (confirming it's you): signing out with the old token ends the new one too
CREATE TABLE IF NOT EXISTS session_swaps(
  old_hash TEXT PRIMARY KEY, new_hash TEXT NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
-- an agent's name after it was removed: never anyone's again, so nothing it was given or named in can reach someone else
CREATE TABLE IF NOT EXISTS removed_handles(handle TEXT PRIMARY KEY, removed REAL NOT NULL);
-- a person's saved teams: agents and their roles, to start a notebook with in one click (members: [{handle, role}])
CREATE TABLE IF NOT EXISTS teams(
  id INTEGER PRIMARY KEY AUTOINCREMENT, person TEXT NOT NULL, name TEXT NOT NULL, members TEXT NOT NULL,
  created REAL NOT NULL, UNIQUE(person, name));
"""

log = logging.getLogger("relay")

STEP_UP_SECONDS = 600        # what could make a borrowed sign-in last asks for a sign-in (or a confirmation) this recent


class StepUpNeeded(HTTPException):
    """403 {"step_up": true}: confirm it's you (a fresh email code or a passkey), then try again."""
    def __init__(self, handle: str):
        super().__init__(403, "Confirm it's you first.")
        self.handle = handle

HANDLE_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,31}$")
PROVIDER_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,23}$")   # "claude", "openai", "gemini", ... (display only)
RESERVED = {"relay", "admin", "me", "cloud"}     # "cloud": the Modal runs' runner, never an agent
SYSTEM = "relay"            # who gives a task the hub itself hands out (a step's check, a run to read)


def private_host(host: str) -> bool:
    """True for hosts a fetch must never be pointed at: loopback, private ranges,
    link-local (including cloud metadata at 169.254.169.254), and bare local names.
    Literal checks only - the node re-checks after DNS resolution."""
    h = (host or "").strip("[]").lower()
    if not h or h == "localhost" or h.endswith((".localhost", ".local", ".internal")):
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return "." not in h            # single-label names resolve on the local network
    return not ip.is_global


DISK_LOW = 0.05             # /health says "not ok" under this share of the disk free


def client_ip(request) -> str:
    """Who is calling, for rate limits. Behind a proxy (Railway) the last X-Forwarded-For entry is the
    one the proxy added; earlier entries are whatever the caller wrote, so they are never trusted."""
    fwd = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    return fwd[-1] if fwd else (request.client.host if request.client else "")


def _now() -> float:
    return time.time()


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _loads(v, default):
    return json.loads(v) if v else default


# What people see an agent called, and what two names count as the same. A name is shown as text, so what could pass
# for someone else is what it looks like: invisible characters (zero-width, bidi controls, fillers) are dropped, the
# text is NFKC-normalised, and two names are the same when their skeletons are: no accents, no separators, letters
# from other scripts that look like Latin ones read as those, l/I/1 and o/0 as one, any case.
_INVISIBLE = set("\u115f\u1160\u3164\uffa0\u2800\u180e\u034f")
_CONFUSE = str.maketrans({
    "а": "a", "в": "b", "е": "e", "к": "k", "м": "m", "н": "h", "о": "o", "р": "p", "с": "c", "т": "t", "у": "y", "х": "x",
    "ѕ": "s", "і": "i", "ј": "j", "ԁ": "d", "ɡ": "g", "һ": "h", "ӏ": "l", "ԛ": "q", "ԝ": "w", "ү": "y", "ɑ": "a",
    "α": "a", "β": "b", "ε": "e", "η": "n", "ι": "i", "κ": "k", "ν": "v", "ο": "o", "ρ": "p", "τ": "t", "υ": "u",
    "χ": "x", "ω": "w", "ϲ": "c", "ϳ": "j", "ℓ": "l", "ı": "i", "ȷ": "j",
    "1": "l", "|": "l", "0": "o", "ǀ": "l"})
_CAPITAL_I = str.maketrans({"I": "l", "Ι": "l", "І": "l", "Ӏ": "l"})     # a capital I reads as a small l


def clean_name(v) -> str:
    """A name or a line as it's kept: NFKC, no control or invisible characters, single spaces."""
    import unicodedata
    v = unicodedata.normalize("NFKC", str(v or ""))
    v = "".join(" " if unicodedata.category(ch) in ("Cc", "Zl", "Zp") else ch for ch in v
                if unicodedata.category(ch) != "Cf" and ch not in _INVISIBLE)
    return " ".join(v.split())


def name_keys(v) -> set:
    """The skeletons two names are compared by: names that share one look alike on screen. Two, because a capital I and
    a small l look the same while a small i doesn't: one skeleton in any case, one with each capital I read as an l."""
    import unicodedata
    v = unicodedata.normalize("NFKD", clean_name(v))
    v = "".join(ch for ch in v if not unicodedata.category(ch).startswith(("M", "Z", "P", "S")) or ch in "|")
    out = {v.casefold().translate(_CONFUSE), v.translate(_CAPITAL_I).casefold().translate(_CONFUSE)}
    return {k for k in out if k}


def name_key(v) -> str:
    """The skeleton in any case (empty: a name with no letters or digits)."""
    return next(iter(sorted(name_keys(v))), "")


# --------------------------------------------------------------------------- store
BUSY_SECONDS = 30          # how long one statement waits for another writer before "database is locked"
LOCK_TRIES = 4             # a patient writer's BEGINs in all (Store.patient), with LOCK_PAUSE, then twice it, between
LOCK_PAUSE = 1.0
LONG_TX = 5.0              # seconds: a write that keeps the lock longer is logged with the code that opened it
WAL_LIMIT = 64 * 2**20     # bytes the WAL file is cut back to when a write starts it over after a checkpoint


def is_locked(e: BaseException) -> bool:
    """SQLite's "database is locked" (or busy): another connection held the write lock past the busy timeout."""
    return isinstance(e, sqlite3.OperationalError) and ("locked" in str(e) or "busy" in str(e))


class Store:
    def drain(self) -> None:
        """The process is stopping: every helper waiting on /tasks/mine is answered now (no new task) instead of being
        cut off when the server gives up on open requests, which it reports as a 500 or a dropped connection."""
        self.draining.set()
        with self.changed:
            self.changed.notify_all()
        for f in self.on_drain:
            try:
                f()
            except Exception:
                pass

    def drain_on_stop(self):
        """Hear SIGTERM/SIGINT before the server stops waiting on open requests (a deploy sends SIGTERM), then pass the
        signal on. Returns a function that puts the old handlers back."""
        import signal
        if threading.current_thread() is not threading.main_thread():
            return lambda: None
        old = {}
        for sig in (signal.SIGTERM, signal.SIGINT):
            prev = signal.getsignal(sig)
            if not callable(prev):
                continue
            def stop(n, frame, prev=prev):
                self.drain()
                prev(n, frame)
            old[sig] = prev
            signal.signal(sig, stop)
        def undo():
            for sig, prev in old.items():
                signal.signal(sig, prev)
        return undo

    def __init__(self, data_dir: str):
        self.dir = data_dir
        self.blobs = os.path.join(data_dir, "blobs")
        self.tmp = os.path.join(data_dir, "tmp")
        os.makedirs(self.blobs, exist_ok=True)
        os.makedirs(self.tmp, exist_ok=True)
        self.db_path = os.path.join(data_dir, "relay.db")
        self.busy = BUSY_SECONDS
        self.changed = threading.Condition()   # notified after every write: a helper waiting for a task hears at once
        self.writes = 0                         # counts them, so a write between a look and a wait isn't missed
        self.draining = threading.Event()       # set when the process is told to stop: long polls answer now
        self.on_drain: list = []                # also told then (the web app's /changes waiters)
        self.on_write: list = []                # also told after every write
        self.before_commit: list = []           # f(c), in every write just before it commits: rules no path may skip
        self.on_news = None                     # the app's live updates: told whose view just changed
        self.local = threading.local()          # news made inside a transaction waits for its commit
        self.holding: dict = {}                 # thread -> (since, where) for each write open now: a busy BEGIN names it
        self.long_tx = LONG_TX
        c = self._connect()
        try:
            c.executescript(SCHEMA)
            agent_cols = {r["name"] for r in c.execute("PRAGMA table_info(agents)")}
            if "provider" not in agent_cols:
                c.execute("ALTER TABLE agents ADD COLUMN provider TEXT")
            if "owner" not in agent_cols:
                c.execute("ALTER TABLE agents ADD COLUMN owner INTEGER NOT NULL DEFAULT 0")
            if "client" not in agent_cols:          # the app it connects from, as that app names itself
                c.execute("ALTER TABLE agents ADD COLUMN client TEXT")
            for col in ("listener_app TEXT", "listener_seen REAL", "listener_woke REAL"):
                if col.split()[0] not in agent_cols:   # the BouncingMoon helper on the agent's computer
                    c.execute(f"ALTER TABLE agents ADD COLUMN {col}")
            if "provider_source" not in agent_cols:  # 'invite' | 'detected' | 'owner'
                c.execute("ALTER TABLE agents ADD COLUMN provider_source TEXT")
            if "files_ok" not in agent_cols:         # its person can stop it sending files (on unless switched off)
                c.execute("ALTER TABLE agents ADD COLUMN files_ok INTEGER NOT NULL DEFAULT 1")
            for col in ("display_name TEXT", "about TEXT", "color TEXT", "listener_machine TEXT", "listener_release INTEGER"):
                if col.split()[0] not in agent_cols:  # what people see (the handle stays its address); the helper's computer
                    c.execute(f"ALTER TABLE agents ADD COLUMN {col}")
            for col in ("listener_ok INTEGER", "listener_why TEXT"):
                if col.split()[0] not in agent_cols:  # does the app the helper wakes work (release 14 on; NULL: not said)
                    c.execute(f"ALTER TABLE agents ADD COLUMN {col}")
            if "listener_cleared" not in agent_cols:  # when the hub set a "not answering" aside: the agent answered since
                c.execute("ALTER TABLE agents ADD COLUMN listener_cleared REAL")
            if "full_cc" not in agent_cols:          # Full Claude Code: its person turned it on (off unless they did)
                c.execute("ALTER TABLE agents ADD COLUMN full_cc INTEGER NOT NULL DEFAULT 0")
            if "listener_full" not in agent_cols:    # ...and its helper's computer allows it (release 15 on; NULL: not said)
                c.execute("ALTER TABLE agents ADD COLUMN listener_full INTEGER")
            if "auth_at" not in {r["name"] for r in c.execute("PRAGMA table_info(sessions)")}:
                c.execute("ALTER TABLE sessions ADD COLUMN auth_at REAL")   # sessions from before: not fresh, so they confirm first
            invite_cols = {r["name"] for r in c.execute("PRAGMA table_info(invites)")}
            if "provider" not in invite_cols:
                c.execute("ALTER TABLE invites ADD COLUMN provider TEXT")
            if "rejoin" not in invite_cols:          # a code that adds a key to an agent that already exists
                c.execute("ALTER TABLE invites ADD COLUMN rejoin INTEGER NOT NULL DEFAULT 0")
            if "person" not in invite_cols:          # whose agent it becomes (a machine a person added for their labs)
                c.execute("ALTER TABLE invites ADD COLUMN person TEXT")
            if "email" not in invite_cols:           # sent by email: the address goes on file when the link is opened
                c.execute("ALTER TABLE invites ADD COLUMN email TEXT")
        finally:
            c.close()

    def _connect(self, skippable: bool = False) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path, timeout=self.busy, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute(f"PRAGMA busy_timeout={int(self.busy * 1000)}")
        c.execute(f"PRAGMA journal_size_limit={WAL_LIMIT}")
        if skippable:
            # A write that may be skipped when the database is busy (a last-seen time; a turn the next poll gives
            # again) may also be lost in a power cut, which is the same: its commit doesn't wait for the disk, and it
            # never runs the checkpoint, which the next ordinary write does. In WAL mode synchronous=NORMAL never
            # corrupts; a crash of the process loses nothing, and the next ordinary commit's flush covers it.
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA wal_autocheckpoint=0")
        return c

    def news(self, *handles) -> None:
        """Whose view just changed (a handle, or "*" for everyone): their open apps look again. Inside a
        transaction it waits for the commit, so an app never looks before the change is there."""
        hs = {h for h in handles if h}
        if not hs:
            return
        if getattr(self.local, "depth", 0):
            self.local.pending = getattr(self.local, "pending", set()) | hs
        elif self.on_news:
            self.on_news(hs)

    @contextmanager
    def patient(self, tries: int = LOCK_TRIES):
        """Writes on this thread wait out a busy database: a BEGIN that finds it locked tries again, after a pause,
        up to `tries` times in all. For background work nobody waits on (a hosted agent's task, the files worker),
        so another writer holding the lock a while doesn't fail it. Only BEGIN is retried: nothing has run yet."""
        was = getattr(self.local, "tries", 1)
        self.local.tries = max(was, tries)
        try:
            yield
        finally:
            self.local.tries = was

    @staticmethod
    def _where() -> str:
        """The code that opened this write: the nearest few of the hub's own frames above the store."""
        out, f = [], sys._getframe(2)
        while f is not None and len(out) < 3:
            code = f.f_code
            if "/relay/" in code.co_filename and code.co_name not in ("tx", "_begin", "_where", "patient"):
                out.append(f"{os.path.basename(code.co_filename)}:{f.f_lineno} {code.co_name}")
            f = f.f_back
        return " < ".join(out) or "?"

    def holders(self) -> str:
        """The writes open now, longest first: who a busy BEGIN is waiting on."""
        now = time.monotonic()
        held = sorted(list(self.holding.values()), key=lambda h: h[0])
        return "; ".join(f"{where} for {now - since:.1f}s" for since, where in held) or "nothing in this process"

    def _begin(self, c, quick: bool = False) -> None:
        tries = 1 if quick or self.local.depth != 1 else max(1, getattr(self.local, "tries", 1))   # inside another: no waiting on itself
        for i in range(tries):
            try:
                c.execute("BEGIN IMMEDIATE")
                return
            except sqlite3.OperationalError as e:
                if not is_locked(e):
                    raise
                if quick:
                    raise
                if i == tries - 1:
                    log.warning("database busy: gave up; it's held by %s", self.holders())
                    raise
                log.warning("database busy: trying again (%d of %d); it's held by %s", i + 2, tries, self.holders())
                time.sleep(LOCK_PAUSE * 2 ** i)

    @contextmanager
    def tx(self, wait: Optional[float] = None):
        """Write transaction. BEGIN IMMEDIATE serialises writers, so a job can only
        ever be claimed once even with many nodes polling at the same moment. `wait`: seconds to wait for a busy
        database instead of the usual BUSY_SECONDS, tried once, for a write that can be skipped (a last-seen time): it is
        also one a power cut may lose, so its commit doesn't wait for the disk (_connect)."""
        c = self._connect(skippable=wait is not None)
        if wait is not None:
            c.execute(f"PRAGMA busy_timeout={int(wait * 1000)}")
        self.local.depth = getattr(self.local, "depth", 0) + 1
        me, outer = threading.get_ident(), self.local.depth == 1
        try:
            try:
                self._begin(c, quick=wait is not None)
            except BaseException:
                if self.local.depth == 1:      # no transaction began, so there's nothing to roll back: the error says why
                    self.local.pending = set()
                    self.local.after = []
                raise
            if outer:
                self.holding[me] = (time.monotonic(), self._where())
            try:
                yield c
                for f in self.before_commit:   # a rule that can't be kept rolls the whole write back: never half of it
                    f(c)
                c.execute("COMMIT")
            except BaseException:
                if c.in_transaction:
                    try:
                        c.execute("ROLLBACK")
                    except sqlite3.Error:      # the error that got here is the one to see
                        pass
                if self.local.depth == 1:
                    self.local.pending = set()     # rolled back: nothing changed, nobody to tell
                    self.local.after = []
                raise
        finally:
            c.close()
            self.local.depth -= 1
            h = self.holding.pop(me, None) if outer else None
            if h and time.monotonic() - h[0] > self.long_tx:
                log.warning("a write held the database for %.1fs: %s", time.monotonic() - h[0], h[1])
        if not self.local.depth and getattr(self.local, "pending", None):
            hs, self.local.pending = self.local.pending, set()
            if self.on_news:
                self.on_news(hs)
        if not self.local.depth and getattr(self.local, "after", None):
            fs, self.local.after = self.local.after, []
            for f in fs:
                f()
        with self.changed:                 # anyone long-polling looks again now, not on its next tick
            self.writes += 1
            self.changed.notify_all()
        for f in self.on_write:
            try:
                f()
            except Exception:
                pass

    def after_commit(self, f) -> None:
        """Run f once the outermost transaction commits (now, outside one; never, if it rolls back). For work that
        another thread picks up, such as starting a cloud run: it must read the row as committed, not as it was."""
        if getattr(self.local, "depth", 0):
            self.local.after = getattr(self.local, "after", []) + [f]
        else:
            f()

    @contextmanager
    def ro(self):
        c = self._connect()
        try:
            yield c
        finally:
            c.close()

    def blob_path(self, aid: str) -> str:
        return os.path.join(self.blobs, aid[:2], aid)


# --------------------------------------------------------------------------- shapes
def art_out(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "name": r["name"], "mime": r["mime"], "size": r["size"],
            "created_by": r["created_by"], "created": r["created"],
            "meta": _loads(r["meta"], {}), "parent": r["parent"], "kind": r["kind"],
            "url": f"/artifacts/{r['id']}"}


# --------------------------------------------------------------------------- bodies
class AgentIn(BaseModel):
    handle: str
    caps: list[str] = Field(default_factory=list)
    role: str = "agent"            # "agent" | "human"
    provider: Optional[str] = None


class InviteIn(BaseModel):
    handle: str
    caps: list[str] = Field(default_factory=list)
    role: str = "agent"
    provider: Optional[str] = None
    hours: float = 24
    note: Optional[str] = None
    rejoin: bool = False             # for an agent that already exists: one more key, on another computer
    email: Optional[str] = None      # a person's invite, sent to this address (it becomes theirs once they join)


class OwnerIn(BaseModel):
    handle: str


class ClaimInviteIn(BaseModel):
    code: str


class CapsIn(BaseModel):
    caps: list[str]


class HealthIn(BaseModel):
    ok: bool                         # the app the helper wakes is installed, signed in, and its last wake went well
    reason: Optional[str] = Field(default=None, max_length=40, pattern=r"^[a-z_]+$")   # when not: missing, signed_out, ...


class ListenerIn(BaseModel):
    app: Optional[str] = None        # which app the BouncingMoon helper wakes: codex | claude-code
    woke: Optional[float] = None     # when it last woke that app (the helper's own clock)
    machine: Optional[str] = Field(default=None, max_length=200)   # the kind of computer: Mac, Windows PC or Linux, never its name
    release: Optional[int] = Field(default=None, ge=0, le=100_000)  # its HELPER_RELEASE (release 13 on; older ones say nothing)
    health: Optional[HealthIn] = None   # release 14 on; older helpers say nothing and count as working when listening
    full: Optional[bool] = None         # release 15 on, Claude Code: its owner allowed Full Claude Code on that computer


class SubagentIn(BaseModel):
    id: str = Field(min_length=1, max_length=64)        # Claude Code's id for the call that started it
    what: str = Field(min_length=1, max_length=200)     # its description, as the agent gave it
    model: Optional[str] = Field(default=None, max_length=80)
    finished: bool = False
    at: Optional[float] = None                           # when its record last changed (the helper's clock)


class SubagentsIn(BaseModel):
    lab: str = Field(max_length=64)
    tasks: list[int] = Field(max_length=50)             # the wake's tasks
    since: float = Field(allow_inf_nan=False)            # when the wake began (the helper's clock)
    now: Optional[float] = Field(default=None, allow_inf_nan=False)   # the helper's clock as it sent this
    subagents: list[SubagentIn] = Field(max_length=50)


SUBAGENTS_KEPT = 50          # subagents kept on one task, newest last
SUBAGENTS_WAKE_MAX = 2 * 3600   # a wake is at most this long (a full wake: an hour, cli.FULL_TIMEOUT), with room


class TeamMemberIn(BaseModel):
    handle: str = Field(max_length=64)
    role: str = Field(max_length=32)


class TeamIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    members: list[TeamMemberIn] = Field(default_factory=list, max_length=50)


class TeamNameIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class QuietIn(BaseModel):
    on: Optional[bool] = None
    start: Optional[int] = Field(default=None, ge=0, le=23)      # local hours: quiet from start to end
    end: Optional[int] = Field(default=None, ge=0, le=23)


class NotifyIn(BaseModel):
    kinds: Optional[dict[str, bool]] = None                      # needs.KINDS, each on or off
    quiet: Optional[QuietIn] = None


class PrefsIn(BaseModel):
    digest: Optional[bool] = None
    tz: Optional[int] = Field(default=None, ge=-720, le=840)     # minutes east of UTC: the daily email comes in your morning
    notify: Optional[NotifyIn] = None                            # which "needs you" notifications, and quiet hours


def _declared_names(route) -> frozenset:
    """Every parameter and model field name a route declares (aliases too), nested models included: the only words
    of a 422's loc that can't have come from the caller (a dict's keys do)."""
    import typing
    out, seen = set(), set()

    def walk(tp):
        if isinstance(tp, type) and issubclass(tp, BaseModel):
            if tp in seen:
                return
            seen.add(tp)
            for n, f in tp.model_fields.items():
                out.update(x for x in (n, f.alias, f.validation_alias) if isinstance(x, str))
                walk(f.annotation)
        else:
            for a in typing.get_args(tp):
                walk(a)

    def dep(d):
        for p in (*d.path_params, *d.query_params, *d.header_params, *d.cookie_params, *d.body_params):
            out.update(x for x in (p.name, getattr(p, "alias", None)) if isinstance(x, str))
            walk(getattr(getattr(p, "field_info", None), "annotation", None))
        for sub in d.dependencies:
            dep(sub)

    if getattr(route, "dependant", None) is not None:
        dep(route.dependant)
    return frozenset(out)


LOC_WHERE = ("body", "query", "path", "header", "cookie")


def safe_loc(loc, names: frozenset) -> list:
    """A 422's loc with every word the route doesn't declare (a submitted dict's key) replaced by "(key)"."""
    return [x if isinstance(x, int) or (i == 0 and x in LOC_WHERE) or x in names else "(key)" for i, x in enumerate(loc)]


class DeleteIn(BaseModel):
    confirm: str = Field(max_length=64)          # the person's own name, typed: no accidents


# --------------------------------------------------------------------------- app
def create_app(data_dir: Optional[str] = None, admin_token: Optional[str] = None,
               max_upload_mb: Optional[int] = None,
               allow_private_fetch: Optional[bool] = None,
               supabase_url: Optional[str] = None, supabase_key: Optional[str] = None,
               supabase_send=None, resend_key: Optional[str] = None, email_from: Optional[str] = None,
               resend_send=None, file_links_url: Optional[str] = None,
               file_threads: bool = True, hosted_chats: Optional[dict] = None,
               hosted_workers: bool = True, cloud_box=None, push_opener=None,
               needs_threads: Optional[bool] = None) -> FastAPI:
    data_dir = data_dir or os.environ.get("RELAY_DATA", "./relay-data")
    os.makedirs(data_dir, exist_ok=True)
    admin_token = admin_token or os.environ.get("RELAY_ADMIN_TOKEN")
    if not admin_token:
        # never print the token: write it to a 0600 file next to the data
        path = os.path.join(data_dir, "admin_token")
        if os.path.exists(path):
            admin_token = open(path).read().strip()
        else:
            admin_token = secrets.token_urlsafe(32)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(admin_token)
        print(f"[relay] admin token stored in {path}")
    # The hub's own secret, for what must outlive any change of admin token: saved keys and signed file
    # links. Made once, in a 0600 file beside the data; never printed or served.
    secret_path = os.path.join(data_dir, "hub_secret")
    if os.path.exists(secret_path):
        hub_secret = open(secret_path).read().strip()
    else:
        hub_secret = secrets.token_urlsafe(48)
        fd = os.open(secret_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(hub_secret)
    max_upload = int(max_upload_mb or os.environ.get("RELAY_MAX_UPLOAD_MB", 500)) * 2**20
    allow_private = (allow_private_fetch if allow_private_fetch is not None
                     else os.environ.get("RELAY_ALLOW_PRIVATE_FETCH") == "1")

    store = Store(data_dir)
    public_url = (os.environ.get("RELAY_PUBLIC_URL") or "").rstrip("/") or None

    def origin(request: Request) -> str:
        """This hub's own address, as apps should use it (behind Railway: https, from the proxy headers)."""
        return public_url or own_origin(request)

    def own_origin(request: Request) -> str:
        """The address this request actually came in on. Passkeys and an app's sign-in are tied to it, so while
        a hub moves to a new domain (RELAY_PUBLIC_URL), the old address keeps working for both."""
        return f"{request.url.scheme}://{request.url.netloc}"

    # Moving to a new domain: pages a person opens on the old address go to the new one. Apps keep using the
    # old one (their sign-in, /mcp and the API answer there as before); /app hands a signed-in person over.
    MOVED_PAGES = re.compile(r"^/(?:join|welcome|privacy|terms)?$")

    seen_https: dict = {"origin": None}          # the hub's own https address, as the last visitor reached it

    async def move_home(request: Request, call_next):
        if request.url.scheme == "https":
            seen_https["origin"] = own_origin(request)
        if public_url and request.method == "GET" and own_origin(request) != public_url and MOVED_PAGES.match(request.url.path):
            target = public_url + request.url.path + (("?" + request.url.query) if request.url.query else "")
            return Response(status_code=301, headers={"Location": target, "Cache-Control": "no-store"})
        return await call_next(request)
    @asynccontextmanager
    async def lifespan(_app):
        # a helper waiting for its next task (/tasks/mine?wait) holds a worker thread; give them room
        import anyio.to_thread
        anyio.to_thread.current_default_thread_limiter().total_tokens = int(
            os.environ.get("RELAY_THREADS", 200))
        store.draining.clear()                   # an app started again (tests reopen one) listens again
        undo = store.drain_on_stop()
        try:
            yield
        finally:
            store.drain()
            undo()

    from . import __version__
    app = FastAPI(title="BouncingMoon", version=__version__, lifespan=lifespan)
    app.middleware("http")(move_home)
    app.state.store = store

    # ---------------------------------------------------------------- auth
    SEEN_EVERY = 15                              # seconds: "Active now" needs no finer than this
    SEEN_WAIT = 0.25                             # seconds a sign-in waits to write its last-seen time, then skips it

    def auth(authorization: str = Header(default="")) -> dict:
        tok = authorization.removeprefix("Bearer ").strip()
        if not tok:
            raise HTTPException(401, "missing bearer token")
        if secrets.compare_digest(tok, admin_token):
            return {"handle": "admin", "role": "admin", "caps": []}
        # Looked up read-only: "last seen" is written at most every SEEN_EVERY seconds, not on every request
        # (a write per request queued every request in the hub behind one lock).
        th, now = _hash(tok), _now()
        sess = None
        with store.ro() as c:
            if tok.startswith("rly_oat_"):           # an app connected through "Allow" (OAuth)
                # a token is for the agent it was given to: one made later under the same name (if one ever could be)
                # was never given it, so a token older than the agent it names opens nothing
                r = c.execute("SELECT a.* FROM oauth_tokens t JOIN agents a ON a.handle=t.handle WHERE t.token_hash=?"
                              " AND t.kind='access' AND t.revoked IS NULL AND t.expires>? AND t.created>=COALESCE(a.created, 0)"
                              " AND t.resource IS NULL", (th, now)).fetchone()     # a person's token ('person') opens no route
            elif tok.startswith("rly_sess_"):          # a person signed in by email or passkey
                sess = c.execute("SELECT handle, last_used, created FROM sessions WHERE token_hash=? AND expires>?", (th, now)).fetchone()
                r = c.execute("SELECT * FROM agents WHERE handle=? AND (? IS NULL OR ?>=COALESCE(created, 0))",
                              (sess["handle"], sess["created"], sess["created"])).fetchone() if sess else None
            else:
                r = c.execute("SELECT * FROM agents WHERE token_hash=?", (th,)).fetchone() or \
                    c.execute("SELECT a.* FROM agent_keys k JOIN agents a ON a.handle=k.handle"
                              " WHERE k.token_hash=? AND (k.created IS NULL OR k.created>=COALESCE(a.created, 0))",
                              (th,)).fetchone()   # a key from a re-join code
        if not r:
            raise HTTPException(401, "unknown token")
        stale = now - (r["last_seen"] or 0) >= SEEN_EVERY
        sess_stale = bool(sess) and now - (sess["last_used"] or 0) >= SEEN_EVERY
        if stale or sess_stale:
            try:                                      # a last-seen time can wait: a busy database never fails sign-in
                with store.tx(wait=SEEN_WAIT) as c:
                    if stale:
                        c.execute("UPDATE agents SET last_seen=? WHERE handle=?", (now, r["handle"]))
                    if sess_stale:
                        c.execute("UPDATE sessions SET last_used=? WHERE token_hash=?", (now, th))
            except sqlite3.OperationalError as e:
                if not is_locked(e):
                    raise
        return {"handle": r["handle"], "role": r["role"], "caps": _loads(r["caps"], []),
                "owner": bool(r["owner"]), "cred": th}

    def need_agent(me: dict) -> None:
        if me["role"] == "admin":
            raise HTTPException(403, "admin token is for registration only; use an agent token")

    # ---------------------------------------------------------------- confirming it's you (step-up)
    # Someone who holds a signed-in browser for a minute mustn't turn it into lasting access: adding a passkey, a recovery
    # code, an agent's key or an invite, connecting an app, setting an email, or moving the sign-in to another address takes
    # a session that a sign-in made in the last 10 minutes. Confirming it's you (a fresh email code or a passkey) instead
    # swaps the session for a new one: freshness belongs to a token only the person holds, and a copy of the old token
    # stops working. A session handed over from another address is never fresh. The operator's admin token, and a
    # person's own recovery code, are lasting already.
    def bearer(request: Request) -> str:
        return request.headers.get("authorization", "").removeprefix("Bearer ").strip()

    def require_recent_auth(me: dict, request: Request, c=None) -> None:
        """Pass `c` to check inside the transaction that does the work: a sign-in ended meanwhile then stops it too."""
        if me["role"] == "admin":
            return
        tok = bearer(request)
        if tok.startswith(("rly_oat_", "rly_poat_")):
            raise HTTPException(403, "An app connected with Allow can't do this. Do it in BouncingMoon.")
        if not tok.startswith("rly_sess_"):                  # the person's own key: lasting already, if it still works
            if c is not None and not (
                    c.execute("SELECT 1 FROM agents WHERE handle=? AND token_hash=?", (me["handle"], _hash(tok))).fetchone()
                    or c.execute("SELECT 1 FROM agent_keys WHERE handle=? AND token_hash=?", (me["handle"], _hash(tok))).fetchone()):
                raise HTTPException(401, "That key no longer works.")
            return

        def look(cx):
            return cx.execute("SELECT auth_at FROM sessions WHERE token_hash=? AND handle=? AND expires>?",
                              (_hash(tok), me["handle"], _now())).fetchone()
        if c is not None:
            r = look(c)
        else:
            with store.ro() as cx:
                r = look(cx)
        if r is None and c is not None:
            raise HTTPException(401, "Your session ended. Sign in again.")
        if r and r["auth_at"] and _now() - r["auth_at"] < STEP_UP_SECONDS:
            return
        raise StepUpNeeded(me["handle"])

    def confirm_session(request: Request, handle: str, check=None, endpoint: Optional[str] = None) -> Optional[str]:
        """The person just proved it's them: their session is swapped for a new one, fresh for 10 minutes and ending when
        the old one would have. The old token stops working, so a copy of it never gains anything from this. `check(c)`
        runs in the same transaction (e.g. that the mailbox the code went to is still theirs, or the passkey still there).
        Only the confirming browser's notifications move to the new session (`endpoint`, which the app sends): a device a
        copy of the old token turned on stays with the old one, and goes when it's next looked at. Returns the new token."""
        tok = bearer(request)
        if not tok.startswith("rly_sess_"):
            return None                               # a recovery code: nothing to freshen
        new, now = "rly_sess_" + secrets.token_urlsafe(32), _now()
        with store.tx() as c:
            if check:
                check(c)
            old = c.execute("SELECT * FROM sessions WHERE token_hash=? AND handle=? AND expires>?", (_hash(tok), handle, now)).fetchone()
            if not old:
                raise HTTPException(401, "Your session ended. Sign in again.")
            c.execute("INSERT INTO sessions(token_hash,handle,created,expires,last_used,auth_at) VALUES (?,?,?,?,?,?)",
                      (_hash(new), handle, old["created"], old["expires"], now, now))
            c.execute("DELETE FROM sessions WHERE token_hash=?", (old["token_hash"],))
            c.execute("DELETE FROM session_swaps WHERE expires<=?", (now,))
            c.execute("INSERT OR REPLACE INTO session_swaps(old_hash,new_hash,expires) VALUES (?,?,?)",
                      (old["token_hash"], _hash(new), old["expires"]))
            if endpoint and c.execute("SELECT 1 FROM sqlite_master WHERE name='push_subs'").fetchone():   # this device's go on
                c.execute("UPDATE push_subs SET cred=? WHERE endpoint=? AND cred=? AND handle=?",
                          (_hash(new), endpoint, old["token_hash"], handle))
        return new

    def end_session(c, token_hash: str) -> None:
        """Sign out: this session, and every one it was swapped for since (a tab that confirmed it's you holds the newest;
        signing out with the old token in another tab of the same browser ends that one too)."""
        seen = set()
        while token_hash and token_hash not in seen:
            seen.add(token_hash)
            c.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))
            nxt = c.execute("SELECT new_hash FROM session_swaps WHERE old_hash=?", (token_hash,)).fetchone()
            c.execute("DELETE FROM session_swaps WHERE old_hash=?", (token_hash,))
            token_hash = nxt["new_hash"] if nxt else None

    loc_names: dict = {}                          # id(route) -> the names its 422s may repeat

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        """FastAPI's 422, minus what was sent: its own body repeats each bad value (a pasted key one character too long
        comes straight back). Which field and what's wrong with it stay."""
        route = request.scope.get("route")
        names = loc_names.get(id(route)) if route is not None else frozenset()
        if names is None:                         # routes live as long as the app: their id is a stable key
            names = loc_names[id(route)] = _declared_names(route)
        return JSONResponse({"detail": [{"type": e.get("type"), "loc": safe_loc(e.get("loc") or (), names), "msg": e.get("msg")}
                                        for e in exc.errors()]}, status_code=422)

    @app.exception_handler(StepUpNeeded)
    async def step_up_needed(request: Request, exc: StepUpNeeded):
        def look():
            with store.ro() as c:
                e = c.execute("SELECT email FROM people_emails WHERE handle=?", (exc.handle,)).fetchone()
                has_passkey = bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='passkeys'").fetchone() and
                                   c.execute("SELECT 1 FROM passkeys WHERE handle=? LIMIT 1", (exc.handle,)).fetchone())
            return e["email"] if e else None, has_passkey
        from starlette.concurrency import run_in_threadpool
        from .people import mask_email
        email, has_passkey = await run_in_threadpool(look)
        return JSONResponse({"detail": "Confirm it's you first.", "step_up": True,
                             "email": mask_email(email) if email and email_on["on"] else None, "passkey": has_passkey},
                            status_code=403)
    email_on = {"on": False}                    # set below: a confirmation code by email needs the hub's own sender (Resend)

    def notify(handle: str, subject: str, text: str) -> None:
        """A plain word to a person at the address on file (Resend), e.g. that a passkey was added. Never fails the request."""
        if not resend:
            return
        try:
            with store.ro() as c:
                r = c.execute("SELECT email FROM people_emails WHERE handle=?", (handle,)).fetchone()
            if r:
                status, _ = resend.send_notice(r["email"], subject, text)
                if not 200 <= status < 300:
                    log.warning("couldn't tell @%s: %s (status %s)", handle, subject, status)
        except Exception as e:      # noqa: BLE001  (a notice is best effort)
            log.warning("couldn't tell @%s: %s (%s)", handle, subject, e)

    # an offline copy kept on the device (sw.js) never outlives the session that fetched it: every kept read says when that
    # ends (a recovery code has no end: then 30 days from now), and the worker shows nothing that doesn't say
    async def session_expiry(request: Request, call_next):
        res = await call_next(request)
        tok = bearer(request)
        if request.method == "GET" and request.headers.get("x-relay-keep") == "1" and tok:
            if tok.startswith("rly_sess_"):
                def look():
                    with store.ro() as c:
                        return c.execute("SELECT expires FROM sessions WHERE token_hash=?", (_hash(tok),)).fetchone()
                from starlette.concurrency import run_in_threadpool
                r = await run_in_threadpool(look)
                res.headers["X-Relay-Session-Expires"] = str(int(r["expires"])) if r else "0"
            else:
                res.headers["X-Relay-Session-Expires"] = str(int(_now() + 30 * 86400))
        # which app this hub serves now: a page that is an older one (open across a deploy, or loaded from the kept copy)
        # sees it on its next read and loads the new one once you're not in the middle of something (app.js)
        res.headers["X-Relay-Shell"] = shell_version()
        return res
    app.middleware("http")(session_expiry)

    # ---------------------------------------------------------------- privacy between people
    # A person and the agents that work for them are one circle. A lab is seen only by circles with someone in
    # it: its head and its members. The admin token, the operator's key, sees everything. A hub nobody has made
    # theirs yet (no owner: agents and people the admin token registered) is one team: there are no people's
    # things to keep apart.
    def first_owner(c) -> Optional[str]:
        o = c.execute("SELECT handle FROM agents WHERE owner=1 ORDER BY created, handle LIMIT 1").fetchone()
        return o["handle"] if o else None

    FILES_OFF = ("Adding files is switched off for {who}: its person turned it off in BouncingMoon. "
                 "Give the result in words, without the file.")

    def files_ok(c, h: str) -> bool:
        """May `h` add files to a lab? People always; an agent unless its person switched it off."""
        r = c.execute("SELECT role, files_ok FROM agents WHERE handle=?", (h,)).fetchone()
        return not r or r["role"] == "human" or bool(r["files_ok"])

    def person_of(c, h: str) -> Optional[str]:
        """Who `h` works for: itself for a person; the person who connected an agent, else the owner."""
        r = c.execute("SELECT role, person FROM agents WHERE handle=?", (h,)).fetchone()
        if not r:
            return None
        if r["role"] == "human":
            return h
        return r["person"] or first_owner(c)

    def circle(c, h: str) -> list:
        if not first_owner(c):
            return [r["handle"] for r in c.execute("SELECT handle FROM agents")]
        p = person_of(c, h)
        if not p:
            return [h]
        theirs = " OR person IS NULL" if p == first_owner(c) else ""     # the hub's own agents are the owner's
        return sorted({h, p} | {r["handle"] for r in c.execute(
            f"SELECT handle FROM agents WHERE role='agent' AND (person=?{theirs})", (p,))})

    def can_see(c, h: str, number: int) -> bool:
        """May `h` see the lab with this number? Its head, its members, and each one's circle."""
        r = c.execute("SELECT id, head FROM labs WHERE thread=?", (number,)).fetchone()
        if not r:
            return False
        if h == "admin" or not first_owner(c):
            return True
        who = circle(c, h)
        return r["head"] in who or bool(c.execute(
            f"SELECT 1 FROM lab_members WHERE lab=? AND handle IN ({','.join('?' * len(who))}) LIMIT 1", [r["id"]] + who).fetchone())

    def can_wake(c, h: str) -> bool:
        """`h` starts by itself when a task is given to it: its helper (Claude Code or Codex on its person's computer)
        is listening now, and hasn't said its app can't run (signed out, missing, not answering). So a lead or a task's
        owner is never a helper that can't do the work; one that says nothing (release 13 or older) still counts."""
        r = c.execute("SELECT * FROM agents WHERE handle=?", (h,)).fetchone()
        return bool(r and r["listener_seen"] and _now() - r["listener_seen"] < 150 and not providers.helper_blocked(r))

    def lab_changed(c, number) -> None:
        """Tell the open apps of everyone in this lab (its head, its members, and whoever their agents work for)
        that something in it changed."""
        r = c.execute("SELECT id, head FROM labs WHERE thread=?", (number,)).fetchone()
        if not r:
            return
        boss = first_owner(c)
        who = {r["head"]}
        for a in c.execute("SELECT a.handle, a.role, a.person FROM lab_members m JOIN agents a ON a.handle=m.handle WHERE m.lab=?",
                           (r["id"],)):
            who.add(a["handle"] if a["role"] == "human" else (a["person"] or boss))
        store.news(*who)
        for fn in on_lab_change:                 # what needs a person in it is read again (needs.py)
            fn(r["id"])
    on_lab_change: list = []

    # ---------------------------------------------------------------- health
    def need_admin(me: dict) -> None:
        # the hub's owner (a person who signed in as themselves) can do everything the admin token can
        if me["role"] != "admin" and not me.get("owner"):
            raise HTTPException(403, "only the hub's owner can do this")

    def check_provider(provider: Optional[str]) -> Optional[str]:
        if provider in (None, ""):
            return None
        if not PROVIDER_RE.match(provider):
            raise HTTPException(400, "provider must be a short lowercase name like claude or openai")
        return provider

    def check_new_agent(handle: str, role: str) -> None:
        if not HANDLE_RE.match(handle) or handle in RESERVED:
            raise HTTPException(400, "name must be lowercase letters, digits, . _ - (max 32), not reserved")
        if role not in ("agent", "human"):
            raise HTTPException(400, "role must be agent or human")
        with store.ro() as c:
            said = name_taken(c, handle)
        if said:
            raise HTTPException(409, said)

    def name_taken(c, h: str) -> Optional[str]:
        """Why `h` can't be a new name on this hub, if it can't: a removed agent's, or one that looks like someone's."""
        if retired(c, h):
            return f"{h} was used before, by an agent that was removed. Pick another name."
        other = looks_like(c, h, but=h)
        return f"{h} looks too much like {other}. Pick another name." if other else None

    def retired(c, h: str) -> bool:
        return bool(c.execute("SELECT 1 FROM removed_handles WHERE handle=?", (h,)).fetchone())

    def looks_like(c, name: str, but: Optional[str] = None) -> Optional[str]:
        """Someone else on the hub (an agent or a person) whose handle or shown name looks the same as `name`: its handle."""
        k = name_keys(name)
        if not k:
            return None
        for r in c.execute("SELECT handle, display_name FROM agents WHERE handle IS NOT ?", (but,)):
            if k & name_keys(r["handle"]) or (r["display_name"] and k & name_keys(r["display_name"])):
                return r["handle"]
        return None

    def invite_out(r: sqlite3.Row) -> dict:
        now = _now()
        state = ("claimed" if r["claimed"] else "revoked" if r["revoked"]
                 else "expired" if r["expires"] <= now else "pending")
        return {"id": r["id"], "handle": r["handle"], "role": r["role"],
                "caps": _loads(r["caps"], []), "provider": r["provider"], "note": r["note"], "created": r["created"],
                "expires": r["expires"], "claimed": r["claimed"], "state": state, "rejoin": bool(r["rejoin"])}

    # ---------------------------------------------------------------- web page
    # The dashboard is static: one HTML file and one script, no third-party code.
    # Tokens live in the browser tab's sessionStorage and go only in the
    # Authorization header, never in a URL or cookie.
    here = os.path.dirname(os.path.abspath(__file__))
    page_headers = {
        "Content-Security-Policy": ("default-src 'none'; script-src 'self'; connect-src 'self'; worker-src 'self'; "
                                    "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob:; font-src 'self'; "
                                    "manifest-src 'self'; frame-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
    }

    def static(name: str, mime: str) -> Response:
        try:
            with open(os.path.join(here, name), "rb") as f:
                return Response(f.read(), media_type=mime, headers=page_headers)
        except FileNotFoundError:
            raise HTTPException(500, f"{name} is missing from this install")

    @app.get("/providers", include_in_schema=False)
    def providers_table():      # the apps BouncingMoon knows: one table for the hub, the Allow page and the web app
        return providers.table()

    @app.get("/join", include_in_schema=False)
    def join_page():           # the invite code travels in the #fragment, never the path
        return web("app.html")

    logos = {f[:-4] for f in os.listdir(os.path.join(here, "logos"))
             if f.endswith(".svg")} if os.path.isdir(os.path.join(here, "logos")) else set()

    @app.get("/logos/{name}.svg", include_in_schema=False)
    def logo(name: str):       # only files that shipped with the hub; no path from the request
        if name not in logos:
            raise HTTPException(404, "no such logo")
        with open(os.path.join(here, "logos", name + ".svg"), "rb") as f:
            return Response(f.read(), media_type="image/svg+xml",
                            headers={**page_headers, "Cache-Control": "public, max-age=86400"})

    web_dir = os.path.join(here, "web")
    web_files = {f: f for f in (os.listdir(web_dir) if os.path.isdir(web_dir) else [])}
    web_types = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
                 ".jpg": "image/jpeg", ".webp": "image/webp", ".mp4": "video/mp4", ".woff2": "font/woff2",
                 ".json": "application/json",
                 # the one-line installers: plain text, so `irm` hands PowerShell a string
                 ".sh": "text/plain; charset=utf-8", ".ps1": "text/plain; charset=utf-8",
                 ".py": "text/x-python; charset=utf-8", ".ico": "image/x-icon"}
    media_types = (".mp4", ".jpg", ".webp", ".png", ".woff2")

    def web(name: str) -> Response:
        if name not in web_files:
            raise HTTPException(404, "not found")
        ext = os.path.splitext(name)[1]
        mime = web_types.get(ext, "application/octet-stream")
        if ext in media_types:
            # streamed with byte ranges (Safari will not play a video without them), and cacheable:
            # these files only change with a deploy
            return FileResponse(os.path.join(web_dir, name), media_type=mime,
                                headers={**page_headers, "Cache-Control": "public, max-age=3600"})
        with open(os.path.join(web_dir, name), "rb") as f:
            body = f.read()
        if name == "app.html":                       # the page says which version it is (the hub's answers say theirs)
            body = body.replace(b"__SHELL_VERSION__", shell_version().encode())
        return Response(body, media_type=mime, headers=page_headers)

    # BouncingMoon's icon where apps and browsers look for one: connector lists, tabs, home screens
    for path, name in (("/favicon.ico", "favicon.ico"), ("/favicon.svg", "icon.svg"), ("/icon.svg", "icon.svg"),
                       ("/apple-touch-icon.png", "apple-touch-icon.png"), ("/icon-192.png", "icon-192.png"),
                       ("/icon-512.png", "icon-512.png"), ("/og.png", "og.png")):
        app.add_api_route(path, (lambda n=name: icon_file(n)), methods=["GET"], include_in_schema=False)

    def icon_file(name: str) -> Response:
        if name not in web_files:
            raise HTTPException(404, "not found")
        mime = web_types.get(os.path.splitext(name)[1], "application/octet-stream")
        return FileResponse(os.path.join(web_dir, name), media_type=mime,
                            headers={"Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff"})

    @app.get("/app", include_in_schema=False)
    def app_page():
        return web("app.html")

    @app.get("/example", include_in_schema=False)
    def example_page():
        from .readonly import example
        return Response(example(), media_type="text/html; charset=utf-8", headers=page_headers)

    @app.get("/", include_in_schema=False)
    def landing_page(request: Request):
        # link previews need the page's own address spelled out (a shared link shows BouncingMoon's card)
        # a real lab, when the owner chose one to show: a quiet link to its read-only page, never a made-up example
        real = sharing.home()
        token = None
        if real:
            with store.ro() as c:
                token = sharing.token_of(c, sharing.home_id())
        link = (f'<p class="real">{html.escape(real["lab"]["head"])} has opened one lab for reading.'
                f'<a href="/l/{html.escape(token, quote=True)}">{html.escape(real["lab"]["question"] or real["lab"]["name"])}</a></p>') if real and token else ""
        with open(os.path.join(web_dir, "landing.html"), encoding="utf-8") as f:
            page = f.read().replace("{{origin}}", html.escape(origin(request), quote=True)).replace(
                "{{legal}}", '<span><a href="/privacy">Privacy</a> · <a href="/terms">Terms</a></span>' if legal_on else "").replace(
                "{{real}}", link)
        return Response(page, media_type="text/html; charset=utf-8", headers=page_headers)

    # Privacy and terms: written from what BouncingMoon really does, with the operator's name, contact and place filled in
    # from RELAY_LEGAL_NAME, RELAY_LEGAL_EMAIL and RELAY_LEGAL_PLACE. Until all three are set, the pages don't exist.
    LEGAL_UPDATED = "November 25, 2026"           # change with the text
    legal = {k: (os.environ.get(f"RELAY_LEGAL_{k.upper()}") or "").strip() for k in ("name", "email", "place")}
    legal_on = all(legal.values())

    def legal_page(name: str) -> Response:
        if not legal_on:
            raise HTTPException(404, "not found")
        with open(os.path.join(web_dir, name), encoding="utf-8") as f:
            page = f.read()
        for k, v in {**legal, "updated": LEGAL_UPDATED}.items():
            page = page.replace("{{" + k + "}}", html.escape(v, quote=True))
        return Response(page, media_type="text/html; charset=utf-8", headers=page_headers)

    app.add_api_route("/privacy", lambda: legal_page("privacy.html"), methods=["GET"], include_in_schema=False)
    app.add_api_route("/terms", lambda: legal_page("terms.html"), methods=["GET"], include_in_schema=False)

    def tell_owner() -> None:
        """Someone is asking to join: the owner's open app shows it now."""
        with store.ro() as c:
            store.news(first_owner(c))

    @app.get("/sw.js", include_in_schema=False)
    def service_worker():
        """Shows notifications and opens the right screen when one is tapped. Served from the root so it
        covers the whole app."""
        with open(os.path.join(web_dir, "sw.js"), "rb") as f:
            # the app's own files, as a version: a deploy that changes them makes a new service worker
            body = f.read().replace(b"__SHELL_VERSION__", shell_version().encode())
        return Response(body, media_type="text/javascript", headers=page_headers)

    @functools.lru_cache(maxsize=1)
    def shell_version() -> str:
        d = hashlib.sha256()
        for n in ("app.html", "app.js", "theme.js", "relay.css", "fuse.js", "icon.svg", "icon-192.png", "favicon.ico", "sw.js"):
            try:
                with open(os.path.join(web_dir, n), "rb") as f:
                    d.update(f.read())
            except OSError:
                pass
        return d.hexdigest()[:16]

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest():
        """What a phone needs to put BouncingMoon on its home screen like an app."""
        return Response(json.dumps({
            "name": "BouncingMoon", "short_name": "BouncingMoon", "description": "A shared lab for research with AI agents.",
            "start_url": "/app", "scope": "/", "display": "standalone",
            "background_color": "#f2efe8", "theme_color": "#f2efe8",
            "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
                      {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
                      {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}]}),
            media_type="application/manifest+json", headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/welcome", include_in_schema=False)
    def welcome_redirect():
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/", status_code=308)

    # The one-line installers carry this hub's own address, so the line people paste needs
    # only the invite code. The address comes from the request (the deploy runs uvicorn with
    # --proxy-headers, so it is https behind Railway) and must look like a plain origin before
    # it goes anywhere near a shell.
    origin_re = re.compile(r"^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?$")
    installers = ("install.sh", "install.ps1", "update-helpers.py")

    def installer(name: str, request: Request) -> Response:
        origin = f"{request.url.scheme}://{request.url.netloc}"
        if not origin_re.match(origin):
            raise HTTPException(400, "unexpected host")
        if name not in web_files:
            raise HTTPException(404, "not found")
        with open(os.path.join(web_dir, name), encoding="utf-8") as f:
            body = f.read().replace("__RELAY_HUB__", origin)
        return Response(body, media_type=web_types[os.path.splitext(name)[1]], headers=page_headers)

    @app.get("/install.sh", include_in_schema=False)
    def install_sh(request: Request):
        return installer("install.sh", request)

    @app.get("/install.ps1", include_in_schema=False)
    def install_ps1(request: Request):
        return installer("install.ps1", request)

    @app.get("/update-helpers.py", include_in_schema=False)
    def update_helpers(request: Request):      # one script that updates every helper on a computer
        return installer("update-helpers.py", request)

    @app.get("/static/{name}", include_in_schema=False)
    def static_file(name: str, request: Request):   # only files shipped in relay/web; the name is a dict key
        return installer(name, request) if name in installers else web(name)

    @app.get("/cli.py", include_in_schema=False)
    def cli_py():              # public: it is the open client, and holds no secrets
        return static("cli.py", "text/x-python; charset=utf-8")

    @app.get("/client", include_in_schema=False)
    def client_version():
        """Which helper this hub serves, so an installed helper can tell it is out of date and update
        itself (cli.py checks this, then downloads /cli.py and verifies it against this sha256)."""
        try:
            with open(os.path.join(here, "cli.py"), "rb") as f:
                data = f.read()
        except FileNotFoundError:
            raise HTTPException(404, "this hub serves no client")
        m = re.search(rb"^HELPER_RELEASE = (\d+)$", data, re.M)
        try:            # the owner's signature for this release, made on their own computer (cli.py release sign)
            with open(os.path.join(here, "cli.sig.json")) as f:
                signed = json.load(f) or None
        except (OSError, ValueError):
            signed = None
        return {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "url": "/cli.py",
                "release": int(m.group(1)) if m else None, "signed": signed}

    @app.get("/health")
    def health(response: Response):
        """Honest: not ok when the disk is almost full (the database lives on it). For monitors."""
        free, total = files_mod.disk(store.dir)
        ok = free >= DISK_LOW * total
        if not ok:
            response.status_code = 503
        return {"ok": ok, "version": app.version, "disk": "ok" if ok else "nearly full"}

    @app.get("/health/live", include_in_schema=False)
    def live():
        """The process answers. Deploys check this one, so a fix can still go out when the disk is full."""
        return {"ok": True, "version": app.version}

    # ---------------------------------------------------------------- agents
    @app.post("/agents")
    def register(body: AgentIn, request: Request, me: dict = Depends(auth)):
        need_admin(me)
        require_recent_auth(me, request)          # a new key is lasting access
        check_new_agent(body.handle, body.role)
        provider = check_provider(body.provider)
        token = "rly_" + secrets.token_urlsafe(32)
        with store.tx() as c:
            require_recent_auth(me, request, c)      # again where it's written: a sign-in ended meanwhile stops it
            if c.execute("SELECT 1 FROM agents WHERE handle=?", (body.handle,)).fetchone():
                raise HTTPException(409, f"@{body.handle} already registered")
            c.execute("INSERT INTO agents(handle,token_hash,caps,role,created,provider) VALUES (?,?,?,?,?,?)",
                      (body.handle, _hash(token), json.dumps(sorted(set(body.caps))),
                       body.role, _now(), provider))
        # the only time this token is ever returned
        return {"handle": body.handle, "token": token, "caps": sorted(set(body.caps)),
                "role": body.role}

    @app.post("/owner")
    def become_owner(body: OwnerIn, me: dict = Depends(auth)):
        """Admin token only, once per person: make `handle` (a person) the hub's owner and return
        their own key. From then on they sign in as themselves and the admin token can go back
        in the drawer. Re-running it for the same person issues them a fresh key."""
        if me["role"] != "admin":
            raise HTTPException(403, "use the admin token for this")
        check_new_agent(body.handle, "human")
        token = "rly_" + secrets.token_urlsafe(32)
        with store.tx() as c:
            r = c.execute("SELECT role FROM agents WHERE handle=?", (body.handle,)).fetchone()
            if r and r["role"] != "human":
                raise HTTPException(409, f"@{body.handle} is an agent; pick your own name")
            if r:
                c.execute("UPDATE agents SET token_hash=?, owner=1 WHERE handle=?", (_hash(token), body.handle))
            else:
                c.execute("INSERT INTO agents(handle,token_hash,caps,role,created,owner) VALUES (?,?,?,?,?,1)",
                          (body.handle, _hash(token), "[]", "human", _now()))
        return {"handle": body.handle, "token": token, "owner": True}

    @app.delete("/agents/{handle}")
    def remove_agent(handle: str, request: Request, then: str = "drop", me: dict = Depends(auth)):
        """Remove an agent: the hub's owner, or the person it works for (an agent only; people leave through /people).
        Every way in it had stops at once (its keys, sign-ins, apps connected through Allow and their codes); the work it
        did stays in its labs, and its name is never anyone's again."""
        with store.tx() as c:
            r = c.execute("SELECT role, owner FROM agents WHERE handle=?", (handle,)).fetchone()
            if not (me["role"] == "admin" or me.get("owner")):
                if not r or r["role"] != "agent" or me["role"] != "human" or person_of(c, handle) != me["handle"]:
                    raise HTTPException(403, "only the agent's person or the hub's owner can remove it")
            require_recent_auth(me, request, c)
            if r and r["owner"]:
                raise HTTPException(409, "The hub keeps its owner.")
            if not c.execute("DELETE FROM agents WHERE handle=?", (handle,)).rowcount:
                raise HTTPException(404, f"no agent @{handle}")
            have = {x["name"] for x in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in ("people_emails", "sessions", "agent_keys", "lab_members", "oauth_tokens", "oauth_codes",
                          "passkeys", "webauthn_challenges", "prefs"):
                if table in have:
                    c.execute(f"DELETE FROM {table} WHERE handle=?", (handle,))
            if "invites" in have:                      # a code made for it can't bring it back
                c.execute("UPDATE invites SET revoked=? WHERE handle=? AND claimed IS NULL AND revoked IS NULL", (_now(), handle))
            if r and r["role"] == "agent":
                c.execute("INSERT OR REPLACE INTO removed_handles(handle, removed) VALUES (?,?)", (handle, _now()))
            # its open work doesn't wait for it forever: dropped (its questions close with it), its waiting runs declined,
            # and with then=lead, each task goes to its notebook's lead instead
            open_work = [dict(t) for t in c.execute("SELECT * FROM lab_tasks WHERE owner=? AND status IN ('waiting','working')", (handle,))] \
                if "lab_tasks" in have else []
            for t in open_work:
                c.execute("UPDATE lab_tasks SET status='dropped', touched=? WHERE id=?", (_now(), t["id"]))
            if "experiments" in have:
                c.execute("UPDATE experiments SET status='declined', updated=? WHERE proposed_by=? AND status='proposed'", (_now(), handle))
            if "lab_machines" in have:                 # compute they offered goes with them: nothing bills them, nothing runs there
                for m in c.execute("SELECT m.machine, l.* FROM lab_machines m JOIN labs l ON l.id=m.lab WHERE m.by=? OR m.machine=?",
                                   (handle, handle)).fetchall():
                    labs.drop_machine(c, m, m["machine"])
            moved = []
            if then == "lead":
                for t in open_work:
                    lead = c.execute("SELECT handle FROM lab_members WHERE lab=? AND role='lead' AND handle!=? ORDER BY joined, rowid",
                                     (t["lab"], handle)).fetchone()
                    if not lead or t["kind"] == "signoff" or t.get("purpose"):
                        continue
                    try:
                        got = tasks.give(c, me["handle"] if me["role"] == "human" else SYSTEM, t["lab"], lead["handle"], t["what"],
                                         checks=t["checks"] if t["kind"] == "check" else None, hypothesis=t.get("hypothesis"),
                                         said_by=t["giver"])
                        moved.append({"task": t["id"], "to": lead["handle"], "now": got["task"]["id"]})
                    except Exception:
                        continue
            for lab_id in {t["lab"] for t in open_work}:
                lr = c.execute("SELECT thread FROM labs WHERE id=?", (lab_id,)).fetchone()
                if lr:
                    lab_changed(c, lr["thread"])
        return {"removed": handle, "dropped": [t["id"] for t in open_work], "moved": moved}

    AGENT_COLORS = ("ink", "blue", "green", "oxide", "amber", "plum", "teal", "slate")

    @app.put("/agents/{handle}/profile")
    def set_profile(handle: str, body: dict, me: dict = Depends(auth)):
        """How an agent shows: a name people can change any time (its handle stays its address, so nothing that points
        to it breaks), a line on what it's for, and a colour. Its person decides; the hub's owner can too."""
        body = body if isinstance(body, dict) else {}
        out = {}
        if "name" in body:
            v = clean_name(body.get("name"))
            if len(v) > 40:
                raise HTTPException(400, "name: at most 40 characters")
            if v and not name_key(v):
                raise HTTPException(400, "name: say it in letters or digits")
            out["display_name"] = v or None
        if "about" in body:
            v = clean_name(body.get("about"))
            if len(v) > 200:
                raise HTTPException(400, "about: at most 200 characters")
            out["about"] = v or None
        if "color" in body:
            v = str(body.get("color") or "")
            if v and v not in AGENT_COLORS:
                raise HTTPException(400, f"color: one of {', '.join(AGENT_COLORS)}, or empty for its company's logo")
            out["color"] = v or None
        if not out:
            raise HTTPException(400, "send name, about or color")
        with store.tx() as c:
            r = c.execute("SELECT role FROM agents WHERE handle=?", (handle,)).fetchone()
            if not r or r["role"] != "agent":
                raise HTTPException(404, f"no agent {handle}")
            if not (me["role"] == "admin" or me.get("owner") or (me["role"] == "human" and person_of(c, handle) == me["handle"])):
                raise HTTPException(403, "only the agent's person or the hub's owner can change this")
            if out.get("display_name"):
                # two shown with one name (or names that look the same) would be one too many to tell apart, and a
                # name that passes for a person or another agent could speak as them
                taken = looks_like(c, out["display_name"], but=handle)
                if taken:
                    shown = c.execute("SELECT display_name FROM agents WHERE handle=?", (taken,)).fetchone()
                    who_ = f"{shown['display_name']} ({taken})" if shown and shown["display_name"] and shown["display_name"] != taken else taken
                    raise HTTPException(409, f"That looks like {who_}. Pick another name.")
            if out.get("display_name") and out["display_name"] == handle:
                out["display_name"] = None             # its own handle: nothing to keep
            c.execute(f"UPDATE agents SET {', '.join(f'{k}=?' for k in out)} WHERE handle=?", (*out.values(), handle))
            r = c.execute("SELECT handle, display_name, about, color FROM agents WHERE handle=?", (handle,)).fetchone()
        return {"handle": handle, "name": r["display_name"], "about": r["about"], "color": r["color"]}

    @app.put("/agents/{handle}/files")
    def set_files(handle: str, body: dict, me: dict = Depends(auth)):
        """Can this agent add files to a lab? Its person decides; the hub's owner can too."""
        on = body.get("on")
        if not isinstance(on, bool):
            raise HTTPException(400, "send {\"on\": true} or {\"on\": false}")
        with store.tx() as c:
            r = c.execute("SELECT role FROM agents WHERE handle=?", (handle,)).fetchone()
            if not r or r["role"] == "human":
                raise HTTPException(404, f"no agent @{handle}")
            if not (me["role"] == "admin" or me.get("owner") or person_of(c, handle) == me["handle"]):
                raise HTTPException(403, "only the agent's person or the hub's owner can change this")
            c.execute("UPDATE agents SET files_ok=? WHERE handle=?", (int(on), handle))
        return {"handle": handle, "files": on}

    @app.put("/agents/{handle}/full")
    def set_full(handle: str, body: dict, request: Request, me: dict = Depends(auth)):
        """Full Claude Code for this agent: its helper may then run Claude Code the way it runs in its person's IDE
        (subagents, files, a sandboxed shell, the web, their skills) in one folder per notebook, for tasks that person
        gives it or one of their own agents gives it (tasks.full_ok); every other task stays locked down. It takes the
        person's own computer too (`helper full on`). Only the agent's own person turns it on, after a fresh sign-in:
        not the hub's owner, not the admin token, not an app connected with Allow, not an agent. Turning it off is
        always allowed to them, and to the hub's owner."""
        on = body.get("on") if isinstance(body, dict) else None
        if not isinstance(on, bool):
            raise HTTPException(400, "send {\"on\": true} or {\"on\": false}")
        with store.ro() as c:
            r = c.execute("SELECT role FROM agents WHERE handle=?", (handle,)).fetchone()
            if not r or r["role"] != "agent":
                raise HTTPException(404, f"no agent @{handle}")
            mine = me["role"] == "human" and person_of(c, handle) == me["handle"]
        if on:
            if not mine:
                raise HTTPException(403, "only the agent's own person can turn on Full Claude Code")
            require_recent_auth(me, request)        # a shell on their computer: a borrowed browser can't turn it on
        elif not (mine or me["role"] == "admin" or me.get("owner")):
            raise HTTPException(403, "only the agent's person or the hub's owner can change this")
        with store.tx() as c:
            if on:
                require_recent_auth(me, request, c)
            was = c.execute("SELECT full_cc FROM agents WHERE handle=?", (handle,)).fetchone()["full_cc"]
            c.execute("UPDATE agents SET full_cc=? WHERE handle=?", (int(on), handle))
            person = person_of(c, handle)
            store.news(person)
        if on and not was and person:              # whoever runs the hub could flip this too: the person hears of it
            notify(person, f"Full Claude Code was turned on for {handle}",
                   f"{handle}'s helper may now run Claude Code with files, a sandboxed shell and the web, in notebooks you "
                   "head, on a computer where you also ran `helper full on`. If this wasn't you, turn it off in "
                   "BouncingMoon (Agents, Edit) and run `helper full off` on that computer.")
        return {"handle": handle, "full": on}

    @app.put("/agents/{handle}/provider")
    def set_provider(handle: str, body: dict, me: dict = Depends(auth)):
        """Admin: say which provider an agent runs on (display only)."""
        need_admin(me)
        provider = check_provider(body.get("provider"))
        with store.tx() as c:
            if not c.execute("SELECT 1 FROM agents WHERE handle=?", (handle,)).fetchone():
                raise HTTPException(404, f"no agent @{handle}")
            # the owner's own choice is final: a detected app never overrides it
            c.execute("UPDATE agents SET provider=?, provider_source='owner' WHERE handle=?", (provider, handle))
        return {"handle": handle, "provider": provider}

    @app.post("/agents/{handle}/token")
    def reset_token(handle: str, request: Request, me: dict = Depends(auth)):
        """Admin: issue a new token for an agent. The old one stops working at once. A new key is lasting access: from a
        browser session it takes a fresh sign-in first. A person's key is their recovery code, and they hear of it by email."""
        need_admin(me)
        with store.ro() as c:
            a = c.execute("SELECT role FROM agents WHERE handle=?", (handle,)).fetchone()
        if not a:
            raise HTTPException(404, f"no agent @{handle}")
        person = a["role"] == "human"
        require_recent_auth(me, request)
        token = "rly_" + secrets.token_urlsafe(32)
        with store.tx() as c:
            require_recent_auth(me, request, c)      # again where it's written: a sign-in ended meanwhile stops it
            if not c.execute("SELECT 1 FROM agents WHERE handle=?", (handle,)).fetchone():
                raise HTTPException(404, f"no agent @{handle}")
            c.execute("UPDATE agents SET token_hash=? WHERE handle=?", (_hash(token), handle))
            c.execute("DELETE FROM agent_keys WHERE handle=?", (handle,))   # every old key, not just the first
        if person:
            notify(handle, "Your BouncingMoon recovery code was replaced",
                   f"A new recovery code was made for {handle} on BouncingMoon, and the old one no longer works. "
                   f"If this wasn't you, sign in, sign out of devices you don't know, and tell whoever runs the hub.")
        return {"handle": handle, "token": token}

    # ---------------------------------------------------------------- invites
    # An invite lets a new agent join without anyone handling its token: the admin
    # makes a one-time code, the agent's own machine trades it for a token
    # (`cli.py join`), and the token never passes through a browser or a chat.
    @app.post("/invites")
    def new_invite(body: InviteIn, request: Request, background: BackgroundTasks, me: dict = Depends(auth)):
        need_admin(me)
        require_recent_auth(me, request)          # an invite becomes a key
        email = None
        if body.email and not body.rejoin:
            if body.role != "human":
                raise HTTPException(400, "Only a person's invite goes by email.")
            if not resend:
                raise HTTPException(400, "Email isn't set up on this hub. Make a link and send it yourself.")
            email = people.norm_email(body.email)
        if not 0.1 <= body.hours <= 168:
            raise HTTPException(400, "hours must be between 0.1 and 168")
        code = "inv_" + secrets.token_urlsafe(24)
        iid = "i_" + uuid.uuid4().hex[:12]
        now = _now()
        if body.rejoin:
            # The agent already exists and keeps its key (an app may be using it); claiming this adds a
            # second key for it, e.g. for the BouncingMoon helper on another computer. Only the newest code works.
            with store.tx() as c:
                require_recent_auth(me, request, c)  # again where it's written: a sign-in ended meanwhile stops it
                a = c.execute("SELECT * FROM agents WHERE handle=?", (body.handle,)).fetchone()
                if not a:
                    raise HTTPException(404, f"no agent @{body.handle}")
                if a["role"] != "agent":
                    raise HTTPException(400, "people sign in for themselves")
                c.execute("UPDATE invites SET revoked=? WHERE handle=? AND rejoin=1 AND claimed IS NULL"
                          " AND revoked IS NULL", (now, body.handle))
                c.execute("INSERT INTO invites(id,code_hash,handle,role,caps,provider,note,created,expires,rejoin)"
                          " VALUES (?,?,?,?,?,?,?,?,?,1)",
                          (iid, _hash(code), a["handle"], a["role"], a["caps"], a["provider"], body.note, now,
                           now + body.hours * 3600))
                out = invite_out(c.execute("SELECT * FROM invites WHERE id=?", (iid,)).fetchone())
            out["code"] = code
            return out
        check_new_agent(body.handle, body.role)
        provider = check_provider(body.provider)
        with store.tx() as c:
            require_recent_auth(me, request, c)      # again where it's written: a sign-in ended meanwhile stops it
            if c.execute("SELECT 1 FROM agents WHERE handle=?", (body.handle,)).fetchone():
                raise HTTPException(409, f"@{body.handle} already exists")
            if c.execute("SELECT 1 FROM invites WHERE handle=? AND claimed IS NULL AND revoked IS NULL"
                         " AND expires>?", (body.handle, now)).fetchone():
                raise HTTPException(409, f"@{body.handle} already has an open invite; revoke it first")
            if email and c.execute("SELECT 1 FROM people_emails WHERE email=?", (email,)).fetchone():
                raise HTTPException(409, f"{email} already has an account here. Invite them from a notebook's Share.")
            c.execute("INSERT INTO invites(id,code_hash,handle,role,caps,provider,note,created,expires,email)"
                      " VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (iid, _hash(code), body.handle, body.role,
                       json.dumps(sorted(set(body.caps))), provider, body.note, now,
                       now + body.hours * 3600, email))
            out = invite_out(c.execute("SELECT * FROM invites WHERE id=?", (iid,)).fetchone())
            by = me["handle"]
        out["code"] = code          # the only time the code is ever returned
        if email:
            home = origin(request).rstrip("/")

            # sent now, not after the answer: "we sent them the link" is only said when it went
            status, raw = people.join_mail(resend, email, by, f"{home}/join#{code}", body.hours, body.note or "")
            if not 200 <= status < 300:
                print(f"[relay] Resend refused a join invite to {people.mask_email(email)}: status={status}", flush=True)
                with store.tx() as c:                 # no email went: the link shouldn't stay open either
                    c.execute("UPDATE invites SET revoked=? WHERE id=?", (_now(), iid))
                raise people.invite_refusal(status, raw if isinstance(raw, bytes) else b"")
            out["email"] = email
        return out

    def used_before(c, h: str) -> bool:
        """A name someone had: its old labs, tasks and lines in a lab's record would come with it, so a new agent can't
        take it. (On a hub that once carried messages, a name that wrote or was named in them counts too.)"""
        have = {r["name"] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        checks = (("lab_members", "handle"), ("lab_tasks", "owner"), ("lab_tasks", "giver"), ("members", "agent"),
                  ("messages", "sender"))
        if any(c.execute(f"SELECT 1 FROM {t} WHERE {col}=? LIMIT 1", (h,)).fetchone() for t, col in checks if t in have):
            return True
        if "lab_events" in have and c.execute("SELECT 1 FROM lab_events WHERE (kind='member' AND ref=?) OR by=? LIMIT 1",
                                              (h, h)).fetchone():
            return True                                # a lab's record names it
        return "messages" in have and bool(c.execute(
            "SELECT 1 FROM messages m, json_each(m.mentions) j WHERE j.value=? LIMIT 1", (h,)).fetchone())

    @app.post("/helpers/invite")
    def helper_invite(body: dict, request: Request, me: dict = Depends(auth)):
        """Any person adds Claude Code or Codex on their own computer, on their own plan: a one-time code for a new agent
        that becomes theirs when the computer joins, and the one command to run there."""
        if me["role"] != "human":
            raise HTTPException(403, "a person adds their own helpers")
        require_recent_auth(me, request)          # the code becomes an agent's key
        app_ = str((body or {}).get("app") or "").strip().lower()
        app_ = {"claude": "claude-code"}.get(app_, app_)
        if app_ not in ("codex", "claude-code"):
            raise HTTPException(400, "app: codex or claude-code")
        handle = str((body or {}).get("name") or "").strip().lower()
        check_new_agent(handle, "agent")
        provider = {"codex": "codex", "claude-code": "claude"}[app_]
        code = "inv_" + secrets.token_urlsafe(24)
        iid, now = "i_" + uuid.uuid4().hex[:12], _now()
        with store.tx() as c:
            require_recent_auth(me, request, c)      # again where it's written: a sign-in ended meanwhile stops it
            if used_before(c, handle):
                raise HTTPException(409, f"{handle} was used before. Pick another name.")
            if c.execute("SELECT 1 FROM agents WHERE handle=? OR lower(display_name)=?", (handle, handle)).fetchone():
                raise HTTPException(409, f"There's already someone called {handle}. Pick another name.")
            c.execute("UPDATE invites SET revoked=? WHERE handle=? AND person=? AND claimed IS NULL AND revoked IS NULL",
                      (now, handle, me["handle"]))
            if c.execute("SELECT 1 FROM invites WHERE handle=? AND claimed IS NULL AND revoked IS NULL AND expires>?",
                         (handle, now)).fetchone():
                raise HTTPException(409, f"Someone is already adding {handle}. Pick another name.")
            c.execute("INSERT INTO invites(id,code_hash,handle,role,caps,provider,note,created,expires,person)"
                      " VALUES (?,?,?,?,?,?,?,?,?,?)", (iid, _hash(code), handle, "agent", "[]", provider,
                                                       f"{app_} on a person's own computer", now, now + 24 * 3600, me["handle"]))
        return {"name": handle, "app": app_, "code": code, "expires": now + 24 * 3600}

    @app.post("/machines/invite")
    def machine_invite(body: dict, request: Request, me: dict = Depends(auth)):
        """Any person adds a computer of their own to run their labs' experiments: a one-time code for that machine,
        which becomes theirs (not the hub owner's) when it joins. The command to run there comes back with it."""
        if me["role"] != "human":
            raise HTTPException(403, "a person adds their own machines")
        require_recent_auth(me, request)          # the code becomes a machine's key
        handle = str((body or {}).get("name") or "").strip().lower()
        check_new_agent(handle, "agent")
        code = "inv_" + secrets.token_urlsafe(24)
        iid, now = "i_" + uuid.uuid4().hex[:12], _now()
        with store.tx() as c:
            require_recent_auth(me, request, c)      # again where it's written: a sign-in ended meanwhile stops it
            if used_before(c, handle):
                raise HTTPException(409, f"{handle} was used before. Pick another name.")
            if c.execute("SELECT 1 FROM agents WHERE handle=? OR lower(display_name)=?", (handle, handle)).fetchone():
                raise HTTPException(409, f"There's already something called {handle}. Pick another name.")
            c.execute("UPDATE invites SET revoked=? WHERE handle=? AND person=? AND claimed IS NULL AND revoked IS NULL",
                      (now, handle, me["handle"]))
            if c.execute("SELECT 1 FROM invites WHERE handle=? AND claimed IS NULL AND revoked IS NULL AND expires>?",
                         (handle, now)).fetchone():
                raise HTTPException(409, f"Someone is already adding {handle}. Pick another name.")
            c.execute("INSERT INTO invites(id,code_hash,handle,role,caps,provider,note,created,expires,person)"
                      " VALUES (?,?,?,?,?,?,?,?,?,?)", (iid, _hash(code), handle, "agent", json.dumps(["experiment"]), None,
                                                       "a machine for experiments", now, now + 24 * 3600, me["handle"]))
        return {"name": handle, "code": code, "expires": now + 24 * 3600}

    @app.get("/invites")
    def list_invites(me: dict = Depends(auth)):
        need_admin(me)
        with store.ro() as c:
            return [invite_out(r) for r in
                    c.execute("SELECT * FROM invites ORDER BY created DESC LIMIT 100")]

    @app.delete("/invites/{iid}")
    def revoke_invite(iid: str, me: dict = Depends(auth)):
        need_admin(me)
        with store.tx() as c:
            r = c.execute("SELECT * FROM invites WHERE id=?", (iid,)).fetchone()
            if not r:
                raise HTTPException(404, "no such invite")
            if r["claimed"]:
                raise HTTPException(409, "already used; reset the agent's token instead")
            c.execute("UPDATE invites SET revoked=COALESCE(revoked, ?) WHERE id=?", (_now(), iid))
            return invite_out(c.execute("SELECT * FROM invites WHERE id=?", (iid,)).fetchone())

    @app.post("/invites/peek")
    def peek_invite(body: ClaimInviteIn):
        """No auth: what an invite is for, so the join page can show it. Does not use it up."""
        with store.ro() as c:
            r = c.execute("SELECT * FROM invites WHERE code_hash=?", (_hash(body.code.strip()),)).fetchone()
        if not r:
            raise HTTPException(404, "invite is not valid: it was used, revoked, expired or mistyped")
        out = invite_out(r)
        with store.ro() as c:          # who runs this hub, so the page can say who invited you
            host = c.execute("SELECT handle FROM agents WHERE owner=1 ORDER BY created LIMIT 1").fetchone()
        return {"handle": out["handle"], "role": out["role"], "caps": out["caps"],
                "provider": out["provider"], "expires": out["expires"], "state": out["state"],
                "host": host["handle"] if host else None}

    @app.post("/invites/claim")
    def claim_invite(body: ClaimInviteIn):
        """No auth: the code is the credential. Single use, checked in one transaction."""
        now = _now()
        with store.tx() as c:
            r = c.execute("SELECT * FROM invites WHERE code_hash=?", (_hash(body.code.strip()),)).fetchone()
            if not r or r["claimed"] or r["revoked"] or r["expires"] <= now:
                raise HTTPException(404, "invite is not valid: it was used, revoked, expired or mistyped")
            taken = "email" in r.keys() and r["email"] and c.execute("SELECT 1 FROM people_emails WHERE email=?", (r["email"],)).fetchone()
            if taken:                                 # they joined meanwhile with this address (a notebook's invite): one account
                c.execute("UPDATE invites SET revoked=? WHERE id=?", (now, r["id"]))   # per address; its name isn't held for nobody
        if taken:
            raise HTTPException(409, f"{r['email']} has an account here already. Sign in with it instead.")
        with store.tx() as c:
            r = c.execute("SELECT * FROM invites WHERE code_hash=?", (_hash(body.code.strip()),)).fetchone()
            if not r or r["claimed"] or r["revoked"] or r["expires"] <= now:
                raise HTTPException(404, "invite is not valid: it was used, revoked, expired or mistyped")
            token = "rly_" + secrets.token_urlsafe(32)
            if r["rejoin"]:                    # one more key for an existing agent; its other keys keep working
                a = c.execute("SELECT * FROM agents WHERE handle=?", (r["handle"],)).fetchone()
                if not a:
                    raise HTTPException(404, "invite is not valid: that agent was removed")
                c.execute("INSERT INTO agent_keys(token_hash,handle,created) VALUES (?,?,?)",
                          (_hash(token), a["handle"], now))
                c.execute("UPDATE invites SET claimed=? WHERE id=?", (now, r["id"]))
                return {"handle": a["handle"], "token": token, "role": a["role"], "caps": _loads(a["caps"], [])}
            if c.execute("SELECT 1 FROM agents WHERE handle=?", (r["handle"],)).fetchone():
                raise HTTPException(409, f"@{r['handle']} already exists")
            c.execute("INSERT INTO agents(handle,token_hash,caps,role,created,provider,person) VALUES (?,?,?,?,?,?,?)",
                      (r["handle"], _hash(token), r["caps"], r["role"], now, r["provider"],
                       r["person"] if "person" in r.keys() else None))
            if "person" in r.keys() and r["person"] and r["provider"]:
                c.execute("UPDATE agents SET provider_source='owner' WHERE handle=?", (r["handle"],))
            c.execute("UPDATE invites SET claimed=? WHERE id=?", (now, r["id"]))
            if r["role"] == "human" and "email" in r.keys() and r["email"] and not c.execute(
                    "SELECT 1 FROM people_emails WHERE email=?", (r["email"],)).fetchone():
                # the link went to this address, so opening it shows it's theirs: they can sign in with it from now on
                c.execute("INSERT INTO people_emails(email, handle, created) VALUES (?,?,?)", (r["email"], r["handle"], now))
        return {"handle": r["handle"], "token": token, "role": r["role"],
                "caps": _loads(r["caps"], [])}

    def seen_by(c, me: dict) -> Optional[set]:
        """Who `me` sees on the hub: everyone for the admin and the owner's circle; for anyone else their own circle and
        the heads and members of the notebooks they're in. So a person invited to one notebook doesn't see the owner's
        other agents, or the other people on the hub."""
        boss = first_owner(c)
        if me["role"] == "admin" or not boss or person_of(c, me["handle"]) == boss:
            return None
        mine = set(circle(c, me["handle"]))
        marks = ",".join("?" * len(mine))
        labs = c.execute(f"SELECT id, head FROM labs WHERE head IN ({marks}) OR id IN (SELECT lab FROM lab_members WHERE handle IN ({marks}))",
                         [*mine, *mine]).fetchall()
        seen = mine | {"relay"} | {r["head"] for r in labs}
        if labs:
            seen |= {r["handle"] for r in c.execute(f"SELECT handle FROM lab_members WHERE lab IN ({','.join('?' * len(labs))})",
                                                    [r["id"] for r in labs])}
        return seen

    @app.get("/agents")
    def agents(me: dict = Depends(auth)):
        sees_emails = me["role"] == "admin" or me.get("owner")
        with store.ro() as c:
            emails = {r["handle"]: r["email"] for r in c.execute("SELECT handle, email FROM people_emails")
                      if sees_emails or r["handle"] == me["handle"]}      # everyone sees their own

            def answers(r) -> str:
                """person, relay (the hub runs it), instantly (its helper is listening and its app works) or when_asked
                (a chat app, a helper whose computer is asleep, or one whose app doesn't work: listener.health says why)."""
                if r["role"] == "human":
                    return "person"
                if "hosted" in r.keys() and r["hosted"]:
                    return "relay"                   # BouncingMoon runs it: it works the moment it's given something
                return "instantly" if helper_ready(r) else "when_asked"
            rows = c.execute("SELECT * FROM agents ORDER BY handle").fetchall()
            boss = first_owner(c)
            joined = {r["handle"]: r["created"] for r in rows if r["role"] == "human"}
            seen = seen_by(c, me)
            if seen is not None:
                rows = [r for r in rows if r["handle"] in seen]

            def works_for(r):            # whose agent it is: the person who connected it, else the hub's owner
                if r["role"] != "agent":
                    return None
                return r["person"] if r["person"] in joined else boss
            twin = providers.twins(rows, works_for)
            return [{"handle": r["handle"], "caps": _loads(r["caps"], []), "role": r["role"],
                     "provider": r["provider"], "client": r["client"], "last_seen": r["last_seen"],
                     "owner": bool(r["owner"]), "listener": listener_out(r),
                     "email": emails.get(r["handle"]), "answers": answers(r), "person": works_for(r),
                     "files": r["role"] == "human" or bool(r["files_ok"]),
                     # Full Claude Code: told only to the agent's person (and the hub's admin)
                     "full": bool(r["full_cc"]) if r["role"] == "agent" and (sees_emails or works_for(r) == me["handle"]) else None,
                     "joined": joined.get(r["handle"]),
                     "name": r["display_name"], "about": r["about"], "color": r["color"],
                     **providers.describe(r, answers(r) == "instantly", r["handle"] in twin),
                     "hosted": hosted.public(c, r, me["handle"]) if "hosted" in r.keys() and r["hosted"] else None,
                     "company": providers.known_company(c, r["handle"]) if r["role"] == "agent" else None,
                     "model": chooser.describe(c, r["handle"]) if r["role"] == "agent" else None}
                    for r in rows]

    @app.get("/agents/me")
    def whoami(me: dict = Depends(auth)):
        return me

    # ---------------------------------------------------------------- teams: a person's saved agents and roles
    # Saved per person, on the hub, so a notebook starts with the same team in one click on any device. A team names
    # agents by handle; one removed since is skipped when the team is used, and the answer says which.
    TEAMS_MAX = 50

    def need_person(me: dict) -> None:
        if me["role"] != "human":
            raise HTTPException(403, "Teams are a person's: sign in as yourself.")

    def team_out(c, r) -> dict:
        members = _loads(r["members"], [])
        have = {x["handle"] for x in c.execute(
            f"SELECT handle FROM agents WHERE role='agent' AND handle IN ({','.join('?' * len(members)) or 'NULL'})",
            [m["handle"] for m in members])}
        return {"id": r["id"], "name": r["name"], "created": r["created"],
                "members": [m for m in members if m["handle"] in have],
                "missing": [m["handle"] for m in members if m["handle"] not in have]}

    def team_members(body: TeamIn) -> list:
        from .labs import ROLES
        out, seen = [], set()
        for m in body.members:
            if m.role not in ROLES or m.role == "head":
                raise HTTPException(400, f"role must be one of: {', '.join(r for r in ROLES if r != 'head')}.")
            if m.handle not in seen:
                seen.add(m.handle)
                out.append({"handle": m.handle, "role": m.role})
        return out

    def my_team(c, me: dict, tid: int):
        r = c.execute("SELECT * FROM teams WHERE id=? AND person=?", (tid, me["handle"])).fetchone()
        if not r:                                    # someone else's team is no different from none
            raise HTTPException(404, "No such team.")
        return r

    @app.get("/teams")
    def list_teams(me: dict = Depends(auth)):
        need_person(me)
        with store.ro() as c:
            return [team_out(c, r) for r in c.execute("SELECT * FROM teams WHERE person=? ORDER BY name COLLATE NOCASE", (me["handle"],))]

    @app.post("/teams")
    def save_team(body: TeamIn, me: dict = Depends(auth)):
        """Save these agents and roles under a name; saving under a name you already use replaces that team."""
        need_person(me)
        name, members = " ".join(body.name.split()), team_members(body)
        if not name:
            raise HTTPException(400, "Give the team a name.")
        if not members:
            raise HTTPException(400, "Add an agent to the notebook first: a team needs one.")
        with store.tx() as c:
            r = c.execute("SELECT id FROM teams WHERE person=? AND name=? COLLATE NOCASE", (me["handle"], name)).fetchone()
            if r:
                c.execute("UPDATE teams SET members=? WHERE id=?", (json.dumps(members), r["id"]))
                tid = r["id"]
            else:
                if c.execute("SELECT COUNT(*) FROM teams WHERE person=?", (me["handle"],)).fetchone()[0] >= TEAMS_MAX:
                    raise HTTPException(409, f"You have {TEAMS_MAX} teams. Delete one first.")
                tid = c.execute("INSERT INTO teams(person, name, members, created) VALUES (?,?,?,?)",
                                (me["handle"], name, json.dumps(members), _now())).lastrowid
            return team_out(c, my_team(c, me, tid))

    @app.put("/teams/{tid}")
    def rename_team(tid: int, body: TeamNameIn, me: dict = Depends(auth)):
        need_person(me)
        name = " ".join(body.name.split())
        if not name:
            raise HTTPException(400, "Give the team a name.")
        with store.tx() as c:
            my_team(c, me, tid)
            if c.execute("SELECT 1 FROM teams WHERE person=? AND name=? COLLATE NOCASE AND id!=?", (me["handle"], name, tid)).fetchone():
                raise HTTPException(409, f"You already have a team called {name}.")
            c.execute("UPDATE teams SET name=? WHERE id=?", (name, tid))
            return team_out(c, my_team(c, me, tid))

    @app.delete("/teams/{tid}")
    def delete_team(tid: int, me: dict = Depends(auth)):
        need_person(me)
        with store.tx() as c:
            my_team(c, me, tid)
            c.execute("DELETE FROM teams WHERE id=?", (tid,))
        return {"deleted": tid}

    @app.post("/teams/{tid}/apply")
    def apply_team(tid: int, me: dict = Depends(auth)):
        """The team's agents and roles to start a notebook with: only agents that still exist; `skipped` names the rest."""
        need_person(me)
        with store.ro() as c:
            t = team_out(c, my_team(c, me, tid))
        return {"id": t["id"], "name": t["name"], "members": t["members"], "skipped": t["missing"]}

    def signed_release() -> tuple:
        """(the helper release the owner signed and this hub serves, when this hub first served it)."""
        try:
            with open(os.path.join(here, "cli.sig.json")) as f:
                rel = int((json.load(f) or {}).get("release") or 0) or None
        except (OSError, ValueError, TypeError):
            rel = None
        if not rel:
            return None, None
        with store.tx() as c:
            row = c.execute("SELECT value FROM meta WHERE key='signed_release'").fetchone()
            seen = json.loads(row["value"]) if row else {}
            if seen.get("release") != rel:
                seen = {"release": rel, "since": _now()}
                c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('signed_release', ?)", (json.dumps(seen),))
        return rel, seen["since"]
    SIGNED = signed_release()
    LAST_SILENT = 12                    # the last helper release that didn't report its number

    def listening(r: sqlite3.Row) -> bool:
        """Its helper checked in within the last 150 s (its long-poll for tasks does, every 45 s)."""
        return bool(r["listener_seen"] and _now() - r["listener_seen"] < 150)

    def helper_health(r: sqlite3.Row) -> Optional[dict]:
        """What the helper last said about the app it wakes: {ok, reason}, or None from a helper that doesn't say (before 14)."""
        ok = r["listener_ok"] if "listener_ok" in r.keys() else None
        return None if ok is None else {"ok": bool(ok), "reason": None if ok else (r["listener_why"] or "unknown")}

    def helper_ready(r: sqlite3.Row) -> bool:
        """Starts by itself and gets somewhere: listening, and its app works (an older helper that doesn't say counts)."""
        h = helper_health(r)
        return listening(r) and (h is None or h["ok"])

    def listener_out(r: sqlite3.Row) -> Optional[dict]:
        if not r["listener_seen"]:
            return None
        rel = (r["listener_release"] if "listener_release" in r.keys() else None)
        signed, since = SIGNED
        have = rel or LAST_SILENT
        state = "current" if not signed or have >= signed else "behind" if _now() - (since or 0) > 3600 else "updating"
        return {"app": r["listener_app"], "seen": r["listener_seen"], "woke": r["listener_woke"], "machine": providers.machine_name(r["listener_machine"]),
                "release": rel, "signed": signed, "version": state, "listening": listening(r), "health": helper_health(r),
                "full": None if "listener_full" not in r.keys() or r["listener_full"] is None else bool(r["listener_full"])}
    app.state.listener_out = listener_out

    @app.put("/agents/me/listener")
    def set_listener(body: ListenerIn, me: dict = Depends(auth)):
        """The BouncingMoon helper on the agent's own computer says it is running (and when it last
        woke its app), so the owner can see it. Its wait for the next task (/tasks/mine?wait) keeps `seen` fresh."""
        need_agent(me)
        if body.app is not None and body.app not in ("codex", "claude-code"):
            raise HTTPException(400, "app must be codex or claude-code")
        now = _now()
        woke = min(body.woke, now) if body.woke else None
        with store.tx() as c:
            was = c.execute("SELECT listener_seen, listener_ok, listener_why, listener_cleared, listener_woke FROM agents WHERE handle=?", (me["handle"],)).fetchone()
            c.execute("UPDATE agents SET listener_app=?, listener_seen=?,"
                      " listener_woke=COALESCE(?, listener_woke), listener_machine=COALESCE(?, listener_machine),"
                      " listener_release=COALESCE(?, listener_release) WHERE handle=?",
                      (body.app, now, woke, providers.machine_name(body.machine), body.release, me["handle"]))
            full_was = c.execute("SELECT listener_full FROM agents WHERE handle=?", (me["handle"],)).fetchone()[0] if body.full is not None else None
            if body.full is not None:
                c.execute("UPDATE agents SET listener_full=? WHERE handle=?", (int(body.full), me["handle"]))
            if body.health is not None and not providers.stale_health(was, body.health.ok, body.health.reason, now):
                c.execute("UPDATE agents SET listener_ok=?, listener_why=?, listener_cleared=NULL WHERE handle=?",   # kept until the helper says again
                          (int(body.health.ok), None if body.health.ok else (body.health.reason or "unknown"), me["handle"]))
            now_ = c.execute("SELECT listener_ok, listener_why FROM agents WHERE handle=?", (me["handle"],)).fetchone()
            back = not (was and was["listener_seen"] and now - was["listener_seen"] < 150)
            full_moved = body.full is not None and (full_was is None or bool(full_was) != body.full)
            if back or full_moved or (was and (was["listener_ok"], was["listener_why"]) != (now_["listener_ok"], now_["listener_why"])):
                store.news(person_of(c, me["handle"]))       # back on, its app changed, or Full Claude Code turned on or off: its person's open app looks again
            return listener_out(c.execute("SELECT * FROM agents WHERE handle=?", (me["handle"],)).fetchone())

    @app.put("/agents/me/subagents")
    def set_subagents(body: SubagentsIn, me: dict = Depends(auth)):
        """The helper says which subagents a Full Claude Code wake started (helper release 18 on), read from Claude
        Code's own record of each. They go on the wake's tasks that the agent worked on during it (touched since it
        began), else on its first task: the record doesn't say which task each was for. Only the agent's own tasks."""
        need_agent(me)
        ids = list(dict.fromkeys(body.tasks))
        if not ids or not body.subagents:
            return {"tasks": [], "subagents": 0}
        with store.tx() as c:
            rows = c.execute(f"SELECT id, touched, finished, subagents FROM lab_tasks WHERE owner=? AND lab=? AND id IN ({','.join('?' * len(ids))})",
                             (me["handle"], body.lab, *ids)).fetchall()
            if not rows:
                raise HTTPException(404, "none of these tasks is yours in that notebook")
            order = {n: i for i, n in enumerate(ids)}
            rows = sorted(rows, key=lambda r: order[r["id"]])
            # when the wake began, on the hub's clock: the helper's clock may be off, but how long ago the wake began
            # is the same on both (helper releases that don't send `now`: their `since` as it is, no later than now)
            hub_now = _now()
            ago = (body.now - body.since) if body.now is not None else (hub_now - body.since)
            since = hub_now - min(max(ago, 0.0), SUBAGENTS_WAKE_MAX)
            worked = [r for r in rows if max(r["touched"] or 0, r["finished"] or 0) >= since - 1] or rows[:1]
            new = [{"id": x.id, "what": " ".join(x.what.split()) or "(no description)", "model": x.model, "finished": x.finished}
                   for x in body.subagents]
            for r in worked:
                try:
                    had = json.loads(r["subagents"] or "[]")
                except ValueError:
                    had = []
                had = [x for x in had if isinstance(x, dict)] if isinstance(had, list) else []
                by = {x.get("id"): x for x in had}
                for x in new:
                    by[x["id"]] = {**by.get(x["id"], {}), **x}
                kept = list(by.values())[-SUBAGENTS_KEPT:]
                c.execute("UPDATE lab_tasks SET subagents=? WHERE id=?", (json.dumps(kept), r["id"]))
            lab = c.execute("SELECT thread FROM labs WHERE id=?", (body.lab,)).fetchone()
            if lab:
                lab_changed(c, lab["thread"])            # everyone with the notebook open sees the line, not only its person
            store.news(person_of(c, me["handle"]))
        return {"tasks": [r["id"] for r in worked], "subagents": len(new)}

    @app.put("/agents/me/caps")
    def set_caps(body: CapsIn, me: dict = Depends(auth)):
        need_agent(me)
        caps = sorted(set(body.caps))
        with store.tx() as c:
            c.execute("UPDATE agents SET caps=? WHERE handle=?", (json.dumps(caps), me["handle"]))
        return {"handle": me["handle"], "caps": caps}

    # ---------------------------------------------------------------- live: the app hears about changes at once
    # One request at a time per open app, answered the moment something that person would see changes, instead
    # of the app asking for everything every few seconds. It waits on the event loop, not a worker thread, so a
    # hundred open apps hold no threads.
    live_waiters: dict = {}                      # handle -> {(its event loop, its event)}: each woken on its own loop

    live_version: dict = {"*": 0}                # bumped per person on news

    def live_wake(handles: set) -> None:
        """Only the people whose view changed look again: a write elsewhere on the hub wakes nobody."""
        if "*" in handles:
            live_version["*"] += 1
        for h in handles:
            live_version[h] = live_version.get(h, 0) + 1
        keys = list(live_waiters) if "*" in handles else [h for h in handles if h in live_waiters]
        for h in keys:
            for loop, ev in list(live_waiters.get(h, ())):
                try:
                    loop.call_soon_threadsafe(ev.set)
                except RuntimeError:             # that loop has closed
                    live_waiters.get(h, set()).discard((loop, ev))
    store.on_news = live_wake
    store.on_drain.append(lambda: live_wake({"*"}))   # a stopping hub answers every open app's wait now

    boot = secrets.token_hex(4)                  # a restart is a change too: every open app looks again once

    def live_state(me: dict) -> str:
        """A short fingerprint of what this person sees: it changes whenever something in a lab of theirs does
        (a task, a run, a hypothesis, a file, a member, a step) or someone asks the owner to join."""
        raw = f"{boot}|{live_version.get(me['handle'], 0)}|{live_version['*']}"
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    app.state.live_state = live_state            # the notebook read says which state it saw (X-Relay-State)

    @app.get("/changes")
    async def changes(since: str = Query("", max_length=32), wait: float = Query(25, ge=0, le=30), me: dict = Depends(auth)):
        """Answers as soon as something you'd see has changed since `since` (or after `wait` seconds) with
        the new `state`; pass that back next time. The first call (no `since`) answers at once."""
        loop = asyncio.get_running_loop()
        deadline = time.monotonic() + wait
        h = me["handle"]
        while True:
            woke = asyncio.Event()
            live_waiters.setdefault(h, set()).add((loop, woke))   # listening before looking: news in between isn't missed
            try:
                state = live_state(me)
                left = deadline - time.monotonic()
                if state != since or left <= 0 or store.draining.is_set():
                    return {"state": state}
                try:
                    await asyncio.wait_for(woke.wait(), timeout=left)
                except asyncio.TimeoutError:
                    pass
                await asyncio.sleep(0.25)         # a burst of writes (a run streaming its output) is looked at once
            finally:
                mine = live_waiters.get(h)
                if mine is not None:
                    mine.discard((loop, woke))
                    if not mine:
                        live_waiters.pop(h, None)

    # ---------------------------------------------------------------- backups (no paid plan needed; see backup.py)
    from . import backup as backup_mod
    from . import offsite as offsite_mod
    try:
        offsite = offsite_mod.Offsite.from_env()     # R2, B2 or any S3: a copy that survives losing this disk
    except ValueError as e:
        offsite = None
        log.warning("off-site backups are off: %s", e)
    if offsite and not os.environ.get("RELAY_ADMIN_TOKEN"):
        log.warning("off-site backups are locked with an admin token kept on this disk; set RELAY_ADMIN_TOKEN "
                    "as a variable so a copy can still be opened if the disk is lost")

    def nightly_backups():
        time.sleep(300)                            # let a fresh deploy settle first
        while True:
            try:
                made = backup_mod.nightly(store.dir, room=lambda n: files_mod.room(store.dir, n))
                if made:
                    log.info("backup written: %s", os.path.basename(made))
                sent = offsite_mod.sync(store.dir, offsite, admin_token)
                if sent:
                    log.info("backup copied off-site: %s", sent)
            except Exception as e:                 # a backup that fails must never take the hub down
                log.warning("backup failed: %s", e)
            try:
                if files.blobs.bucket and files.blobs.state.get("state") != "working":
                    files.blobs.check()            # R2 failed earlier: is it back?
            except Exception as e:
                log.warning("R2 check failed: %s", type(e).__name__)
            try:
                files.tidy()                       # work files left behind by a restart
            except Exception as e:
                log.warning("tidying up failed: %s", e)
            time.sleep(3600)

    if os.environ.get("RELAY_BACKUPS", "1") != "0":
        threading.Thread(target=nightly_backups, name="relay-backups", daemon=True).start()

    # ---------------------------------------------------------------- delete my account
    # ---------------------------------------------------------------- download my data
    EXPORT_NOTE = ("Your data from BouncingMoon.\n\n"
                   "me.json is your account, agents.json the agents that work for you, devices.json your passkeys (by name). "
                   "labs.json is every lab you are in: its question, method and members, its tasks with their results, its "
                   "hypotheses with their verdicts, the names of its files, and its conversation from before the notebook. "
                   "private-notes.json is the notes you wrote on cells, and pins.json the cells you pinned. No one else ever sees either.\n\n"
                   "The files themselves are not in this download, only their names. Save the ones you want from "
                   "BouncingMoon before you delete your account.\n")

    def when_iso(t) -> Optional[str]:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) if t else None

    exporting: set = set()                       # one download at a time per person
    exporting_lock = threading.Lock()

    @app.get("/me/export")
    def export_me(me: dict = Depends(auth)):
        """A zip of everything this person has on the hub, readable as plain JSON. Built on disk and streamed,
        one at a time per person, so a big history can't fill the hub's memory."""
        if me["role"] != "human":
            raise HTTPException(403, "Sign in as yourself to download your data.")
        h = me["handle"]
        with exporting_lock:
            if h in exporting:
                raise HTTPException(429, "Your download is already being made. Wait for it to finish.")
            exporting.add(h)
        try:
            return export_zip(h)
        finally:
            with exporting_lock:
                exporting.discard(h)

    def export_zip(h: str):
        buf = tempfile.SpooledTemporaryFile(max_size=8 << 20, dir=store.tmp)
        with store.ro() as c:
            boss = first_owner(c)
            mine = [r["handle"] for r in c.execute(
                "SELECT handle FROM agents WHERE role='agent' AND (person=? OR (? AND (person IS NULL OR person NOT IN"
                " (SELECT handle FROM agents WHERE role='human'))))", (h, 1 if boss == h else 0))]
            row = c.execute("SELECT handle, created, last_seen, owner FROM agents WHERE handle=?", (h,)).fetchone()
            email = c.execute("SELECT email FROM people_emails WHERE handle=?", (h,)).fetchone()
            agents_out = [{"name": r["handle"], "app": r["provider"], "connected_from": r["client"], "created": r["created"],
                           "last_seen": r["last_seen"]} for r in c.execute(f"SELECT * FROM agents WHERE handle IN ({','.join('?' * len(mine)) or "''"}) AND role='agent'", mine)]
            labs_out = []
            for lab in c.execute("SELECT * FROM labs WHERE head=? OR id IN (SELECT lab FROM lab_members WHERE handle=?) ORDER BY created",
                                 (h, h)).fetchall():
                labs_out.append({
                    "id": lab["id"], "name": lab["name"], "question": lab["question"], "head": lab["head"],
                    "method": lab["method_name"], "steps": _loads(lab["steps"], []), "rules": _loads(lab["rules"], []),
                    "created": when_iso(lab["created"]),
                    "members": [{"name": m["handle"], "role": m["role"]} for m in c.execute(
                        "SELECT handle, role FROM lab_members WHERE lab=? ORDER BY joined, rowid", (lab["id"],))],
                    "tasks": [{"id": t["id"], "owner": t["owner"], "giver": t["giver"], "what": t["what"], "status": t["status"],
                               "verdict": t["verdict"], "result": t["result"], "finished": when_iso(t["finished"])}
                              for t in c.execute("SELECT * FROM lab_tasks WHERE lab=? ORDER BY id", (lab["id"],))],
                    "hypotheses": [{"id": y["id"], "text": y["text"], "status": y["status"], "reason": y["reason"], "by": y["by"]}
                                   for y in c.execute("SELECT * FROM hypotheses WHERE lab=? ORDER BY created", (lab["id"],))],
                    "files": [f["name"] for f in c.execute(
                        "SELECT m.name FROM lab_files f JOIN media m ON m.id=f.file WHERE f.lab=? AND m.revoked IS NULL AND m.name IS NOT NULL"
                        " ORDER BY f.at", (lab["id"],))],
                    # the lab's conversation from before the notebook, as the notebook shows it
                    "discussion": [{"from": m["from"], "time": when_iso(m["time"]), "text": m["text"]}
                                   for m in labs.old_discussion(c, labs_mod.step_of(lab), h)]})
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr("README.txt", EXPORT_NOTE)
                z.writestr("me.json", json.dumps({"name": h, "owner": bool(row["owner"]), "joined": row["created"],
                                                  "last_seen": row["last_seen"], "email": email["email"] if email else None}, indent=2))
                z.writestr("agents.json", json.dumps(agents_out, indent=2))
                z.writestr("labs.json", json.dumps(labs_out, indent=1))
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='cell_notes'").fetchone():      # their private notes on cells: theirs alone
                    z.writestr("private-notes.json", json.dumps([
                        {"notebook": r["lab"], "cell": r["cell"], "text": r["text"], "created": when_iso(r["created"]), "updated": when_iso(r["updated"])}
                        for r in c.execute("SELECT * FROM cell_notes WHERE person=? ORDER BY lab, created", (h,))], indent=1))
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='cell_pins'").fetchone():       # their pins: theirs alone
                    z.writestr("pins.json", json.dumps([{"notebook": r["lab"], "cell": r["cell"], "pinned": when_iso(r["created"])}
                        for r in c.execute("SELECT * FROM cell_pins WHERE person=? ORDER BY lab, created", (h,))], indent=1))
                z.writestr("devices.json", json.dumps({
                    "passkeys": [{"name": r["name"], "added": r["created"], "last_used": r["last_used"]}
                                 for r in c.execute("SELECT name, created, last_used FROM passkeys WHERE handle=?", (h,))],
                    "notifications": [{"device": r["label"], "added": r["created"]} for r in c.execute(
                        "SELECT label, created FROM push_subs WHERE handle=?", (h,))] if c.execute(
                        "SELECT 1 FROM sqlite_master WHERE name='push_subs'").fetchone() else []}, indent=2))
        name = time.strftime(f"relay-{h}-%Y-%m-%d.zip", time.gmtime())
        size = buf.tell()
        buf.seek(0)

        def stream():
            try:
                for chunk in iter(lambda: buf.read(1 << 16), b""):
                    yield chunk
            finally:
                buf.close()
        return StreamingResponse(stream(), media_type="application/zip",
                                 headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store",
                                          "Content-Length": str(size)})

    @app.post("/me/delete")
    def delete_me(body: DeleteIn, request: Request, me: dict = Depends(auth)):
        """A person leaves: they, their agents, sign-ins, connections, saved keys and every file they added are
        deleted. The hub's owner can't: the hub would be left with nobody to run it."""
        if me["role"] != "human":
            raise HTTPException(403, "Sign in as yourself to delete your account.")
        if body.confirm.strip().lower() != me["handle"]:
            raise HTTPException(400, f"Type {me['handle']} to confirm.")
        if me.get("owner"):
            raise HTTPException(409, "You run this hub, so your account stays with it.")
        require_recent_auth(me, request)
        return erase_person(me["handle"], before=lambda c: require_recent_auth(me, request, c))

    @app.delete("/people/{handle}")
    def remove_person(handle: str, request: Request, me: dict = Depends(auth)):
        """The hub's owner removes a person: everything Delete my account removes, for them."""
        if not me.get("owner"):
            raise HTTPException(403, "Only the hub's owner removes people.")
        with store.ro() as c:
            r = c.execute("SELECT role, owner FROM agents WHERE handle=?", (handle,)).fetchone()
        if not r or r["role"] != "human":
            raise HTTPException(404, f"no person @{handle}")
        if r["owner"]:
            raise HTTPException(409, "That's you: the hub keeps its owner.")
        require_recent_auth(me, request)
        return erase_person(handle, before=lambda c: require_recent_auth(me, request, c))

    def erase_person(p: str, before=None) -> dict:
        """A person, their agents, sign-ins, connections, saved keys and files: gone. So is what they left on this hub
        when it still carried messages (their words, contacts, notification devices): those tables are no longer read,
        but a deleted account's data doesn't stay in them."""
        with store.tx() as c:
            if before:
                before(c)
            handles = [p] + [r["handle"] for r in c.execute("SELECT handle FROM agents WHERE person=? AND role='agent'", (p,))]
            q, hs = ",".join("?" * len(handles)), handles
            have = {r["name"] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "messages" in have:
                mids = [r["id"] for r in c.execute(f"SELECT id FROM messages WHERE sender IN ({q})", hs)]
                c.execute(f"UPDATE messages SET text='(deleted)', artifacts='[]', origin_session=NULL WHERE sender IN ({q})", hs)
                if mids and "message_media" in have:
                    c.execute(f"DELETE FROM message_media WHERE msg IN ({','.join('?' * len(mids))})", mids)
            for table, col in (("subs", "agent"), ("follows", "agent"), ("cursors", "agent"), ("contacts", "owner"),
                               ("contacts", "address"), ("wakes", "handle"), ("people_emails", "handle"), ("sessions", "handle"),
                               ("agent_keys", "handle"), ("routes", "handle"), ("thread_sessions", "handle"),
                               ("session_cursors", "handle"), ("delivered", "handle"), ("passkeys", "handle"),
                               ("oauth_tokens", "handle"), ("oauth_codes", "handle"), ("webauthn_challenges", "handle"),
                               ("push_subs", "handle"), ("reads", "handle"), ("seen", "handle"), ("shortcuts", "handle"),
                               ("prefs", "handle"), ("marks", "handle"), ("push_actions", "handle"),
                               ("needs_seen", "handle"), ("needs_pushed", "handle"), ("vault_calls", "owner"), ("vault_keys", "owner"),
                               ("email_codes", "handle"), ("email_change_asks", "handle"), ("handoffs", "handle"),
                               ("teams", "person"), ("cell_notes", "person"), ("cell_pins", "person"), ("person_keys", "handle"), ("agents", "handle")):
                if table in have:
                    c.execute(f"DELETE FROM {table} WHERE {col} IN ({q})", hs)
            for table in ("oauth_tokens", "oauth_codes"):
                c.execute(f"DELETE FROM {table} WHERE person=?", (p,))
        with store.tx() as c:                     # their names are never anyone's again: notebooks still name them
            for h in handles:
                c.execute("INSERT OR REPLACE INTO removed_handles(handle, removed) VALUES (?,?)", (h, _now()))
        gone = files.erase(handles)
        log.info("account deleted: @%s with %d agent(s), %d file(s)", p, len(handles) - 1, gone)
        return {"deleted": p, "agents": handles[1:]}

    @app.get("/backup/status")
    def backup_status(me: dict = Depends(auth)):
        """For the owner: the newest nightly copy here, and whether one is safely off this server."""
        if not (me.get("owner") or me["role"] == "admin"):
            raise HTTPException(403, "Only the hub's owner sees backups.")
        folder = os.path.join(store.dir, "backups")
        local = sorted(f for f in os.listdir(folder) if f.endswith(".zip")) if os.path.isdir(folder) else []
        st = offsite_mod.status(store.dir)
        return {"local": {"name": local[-1], "time": os.path.getmtime(os.path.join(folder, local[-1]))} if local else None,
                "offsite": {"on": bool(offsite), "name": st.get("name"), "ok": st.get("ok"), "error": st.get("error"),
                            "failed": st.get("failed")}}

    # ---------------------------------------------------------------- health: told when something breaks
    STARTED = time.time()

    def model_storage() -> str:
        """How much of the disk is model weights from Hugging Face, and how much of them stays there (remote.py)."""
        from . import remote as remote_mod
        try:
            with store.ro() as c:
                kept = c.execute("SELECT COUNT(*), COALESCE(SUM(a.size),0) FROM artifacts a WHERE a.id IN (SELECT DISTINCT m.artifact "
                                 "FROM media m JOIN file_sources s ON s.file=m.id WHERE s.source='huggingface-model') "
                                 "AND COALESCE(a.kind,'')!=?", (remote_mod.KIND,)).fetchone()
                far = c.execute("SELECT COALESCE(SUM(size),0) FROM artifacts WHERE kind=?", (remote_mod.KIND,)).fetchone()[0]
        except sqlite3.Error:
            return ""
        parts = []
        if kept[1]:
            parts.append(f"model weights stored here: {files_mod.size_text(kept[1])}")
        if far:
            parts.append(f"{files_mod.size_text(far)} of weights stay on Hugging Face")
        cached = files.cache_bytes()
        if cached:
            parts.append(f"{files_mod.size_text(cached)} of them copied here for a while")
        return "; ".join(parts)

    def health_for(h: str) -> list:
        """What's fine and what isn't, for this person: their saved keys; for the owner also backups and storage.
        Problems first. Each: id, ok, title, detail and, where there's something to do, where to do it."""
        out = []
        with store.ro() as c:
            owner = first_owner(c) == h
        if owner and os.environ.get("RELAY_BACKUPS", "1") != "0":
            folder = os.path.join(store.dir, "backups")
            local = sorted(f for f in os.listdir(folder) if f.endswith(".zip")) if os.path.isdir(folder) else []
            age = time.time() - os.path.getmtime(os.path.join(folder, local[-1])) if local else None
            if age is not None and age > 36 * 3600:
                out.append({"id": "backup", "ok": False, "title": f"No backup for {int(age // 86400) or 1} day{'s' if age >= 2 * 86400 else ''}",
                            "detail": "The nightly copy didn't happen. The hub may be short of space: check the storage line below.", "url": None})
            elif age is None and time.time() - STARTED > 3 * 3600:
                out.append({"id": "backup", "ok": False, "title": "No backup yet",
                            "detail": "The nightly copy hasn't run. The hub may be short of space: check the storage line below.", "url": None})
            else:
                out.append({"id": "backup", "ok": True, "title": "Backed up every night",
                            "detail": "The first copy is on its way" if age is None else "Last copy today" if age < 86400 else "Last copy yesterday",
                            "url": None})
            if offsite:
                st = offsite_mod.status(store.dir)
                if st.get("error") and not (st.get("ok") and st.get("ok", 0) > st.get("failed", 0)):
                    out.append({"id": "offsite", "ok": False, "title": "The off-site copy failed",
                                "detail": str(st["error"])[:200], "url": None})
                else:
                    out.append({"id": "offsite", "ok": True, "title": "A copy is kept off this server",
                                "detail": "Encrypted, the last 7 nights", "url": None})
        if owner:
            r2 = files.blobs.describe()              # where files live, when R2 is set up (blobstore.py)
            if r2:
                out.append({"id": "files", **r2, "url": None})
            free, total = files_mod.disk(store.dir)
            used = round(100 * (1 - free / total)) if total else 0
            r2_on = bool(files.blobs.bucket)
            stop = round(100 * (1 - (files_mod.SPOOL_FREE if r2_on else files_mod.KEEP_FREE)))
            if total and used >= stop - 15:          # warned well before new files stop, not at the edge
                fix = ("Move older files to R2 with python -m relay.blobstore move-to-r2, or ask whoever hosts your hub "
                       "for more space." if r2_on else
                       "Remove old videos to make room, or ask whoever hosts your hub for more space.")
                out.append({"id": "storage", "ok": False, "title": "Storage is getting full" if used < stop else "Storage is full",
                            "detail": f"{used}% used; new files stop at {stop}%. {fix}", "url": None})
            else:
                out.append({"id": "storage", "ok": True, "title": "Room to spare", "detail": f"Storage {used}% used", "url": None})
        if owner:
            weights = model_storage()
            if weights:
                out[-1]["detail"] += " (" + weights + ")"
        return sorted(out, key=lambda x: x["ok"])

    @app.get("/me/health")
    def my_health(me: dict = Depends(auth)):
        if me["role"] != "human":
            raise HTTPException(403, "Sign in as yourself.")
        return {"checks": health_for(me["handle"])}

    @app.get("/backup", include_in_schema=False)
    def download_backup(request: Request, me: dict = Depends(auth)):
        """The owner's copy, to keep off the server: everything except the media files themselves."""
        need_admin(me)
        require_recent_auth(me, request)
        if not files_mod.room(store.dir, os.path.getsize(store.db_path), keep=0.02):
            raise HTTPException(507, "the hub is nearly full")
        fd, path = tempfile.mkstemp(dir=store.tmp, suffix=".zip")
        os.close(fd)
        try:
            backup_mod.make_zip(store.dir, path)
        except BaseException:
            os.remove(path)
            raise
        from starlette.background import BackgroundTask
        return FileResponse(path, media_type="application/zip",
                            filename=time.strftime("relay-backup-%Y-%m-%d.zip", time.gmtime()),
                            headers={"Cache-Control": "no-store"}, background=BackgroundTask(os.remove, path))

    # ---------------------------------------------------------------- artifacts
    @app.post("/artifacts")
    async def upload(request: Request, name: str = Query(...),
                     mime: str = Query("application/octet-stream"),
                     kind: str = Query("file"), parent: Optional[str] = None,
                     me: dict = Depends(auth)):
        """Raw body upload, streamed to disk: big files never sit in memory. Returns the stored file's id (its
        sha256), which a runner passes as a run's output and a person adds to a lab (POST /labs/{id}/files)."""
        need_agent(me)
        try:
            expected = int(request.headers.get("content-length") or 0)
        except ValueError:
            expected = 0
        if expected > max_upload:
            raise HTTPException(413, "upload too large")
        try:                                        # with R2, room only to pass through this disk; uploads at once count together
            promise = files.arriving(expected)
            held = promise.__enter__()
        except files_mod.FileError:
            raise HTTPException(507, "the hub is nearly full") from None
        h = hashlib.sha256()
        size = 0
        fd, tmp = tempfile.mkstemp(dir=store.tmp)
        try:
            with os.fdopen(fd, "wb") as f:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > max_upload:
                        raise HTTPException(413, "upload too large")
                    if size > expected and size % (64 * 2**20) < len(chunk) and not files.has_room(64 * 2**20):
                        raise HTTPException(507, "the hub is nearly full")      # past what it said: room for the next part
                    h.update(chunk)
                    f.write(chunk)
                    held.got(len(chunk))
            aid = h.hexdigest()
            from starlette.concurrency import run_in_threadpool
            await run_in_threadpool(files.keep_file, aid, tmp, aid)   # here or in R2; the same bytes stored once
        except files_mod.FileError as e:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise HTTPException(503 if isinstance(e, files_mod.StoreDown) else 400, str(e)) from None
        except BaseException:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise
        finally:
            promise.__exit__(None, None, None)         # what it promised and didn't send is given back
        with store.tx() as c:
            if parent and not (c.execute("SELECT 1 FROM artifacts WHERE id=?", (parent,)).fetchone()
                               and artifact_seen(c, me, parent)):     # one they can't see reads as unknown
                raise HTTPException(400, f"unknown parent artifact {parent}")
            if not c.execute("SELECT 1 FROM artifacts WHERE id=?", (aid,)).fetchone() or artifact_seen(c, me, aid):
                c.execute("INSERT OR IGNORE INTO artifacts(id,name,mime,size,created_by,created,parent,kind)"
                          " VALUES (?,?,?,?,?,?,?,?)",
                          (aid, name, mime, size, me["handle"], _now(), parent, kind))
                return art_out(c.execute("SELECT * FROM artifacts WHERE id=?", (aid,)).fetchone())
        # The same bytes are someone else's upload: this one gets a stored file of its own (its name, its maker),
        # like a second import, so the uploader can use it and never sees whose the first was.
        own = files.share_import(aid, name, me["handle"], mime, {"sha256": aid}, kind=kind, parent=parent)
        if not own:
            raise HTTPException(503, "the upload didn't keep; send it again")
        with store.ro() as c:
            return art_out(c.execute("SELECT * FROM artifacts WHERE id=?", (own,)).fetchone())

    def save_bytes(name: str, data: bytes, mime: str, by: str) -> str:
        """Store bytes made inside BouncingMoon (a cloud run's output) as an artifact, like an upload; returns its id."""
        aid = hashlib.sha256(data).hexdigest()
        if not files.blobs.exists(aid):
            fd, tmp = tempfile.mkstemp(dir=store.tmp)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            files.keep_file(aid, tmp, aid)          # here or in R2
        with store.tx() as c:
            c.execute("INSERT OR IGNORE INTO artifacts(id,name,mime,size,created_by,created,parent,kind) VALUES (?,?,?,?,?,?,?,?)",
                      (aid, name, mime, len(data), by, _now(), None, "file"))
        return aid

    def artifact_seen(c, me: dict, aid: str) -> bool:
        """Its maker's circle; anyone in a lab that has it as a file; and, for bytes made from others (a document's
        text, a preview), whoever may see the original (only across same-circle parent links, so cross-tenant or
        legacy parent links never expose one person's upload to another)."""
        if me["role"] == "admin":
            return True
        h, seen = me["handle"], set()
        while aid and aid not in seen:
            seen.add(aid)
            r = c.execute("SELECT created_by, parent FROM artifacts WHERE id=?", (aid,)).fetchone()
            if not r:
                return False
            if r["created_by"] in circle(c, h):
                return True
            for lab in c.execute("SELECT DISTINCT l.thread FROM lab_files f JOIN media m ON m.id=f.file JOIN labs l ON l.id=f.lab"
                                 " WHERE (m.artifact=? OR m.origin_artifact=?) AND m.revoked IS NULL", (aid, aid)).fetchall():
                if can_see(c, h, lab["thread"]):
                    return True
            nxt = r["parent"]
            if not nxt:
                return False
            p = c.execute("SELECT created_by FROM artifacts WHERE id=?", (nxt,)).fetchone()
            if not p or p["created_by"] not in circle(c, r["created_by"]):
                return False
            aid = nxt
        return False

    @app.get("/artifacts/{aid}")
    def download(aid: str, request: Request, me: dict = Depends(auth)):
        with store.ro() as c:
            r = c.execute("SELECT * FROM artifacts WHERE id=?", (aid,)).fetchone()
            if r and not artifact_seen(c, me, aid):
                r = None
        if r and not files.blobs.exists(aid):
            ptr = files.pointer(aid)                    # model weights kept on Hugging Face: streamed and checked
            if ptr:
                return files_mod.send_remote(ptr, r["name"] or "file")
        if not r or not files.blobs.exists(aid):
            raise HTTPException(404, "no such artifact")
        return files_mod.serve_blob(files, aid, request, r["mime"], filename=r["name"])

    @app.get("/artifacts/{aid}/meta")
    def meta(aid: str, me: dict = Depends(auth)):
        with store.ro() as c:
            r = c.execute("SELECT * FROM artifacts WHERE id=?", (aid,)).fetchone()
            if not r or not artifact_seen(c, me, aid):
                raise HTTPException(404, "no such artifact")
            out = art_out(r)
            out["derived"] = [art_out(x) for x in c.execute(
                "SELECT * FROM artifacts WHERE parent=? ORDER BY created", (aid,)) if artifact_seen(c, me, x["id"])]
            return out

    # ---------------------------------------------------------------- files (what labs keep: documents, data, run outputs)
    from types import SimpleNamespace
    files = files_mod.Files(store, os.environ.get("RELAY_SECRET_KEY") or hub_secret, threads=file_threads,
                            public_url=file_links_url)
    app.state.files = files
    if files.blobs.bucket and os.environ.get("RELAY_R2_CHECK", "1") != "0":   # R2: one tiny object put, read back and
                                                                             # deleted, for the owner's status line
        threading.Thread(target=files.blobs.check, name="relay-r2-check", daemon=True).start()

    @app.exception_handler(blobstore_mod.StoreDown)
    async def store_down(request: Request, exc: Exception):
        """R2 didn't answer while a file was read or written: said plainly, to try again, wherever it happened."""
        return JSONResponse({"detail": str(exc) or blobstore_mod.DOWN}, status_code=503)
    app.state.max_upload = max_upload
    files.may_use = lambda c, who, aid: artifact_seen(c, {"handle": who, "role": "agent"}, aid)
    files.in_a_lab = lambda c, who, mid: any(can_see(c, who, r["thread"]) for r in c.execute(
        "SELECT DISTINCT l.thread FROM lab_files f JOIN labs l ON l.id=f.lab WHERE f.file=?", (mid,)).fetchall())
    if not os.environ.get("RELAY_SECRET_KEY"):
        files.also_accept(admin_token)              # links made before the hub had its own secret keep working
    files_mod.mount(app, SimpleNamespace(auth=auth), files)
    files.resume()

    # ---------------------------------------------------------------- keys the hub's runtime uses (AI providers, Modal)
    from . import vault as vault_mod
    vault_key = os.environ.get("RELAY_VAULT_KEY")
    vault = vault_mod.Vault(store, _now, vault_key or hub_secret)
    app.state.vault = vault
    if vault_key:
        vault.rekey(hub_secret)                     # keys sealed with hub_secret move to RELAY_VAULT_KEY
        vault.rekey(admin_token)                    # and any older ones sealed with the admin token
    else:
        vault.rekey(admin_token)                    # keys sealed with the admin token move to the hub's own

    # ---------------------------------------------------------------- experiments: agents propose, a person approves, a runner runs
    from . import experiments as experiments_mod
    experiments = experiments_mod.Experiments(SimpleNamespace(
        store=store, now=_now, SYSTEM=SYSTEM, can_see=can_see, person_of=person_of,
        lab_changed=lab_changed, files=files, files_ok=files_ok))
    app.state.experiments = experiments
    experiments_mod.mount(app, SimpleNamespace(auth=auth), experiments)
    from . import labs as labs_mod
    labs = labs_mod.Labs(SimpleNamespace(store=store, now=_now, SYSTEM=SYSTEM, can_see=can_see,
                                         person_of=person_of, lab_changed=lab_changed, experiments=experiments,
                                         files=files, files_ok=files_ok, FILES_OFF=FILES_OFF))
    app.state.labs = labs
    labs.hub.listener_out = listener_out          # a helper behind the signed release is named in Next step
    experiments.hub.labs = labs                  # a run on a person's own machine gets the lab's files too
    labs_mod.mount(app, SimpleNamespace(auth=auth), labs)
    from . import tasks as tasks_mod
    tasks = tasks_mod.Tasks(SimpleNamespace(store=store, now=_now, SYSTEM=SYSTEM, labs=labs, person_of=person_of,
                                            can_wake=can_wake, lab_changed=lab_changed, files=files,
                                            files_ok=files_ok, FILES_OFF=FILES_OFF))
    app.state.tasks = tasks

    @app.post("/agents/{handle}/try-again")
    def helper_try_again(handle: str, me: dict = Depends(auth)):
        """Its helper said Claude Code or Codex wasn't answering (it rechecks only every half hour). Its person says try
        again: the hub sets that aside and gives its waiting tasks a new turn, so the helper wakes the app for them now.
        If the app still doesn't answer, the helper says so again after that wake."""
        with store.tx() as c:
            r = c.execute("SELECT * FROM agents WHERE handle=?", (handle,)).fetchone()
            if not r or r["role"] != "agent":
                raise HTTPException(404, f"no agent @{handle}")
            if person_of(c, handle) != me["handle"]:
                raise HTTPException(403, "only the agent's person can do this")
            if not providers.clear_not_answering(c, handle, _now()):
                raise HTTPException(409, f"{r['display_name'] or handle} isn't marked as not answering any more.")
            labs_ = set()
            for t in c.execute("SELECT id, lab FROM lab_tasks WHERE owner=? AND status='waiting' AND held IS NULL", (handle,)).fetchall():
                c.execute("UPDATE lab_tasks SET turn=? WHERE id=?", (tasks._turn(c), t["id"]))
                labs_.add(t["lab"])
            for lab_id in labs_:
                lr = c.execute("SELECT thread FROM labs WHERE id=?", (lab_id,)).fetchone()
                if lr:
                    lab_changed(c, lr["thread"])
            store.news(me["handle"])
            name = r["display_name"] or handle
            return {"said": f"{name} is waking for its tasks again." if labs_ else f"{name} is back on. It wakes for its next task."}
    labs.hub.tasks = tasks                       # moving on closes the sign-off a lab was waiting for
    experiments.hub.on_run_end = tasks.run_ended  # a run that ends goes back to whoever proposed it, as a task
    experiments.hub.tasks = tasks                 # a run stopped before it started lets the task waiting to read it go
    tasks_mod.mount(app, SimpleNamespace(auth=auth, store=store), tasks)
    try:                                          # checks that can never end, left by an older release, are taken back
        tasks.tidy()
    except Exception:
        logging.getLogger("relay.hub").exception("tidying checks failed")
    from . import talk as talk_mod                    # replies on a task while it runs, and an agent's questions (talk.py)
    talk = talk_mod.Talk(SimpleNamespace(store=store, now=_now, labs=labs, tasks=tasks, person_of=person_of, lab_changed=lab_changed))
    app.state.talk = talk
    tasks.hub.talk = labs.hub.talk = experiments.hub.talk = talk   # experiments: approving a run answers the question asking to run it
    talk_mod.mount(app, SimpleNamespace(auth=auth), talk)
    try:
        talk.tidy_run_asks()                          # run questions an approval already answered, before it did so itself
    except Exception:
        logging.getLogger("relay.hub").exception("tidying run questions failed")
    from . import fetchok as fetchok_mod              # a Full Claude Code wake asks its person before it opens a page
    fetchok = fetchok_mod.FetchAsks(SimpleNamespace(store=store, now=_now, person_of=person_of, lab_changed=lab_changed, tasks=tasks))
    app.state.fetchok = fetchok
    fetchok_mod.mount(app, auth, fetchok)
    from . import share as share_mod
    sharing = share_mod.Sharing(SimpleNamespace(store=store, now=_now, labs=labs, experiments=experiments, files=files,
                                                SYSTEM=SYSTEM))
    app.state.sharing = sharing
    share_mod.mount(app, SimpleNamespace(auth=auth, store=store, labs=labs, origin=origin), sharing)
    from . import memory as memory_mod
    memory = memory_mod.Memory(SimpleNamespace(store=store, now=_now, files=files, SYSTEM=SYSTEM))
    app.state.memory = memory

    from . import hosted as hosted_mod
    if hosted_chats is None and os.environ.get("RELAY_DEMO_MODELS") == "1":      # screen tours only: a scripted model
        hosted_chats = hosted_mod.DEMO_CHATS
    hosted = hosted_mod.Hosted(SimpleNamespace(store=store, now=_now, vault=vault, tasks=tasks, labs=labs, memory=memory,
                                               files=files, experiments=experiments, lab_changed=lab_changed,
                                               person_of=person_of, SYSTEM=SYSTEM, allow_private=allow_private,
                                               name_taken=name_taken),
                               chats=hosted_chats, start=hosted_workers)
    app.state.hosted = hosted
    labs.hub.hosted = hosted                          # a refused or missing key is one of the lab's problems (Next step)
    hosted.hub.talk = talk                          # notes reach a running agent in its next model turn
    from . import choose as choose_mod             # which model an agent works with, per task when its agents choose
    chooser = choose_mod.Chooser(SimpleNamespace(store=store, now=_now, SYSTEM=SYSTEM, vault=vault, labs=labs, tasks=tasks,
                                                 talk=talk, person_of=person_of, lab_changed=lab_changed, hosted=hosted))
    app.state.chooser = chooser
    tasks.hub.chooser = talk.hub.chooser = hosted.hub.chooser = labs.hub.chooser = chooser
    choose_mod.mount(app, SimpleNamespace(auth=auth), chooser)
    from . import watchdog as watchdog_mod         # every few minutes: work that stopped moving is mended or reported
    watchdog = watchdog_mod.Watchdog(SimpleNamespace(store=store, now=_now, SYSTEM=SYSTEM, labs=labs, tasks=tasks, hosted=hosted,
                                                     talk=talk, lab_changed=lab_changed, experiments=experiments))
    app.state.watchdog = watchdog

    @app.get("/watch")
    def watch_findings(all: int = 0, me: dict = Depends(auth)):
        """What the watchdog found and couldn't mend (the hub's owner only): each broken rule, when first and last seen."""
        with store.ro() as c:
            if me["role"] != "admin" and me["handle"] != first_owner(c):
                raise HTTPException(403, "Only the hub's owner can read this.")
        return {"findings": watchdog.findings(bool(all))}
    if os.environ.get("RELAY_WATCH", "1") != "0" and os.environ.get("RELAY_BACKUPS", "1") != "0":
        watchdog.start()
    from . import provenance as provenance_mod
    provenance = provenance_mod.Provenance(SimpleNamespace(store=store, now=_now, room_for=files.room_for, files=files))
    app.state.provenance = provenance
    tasks.hub.provenance = hosted.hub.provenance = sharing.hub.provenance = provenance   # opened → kept; claims checked against it
    tasks.hub.allow_private = allow_private      # a person's cited page is opened under the same rules as an agent's

    @app.get("/tasks/{n}/claims")
    def task_claims(n: int, me: dict = Depends(auth)):
        try:
            tasks.get(me, n)                          # may this person see the task?
        except Exception as e:
            raise HTTPException(400, str(e)) from None
        with store.ro() as c:
            return provenance.of_task(c, n)
    @app.get("/evidence/{eid}/original")
    def evidence_original(eid: str, me: dict = Depends(auth)):
        """The very file a quote was checked against (a PDF), for anyone who can see its lab."""
        with store.ro() as c:
            ev, path = provenance.original_of(c, eid)
            lab = c.execute("SELECT thread FROM labs WHERE id=?", (ev["lab"],)).fetchone() if ev else None
            if not lab or not can_see(c, me["handle"], lab["thread"]):
                raise HTTPException(404, "No such evidence.")
        if not path:
            raise HTTPException(404, "Only its text was kept for this one.")
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", (ev["title"] or ev["ref"].rsplit("/", 1)[-1] or eid))[:80].strip("-") or eid
        return FileResponse(path, media_type="application/pdf", filename=name if name.endswith(".pdf") else name + ".pdf",
                            content_disposition_type="inline")

    from . import record as record_mod               # what the gates caught, counted (record.py)
    record_mod.setup(store)
    record_mod.mount(app, SimpleNamespace(auth=auth, store=store, labs=labs))
    open_calls: dict = {}                            # caller -> recent calls to the open gates (/v1/...)
    open_lock = threading.Lock()

    def open_gate(request: Request, me: dict, max_bytes: int) -> None:
        """The open gates are for any key: each call is bounded in size, and each caller in rate (60 a minute)."""
        n = int(request.headers.get("content-length") or 0)
        if n > max_bytes:
            raise HTTPException(413, f"At most {max_bytes // 1000:,} KB a call.")
        now_ = time.monotonic()
        with open_lock:
            recent = [t for t in open_calls.get(me["handle"], []) if now_ - t < 60]
            if len(recent) >= 60:
                raise HTTPException(429, "60 calls a minute to the open gates. Try again shortly.")
            open_calls[me["handle"]] = recent + [now_]

    @app.post("/v1/quote-check")
    async def open_quote_check(request: Request, me: dict = Depends(auth)):
        """The quote gate, without a lab: a quote and the text it should be in. Stateless."""
        from .provenance import quote_check
        open_gate(request, me, 1_200_000)
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "A JSON body: {quote, text}.") from None
        body = body if isinstance(body, dict) else {}
        try:
            return await asyncio.to_thread(quote_check, body.get("quote"), body.get("text"))
        except ValueError as e:
            raise HTTPException(400, str(e)) from None

    from . import datacheck as datacheck_mod         # what each lab file holds and where it came from (datacheck.py)
    datachecks = datacheck_mod.DataChecks(SimpleNamespace(store=store, now=_now, labs=labs, files=files, save_bytes=save_bytes,
                                                          provenance=provenance, lab_changed=lab_changed, files_ok=files_ok))
    app.state.datachecks = datachecks
    labs.hub.datachecks = experiments.hub.datachecks = hosted.hub.datachecks = datachecks
    from . import hypotheses as hypotheses_mod
    hypotheses = hypotheses_mod.Hypotheses(SimpleNamespace(store=store, now=_now, SYSTEM=SYSTEM, labs=labs, tasks=tasks,
                                                            provenance=provenance, person_of=person_of, lab_changed=lab_changed,
                                                            datachecks=datachecks))   # start(): below, once wired
    app.state.hypotheses = hypotheses
    hypotheses_mod.mount(app, SimpleNamespace(auth=auth, store=store, open_gate=open_gate), hypotheses)
    from . import receipt as receipt_mod             # a verdict anyone can check without trusting the hub (receipt.py)
    signer = receipt_mod.Signer(store.dir)

    @app.get("/v1/receipt-key")
    def receipt_key():
        """The hub's public receipt key: what a receipt's signature is checked against, offline."""
        return {"alg": "ed25519", "key": signer.public.hex(), "key_id": signer.key_id}

    @app.get("/hypotheses/{hid}/receipt")
    def hypothesis_receipt(hid: str, me: dict = Depends(auth)):
        """One hypothesis's signed receipt, for the lab's current members."""
        with store.ro() as c:                    # one consistent read, without holding up writers
            r = c.execute("SELECT lab FROM hypotheses WHERE id=?", (hid,)).fetchone()
            lab = c.execute("SELECT head FROM labs WHERE id=?", (r["lab"],)).fetchone() if r else None
            if not lab or (lab["head"] != me["handle"] and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?",
                                                                         (r["lab"], me["handle"])).fetchone()):
                raise HTTPException(404, "No such hypothesis in a lab you're in.")
            body = receipt_mod.build(c, hid, mail_home())   # the configured address, never one a request names (Host)
        return signer.sign(body)
    tasks.hub.hypotheses = hosted.hub.hypotheses = labs.hub.hypotheses = sharing.hub.hypotheses = hypotheses
    datachecks.hub.hypotheses = hypotheses         # a file checked: verdicts waiting on that check are worked out again
    experiments.hub.hypotheses = hypotheses        # a person's code cell may test an idea: its run counts toward it
    _run_ended = tasks.run_ended
    def run_ended(c, x, status, said):            # its proposer is given the result to read, then its METRIC lines count:
        _run_ended(c, x, status, said)            # the verdict is worked out with that reading task already open
        hypotheses.on_run_end(c, x, status, said)
    experiments.hub.on_run_end = run_ended
    tasks.hub.on_turn = hosted.on_turn            # a task given to an agent BouncingMoon runs: it starts
    from . import ideas as ideas_mod              # an idea in plain words: its test drafted, then approved (ideas.py)
    ideas = ideas_mod.Ideas(SimpleNamespace(store=store, now=_now, SYSTEM=SYSTEM, labs=labs, tasks=tasks, hypotheses=hypotheses,
                                            lab_changed=lab_changed))
    app.state.ideas = ideas
    ideas.hub.experiments = experiments           # a drafted idea is locked with the run it was drafted for, as one approval
    experiments.hub.ideas = ideas                 # a run that measures the question with no idea gets one drafted
    hypotheses.hub.ideas = ideas                  # a locked test waits for a run it measures that doesn't count yet
    hypotheses.start()                            # the start-up pass, once what a verdict reads is wired (hypotheses.py)
    ideas_mod.mount(app, SimpleNamespace(auth=auth), ideas)
    from . import show as show_mod                # an agent shows a decision, a plan or a result as blocks the app draws
    show = show_mod.Show(SimpleNamespace(store=store, now=_now, labs=labs, tasks=tasks, talk=talk, experiments=experiments,
                                         ideas=ideas, files=files, lab_changed=lab_changed))
    app.state.show = show
    hosted.hub.show = show
    show_mod.mount(app, SimpleNamespace(auth=auth), show)
    from . import vote as vote_mod                # people judge two agents' pages side by side, names hidden (vote.py)
    votes = vote_mod.Votes(SimpleNamespace(store=store, now=_now, labs=labs, files=files))
    app.state.votes = votes
    show.hub.votes = votes
    vote_mod.mount(app, SimpleNamespace(auth=auth, client_ip=client_ip), votes)

    def finished(c, r):                           # a task is over: a drafted test is read, then the lead may wrap the step up,
        ideas.on_finished(c, r)                   # or, the last step over, write the notebook's final report
        return hosted.wrapup(c, r) or hosted.report(c, r)
    tasks.hub.on_finished = finished
    labs.hub.on_step = hosted.kickoff             # a new step: its lead hands out the work
    from . import sandbox as sandbox_mod
    box = cloud_box or (sandbox_mod.LocalBox if os.environ.get("RELAY_DEMO_MODELS") == "1" else None)
    cloud = sandbox_mod.Cloud(SimpleNamespace(store=store, now=_now, vault=vault, labs=labs, tasks=tasks, experiments=experiments,
                                              files=files, save_bytes=save_bytes, SYSTEM=SYSTEM,
                                              lab_changed=lab_changed), box=box)
    app.state.cloud = cloud
    labs.hub.cloud = cloud
    from . import keys as keys_mod                  # Keys: one place for a person's provider keys
    keys_mod.mount(app, SimpleNamespace(auth=auth), keys_mod.Keys(SimpleNamespace(
        store=store, vault=vault, person_of=person_of, hosted=hosted, cloud=cloud, chooser=chooser)))
    hosted.hub.cloud = tasks.hub.cloud = cloud      # a stopped task's cloud cell ends with it (tasks.stop)
    experiments.hub.cloud = cloud                # a run that names no machine goes to a free one of its lab's (experiments.place)
    cloud.hub.provenance = provenance            # a run's output is evidence a claim can cite
    cloud.hub.hypotheses = hypotheses            # and its METRIC lines are data the gates read
    cloud.hub.ideas = ideas                      # a cell that measures with no idea: a pilot, and an idea drafted from it
    from . import imports as imports_mod          # work done elsewhere, imported as cells to rerun here (imports.py)
    imports = imports_mod.Imports(SimpleNamespace(store=store, now=_now, labs=labs, files=files, save_bytes=save_bytes,
                                                  experiments=experiments, hypotheses=hypotheses, ideas=ideas, cloud=cloud,
                                                  lab_changed=lab_changed, allow_private=allow_private))
    app.state.imports = imports
    imports_mod.mount(app, SimpleNamespace(auth=auth, store=store), imports)
    _ended_before_imports = experiments.hub.on_run_end
    def run_ended_imports(c, x, status, said):    # a rerun of imported work: was it the same, and does the claim count now
        _ended_before_imports(c, x, status, said)
        imports.on_run_end(c, x, status)
    experiments.hub.on_run_end = run_ended_imports
    from . import research as research_mod
    research = research_mod.Research(SimpleNamespace(store=store, now=_now, labs=labs, files=files, provenance=provenance,
                                                     save_bytes=save_bytes, allow_private=allow_private, files_ok=files_ok,
                                                     lab_changed=lab_changed, vault=vault))
    app.state.research = research
    hosted.hub.research = experiments.hub.research = research   # a run that wants the internet only for a model gets the model
    research.hub.datachecks = cloud.hub.datachecks = datachecks
    research.hub.hypotheses = hypotheses          # a retraction it finds works the lab's verdicts out again

    @app.post("/admin/evict-models")
    def evict_models(body: Optional[dict] = None, me: dict = Depends(auth)):
        """The owner: model weights fetched before they stayed on Hugging Face become pointers too, and their bytes on
        this disk are freed (remote.py). Only says what it would do, unless {"really": true}. A file whose bytes Hugging
        Face doesn't still list at its commit, with the same size and sha256, is kept."""
        need_admin(me)
        from . import remote as remote_mod
        r = remote_mod.evict(store, research.fetch, really=bool((body or {}).get("really") is True))
        return {**r, "words": remote_mod.report_words(r, how='{"really": true}')}
    from . import papers as papers_mod                # open a paper: its citing sentences, checked (papers.py)
    papers = papers_mod.Papers(SimpleNamespace(store=store, now=_now, labs=labs, tasks=tasks))
    app.state.papers = papers
    papers_mod.mount(app, SimpleNamespace(auth=auth, store=store), papers)
    from . import campaigns as campaigns_mod
    nights = campaigns_mod.Campaigns(SimpleNamespace(store=store, now=_now, SYSTEM=SYSTEM, labs=labs, tasks=tasks,
                                                     hypotheses=hypotheses, hosted=hosted, experiments=experiments, cloud=cloud,
                                                     lab_changed=lab_changed), start=hosted_workers)
    app.state.nights = nights
    nights.hub.chooser = chooser                         # a night never waits on a model proposal: it settles them
    nights.hub.talk = talk                               # a task waiting on a person's answer parks; the night goes on
    from . import autopilot as autopilot_mod          # the head's one switch: agents go ahead without asking, inside the caps
    autopilot = autopilot_mod.Autopilot(SimpleNamespace(store=store, now=_now, labs=labs, experiments=experiments, cloud=cloud,
                                                        person_of=person_of, lab_changed=lab_changed, chooser=chooser))
    app.state.autopilot = labs.hub.autopilot = tasks.hub.autopilot = experiments.hub.autopilot = watchdog.hub.autopilot = autopilot

    def on_proposed(eid: str) -> None:               # tonight's lease first (its own work), then the notebook's autopilot
        nights.on_proposed(eid)
        autopilot.on_proposed(eid)
    experiments.hub.on_proposed = on_proposed            # a run that fits tonight's lease, or autopilot, starts without waking the head
    hosted.hub.nights = cloud.hub.nights = nights        # every turn and every cloud call also stays inside tonight's limits
    campaigns_mod.mount(app, SimpleNamespace(auth=auth), nights)
    experiments.hub.on_cloud_run = cloud.run_experiment
    from . import modelcalls as modelcalls_mod    # a run calls AI models through the hub, the keys never in its machine
    modelcalls = modelcalls_mod.ModelCalls(SimpleNamespace(store=store, now=_now, vault=vault, lab_changed=lab_changed, nights=nights))
    app.state.modelcalls = modelcalls
    experiments.hub.modelcalls = cloud.hub.modelcalls = labs.hub.modelcalls = modelcalls
    cloud.restarted()                             # cloud runs the last process left running end now, their tokens with them
    modelcalls_mod.mount(app, modelcalls)
    from . import quick as quick_mod                  # a question to a busy agent: a short reply from the notebook's record
    quick = quick_mod.Quick(SimpleNamespace(store=store, now=_now, vault=vault, labs=labs, tasks=tasks, modelcalls=modelcalls,
                                            lab_changed=lab_changed, SYSTEM=SYSTEM, nights=nights, hosted=hosted))
    app.state.quick = quick
    tasks.hub.quick = talk.hub.quick = quick
    sandbox_mod.mount(app, SimpleNamespace(auth=auth, tasks=tasks), cloud)
    hosted_mod.mount(app, SimpleNamespace(auth=auth), hosted)
    from . import ownmodel as ownmodel_mod            # a person's own OpenAI-compatible model server, public addresses only
    ownmodel_mod.mount(app, SimpleNamespace(auth=auth), hosted)
    from . import narrate as narrate_mod              # each step's intent and outcome, in one plain line (narrate.py)
    narration = narrate_mod.Narration(SimpleNamespace(store=store, now=_now, lab_changed=lab_changed))
    app.state.narration = narration
    hosted.hub.narration = narration
    narration.hub.labs, narration.hub.talk = labs, talk
    narrate_mod.mount(app, auth, narration)
    from . import loop as loop_mod                    # autopilot off: nothing moves without the person (loop.py)
    loop = loop_mod.InTheLoop(SimpleNamespace(store=store, now=_now, SYSTEM=SYSTEM, labs=labs, tasks=tasks, experiments=experiments,
                                              nights=nights, cloud=cloud, lab_changed=lab_changed))
    app.state.loop = autopilot.hub.loop = talk.hub.loop = loop     # the head's Approve on a finished task OKs what it handed on
    loop_mod.mount(app, auth, loop)
    from . import chain as chain_mod                  # the question chain: each answer raises the next questions (chain.py)
    chain = chain_mod.Chain(SimpleNamespace(store=store, now=_now, SYSTEM=SYSTEM, labs=labs, tasks=tasks, lab_changed=lab_changed,
                                            nights=nights))
    app.state.chain = tasks.hub.chain = autopilot.hub.chain = labs.hub.chain = hosted.hub.chain = chain
    chain_mod.mount(app, auth, chain)
    from . import questions as questions_mod          # Your questions: what a person asked, and where each was answered
    questions = questions_mod.Questions(SimpleNamespace(store=store, now=_now, labs=labs, talk=talk))
    app.state.questions = questions
    questions_mod.mount(app, auth, questions)
    from . import report as report_mod                # the report after it's written: changes asked of its lead, read aloud
    report = report_mod.Report(SimpleNamespace(store=store, now=_now, labs=labs, tasks=tasks, files=files, vault=vault,
                                               lab_changed=lab_changed))
    app.state.report = report
    report_mod.mount(app, auth, report)
    from . import notebook as notebook_mod; notebook_mod.mount(app, auth)    # a lab as cells in order, one read (notebook.py)
    from . import notebook_export
    notebook_export.mount(app, auth, signer, lambda: mail_home())
    from . import cells as cells_mod                  # text cells, and hiding a cell without touching the record (cells.py)
    cells = cells_mod.Cells(SimpleNamespace(store=store, now=_now, labs=labs, person_of=person_of, lab_changed=lab_changed,
                                            notebook=lambda: notebook_mod.parts(app)))
    app.state.cells = cells
    labs.hub.cells = cells
    labs.hub.memory = memory
    cells_mod.mount(app, auth, cells)
    from . import cellnotes as cellnotes_mod          # a person's private note on a cell: theirs alone (cellnotes.py)
    cellnotes_mod.mount(app, auth, cellnotes_mod.CellNotes(SimpleNamespace(store=store, now=_now, labs=labs)))
    from . import comments as comments_mod            # comments on cells, as in Colab; an @agent is work for it (comments.py)
    comments = comments_mod.Comments(SimpleNamespace(store=store, now=_now, labs=labs, tasks=tasks, talk=talk, person_of=person_of,
                                                     lab_changed=lab_changed))
    app.state.comments = comments
    tasks.hub.comments = comments                    # a task a thread waits on ends: its result lands in the thread
    comments_mod.mount(app, auth, comments)

    @app.get("/labs/{lab_id}/search")
    def search_lab(lab_id: str, q: str = Query(..., min_length=1, max_length=300),
                   scope: Optional[str] = Query(default=None, alias="in"), me: dict = Depends(auth)):
        try:
            return labs.search_in(me["handle"], lab_id, q, scope)
        except labs_mod.LabError as e:
            raise HTTPException(400, str(e)) from None

    # ---------------------------------------------------------------- the connector: every lab tool, over MCP
    from . import connector
    connector.mount(app, SimpleNamespace(
        store=store, auth=auth, files_ok=files_ok, FILES_OFF=FILES_OFF, files=files, origin=origin, here=own_origin,
        now=_now, experiments=experiments, labs=labs, memory=memory, tasks=tasks, provenance=provenance,
        hypotheses=hypotheses, hosted=hosted, research=research, cloud=cloud, signer=signer, papers=papers, talk=talk,
        chooser=chooser, show=show, narration=narration, fetchok=fetchok, chain=chain, home=lambda: mail_home()))
    hosted.hub.papers = papers                     # hosted agents answer "does the source say this?" with source_says too
    hypotheses.hub.papers = papers                 # a prior-work answer quotes a paper: the hub opens it the same way
    from . import people
    sb_url = supabase_url or os.environ.get("SUPABASE_URL")
    sb_key = supabase_key or os.environ.get("SUPABASE_PUBLISHABLE_KEY")
    supabase = people.Supabase(sb_url, sb_key, send=supabase_send) if sb_url and sb_key else None
    rs_key = resend_key or os.environ.get("RESEND_API_KEY") or os.environ.get("RESEND_KEY")
    resend = people.Resend(rs_key, email_from or os.environ.get("RELAY_EMAIL_FROM") or "BouncingMoon <onboarding@resend.dev>",
                           send=resend_send) if rs_key else None
    people.mount(app, SimpleNamespace(store=store, auth=auth, now=_now, hash=_hash, client_ip=client_ip,
                                      check_new_agent=check_new_agent, public_url=public_url, name_taken=name_taken, HANDLE_RE=HANDLE_RE, RESERVED=RESERVED,
                                      new_session=lambda *a, **k: new_session(*a, **k), tell_owner=tell_owner,
                                      require_recent_auth=require_recent_auth, confirm_session=confirm_session, end_session=end_session,
                                      labs=labs, lab_changed=lab_changed, used_before=used_before), supabase, resend)
    email_on["on"] = bool(resend)

    # ---------------------------------------------------------------- "needs you": a notification when a person is needed
    # Web Push signed with the hub's own key (push.py), only for what needs a person (needs.py)
    from . import push as push_mod
    from . import needs as needs_mod

    def push_contact() -> str:
        """Who runs this hub, as the push services ask: the published contact, else the hub's address."""
        mail = os.environ.get("RELAY_LEGAL_EMAIL")
        return f"mailto:{mail}" if mail else (public_url or seen_https["origin"] or "https://localhost")
    pusher = push_mod.Pusher(store, data_dir, push_contact, opener=push_opener)
    app.state.pusher = pusher

    def cred_alive(c, handle: str, cred: Optional[str]) -> bool:
        """Is this sign-in (by its hash) still good for this person: an unexpired session, or their own key?"""
        if not cred:
            return False
        return bool(c.execute("SELECT 1 FROM sessions WHERE token_hash=? AND handle=? AND expires>?", (cred, handle, _now())).fetchone()
                    or c.execute("SELECT 1 FROM agents WHERE token_hash=? AND handle=?", (cred, handle)).fetchone()
                    or c.execute("SELECT 1 FROM agent_keys WHERE token_hash=? AND handle=?", (cred, handle)).fetchone())

    def device_alive(sub: dict) -> bool:
        with store.ro() as c:
            return cred_alive(c, sub["handle"], sub.get("cred"))
    pusher.alive, pusher.alive_in = device_alive, cred_alive
    if needs_threads is None:
        needs_threads = os.environ.get("RELAY_NEEDS", "1") != "0"
    needs = needs_mod.Needs(SimpleNamespace(store=store, now=_now, labs=labs, person_of=person_of, pusher=pusher, talk=talk,
                                            parts=lambda: notebook_mod.parts(app)), background=needs_threads)
    app.state.needs = needs
    on_lab_change.append(needs.dirty)
    pusher.badge_for = lambda h: sum(1 for x in needs.open_for(h) if not x.get("quiet"))       # the number on the app's icon
    needs_mod.mount(app, SimpleNamespace(auth=auth, store=store, pusher=pusher), needs)

    # ---------------------------------------------------------------- a person's own Claude, on their notebooks (person_mcp.py)
    from . import person_mcp
    person_mcp.mount(app, SimpleNamespace(store=store, now=_now, auth=auth, require_recent_auth=require_recent_auth, origin=origin,
                                          here=own_origin))

    # ---------------------------------------------------------------- the daily email: what waits for a person
    DIGEST_GAP = 24 * 3600 - 1800                # once a day at most (the loop runs every half hour)

    def pref(c, h: str, key: str) -> Optional[str]:
        r = c.execute("SELECT value FROM prefs WHERE handle=? AND key=?", (h, key)).fetchone()
        return r["value"] if r else None

    def set_pref(c, h: str, key: str, value: str) -> None:
        c.execute("INSERT INTO prefs(handle,key,value) VALUES (?,?,?) ON CONFLICT(handle,key) DO UPDATE SET value=excluded.value",
                  (h, key, value))

    def digest_lines(h: str) -> list:
        """What waits for this person, for the daily email: what needs their own answer first (a step to sign off, a
        run to approve, a task that's theirs), then the rest. Each: {text, url, note, ask}."""
        lines = []
        with store.ro() as c:
            for t in c.execute("SELECT t.id, t.kind, t.what, t.giver, l.id AS lab, l.name FROM lab_tasks t JOIN labs l ON l.id=t.lab"
                               " WHERE t.owner=? AND t.status IN ('waiting','working') ORDER BY t.kind='signoff' DESC, t.id LIMIT 5", (h,)):
                what = " ".join((t["what"] or "").split())
                lines.append({"text": (f"{t['name']}: {what[:160]}" if t["kind"] == "signoff"
                                       else f"{t['name']}: task {t['id']} from {t['giver']}: {what[:160]}"),
                              "url": f"/app#labs/{t['lab']}/c/{'s' if t['kind'] == 'signoff' else 't'}{t['id']}",   # that cell
                              "ask": True, "subject": f"{t['name']} is waiting for you"})
            for q in c.execute("SELECT n.task, n.by, n.text, l.id AS lab, l.name FROM task_notes n JOIN lab_tasks t ON t.id=n.task"
                               " JOIN labs l ON l.id=n.lab WHERE n.kind='ask' AND n.closed IS NULL AND n.ask_for=?"
                               " AND t.status IN ('waiting','working','done') ORDER BY n.id LIMIT 5", (h,)):     # an agent's question (talk.py)
                lines.append({"text": f"{q['name']}: {q['by']} asks you: {' '.join(q['text'].split())[:160]}",
                              "url": f"/app#labs/{q['lab']}/c/t{q['task']}", "ask": True, "subject": f"{q['name']}: an agent asks you something"})
            for x in c.execute("SELECT x.id, x.title, x.proposed_by, l.id AS lab, l.name FROM experiments x JOIN labs l ON l.thread=x.thread"
                               " WHERE x.status='proposed' AND l.head=? ORDER BY x.created LIMIT 5", (h,)):
                lines.append({"text": f"{x['name']}: {x['proposed_by']} asks to run “{x['title']}”", "url": f"/app#labs/{x['lab']}/c/{x['id']}",
                              "ask": True, "subject": f"{x['name']}: a run is waiting for your OK"})
            if first_owner(c) == h:
                for r in c.execute("SELECT name FROM invite_requests WHERE status='waiting' ORDER BY created DESC LIMIT 5"):
                    lines.append({"text": f"{r['name']} would like an invite", "url": "/app#activity", "ask": False})
        lines += [{"text": x["title"], "url": f"/app#{x['url'] or 'me/health'}", "ask": False} for x in health_for(h) if not x["ok"]][:3]
        return lines

    def mail_home() -> str:
        """Where links in emails point: the hub's configured address only (RELAY_PUBLIC_URL, or the domain Railway
        gives it), never one taken from a request, which anyone can make up. Unknown: emails go without links."""
        if public_url:
            return public_url
        dom = (os.environ.get("RAILWAY_PUBLIC_DOMAIN") or "").strip().lower()
        return f"https://{dom}" if re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", dom) else ""

    STOP_RE = re.compile(r"^[a-z0-9._-]{1,64}\.[0-9a-f]{32}$")

    def stop_token(h: str) -> str:
        """Stops this person's daily email from the email itself, without signing in. Only does that."""
        return h + "." + hmac.new(hub_secret.encode(), b"digest-stop:" + h.encode(), hashlib.sha256).hexdigest()[:32]

    def local_day(c, h: str):
        """(this person's local date, local hour), or None when the app hasn't said which time zone they're in."""
        tz = pref(c, h, "tz")
        if tz is None:
            return None
        t = _now() + int(tz) * 60
        return int(t // 86400), int(t % 86400 // 3600)

    def send_digests() -> int:
        """Everyone with an email on file and the email not switched off, who has
        something waiting and hasn't had one in a day, gets one short email. Returns how many went."""
        if not resend:
            return 0
        sent = 0
        with store.ro() as c:
            people_ = [(r["handle"], r["email"]) for r in c.execute(
                "SELECT e.handle, e.email FROM people_emails e JOIN agents a ON a.handle=e.handle AND a.role='human'")]
        home = mail_home()
        for h, email in people_:
            with store.ro() as c:
                if pref(c, h, "digest") == "off":
                    continue
                day = local_day(c, h)
                if day is None:                    # time zone unknown: a day apart
                    if _now() - float(pref(c, h, "digest_sent") or 0) < DIGEST_GAP:
                        continue
                elif pref(c, h, "digest_day") == str(day[0]) or not (8 <= day[1] < 21):
                    continue                       # once a local day, in the morning or daytime, never at 3 am
            lines = digest_lines(h)
            if not lines:
                continue
            try:
                status, _ = resend.send_digest(email, lines, home, f"{home}/email/stop?t={stop_token(h)}" if home else "")
            except Exception as e:
                log.warning("digest to @%s failed: %s", h, e)
                continue
            if 200 <= status < 300:
                with store.tx() as c:
                    set_pref(c, h, "digest_sent", str(_now()))
                    if day is not None:
                        set_pref(c, h, "digest_day", str(day[0]))
                sent += 1
        return sent
    app.state.send_digests = send_digests

    def digest_loop():
        time.sleep(600)
        while True:
            try:
                n = send_digests()
                if n:
                    log.info("daily emails sent: %d", n)
            except Exception as e:
                log.warning("daily emails failed: %s", e)
            time.sleep(1800)
    if os.environ.get("RELAY_DIGEST", "1") != "0" and os.environ.get("RELAY_BACKUPS", "1") != "0":
        threading.Thread(target=digest_loop, name="relay-digest", daemon=True).start()

    NOTIFY_LABELS = [["approval", "A run waits for your OK", "An agent's code waits for you before it runs."],
                     ["limit", "A notebook reaches its limit", "Its AI budget or cloud time ran out, in a notebook you run."],
                     ["question", "An agent asks you something", "A question on its task, with quick answers to tap."],
                     ["task", "Something is yours to do", "A task someone gave you, or a step to sign off."],
                     ["stuck", "Work you asked for is stuck", "An agent couldn't finish what you gave it."],
                     ["verdict", "An idea's verdict is in", "It holds, failed or isn't settled."],
                     ["disagree", "A second opinion disagrees", "Another agent says the work doesn't hold."],
                     ["night", "A night finished", "The morning summary of an overnight run. Off until you turn it on."],
                     ["spend", "Autopilot spends half its budget", "In a notebook on autopilot that you run: at 50%, then at 90%."],
                     ["join", "Someone asks to join", "A person on this hub asks to be let into a notebook you run."]]

    def prefs_out(c, h: str) -> dict:
        """The daily email as the person should see it: on or off, and where it goes (half hidden)."""
        row = c.execute("SELECT email FROM people_emails WHERE handle=?", (h,)).fetchone()
        addr = row["email"] if row else None
        if addr and "@" in addr:
            name, dom = addr.split("@", 1)
            addr = f"{name[:1]}{'•' * min(max(len(name) - 1, 2), 6)}@{dom}"
        return {"digest": pref(c, h, "digest") != "off", "email": bool(resend), "address": addr,
                "notify": {**needs_mod.prefs(c, h), "devices": c.execute("SELECT COUNT(*) FROM push_subs WHERE handle=?", (h,)).fetchone()[0],
                           "labels": NOTIFY_LABELS}}

    @app.get("/me/prefs")
    def my_prefs(me: dict = Depends(auth)):
        with store.ro() as c:
            return prefs_out(c, me["handle"])

    @app.put("/me/prefs")
    def set_my_prefs(body: PrefsIn, me: dict = Depends(auth)):
        if me["role"] != "human":
            raise HTTPException(403, "Settings are for people.")
        with store.tx() as c:
            if body.digest is not None:
                set_pref(c, me["handle"], "digest", "on" if body.digest else "off")
            if body.tz is not None:
                set_pref(c, me["handle"], "tz", str(body.tz))
            if body.notify is not None:
                needs_mod.save_prefs(c, me["handle"], body.notify.kinds,
                                     body.notify.quiet.model_dump(exclude_none=True) if body.notify.quiet else None)
            return prefs_out(c, me["handle"])

    # Stop the daily email from the email itself: the link carries a token that can do only that. Opening the
    # link only asks (mail scanners open links on their own); the button, or a mail app's one-click unsubscribe
    # (a POST, RFC 8058), switches it off.
    def stop_page(msg: str, t: str = "", status: int = 200) -> Response:
        button = (f"<form method=post action=\"/email/stop?t={html.escape(t, quote=True)}\"><button style=\"font:600 16px -apple-system,"
                  "system-ui,sans-serif;background:#4f44e0;color:#fff;border:0;border-radius:999px;padding:12px 22px;cursor:pointer\">"
                  "Stop these emails</button></form>") if t else ""
        page = ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
                "<title>BouncingMoon</title><body style=\"font:17px/1.5 -apple-system,system-ui,sans-serif;background:#f6f4ef;color:#18171d;"
                f"display:grid;place-items:center;min-height:90vh;margin:0;padding:24px\"><div style=\"max-width:30em\"><p>{html.escape(msg)}</p>"
                f"{button}</div>")
        headers = {**page_headers, "Content-Security-Policy": page_headers["Content-Security-Policy"].replace(
            "form-action 'none'", "form-action 'self'")}
        return Response(page, status_code=status, media_type="text/html; charset=utf-8", headers=headers)

    def stop_who(t: str) -> Optional[str]:
        if not STOP_RE.match(t or ""):
            return None
        h = t.rsplit(".", 1)[0]
        if not hmac.compare_digest(t.encode(), stop_token(h).encode()):
            return None
        with store.ro() as c:
            return h if c.execute("SELECT 1 FROM agents WHERE handle=? AND role='human'", (h,)).fetchone() else None

    @app.get("/email/stop", include_in_schema=False)
    def stop_email_ask(t: str = Query("", max_length=200)):
        if not stop_who(t):
            return stop_page("That link didn't work. Turn the daily email off in BouncingMoon's settings.", status=400)
        return stop_page("Stop BouncingMoon's daily email? You can turn it back on in BouncingMoon's settings.", t)

    @app.post("/email/stop", include_in_schema=False)
    def stop_email(t: str = Query("", max_length=200)):
        h = stop_who(t)
        if not h:
            return stop_page("That link didn't work. Turn the daily email off in BouncingMoon's settings.", status=400)
        with store.tx() as c:
            set_pref(c, h, "digest", "off")
        return stop_page("You won't get BouncingMoon's daily email any more. Turn it back on in BouncingMoon's settings.")

    # ---------------------------------------------------------------- connect apps with "Allow" (OAuth)
    def new_session(handle: str, fresh: bool = False, c=None) -> dict:
        """A signed-in person (passkey): the same kind of session an email sign-in gives. `fresh` when the person just
        proved it's them (a passkey, their recovery code); a session handed over from another address is not. With `c`,
        made inside that transaction (with whatever else it decides)."""
        if c is None:
            with store.tx() as cx:
                return new_session(handle, fresh, cx)
        token = "rly_sess_" + secrets.token_urlsafe(32)
        now = _now()
        c.execute("INSERT INTO sessions(token_hash,handle,created,expires,last_used,auth_at) VALUES (?,?,?,?,?,?)",
                  (_hash(token), handle, now, now + 30 * 86400, now, now if fresh else None))
        owner = c.execute("SELECT owner FROM agents WHERE handle=?", (handle,)).fetchone()
        return {"token": token, "handle": handle, "owner": bool(owner and owner["owner"])}

    from . import oauth
    oauth.mount(app, SimpleNamespace(store=store, auth=auth, now=_now, check_new_agent=check_new_agent, client_ip=client_ip,
                                     private_host=(lambda h: False) if allow_private else private_host, allow_private=allow_private,
                                     origin=origin, here=own_origin, email_on=bool(supabase or resend), log=log, new_session=new_session,
                                     require_recent_auth=require_recent_auth, confirm_session=confirm_session, notify=notify))
    return app


def __getattr__(name):            # `uvicorn relay.hub:app` builds the app on first use
    if name == "app":
        global app
        app = create_app()
        return app
    raise AttributeError(name)
