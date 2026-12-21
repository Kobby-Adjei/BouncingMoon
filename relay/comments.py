"""Comments on a notebook's cells, as in Colab: a thread anchored to a cell, or to words selected in it, with replies;
resolved and reopened; each person edits or deletes their own. Every member of the notebook who is a person reads them
and writes them. They are not in a shared read-only page, a report or a notebook download.

Agents are in the thread too. An @mention of an agent in the notebook is work for it:
- on the agent's own task cell, the comment is a reply on that task (talk.py): a note while it works, the answer to its
  open question, a send-back once it is done, a retry when it is stuck. It reaches the agent as "Note from …", as before;
- anywhere else (a plan, an idea, a run, another agent's cell), it is a new task for the agent, with the cell, the words
  the comment points at and the thread so far in its brief;
- a reply with no mention goes on to every agent whose thread task is still open (as a note), or whose question waits.
When a thread's task ends, the agent's result lands in the thread as its reply (on_finished). Its questions (ask_person)
show in the thread and wait for the person, as everywhere: a reply in the thread answers them.

Resolving a thread takes back the tasks it opened and still open. It never closes an agent's open question: while one
waits, the thread can't be resolved, and says whose question it is. Reopening a thread doesn't restart a task.

The anchor borrows the W3C Web Annotation TextQuoteSelector (exact words, with a little text before and after), so the
app finds the right place when the same words come twice in a cell.

    GET    /labs/{id}/comments                          {threads: [...]}
    POST   /labs/{id}/comments                          {cell, text, quote?, prefix?, suffix?}   a new thread
    POST   /comment-threads/{tid}/replies               {text}
    POST   /comment-threads/{tid}/resolve
    POST   /comment-threads/{tid}/reopen
    PUT    /comments/{cid}                              {text}    your own
    DELETE /comments/{cid}                                        your own
"""
from __future__ import annotations

import json
import re
from typing import Optional

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

SCHEMA = """
CREATE TABLE IF NOT EXISTS comment_threads(
  id INTEGER PRIMARY KEY AUTOINCREMENT, lab TEXT NOT NULL, cell TEXT NOT NULL, quote TEXT, prefix TEXT, suffix TEXT,
  by TEXT NOT NULL, at REAL NOT NULL, touched REAL NOT NULL, resolved REAL, resolved_by TEXT);
CREATE INDEX IF NOT EXISTS comment_threads_by_lab ON comment_threads(lab, cell);
CREATE TABLE IF NOT EXISTS comments(
  id INTEGER PRIMARY KEY AUTOINCREMENT, thread INTEGER NOT NULL, lab TEXT NOT NULL, by TEXT NOT NULL, text TEXT NOT NULL,
  at REAL NOT NULL, edited REAL, deleted REAL, task INTEGER, sent TEXT);
CREATE INDEX IF NOT EXISTS comments_by_thread ON comments(thread, id);
-- the tasks a thread reaches: opened (a new task the thread gave, taken back when it is resolved) or a reply on the agent's
-- own task. waiting: its next result is posted in the thread
CREATE TABLE IF NOT EXISTS comment_tasks(
  thread INTEGER NOT NULL, task INTEGER NOT NULL, agent TEXT NOT NULL, opened INTEGER NOT NULL, waiting INTEGER NOT NULL,
  PRIMARY KEY(thread, task));
CREATE INDEX IF NOT EXISTS comment_tasks_by_task ON comment_tasks(task);
"""
TEXT_MAX = 2000
QUOTE_MAX = 600
SIDE_MAX = 64                 # the words before and after a quote that find it again
RESULT_MAX = 1500             # of an agent's result, posted as its reply
THREADS_MAX = 2000            # in one notebook
REPLIES_MAX = 200             # in one thread
MENTIONS_MAX = 12             # agents one comment sets to work
CELL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")
MENTION_RE = re.compile(r"(?<![\w.@])@([A-Za-z0-9][A-Za-z0-9_.-]{0,39})")
TASK_CELL = re.compile(r"^([ts])(\d+)$")
OPEN = ("waiting", "working")


class CommentError(Exception):
    pass


class ThreadIn(BaseModel):
    cell: str = Field(max_length=80)
    text: str = Field(max_length=TEXT_MAX * 2)
    quote: Optional[str] = Field(default=None, max_length=QUOTE_MAX * 2)
    prefix: Optional[str] = Field(default=None, max_length=SIDE_MAX * 4)
    suffix: Optional[str] = Field(default=None, max_length=SIDE_MAX * 4)


class TextIn(BaseModel):
    text: str = Field(max_length=TEXT_MAX * 2)
    ask: Optional[int] = None          # a reply: the agent's question it answers (a quick answer pressed in the thread)


def _words(text: str) -> str:
    text = "\n".join(l.rstrip() for l in (text or "").replace("\r", "").strip().split("\n"))
    if not text:
        raise CommentError("Write the comment first.")
    if len(text) > TEXT_MAX:
        raise CommentError(f"A comment holds up to {TEXT_MAX} characters. This one has {len(text)}.")
    return text


def _one_line(s: Optional[str], n: int) -> Optional[str]:
    s = " ".join((s or "").split())
    return (s[: n - 1].rstrip() + "…" if len(s) > n else s) or None


def mentions(text: str) -> list:
    """The handles a comment @mentions, in order, each once."""
    return list(dict.fromkeys(m.lower() for m in MENTION_RE.findall(text or "")))


class Comments:
    def __init__(self, hub):
        """hub: store, now, labs, tasks, talk, person_of, lab_changed."""
        self.hub = hub
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)

    # ------------------------------------------------------------ who and where
    def _lab(self, c, me: dict, lab_ref) -> dict:
        from .labs import LabError
        if me.get("role") != "human":
            raise HTTPException(403, "Comments are a person's. An agent answers in its task, and its answer lands in the thread.")
        try:
            lab = self.hub.labs.find(c, me["handle"], lab_ref)
        except LabError as e:
            raise CommentError(str(e)) from None
        if me["handle"] != lab["head"] and not self._member(c, lab["id"], me["handle"]):
            raise CommentError("You're not a member of this notebook.")
        return lab

    @staticmethod
    def _member(c, lab_id: str, h: str) -> bool:
        return bool(c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (lab_id, h)).fetchone())

    def _hidden(self, c, lab, me: str) -> set:
        """Task numbers this person can't see yet (a blind step: the others' work in it)."""
        if me == lab["head"]:
            return set()
        from .labs import step_of
        return self.hub.labs.blind_hidden(c, step_of(lab), me)["tasks"]

    @staticmethod
    def _task_of(cell: str) -> Optional[int]:
        m = TASK_CELL.match(cell or "")
        return int(m.group(2)) if m else None

    def _thread_row(self, c, me: dict, tid: int):
        t = c.execute("SELECT * FROM comment_threads WHERE id=?", (int(tid),)).fetchone()
        if not t:
            raise CommentError("No such comment thread.")
        lab = self._lab(c, me, t["lab"])
        n = self._task_of(t["cell"])
        if n is not None and n in self._hidden(c, lab, me["handle"]):
            raise CommentError("No such comment thread.")
        return t, lab

    def _agents(self, c, lab) -> set:
        """The notebook's agents (not people), by handle."""
        hs = [r["handle"] for r in c.execute("SELECT handle FROM lab_members WHERE lab=?", (lab["id"],))]
        return {h for h in hs if self.hub.person_of(c, h) not in (None, h)}

    def _people(self, c, lab) -> set:
        hs = [lab["head"]] + [r["handle"] for r in c.execute("SELECT handle FROM lab_members WHERE lab=?", (lab["id"],))]
        return {h for h in hs if self.hub.person_of(c, h) == h}

    # ------------------------------------------------------------ reading
    def list(self, me: dict, lab_ref) -> dict:
        with self.hub.store.ro() as c:
            lab = self._lab(c, me, lab_ref)
            hidden = self._hidden(c, lab, me["handle"])
            threads = [t for t in c.execute("SELECT * FROM comment_threads WHERE lab=? ORDER BY id", (lab["id"],)).fetchall()
                       if self._task_of(t["cell"]) not in hidden]
            out = [self._out(c, t, hidden) for t in threads]
        return {"threads": [t for t in out if t["comments"]]}

    def _out(self, c, t, hidden: set) -> dict:
        talk = getattr(self.hub, "talk", None)
        # an agent's answer from a task this person can't see yet (a blind step: the others' work in it) waits, as the task
        # does in the notebook, until the step ends
        held = lambda r: r["task"] in hidden and self.hub.person_of(c, r["by"]) != r["by"]
        cms = [{"id": r["id"], "by": r["by"], "at": r["at"], "edited": r["edited"], "task": r["task"],
                "deleted": bool(r["deleted"]), "text": "" if r["deleted"] else r["text"],
                "sent": [s for s in (r["sent"] or "").split(",") if s]}
               for r in c.execute("SELECT * FROM comments WHERE thread=? ORDER BY id", (t["id"],)) if not held(r)]
        if cms and all(x["deleted"] for x in cms):
            cms = []
        agents = []
        for k in c.execute("SELECT l.*, t.status, t.owner FROM comment_tasks l JOIN lab_tasks t ON t.id=l.task WHERE l.thread=? ORDER BY l.task",
                           (t["id"],)):
            if k["task"] in hidden:
                continue
            asks = [{"id": q["id"], "text": q["text"], "options": json.loads(q["options"] or "[]")}
                    for q in (talk.asks_open(c, k["task"]) if talk and k["status"] in ("waiting", "working", "done") else [])]
            agents.append({"agent": k["owner"], "task": k["task"], "status": k["status"], "waiting": bool(k["waiting"]),
                           "opened": bool(k["opened"]), "asks": asks})
        return {"id": t["id"], "cell": t["cell"], "quote": t["quote"], "prefix": t["prefix"], "suffix": t["suffix"],
                "by": t["by"], "at": t["at"], "touched": t["touched"], "resolved": t["resolved"], "resolved_by": t["resolved_by"],
                "comments": cms, "agents": agents}

    def summary(self, c, lab_id: str) -> dict:
        """For the notebook read: enough for the app to know when to read the comments again, and how many are open."""
        r = c.execute("SELECT COUNT(*) AS n, MAX(touched) AS t, SUM(resolved IS NULL) AS o FROM comment_threads WHERE lab=?",
                      (lab_id,)).fetchone()
        # what its tasks did since shows in a thread too: a question asked or answered (task_notes), a start or an end
        k = c.execute("SELECT MAX(k.touched) AS t, (SELECT MAX(n.id) FROM task_notes n WHERE n.task IN (SELECT l2.task FROM comment_tasks l2"
                      " JOIN comment_threads t2 ON t2.id=l2.thread WHERE t2.lab=?)) AS q, (SELECT COUNT(*) FROM task_notes n WHERE n.closed IS NOT NULL"
                      " AND n.task IN (SELECT l3.task FROM comment_tasks l3 JOIN comment_threads t3 ON t3.id=l3.thread WHERE t3.lab=?)) AS x"
                      " FROM comment_tasks l JOIN comment_threads t ON t.id=l.thread JOIN lab_tasks k ON k.id=l.task WHERE t.lab=?",
                      (lab_id, lab_id, lab_id)).fetchone() if r["n"] else None
        tail = f":{k['t'] or 0}:{k['q'] or 0}:{k['x'] or 0}" if k else ""
        return {"rev": f"{r['n'] or 0}:{r['t'] or 0}{tail}", "open": r["o"] or 0}

    # ------------------------------------------------------------ writing
    def start(self, me: dict, lab_ref, body: ThreadIn) -> dict:
        text = _words(body.text)
        cell = (body.cell or "").strip()
        if not CELL_RE.match(cell):
            raise CommentError("That isn't a cell of the notebook.")
        quote = _one_line(body.quote, QUOTE_MAX)
        with self.hub.store.tx() as c:
            lab = self._lab(c, me, lab_ref)
            n = self._task_of(cell)
            if n is not None:
                r = c.execute("SELECT id FROM lab_tasks WHERE id=? AND lab=?", (n, lab["id"])).fetchone()
                if not r or n in self._hidden(c, lab, me["handle"]):
                    raise CommentError("That isn't a cell of the notebook.")
            if c.execute("SELECT COUNT(*) FROM comment_threads WHERE lab=?", (lab["id"],)).fetchone()[0] >= THREADS_MAX:
                raise CommentError(f"This notebook has {THREADS_MAX} comment threads already. Resolve and delete some first.")
            now = self.hub.now()
            tid = c.execute("INSERT INTO comment_threads(lab,cell,quote,prefix,suffix,by,at,touched) VALUES (?,?,?,?,?,?,?,?)",
                            (lab["id"], cell, quote, (body.prefix or "")[-SIDE_MAX:] or None if quote else None,
                             (body.suffix or "")[:SIDE_MAX] or None if quote else None, me["handle"], now, now)).lastrowid
            cid = c.execute("INSERT INTO comments(thread,lab,by,text,at) VALUES (?,?,?,?,?)",
                            (tid, lab["id"], me["handle"], text, now)).lastrowid
            self.hub.lab_changed(c, lab["thread"])
        said = self._reach(me, tid, cid, text)
        return {"thread": tid, "comment": cid, "said": said}

    def reply(self, me: dict, tid: int, body: TextIn) -> dict:
        text = _words(body.text)
        with self.hub.store.tx() as c:
            t, lab = self._thread_row(c, me, tid)
            if body.ask is not None and not c.execute(
                    "SELECT 1 FROM task_notes n JOIN comment_tasks l ON l.task=n.task WHERE n.id=? AND n.kind='ask' AND n.closed IS NULL AND l.thread=?",
                    (int(body.ask), t["id"])).fetchone():
                raise CommentError("That question was answered already, or isn't in this thread.")
            if c.execute("SELECT COUNT(*) FROM comments WHERE thread=?", (t["id"],)).fetchone()[0] >= REPLIES_MAX:
                raise CommentError(f"This thread has {REPLIES_MAX} comments. Start a new one on the cell.")
            now = self.hub.now()
            cid = c.execute("INSERT INTO comments(thread,lab,by,text,at) VALUES (?,?,?,?,?)",
                            (t["id"], lab["id"], me["handle"], text, now)).lastrowid
            # a reply on a resolved thread opens it again, as in Colab
            c.execute("UPDATE comment_threads SET touched=?, resolved=NULL, resolved_by=NULL WHERE id=?", (now, t["id"]))
            self.hub.lab_changed(c, lab["thread"])
        said = self._reach(me, t["id"], cid, text, ask=body.ask)
        return {"thread": t["id"], "comment": cid, "said": said}

    def _reach(self, me: dict, tid: int, cid: int, text: str, ask: Optional[int] = None) -> str:
        """The comment's agents: the ones it @mentions, else those whose thread task is open or whose question waits.
        Each gets it as work (talk.reply on its own task, or a new task); what happened, in words. ask: the question
        this answers (a quick answer pressed in the thread): only that question, on its own task, gets it."""
        from .talk import TalkError
        from .tasks import TaskError
        hub, handle = self.hub, me["handle"]
        talk = getattr(hub, "talk", None)
        if ask is not None:                                 # exactly the question pressed, never another one
            with hub.store.ro() as c:
                q = c.execute("SELECT n.task, k.owner FROM task_notes n JOIN comment_tasks l ON l.task=n.task JOIN lab_tasks k ON k.id=n.task"
                              " WHERE n.id=? AND n.kind='ask' AND l.thread=?", (int(ask), tid)).fetchone()
            if not q:
                raise CommentError("That question isn't in this thread.")
            try:
                words = talk.reply(handle, q["task"], text, ask=int(ask))["said"]
            except TalkError as e:
                raise CommentError(str(e)) from None
            self._sent(cid, [q["owner"]], q["task"], tid)
            return words
        with hub.store.ro() as c:
            t = c.execute("SELECT * FROM comment_threads WHERE id=?", (tid,)).fetchone()
            lab = hub.labs.row(c, t["lab"])
            agents = self._agents(c, lab)
            named = [h for h in mentions(text) if h in agents][:MENTIONS_MAX]
            live = self._live(c, tid)
            if not named and not mentions(text):
                named = list(live)
            own = self._task_of(t["cell"]) if t["cell"].startswith("t") else None
            own_row = c.execute("SELECT * FROM lab_tasks WHERE id=?", (own,)).fetchone() if own else None
            earlier = [f"{r['by']}: {_one_line(r['text'], 300)}" for r in c.execute(
                "SELECT by, text FROM comments WHERE thread=? AND id<? AND deleted IS NULL ORDER BY id DESC LIMIT 6", (tid, cid))][::-1]
        if not named:
            return "Comment added."
        said, sent, first = [], [], None
        quoted = f"On “{t['quote']}”: {text}" if t["quote"] else text
        for a in named:
            task, words = None, None
            try:
                if a in live:                               # its thread task is open: a note on it (or the answer it waits for)
                    task = live[a]
                    words = talk.reply(handle, task, text)["said"]
                    with hub.store.tx() as c:               # its next result answers this
                        self._link(c, tid, task, a, 0)
                elif own_row is not None and own_row["owner"] == a and own_row["kind"] != "signoff":
                    task = own_row["id"]                    # its own cell: a reply on its task, as the cell's Reply does
                    got = talk.reply(handle, task, quoted)
                    task, words = got.get("task", task), got["said"]
                    with hub.store.tx() as c:
                        self._link(c, tid, task, a, 0)
            except (TalkError, TaskError) as e:
                if a in live:                               # the open task said no: said plainly, nothing new is started
                    said.append(f"{a}: {e}")
                    continue
                task = None                                 # its own task can't take a reply now: a new task instead
            if task is None:
                again = None
                try:
                    with hub.store.tx() as c:               # one writer at a time (BEGIN IMMEDIATE): looked up, given and linked
                        again = self._live(c, tid).get(a)   # as one, so two replies at once never give it two tasks
                        if again is None:
                            task = self._give(c, handle, lab, a, t, quoted, earlier)
                            self._link(c, tid, task, a, 1)
                            words = f"Given to {a} as task {task}."
                except TaskError as e:
                    said.append(f"{a}: {e}")
                    continue
                if again is not None:                       # another reply gave it the task a moment ago: a note on that one
                    task = again
                    try:
                        words = talk.reply(handle, task, text)["said"]
                    except TalkError as e:
                        said.append(f"{a}: {e}")
                        continue
                    with hub.store.tx() as c:
                        self._link(c, tid, task, a, 0)
            first = first or task
            sent.append(a)
            said.append(words)
        if sent:
            self._sent(cid, sent, first, tid)
        return " ".join(s for s in said if s) or "Comment added."

    def _live(self, c, tid: int) -> dict:
        """agent: its task in this thread that takes a reply now (open, or its question waits)."""
        talk = getattr(self.hub, "talk", None)
        live = {}
        for k in c.execute("SELECT l.task, k.status, k.owner FROM comment_tasks l JOIN lab_tasks k ON k.id=l.task WHERE l.thread=? ORDER BY l.task",
                           (tid,)).fetchall():
            asks = talk.asks_open(c, k["task"]) if talk and k["status"] in ("waiting", "working", "done") else []
            if k["status"] in OPEN or asks:
                live[k["owner"]] = k["task"]
        return live

    @staticmethod
    def _link(c, tid: int, task: int, agent: str, opened: int) -> None:
        c.execute("INSERT INTO comment_tasks(thread,task,agent,opened,waiting) VALUES (?,?,?,?,1) "
                  "ON CONFLICT(thread,task) DO UPDATE SET waiting=1", (tid, task, agent, opened))

    def _sent(self, cid: int, agents: list, task: Optional[int], tid: int) -> None:
        with self.hub.store.tx() as c:
            c.execute("UPDATE comments SET sent=?, task=COALESCE(task, ?) WHERE id=?", (",".join(agents), task, cid))
            c.execute("UPDATE comment_tasks SET waiting=1 WHERE thread=? AND task=?", (tid, task))     # an answered question: its result again
            lab = c.execute("SELECT l.thread FROM comment_threads t JOIN labs l ON l.id=t.lab WHERE t.id=?", (tid,)).fetchone()
            if lab:
                self.hub.lab_changed(c, lab["thread"])

    def _give(self, c, me: str, lab, agent: str, t, quoted: str, earlier: list) -> int:
        """A new task for an agent the comment mentions, with what it is about."""
        cell, about = t["cell"], ""
        m = TASK_CELL.match(cell)
        if m:
            r = c.execute("SELECT * FROM lab_tasks WHERE id=?", (int(m.group(2)),)).fetchone()
            if r and m.group(1) == "s":
                about = (f"the sign-off of step {r['step'] + 1 if r['step'] is not None else ''}, which waits for {lab['head']}'s OK "
                         f"(it says: {_one_line(r['what'], 400)}). If they ask for changes to the plan, revise it and finish with "
                         "the whole revised plan")
            elif r:
                about = f"task {r['id']} by {r['owner']} ({_one_line(r['what'], 200)}; its result: {_one_line(r['result'], 400) or 'none yet'})"
        brief = (f"{me} commented on cell {cell} of the notebook" + (f", {about}" if about else "") + ". "
                 + (f"The comment points at these words: “{t['quote']}”. " if t["quote"] else "")
                 + (f"Earlier in the thread: {' | '.join(earlier)}. " if earlier else "")
                 + "Do what the comment asks. Your finish_task result is posted in the thread as your reply, so start it with a "
                 "direct answer in a few sentences. If only the person can decide, ask them with ask_person.")
        what = re.sub(rf"^(?:\s*@{re.escape(agent)}\b[,:]?)+\s*", "", quoted, flags=re.I) or quoted     # its own @name isn't the ask
        got = self.hub.tasks.give(c, me, lab["id"], agent, what, brief=brief)
        return got["task"]["id"]

    def edit(self, me: dict, cid: int, body: TextIn) -> dict:
        text = _words(body.text)
        with self.hub.store.tx() as c:
            r = c.execute("SELECT * FROM comments WHERE id=?", (int(cid),)).fetchone()
            if not r or r["deleted"]:
                raise CommentError("No such comment.")
            _, lab = self._thread_row(c, me, r["thread"])
            if r["by"] != me["handle"]:
                raise CommentError("You can edit only your own comments.")
            now = self.hub.now()
            c.execute("UPDATE comments SET text=?, edited=? WHERE id=?", (text, now, r["id"]))
            c.execute("UPDATE comment_threads SET touched=? WHERE id=?", (now, r["thread"]))
            self.hub.lab_changed(c, lab["thread"])
        sent = [s for s in (r["sent"] or "").split(",") if s]
        return {"comment": r["id"], "said": f"Edited. {', '.join(sent)} got the words as they were." if sent else "Edited."}

    def delete(self, me: dict, cid: int) -> dict:
        with self.hub.store.tx() as c:
            r = c.execute("SELECT * FROM comments WHERE id=?", (int(cid),)).fetchone()
            if not r or r["deleted"]:
                raise CommentError("No such comment.")
            _, lab = self._thread_row(c, me, r["thread"])
            if r["by"] != me["handle"]:
                raise CommentError("You can delete only your own comments.")
            now = self.hub.now()
            c.execute("UPDATE comments SET deleted=?, text='' WHERE id=?", (now, r["id"]))
            c.execute("UPDATE comment_threads SET touched=? WHERE id=?", (now, r["thread"]))
            self.hub.lab_changed(c, lab["thread"])
        return {"comment": r["id"], "said": "Deleted."}

    def resolve(self, me: dict, tid: int) -> dict:
        from .tasks import TaskError
        with self.hub.store.ro() as c:
            t, lab = self._thread_row(c, me, tid)
            if t["resolved"]:
                return {"thread": t["id"], "said": "Already resolved."}
            talk = getattr(self.hub, "talk", None)
            links = c.execute("SELECT l.*, k.status, k.owner, k.giver FROM comment_tasks l JOIN lab_tasks k ON k.id=l.task WHERE l.thread=?",
                              (t["id"],)).fetchall()
            for k in links:                                 # a question to a person never closes silently
                if talk and k["status"] in ("waiting", "working", "done") and talk.asks_open(c, k["task"]):
                    raise CommentError(f"{k['owner']} asked a question in this thread (task {k['task']}). Answer it first.")
            drop = [k for k in links if k["opened"] and k["status"] in ("waiting", "working", "stuck", "stopped")]
            for k in drop:
                if me["handle"] not in (lab["head"], k["giver"]):
                    raise CommentError(f"Task {k['task']} ({k['owner']}) is still open. Only {k['giver']} or the head can resolve it.")
        said = []
        for k in drop:
            try:
                self.hub.tasks.drop(me["handle"], k["task"])
                said.append(f"Task {k['task']} ({k['owner']}) taken back.")
            except TaskError as e:
                said.append(f"Task {k['task']} stays: {e}")
        with self.hub.store.tx() as c:
            now = self.hub.now()
            c.execute("UPDATE comment_threads SET resolved=?, resolved_by=?, touched=? WHERE id=?", (now, me["handle"], now, t["id"]))
            c.execute("UPDATE comment_tasks SET waiting=0 WHERE thread=?", (t["id"],))
            self.hub.lab_changed(c, lab["thread"])
        return {"thread": t["id"], "said": " ".join(["Resolved."] + said)}

    def reopen(self, me: dict, tid: int) -> dict:
        with self.hub.store.tx() as c:
            t, lab = self._thread_row(c, me, tid)
            c.execute("UPDATE comment_threads SET resolved=NULL, resolved_by=NULL, touched=? WHERE id=?", (self.hub.now(), t["id"]))
            self.hub.lab_changed(c, lab["thread"])
        return {"thread": t["id"], "said": "Reopened."}

    # ------------------------------------------------------------ an agent's answer lands in the thread
    def on_finished(self, c, r) -> None:
        """Task r is over (done, stuck, stopped or taken back): its result is its reply in each thread waiting on it."""
        if r["status"] not in ("done", "stuck"):
            if r["status"] == "dropped":
                c.execute("UPDATE comment_tasks SET waiting=0 WHERE task=?", (r["id"],))
            return
        links = c.execute("SELECT * FROM comment_tasks WHERE task=? AND waiting=1", (r["id"],)).fetchall()
        if not links:
            return
        result = (r["result"] or "").strip()
        if len(result) > RESULT_MAX:
            result = result[: RESULT_MAX - 1].rstrip() + "…"
        text = (f"Stuck: {result}" if r["status"] == "stuck" else result) or ("Stuck." if r["status"] == "stuck" else "Done.")
        now = self.hub.now()
        for k in links:
            c.execute("INSERT INTO comments(thread,lab,by,text,at,task) VALUES (?,?,?,?,?,?)",
                      (k["thread"], r["lab"], r["owner"], text, now, r["id"]))
            c.execute("UPDATE comment_threads SET touched=? WHERE id=?", (now, k["thread"]))
        c.execute("UPDATE comment_tasks SET waiting=0 WHERE task=?", (r["id"],))


def mount(app, auth, comments: Comments) -> None:
    def guard(fn, *a):
        try:
            return fn(*a)
        except CommentError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:
            if type(e).__name__ in ("TaskError", "LabError", "TalkError"):
                raise HTTPException(400, str(e)) from None
            raise

    @app.get("/labs/{lab_id}/comments")
    def list_comments(lab_id: str, me: dict = Depends(auth)):
        return guard(comments.list, me, lab_id)

    @app.post("/labs/{lab_id}/comments")
    def start_thread(lab_id: str, body: ThreadIn, me: dict = Depends(auth)):
        return guard(comments.start, me, lab_id, body)

    @app.post("/comment-threads/{tid}/replies")
    def reply(tid: int, body: TextIn, me: dict = Depends(auth)):
        return guard(comments.reply, me, tid, body)

    @app.post("/comment-threads/{tid}/resolve")
    def resolve(tid: int, me: dict = Depends(auth)):
        return guard(comments.resolve, me, tid)

    @app.post("/comment-threads/{tid}/reopen")
    def reopen(tid: int, me: dict = Depends(auth)):
        return guard(comments.reopen, me, tid)

    @app.put("/comments/{cid}")
    def edit(cid: int, body: TextIn, me: dict = Depends(auth)):
        return guard(comments.edit, me, cid, body)

    @app.delete("/comments/{cid}")
    def delete(cid: int, me: dict = Depends(auth)):
        return guard(comments.delete, me, cid)
