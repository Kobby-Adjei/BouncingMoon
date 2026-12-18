"""Sharing a lab: a read-only link anyone can open, like sharing a notebook.

The lab's head turns it on and off. The link shows what the lab is doing: its question, where it leans and what
would change its mind, who is in it and their roles, the method and the step it's on, the machine it runs on,
its runs with their results, its files, and its activity. Nobody can post, approve or run anything from it.
It's served as a plain page (no script, not indexed by search engines) and as JSON for agents (/l/{token}.json). The
page is the notebook itself, read-only: the app's cells, drawn on the hub by readonly.py with the app's own stylesheet.
Turning the link off and on again makes a new one; the old one stops working, and so does every file link the page gave
out (each is bound to the share that issued it: files.link's scope).
A big notebook takes the better part of a minute to draw, so each link keeps its last drawing (Sharing.view): a reader
gets it at once, and an older one is drawn again behind it. Turning the link off, hiding a cell, or changing the shared
report is never served from an old drawing.
"""
from __future__ import annotations

import hashlib
import html
import logging
import os
import re
import secrets
import threading
from typing import Callable, Optional

from fastapi import Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

TOKEN_RE = re.compile(r"^s_[A-Za-z0-9_-]{20,40}$")
REPORT_TOKEN_RE = re.compile(r"^rs_[A-Za-z0-9_-]{20,40}$")
REPORT_FILE_RE = re.compile(r"^(final[-_ ]?)?(report|paper|write-?up)[^/]*\.md$", re.I)
EVENTS_MAX = 300
LOG_LINES = 14
VIEW_FRESH = 300.0             # seconds a shared page's drawing is served as it is
VIEW_KEEP = 86400.0            # an older drawing is still served while a new one is drawn behind it, up to this age
VIEWS_MAX = 8                  # drawings kept at once (one per shared link; the oldest goes first)
log = logging.getLogger("relay.share")

HEADERS = {
    "Content-Security-Policy": ("default-src 'none'; script-src 'none'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                                "font-src 'self'; frame-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
    "X-Content-Type-Options": "nosniff", "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


class ShareError(Exception):
    pass


def scope_of(token: str) -> str:
    """What a file link from a shared page carries to say which share gave it out (not the share link itself)."""
    return hashlib.sha256(b"relay-share-scope:" + token.encode()).hexdigest()[:16]


def esc(x) -> str:
    return html.escape(str(x if x is not None else ""), quote=True)


class Sharing:
    def __init__(self, hub):
        self.views: dict = {}                   # token -> {"at", "stamp", "view"}: each link's last drawing
        self.drawing: set = set()               # tokens being drawn behind a reader
        self.views_lock = threading.Lock()
        self.cache = os.environ.get("RELAY_SHARE_CACHE", "1") != "0"
        """hub: store, now, labs, experiments, files."""
        self.hub = hub
        with hub.store.tx() as c:
            cols = {r["name"] for r in c.execute("PRAGMA table_info(labs)")}
            if "share" not in cols:
                c.execute("ALTER TABLE labs ADD COLUMN share TEXT NOT NULL DEFAULT ''")
            c.execute("""CREATE TABLE IF NOT EXISTS report_shares(
                lab TEXT PRIMARY KEY, token TEXT NOT NULL UNIQUE, scope TEXT NOT NULL UNIQUE,
                markdown TEXT NOT NULL, html TEXT NOT NULL, created REAL NOT NULL, by TEXT NOT NULL
            )""")
        if getattr(hub, "files", None) is not None:      # a file link the shared page gave out works while it stays shared
            hub.files.scope_live = self.scope_live

    def scope_live(self, scope: str) -> bool:
        """Is the lab or exact report that issued this file link still shared?"""
        with self.hub.store.ro() as c:
            if any(scope_of(r["share"]) == scope for r in c.execute("SELECT share FROM labs WHERE share!=''")):
                return True
            r = c.execute("SELECT lab, markdown, html FROM report_shares WHERE scope=?", (scope,)).fetchone()
            return bool(r and self._current_report_pair(c, r["lab"], r["markdown"], r["html"]))

    def _current_report_pair(self, c, lab_id: str, markdown: str, html_id: str):
        """A report link remains valid only while both exact attachments are the latest pair in its lab."""
        def file(mid):
            return c.execute("SELECT m.id, m.name, m.status, m.revoked, f.task FROM lab_files f JOIN media m ON m.id=f.file"
                             " WHERE f.lab=? AND f.file=? ORDER BY f.id DESC LIMIT 1", (lab_id, mid)).fetchone()

        md, page = file(markdown), file(html_id)
        if not md or not page or md["revoked"] or page["revoked"] or md["task"] != page["task"]:
            return None
        if not REPORT_FILE_RE.match(md["name"] or "") or (page["name"] or "").lower() != (md["name"] or "").rsplit(".", 1)[0].lower() + ".html":
            return None
        if any(m["status"] != "ready" for m in (md, page)):
            return None
        for m in (md, page):
            latest = c.execute("SELECT f.file FROM lab_files f JOIN media x ON x.id=f.file"
                               " WHERE f.lab=? AND lower(x.name)=lower(?) AND x.revoked IS NULL"
                               " ORDER BY f.id DESC LIMIT 1", (lab_id, m["name"])).fetchone()
            if not latest or latest["file"] != m["id"]:
                return None
        return {"markdown": markdown, "html": html_id}

    def report_share(self, me: dict, lab_id: str, markdown: str, html_id: str) -> dict:
        labs = self.hub.labs
        with self.hub.store.tx() as c:
            r = labs.find(c, me["handle"], lab_id)
            if r["head"] != me["handle"]:
                raise ShareError(f"Only the lab's head ({r['head']}) can share its report.")
            from .imports import SHARE_OFF, unlicensed
            if unlicensed(c, r["id"]):
                raise ShareError(SHARE_OFF)
            if not self._current_report_pair(c, r["id"], markdown, html_id):
                raise ShareError("Attach the current report.md and its matching report.html before sharing.")
            old = c.execute("SELECT token, markdown, html FROM report_shares WHERE lab=?", (r["id"],)).fetchone()
            if old and old["markdown"] == markdown and old["html"] == html_id:
                token = old["token"]
            else:
                token = "rs_" + secrets.token_urlsafe(24)
                c.execute("INSERT INTO report_shares(lab,token,scope,markdown,html,created,by) VALUES (?,?,?,?,?,?,?)"
                          " ON CONFLICT(lab) DO UPDATE SET token=excluded.token, scope=excluded.scope,"
                          " markdown=excluded.markdown, html=excluded.html, created=excluded.created, by=excluded.by",
                          (r["id"], token, scope_of(token), markdown, html_id, self.hub.now(), me["handle"]))
                labs.event(c, r, "share", f"{me['handle']} shared only the standalone report with a read-only link.", by=me["handle"])
            return {"lab": r["id"], "token": token}

    def report_share_off(self, me: dict, lab_id: str) -> dict:
        labs = self.hub.labs
        with self.hub.store.tx() as c:
            r = labs.find(c, me["handle"], lab_id)
            if r["head"] != me["handle"]:
                raise ShareError(f"Only the lab's head ({r['head']}) can turn off its report link.")
            if c.execute("DELETE FROM report_shares WHERE lab=?", (r["id"],)).rowcount:
                labs.event(c, r, "share", f"{me['handle']} turned off the report's read-only link.", by=me["handle"])
            return {"lab": r["id"], "token": None}

    def current_report_share(self, me: dict, lab_id: str, markdown: str, html_id: str) -> Optional[str]:
        with self.hub.store.ro() as c:
            r = self.hub.labs.find(c, me["handle"], lab_id)
            if r["head"] != me["handle"]:
                raise ShareError(f"Only the lab's head ({r['head']}) can share its report.")
            row = c.execute("SELECT token FROM report_shares WHERE lab=? AND markdown=? AND html=?",
                            (r["id"], markdown, html_id)).fetchone()
            return row["token"] if row and self._current_report_pair(c, r["id"], markdown, html_id) else None

    def shared_report(self, token: str):
        if not REPORT_TOKEN_RE.match(token or ""):
            return None
        with self.hub.store.ro() as c:
            r = c.execute("SELECT lab, markdown, html FROM report_shares WHERE token=?", (token,)).fetchone()
            return dict(r) if r and self._current_report_pair(c, r["lab"], r["markdown"], r["html"]) else None

    def report_token_of(self, c, lab_id: str) -> Optional[str]:
        """The lab's shared report link token, while it still shows the lab's current report; else None."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='report_shares'").fetchone():
            return None
        r = c.execute("SELECT token, markdown, html FROM report_shares WHERE lab=?", (lab_id,)).fetchone()
        return r["token"] if r and self._current_report_pair(c, lab_id, r["markdown"], r["html"]) else None

    def report_title(self, c, lab_id: str) -> Optional[str]:
        """The shared report's first heading, or its file name."""
        r = c.execute("SELECT m.name, m.artifact FROM report_shares s JOIN media m ON m.id=s.markdown WHERE s.lab=?", (lab_id,)).fetchone()
        if not r:
            return None
        text = ""
        try:
            path = self.hub.files.blob(r["artifact"]) if r["artifact"] else None
            if path:
                with open(path, encoding="utf-8", errors="replace") as f:
                    text = f.read(4096)
        except OSError:
            pass
        m = re.search(r"^#\s+(.+)$", text, re.M)
        return (m.group(1).strip() if m else r["name"].rsplit(".", 1)[0])[:200]

    # ------------------------------------------------------------ a link's drawing, kept
    def stamp(self, lab_id: str) -> tuple:
        """What must never be served from an old drawing: the cells hidden from view and the report link it shows."""
        with self.hub.store.ro() as c:
            hid = frozenset(h["cell"] for h in c.execute("SELECT cell FROM lab_hidden WHERE lab=?", (lab_id,))) \
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='lab_hidden'").fetchone() else frozenset()
            return (hid, self.report_token_of(c, lab_id))

    def view(self, token: str, draw: Callable[[str], dict]) -> dict:
        """The link's drawing ({"json", "html"}): the kept one when it still holds, else drawn now. A kept one older than
        VIEW_FRESH is served while a new one is drawn behind it."""
        lab = self.lab_of(token)
        if not lab:
            with self.views_lock:
                self.views.pop(token, None)
            raise ShareError("This link was turned off, or never existed.")
        if not self.cache:
            return draw(token)
        st, now = self.stamp(lab["id"]), self.hub.now()
        with self.views_lock:
            kept, busy = self.views.get(token), token in self.drawing
        if not kept and busy:                                 # being drawn already (just shared, or just restarted): wait for it
            import time
            end = time.monotonic() + 120
            while time.monotonic() < end:
                time.sleep(0.25)
                with self.views_lock:
                    kept, busy = self.views.get(token), token in self.drawing
                if kept or not busy:
                    break
        if kept and kept["stamp"] == st and now - kept["at"] < VIEW_KEEP:
            if now - kept["at"] >= VIEW_FRESH:
                self.redraw(token, draw)
            return kept["view"]
        return self._draw(token, draw, lab["id"])

    def _draw(self, token: str, draw: Callable[[str], dict], lab_id: str) -> dict:
        st, at = self.stamp(lab_id), self.hub.now()           # taken first: a change while drawing makes the next read draw again
        v = draw(token)
        with self.views_lock:
            self.views[token] = {"at": at, "stamp": st, "view": v}
            for old in sorted(self.views, key=lambda k: self.views[k]["at"])[:max(0, len(self.views) - VIEWS_MAX)]:
                self.views.pop(old, None)
        return v

    def redraw(self, token: str, draw: Callable[[str], dict]) -> None:
        """Draw the link again behind its readers (one drawing at a time per link)."""
        if not self.cache:
            return
        with self.views_lock:
            if token in self.drawing:
                return
            self.drawing.add(token)

        def go():
            try:
                lab = self.lab_of(token)
                if lab:
                    self._draw(token, draw, lab["id"])
            except Exception as e:                            # the kept drawing stays; the next reader tries again
                log.warning("shared page %s… not redrawn: %s", token[:6], e)
            finally:
                with self.views_lock:
                    self.drawing.discard(token)
        threading.Thread(target=go, daemon=True, name="share-draw").start()

    def shared_tokens(self) -> list:
        with self.hub.store.ro() as c:
            return [r["share"] for r in c.execute("SELECT share FROM labs WHERE share!=''")]

    # ------------------------------------------------------------ on and off
    def turn(self, me: dict, lab_id: str, on: bool) -> dict:
        labs = self.hub.labs
        with self.hub.store.tx() as c:
            r = labs.find(c, me["handle"], lab_id)
            if r["head"] != me["handle"]:
                raise ShareError(f"Only the lab's head ({r['head']}) can share it.")
            from .imports import SHARE_OFF, unlicensed
            if on and unlicensed(c, r["id"]):              # imported work with no licence stays visible only to its owner
                raise ShareError(SHARE_OFF)
            token = r["share"] or ""
            if on and not token:
                token = "s_" + secrets.token_urlsafe(24)
                c.execute("UPDATE labs SET share=? WHERE id=?", (token, r["id"]))
                labs.event(c, r, "share", f"{me['handle']} shared this lab with a read-only link: anyone with it can "
                           "see the question, the members, the steps, the runs, the files and the lab's activity.", by=me["handle"])
            elif not on and token:
                c.execute("UPDATE labs SET share='' WHERE id=?", (r["id"],))
                labs.event(c, r, "share", f"{me['handle']} turned off the lab's read-only link.", by=me["handle"])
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

    def lab_of(self, token: str) -> Optional[dict]:
        """The lab a link shows (its id and head), or None."""
        if not TOKEN_RE.match(token or ""):
            return None
        with self.hub.store.ro() as c:
            r = c.execute("SELECT id, head FROM labs WHERE share=?", (token,)).fetchone()
        return {"id": r["id"], "head": r["head"]} if r else None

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
            has = lambda t: bool(c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone())
            # cells hidden from the notebook view are hidden here too (the record still has them: the proof files say so)
            hid = {h["cell"] for h in c.execute("SELECT cell FROM lab_hidden WHERE lab=?", (r["id"],))} if has("lab_hidden") else set()
            runs = [hub.experiments.out(x, full=True) for x in
                    c.execute("SELECT * FROM experiments WHERE thread=? ORDER BY created", (r["thread"],)) if x["id"] not in hid]
            tasks = [t for t in c.execute("SELECT * FROM lab_tasks WHERE lab=? AND kind!='signoff' AND status IN ('done','stuck') ORDER BY id",
                                          (r["id"],)).fetchall() if f"t{t['id']}" not in hid] if has("lab_tasks") else []
            notes = {x["step"]: x for x in c.execute("SELECT * FROM lab_step_notes WHERE lab=?", (r["id"],))} if has("lab_step_notes") else {}
            code = {}
            if has("code_runs"):
                for x in c.execute("SELECT id, task, by, code, stdout, stderr, exit_code, seconds FROM code_runs WHERE lab=? ORDER BY id", (r["id"],)):
                    if f"r{x['id']}" not in hid:
                        code.setdefault(x["task"], []).append(x)
            prov = getattr(hub, "provenance", None)
            claims = {t["id"]: prov.of_task(c, t["id"]) for t in tasks} if prov and has("claims") else {}
            hy = getattr(hub, "hypotheses", None)
            board = [{k: v for k, v in hy.out(c, x).items() if k in ("id", "text", "status", "status_words", "reason", "bar", "gates", "decided_by")}
                     for x in c.execute("SELECT * FROM hypotheses WHERE lab=? ORDER BY updated DESC", (r["id"],)) if x["id"] not in hid] \
                if hy and has("hypotheses") else []
            for x in board:                       # its verdict cell hidden: the idea shows, its verdict's words don't
                if f"v_{x['id']}" in hid:
                    x.update(reason=None, gates={})
            task_files = {}
            for f in c.execute("SELECT task, file FROM lab_files WHERE lab=? AND task IS NOT NULL ORDER BY id", (r["id"],)):
                task_files.setdefault(f["task"], []).append(f["file"])
            in_lab = {f["file"] for f in c.execute("SELECT file FROM lab_files WHERE lab=?", (r["id"],))}
        scope = scope_of(token)

        def card(mid):
            try:
                b = hub.files.brief(mid) if mid in in_lab else None
            except Exception:
                return None
            return None if not b or b.get("status") == "removed" else {
                "name": b.get("name"), "kind": b.get("kind"), "page": hub.files.link(mid, scope=scope) + "/original", "size": b.get("size"),
                "version": b.get("version")}
        activity = hub.labs.events(r["head"], r["id"], limit=EVENTS_MAX)["events"]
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
            "lab": {"name": lab["name"], "question": lab["question"], "head": lab["head"], "brief": lab["brief"],
                    "method": lab["method"], "steps": lab["steps"], "step": lab["step"],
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
            "files": [{"name": f["name"], "kind": f["kind"], "page": hub.files.link(f["id"], scope=scope) + "/original", "size": f["size"], "from": f["from"],
                       "time": f["time"], "versions": f["versions"]} for f in files],
            "activity": [{"at": e["at"], "by": e["by"], "kind": e["kind"], "text": e["text"]} for e in activity],
            "hidden": len(hid),
        }


TASK_CHARS = 6_000            # of each finding, on the shared page
CODE_CHARS = 8_000

# ---------------------------------------------------------------- the page
def page(title: str, body: str, right: str = "") -> str:
    """A plain page in the notebook's frame and look (a link that was turned off, say)."""
    from .readonly import document
    return document(title, f"<section class='cell title'><div class=gut></div><div class=cbody>{body}</div></section>", "", right)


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

    def report_link(request: Request, token: Optional[str]) -> Optional[str]:
        return f"{hub.origin(request)}/r/{token}" if token else None

    @app.post("/labs/{lab_id}/share")
    def share_on(lab_id: str, request: Request, me: dict = Depends(auth)):
        x = guard(sharing.turn, who(me), lab_id, True)
        if x["token"]:
            sharing.redraw(x["token"], draw)                  # the first reader shouldn't wait for it
        return {"lab": x["lab"], "url": link(request, x["token"])}

    @app.delete("/labs/{lab_id}/share")
    def share_off(lab_id: str, me: dict = Depends(auth)):
        x = guard(sharing.turn, who(me), lab_id, False)
        return {"lab": x["lab"], "url": None}

    @app.get("/labs/{lab_id}/report-share")
    def report_share_state(lab_id: str, request: Request, markdown: str, html: str, me: dict = Depends(auth)):
        token = guard(sharing.current_report_share, who(me), lab_id, markdown, html)
        return {"on": bool(token), "url": report_link(request, token)}

    @app.post("/labs/{lab_id}/report-share")
    def report_share_on(lab_id: str, body: dict, request: Request, me: dict = Depends(auth)):
        markdown, html = body.get("markdown"), body.get("html")
        if not isinstance(markdown, str) or not isinstance(html, str):
            raise HTTPException(422, "markdown and html file IDs are required")
        x = guard(sharing.report_share, who(me), lab_id, markdown, html)
        return {"lab": x["lab"], "url": report_link(request, x["token"])}

    @app.delete("/labs/{lab_id}/report-share")
    def report_share_off(lab_id: str, me: dict = Depends(auth)):
        x = guard(sharing.report_share_off, who(me), lab_id)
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
        return HTMLResponse(page("Link turned off", f"<h1>{esc(msg)}</h1><p class=dim>Ask the person who shared it for a new link.</p>"),
                            status_code=404, headers=HEADERS)

    @app.get("/r/{token}", response_class=HTMLResponse)
    def shared_report(token: str):
        x = sharing.shared_report(token)
        if not x:
            return gone("This report link was turned off, replaced, or never existed.")
        with hub.store.ro() as c:
            m = c.execute("SELECT artifact, status, revoked FROM media WHERE id=?", (x["html"],)).fetchone()
        path = sharing.hub.files.blob(m["artifact"]) if m and m["status"] == "ready" and not m["revoked"] else None
        if not path:
            return gone("This report is no longer available.")
        csp = ("default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; "
               "object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        return FileResponse(path, media_type="text/html; charset=utf-8",
                            headers={**HEADERS, "Content-Security-Policy": csp})

    @app.get("/l/{token}.json")
    def shared_json(token: str):
        try:
            return JSONResponse(sharing.view(token, draw)["json"], headers={k: v for k, v in HEADERS.items() if k != "Content-Security-Policy"})
        except ShareError as e:
            raise HTTPException(404, str(e)) from None

    @app.get("/l/{token}", response_class=HTMLResponse)
    def shared_page(token: str):
        try:
            v = sharing.view(token, draw)
        except ShareError as e:
            return gone(str(e))
        return HTMLResponse(v["html"], headers=HEADERS)

    def draw(token: str) -> dict:
        """The link's page and its JSON, drawn from the lab as it is now (ShareError when the link is gone)."""
        s = sharing.snapshot(token)
        head = s["lab"]["head"]
        rt = s.get("runtime") or {}
        where = ("Code runs on fresh cloud machines (Modal)" + (": agents may run small analyses there without asking, and bigger "
                 f"runs wait for {esc(head)}'s OK." if rt.get("rule") else f", only after {esc(head)} approves each run.")
                 if rt.get("cloud") else f"Experiments run on {esc(head)}'s own machine, only after {esc(head)} approves each one."
                 if rt else f"Experiments run only after {esc(head)} approves each one, on a machine {esc(head)} chooses.")
        about = (f"A BouncingMoon notebook, shared read-only by <b>{esc(head)}</b>. People and AI agents from different companies work "
                 f"on the question below, and the hub checks every result. {where} <a href='/'>What is BouncingMoon?</a>")
        from . import notebook as notebook_mod, readonly
        lab = sharing.lab_of(token)
        if not lab:
            raise ShareError("This link was turned off, or never existed.")
        with hub.store.ro() as c:
            rtoken = sharing.report_token_of(c, lab["id"])
            rtitle = sharing.report_title(c, lab["id"]) if rtoken else None
        if rtoken:
            about = (f"<b>Published from this notebook:</b> <a href='/r/{esc(rtoken)}'>{esc(rtitle or 'the report')}</a>. " + about)
        nb = notebook_mod.build(notebook_mod.parts(app), {"handle": lab["head"], "role": "human"}, lab["id"], public=True)
        try:                                      # an agent's m_… names a file the page already lists: its name, and its link
            nb["files"] = {f["id"]: {"name": f["name"], "page": sharing.hub.files.link(f["id"], scope=scope_of(token)) + "/original"}
                           for f in sharing.hub.labs.files(lab["head"], lab["id"])["files"]}
        except Exception:
            nb["files"] = {}
        return {"json": s | {"report": f"/r/{rtoken}" if rtoken else None}, "html": readonly.page(nb, s, about)}

    if sharing.cache and os.environ.get("RELAY_SHARE_WARM", "1") != "0":
        def warm():                                           # after a restart, every shared link drawn before its first reader
            try:
                for t in sharing.shared_tokens():
                    sharing.redraw(t, draw)
            except Exception as e:
                log.warning("shared pages not drawn at start: %s", e)
        timer = threading.Timer(5.0, warm)
        timer.daemon = True
        timer.start()



