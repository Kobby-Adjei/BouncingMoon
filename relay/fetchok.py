"""A Full Claude Code wake asks before it opens a web page (WebFetch). Claude Code runs it with
`--permission-prompt-tool mcp__relay__permission` (code.claude.com/docs/en/cli-reference): every call nothing else
approved comes to that tool as {tool_name, input, tool_use_id}, and waits for its answer, one text block
{"behavior": "allow" | "deny", ...} (code.claude.com/docs/en/errors#permission-prompt-tool-returned-an-invalid-result).
Only WebFetch is ever put to the person: everything else is denied, as dontAsk did. The ask shows in the Needs you bar of
the agent's person (the helper's owner): "<agent> wants to open <site>/<path> [Allow] · Allow this site for this
notebook · Not now". With no answer in ASK_SECONDS it is Not now. A site allowed for a notebook isn't asked about again.
"""
from __future__ import annotations

import json
import time
from typing import Optional
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException
from pydantic import BaseModel

ASK_SECONDS = 600            # no answer in 10 minutes: Not now
LOOK_EVERY = 1.0             # how often a held ask looks for its answer
ANSWERS = ("once", "site", "no")
OPEN_PER_AGENT = 2           # asks one agent may have waiting at once; more are Not now at once (a worker each)
OPEN_ALL = 8                 # and across the hub

SCHEMA = """
CREATE TABLE IF NOT EXISTS fetch_asks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, lab TEXT NOT NULL, agent TEXT NOT NULL, person TEXT NOT NULL, host TEXT NOT NULL,
  url TEXT NOT NULL, at REAL NOT NULL, answer TEXT, answered_at REAL);
CREATE INDEX IF NOT EXISTS fetch_asks_open ON fetch_asks(person, answer);
CREATE TABLE IF NOT EXISTS fetch_sites(
  lab TEXT NOT NULL, agent TEXT NOT NULL, host TEXT NOT NULL, by TEXT NOT NULL, at REAL NOT NULL,
  PRIMARY KEY (lab, agent, host))
"""


def host_of(url) -> Optional[str]:
    """The site a WebFetch opens (lowercase, no port), or None for anything but an http(s) address."""
    try:
        u = urlsplit(str(url or "").strip())
    except ValueError:
        return None
    if u.scheme.lower() not in ("http", "https") or not u.hostname:
        return None
    return u.hostname.lower().rstrip(".")


def said(behavior: str, message: str = "", updated: Optional[dict] = None) -> str:
    out: dict = {"behavior": behavior}
    if behavior == "allow":
        out["updatedInput"] = updated or {}
    else:
        out["message"] = message
    return json.dumps(out)


class FetchAsks:
    def __init__(self, hub, sleep=time.sleep):
        """hub: store, now, person_of, lab_changed, tasks."""
        self.hub, self.sleep, self.limit = hub, sleep, ASK_SECONDS
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)

    def decide(self, me: str, lab: Optional[str], args: dict) -> str:
        """The permission prompt tool's answer for one call of a full wake of agent `me` in notebook `lab`."""
        tool, given = args.get("tool_name"), args.get("input")
        if tool != "WebFetch" or not isinstance(given, dict):
            return said("deny", f"{tool or 'That'} isn't allowed here. Work with the tools you were given.")
        host = host_of(given.get("url"))
        if not lab or not host:
            return said("deny", "Only an http or https page can be opened, from a notebook's own wake.")
        url = str(given.get("url"))[:2000]
        with self.hub.store.tx() as c:
            person = self.hub.person_of(c, me)
            r = c.execute("SELECT thread FROM labs WHERE id=?", (lab,)).fetchone()
            if not person or not r:
                return said("deny", "Nobody can approve opening that page.")
            if not self.eligible(c, me, lab):
                return said("deny", "Only a Full Claude Code wake on one of its notebook's tasks can open pages.")
            if c.execute("SELECT 1 FROM fetch_sites WHERE lab=? AND agent=? AND host=?", (lab, me, host)).fetchone():
                return said("allow", updated=given)
            if (c.execute("SELECT COUNT(*) FROM fetch_asks WHERE agent=? AND answer IS NULL", (me,)).fetchone()[0] >= OPEN_PER_AGENT
                    or c.execute("SELECT COUNT(*) FROM fetch_asks WHERE answer IS NULL").fetchone()[0] >= OPEN_ALL):
                return said("deny", f"{person} has other pages to answer first. Carry on without this one for now.")
            n = c.execute("INSERT INTO fetch_asks(lab,agent,person,host,url,at) VALUES (?,?,?,?,?,?)",
                          (lab, me, person, host, url, self.hub.now())).lastrowid
            self.hub.lab_changed(c, r["thread"])
        answer = self.wait(n)
        if answer in ("once", "site"):
            return said("allow", updated=given)
        why = "no answer in 10 minutes" if answer is None else "they said Not now"
        return said("deny", f"{person} didn't allow opening {host} ({why}). Carry on without it, or say in your result "
                            "what you needed from it.")

    def eligible(self, c, me: str, lab: str) -> bool:
        """A real full wake: an agent with Full Claude Code on, with a task in this notebook that runs full right now."""
        tk = getattr(self.hub, "tasks", None)
        a = c.execute("SELECT * FROM agents WHERE handle=?", (me,)).fetchone()
        if not tk or not a or a["role"] != "agent" or "full_cc" not in a.keys() or not a["full_cc"]:
            return False
        return any(tk.full_ok(c, r) for r in c.execute(
            "SELECT * FROM lab_tasks WHERE owner=? AND lab=? AND status IN ('waiting','working')", (me, lab)))

    def wait(self, n: int) -> Optional[str]:
        """Hold until the person answers ask `n`, up to self.limit seconds; then it is Not now (answer None)."""
        end = time.monotonic() + self.limit
        while True:
            with self.hub.store.ro() as c:
                a = c.execute("SELECT answer FROM fetch_asks WHERE id=?", (n,)).fetchone()
            if a and a["answer"]:
                return a["answer"] if a["answer"] != "timeout" else None
            if time.monotonic() >= end:
                break
            self.sleep(LOOK_EVERY)
        with self.hub.store.tx() as c:
            c.execute("UPDATE fetch_asks SET answer='timeout', answered_at=? WHERE id=? AND answer IS NULL", (self.hub.now(), n))
            a = c.execute("SELECT answer, lab FROM fetch_asks WHERE id=?", (n,)).fetchone()
            r = c.execute("SELECT thread FROM labs WHERE id=?", (a["lab"],)).fetchone()
            if r:
                self.hub.lab_changed(c, r["thread"])
        return a["answer"] if a["answer"] in ("once", "site") else None

    def answer(self, me: str, n: int, answer: str) -> dict:
        if answer not in ANSWERS:
            raise HTTPException(400, "answer: once, site or no")
        with self.hub.store.tx() as c:
            a = c.execute("SELECT * FROM fetch_asks WHERE id=?", (n,)).fetchone()
            if not a or a["person"] != me:
                raise HTTPException(404, "no such ask of yours")
            if a["answer"]:
                return {"id": n, "answer": a["answer"], "late": True}
            c.execute("UPDATE fetch_asks SET answer=?, answered_at=? WHERE id=?", (answer, self.hub.now(), n))
            if answer == "site":
                c.execute("INSERT OR IGNORE INTO fetch_sites(lab,agent,host,by,at) VALUES (?,?,?,?,?)",
                          (a["lab"], a["agent"], a["host"], me, self.hub.now()))
                c.execute("UPDATE fetch_asks SET answer='site', answered_at=? WHERE lab=? AND agent=? AND host=? AND answer IS NULL",
                          (self.hub.now(), a["lab"], a["agent"], a["host"]))     # the same site, asked meanwhile: allowed too
            r = c.execute("SELECT thread FROM labs WHERE id=?", (a["lab"],)).fetchone()
            if r:
                self.hub.lab_changed(c, r["thread"])
        return {"id": n, "answer": answer}

    def open_for(self, c, me: str, lab: str) -> list:
        """The asks waiting on `me` in this notebook, oldest first, for its Needs you bar."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='fetch_asks'").fetchone():
            return []
        return [{"id": r["id"], "agent": r["agent"], "host": r["host"], "url": r["url"], "at": r["at"]} for r in c.execute(
            "SELECT * FROM fetch_asks WHERE person=? AND lab=? AND answer IS NULL ORDER BY id", (me, lab))]


class AnswerIn(BaseModel):
    answer: str


def mount(app, auth, fetch: FetchAsks) -> None:
    @app.post("/fetch-asks/{n}")
    def answer(n: int, body: AnswerIn, me: dict = Depends(auth)):
        """The person answers their agent's ask to open a page: once (Allow), site (Allow this site for this notebook)
        or no (Not now)."""
        if me.get("role") != "human":
            raise HTTPException(403, "only a person answers this")
        return fetch.answer(me["handle"], n, body.answer)
