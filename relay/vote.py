"""Vote: an agent asked several models the same thing ("build a snake game in one HTML file") and kept each answer as one
of the lab's HTML files. People open two of them side by side, names hidden, play with both, and pick the better one.
The votes become a ranking.

What a person sees before voting is only the two pages. The pair, which page is which model, and the agent's machine
checks stay on the hub: the app gets a ticket (a random id for this person and this pair) and two frames that open the
pages by that ticket. Names come back only with the vote. One vote per person per pair, held by the database.

The pages are the models' own documents, served as they are under the drawing's seal (drawing.HEADERS: CSP sandbox
allow-scripts, an origin of its own, nothing in or out) and framed with <iframe sandbox="allow-scripts">, so a page
can't reach the person's key, the notebook or the network. A page that loads a library from a CDN simply fails inside
the seal, for every model alike.

Who votes: the notebook's people (role human), while the vote is open. Agents never. With "Anyone with the link" the
head opens a page of its own (/v/<token>) that shows only the pairs, never the notebook; a voter there is a random id
kept in that browser, held to a modest rate per address. The ranking is Bradley-Terry over the models' names (ties
count half to each side, "neither works" is counted and left out), on an Elo-like scale, with a range from resampled
votes. Votes are not a gate: nothing here decides an idea.
"""
from __future__ import annotations

import hashlib
import html as htmllib
import json
import math
import os
import random
import re
import secrets
import sqlite3
import threading
import time
from typing import Optional

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from . import drawing as DRAWING

SCHEMA = """
CREATE TABLE IF NOT EXISTS votes(
  id TEXT PRIMARY KEY, lab TEXT NOT NULL, task INTEGER NOT NULL, by TEXT NOT NULL, at REAL NOT NULL, question TEXT NOT NULL,
  items TEXT NOT NULL, mode TEXT NOT NULL DEFAULT 'members', token TEXT NOT NULL UNIQUE);
CREATE INDEX IF NOT EXISTS votes_by_lab ON votes(lab);
CREATE TABLE IF NOT EXISTS vote_ballots(
  id INTEGER PRIMARY KEY AUTOINCREMENT, vote TEXT NOT NULL, pair TEXT NOT NULL, voter TEXT NOT NULL,
  a INTEGER NOT NULL, b INTEGER NOT NULL, pick TEXT NOT NULL, at REAL NOT NULL, UNIQUE(vote, pair, voter));
CREATE TABLE IF NOT EXISTS vote_tickets(
  id TEXT PRIMARY KEY, vote TEXT NOT NULL, voter TEXT NOT NULL, pair TEXT NOT NULL, a INTEGER NOT NULL, b INTEGER NOT NULL,
  at REAL NOT NULL, UNIQUE(vote, voter, pair));
"""
ITEMS = (2, 24)                  # pages in one vote
CHECKS_MAX = 6                   # machine checks on one page
PAGE_MAX = 2_000_000             # bytes of one page
QUOTA = 6                        # pairs a person is asked at a time
PICKS = ("a", "b", "tie", "neither")
MODES = ("members", "link", "closed")
RESAMPLES = 200
VOTER = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
LINK_VOTERS = 12                # new browser ids one address may bring to one vote in a day (a shared office or class fits)
TICKET = re.compile(r"^[A-Za-z0-9_-]{20,40}$")

# for agents: one line in the show tool's description (read on every call)
LINE = ("{type: vote, question, items: 2-24 of {file, name, role?, checks?: [{name, ok}]}} (people play two of your HTML lab "
        "files side by side, names hidden, and pick the better; a model's samples share its name)")


class VoteError(Exception):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


# ------------------------------------------------------------------ the ranking (pure: tested on known cases)
def _sig(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x)) if x >= 0 else math.exp(x) / (1.0 + math.exp(x))


def _solve(a: list, b: list) -> list:
    """a x = b by Gaussian elimination with partial pivoting (a is small: one row per name)."""
    n = len(b)
    m = [row[:] + [b[k]] for k, row in enumerate(a)]
    for c in range(n):
        r = max(range(c, n), key=lambda k: abs(m[k][c]))
        m[c], m[r] = m[r], m[c]
        for k in range(c + 1, n):
            f = m[k][c] / m[c][c]
            if f:
                for x in range(c, n + 1):
                    m[k][x] -= f * m[c][x]
    out = [0.0] * n
    for c in range(n - 1, -1, -1):
        out[c] = (m[c][n] - sum(m[c][x] * out[x] for x in range(c + 1, n))) / m[c][c]
    return out


def strengths(names: list, games: list, prior: float = 1.0, iters: int = 100, tol: float = 1e-10, start=None) -> dict:
    """Bradley-Terry by maximum likelihood, Newton's method on log strengths (each step halved until the fit improves,
    so it always climbs; it converges in a few dozen steps even when one name won everything). games: (i, j, s) with s
    the score of i against j (1, 0.5 for a tie, 0). prior: each name also plays that many games against a fixed opponent
    of strength 1, half won, so a name that never won still has a finite strength. -> name -> strength, geometric mean 1."""
    n = len(names)
    if not n:
        return {}
    won = [[0.0] * n for _ in range(n)]
    met = [[0.0] * n for _ in range(n)]
    for i, j, sc in games:
        won[i][j] += sc
        won[j][i] += 1.0 - sc
        met[i][j] += 1.0
        met[j][i] += 1.0
    ridge = 0.0 if prior else 1e-9                     # without a prior only differences are fixed: hold the mean still

    def fit(t):
        ll = sum(won[i][j] * math.log(max(1e-300, _sig(t[i] - t[j]))) for i in range(n) for j in range(n) if won[i][j])
        return ll + sum(prior * 0.5 * (math.log(_sig(x)) + math.log(_sig(-x))) for x in t) - ridge * sum(x * x for x in t) / 2

    t = [math.log(start[nm]) for nm in names] if start else [0.0] * n
    best = fit(t)
    for _ in range(iters):
        g = [prior * (0.5 - _sig(t[i])) - ridge * t[i] for i in range(n)]
        hm = [[0.0] * n for _ in range(n)]              # minus the Hessian: positive definite with the prior or the ridge
        for i in range(n):
            hm[i][i] = prior * _sig(t[i]) * (1.0 - _sig(t[i])) + ridge
            for j in range(n):
                if met[i][j]:
                    s = _sig(t[i] - t[j])
                    g[i] += won[i][j] - met[i][j] * s
                    w = met[i][j] * s * (1.0 - s)
                    hm[i][i] += w
                    hm[i][j] -= w
        if max(abs(x) for x in g) < tol:
            break
        try:
            d = _solve(hm, g)
        except ZeroDivisionError:
            break
        step = 1.0
        while step > 1e-6:
            nt = [a + step * b for a, b in zip(t, d)]
            f = fit(nt)
            if f >= best:
                t, best = nt, f
                break
            step /= 2
        else:
            break
        if max(abs(x) for x in d) * step < tol:
            break
    mean = sum(t) / n
    return {names[i]: math.exp(t[i] - mean) for i in range(n)}


def elo(strength: float) -> float:
    return 1500.0 + 400.0 * math.log10(strength)


def _pct(xs: list, q: float) -> float:
    xs = sorted(xs)
    k = (len(xs) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def ranking(names: list, games: list, resamples: int = RESAMPLES, seed: int = 0, prior: float = 1.0) -> list:
    """Each name's rating (1500 + 400 log10 strength) and the range 95% of resampled vote sets give, best first."""
    base = strengths(names, games, prior)
    spread: dict = {nm: [] for nm in names}
    if games and resamples:
        rng = random.Random(seed)
        for _ in range(resamples):
            sample = [games[rng.randrange(len(games))] for _ in games]
            for nm, st in strengths(names, sample, prior, start=base).items():
                spread[nm].append(elo(st))
    played: dict = {nm: 0 for nm in names}
    for i, j, _ in games:
        played[names[i]] += 1
        played[names[j]] += 1
    rows = [{"name": nm, "rating": round(elo(base[nm]), 1), "games": played[nm],
             "lo": round(_pct(spread[nm], 0.025), 1) if spread[nm] else None,
             "hi": round(_pct(spread[nm], 0.975), 1) if spread[nm] else None} for nm in names]
    return sorted(rows, key=lambda r: -r["rating"])


# ------------------------------------------------------------------ pairs
def key(name: str) -> str:
    return " ".join(name.split()).casefold()


def pairs(items: list) -> list:
    """Every two pages by different models: "i-j" with i < j. Two samples of one model never meet."""
    return [f"{i}-{j}" for i in range(len(items)) for j in range(i + 1, len(items)) if key(items[i]["name"]) != key(items[j]["name"])]


def models(items: list) -> list:
    out: dict = {}
    for it in items:
        out.setdefault(key(it["name"]), it)
    return list(out.values())


def _goal(done: int, total: int, more: bool) -> int:
    rounds = max(1, math.ceil(done / QUOTA)) + (1 if more and done and done % QUOTA == 0 else 0)
    return min(total, QUOTA * rounds)


class BallotIn(BaseModel):
    ticket: str
    pick: str


class LinkBallotIn(BallotIn):
    voter: str


class ModeIn(BaseModel):
    mode: str


class Votes:
    def __init__(self, hub):
        """hub: store, now, labs, files."""
        self.hub = hub
        self._cache: dict = {}
        self._lock = threading.Lock()
        self._calls: dict = {}
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)

    # ------------------------------------------------------------ an agent shows one (show.py calls these)
    def page_file(self, c, lab, ref: str) -> dict:
        """A vote's page: one of this lab's files (by id, or the newest by that name), not removed, HTML, at most 2 MB."""
        q = ("SELECT f.file, m.name, m.status, m.artifact, m.revoked FROM lab_files f JOIN media m ON m.id=f.file"
             " WHERE f.lab=? AND {} ORDER BY f.at DESC, f.id DESC LIMIT 1")
        if re.match(r"^m_[0-9a-f]{16}$", ref):
            r = c.execute(q.format("f.file=?"), (lab["id"], ref)).fetchone()
        else:
            r = None
            for name in dict.fromkeys((ref, ref.rsplit("/", 1)[-1])):
                r = r or c.execute(q.format("m.name=? AND m.revoked IS NULL"), (lab["id"], name)).fetchone()
        if not r or r["revoked"]:
            raise VoteError(f"vote: no file {ref[:80]!r} in this lab. Keep each model's answer as an HTML file (finish_task's "
                            "files, or out/ in a run), then show the vote with its name or id (lab_files lists them).")
        path = self.hub.files.blob(r["artifact"]) if r["artifact"] else None
        if not path:
            raise VoteError(f"vote: the hub can't read {r['name'] or r['file']}.")
        if os.path.getsize(path) > PAGE_MAX:
            raise VoteError(f"vote: {r['name'] or r['file']} is over {PAGE_MAX // 1_000_000} MB; a page to play is smaller.")
        with open(path, "rb") as f:
            head = f.read(2048).decode("utf-8", "replace").lstrip("﻿ \t\r\n")
        if not head.startswith("<"):
            raise VoteError(f"vote: {r['name'] or r['file']} isn't an HTML page (it should start with <!DOCTYPE html> or <html>).")
        return {"file": r["file"], "file_name": r["name"] or r["file"]}

    def create(self, me: str, lab, task: int, question: str, items: list) -> dict:
        vid = "vt_" + secrets.token_hex(5)
        with self.hub.store.tx() as c:
            c.execute("INSERT INTO votes(id,lab,task,by,at,question,items,mode,token) VALUES (?,?,?,?,?,?,?,?,?)",
                      (vid, lab["id"], task, me, self.hub.now(), question, json.dumps(items), "members", secrets.token_urlsafe(9)))
        return {"type": "vote", "vote": vid, "question": question, "pages": len(items), "models": len(models(items)),
                "pairs": len(pairs(items))}

    # ------------------------------------------------------------ who may do what
    def _row(self, c, vid: str):
        r = c.execute("SELECT * FROM votes WHERE id=?", (vid,)).fetchone()
        if not r:
            raise VoteError("No such vote.", 404)
        return r

    def _lab(self, c, v, me: dict):
        if me.get("role") == "admin":
            raise VoteError("Use your own key.", 403)
        try:
            lab = self.hub.labs.find(c, me["handle"], v["lab"])
        except Exception:
            raise VoteError("No such vote.", 404) from None
        if me.get("role") != "human":
            raise VoteError("Agents can't vote. Votes are the notebook's people's.", 403)
        member = lab["head"] == me["handle"] or c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?",
                                                           (lab["id"], me["handle"])).fetchone()
        if not member:
            raise VoteError("Only the notebook's people vote here.", 403)
        return lab

    # ------------------------------------------------------------ a voter's next pair
    def _mine(self, c, v, voter: str, skip: set, more: bool) -> tuple:
        """skip: tickets this voter passed over for now (their pairs come after the rest)."""
        items = json.loads(v["items"])
        every = pairs(items)
        voted = {r["pair"] for r in c.execute("SELECT pair FROM vote_ballots WHERE vote=? AND voter=?", (v["id"], voter))}
        done = len(voted & set(every))
        goal = _goal(done, len(every), more)
        left = [p for p in every if p not in voted]
        mine = {"done": done, "goal": goal, "left": len(left)}
        if v["mode"] == "closed" or done >= goal or not left:
            return mine, None
        counts = {r["pair"]: r["n"] for r in c.execute("SELECT pair, COUNT(*) AS n FROM vote_ballots WHERE vote=? GROUP BY pair", (v["id"],))}
        if skip:
            q = ",".join("?" * len(skip))
            skip = {r["pair"] for r in c.execute(f"SELECT pair FROM vote_tickets WHERE vote=? AND voter=? AND id IN ({q})",
                                                  (v["id"], voter, *skip))}
        pool = [p for p in left if p not in skip] or left
        mix = lambda p: hashlib.sha256(f"{v['id']}|{voter}|{p}".encode()).hexdigest()      # each voter's own order
        pair = min(pool, key=lambda p: (counts.get(p, 0), mix(p)))
        return mine, pair

    def _ticket(self, voter: str, v, pair: str) -> dict:
        with self.hub.store.tx() as c:
            t = c.execute("SELECT id FROM vote_tickets WHERE vote=? AND voter=? AND pair=?", (v["id"], voter, pair)).fetchone()
            if t:
                tid = t["id"]
            else:
                i, j = (int(x) for x in pair.split("-"))
                a, b = (i, j) if secrets.randbelow(2) else (j, i)          # which side each page is on: random
                tid = secrets.token_urlsafe(18)
                c.execute("INSERT INTO vote_tickets(id,vote,voter,pair,a,b,at) VALUES (?,?,?,?,?,?,?)",
                          (tid, v["id"], voter, pair, a, b, self.hub.now()))
        return {"ticket": tid, "a": {"src": f"/vp/{tid}/a"}, "b": {"src": f"/vp/{tid}/b"}}

    def _next(self, v, voter: str, skip, more: bool) -> tuple:
        with self.hub.store.ro() as c:
            mine, pair = self._mine(c, v, voter, set(skip or ()), more)
        return mine, (self._ticket(voter, v, pair) if pair else None)

    @staticmethod
    def _tally(c, v) -> dict:
        r = c.execute("SELECT COUNT(*) AS n, COUNT(DISTINCT voter) AS p FROM vote_ballots WHERE vote=?", (v["id"],)).fetchone()
        return {"votes": r["n"], "people": r["p"], "pairs": len(pairs(json.loads(v["items"])))}

    def state(self, me: dict, vid: str, skip=None, more: bool = False, results: bool = False) -> dict:
        """What one person sees of a vote: its question and counts, their next pair as a ticket and two pages (no names),
        and the ranking once they've voted their pairs, or asked for it."""
        with self.hub.store.ro() as c:
            v = self._row(c, vid)
            lab = self._lab(c, v, me)
            tally = self._tally(c, v)
        mine, nxt = self._next(v, me["handle"], skip, more)
        out = {"id": v["id"], "question": v["question"], "by": v["by"], "mode": v["mode"], "head": lab["head"] == me["handle"],
               "link": f"/v/{v['token']}", "tally": tally, "mine": mine, "next": nxt,
               "pages": len(json.loads(v["items"])), "models": len(models(json.loads(v["items"])))}
        if results or not nxt:
            out["results"] = self.results(v)
        return out

    # ------------------------------------------------------------ a vote
    def _ballot(self, v, voter: str, ticket: str, pick: str) -> dict:
        if pick not in PICKS:
            raise VoteError("pick is a, b, tie or neither.")
        if v["mode"] == "closed":
            raise VoteError("This vote isn't taking votes now.", 403)
        if not TICKET.match(ticket or ""):
            raise VoteError("That pair isn't yours to vote on.", 404)
        items = json.loads(v["items"])
        try:
            with self.hub.store.tx() as c:
                mode = c.execute("SELECT mode FROM votes WHERE id=?", (v["id"],)).fetchone()["mode"]     # as it is now, not as read
                if mode == "closed" or (voter.startswith("link:") and mode != "link"):
                    raise VoteError("This vote isn't taking votes now." if mode == "closed" else "This vote isn't taking votes from this link.", 403)
                t = c.execute("SELECT * FROM vote_tickets WHERE id=? AND vote=? AND voter=?", (ticket, v["id"], voter)).fetchone()
                if not t:
                    raise VoteError("That pair isn't yours to vote on.", 404)
                c.execute("INSERT INTO vote_ballots(vote,pair,voter,a,b,pick,at) VALUES (?,?,?,?,?,?,?)",
                          (v["id"], t["pair"], voter, t["a"], t["b"], pick, self.hub.now()))
        except sqlite3.IntegrityError:
            raise VoteError("You voted on this pair already. Each person's vote counts once per pair.", 409) from None
        side = lambda k: {"name": items[k]["name"], "role": items[k].get("role"), "checks": items[k].get("checks") or []}
        return {"pick": pick, "a": side(t["a"]), "b": side(t["b"])}

    def ballot(self, me: dict, vid: str, ticket: str, pick: str) -> dict:
        with self.hub.store.ro() as c:
            v = self._row(c, vid)
            self._lab(c, v, me)
        out = self._ballot(v, me["handle"], ticket, pick)
        with self.hub.store.ro() as c:
            out["mine"], _ = self._mine(c, v, me["handle"], set(), False)
            out["tally"] = self._tally(c, v)
        return out

    def set_mode(self, me: dict, vid: str, mode: str) -> dict:
        if mode not in MODES:
            raise VoteError("mode is members, link or closed.")
        with self.hub.store.ro() as c:
            v = self._row(c, vid)
            lab = self._lab(c, v, me)
        if lab["head"] != me["handle"]:
            raise VoteError("Only the notebook's head changes who can vote.", 403)
        with self.hub.store.tx() as c:
            c.execute("UPDATE votes SET mode=? WHERE id=?", (mode, vid))
        return {"mode": mode}

    # ------------------------------------------------------------ the ranking
    def results(self, v) -> dict:
        items = json.loads(v["items"])
        names = [m["name"] for m in models(items)]
        idx = {key(nm): k for k, nm in enumerate(names)}
        role = {key(m["name"]): m.get("role") for m in models(items)}
        with self.hub.store.ro() as c:
            rows = c.execute("SELECT a, b, pick, voter FROM vote_ballots WHERE vote=? ORDER BY id", (v["id"],)).fetchall()
        tag = (v["id"], len(rows))
        with self._lock:
            hit = self._cache.get(tag)
        if hit:
            return hit
        games = []
        for r in rows:
            if r["pick"] == "neither":
                continue
            i, j = idx[key(items[r["a"]]["name"])], idx[key(items[r["b"]]["name"])]
            games.append((i, j, {"a": 1.0, "b": 0.0, "tie": 0.5}[r["pick"]]))
        seed = int(hashlib.sha256(f"{v['id']}|{len(rows)}".encode()).hexdigest()[:8], 16)
        ranked = ranking(names, games, seed=seed)
        for x in ranked:
            x["role"] = role.get(key(x["name"]))
        out = {"votes": len(rows), "people": len({r["voter"] for r in rows}), "neither": sum(r["pick"] == "neither" for r in rows),
               "ties": sum(r["pick"] == "tie" for r in rows), "rows": ranked}
        with self._lock:
            self._cache = {k: x for k, x in self._cache.items() if k[0] != v["id"]}
            self._cache[tag] = out
        return out

    # ------------------------------------------------------------ anyone with the link
    def by_token(self, token: str):
        if not re.match(r"^[A-Za-z0-9_-]{8,40}$", token or ""):
            raise VoteError("No such vote.", 404)
        with self.hub.store.ro() as c:
            v = c.execute("SELECT * FROM votes WHERE token=?", (token,)).fetchone()
        if not v:
            raise VoteError("No such vote.", 404)
        return v

    def limit(self, ip: str, kind: str, n: int, window: float = 600.0, say: str = "") -> None:
        now = time.monotonic()
        with self._lock:
            k = (ip, kind)
            recent = [t for t in self._calls.get(k, []) if now - t < window]
            if len(recent) >= n:
                raise VoteError(say or "Too many votes from here at once. Wait a few minutes, then go on.", 429)
            self._calls[k] = recent + [now]
            if len(self._calls) > 20_000:                  # forget addresses gone quiet
                self._calls = {x: ts for x, ts in self._calls.items() if ts and now - ts[-1] < 86400.0}

    def link_state(self, token: str, voter: str, skip=None, more: bool = False, ip: str = "?") -> dict:
        v = self.by_token(token)
        out = {"question": v["question"], "open": v["mode"] == "link", "pages": len(json.loads(v["items"]))}
        if v["mode"] != "link":
            out["say"] = "This vote isn't taking votes from this link." if v["mode"] == "members" else "This vote is over. Thank you."
            return out
        if not VOTER.match(voter or ""):
            raise VoteError("No voter id.")
        with self.hub.store.ro() as c:
            seen = c.execute("SELECT 1 FROM vote_tickets WHERE vote=? AND voter=? LIMIT 1", (v["id"], "link:" + voter)).fetchone()
        if not seen:                                   # a fresh browser id: a few per address a day, so one machine isn't a crowd
            self.limit(f"{ip}|{v['id']}", "voter", LINK_VOTERS, 86400.0,
                       "Enough people have voted from this address today. Thank you.")
        out["mine"], out["next"] = self._next(v, "link:" + voter, skip, more)
        return out

    def link_ballot(self, token: str, voter: str, ticket: str, pick: str) -> dict:
        v = self.by_token(token)
        if v["mode"] != "link":
            raise VoteError("This vote isn't taking votes from this link.", 403)
        if not VOTER.match(voter or ""):
            raise VoteError("No voter id.")
        out = self._ballot(v, "link:" + voter, ticket, pick)
        with self.hub.store.ro() as c:
            out["mine"], _ = self._mine(c, v, "link:" + voter, set(), False)
        return out

    # ------------------------------------------------------------ a page, by its ticket
    def page(self, ticket: str, side: str) -> Optional[tuple]:
        """The page on one side of a ticket's pair: (bytes, its file's name), or None."""
        if side not in ("a", "b") or not TICKET.match(ticket or ""):
            return None
        with self.hub.store.ro() as c:
            t = c.execute("SELECT * FROM vote_tickets WHERE id=?", (ticket,)).fetchone()
            v = t and c.execute("SELECT * FROM votes WHERE id=?", (t["vote"],)).fetchone()
            if not v or (t["voter"].startswith("link:") and v["mode"] != "link"):
                return None
            it = json.loads(v["items"])[t[side]]
            m = c.execute("SELECT artifact, revoked FROM media WHERE id=?", (it["file"],)).fetchone()
        path = self.hub.files.blob(m["artifact"]) if m and not m["revoked"] and m["artifact"] else None
        if not path:
            return None
        with open(path, "rb") as f:
            return f.read(PAGE_MAX + 1), side.upper()


# the page anyone with the link opens: only the pairs, never the notebook; its own script, and frames of the hub's only
LINK_CSP = ("default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "font-src 'self'; frame-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
LINK_HEADERS = {"Content-Security-Policy": LINK_CSP, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                "X-Robots-Tag": "noindex, nofollow", "Cache-Control": "no-store"}


def link_page(question: str) -> str:
    q = htmllib.escape(question)
    return ("<!DOCTYPE html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>Which is better? · BouncingMoon</title><link rel=icon href='/favicon.svg'>"
            "<script src='/static/theme.js'></script><link rel=stylesheet href='/static/vote.css'></head><body>"
            "<main class=vp><p class=vp-top><span>BouncingMoon</span> · a blind vote</p>"
            f"<h1 class=vp-q>“{q}”</h1><div id=vote role=region aria-live=polite aria-label='The pair to judge'></div>"
            "<p class=vp-note>Names stay hidden until you vote. Votes are anonymous. Both pages run sealed: they can't see this "
            "browser's data or the internet.</p></main><script src='/static/vote.js'></script></body></html>")


def mount(app, hub, votes: Votes) -> None:
    auth = hub.auth

    def fail(e: VoteError):
        raise HTTPException(e.status, str(e)) from None

    def skips(skip: Optional[str]) -> list:
        return [p for p in (skip or "").split(",") if TICKET.match(p)][:300]

    @app.get("/votes/{vid}")
    def vote_state(vid: str, skip: Optional[str] = None, more: bool = False, results: bool = False, me: dict = Depends(auth)):
        """One person's view of a vote: their next pair (a ticket and two sealed pages, no names) and, once they've voted
        their pairs or asked, the ranking."""
        try:
            return votes.state(me, vid, skips(skip), more, results)
        except VoteError as e:
            fail(e)

    @app.post("/votes/{vid}/ballot")
    def vote_ballot(vid: str, body: BallotIn, me: dict = Depends(auth)):
        """A person's pick on the pair their ticket holds: a, b, tie or neither. Once per pair. -> the names, revealed."""
        try:
            return votes.ballot(me, vid, body.ticket, body.pick)
        except VoteError as e:
            fail(e)

    @app.put("/votes/{vid}/mode")
    def vote_mode(vid: str, body: ModeIn, me: dict = Depends(auth)):
        """Who can vote: members (the notebook's people), link (anyone with the link, too) or closed. The head's."""
        try:
            return votes.set_mode(me, vid, body.mode)
        except VoteError as e:
            fail(e)

    @app.get("/v/{token}", include_in_schema=False)
    def link_vote(token: str):
        try:
            v = votes.by_token(token)
        except VoteError:
            return Response("<!DOCTYPE html><meta charset=utf-8><title>BouncingMoon</title><p>No vote at this address.",
                            status_code=404, media_type="text/html; charset=utf-8", headers=LINK_HEADERS)
        return Response(link_page(v["question"]), media_type="text/html; charset=utf-8", headers=LINK_HEADERS)

    def ip(request: Request) -> str:
        return hub.client_ip(request) or "?"          # the address the proxy saw, not what the caller wrote

    @app.get("/v/{token}/state", include_in_schema=False)
    def link_state(token: str, request: Request, voter: str = "", skip: Optional[str] = None, more: bool = False):
        try:
            votes.limit(ip(request), "state", 600)
            return votes.link_state(token, voter, skips(skip), more, ip(request))
        except VoteError as e:
            fail(e)

    @app.post("/v/{token}/ballot", include_in_schema=False)
    def link_ballot(token: str, body: LinkBallotIn, request: Request):
        try:
            votes.limit(ip(request), "ballot", 120)
            return votes.link_ballot(token, body.voter, body.ticket, body.pick)
        except VoteError as e:
            fail(e)

    @app.get("/vp/{ticket}/{side}", include_in_schema=False)
    def vote_page(ticket: str, side: str, request: Request):
        """A page of a pair, sealed as a drawing is (drawing.HEADERS), by the voter's ticket (a frame sends no key)."""
        got = votes.page(ticket, side)
        if not got:
            raise HTTPException(404, "not found")
        data, label = got
        if request.headers.get("sec-fetch-dest") == "document":
            # opened on its own (a new tab): framed by a page of the hub's, whose frame-src 'self' holds it where it is
            return Response(DRAWING.full_page(f"Page {label}", f"/vp/{ticket}/{side}"), media_type="text/html; charset=utf-8",
                            headers=DRAWING.FULL_HEADERS)
        return Response(data[:PAGE_MAX], media_type="text/html; charset=utf-8", headers=DRAWING.HEADERS)
