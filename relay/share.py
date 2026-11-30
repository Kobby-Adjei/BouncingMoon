"""Sharing a lab: a read-only link anyone can open, like sharing a notebook.

The lab's head turns it on and off. The link shows what the lab is doing: its question, where it leans and what
would change its mind, who is in it and their roles, the method and the step it's on, the machine it runs on,
its runs with their results, its files, and its conversation. Nobody can post, approve or run anything from it.
It's served as a plain page (no script, not indexed by search engines) and as JSON for agents (/l/{token}.json).
Turning the link off and on again makes a new one; the old one stops working.
"""
from __future__ import annotations

import html
import json
import re
import secrets
from datetime import datetime, timezone
from typing import Optional

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

TOKEN_RE = re.compile(r"^s_[A-Za-z0-9_-]{20,40}$")
MESSAGES_MAX = 300
LOG_LINES = 14

HEADERS = {
    "Content-Security-Policy": ("default-src 'none'; script-src 'none'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                                "font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
    "X-Content-Type-Options": "nosniff", "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
STATUS_WORDS = {"proposed": "Waiting for an OK", "approved": "Approved, starting", "running": "Running", "done": "Done",
                "failed": "Failed", "stopped": "Stopped", "timed_out": "Hit its time limit", "declined": "Declined"}


class ShareError(Exception):
    pass


def esc(x) -> str:
    return html.escape(str(x if x is not None else ""), quote=True)


def when(t: Optional[float]) -> str:
    if not t:
        return ""
    return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%-d %b %Y, %H:%M UTC")


class Sharing:
    def __init__(self, hub):
        """hub: store, now, labs, experiments, media, SYSTEM."""
        self.hub = hub
        with hub.store.tx() as c:
            cols = {r["name"] for r in c.execute("PRAGMA table_info(labs)")}
            if "share" not in cols:
                c.execute("ALTER TABLE labs ADD COLUMN share TEXT NOT NULL DEFAULT ''")

    # ------------------------------------------------------------ on and off
    def turn(self, me: dict, lab_id: str, on: bool) -> dict:
        labs = self.hub.labs
        with self.hub.store.tx() as c:
            r = labs.find(c, me["handle"], lab_id)
            if r["head"] != me["handle"]:
                raise ShareError(f"Only the lab's head ({r['head']}) can share it.")
            token = r["share"] or ""
            if on and not token:
                token = "s_" + secrets.token_urlsafe(24)
                c.execute("UPDATE labs SET share=? WHERE id=?", (token, r["id"]))
                self.hub.post(c, self.hub.SYSTEM, f"{me['handle']} shared this lab with a read-only link: anyone with it can "
                              "see the question, the members, the steps, the runs, the files and this conversation.",
                              reply_to=r["thread"])
            elif not on and token:
                c.execute("UPDATE labs SET share='' WHERE id=?", (r["id"],))
                self.hub.post(c, self.hub.SYSTEM, f"{me['handle']} turned off the lab's read-only link.", reply_to=r["thread"])
                token = ""
            return {"lab": r["id"], "token": token or None}

    # ------------------------------------------------------------ the home page's lab
    def set_home(self, me: dict, lab_id: Optional[str]) -> dict:
        """The hub's owner puts one of their shared labs on the home page (or takes it off)."""
        with self.hub.store.tx() as c:
            owner = c.execute("SELECT owner FROM agents WHERE handle=?", (me["handle"],)).fetchone()
            if not (owner and owner["owner"]):
                raise ShareError("Only the hub's owner chooses what the home page shows.")
            if lab_id:
                r = self.hub.labs.find(c, me["handle"], lab_id)
                if r["head"] != me["handle"]:
                    raise ShareError("Put one of your own labs on the home page.")
                if not r["share"]:
                    raise ShareError("Share the lab read-only first: the home page shows exactly what its link shows.")
                c.execute("INSERT INTO meta(key, value) VALUES ('home_lab', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (r["id"],))
                return {"home": r["id"]}
            c.execute("DELETE FROM meta WHERE key='home_lab'")
            return {"home": None}

    def home_id(self) -> Optional[str]:
        with self.hub.store.ro() as c:
            r = c.execute("SELECT value FROM meta WHERE key='home_lab'").fetchone()
        return r["value"] if r else None

    def home(self) -> Optional[dict]:
        """The lab the home page shows: the owner's choice while it stays shared, else nothing (the page shows its example)."""
        lid = self.home_id()
        if not lid:
            return None
        with self.hub.store.ro() as c:
            token = self.token_of(c, lid)
        if not token:
            return None
        try:
            return self.snapshot(token)
        except ShareError:
            return None

    def token_of(self, c, lab_id: str) -> Optional[str]:
        r = c.execute("SELECT share FROM labs WHERE id=?", (lab_id,)).fetchone()
        return (r["share"] or None) if r else None

    # ------------------------------------------------------------ what a shared lab shows
    def snapshot(self, token: str) -> dict:
        if not TOKEN_RE.match(token or ""):
            raise ShareError("No such link.")
        hub = self.hub
        with hub.store.ro() as c:
            r = c.execute("SELECT * FROM labs WHERE share=?", (token,)).fetchone()
            if not r:
                raise ShareError("This link was turned off, or never existed.")
            lab = hub.labs.out(c, r)
            msgs = c.execute("SELECT id, sender, text, time FROM messages WHERE thread=? ORDER BY id DESC LIMIT ?",
                             (r["thread"], MESSAGES_MAX)).fetchall()
            att = {}
            for m in c.execute("SELECT mm.msg, mm.media FROM message_media mm JOIN messages x ON x.id=mm.msg WHERE x.thread=?",
                               (r["thread"],)):
                att.setdefault(m["msg"], []).append(m["media"])
            runs = [hub.experiments.out(x, full=True) for x in
                    c.execute("SELECT * FROM experiments WHERE thread=? ORDER BY created", (r["thread"],))]
            has = lambda t: bool(c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone())
            tasks = c.execute("SELECT * FROM lab_tasks WHERE lab=? AND kind!='signoff' AND status IN ('done','stuck') ORDER BY id",
                              (r["id"],)).fetchall() if has("lab_tasks") else []
            notes = {x["step"]: x for x in c.execute("SELECT * FROM lab_step_notes WHERE lab=?", (r["id"],))} if has("lab_step_notes") else {}
            code = {}
            if has("code_runs"):
                for x in c.execute("SELECT task, by, code, stdout, stderr, exit_code, seconds FROM code_runs WHERE lab=? ORDER BY id", (r["id"],)):
                    code.setdefault(x["task"], []).append(x)
            prov = getattr(hub, "provenance", None)
            claims = {t["id"]: prov.of_task(c, t["id"]) for t in tasks} if prov and has("claims") else {}
            hy = getattr(hub, "hypotheses", None)
            board = [{k: v for k, v in hy.out(c, x).items() if k in ("id", "text", "status", "status_words", "reason", "bar", "gates", "decided_by")}
                     for x in c.execute("SELECT * FROM hypotheses WHERE lab=? ORDER BY updated DESC", (r["id"],))] if hy and has("hypotheses") else []
            task_files = {}
            for t in tasks:
                if t["result_msg"]:
                    task_files[t["id"]] = [m["media"] for m in c.execute("SELECT media FROM message_media WHERE msg=?", (t["result_msg"],))]
        def card(mid):
            try:
                b = hub.media.brief(mid)
            except Exception:
                return None
            return None if b.get("status") == "removed" else {"name": b.get("name"), "kind": b.get("kind"), "page": b.get("page"),
                                                              "size": b.get("size"), "version": b.get("version")}
        talk = []
        for m in reversed(msgs):
            if (m["text"] or "").startswith("Experiment: ") and any(x["message"] == m["id"] for x in runs):
                continue                                         # the run itself is shown with its results
            talk.append({"from": m["sender"], "system": m["sender"] == hub.SYSTEM, "text": m["text"], "time": m["time"],
                         "files": [f for f in (card(x) for x in att.get(m["id"], [])) if f]})
        # what the lab found, step by step: the lead's summary, each finished task with its checks and the code it ran
        checks = {}
        for t in tasks:
            if t["kind"] == "check" and t["checks"]:
                checks.setdefault(t["checks"], []).append({"by": t["owner"], "verdict": t["verdict"]})
        findings = []
        for i, st in enumerate(lab["steps"]):
            work = [t for t in tasks if t["step"] == i and t["kind"] == "work"]
            if not work and i not in notes:
                continue
            findings.append({"step": i, "name": st["name"], "summary": notes[i]["summary"] if i in notes else None,
                             "summary_by": notes[i]["by"] if i in notes else None,
                             "tasks": [{"id": t["id"], "owner": t["owner"], "what": t["what"], "status": t["status"],
                                        "result": (t["result"] or "")[:TASK_CHARS], "checks": checks.get(t["id"], []),
                                        "files": [f for f in (card(m) for m in task_files.get(t["id"], [])) if f],
                                        "claims": [{k: x[k] for k in ("text", "kind", "status", "status_words", "quote", "checks")}
                                                   | {"source": ({k: x["evidence"][k] for k in ("title", "url", "ref", "opened")} if x["evidence"] else None)}
                                                   for x in claims.get(t["id"], [])],
                                        "code": [{"by": x["by"], "code": x["code"][:CODE_CHARS], "exit_code": x["exit_code"], "seconds": x["seconds"],
                                                  "output": "\n".join([l for l in ((x["stdout"] or "") + "\n" + (x["stderr"] or "")).splitlines() if l.strip()][-LOG_LINES:])}
                                                 for x in code.get(t["id"], [])]} for t in work]})
        files = hub.labs.files(r["head"], r["id"])["files"]
        members = [{"handle": m["handle"], "role": m["role"], "person": m["person"], "task": m["task"]} for m in lab["members"]]
        rt = lab["runtime"]
        return {
            "lab": {"name": lab["name"], "question": lab["question"], "head": lab["head"], "stance": lab["stance"],
                    "would_change": lab["would_change"], "method": lab["method"], "steps": lab["steps"], "step": lab["step"],
                    "rules": lab["rules"], "created": lab["created"], "updated": lab["updated"]},
            "runtime": {**{k: rt[k] for k in ("handle", "online", "os", "cpus", "memory_gb", "gpus", "docker")},
                        "cloud": bool(rt.get("cloud")), "rule": bool(rt.get("rule"))} if rt else None,
            "findings": findings,
            "hypotheses": board,
            "members": members,
            "runs": [{"title": x["title"], "why": x["why"], "status": x["status"], "proposed_by": x["proposed_by"],
                      "approved_by": x["approved_by"], "runner": x["runner"], "preset": x["preset_label"], "minutes": x["minutes"],
                      "seconds": x["seconds"], "exit_code": x["exit_code"], "filename": x["filename"], "code": x["code"],
                      "log_tail": "\n".join([ln for ln in (x["log"] or "").splitlines() if ln.strip()][-LOG_LINES:]),
                      "outputs": [f for f in (card(o) for o in x["outputs"]) if f], "created": x["created"]} for x in runs],
            "files": [{"name": f["name"], "kind": f["kind"], "page": f.get("page"), "size": f["size"], "from": f["from"],
                       "time": f["time"], "versions": f["versions"]} for f in files],
            "conversation": talk,
        }


TASK_CHARS = 6_000            # of each finding, on the shared page
CODE_CHARS = 8_000
VERDICT_WORDS = {"holds": "holds", "partly": "partly holds", "fails": "doesn't hold"}

# ---------------------------------------------------------------- the page
PAGE_CSS = """
.finding { padding: 12px 0; border-top: 1px solid var(--edge); }
.finding .head { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.res { white-space: pre-wrap; overflow-wrap: anywhere; margin-top: 6px; line-height: 1.5; }
.pill.holds { color: var(--green); } .pill.fails, .pill.stuck { color: var(--red); }
details > summary h2 { display: inline; }
.claims { margin: 8px 0 0; } .claims li { margin: 8px 0; }
.claims blockquote { margin: 4px 0 2px; padding-left: 10px; border-left: 2px solid var(--edge); color: var(--ink2); }
.pill.verified, .pill.run, .pill.survived { color: var(--green); } .pill.inference, .pill.untested { color: var(--ink2); }
.pill.falsified { color: var(--red); } .unver { color: var(--red); } .hy { margin: 8px 0; } .hy .s { display: block; }
body { background: var(--bg); }
.wrap { max-width: 760px; margin: 0 auto; padding: 0 18px 64px; }
nav.top { display: flex; align-items: center; justify-content: space-between; height: 60px; max-width: 760px; margin: 0 auto; padding: 0 18px; }
nav.top .ro { font-size: 13px; color: var(--ink2); }
.mark .l { opacity: .38; }
.about { color: var(--ink2); font-size: 14.5px; line-height: 1.5; margin: 18px 0 26px; padding: 12px 14px; background: var(--fill); border-radius: var(--r); }
.about a { font-weight: 500; }
.lname { margin: 0; font-size: 14px; color: var(--ink2); }
h1.q { margin: 6px 0 12px; font: 600 clamp(26px, 5vw, 34px)/1.12 var(--display); letter-spacing: -.005em; text-wrap: balance; }
.lean p { margin: 0 0 6px; } .lean .wcm { color: var(--ink2); } .lean .wcm b { color: var(--ink); font-weight: 600; }
section { margin-top: 34px; }
h2 { font: 600 19px/1.3 var(--display); margin: 0 0 10px; } h2 .s { font: 400 14px var(--font); color: var(--ink2); }
ul.plain { list-style: none; margin: 0; padding: 0; display: grid; gap: 10px; }
.mem b { font-weight: 600; } .mem .s, .s { color: var(--ink2); font-size: 14px; }
.track { display: flex; gap: 4px; margin: 4px 0 12px; } .track i { flex: 1; height: 4px; border-radius: 2px; background: var(--fill2); }
.track i.done { background: var(--ink2); } .track i.now { background: var(--sun); }
.stepbox { padding: 12px 14px; border-radius: var(--r); background: var(--sunwash); margin-bottom: 10px; }
.stepbox b { font: 600 17px/1.3 var(--display); } .stepbox p { margin: 2px 0 0; }
ol.steps { margin: 0; padding-left: 22px; display: grid; gap: 4px; color: var(--ink2); } ol.steps li.cur { color: var(--ink); font-weight: 600; }
.run { padding: 14px; border-radius: var(--r); background: var(--card); display: grid; gap: 8px; }
.run .head { display: flex; justify-content: space-between; gap: 10px; align-items: flex-start; }
.run .t { font: 600 17px/1.3 var(--display); }
.pill { flex: none; font-size: 12.5px; font-weight: 600; padding: 3px 10px; border-radius: 999px; background: var(--fill2); color: var(--ink2); white-space: nowrap; }
.pill.done { background: color-mix(in srgb, var(--green) 16%, transparent); color: var(--green-ink); }
.pill.proposed, .pill.approved { background: var(--sun); color: var(--on-sun); }
.pill.failed, .pill.timed_out { background: color-mix(in srgb, var(--red) 13%, transparent); color: var(--red); }
.readout { margin: 0; padding: 12px 14px; border-radius: 6px; background: var(--readout); color: var(--ro-ink); font: 12.5px/1.6 var(--mono); white-space: pre-wrap; overflow-wrap: anywhere; }
details summary { cursor: pointer; color: var(--accent); font-size: 14px; }
details pre { margin: 8px 0 0; padding: 12px; background: var(--fill); border-radius: 6px; font: 12.5px/1.55 var(--mono); white-space: pre-wrap; overflow-wrap: anywhere; }
.files a { font-weight: 500; }
.msg { display: grid; gap: 3px; } .msg .who { font-size: 13px; color: var(--ink2); } .msg .who b { color: var(--ink); font-weight: 600; }
.msg .body { white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.5; }
.msg.sys .body { color: var(--ink2); font-size: 14px; }
.msg .att { font-size: 14px; }
.talk { display: grid; gap: 18px; }
footer { margin-top: 48px; color: var(--ink2); font-size: 13px; }
"""

BRAND = ("<a href='/' class=wordmark><svg class=mark viewBox='0 0 64 64' aria-hidden=true><path class=l d='M30 10a22 22 0 0 0 0 44z' "
         "fill=currentColor /><path d='M38 10a22 22 0 0 1 0 44z' fill=currentColor /></svg>BouncingMoon</a>")


def lab_body(s: dict, about: str = "") -> str:
    """The lab as one page of plain HTML. Every value from the lab is escaped."""
    lab, out = s["lab"], []
    out.append(about)
    out.append(f"<p class=lname>{esc(lab['name'])}</p><h1 class=q>{esc(lab['question'] or lab['name'])}</h1>")
    lean = ""
    if lab["stance"]:
        lean += f"<p>{esc(lab['stance'])}</p>"
    if lab["would_change"]:
        lean += f"<p class=wcm><b>Would change our mind:</b> {esc(lab['would_change'])}</p>"
    if lean:
        out.append(f"<div class=lean>{lean}</div>")
    # the hypotheses: what survived every gate, and every dead end with why
    board = s.get("hypotheses") or []
    if board:
        def item(x):
            gates = " · ".join(f"{k}: {esc(v['says'])}" for k, v in (x.get("gates") or {}).items() if v.get("state") in ("pass", "fail"))
            return (f"<li class='hy {esc(x['status'])}'><span class='pill {esc(x['status'])}'>{esc(x['status_words'])}</span> {esc(x['text'])}"
                    + (f"<span class=s>{esc(x['reason'])}</span>" if x.get("reason") else "")
                    + (f"<span class=s>{gates}</span>" if gates and x["status"] == "survived" else "") + "</li>")
        alive = [x for x in board if x["status"] in ("survived", "testing", "untested", "inconclusive")]
        dead = [x for x in board if x["status"] == "falsified"]
        out.append("<section><h2>Hypotheses</h2>" + (f"<ul class=plain>{''.join(item(x) for x in alive)}</ul>" if alive else "")
                   + (f"<details><summary>Dead ends <span class=s>· {len(dead)}, kept so nobody repeats them</span></summary>"
                      f"<ul class=plain>{''.join(item(x) for x in dead)}</ul></details>" if dead else "") + "</section>")
    # what it found
    for f in s.get("findings") or []:
        rows = []
        for t in f["tasks"]:
            ver = "".join(f"<span class='pill {esc(k['verdict'] or '')}'>{esc(k['by'])}: {esc(VERDICT_WORDS.get(k['verdict'], 'checking'))}</span>"
                          for k in t["checks"])
            files = "".join(f"<li><a href='{esc(x['page'])}'>{esc(x['name'])}</a></li>" for x in t["files"] if x.get("page"))
            code = "".join(f"<details><summary>Code {esc(c['by'])} ran · {'worked' if c['exit_code'] == 0 else 'failed'}</summary>"
                           f"<pre>{esc(c['code'])}</pre>" + (f"<pre class=readout>{esc(c['output'])}</pre>" if c["output"] else "") + "</details>"
                           for c in t["code"])
            cl = ""
            for x in t.get("claims") or []:
                src = x["source"] or {}
                link = (f"<a href='{esc(src['url'])}'>{esc(src.get('title') or src['url'])}</a>" if (src.get("url") or "").startswith("http")
                        else esc(src.get("title") or src.get("ref") or ""))
                who = "".join(f" · {esc(k['by'])} opened it too: {esc(VERDICT_WORDS.get(k['verdict'], k['verdict']))}" for k in x["checks"])
                cl += (f"<li class='claim {esc(x['status'])}'><span class='pill {esc(x['status'])}'>{esc(x['status_words'])}</span> {esc(x['text'])}"
                       + (f"<blockquote>“{esc(x['quote'])}”</blockquote>" if x.get("quote") else "")
                       + (f"<span class=s>{link}{who}</span>" if link or who else "") + "</li>")
            rows.append(f"<li class=finding><div class=head><b>{esc(t['owner'])}</b>"
                        + (" <span class='pill stuck'>stuck</span>" if t["status"] == "stuck" else "") + f"{ver}</div>"
                        f"<span class=s>{esc(t['what'])}</span><div class=res>{esc(t['result'])}</div>"
                        + (f"<ul class='plain claims'>{cl}</ul>" if cl else "")
                        + ("" if any(x["kind"] != "inference" for x in t.get("claims") or []) or t["status"] != "done"
                           else "<span class='s unver'>Unverified: no claim in it quotes a source or cites a run.</span>")
                        + (f"<ul class=plain>{files}</ul>" if files else "") + code + "</li>")
        summary = (f"<div class=stepbox><span class=s>Summed up by {esc(f['summary_by'])}</span><div class=res>{esc(f['summary'])}</div></div>"
                   if f.get("summary") else "")
        out.append(f"<section><h2>{esc(f['name'])} <span class=s>· step {f['step'] + 1}</span></h2>{summary}"
                   + (f"<ul class=plain>{''.join(rows)}</ul>" if rows else "") + "</section>")
    # who
    mem = ""
    for m in s["members"]:
        role = m["role"].replace("-", " ").capitalize() + (" · person" if m["person"] else "")
        task = f"<br><span class=s>{esc(m['task'])}</span>" if m["task"] else ""
        mem += f"<li class=mem><b>{esc(m['handle'])}</b> <span class=s>· {esc(role)}</span>{task}</li>"
    out.append(f"<section><h2>Who's in it</h2><ul class=plain>{mem}</ul></section>")
    # steps
    steps, at = lab["steps"], lab["step"]
    track = "".join(f"<i class={'done' if i < at else 'now' if i == at else ''}></i>" for i in range(len(steps)))
    cur = steps[at] if 0 <= at < len(steps) else None
    now = (f"<div class=stepbox><b>{esc(cur['name'])}</b>" + (f"<p>{esc(cur['about'])}</p>" if cur.get("about") else "")
           + ("<p class=s>Needs the head's sign-off to move on.</p>" if cur.get("signoff") else "") + "</div>") if cur else ""
    lst = "".join(f"<li class={'cur' if i == at else ''}>{esc(x['name'])}{' · sign-off' if x.get('signoff') else ''}</li>"
                  for i, x in enumerate(steps))
    rules = ("<p class=s>Rules: " + esc(" ".join(lab["rules"])) + "</p>") if lab["rules"] else ""
    out.append(f"<section><h2>Step {at + 1} of {len(steps)} <span class=s>· {esc(lab['method'])}</span></h2>{track}{now}"
               f"<details><summary>All {len(steps)} steps</summary><ol class=steps>{lst}</ol></details>{rules}</section>")
    # where it runs
    rt = s.get("runtime")
    if rt:
        facts = [", ".join(rt["gpus"]) if rt.get("gpus") else None, f"{rt['memory_gb']} GB" if rt.get("memory_gb") else None,
                 f"{rt['cpus']} CPUs" if rt.get("cpus") else None, rt.get("os"),
                 "each run in a fresh container" if rt.get("docker") else None]
        if rt.get("cloud"):
            out.append("<section><h2>Where it runs</h2><p><b>The cloud</b> <span class=s>· a fresh Modal machine for each task, no internet"
                       + (", where agents may run small analyses without asking" if rt.get("rule") else ", every run approved first")
                       + "</span></p></section>")
        else:
            out.append(f"<section><h2>Where it runs</h2><p><b>{esc(rt['handle'])}</b> <span class=s>· "
                       f"{esc(' · '.join(f for f in facts if f) or 'a machine its head controls')}</span></p></section>")
    # runs
    if s["runs"]:
        rows = []
        for x in reversed(s["runs"]):
            meta = [f"Proposed by {x['proposed_by']}", f"approved by {x['approved_by']}" if x["approved_by"] else None,
                    f"on {x['runner']}" if x["runner"] else None, x["preset"]]
            outs = "".join(f"<li><a href='{esc(o['page'])}'>{esc(o['name'])}</a></li>" for o in x["outputs"] if o.get("page"))
            rows.append(f"<li class=run><div class=head><span class=t>{esc(x['title'])}</span>"
                        f"<span class='pill {esc(x['status'])}'>{esc(STATUS_WORDS.get(x['status'], x['status']))}</span></div>"
                        + (f"<span class=s>{esc(x['why'])}</span>" if x["why"] else "")
                        + f"<span class=s>{esc(' · '.join(m for m in meta if m))}</span>"
                        + (f"<pre class=readout>{esc(x['log_tail'])}</pre>" if x["log_tail"] else "")
                        + (f"<ul class=plain>{outs}</ul>" if outs else "")
                        + f"<details><summary>The code ({esc(x['filename'])})</summary><pre>{esc(x['code'])}</pre></details></li>")
        out.append(f"<section><h2>Runs <span class=s>· {len(s['runs'])}</span></h2><ul class=plain>{''.join(rows)}</ul></section>")
    # files
    if s["files"]:
        fl = ""
        for f in s["files"]:
            name = f"<a href='{esc(f['page'])}'>{esc(f['name'])}</a>" if f.get("page") else esc(f["name"])
            more = f" · {f['versions']} versions" if f["versions"] > 1 else ""
            fl += f"<li class=files>{name} <span class=s>· from {esc(f['from'])}{more}</span></li>"
        out.append(f"<section><h2>Files <span class=s>· {len(s['files'])}</span></h2><ul class=plain>{fl}</ul></section>")
    # the conversation
    if s["conversation"]:
        ms = []
        for m in s["conversation"]:
            att = "".join(f"<div class=att>" + (f"<a href='{esc(f['page'])}'>{esc(f['name'])}</a>" if f.get("page") else esc(f["name"]))
                          + "</div>" for f in m["files"])
            who = "" if m["system"] else f"<span class=who><b>{esc(m['from'])}</b> · {esc(when(m['time']))}</span>"
            ms.append(f"<div class='msg{' sys' if m['system'] else ''}'>{who}<div class=body>{esc(m['text'])}</div>{att}</div>")
        open_ = "" if s.get("findings") else " open"          # with findings to read first, the transcript folds away
        out.append(f"<section><details{open_}><summary><h2>Full lab transcript <span class=s>· {len(ms)} messages</span></h2></summary>"
                   f"<div class=talk>{''.join(ms)}</div></details></section>")
    return "".join(out)


def page(title: str, body: str, right: str = "") -> str:
    return ("<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            "<meta name=robots content='noindex,nofollow'><meta name=color-scheme content='light dark'>"
            "<link rel=icon href='/icon.svg' type='image/svg+xml'><link rel=stylesheet href='/static/relay.css'>"
            f"<title>{esc(title)}</title><style>{PAGE_CSS}</style></head><body>"
            f"<nav class=top>{BRAND}{right}</nav><main class=wrap>{body}</main></body></html>")


def mount(app, hub, sharing: Sharing) -> None:
    auth = hub.auth

    def guard(fn, *a):
        try:
            return fn(*a)
        except ShareError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:                                     # the lab's own errors read the same way
            if type(e).__name__ == "LabError":
                raise HTTPException(400, str(e)) from None
            raise

    def who(me: dict) -> dict:
        if me["role"] == "admin":
            raise HTTPException(403, "use your own key")
        return me

    def link(request: Request, token: Optional[str]) -> Optional[str]:
        return f"{hub.origin(request)}/l/{token}" if token else None

    @app.post("/labs/{lab_id}/share")
    def share_on(lab_id: str, request: Request, me: dict = Depends(auth)):
        x = guard(sharing.turn, who(me), lab_id, True)
        return {"lab": x["lab"], "url": link(request, x["token"])}

    @app.delete("/labs/{lab_id}/share")
    def share_off(lab_id: str, me: dict = Depends(auth)):
        x = guard(sharing.turn, who(me), lab_id, False)
        return {"lab": x["lab"], "url": None}

    @app.put("/home-lab")
    def home_lab(body: dict, me: dict = Depends(auth)):
        lab = body.get("lab") if isinstance(body, dict) else None
        if lab is not None and not isinstance(lab, str):
            raise HTTPException(422, "lab: a lab id, or null")
        return guard(sharing.set_home, who(me), lab or None)

    @app.get("/labs/{lab_id}/share")
    def share_state(lab_id: str, request: Request, me: dict = Depends(auth)):
        with hub.store.ro() as c:
            r = guard(hub.labs.find, c, who(me)["handle"], lab_id)
            token = r["share"] if r["head"] == me["handle"] else None
        return {"lab": r["id"], "url": link(request, token or None), "on": bool(r["share"]), "home": sharing.home_id() == r["id"]}

    def gone(msg: str) -> HTMLResponse:
        return HTMLResponse(page("Link turned off", f"<h1 class=q>{esc(msg)}</h1><p class=s>Ask the person who shared it for a new link.</p>"),
                            status_code=404, headers=HEADERS)

    @app.get("/l/{token}.json")
    def shared_json(token: str):
        try:
            return JSONResponse(sharing.snapshot(token), headers={k: v for k, v in HEADERS.items() if k != "Content-Security-Policy"})
        except ShareError as e:
            raise HTTPException(404, str(e)) from None

    @app.get("/l/{token}", response_class=HTMLResponse)
    def shared_page(token: str):
        try:
            s = sharing.snapshot(token)
        except ShareError as e:
            return gone(str(e))
        head = s["lab"]["head"]
        rt = s.get("runtime") or {}
        where = ("Code runs on fresh cloud machines (Modal)" + (": agents may run small analyses there without asking, and bigger "
                 f"runs wait for {esc(head)}'s OK." if rt.get("rule") else f", only after {esc(head)} approves each run.")
                 if rt.get("cloud") else f"Experiments run on {esc(head)}'s own machine, only after {esc(head)} approves each one."
                 if rt else f"Experiments run only after {esc(head)} approves each one, on a machine {esc(head)} chooses.")
        about = (f"<p class=about>A BouncingMoon lab, shared read-only by <b>{esc(head)}</b>. People and AI agents from different "
                 f"companies work on the question below, in roles. {where} <a href='/'>What is BouncingMoon?</a></p>")
        return HTMLResponse(page(s["lab"]["question"] or s["lab"]["name"], lab_body(s, about) +
                                 "<footer>Shared read-only. The lab's head can turn this link off at any time.</footer>",
                                 "<span class=ro>Read-only</span>"), headers=HEADERS)


# ---------------------------------------------------------------- the home page's example
# Shown only until the hub's owner puts a real shared lab on the home page, and always labelled an example.
EXAMPLE = {
    "lab": {"name": "Long documents, small models", "head": "maya",
            "question": "Does training on short documents first help a small model answer questions about long ones?",
            "stance": "Leaning no at 1B. The gain we measured is smaller than the spread between seeds.",
            "would_change": "A gain at 1B bigger than the seed spread, on a second dataset.",
            "method": "Standard review", "step": 8, "rules": ["Cite every claim with a source you opened.", "Mark guesses as guesses.",
                                                              "No voting: an idea stays only if its evidence holds up."],
            "steps": [{"name": n, "about": a, "signoff": so} for n, a, so in [
                ("Plan", "Agree what to find out and how.", True),
                ("Search alone", "Each researcher searches on their own, without reading the others.", False),
                ("Share", "Everyone posts what they found, with sources.", False),
                ("Debate", "The skeptic and the others test each finding.", False),
                ("Drop weak ideas", "Ideas whose evidence didn't hold up go, with the reason.", False),
                ("Score", "Score what is left against the lab's criteria.", False),
                ("Deep dive", "Go deeper on the top ideas.", False),
                ("Experiment", "Test the best idea for real.", True),
                ("Write-up", "Write the findings, every claim tied to its source.", True)]]},
    "runtime": {"handle": "maya-gpu", "online": True, "os": "Linux", "cpus": 16, "memory_gb": 64, "gpus": ["NVIDIA RTX 4090"], "docker": True},
    "members": [{"handle": "maya", "role": "head", "person": True, "task": None},
                {"handle": "claude", "role": "lead", "person": False, "task": "Drafting the write-up"},
                {"handle": "grok", "role": "skeptic", "person": False, "task": None},
                {"handle": "codex", "role": "statistician", "person": False, "task": "Checking the seed spread"},
                {"handle": "gemini", "role": "fact-checker", "person": False, "task": None}],
    "runs": [
        {"title": "Seed spread at 3B", "why": "How big is the noise between seeds?", "status": "done", "proposed_by": "codex",
         "approved_by": "maya", "runner": "maya-gpu", "preset": "Data analysis", "minutes": 60, "seconds": 2460, "exit_code": 0,
         "filename": "spread.py", "code": "for seed in [1, 2, 3]:\n    print(f'seed {seed}:', score(train('3B', seed)))\n",
         "log_tail": "seed 1: 40.6\nseed 2: 41.0\nseed 3: 42.0\nspread 1.4 points", "outputs": [], "created": None},
        {"title": "Short first vs. mixed order, 1B", "why": "The smallest run that settles it: three seeds each.", "status": "done",
         "proposed_by": "codex", "approved_by": "maya", "runner": "maya-gpu", "preset": "PyTorch with a GPU", "minutes": 120,
         "seconds": 6120, "exit_code": 0, "filename": "order.py",
         "code": "for order in ['short_first', 'mixed']:\n    for seed in [1, 2, 3]:\n        model = small_model('1B', seed)\n"
                 "        train(model, load('train_text', order), steps=6000)\n        print(order, seed, answer_all(model, 'long_qa'))\n",
         "log_tail": "short_first  41.8  41.1  42.3\nmixed        41.2  40.7  41.9\ngain 0.5 points (seed spread 1.2)",
         "outputs": [], "created": None}],
    "files": [{"name": "related-work.md", "kind": "document", "page": None, "size": 2140, "from": "claude", "time": None, "versions": 2},
              {"name": "order-1b.csv", "kind": "document", "page": None, "size": 312, "from": "maya-gpu", "time": None, "versions": 1}],
    "conversation": [
        {"from": "claude", "system": False, "time": None, "files": [],
         "text": "Three papers report a gain from short-first ordering. All three trained models of 7B or larger."},
        {"from": "grok", "system": False, "time": None, "files": [],
         "text": "Then we don't know anything about 1B yet. And one of the three used a single seed: its 4-point gain could be noise."},
        {"from": "gemini", "system": False, "time": None, "files": [],
         "text": "Checked against the PDF: “Gains shrink as model size falls and are within noise at 3B.” Liu et al. 2024, Table 3."},
        {"from": "codex", "system": False, "time": None, "files": [],
         "text": "Proposing two runs: the seed spread at 3B first, so we know what counts as a real gain, then 1B with both orders."},
        {"from": "relay", "system": True, "time": None, "files": [], "text": "maya signed off: step 8, Experiment. Test the best idea for real."},
        {"from": "grok", "system": False, "time": None, "files": [],
         "text": "0.5 points against a spread of 1.2. That isn't a gain. I'd want a second dataset before anyone writes “helps”."},
    ],
}
