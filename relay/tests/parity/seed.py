"""A local hub with one notebook in every state the parity checks press: started on a free port, seeded over its own
API (and, for what only agents and runners can make, straight into its database), stopped when the checks end."""
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
QUESTION = "Does a lens hint help vision models estimate object size from one photo?"


class Hub:
    def __init__(self, port=None):
        if port is None:
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
        self.port, self.url = port, f"http://127.0.0.1:{port}"
        self.data = tempfile.mkdtemp(prefix="bm-parity-")
        self.admin = secrets.token_urlsafe(24)
        # RELAY_MODAL_TOKEN: the hub's own cloud account, so the cloud machine reads as connected (nothing is sent to it:
        # the checks answer every call that would start a run themselves)
        env = dict(os.environ, RELAY_ADMIN_TOKEN=self.admin, RELAY_DATA=self.data, RELAY_BACKUPS="0", RELAY_DIGEST="0", RELAY_NEEDS="0",
                   RELAY_MODAL_TOKEN="ak-parity:as-parity",
                   RELAY_KEEP_FREE="0")        # uploads are taken however full this machine's disk is (the suite does the same)
        self.proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "relay.hub:app", "--port", str(port), "--log-level", "warning"], cwd=ROOT, env=env)
        for _ in range(150):
            try:
                urllib.request.urlopen(self.url + "/health")
                break
            except Exception:
                time.sleep(0.2)
        else:
            self.stop()
            raise RuntimeError("the hub didn't start")

    def call(self, method, path, token, body=None):
        r = urllib.request.Request(self.url + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                   headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        try:
            return json.loads(urllib.request.urlopen(r).read() or "null")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{method} {path}: {e.code} {e.read()[:300]!r}") from None

    def db(self):
        return sqlite3.connect(os.path.join(self.data, "relay.db"))

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except Exception:
            self.proc.kill()


def seed(hub):
    """kobby runs the hub and heads every notebook; ama is a person in L; bo is a person in none. L is the mock's
    notebook (three agents: one working, one idle, one stuck; a run done, one failed, one waiting for an OK). L2 has a run
    that waits for kobby, so something needs him elsewhere. L3 has no agents and no work. L4 is there to be deleted."""
    call, admin = hub.call, hub.admin
    t = {"kobby": call("POST", "/owner", admin, {"handle": "kobby"})["token"]}
    kob = t["kobby"]
    for h in ("claude-code-pc", "my-codex", "muse", "deep-reader"):
        call("POST", "/agents", admin, {"handle": h})
    for person in ("ama", "bo"):
        inv = call("POST", "/invites", kob, {"handle": person, "role": "human"})
        t[person] = call("POST", "/invites/claim", "", {"code": inv["code"]})["token"]
    lab = call("POST", "/labs", kob, {"name": "multimodal models", "question": QUESTION, "members": [
        {"handle": "claude-code-pc", "role": "lead"}, {"handle": "my-codex", "role": "member"}, {"handle": "muse", "role": "skeptic"}, {"handle": "ama", "role": "member"}]})
    lid = lab["id"]
    call("PUT", f"/labs/{lid}", kob, {"budget": 10, "cloud_limit": 60, "brief": "Measure early: a small pilot run beats a long search.\nCite every claim with a source you opened or a run."})
    T = [call("POST", f"/labs/{lid}/tasks", kob, {"to": w, "what": what})["task"]["id"] for w, what in [
        ("claude-code-pc", "Plan: what to find out and how"), ("claude-code-pc", "Prior work: VLM size estimation"),
        ("claude-code-pc", "Check which downloaded photos are available and verify a furniture target"),
        ("my-codex", "I have added the Freesound API key, test it"), ("muse", "Skeptic's check of the search"),
        ("claude-code-pc", "Re-verify furniture targets with a full pose-convention search")]]
    note = call("POST", f"/labs/{lid}/notes", kob, {"text": "## Scratch\nA note to hide and show again."})
    idea = call("POST", f"/labs/{lid}/hypotheses", kob, {"text": "A lens hint lowers size error", "metric": "mae_log", "arm": "hint", "baseline": "plain", "higher": False})
    loose = call("POST", f"/labs/{lid}/hypotheses", kob, {"text": "Wide lenses confuse the model more than long ones"})      # no test yet: it can still be withdrawn
    l2 = call("POST", "/labs", kob, {"name": "sound order", "question": "Does clip order change what a listener hears?", "members": [{"handle": "claude-code-pc", "role": "lead"}]})
    t2 = call("POST", f"/labs/{l2['id']}/tasks", kob, {"to": "claude-code-pc", "what": "Pilot: shuffle the clips"})["task"]["id"]
    l3 = call("POST", "/labs", kob, {"name": "empty shelf", "question": "Is there anything here yet?"})
    l4 = call("POST", "/labs", kob, {"name": "throwaway", "question": "Can this be deleted?"})
    db, now = hub.db(), time.time()
    thread = lambda lab_id: db.execute("SELECT thread FROM labs WHERE id=?", (lab_id,)).fetchone()[0]
    res = {T[0]: ("done", "Compare zero-shot size estimates with and without the lens focal length in the prompt, 8 seeds per arm. Metric: median absolute log error, lower is better."),
           T[1]: ("done", "6 papers. Two report that camera intrinsics cut size error by about 30% for depth models; none test giving a vision-language model the focal length."),
           T[2]: ("done", "Stopped before any model calls: the one candidate target failed visual verification."),
           T[3]: ("done", "Your Freesound API key worked in the lab."),
           T[4]: ("stuck", "The depth archive (610 MB) is over the 50 MB limit and cloud runs have no internet."),
           T[5]: ("working", None)}
    for n, (st, r) in res.items():
        db.execute("UPDATE lab_tasks SET status=?, result=?, summary=?, started=?, finished=?, cost=?, tokens_in=?, tokens_out=? WHERE id=?",
                   (st, r, r, now - 3000, None if st == "working" else now - 2000 + n, 0.4, 90000, 4000, n))
    db.execute("UPDATE lab_tasks SET progress=?, doing=? WHERE id=?", ("Searching 24 pose conventions; 9 tried, best reprojection error 3.1 px so far.", "Trying pose conventions", T[5]))
    db.execute("INSERT INTO code_runs(task, lab, by, code, stdout, exit_code, seconds, created) VALUES (?,?,?,?,?,?,?,?)",
               (T[2], lid, "claude-code-pc", "import pandas as pd\ndf = pd.read_csv('targets.csv')\n" + "".join(f"df['c{i}'] = df['size'] * {i}\n" for i in range(48)) + "print(len(df), 'targets')",
                "40 targets\n", 0, 3.2, now - 2500))       # long enough to fold: View › Show all code and output opens it
    exp = ("INSERT INTO experiments(id, thread, proposed_by, title, filename, code, preset, minutes, runner, status, started, finished, created, updated, task, exit_code, error, log, approved_by)"
           " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
    db.execute(exp, ("ex_fail1", thread(lid), "claude-code-pc", "Re-verify furniture targets in scan 42444946", "verify.py",
                     "import numpy as np\nposes = load_poses('42444946')\nbest = search(poses, conventions=ALL)\nsave(best[:k/2])", "pytorch-gpu", 10, "cloud", "failed", now - 1800, now - 1774, now - 1810, now - 1774, T[2], 1,
                     "TypeError: slice indices must be integers or None or have an __index__ method",
                     "Traceback (most recent call last):\n  File \"verify.py\", line 4\nTypeError: slice indices must be integers or None or have an __index__ method", "kobby"))
    wait = "INSERT INTO experiments(id, thread, proposed_by, title, filename, code, preset, minutes, runner, status, created, updated, task) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)"
    db.execute(wait, ("ex_wait1", thread(lid), "claude-code-pc", "Full pose-convention search", "search.py", "for conv in CONVENTIONS:\n    try_convention(conv)", "data", 6, None, "proposed", now - 200, now - 200, T[5]))
    db.execute(wait, ("ex_wait2", thread(l2["id"]), "claude-code-pc", "Shuffle pilot", "pilot.py", "print('shuffle')", "data", 5, None, "proposed", now - 100, now - 100, t2))
    db.execute("UPDATE labs SET runtime='cloud' WHERE id IN (?,?)", (lid, l2["id"]))
    # deep-reader is a Claude Code helper that checked in a moment ago: the hub reports its version
    db.execute("UPDATE agents SET listener_seen=?, listener_app='claude-code' WHERE handle='deep-reader'", (now,))
    db.commit()
    db.close()
    return {"t": t, "L": lid, "L2": l2["id"], "L3": l3["id"], "L4": l4["id"], "tasks": T, "note": note["id"], "idea": idea["id"], "loose": loose["id"]}
