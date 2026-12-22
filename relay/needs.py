"""What needs a person, and a tap on the shoulder when something does.

Only things a person has to do or decide, and only for the people it is about:
- approval  a run waits for their OK (they are who may approve it: the lab's `approval` problem names them)
- limit     a notebook they head reached its AI budget or its cloud time (the `budget` and `cloud_limit` problems)
- task      a task given to them, a sign-off included
- question  an agent asks them something on its task (talk.py: the giver, if they can see it, else the head)
- stuck     a task they gave (they, or an agent of theirs) is stuck (the `stuck` problem)
- verdict   an idea's verdict is in: holds, failed, not settled (in a notebook they head, or for an idea they proposed)
- disagree  a second opinion says the work doesn't hold, or only partly (for the head and the work's author)
- night     a night finished, with its summary (the head; off unless they turn it on)
- spend     a notebook on autopilot has spent half, then 90%, of its AI budget (the head)

Each is read from what the hub already keeps (labs.py's problems, the lab's tasks, hypotheses and nights), as the person
sees it: their labs only, and in a blind step nothing of the others' work (labs.blind_hidden). Before anything is sent,
the notebook is read as that person reads it, and a cell they can't see is never named.

Never for agents. Never for what the person just did themselves. The same thing again within COLLAPSE seconds is one
notification; at most PER_HOUR an hour reach a person; their own choice of kinds and quiet hours is kept. What isn't
sent still counts in the app (the tab's title, the icon's dot): the app is where it is acted on.
"""
import json
import logging
import threading
import time
from typing import Optional

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from .hypotheses import not_tested

log = logging.getLogger("relay.needs")

KINDS = ("approval", "limit", "question", "task", "stuck", "verdict", "disagree", "night", "spend", "join", "offer", "note")
SETUP = ("key", "machine", "hub_address", "helper_old")    # problems that are a state with no time of their own
SPEND_AT = (50, 90)       # percent of a notebook's AI budget: on autopilot, its head is told as spending passes each
OFF_UNLESS_ASKED = ("night",)
OPEN = ("approval", "limit", "question", "task", "stuck", "join", "offer", "note")      # what waits for the person to act: the count the app shows
QUIET_AFTER = 3 * 86400  # seconds: a notebook nothing happened in, and its person didn't open, for this long is one they left
VISIT_EVERY = 600         # seconds: a person's visit to a notebook is written no finer than this
LOOK_GAP = 1800           # seconds away from a notebook after which opening it is a new look: Catch me up counts from the last one
COLLAPSE = 600            # seconds: the same thing back within this is the same notification
PER_HOUR = 6              # notifications a person gets in an hour, at most
DEBOUNCE = 2.0            # a burst of changes in a lab is read once, after it settles
SWEEP = 600               # and every lab is read again this often, in case a change was missed
DECIDED = ("survived", "falsified", "inconclusive")
VERDICT = {"survived": "holds", "falsified": "failed", "inconclusive": "isn't settled"}
PLURAL = {"approval": "{n} runs wait for your OK", "question": "{n} questions for you", "task": "{n} tasks for you", "stuck": "{n} tasks you gave are stuck",
          "verdict": "{n} verdicts are in", "disagree": "{n} second opinions disagree", "night": "{n} nights finished",
          "spend": "{n} notebooks passed a share of their budget", "join": "{n} people ask to join", "offer": "{n} offers of compute", "note": "{n} notes for you"}

SCHEMA = """
-- what this person was already told about (or would have been): one row per thing, so it isn't said twice
CREATE TABLE IF NOT EXISTS needs_seen(
  handle TEXT NOT NULL, key TEXT NOT NULL, lab TEXT NOT NULL, at REAL NOT NULL, gone REAL, PRIMARY KEY(handle, key));
CREATE INDEX IF NOT EXISTS needs_seen_by_lab ON needs_seen(lab);
-- each notification that went, for the hourly limit
-- when a person last had a notebook open (the app asks for its needs with here=), so one they left can go quiet;
-- prev: when their look before this one ended (Catch me up: "since you last looked", the same on every device)
CREATE TABLE IF NOT EXISTS lab_visits(handle TEXT NOT NULL, lab TEXT NOT NULL, at REAL NOT NULL, prev REAL, PRIMARY KEY(handle, lab));
CREATE TABLE IF NOT EXISTS needs_pushed(id INTEGER PRIMARY KEY AUTOINCREMENT, handle TEXT NOT NULL, at REAL NOT NULL, kind TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS needs_pushed_by ON needs_pushed(handle, at);
"""


def setup_key(lab: str, q: dict) -> str:
    """One setup problem, the same each read while it lasts (the app builds the same key, relay/web/app.js setupKey)."""
    return f"setup:{lab}:{q['kind']}:{q.get('who') or ''}:{q.get('fix') or ''}"


def gist(text: Optional[str], n: int = 7) -> str:
    w = " ".join((text or "").split()).split(" ")
    return " ".join(w[:n]).rstrip(".,;:!?") + ("…" if len(w) > n else "")


def dollars(v: float) -> str:
    return f"${v:.0f}" if abs(v - round(v)) < 0.005 else f"${v:.2f}"


def chain_line(ch: dict) -> str:
    """The question chain stopped at one of its own limits, in the words Needs you shows (the app says the same,
    relay/web/app.js chainLimitRow). "Paused" was the word for the head's own pause too, so a person read two pauses."""
    h = ch["hours"]
    at = (f"{round(h * 60)}-minute" if h < 1 else f"{h:g}-hour") if ch["kind"] == "time" else dollars(ch["budget"])
    n = ch["waiting"]
    return (f"The question chain stopped at its own {at} {'time' if ch['kind'] == 'time' else 'spending'} limit. "
            f"{n} question{'' if n == 1 else 's'} wait" + ("s" if n == 1 else "") + ".")


# ------------------------------------------------------------ a person's choices
def prefs(c, h: str) -> dict:
    """Which kinds this person wants, and their quiet hours (local hours, from start to end)."""
    r = c.execute("SELECT value FROM prefs WHERE handle=? AND key='notify'", (h,)).fetchone()
    try:
        saved = json.loads(r["value"]) if r and r["value"] else {}
    except ValueError:
        saved = {}
    kinds = {k: k not in OFF_UNLESS_ASKED for k in KINDS}
    for k, v in (saved.get("kinds") or {}).items():
        if k in kinds:
            kinds[k] = bool(v)
    q = saved.get("quiet") or {}
    return {"kinds": kinds, "quiet": {"on": bool(q.get("on")), "start": int(q.get("start", 22)) % 24, "end": int(q.get("end", 7)) % 24}}


def save_prefs(c, h: str, kinds: Optional[dict] = None, quiet: Optional[dict] = None) -> dict:
    now = prefs(c, h)
    if kinds:
        now["kinds"].update({k: bool(v) for k, v in kinds.items() if k in KINDS})
    if quiet:
        now["quiet"].update({k: (bool(v) if k == "on" else int(v) % 24) for k, v in quiet.items() if k in ("on", "start", "end") and v is not None})
    c.execute("INSERT INTO prefs(handle,key,value) VALUES (?,'notify',?) ON CONFLICT(handle,key) DO UPDATE SET value=excluded.value",
              (h, json.dumps(now)))
    return now


def quiet_now(c, h: str, now: float, p: Optional[dict] = None) -> bool:
    """Is it this person's quiet hours? Their local time, from the time zone the app last told the hub (else UTC)."""
    q = (p or prefs(c, h))["quiet"]
    if not q["on"] or q["start"] == q["end"]:
        return False
    tz = c.execute("SELECT value FROM prefs WHERE handle=? AND key='tz'", (h,)).fetchone()
    try:
        off = int(tz["value"]) if tz else 0
    except (TypeError, ValueError):
        off = 0
    hour = int((now + off * 60) % 86400 // 3600)
    return q["start"] <= hour < q["end"] if q["start"] < q["end"] else hour >= q["start"] or hour < q["end"]


class Needs:
    def __init__(self, hub, background: bool = True):
        """hub: store, now, labs, person_of, pusher, parts (what notebook.build reads)."""
        self.hub = hub
        self.background = background
        self.lock = threading.Lock()                 # one read-and-send at a time: the same thing is never sent twice
        self.cv = threading.Condition()
        self.pending: set = set()
        self.started = False
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            if "prev" not in {r["name"] for r in c.execute("PRAGMA table_info(lab_visits)")}:     # a hub from before Catch me up
                c.execute("ALTER TABLE lab_visits ADD COLUMN prev REAL")
            row = c.execute("SELECT value FROM meta WHERE key='needs_since'").fetchone()
            if not row:                              # what happened before this hub could tell anyone stays quiet
                c.execute("INSERT INTO meta(key,value) VALUES ('needs_since', ?)", (str(hub.now()),))
                self.since = hub.now()
            else:
                self.since = float(row["value"])

    # ------------------------------------------------------------ who, and what
    def is_person(self, c, h: Optional[str]) -> bool:
        r = c.execute("SELECT role FROM agents WHERE handle=?", (h,)).fetchone() if h else None
        return bool(r and r["role"] == "human")

    def people_of(self, c, r) -> list:
        """The people a lab can need: its head, its members who are people, and the people its agents work for, each
        only if they can see the lab."""
        who = {r["head"]}
        for m in c.execute("SELECT a.handle, a.role FROM lab_members m JOIN agents a ON a.handle=m.handle WHERE m.lab=?", (r["id"],)):
            who.add(m["handle"] if m["role"] == "human" else self.hub.person_of(c, m["handle"]))
        return sorted(p for p in who if p and self.is_person(c, p) and self.hub.labs.visible(c, p, r))

    def collect(self, c, r, p: str) -> list:
        """Everything in lab `r` that is for person `p` now, as they may see it. Each: {kind, key, lab, cell, fix, at,
        actor, ...what its line needs}. at: since when it has waited, where the hub keeps that (an ask's, a run's, a task's
        own time), else None: open_for then says when the hub first saw it (needs_seen)."""
        hub, labs = self.hub, self.hub.labs
        if "archived" in r.keys() and r["archived"]:
            return []
        has = lambda t: bool(c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone())
        x = labs.out(c, r, p)
        head, now, out = r["head"] == p, hub.now(), []
        agents = {a["handle"]: a for a in c.execute("SELECT * FROM agents")}
        name = lambda h: (agents[h]["display_name"] if h in agents and "display_name" in agents[h].keys() else None) or h
        whose = lambda h: hub.person_of(c, h) if h in agents else None
        it = lambda kind, key, **kw: {"kind": kind, "key": key, "lab": r["id"], "cell": None, "fix": None, "at": None, "actor": None, **kw}
        tasks = {}
        if has("lab_tasks"):
            tasks = {t["id"]: t for t in c.execute("SELECT * FROM lab_tasks WHERE lab=?", (r["id"],))}
        col = lambda t, k: t[k] if t is not None and k in t.keys() else None

        if has("lab_notes") and "to_" in {k["name"] for k in c.execute("PRAGMA table_info(lab_notes)")}:   # notes people left for p
            from .labs import step_of
            inside = head or c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (r["id"], p)).fetchone()
            cl = getattr(labs.hub, "cells", None)
            shown = {n["id"] for n in cl.notes_of(c, step_of(r), p)} if inside and cl else set()
            for n in c.execute("SELECT * FROM lab_notes WHERE lab=? AND to_=? AND seen IS NULL ORDER BY created", (r["id"], p)):
                if n["id"] not in shown:                 # not theirs to see yet (a blind step), or they left the notebook
                    continue
                out.append(it("note", f"note:{n['id']}", cell=n["id"], at=n["created"], actor=n["by"], who=name(n["by"]),
                              text=" ".join(n["text"].split())[:200]))
        for q in x["problems"]:
            if q["kind"] == "approval" and q.get("by") == p:
                e = c.execute("SELECT * FROM experiments WHERE id=?", (q["run"],)).fetchone()
                if e:
                    models = json.loads(e["models"] or "[]") if "models" in e.keys() else []
                    cap = e["model_cap"] if models and "model_cap" in e.keys() else None
                    ids = json.loads(e["model_ids"]) if "model_ids" in e.keys() and e["model_ids"] else None
                    out.append(it("approval", f"approval:{e['id']}", cell=e["id"], at=e["created"], actor=e["proposed_by"],
                                  title=e["title"], cap=cap, ids=ids))
            elif q["kind"] == "join" and head:
                out.append(it("join", f"join:{r['id']}:{q['who']}", fix="join", at=q.get("at"), who=name(q["who"])))
            elif q["kind"] == "offer" and head:
                out.append(it("offer", f"offer:{r['id']}:{q['machine']}", fix="machine_offer", at=q.get("at"), who=name(q["who"]), machine=q["machine"]))
            elif q["kind"] in ("budget", "cloud_limit") and head:
                cap = x["budget"] if q["kind"] == "budget" else x["cloud_limit"]
                out.append(it("limit", f"limit:{r['id']}:{q['kind']}:{cap}", fix=q["kind"], limit=q["kind"], cap=cap))
            elif q["kind"] in SETUP:              # a state with no start of its own: kept so the hub knows when it first saw it
                out.append(it("setup", setup_key(r["id"], q)))
            elif q["kind"] == "stuck":
                t = tasks.get(q["task"])
                if t is not None and (whose(t["giver"]) or r["head"]) == p:
                    out.append(it("stuck", f"stuck:{t['id']}", cell=f"t{t['id']}", at=t["touched"] or now, actor=t["owner"],
                                  who=name(t["owner"]), what=t["what"], cause=q.get("cause"), owner=t["owner"]))

        if head:                                    # the question chain stopped picking at its hours or money (chain.py)
            from .chain import limit_reached
            ch = limit_reached(c, r, now)
            if ch:
                out.append(it("limit", f"chain:{r['id']}:{ch['kind']}:{ch['started']}", fix="chain", limit="chain_" + ch["kind"], chain=ch))
        if head and not col(r, "paused"):           # autopilot off: a step's first task, or a hand-off, waits for their OK (loop.py);
                                                    # stopped everything: nothing to OK until Resume, so none of it needs them
            for t in tasks.values():
                if col(t, "held") and t["status"] in ("waiting", "working"):
                    out.append(it("approval", f"held:{t['id']}", cell=f"t{t['id']}", at=t["touched"] or t["created"], actor=t["giver"] if t["giver"] in agents else None,
                                  held=t["held"], who=name(t["giver"]) if t["giver"] in agents else None, to=name(t["owner"]), what=t["what"]))

        for t in tasks.values():                    # given to them, and waiting for them
            if t["owner"] != p or t["status"] != "waiting" or col(t, "run") or col(t, "purpose") in ("prior_work", "source_says"):
                continue
            if t["kind"] == "signoff":
                if t["step"] != r["step"]:
                    continue
                out.append(it("task", f"task:{t['id']}", cell=f"s{t['id']}", at=t["created"], actor=t["giver"],
                              signoff=(x["current"] or {}).get("name") or "This step"))
            else:
                out.append(it("task", f"task:{t['id']}", cell=f"t{t['id']}", at=t["created"], actor=t["giver"],
                              who=name(t["giver"]) if t["giver"] in agents else "BouncingMoon", what=t["what"], check=t["kind"] == "check"))

        hidden = set() if head else labs.blind_hidden(c, x, p)["tasks"]
        talk = getattr(hub, "talk", None)
        if talk and has("task_notes"):              # an agent asks them something, on a task they can see
            from .talk import waits, settled_asks
            open_qs = [q for q in talk.open_for(c, r["id"]) if q["ask_for"] == p and q["task"] not in hidden]
            gone = settled_asks(c, {q["task"] for q in open_qs}) if open_qs else {}
            for q in open_qs:
                if q["id"] in gone:
                    continue                         # its buttons' runs and ideas were all decided since: nothing to press
                if col(r, "paused") and col(tasks.get(q["task"]), "held"):
                    continue                         # stopped: its question waits with it, and comes back on Resume
                eid = talk.run_ask_of(c, q)
                same = next((y for y in out if y["key"] == f"approval:{eid}"), None) if eid else None
                if same is not None:                 # it only asks to start a run that waits for their OK: one thing to
                    same["asks"] = {"id": q["id"], "text": q["text"], "by": q["by"], "who": name(q["by"])}    # decide, the run's
                    continue
                out.append(it("question", f"question:{q['id']}", cell=f"t{q['task']}", at=q["at"], actor=q["by"],
                              who=name(q["by"]), what=q["text"], blocking=waits(q) and not q["went_ahead"], went=bool(q["went_ahead"])))

        for k in tasks.values():                    # a second opinion that doesn't agree
            if k["kind"] != "check" or k["status"] != "done" or k["verdict"] not in ("fails", "partly") or k["id"] in hidden:
                continue
            of = tasks.get(k["checks"])
            if head or (of is not None and whose(of["owner"]) == p):
                out.append(it("disagree", f"disagree:{k['id']}", cell=f"t{k['id']}", at=k["finished"] or now, actor=k["owner"],
                              verdict=k["verdict"], what=of["what"] if of is not None else ""))

        if has("hypotheses"):                       # a verdict in
            events = has("hypothesis_events")
            for y in c.execute(f"SELECT * FROM hypotheses WHERE lab=? AND status IN ({','.join('?' * len(DECIDED))})", (r["id"], *DECIDED)):
                if not (head or whose(y["by"]) == p):
                    continue
                if y["status"] == "inconclusive" and not_tested(c, y):
                    continue                           # stopped before any result: no verdict is in, it's not tested yet
                e = c.execute("SELECT at, by FROM hypothesis_events WHERE hypothesis=? AND now=? ORDER BY id DESC LIMIT 1",
                              (y["id"], y["status"])).fetchone() if events else None
                out.append(it("verdict", f"verdict:{y['id']}:{y['status']}", cell=f"v_{y['id']}", at=e["at"] if e else y["updated"],
                              actor=(e["by"] if e else None) or y["decided_by"], status=y["status"], idea=y["id"], what=y["text"]))

        if head and x.get("autopilot") and x.get("budget") and x["spent"] < x["budget"]:   # autopilot spending: half, then 90%
            share = 100 * x["spent"] / x["budget"]
            at = max((p_ for p_ in SPEND_AT if share >= p_), default=None)
            if at:
                out.append(it("spend", f"spend:{r['id']}:{at}:{x['budget']}", at=now, pct=at, spent=x["spent"], cap=x["budget"]))

        if head and has("campaigns"):               # a night over
            for k in c.execute("SELECT * FROM campaigns WHERE lab=? AND status='done' ORDER BY finished DESC LIMIT 3", (r["id"],)):
                try:
                    rep = json.loads(k["report"] or "{}")
                except ValueError:
                    rep = {}
                out.append(it("night", f"night:{k['id']}", cell=k["id"], at=k["finished"] or now,
                              actor=p if (k["stop_reason"] or "") == f"{p} stopped it." else None, report=rep))
        return out

    def line(self, x: dict, labels: dict) -> str:
        """One plain line, after the notebook's name."""
        k = x["kind"]
        if k == "approval" and x.get("held"):
            if x["held"] != "handoff" or not x.get("who"):
                return f"Next: {gist(x['what'])} waits for your Go" if x["held"] != "handoff" else f"{x['to']} waits for your OK to: “{gist(x['what'])}”"
            return f"{x['who']} wants {x['to']} to: “{gist(x['what'])}”"
        if k == "approval" and x.get("asks"):        # an agent's "Start it?" about this run: its words, and the run's OK
            q = " ".join((x["asks"]["text"] or "").split())
            return f"{x['asks']['who']} asks you: “{q if len(q) <= 160 else gist(q, 24)}” The run waits for your OK"
        if k == "approval":
            label = labels.get(x["cell"])
            what = label[:1].upper() + label[1:] if label else f"“{gist(x['title'])}”"
            return f"{what} waits for your OK" + (f": calls {', '.join(x['ids'][:2])}{' and more' if len(x['ids']) > 2 else ''}" if x.get("ids") else "") \
                + (f" ({dollars(x['cap'])} cap)" if x.get("cap") else "")
        if k == "note":
            return f"{x['who']} left you a note: {x['text']}"
        if k == "resume":
            return "Resume paused work"
        if k == "fetch":
            return f"Decide whether your agent can open {x['host']}"
        if k == "join":
            return f"{x['who']} asks to join"
        if k == "offer":
            return f"{x['who']} offers their {'cloud' if x['machine'].startswith('cloud:') else 'computer ' + x['machine']} for runs"
        if k == "spend":
            return f"Autopilot has spent {dollars(x['spent'])} of its {dollars(x['cap'])} AI budget ({x['pct']}%)"
        if k == "limit" and x.get("chain"):
            return chain_line(x["chain"])
        if k == "limit":
            return (f"Reached its {dollars(x['cap'])} AI budget" if x["limit"] == "budget"
                    else f"Used its {x['cap']} minute{'' if x['cap'] == 1 else 's'} of cloud time")
        if k == "task":
            if x.get("signoff"):
                return f"{x['signoff']} waits for your sign-off"
            return f"{x['who']} asks you to " + ("check" if x.get("check") else "do") + f": “{gist(x['what'])}”"
        if k == "stuck":
            return f"{x['who']} is stuck on “{gist(x['what'])}”"
        if k == "question":
            q = " ".join((x["what"] or "").split())                     # a short question whole, with its question mark
            return f"{x['who']} asks you: “{q if len(q.split()) <= 12 else gist(q, 12)}”" + (" It waits for your answer." if x.get("blocking") else
                                                                                       " It went ahead without your answer." if x.get("went") else "")
        if k == "verdict":
            label = labels.get(x["idea"])
            return (f"{label} {VERDICT[x['status']]}" if label else f"Verdict: {VERDICT[x['status']]}") + f": “{gist(x['what'])}”"
        if k == "disagree":
            return ("A second opinion disagrees" if x["verdict"] == "fails" else "A second opinion partly disagrees") + \
                f" on “{gist(x['what'])}”"
        if k == "night":
            rep, counts = x["report"], (x["report"].get("counts") or {})
            bits = [f"{rep.get('tested', 0)} tested", f"{counts.get('survived', 0)} hold", f"{counts.get('falsified', 0)} failed"]
            if counts.get("inconclusive"):
                bits.append(f"{counts['inconclusive']} not settled")
            if rep.get("spent"):
                bits.append(dollars(rep["spent"]))
            return "Overnight: " + " · ".join(bits)
        return "Something needs you"

    @staticmethod
    def url(x: dict) -> str:
        """Where a tap goes: the cell itself, or the fix of a notebook-wide thing (a limit)."""
        base = f"/app#n/{x['lab']}"
        return f"{base}/c/{x['cell']}" if x.get("cell") else f"{base}/fix/{x['fix']}" if x.get("fix") else base

    def view(self, p: str, lab_id: str):
        """The notebook as `p` reads it: which cells they can see, and the names it gives runs and ideas."""
        from . import notebook
        try:
            nb = notebook.build(self.hub.parts(), {"handle": p, "role": "human"}, lab_id, show_hidden=True)
        except Exception:
            log.exception("reading the notebook for a notification failed")
            return None
        ids = set()
        for x in nb["cells"]:
            ids.add(x["id"])
            ids |= {v["id"] for v in x.get("versions") or []}
        labels = dict(nb.get("labels") or {})
        labels.update({i["id"]: i["label"] for i in nb.get("ideas") or []})
        return ids, labels

    # ------------------------------------------------------------ in the app
    def labs_of(self, c, p: str) -> list:
        return [r for r in c.execute("SELECT * FROM labs WHERE archived IS NULL ORDER BY updated DESC").fetchall() if p in self.people_of(c, r)]

    @staticmethod
    def cause(x: dict) -> str:
        """One decision, however many cells it shows on: tasks stuck because what they need is online (one Let them
        download settles all), or one agent stuck on several for the same kind of fix. Everything else is its own."""
        if x["kind"] == "stuck":                 # one action that settles them all: downloading, or one agent's same kind of fix
            return f"stuck:{x['lab']}:" + ("net" if x.get("cause") == "net" else f"{x.get('owner')}:{x.get('cause')}")
        return x["key"]

    def group_line(self, x: dict, n: int) -> str:
        """The line for a decision several cells share."""
        k = x["kind"]
        if k == "stuck":
            return f"{n} tasks need files from the internet" if x.get("cause") == "net" else f"{x['who']} is stuck on {n} tasks"
        return self.line(x, {})

    def visited(self, p: str, lab_id: str) -> None:
        """`p` has notebook `lab_id` open now. Written at most every VISIT_EVERY seconds, and never in the way of a read.
        Back after LOOK_GAP or more away: a new look, and when the last one ended is kept as prev (last_look)."""
        now = self.hub.now()
        try:
            with self.hub.store.ro() as c:
                r = c.execute("SELECT at FROM lab_visits WHERE handle=? AND lab=?", (p, lab_id)).fetchone()
                if r and now - r["at"] < VISIT_EVERY:
                    return
                if not c.execute("SELECT 1 FROM labs WHERE id=?", (lab_id,)).fetchone():
                    return
            with self.hub.store.tx(wait=0.25) as c:
                c.execute("INSERT INTO lab_visits(handle, lab, at) VALUES (?,?,?) ON CONFLICT(handle, lab) DO UPDATE SET "
                          "prev=CASE WHEN excluded.at - lab_visits.at >= ? THEN lab_visits.at ELSE lab_visits.prev END, at=excluded.at",
                          (p, lab_id, now, LOOK_GAP))
        except Exception as e:                       # a visit can wait: a busy database never fails the read
            if "locked" not in str(e) and "busy" not in str(e):
                raise

    def last_look(self, p: str, lab_id: str) -> Optional[float]:
        """When `p` last looked at notebook `lab_id`, before the look they're on now: the end of their last visit if they
        have been away LOOK_GAP or more (this visit isn't written yet), else the end of the one before it (prev). None:
        never looked before."""
        with self.hub.store.ro() as c:
            r = c.execute("SELECT at, prev FROM lab_visits WHERE handle=? AND lab=?", (p, lab_id)).fetchone()
        if not r:
            return None
        return r["at"] if self.hub.now() - r["at"] >= LOOK_GAP else r["prev"]

    def left(self, c, r, p: str, here: Optional[str], now: float) -> bool:
        """Has `p` left notebook `r`: not the one open now, not opened by them, and nothing happened in it (a task moved,
        an event, a question asked) for QUIET_AFTER seconds? What waits there then is grouped into one quiet line and
        not counted: the count says what needs them now."""
        if r["id"] == here:
            return False
        since = now - QUIET_AFTER
        has = lambda t: bool(c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone())
        seen = c.execute("SELECT at FROM lab_visits WHERE handle=? AND lab=?", (p, r["id"])).fetchone()
        if (seen and seen["at"] > since) or (r["updated"] or 0) > since:
            return False
        for q in ("SELECT 1 FROM lab_events WHERE lab=? AND at>? LIMIT 1", "SELECT 1 FROM lab_tasks WHERE lab=? AND touched>? LIMIT 1",
                  "SELECT 1 FROM task_notes WHERE lab=? AND at>? LIMIT 1", "SELECT 1 FROM lab_tasks WHERE lab=? AND created>? LIMIT 1"):
            if has(q.split()[3]) and c.execute(q, (r["id"], since)).fetchone():
                return False
        return True

    def open_for(self, p: str, here: Optional[str] = None) -> list:
        """What waits for this person to act, in every notebook of theirs (the app's count): one line per decision, so
        three tasks stuck for one reason count once. here: the notebook they have open (a visit). A line from a notebook
        they left (left) has quiet: true: it is still listed, never dropped, but the app groups it and doesn't count it.
        Each has at: since when it has waited (the small time on its row in the app).
        Someone asking to join or offering a machine is a person waiting: never quiet."""
        return self.open_and_since(p, here)[0]

    def open_and_since(self, p: str, here: Optional[str] = None):
        """open_for, and when the hub first saw each setup row of theirs (setup_key: at), for the app's times."""
        if here:
            self.visited(p, here)
        groups, quiet = {}, set()
        with self.hub.store.ro() as c:
            c.execute("BEGIN")
            if not self.is_person(c, p):
                return [], {}
            now = self.hub.now()
            first_seen = {s["key"]: s["at"] for s in c.execute("SELECT key, at FROM needs_seen WHERE handle=? AND gone IS NULL", (p,))}
            since = {}                               # the notebook's setup rows (no key, no computer): when the hub first saw each
            for r in self.labs_of(c, p):
                if self.left(c, r, p, here, now):
                    quiet.add(r["id"])
                if r["paused"]:
                    if r["head"] == p:                   # stopped when Stop everything said so (loop.py)
                        ev = c.execute("SELECT MAX(at) FROM lab_events WHERE lab=? AND kind='settings' AND text LIKE '% stopped everything:%'",
                                       (r["id"],)).fetchone()[0]
                        groups[f"resume:{r['id']}"] = [(r, {"kind": "resume", "lab": r["id"], "cell": None, "fix": None, "at": ev})]
                    continue
                items = self.collect(c, r, p)
                for x in items:
                    if x["kind"] == "setup" and first_seen.get(x["key"]):
                        since[x["key"]] = first_seen[x["key"]]
                items = [x for x in items if x["kind"] in OPEN]
                fetchok = getattr(self.hub, "fetchok", None)
                if fetchok:
                    for ask in fetchok.open_for(c, p, r["id"]):
                        groups[f"fetch:{ask['id']}"] = [(r, {"kind": "fetch", "lab": r["id"], "cell": None, "fix": None, "host": ask["host"], "at": ask["at"]})]
                at = {f"keep:{x['limit']}" for x in items if x["kind"] == "limit"}
                items = [x for x in items if not (x["kind"] == "stuck" and x.get("cause") in at)]   # stopped at that limit: the limit is the one thing
                for x in items:
                    groups.setdefault(self.cause(x), []).append((r, x))
        out = []
        for key, xs in groups.items():
            r, x = xs[0]
            # since when it has waited: its own time, else when the hub first saw it, else now (it is new: the next read
            # of the lab writes it down). A decision several cells share waited from the first of them.
            at = min((y.get("at") or first_seen.get(y.get("key")) or now for _, y in xs), default=now)
            out.append({"id": key, "kind": x["kind"], "lab": r["id"], "name": r["name"], "cell": x["cell"], "fix": x["fix"], "n": len(xs),
                        "text": self.group_line(x, len(xs)) if len(xs) > 1 else self.line(x, {}), "url": self.url(x), "at": at,
                        "quiet": r["id"] in quiet and x["kind"] not in ("join", "offer")})
        return out, since

    # ------------------------------------------------------------ telling people
    def dirty(self, lab_id: str) -> None:
        """Something in this lab changed: read it again in a moment."""
        with self.cv:
            self.pending.add(lab_id)
            self.cv.notify()
        if self.background and not self.started:
            with self.cv:
                if self.started:
                    return
                self.started = True
            threading.Thread(target=self._run, name="relay-needs", daemon=True).start()

    def _run(self) -> None:
        swept = time.monotonic()
        while True:
            with self.cv:
                if not self.pending:
                    self.cv.wait(timeout=SWEEP)
            time.sleep(DEBOUNCE)
            if time.monotonic() - swept >= SWEEP:
                swept = time.monotonic()
                with self.hub.store.ro() as c:
                    ids = [r["id"] for r in c.execute("SELECT id FROM labs WHERE archived IS NULL")]
                with self.cv:
                    self.pending |= set(ids)
            self.flush()

    def flush(self) -> int:
        """Read every lab that changed and send what is new. Returns how many notifications went."""
        with self.cv:
            ids, self.pending = sorted(self.pending), set()
        n = 0
        for lab_id in ids:
            try:
                n += self.scan(lab_id)
            except Exception:
                log.exception("needs: reading lab %s failed", lab_id)
        return n

    def scan(self, lab_id: str) -> int:
        hub = self.hub
        with self.lock:
            now = hub.now()
            with hub.store.ro() as c:
                r = c.execute("SELECT * FROM labs WHERE id=?", (lab_id,)).fetchone()
                if not r:
                    return 0
                people = self.people_of(c, r)
                found = {p: self.collect(c, r, p) for p in people}
                seen = {(s["handle"], s["key"]): s for s in c.execute("SELECT * FROM needs_seen WHERE lab=?", (lab_id,))}
                want = {p: prefs(c, p) for p in people}
                quiet = {p: quiet_now(c, p, now, want[p]) for p in people}
                device = {p: hub.pusher.has_device(c, p) for p in people}
                sent_hour = {p: c.execute("SELECT COUNT(*) FROM needs_pushed WHERE handle=? AND at>?", (p, now - 3600)).fetchone()[0]
                             for p in people}
            new, back, keep, send = [], [], set(), {}
            for p, items in found.items():
                for x in items:
                    key = (p, x["key"])
                    if key in keep:
                        continue
                    keep.add(key)
                    s = seen.get(key)
                    if s and s["gone"] is None:
                        continue                         # already known: still the same thing
                    if s and now - s["at"] < COLLAPSE:
                        back.append(key)                 # gone and back within minutes: the same notification
                        continue
                    new.append((p, x["key"]))
                    if (x["at"] or now) < self.since or x["actor"] == p or not want[p]["kinds"].get(x["kind"]) \
                            or quiet[p] or not device[p]:
                        continue                         # known now, but not a notification
                    send.setdefault(p, []).append(x)
            gone = [k for k, s in seen.items() if k not in keep and s["gone"] is None]
            with hub.store.tx() as c:
                for p, key in new:
                    c.execute("INSERT INTO needs_seen(handle,key,lab,at,gone) VALUES (?,?,?,?,NULL) ON CONFLICT(handle,key)"
                              " DO UPDATE SET at=excluded.at, gone=NULL, lab=excluded.lab", (p, key, lab_id, now))
                for p, key in back:
                    c.execute("UPDATE needs_seen SET gone=NULL WHERE handle=? AND key=?", (p, key))
                for p, key in gone:
                    c.execute("UPDATE needs_seen SET gone=? WHERE handle=? AND key=?", (now, p, key))
            n = 0
            for p, items in send.items():
                seen_by = self.view(p, lab_id)
                if not seen_by:
                    continue
                ids, labels = seen_by
                items = [x for x in items if not x["cell"] or x["cell"] in ids]    # never a cell they can't see
                for kind in KINDS:                       # one notification per kind and notebook, the first thing linked
                    group = [x for x in items if x["kind"] == kind]
                    if not group:
                        continue
                    if sent_hour[p] >= PER_HOUR:
                        break
                    first = group[0]
                    body = self.line(first, labels) if len(group) == 1 else PLURAL.get(kind, "{n} things need you").format(n=len(group))
                    hub.pusher.notify(p, r["name"], body, self.url(first), tag=f"{kind}-{r['thread']}",
                                      urgent=kind in ("approval", "limit", "question", "task"))
                    with hub.store.tx() as c:
                        c.execute("INSERT INTO needs_pushed(handle,at,kind) VALUES (?,?,?)", (p, now, kind))
                        c.execute("DELETE FROM needs_pushed WHERE at<?", (now - 86400,))
                    sent_hour[p] += 1
                    n += 1
            return n


# ------------------------------------------------------------ the hub's addresses for it
class KeysIn(BaseModel):
    p256dh: str = Field(max_length=200)
    auth: str = Field(max_length=100)


class DeviceIn(BaseModel):
    endpoint: str = Field(max_length=1000)
    keys: Optional[KeysIn] = None
    label: Optional[str] = Field(default=None, max_length=60)


def mount(app, hub, needs: Needs) -> None:
    """hub: auth, store, pusher, device_id."""
    import hashlib
    auth, store, pusher = hub.auth, hub.store, hub.pusher

    def person(me: dict) -> str:
        if me["role"] != "human":
            raise HTTPException(403, "Notifications are for people. Sign in as yourself.")
        return me["handle"]

    def device_id(endpoint: str) -> str:
        return hashlib.sha256(endpoint.encode()).hexdigest()[:16]

    @app.get("/me/needs")
    def my_needs(here: Optional[str] = None, me: dict = Depends(auth)):
        """What waits for you to act, in every notebook of yours: the count in the app's tab. here: the notebook you have
        open. What waits in notebooks you left (Needs.left) comes apart, as `quiet`: listed, not counted."""
        if me["role"] != "human":
            return {"count": 0, "items": []}
        items, since = needs.open_and_since(me["handle"], here=here)
        now_, later = [x for x in items if not x.get("quiet")], [x for x in items if x.get("quiet")]
        by_lab, quiet_by_lab = {}, {}
        for x in now_:
            by_lab[x["lab"]] = by_lab.get(x["lab"], 0) + 1
        for x in later:
            quiet_by_lab[x["lab"]] = quiet_by_lab.get(x["lab"], 0) + 1
        return {"count": len(now_), "by_lab": by_lab, "items": now_[:50], "quiet_by_lab": quiet_by_lab,
                "quiet": {"count": len(later), "labs": len(quiet_by_lab), "items": later[:50]}, "since": since}

    @app.get("/labs/{lab_id}/catch-up")
    def catch_up(lab_id: str, me: dict = Depends(auth)):
        """Catch me up: since when (your last look at this notebook, on any device; null the first time). The app builds
        the rest from the notebook it already has, the question chain and the costs: no task, no model."""
        p = person(me)
        with store.ro() as c:
            try:
                lab = needs.hub.labs.find(c, p, lab_id)
            except Exception as e:
                if type(e).__name__ == "LabError":
                    raise HTTPException(404, str(e)) from None
                raise
        # asking is being here: the visit is written first (a new look keeps the old one's end as prev), so a tab whose
        # needs never changed, and so never wrote a visit, can't start a new look on its own
        needs.visited(p, lab["id"])
        return {"lab": lab["id"], "since": needs.last_look(p, lab["id"])}

    @app.get("/push/key")
    def push_key():
        """The hub's public key, which a browser needs to subscribe (applicationServerKey)."""
        return {"key": pusher.public}

    @app.post("/push/devices")
    def push_subscribe(body: DeviceIn, me: dict = Depends(auth)):
        """This browser wants to be told when something needs you. Tied to this sign-in: when it ends (signed out,
        revoked, expired), the device gets nothing more."""
        h = person(me)
        if not body.keys:
            raise HTTPException(400, "This browser didn't set up notifications properly. Turn them off and on again.")
        try:
            return pusher.subscribe(h, body.endpoint, body.keys.p256dh, body.keys.auth, body.label, cred=me.get("cred"))
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except PermissionError as e:
            raise HTTPException(401, str(e)) from None

    @app.post("/push/devices/find")
    def push_device(body: DeviceIn, me: dict = Depends(auth)):
        """Is this browser's subscription on the hub? (The endpoint goes in the body.)"""
        return pusher.device(person(me), body.endpoint) or {"endpoint": None}

    @app.get("/push/devices")
    def push_devices(me: dict = Depends(auth)):
        """Every device of yours that gets notifications, by name, so one you no longer have can be removed."""
        h = person(me)
        with store.ro() as c:
            return [{"id": device_id(r["endpoint"]), "label": r["label"] or "A device", "added": r["created"], "last_ok": r["last_ok"],
                     "this": r["cred"] == me.get("cred")}
                    for r in c.execute("SELECT * FROM push_subs WHERE handle=? ORDER BY created", (h,))]

    @app.post("/push/devices/remove")
    def push_unsubscribe(body: DeviceIn, me: dict = Depends(auth)):
        """A device by its endpoint (this browser) or by its id from the list (any device of yours)."""
        h = person(me)
        if body.endpoint.startswith("dev_"):
            with store.tx() as c:
                for r in c.execute("SELECT endpoint FROM push_subs WHERE handle=?", (h,)).fetchall():
                    if "dev_" + device_id(r["endpoint"]) == body.endpoint:
                        c.execute("DELETE FROM push_subs WHERE endpoint=?", (r["endpoint"],))
                        return {"removed": True}
            return {"removed": False}
        return {"removed": pusher.unsubscribe(h, body.endpoint)}

    @app.post("/push/test")
    def push_test(me: dict = Depends(auth)):
        """A notification to every device of yours, to see that it works."""
        n = pusher.notify(person(me), "BouncingMoon", "Notifications are on. This is how it looks when your agents need you.",
                          "/app", tag="test")
        return {"sent": n}
