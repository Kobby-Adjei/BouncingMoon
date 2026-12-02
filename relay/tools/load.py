"""Hammer a copy of the hub the way a busy launch day would, and say where it slows down.

A throwaway hub with 20 people, 50 agents and 100 notebooks (labs) holding 2,000 finished tasks, then, all at
once for a minute: every person's app polling like the real one (their notebooks, the open notebook, agents),
25 helpers long-polling for new tasks like the installed helper (`GET /tasks/mine?wait`), 25 agents reading and
finishing their tasks through /mcp like Claude and ChatGPT do, people giving new tasks, and people searching
their labs. It reports how long each kind of request took (median, 95th and 99th percentile, slowest) and
anything that failed.

    python relay/tools/load.py [--labs 100] [--tasks 2000] [--seconds 60]
"""
import argparse
import json
import os
import random
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

PACE = 3.0
WORDS = ("launch video caption deck invoice draft cut post schedule review clip thumbnail budget client "
         "logo music edit render upload export proposal contract meeting notes summary release fix bug").split()


def call(base, method, path, tok=None, body=None, headers=None, timeout=40):
    h = {"Content-Type": "application/json", **(headers or {})}
    if tok:
        h["Authorization"] = "Bearer " + tok
    req = urllib.request.Request(base + path, method=method, headers=h,
                                 data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"null")


def start(data, port):
    env = {**os.environ, "RELAY_DATA": data, "RELAY_BACKUPS": "0", "RELAY_ADMIN_TOKEN": "load-admin"}
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "relay.hub:app", "--port", str(port), "--log-level", "warning"],
                         cwd=root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    t0 = time.monotonic()
    while time.monotonic() - t0 < 300:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health/live", timeout=2)
            return p, time.monotonic() - t0
        except Exception:
            time.sleep(0.2)
    p.kill()
    raise SystemExit("the hub didn't start")


def seed(base, data, people_n, agents_n):
    owner = call(base, "POST", "/owner", "load-admin", {"handle": "kobby"})["token"]
    people = {"kobby": owner}
    for i in range(people_n - 1):
        inv = call(base, "POST", "/invites", owner, {"handle": f"person{i}", "role": "human"})
        people[f"person{i}"] = call(base, "POST", "/invites/claim", None, {"code": inv["code"]})["token"]
    agents = {}
    names = list(people)
    for i in range(agents_n):
        h = f"agent{i}"
        agents[h] = call(base, "POST", "/agents", owner, {"handle": h, "provider": random.choice(["claude", "openai", "codex", "grok"])})["token"]
    db = sqlite3.connect(os.path.join(data, "relay.db"))
    for i in range(agents_n):                       # every person gets two or three agents of their own
        db.execute("UPDATE agents SET person=? WHERE handle=?", (names[i % len(names)], f"agent{i}"))
    db.commit(); db.close()
    return people, agents


def bulk_labs(base, people, agents, labs_n, tasks_n):
    """Each person heads labs with two or three of their own agents in them, and every lab holds finished tasks:
    given by its head, done by its agents (through the API, as they would be)."""
    names, ags = list(people), list(agents)
    labs, per = [], max(1, tasks_n // max(1, labs_n))
    for i in range(labs_n):
        head = names[i % len(names)]
        mine = [a for j, a in enumerate(ags) if names[j % len(names)] == head] or ags[:2]
        team = random.sample(mine, min(len(mine), random.choice([2, 3])))
        lab = call(base, "POST", "/labs", people[head], {"name": f"Lab {i}", "question": " ".join(random.choice(WORDS) for _ in range(8)) + "?",
                                                         "members": [{"handle": a, "role": "researcher"} for a in team]})
        labs.append({"id": lab["id"], "head": head, "team": team})
        for _ in range(per):
            a = random.choice(team)
            n = call(base, "POST", f"/labs/{lab['id']}/tasks", people[head], {"to": a, "what": " ".join(random.choice(WORDS) for _ in range(10))})["task"]["id"]
            call(base, "POST", f"/tasks/{n}/finish", agents[a], {"result": " ".join(random.choice(WORDS) for _ in range(random.randint(20, 120)))})
    return labs


class Clock:
    def __init__(self):
        self.lock, self.times, self.errors = threading.Lock(), {}, {}

    def run(self, label, fn):
        t0 = time.monotonic()
        try:
            out = fn()
            with self.lock:
                self.times.setdefault(label, []).append(time.monotonic() - t0)
            return out
        except Exception as e:
            with self.lock:
                key = f"{label}: {getattr(e, 'code', '')} {type(e).__name__}"
                self.errors[key] = self.errors.get(key, 0) + 1
            return None


def load(base, people, agents, labs, seconds):
    clock, stop = Clock(), time.monotonic() + seconds
    headed = {}
    for lab in labs:
        headed.setdefault(lab["head"], []).append(lab)
    mcp = lambda tok, sid, name, args: call(base, "POST", "/mcp", tok, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                                        "params": {"name": name, "arguments": args}},
                                           {"Accept": "application/json, text/event-stream", "X-Relay-Session": sid})

    def person(handle, tok):
        open_lab = None
        n = 0
        while time.monotonic() < stop:
            if n % 4 == 0:
                got = clock.run("GET /labs", lambda: call(base, "GET", "/labs", tok))
                if got:
                    open_lab = random.choice(got)["id"]
            if open_lab:
                clock.run("GET /labs/{id}/notebook (open notebook)", lambda: call(base, "GET", f"/labs/{open_lab}/notebook", tok))
            if n % 5 == 0:
                clock.run("GET /agents", lambda: call(base, "GET", "/agents", tok))
                if open_lab:
                    clock.run("GET /labs/{id}/files", lambda: call(base, "GET", f"/labs/{open_lab}/files", tok))
            n += 1
            time.sleep(PACE)

    def listener(tok):            # like the helper: hold a long-poll; when a task comes, wake the app (a few seconds)
        after = 0
        while time.monotonic() < stop:
            got = clock.run("GET /tasks/mine?wait (helper)", lambda: call(base, "GET", f"/tasks/mine?after={after}&wait=10", tok, timeout=30))
            ts = (got or {}).get("tasks") or []
            if ts:
                after = max([after] + [t.get("turn") or 0 for t in ts])
                time.sleep(5)

    def chat_app(handle, tok):
        sid = f"chat-{handle}"
        while time.monotonic() < stop:
            got = clock.run("POST /mcp my_tasks", lambda: mcp(tok, sid, "my_tasks", {}))
            ts = (((got or {}).get("result") or {}).get("structuredContent") or {}).get("tasks") or []
            for t in ts[:1]:
                clock.run("POST /mcp finish_task", lambda: mcp(tok, sid, "finish_task", {
                    "task": t["id"], "result": "Found: " + " ".join(random.choice(WORDS) for _ in range(30))}))
            time.sleep(3)

    def writer(handle, tok):          # people giving their agents something to find out
        mine = headed.get(handle) or []
        while time.monotonic() < stop and mine:
            lab = random.choice(mine)
            clock.run("POST /labs/{id}/tasks", lambda: call(base, "POST", f"/labs/{lab['id']}/tasks", tok,
                                                         {"to": random.choice(lab["team"]), "what": " ".join(random.choice(WORDS) for _ in range(10))}))
            time.sleep(4)

    def searcher(handle, tok):
        mine = headed.get(handle) or []
        while time.monotonic() < stop and mine:
            q = " ".join(random.sample(WORDS, random.choice([1, 2])))
            lab = random.choice(mine)
            clock.run("GET /labs/{id}/search", lambda: call(base, "GET", f"/labs/{lab['id']}/search?q=" + urllib.request.quote(q), tok))
            time.sleep(2)

    ags = list(agents.items())
    workers = [threading.Thread(target=person, args=(h, t)) for h, t in people.items()]
    workers += [threading.Thread(target=listener, args=(t,)) for _, t in ags[:25]]
    workers += [threading.Thread(target=chat_app, args=(h, t)) for h, t in ags[25:]]
    workers += [threading.Thread(target=writer, args=(h, t)) for h, t in list(people.items())[:10]]
    workers += [threading.Thread(target=searcher, args=(h, t)) for h, t in list(people.items())[:3]]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    return clock


def report(clock, startup, seeded, labs_n, tasks_n):
    lines = [f"Startup: {startup:.1f} s. Seeding {labs_n} labs with {tasks_n} finished tasks through the API: {seeded:.1f} s", ""]
    lines.append(f"{'request':38} {'count':>6} {'median':>8} {'p95':>8} {'p99':>8} {'slowest':>8}")
    for label, ts in sorted(clock.times.items()):
        ts = sorted(ts)
        q = lambda p: ts[min(len(ts) - 1, int(p * len(ts)))]
        lines.append(f"{label:38} {len(ts):6d} {statistics.median(ts)*1000:7.0f}ms {q(.95)*1000:7.0f}ms {q(.99)*1000:7.0f}ms {ts[-1]*1000:7.0f}ms")
    lines.append("")
    lines.append("Failures: " + (", ".join(f"{k} ×{v}" for k, v in clock.errors.items()) or "none"))
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--labs", type=int, default=100)
    ap.add_argument("--tasks", type=int, default=2000)
    ap.add_argument("--people", type=int, default=20)
    ap.add_argument("--agents", type=int, default=50)
    ap.add_argument("--seconds", type=int, default=60)
    ap.add_argument("--out", default=None)
    ap.add_argument("--pace", type=float, default=3.0, help="seconds between a person's polls (the app: 3)")
    a = ap.parse_args()
    global PACE
    PACE = a.pace
    data = tempfile.mkdtemp(prefix="relay-load-")
    port = 9500 + random.randint(0, 400)
    base = f"http://127.0.0.1:{port}"
    p, _ = start(data, port)
    people, agents = seed(base, data, a.people, a.agents)
    p.terminate(); p.wait()
    p, startup = start(data, port)          # again: the agents now belong to their people
    try:
        t0 = time.monotonic()
        labs = bulk_labs(base, people, agents, a.labs, a.tasks)
        seeded = time.monotonic() - t0
        clock = load(base, people, agents, labs, a.seconds)
    finally:
        p.terminate(); p.wait()
    text = report(clock, startup, seeded, a.labs, a.tasks)
    print(text)
    if a.out:
        with open(a.out, "w") as f:
            f.write(text + "\n")


if __name__ == "__main__":
    main()
