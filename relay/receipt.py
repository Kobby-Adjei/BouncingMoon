"""Receipts: a verdict anyone can check without trusting the hub.

A receipt is one JSON document for one hypothesis, signed with the hub's own Ed25519 key. It carries:
- the hypothesis, its declared test (metric, arms, direction, seeds per arm) and when it was declared;
- the verdict, each gate's state and reason, and who (if anyone) overrode the gates;
- every number the test counted, with the run it came from, and the p-values;
- each run: who ran it, sha256 of its code and its output, the files it was given, and its witness: "hub" when the
  hub ran it in the lab's cloud machine and saw its output itself, "runner" when the user's own machine reported it;
- each piece of evidence a claim quoted: its sha256, the quote and where it sits, and how the hub checked it;
- each check: who did it, their company as the hub knows it, their verdict, and what they opened themselves.

Verify one offline, with no access to the hub:

    python -m relay.receipt verify receipt.json [--key <hex public key>] [--run code_run:3=output.txt ...]

It checks the signature, recomputes the declared test from the counted numbers with the same rules (so changing any
number fails), and, given a run's output, checks its hash and that every number counted from it is really in it.
What it can't prove: that a "runner" run's output is what the code would print. That is the user's machine's word,
and the receipt says so.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import sys
import time
from typing import Optional

KIND = "bouncingmoon.verdict"
VERSION = 1


def canonical(obj) -> bytes:
    """The exact bytes signed: keys sorted, no spaces, UTF-8."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def sha(text) -> str:
    return hashlib.sha256(text.encode() if isinstance(text, str) else (text or b"")).hexdigest()


class Signer:
    """The hub's receipt key: made once, kept in its data folder, never sent anywhere. Its public half is published."""
    def __init__(self, data_dir: str):
        from .cli import ed25519_public
        path = os.path.join(data_dir, "receipt-key")
        if not os.path.exists(path):
            seed = os.urandom(32)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(seed.hex())
        with open(path) as f:
            self.seed = bytes.fromhex(f.read().strip())
        self.public = ed25519_public(self.seed)
        self.key_id = hashlib.sha256(self.public).hexdigest()[:16]

    def sign(self, body: dict) -> dict:
        from .cli import ed25519_sign
        sig = ed25519_sign(self.seed, canonical(body))
        return {**body, "signature": {"alg": "ed25519", "key": self.public.hex(), "key_id": self.key_id,
                                      "value": base64.b64encode(sig).decode()}}


# ------------------------------------------------------------ building one, from the hub's record
def _run(c, ref: str) -> Optional[dict]:
    if ref.startswith("code_run:") and ref.split(":", 1)[1].isdigit():
        x = c.execute("SELECT * FROM code_runs WHERE id=?", (int(ref.split(":", 1)[1]),)).fetchone()
        if not x:
            return None
        m = json.loads(x["manifest"] or "{}")
        return {"id": ref, "by": x["by"], "task": x["task"], "witness": "hub", "exit_code": x["exit_code"],
                "code_sha256": sha(x["code"]), "stdout_sha256": sha(x["stdout"] or ""), "stdout_bytes": len((x["stdout"] or "").encode()),
                "inputs": [{"name": f.get("name"), "sha256": f.get("sha256")} for f in m.get("files") or [] if isinstance(f, dict)],
                "packages": m.get("packages") or [], "created": x["created"]}
    x = c.execute("SELECT * FROM experiments WHERE id=?", (ref,)).fetchone() if c.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='experiments'").fetchone() else None
    if not x:
        return None
    return {"id": ref, "by": x["proposed_by"], "task": x["task"] if "task" in x.keys() else None, "witness": "runner",
            "runner": x["runner"], "approved_by": x["approved_by"], "exit_code": x["exit_code"],
            "code_sha256": sha(x["code"]), "log_sha256": sha(x["log"] or ""), "created": x["created"]}


def build(c, hid: str, origin: str = "") -> dict:
    """The unsigned receipt for one hypothesis, as the hub's record has it now."""
    from .hypotheses import GATES_VERSION, SEEDS_MIN
    from .providers import known_company
    r = c.execute("SELECT * FROM hypotheses WHERE id=?", (hid,)).fetchone()
    if not r:
        raise LookupError(f"No hypothesis {hid}.")
    g = json.loads(r["gates"] or "{}")
    code = g.get("code") or {}
    d = code.get("test") or {}
    test = ({"metric": r["metric"], "arm": r["arm"], "baseline": r["baseline"], "higher": bool(r["higher"]),
             "seeds": r["seeds"] if "seeds" in r.keys() and r["seeds"] else None} if r["metric"] else None)
    tasks = c.execute("SELECT * FROM lab_tasks WHERE hypothesis=? ORDER BY id", (hid,)).fetchall()
    ids = [t["id"] for t in tasks]
    runs = sorted(set(d.get("runs") or []) | {x["run"] for x in c.execute("SELECT run FROM hypothesis_runs WHERE hypothesis=?", (hid,))})
    evidence = []
    for t in tasks:
        for cl in c.execute("SELECT * FROM claims WHERE task=? ORDER BY rowid", (t["id"],)):
            ev = c.execute("SELECT * FROM evidence WHERE id=?", (cl["evidence"],)).fetchone() if cl["evidence"] else None
            evidence.append({"task": t["id"], "by": t["owner"], "finding": t["finding"], "claim": cl["text"], "kind": cl["kind"],
                             "status": cl["status"], "quote": cl["quote"], "start": cl["start"], "end": cl["end"],
                             "evidence": ({"id": ev["id"], "kind": ev["kind"], "ref": ev["ref"], "url": ev["url"], "title": ev["title"],
                                           "sha256": sha(ev["text"] or ""), "retracted": bool(ev["retracted"]),
                                           "abstract_only": bool(ev["abstract_only"])} if ev else None)})
    checks = []
    for t in ids:
        for k in c.execute("SELECT * FROM lab_tasks WHERE checks=? AND kind='check' ORDER BY id", (t,)):
            checks.append({"task": k["id"], "checks": t, "by": k["owner"], "company": known_company(c, k["owner"]),
                           "of": known_company(c, next(x["owner"] for x in tasks if x["id"] == t)), "verdict": k["verdict"],
                           "status": k["status"], "finished": k["finished"],
                           "opened": sorted({e["ref"] for e in c.execute("SELECT ref FROM evidence WHERE task=?", (k["id"],))})})
    keep = ("arm", "seed", "value", "run")
    return {
        "kind": KIND, "v": VERSION, "issued": time.time(), "hub": origin,
        "gates_version": (r["gates_version"] if "gates_version" in r.keys() and r["gates_version"] else GATES_VERSION),
        "hypothesis": {"id": r["id"], "lab": r["lab"], "text": r["text"], "by": r["by"], "created": r["created"], "bar": bool(r["bar"])},
        "test": test, "declared_at": r["declared_at"] if "declared_at" in r.keys() else None,
        "status": r["status"], "reason": r["reason"], "decided_by": r["decided_by"],
        "gates": {name: {"state": x.get("state"), "why": x.get("why"), "says": x.get("says")} for name, x in g.items()},
        "counted": ({"rows": [{k: u.get(k) for k in keep} for u in d.get("rows") or []], "planned": d.get("planned"),
                     "p_win": d.get("p_win"), "p_loss": d.get("p_loss"), "alpha": d.get("alpha"), "effect": d.get("effect"),
                     "extra": d.get("extra"), "repeats": d.get("repeats"), "seeds_min": SEEDS_MIN} if d else None),
        "runs": [x for x in (_run(c, ref) for ref in runs) if x],
        "evidence": evidence,
        "checks": checks,
    }


# ------------------------------------------------------------ checking one, offline
def verify(receipt: dict, key_hex: Optional[str] = None, outputs: Optional[dict] = None) -> list:
    """Problems with a receipt, or [] when it holds: its signature, its verdict recomputed from its own numbers, and
    (given {run id: output text}) each run's output hash and the numbers counted from it."""
    from .cli import ed25519_verify
    problems = []
    sig = receipt.get("signature") or {}
    body = {k: v for k, v in receipt.items() if k != "signature"}
    if receipt.get("kind") != KIND:
        problems.append("Not a BouncingMoon verdict receipt.")
    try:
        pub = bytes.fromhex(sig.get("key") or "")
        good = sig.get("alg") == "ed25519" and ed25519_verify(pub, canonical(body), base64.b64decode(sig.get("value") or ""))
    except (ValueError, TypeError):
        good = False
    if not good:
        problems.append("The signature doesn't match: the receipt was changed after the hub signed it, or wasn't signed by it.")
    if key_hex and (sig.get("key") or "").lower() != key_hex.lower():
        problems.append("It was signed by a different key than the one you trust for this hub.")
    t, k = receipt.get("test"), receipt.get("counted")
    if t and k is not None:
        from .hypotheses import directed_test, judge
        rows = [dict(u, task=None) for u in k.get("rows") or []]
        d = directed_test(rows, t["arm"], t["baseline"], bool(t["higher"]), t.get("seeds"))
        if len(d["rows"]) != len(rows):
            problems.append("Its counted numbers aren't one per arm and seed within the planned seeds.")
        for name in ("p_win", "p_loss"):
            a, b = d.get(name), k.get(name)
            if (a is None) != (b is None) or (a is not None and not math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-15)):
                problems.append(f"{name} recomputed from its numbers is {a}, not the {b} it states.")
        stated = ((receipt.get("gates") or {}).get("code") or {}).get("why")
        j = judge(d, t["metric"], False, t.get("seeds"))["why"]
        if stated in ("pass", "wrong_way", "noise", "few_seeds", "flat", "broken", "not_run") and j != stated:
            problems.append(f"Its numbers give the verdict {j}, not the {stated} it states.")
    for ref, text in (outputs or {}).items():
        run = next((x for x in receipt.get("runs") or [] if x["id"] == ref), None)
        if not run:
            problems.append(f"{ref} isn't one of the receipt's runs.")
            continue
        want = run.get("stdout_sha256") or run.get("log_sha256")
        if sha(text) != want:
            problems.append(f"{ref}: that output's sha256 isn't the one the receipt has.")
            continue
        from .hypotheses import parse_metrics, seed_key
        printed = {(m["arm"], seed_key(m["seed"]), m["value"]) for m in parse_metrics(text) if (t or {}).get("metric") == m["name"]}
        for u in (k or {}).get("rows") or []:
            if u.get("run") == ref and (u["arm"], seed_key(u["seed"]), u["value"]) not in printed:
                problems.append(f"{ref}: it never printed {u['arm']} seed {u['seed']} = {u['value']}, which the receipt counts.")
    return problems


def main(argv=None) -> int:   # pragma: no cover - a command; verify() is what's tested
    import argparse
    p = argparse.ArgumentParser(prog="python -m relay.receipt", description="Check a BouncingMoon verdict receipt offline.")
    sub = p.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify")
    v.add_argument("receipt")
    v.add_argument("--key", help="the hub's public key (hex), from its /v1/receipt-key")
    v.add_argument("--run", action="append", default=[], help="RUN_ID=FILE: a run's output, to check against the receipt")
    a = p.parse_args(argv)
    with open(a.receipt) as f:
        receipt = json.load(f)
    outputs = {}
    for item in a.run:
        ref, _, path = item.partition("=")
        with open(path) as f:
            outputs[ref] = f.read()
    problems = verify(receipt, a.key, outputs)
    h = receipt.get("hypothesis") or {}
    if problems:
        print(f"Does NOT hold: {h.get('id')}")
        for x in problems:
            print(f"  - {x}")
        return 1
    hub_runs = [x["id"] for x in receipt.get("runs") or [] if x.get("witness") == "hub"]
    own = [x["id"] for x in receipt.get("runs") or [] if x.get("witness") != "hub"]
    print(f"Holds: {h.get('id')} [{receipt.get('status')}] {h.get('text')}")
    if receipt.get("counted"):
        print(f"  Its verdict recomputes from its {len(receipt['counted']['rows'])} counted numbers (gates version {receipt.get('gates_version')}).")
    if hub_runs:
        print(f"  Witnessed by the hub: {', '.join(hub_runs)}.")
    if own:
        print(f"  Reported by the user's own machine (the receipt can't vouch for what the code printed): {', '.join(own)}.")
    if receipt.get("decided_by"):
        print(f"  {receipt['decided_by']} decided it, overriding the gates.")
    return 0


if __name__ == "__main__":   # pragma: no cover
    sys.exit(main())
