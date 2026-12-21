"""How long a big notebook takes to open, and where the time goes.

A throwaway hub holding one lab shaped like the biggest real one (Dec 14: 3,240 cells; 1,817 code runs with about 3 KB of
code and 2.5 KB of output each, 512 tasks with claims, 242 runs that waited for an OK, 569 data checks, 48 ideas), and
other labs' code runs beside it, so a missing index on the lab shows. It reads the notebook as the app does and prints
the build time of each part (the hub's Server-Timing), the body's size (as JSON and packed with gzip), and the bytes
each field takes. With --browser it also opens the page in Chrome and times the first draw.

    python relay/tools/notebook_load.py [--scale 1] [--reads 3] [--browser] [--keep DIR]
"""
import argparse
import gzip
import json
import os
import random
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
ADMIN = "bench-admin"
WORDS = ("seed arm baseline metric accuracy clip recording sample model layer loss batch epoch noise signal band "
         "spectrum filter window rate test split fold train eval score mean spread group source label").split()


def words(rnd, n):
    return " ".join(rnd.choice(WORDS) for _ in range(n))


def text_of(rnd, size, line=72):
    out, n = [], 0
    while n < size:
        s = words(rnd, max(3, line // 7))
        out.append(s)
        n += len(s) + 1
    return "\n".join(out)[:size]


def code_of(rnd, size):
    lines, n, i = ["import numpy as np", "import json", ""], 0, 0
    while n < size:
        i += 1
        s = f"def step_{i}(x, seed={i % 7}):\n    rng = np.random.default_rng(seed)\n    return float(np.mean(x) + rng.normal()) # {words(rnd, 4)}"
        lines.append(s)
        n += len(s) + 1
    return "\n".join(lines)[:size]


def stdout_of(rnd, size, k):
    head = "Cloud machine: 4 cores, 16 GB. No internet.\nThe lab's files are in data/: a.wav, b.wav. Read them from there.\n"
    metrics = "".join(f"METRIC name=acc value={70 + rnd.random() * 5:.3f} seed={s} arm={'new' if k % 2 else 'base'} group=rec{k % 40}\n"
                      for s in range(1, 4))
    return head + text_of(rnd, max(0, size - len(head) - len(metrics))) + "\n" + metrics


def seed(data_dir, runs, other_runs, tasks_n, checks_n, experiments_n, datachecks_n, ideas_n, box_files=0, box_packages=1):
    """The hub's tables, made by the hub itself; then the rows, straight into SQLite (fast, and exactly the shape)."""
    from fastapi.testclient import TestClient

    from relay.hub import create_app
    app = create_app(data_dir=data_dir, admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    H = lambda t: {"Authorization": f"Bearer {t}"}
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    for a in ("claude", "codex"):
        c.post("/agents", headers=H(kobby), json={"handle": a})
    lab = c.post("/labs", headers=H(kobby), json={"name": "Big", "question": "Does the order of clips change the score?",
                                                  "members": [{"handle": "claude", "role": "lead"}, {"handle": "codex", "role": "skeptic"}],
                                                  "method": "ready_standard"}).json()
    others = [c.post("/labs", headers=H(kobby), json={"name": f"Other {i}", "question": "Another question",
                                                     "members": [{"handle": "claude", "role": "lead"}], "method": "ready_standard"}).json()
              for i in range(4)]
    c.post(f"/labs/{lab['id']}/begin", headers=H(kobby))
    rnd = random.Random(7)
    t0 = 1_760_000_000.0
    with app.state.store.tx() as db:
        # ---- tasks, each with claims backed by a source the hub opened
        tasks = []
        for i in range(tasks_n + checks_n):
            check = i >= tasks_n
            at = t0 + i * 60
            owner = "codex" if check else rnd.choice(("claude", "codex"))
            cur = db.execute("INSERT INTO lab_tasks(lab,step,kind,owner,giver,what,checks,status,verdict,result,created,started,finished,touched,summary) "
                             "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (lab["id"], min(3, i * 4 // (tasks_n + checks_n)), "check" if check else "do", owner, "claude",
                              text_of(rnd, 600, 600), rnd.choice(tasks) if check and tasks else None, "done",
                              "holds" if check else None, text_of(rnd, 1300, 1300), at, at + 5, at + 50, at + 50, words(rnd, 8)))
            n = cur.lastrowid
            if check:
                continue
            tasks.append(n)
            ev = f"ev_{n:010x}"
            db.execute("INSERT INTO evidence(id,lab,task,by,kind,ref,title,url,text,sha256,created) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (ev, lab["id"], n, owner, "paper", f"arxiv:{n}", words(rnd, 8), f"https://arxiv.org/abs/{n}", text_of(rnd, 5000), "0", at))
            for k in range(7):
                db.execute("INSERT INTO claims(id,lab,task,step,by,text,kind,evidence,quote,start,end,score,status,created) VALUES "
                           "(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (f"cl_{n}_{k}", lab["id"], n, 0, owner, text_of(rnd, 160, 160), "source", ev,
                                                            text_of(rnd, 150, 150), 0, 150, 1.0, "verified", at))
        # ---- code runs: this lab's, then other labs' (a scan of every lab's runs shows up here)
        refs = []
        # what a run's sandbox held, as sandbox.py stores it with every run: its staged data files and pinned packages
        manifest = json.dumps({"box": "b1", "packages": [f"package{k}==1.{k}.0" for k in range(box_packages)],
                               "files": [{"media": f"m_{k:08x}", "name": f"clip-{k:05d}-A-14.wav", "sha256": f"{k:064x}"}
                                         for k in range(box_files)]})
        for i in range(runs):
            at = t0 + i * 17
            cur = db.execute("INSERT INTO code_runs(task,lab,by,code,stdout,stderr,exit_code,seconds,created,manifest) VALUES (?,?,?,?,?,?,?,?,?,?)",
                             (rnd.choice(tasks), lab["id"], rnd.choice(("claude", "codex")), code_of(rnd, rnd.randint(1500, 4500)),
                              stdout_of(rnd, rnd.randint(1500, 3500), i), "" if i % 9 else "Traceback (most recent call last):\nValueError: bad",
                              0 if i % 9 else 1, 12.5, at, manifest))
            refs.append(f"code_run:{cur.lastrowid}")
            if i % 40 == 0:
                db.execute("INSERT INTO code_reruns(run,by,status,stdout,exit_code,same,seconds,created,finished) VALUES (?,?,?,?,?,?,?,?,?)",
                           (cur.lastrowid, "kobby", "done", "same", 0, 1, 10, at + 100, at + 110))
            for s in range(1, 4):
                db.execute("INSERT INTO metrics(lab,task,run,name,value,seed,arm,created) VALUES (?,?,?,?,?,?,?,?)",
                           (lab["id"], None, refs[-1], "acc", 70 + rnd.random() * 5, str(s), "new" if i % 2 else "base", at))
        for i in range(other_runs):
            o = others[i % len(others)]
            cur = db.execute("INSERT INTO code_runs(task,lab,by,code,stdout,stderr,exit_code,seconds,created) VALUES (?,?,?,?,?,?,?,?,?)",
                             (0, o["id"], "claude", code_of(rnd, 3000), stdout_of(rnd, 2500, i), "", 0, 3.0, t0 + i))
            if i % 2 == 0:                               # run again: each keeps its own output (a scan of these shows too)
                db.execute("INSERT INTO code_reruns(run,by,status,stdout,exit_code,same,seconds,created,finished) VALUES (?,?,?,?,?,?,?,?,?)",
                           (cur.lastrowid, "kobby", "done", stdout_of(rnd, 2500, i), 0, 1, 3, t0 + i, t0 + i + 3))
        # ---- runs that waited for an OK
        for i in range(experiments_n):
            at = t0 + i * 120 + 3
            db.execute("INSERT INTO experiments(id,thread,proposed_by,title,why,filename,code,preset,requirements,inputs,minutes,runner,"
                       "status,created,updated,approved_by,log,task,started,finished,exit_code) VALUES "
                       "(?,?,?,?,?,'main.py',?,'data','[]','[]',30,'cloud','done',?,?,'kobby',?,?,?,?,0)",
                       (f"ex_{i:010x}", lab["thread"], "claude", words(rnd, 6), words(rnd, 20), code_of(rnd, 3000),
                        at, at, stdout_of(rnd, 3500, i), rnd.choice(tasks), at + 1, at + 60))
        # ---- data checks, each of its own file
        for i in range(datachecks_n):
            at = t0 + i * 50 + 7
            mid = f"m_{i:012x}"
            db.execute("INSERT INTO media(id,kind,name,mime,size,created_by,created,updated,status) VALUES (?,?,?,?,?,?,?,?,?)",
                       (mid, "audio", f"clip_{i}.wav", "audio/wav", 100000, "claude", at, at, "ready"))
            db.execute("INSERT INTO lab_files(lab,file,by,at,task) VALUES (?,?,?,?,?)", (lab["id"], mid, "claude", at, rnd.choice(tasks)))
            report = {"seconds": 4.2, "rate": 16000, "channels": 1, "peak": 0.8, "rms": 0.1, "silence": 0.05,
                      "bands": [{"from": b * 1000, "to": (b + 1) * 1000, "share": 0.1} for b in range(8)], "centroid": [1200, 1800, 2100]}
            db.execute("INSERT INTO data_checks(lab,file,by,task,kind,report,image,words,at) VALUES (?,?,?,?,?,?,?,?,?)",
                       (lab["id"], mid, "claude", rnd.choice(tasks), "audio", json.dumps(report), None,
                        f"clip_{i}.wav: 4.2 s of audio at 16 kHz, mono.\n" + text_of(rnd, 200), at))
        # ---- ideas, each with a declared test and tasks that test it
        for i in range(ideas_n):
            at = t0 + i * 1500 + 11
            hid = f"hy_{i:010x}"
            db.execute("INSERT INTO hypotheses(id,lab,text,why,by,status,created,updated,metric,arm,baseline,higher,declared_at,seeds) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (hid, lab["id"], text_of(rnd, 200, 200), words(rnd, 20), "claude", "untested",
                                                               at, at, "acc", "new", "base", 1, at, 3))
            for n in rnd.sample(tasks, 3):
                db.execute("UPDATE lab_tasks SET hypothesis=? WHERE id=?", (hid, n))
        # ---- runs after the first locks, under plain work, that recorded the tests' metric and count toward nothing yet: the
        # head's read asks of each whether it may count (ideas.to_count), through its task's lineage (chain.came_from) and
        # what it recorded. Each of those asks once read every lab's tasks or numbers (Dec 21, lab_beddd498f4: 460 and 169
        # of them in one read). Existing rows, made plain work: this adds about 170 bytes to the list read
        free = [n for n in tasks if not db.execute("SELECT hypothesis FROM lab_tasks WHERE id=?", (n,)).fetchone()[0]]
        for i in range(1, min(7, experiments_n)):            # proposed after the first test was locked, before the second
            eid, n = f"ex_{i:010x}", free[i % len(free)]
            db.execute("UPDATE lab_tasks SET kind='work' WHERE id=?", (n,))
            db.execute("UPDATE experiments SET task=? WHERE id=?", (n, eid))
            for s in range(1, 4):
                for arm in ("new", "base"):
                    db.execute("INSERT INTO metrics(lab,task,run,name,value,seed,arm,created) VALUES (?,?,?,?,?,?,?,?)",
                               (lab["id"], n, eid, "acc", 70 + rnd.random() * 5, str(s), arm, t0 + i * 120 + 60))
        # ---- what the agents said about each step
        for n in tasks:
            db.execute("INSERT OR REPLACE INTO narration(lab,ref,by,say,outcome,said_at,outcome_at) VALUES (?,?,?,?,?,?,?)",
                       (lab["id"], f"task:{n}", "claude", words(rnd, 12), words(rnd, 14), t0, t0))
        for ref in refs[::2]:
            db.execute("INSERT OR REPLACE INTO narration(lab,ref,by,say,outcome,said_at,outcome_at) VALUES (?,?,?,?,?,?,?)",
                       (lab["id"], ref, "claude", words(rnd, 12), words(rnd, 14), t0, t0))
    c.close()
    return kobby, lab["id"]


def server_timing(h):
    out = {}
    for part in (h or "").split(","):
        name, _, dur = part.strip().partition(";dur=")
        if name:
            out[name] = float(dur or 0)
    return out


def field_bytes(nb):
    out = {}
    for x in nb["cells"]:
        for v in [x, *(x.get("versions") or [])]:
            for k, val in v.items():
                if k == "versions":
                    continue
                out[k] = out.get(k, 0) + len(json.dumps(val, ensure_ascii=False))
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def measure(data_dir, key, lab, reads):
    from fastapi.testclient import TestClient

    from relay.hub import create_app
    app = create_app(data_dir=data_dir, admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    url = f"/labs/{lab}/notebook"
    rows, body, packed, wall = [], b"", 0, []
    for i in range(reads):
        with app.state.store.tx() as db:                 # a write: the kept read is stale, so each read builds
            db.execute("UPDATE labs SET updated=updated+1 WHERE id=?", (lab,))
        t = time.perf_counter()
        r = c.get(url, headers={"Authorization": f"Bearer {key}", "Accept-Encoding": "gzip"})
        wall.append((time.perf_counter() - t) * 1000)
        assert r.status_code == 200, r.text[:300]
        rows.append(server_timing(r.headers.get("server-timing")))
        packed = int(r.headers.get("content-length") or 0)
        body = r.content
        enc = r.headers.get("content-encoding")
    nb = json.loads(body)
    c.close()
    parts = {k: statistics.median(x.get(k, 0) for x in rows) for k in rows[-1]}
    build = sum(v for k, v in parts.items() if k != "gzip")
    print(f"\nnotebook read, median of {reads} builds (ms): " + ", ".join(f"{k} {v:.0f}" for k, v in parts.items()))
    print(f"  build {build:.0f} ms · whole request {statistics.median(wall):.0f} ms (in-process)")
    kinds = {}
    for x in nb["cells"]:
        kinds[x["kind"]] = kinds.get(x["kind"], 0) + 1
    print(f"  {len(nb['cells'])} cells: " + ", ".join(f"{k} {v}" for k, v in sorted(kinds.items(), key=lambda kv: -kv[1])))
    print(f"  body {len(body) / 1e6:.2f} MB as JSON · {packed / 1e6:.2f} MB on the wire (content-encoding: {enc})")
    fb = field_bytes(nb)
    print("  bytes by field: " + ", ".join(f"{k} {v / 1e6:.2f} MB" for k, v in list(fb.items())[:10]))
    return {"build_ms": build, "parts": parts, "body": len(body), "wire": packed, "cells": len(nb["cells"])}


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def chrome_path(data_dir):
    """Chrome to time the page in. On an Apple-silicon Mac whose Python runs under Rosetta, Chrome started from it runs
    as Intel code too, with JavaScript about 25 times slower: it is started as arm64 instead."""
    try:
        rosetta = subprocess.run(["sysctl", "-n", "sysctl.proc_translated"], capture_output=True, text=True).stdout.strip() == "1"
    except OSError:
        rosetta = False
    app = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    if not rosetta or not os.path.exists(app):
        return None
    path = os.path.join(data_dir, "chrome-arm64.sh")
    with open(path, "w") as f:
        f.write(f'#!/bin/sh\nexec arch -arm64 "{app}" "$@"\n')
    os.chmod(path, 0o755)
    return path


def browser(data_dir, key, lab, loads):
    """The page in Chrome: from navigation to the notebook drawn, the notebook read's own timing, and what was drawn."""
    from playwright.sync_api import sync_playwright
    port = free_port()
    env = {**os.environ, "RELAY_DATA": data_dir, "RELAY_ADMIN_TOKEN": ADMIN, "RELAY_BACKUPS": "0", "RELAY_DIGEST": "0",
           "RELAY_WATCH": "0", "RELAY_NEEDS": "0"}
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "relay.hub:app", "--port", str(port), "--log-level", "warning"],
                         cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(600):
            try:
                urllib.request.urlopen(base + "/health/live", timeout=2)
                break
            except Exception:
                time.sleep(0.1)
        out = []
        with sync_playwright() as pw:
            exe = chrome_path(data_dir)
            b = pw.chromium.launch(executable_path=exe) if exe else pw.chromium.launch(channel="chrome")
            for i in range(loads):
                ctx = b.new_context(viewport={"width": 1440, "height": 900}, service_workers="block")
                ctx.add_init_script(f"try {{ localStorage.setItem('relay_key', {json.dumps(key)}); }} catch (e) {{}}")
                page = ctx.new_page()
                page.goto(base + f"/app#n/{lab}")
                page.wait_for_selector("#nb section.cell[data-cell^='r'], #nb section.cell[data-cell^='t']", timeout=180_000)
                got = page.evaluate("""() => new Promise((ok) => requestAnimationFrame(() => setTimeout(() => {
                  const nav = performance.getEntriesByType('navigation')[0];
                  const r = performance.getEntriesByType('resource').filter((e) => /\\/notebook(\\?|$)/.test(e.name)).pop();
                  ok({ drawn: performance.now(), nb_start: r ? r.startTime : null, nb_first_byte: r ? r.responseStart : null,
                       nb_end: r ? r.responseEnd : null, wire: r ? r.encodedBodySize : null, body: r ? r.decodedBodySize : null,
                       cells: document.querySelectorAll('#nb section.cell[data-cell]').length,
                       nodes: document.getElementsByTagName('*').length, dom_ready: nav ? nav.domContentLoadedEventEnd : null });
                }, 0)))""")
                got["draw_after_read"] = got["drawn"] - (got["nb_end"] or 0)
                out.append(got)
                print(f"  load {i + 1}: drawn at {got['drawn']:.0f} ms · notebook read {got['nb_start']:.0f}→{got['nb_end']:.0f} ms "
                      f"(first byte at {got['nb_first_byte']:.0f}) · drawing after the read {got['draw_after_read']:.0f} ms · "
                      f"{got['cells']} cells drawn · {got['nodes']} DOM nodes · wire {got['wire'] / 1e6:.2f} MB, body {got['body'] / 1e6:.2f} MB")
                ctx.close()
            b.close()
        med = lambda k: statistics.median(x[k] for x in out)
        print(f"  median: drawn at {med('drawn'):.0f} ms, drawing after the read {med('draw_after_read'):.0f} ms, {med('cells'):.0f} cells, "
              f"{med('nodes'):.0f} nodes")
        return out
    finally:
        p.terminate()
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=1817)
    ap.add_argument("--other-runs", type=int, default=3000)
    ap.add_argument("--tasks", type=int, default=475)
    ap.add_argument("--checks", type=int, default=37)
    ap.add_argument("--experiments", type=int, default=242)
    ap.add_argument("--datachecks", type=int, default=569)
    ap.add_argument("--ideas", type=int, default=48)
    ap.add_argument("--scale", type=float, default=1.0, help="every count above times this (0.33 for about 1,000 cells, 3.2 for 10,000)")
    ap.add_argument("--box-files", type=int, default=0, help="data files listed in each run's sandbox manifest (sandbox.py stages up to 500)")
    ap.add_argument("--box-packages", type=int, default=1, help="pinned packages listed in each run's manifest (up to 400)")
    ap.add_argument("--reads", type=int, default=3)
    ap.add_argument("--browser", action="store_true", help="also open the page in Chrome (needs playwright and Chrome)")
    ap.add_argument("--loads", type=int, default=3)
    ap.add_argument("--keep", help="seed into this folder and keep it (seeded once: a second run reuses it)")
    a = ap.parse_args()
    for k in ("RELAY_BACKUPS", "RELAY_DIGEST", "RELAY_WATCH", "RELAY_NEEDS"):
        os.environ.setdefault(k, "0")
    for k in ("runs", "other_runs", "tasks", "checks", "experiments", "datachecks", "ideas"):
        setattr(a, k, max(1, round(getattr(a, k) * a.scale)))
    data = a.keep or tempfile.mkdtemp(prefix="nb-bench-")
    meta = os.path.join(data, "bench.json")
    try:
        if a.keep and os.path.exists(meta):
            with open(meta) as f:
                key, lab = json.load(f)
            print(f"reusing the hub seeded in {data}")
        else:
            t = time.perf_counter()
            key, lab = seed(data, a.runs, a.other_runs, a.tasks, a.checks, a.experiments, a.datachecks, a.ideas,
                            a.box_files, a.box_packages)
            with open(meta, "w") as f:
                json.dump([key, lab], f)
            print(f"seeded in {time.perf_counter() - t:.1f} s: {a.runs} runs here and {a.other_runs} in other labs, "
                  f"{a.tasks + a.checks} tasks, {a.experiments} approved runs, {a.datachecks} data checks, {a.ideas} ideas")
        measure(data, key, lab, a.reads)
        if a.browser:
            print("\nthe page, in Chrome:")
            browser(data, key, lab, a.loads)
    finally:
        if not a.keep:
            shutil.rmtree(data, ignore_errors=True)


if __name__ == "__main__":
    main()
