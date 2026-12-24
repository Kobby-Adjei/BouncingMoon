"""Your questions: everything a person asked in one notebook, and where each was answered.

A person asks in three ways: a note on an agent's task (a reply on its cell, a send-back included), a task they give
from the Ask box (their words are the task's `what`), or changes they ask for to the notebook's report (report.py: the
lead's revision answers it). The answer to a note is the task's result at the finish that
followed it (its current result, or the earlier result kept when a later send-back came: tasks.back_in), else a quick
answer the notebook gave in the agent's name (quick.py); a given task's answer is its result. While the task is open,
or its answer raised a question of the chain that is still being worked on (chain.py), it is being worked on.

Approve-style replies ("go ahead", "approve": talk.go_ahead) aren't questions. An agent's question to the person lives in
Needs you, except one the agent went ahead without (talk.close_asks): that one is here too, so the person can still
answer it, and the answer reaches the agent as a correction.

Read state is the person's own (question_seen): an answer that came after they last opened that question is new, unless
they wrote on its task since (they read it there). Opening Your questions marks every answer read (key "all"), so the
count in the top bar is what came since they last looked, never everything ever answered. The first read of the list
marks the line everything before it counts from, so nothing old shows as new. One result that answers several notes is
one new answer.

Only for the app (GET /labs/{id}/questions): agents never get this list. One notebook only: a subnotebook is its own.
A blind step hides the others' work here as it does in the notebook (labs.blind_hidden).
"""
from __future__ import annotations

import json
import re
from typing import Optional

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

SCHEMA = """
-- when a person last opened each of their questions in Your questions (key '*': the line before which nothing is new)
CREATE TABLE IF NOT EXISTS question_seen(person TEXT NOT NULL, lab TEXT NOT NULL, key TEXT NOT NULL, at REAL NOT NULL,
  PRIMARY KEY(person, lab, key));
"""
ANSWER_MAX = 6000              # characters of an answer sent to the app
TEXT_MAX = 2000
BUTTON_WORDS = {"not yet", "approve", "try again", "approve and run", "yes, run it"}
NOT_ASKING = re.compile(r"^(?:OK'd|approved|already approved|nothing left to approve|go ahead|sent to )", re.I)


WAITING = ("working", "queued", "stuck", "waiting", "went_ahead")   # "Still waiting": no answer yet, whatever the reason

class SeenIn(BaseModel):
    key: str = Field(min_length=2, max_length=40)


def clip(s: Optional[str], n: int) -> str:
    s = (s or "").strip()
    return s if len(s) <= n else s[:n].rstrip() + "…"


class Questions:
    def __init__(self, hub):
        """hub: store, now, labs, talk, chain (optional)."""
        self.hub = hub
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)

    @staticmethod
    def asking(text: str, effect: Optional[str]) -> bool:
        """Is a note a question the person asked (not an Approve, a button's word or a bare "try again")?"""
        from .talk import go_ahead, RETRY_ONLY
        t = " ".join((text or "").split())
        if not t or go_ahead(t) or RETRY_ONLY.match(t) or t.lower().rstrip(".!") in BUTTON_WORDS:
            return False
        from .tasks import file_note
        return not (effect and (NOT_ASKING.match(effect) or file_note(effect)))

    def items(self, me: str, lab_ref) -> dict:
        hub = self.hub
        from .labs import step_of
        with hub.store.tx() as c:
            lab = hub.labs.find(c, me, lab_ref)
            lid, now = lab["id"], hub.now()
            base = c.execute("SELECT at FROM question_seen WHERE person=? AND lab=? AND key='*'", (me, lid)).fetchone()
            if not base:                               # the first look: what was answered before it isn't news
                c.execute("INSERT INTO question_seen(person,lab,key,at) VALUES (?,?,?,?)", (me, lid, "*", now))
            since = base["at"] if base else now
            seen = {r["key"]: r["at"] for r in c.execute("SELECT key, at FROM question_seen WHERE person=? AND lab=?", (me, lid))}
            hidden = set() if me == lab["head"] else hub.labs.blind_hidden(c, step_of(lab), me)["tasks"]
            tasks = {t["id"]: t for t in c.execute("SELECT * FROM lab_tasks WHERE lab=?", (lid,))}
            said: dict = {}
            for r in c.execute("SELECT * FROM task_notes WHERE lab=? ORDER BY at, id", (lid,)):
                said.setdefault(r["task"], []).append(r)
            chain = c.execute("SELECT * FROM questions WHERE lab=? AND parent IS NOT NULL AND state!='dropped' ORDER BY id", (lid,)).fetchall() \
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='questions'").fetchone() else []
            runs = []
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
                runs += [(x["task"], x["created"], x["id"]) for x in c.execute(
                    "SELECT id, task, created FROM experiments WHERE thread=? AND task IN (SELECT id FROM lab_tasks WHERE lab=?)", (lab["thread"], lid))]
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='code_runs'").fetchone():
                runs += [(x["task"], x["created"], f"code_run:{x['id']}") for x in c.execute(
                    "SELECT id, task, created FROM code_runs WHERE lab=? AND task IS NOT NULL", (lid,))]
            out, kept = [], {}
            from .notebook import Followed
            fol = Followed(c, lid, hidden)             # where a "running it now" answer's work ended up

            def follow(t):                             # taken back and given on (tasks.move): the work's answer is where it went
                for _ in range(10):
                    m = t["moved_to"] if "moved_to" in t.keys() else None
                    if t["status"] != "dropped" or not m or m not in tasks or m in hidden:
                        break
                    t = tasks[m]
                return t

            def put(item):
                out.append(item)

            def read(key, rows):                      # when they last opened it, or last wrote on its task: read since then
                from .tasks import file_note
                return max([seen.get(key, since)] + [r["at"] for r in rows if r["by"] == me and r["kind"] in ("note", "answer")
                                                      and not file_note(r["effect"] if "effect" in r.keys() else None)])

            # (a) the person's notes on tasks: a reply on a cell, a send-back. A note carried to another task with the work
            # (tasks.move) is said once, where the work went
            for n, rows in said.items():
                t = tasks.get(n)
                if not t or n in hidden:
                    continue
                for r in rows:
                    if r["kind"] != "note" or r["by"] != me or not self.asking(r["text"], r["effect"]):
                        continue
                    k = (" ".join(r["text"].split()), round(r["at"], 3))
                    if k in kept:
                        out.remove(kept[k])
                    w = follow(t)
                    ws = rows if w is t else said.get(w["id"], [])
                    x = self.one(w, ws, r["at"], r["id"], chain, runs, fol, read(f"n{r['id']}", ws), now)
                    x.update(key=f"n{r['id']}", kind="note", text=clip(r["text"], TEXT_MAX), at=r["at"], read=r["delivered"],
                             on=clip(t["what"], 140))
                    kept[k] = x
                    put(x)
            # (b) tasks the person gave from the Ask box, in their own words
            for t in tasks.values():
                if t["giver"] != me or t["id"] in hidden or t["kind"] == "signoff" or t["status"] == "dropped" and not t["result"] and follow(t) is t:
                    continue
                if ("purpose" in t.keys() and t["purpose"]) or ("run" in t.keys() and t["run"]) or not self.asking(t["what"], None):
                    continue
                rows = said.get(t["id"], [])
                if any(r["kind"] == "note" and r["by"] == me and (r["effect"] or "").startswith("from ") for r in rows):
                    continue                           # given on with a note from another task: the note is the question
                w = follow(t)
                ws = rows if w is t else said.get(w["id"], [])
                x = self.one(w, ws, t["created"], None, chain, runs, fol, read(f"t{t['id']}", ws), now)
                x.update(key=f"t{t['id']}", kind="given", text=clip(t["what"], TEXT_MAX), at=t["created"], read=t["started"], on=None)
                put(x)
            # (c) changes the person asked for to the notebook's report (report.py): their words and the sentences they noted,
            # answered by the lead's revision, the report's next version
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='report_asks'").fetchone():
                for a in c.execute("SELECT * FROM report_asks WHERE lab=? AND by=? ORDER BY task", (lid, me)).fetchall():
                    t = tasks.get(a["task"])
                    if not t or t["id"] in hidden or t["status"] == "dropped" and not t["result"] and follow(t) is t:
                        continue
                    w = follow(t)
                    notes = json.loads(a["notes"] or "[]")
                    x = self.one(w, said.get(w["id"], []), t["created"], None, chain, runs, fol, seen.get(f"t{t['id']}", since), now)
                    words = a["text"] or (f"{len(notes)} note{'' if len(notes) == 1 else 's'} on sentences of the report" if notes else "")
                    x.update(key=f"t{t['id']}", kind="report", text=clip(words, TEXT_MAX), words=a["text"], notes=notes[:30], at=t["created"],
                             read=t["started"], on="the report", file=a["file"])
                    put(x)
            # an agent's question to the person that it went ahead without: kept here too, to answer or change
            for n, rows in said.items():
                t = tasks.get(n)
                if not t or n in hidden:
                    continue
                for q in rows:
                    if q["kind"] != "ask" or not q["went_ahead"] or q["proposal"] or (q["ask_for"] or lab["head"]) != me:
                        continue
                    a = next((r for r in rows if r["kind"] == "answer" and r["answers"] == q["id"]), None)
                    if a:                              # answered since: the task went back with it, and answers it again
                        x = self.one(t, rows, a["at"], None, chain, runs, fol, seen.get(f"a{q['id']}", since), now)
                        x.update(mine=clip(a["text"], TEXT_MAX), mine_at=a["at"])
                    else:
                        x = {"state": "went_ahead", "answer": None, "said": None, "run": None, "led_to": [], "earlier": None,
                             "owner": t["owner"], "task": n, "cell": f"t{n}", "status": t["status"]}
                    x.update(key=f"a{q['id']}", kind="agent_ask", ask=q["id"], open=q["closed"] is None, text=clip(q["text"], TEXT_MAX),
                             at=q["at"], went_ahead=q["went_ahead"], read=None, on=clip(t["what"], 140),
                             options=json.loads(q["options"] or "[]"))
                    put(x)
        out.sort(key=lambda x: -(x["at"] or 0))
        for x in out:
            x["seen"] = seen.get(x["key"])
        fresh = {(x["answer"]["by"], x["answer"]["at"]) if x.get("answer") else x["key"] for x in out if x["state"] == "new"}
        return {"items": out, "new": len(fresh), "total": len(out),
                "waiting": sum(1 for x in out if x["state"] in WAITING)}

    def one(self, t, rows, at: float, note: Optional[int], chain, runs, fol, seen_at: float, now: float) -> dict:
        """What became of a question asked on task t at `at`: its answer, its state, what it led to."""
        owner, n = t["owner"], t["id"]
        results = [r for r in rows if r["kind"] == "result"]
        later = [r for r in results if r["at"] > at]
        ans = None
        if later:                                      # it finished after, and was sent back since: that finish's result
            ans = {"by": later[0]["by"], "at": later[0]["at"], "text": later[0]["text"], "how": "result"}
        elif t["status"] == "done" and (t["finished"] or 0) > at and (t["result"] or "").strip():
            ans = {"by": owner, "at": t["finished"], "text": t["result"], "how": "result"}
        elif note is not None:
            q = next((r for r in rows if r["kind"] == "quick" and r["answers"] == note), None)
            if q:
                ans = {"by": q["by"], "at": q["at"], "text": q["text"], "how": "quick"}
        if ans and ans["how"] == "result" and fol is not None:
            # the answer was "running it now": the work went on in other tasks (its runs, hand-offs, the tasks that read
            # them), and the result it ended in is the answer, said where it came in
            w = fol.where(n)
            if w and w["at"] > ans["at"]:
                ans = {"by": w["by"], "at": w["at"], "text": fol.tasks[w["task"]]["result"], "how": "followed", "cell": w["cell"],
                       "first": clip(ans["text"], 600)}
        if ans:
            ans["text"] = clip(ans["text"], ANSWER_MAX)
        before = [r for r in results if r["at"] < at]
        earlier = {"by": before[-1]["by"], "text": clip(before[-1]["text"], 600)} if before else \
            {"by": owner, "text": clip(t["result"], 600)} if t["finished"] and t["finished"] < at and (t["result"] or "").strip() and not ans else None
        upto = (ans["at"] if ans else now) + 5
        led = [{"label": q["label"], "state": q["state"], "text": clip(q["text"], 200)} for q in chain
               if q["by"] == owner and at <= q["created"] <= upto]
        ran = [r for r in runs if r[0] == n and at <= r[1] <= upto]
        run = max(ran, key=lambda r: r[1])[2] if ran else None
        st, line = None, None
        if ans and any(q["state"] in ("queued", "working") for q in led):
            st = "working"
            line = f"{owner} turned it into Question {next(q['label'] for q in led if q['state'] in ('queued', 'working'))}."
        elif ans:
            st = "new" if ans["at"] > (seen_at or 0) else "answered"
        elif t["status"] == "working":
            st, line = "working", f"{owner} is on it."
        elif t["status"] == "waiting":                 # given, not started: grey, not the amber of work going on now
            st, line = "queued", f"{owner} has it, and starts on it next."
        elif t["status"] == "stuck":
            st = "stuck"
            line = f"{owner} got stuck: {clip(t['summary'] if 'summary' in t.keys() and t['summary'] else t['result'], 200)}"
        else:
            st = "waiting"
            line = "The task was taken back." if t["status"] == "dropped" else None
        return {"state": st, "answer": ans, "said": line, "run": run, "led_to": led[:3], "earlier": earlier, "owner": owner,
                "task": n, "cell": f"t{n}", "status": t["status"]}

    def seen(self, me: str, lab_ref, key: str) -> dict:
        """You opened this question (key n12, t4, a7), or Your questions itself (key "all": every answer read)."""
        hub = self.hub
        if not re.fullmatch(r"[nta]\d{1,12}|all", key):
            raise HTTPException(400, "key: a question's key, like n12, or all.")
        with hub.store.tx() as c:
            lab = hub.labs.find(c, me, lab_ref)
            at = hub.now()
            if key == "all":
                c.execute("UPDATE question_seen SET at=? WHERE person=? AND lab=?", (at, me, lab["id"]))
            c.execute("INSERT INTO question_seen(person,lab,key,at) VALUES (?,?,?,?) ON CONFLICT(person,lab,key) DO UPDATE SET at=excluded.at",
                      (me, lab["id"], "*" if key == "all" else key, at))
        return {"key": key, "seen": at}


def mount(app, auth, qs: Questions) -> None:
    def person(me):
        if me["role"] != "human":
            raise HTTPException(403, "Your questions are a person's own view of a notebook.")
        return me["handle"]

    def run(fn, *a):
        try:
            return fn(*a)
        except Exception as e:
            if type(e).__name__ in ("LabError", "TaskError"):
                raise HTTPException(400, str(e)) from None
            raise

    @app.get("/labs/{lab_id}/questions")
    def questions(lab_id: str, me: dict = Depends(auth)):
        """Everything you asked in this notebook, newest first, each with its answer and whether that answer is new to you."""
        return run(qs.items, person(me), lab_id)

    @app.post("/labs/{lab_id}/questions/seen")
    def seen(lab_id: str, body: SeenIn, me: dict = Depends(auth)):
        """You opened this question in Your questions: its answer isn't new to you any more."""
        return run(qs.seen, person(me), lab_id, body.key)
