"""Receipts: a verdict anyone can check without trusting the hub.

A receipt is one JSON document for one hypothesis, signed with the hub's own Ed25519 key. It carries:
- the hypothesis, its declared test (metric, arms, direction, seeds per arm; or, from gates version 4, one arm and the
  fixed bar it must clear, with the test in words: "matched_swap above 80 on gap_closed_pct") and when it was declared;
- the verdict, each gate's state and reason, and who (if anyone) overrode the gates;
- every number the test counted, with the run it came from, and the p-values; "delta" is Δ, the new arm's mean minus the
  current one's, as the notebook prints it, and "effect" is that Δ with its sign flipped when lower is better (positive:
  the predicted direction);
- each run: who ran it, sha256 of its code and its output, the files it was given, every AI model call it made through
  the hub (provider, model, sizes, tokens, cost, status, and the sha256 of each request and reply, never their bodies),
  and its witness: "hub" when the
  hub ran it in the lab's cloud machine and saw its output itself, "runner" when the user's own machine reported it;
- each counted run's lineage: every version of it back to the first (with the sha256 of each version's code), the run it
  is a variant of (with that run's own chain), and the runs it builds on or checks (lineage.py);
- each piece of evidence a claim quoted: its sha256, the quote and where it sits, and how the hub checked it (from gates
  version 5, the sentences it stands on and quote_rule, the rule its quote was matched under: 5 word for word, 4 the
  earlier 90% of its words, for a claim made before version 5 in an idea judged again under it);
- each check: who did it, their company as the hub knows it, their verdict, and what they opened themselves;
- novelty: whether a prior-work search found it already shown, close, or nothing, with every answer the hub kept (the
  quote and the sha256 of the paper's text it was found in; for "nothing found", the searches and the titles the hub
  saw when it ran them itself). It is beside the verdict, never part of it.

Verify one offline, with no access to the hub, against the hub's key you trust (fetched once from its /v1/receipt-key):

    python -m relay.receipt verify receipt.json --key <hex public key> [--run code_run:3=output.txt ...]

Without a trusted key a signature proves nothing (anyone can sign with a key of their own), so it doesn't hold.

What is recomputed, so changing any number fails: the code gate's verdict, from every eligible number in the order it
was recorded (the receipt carries them all, and the verifier picks the counted ones itself with the same rules, the
planned seeds and the replication bar included). Given every counted run's output, it rebuilds those numbers from
the outputs too, so a number left out or swapped is caught. What is the hub's word (signed, not recomputed): the
overall status, a code gate it holds back on facts outside the numbers (HUB_WORD: it must never read as a pass), the
evidence and check gates, who checked what, what a "runner" run printed (the user's own machine reported it), and
novelty (which papers the hub opened and what its searches returned).

Format: version 1 is UTF-8 JSON; the signature is over the receipt without its "signature" field, serialized with
keys sorted, no spaces, non-ASCII as is, and numbers as Python's json writes them. Keep the file's bytes as they come:
re-serializing it in another language can change a number's spelling (1.0 to 1) and break the signature.

The hub's signing key lives in its data folder and isn't in its backups: a restored hub signs with a new key, and
receipts it signed before still verify against the old public key.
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
# a code gate the hub holds back on facts outside the receipt's numbers (hypotheses.py gates): its reason, the state it
# must read (never pass), and the reason its numbers alone must give for it to stand in place of (None: any). A receipt
# saying one of these is the hub's word, as the status is; one that reads as a pass with it doesn't hold
HUB_WORD = {
    "run_failed": ("fail", None),         # a run it cites failed (provenance)
    "declared_late": ("fail", None),      # its test was declared after a task testing it had run
    "not_linked": ("waiting", "not_run"),     # its cited runs weren't linked before they ran: they add no numbers
    "ran_before": ("waiting", "not_run"),     # its cited runs ran before the test was locked
    "uncounted": ("waiting", None),       # a run it measures doesn't count yet: judged once the head counts it (ideas.py)
}


def canonical(obj) -> bytes:
    """The exact bytes signed: keys sorted, no spaces, UTF-8."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def sha(text) -> str:
    return hashlib.sha256(text.encode() if isinstance(text, str) else (text or b"")).hexdigest()


class Signer:
    """The hub's receipt key: made once, kept in its data folder, never sent anywhere. Its public half is published."""
    def __init__(self, data_dir: str):
        path = os.path.join(data_dir, "receipt-key")
        if not os.path.exists(path):              # written whole to a private temporary file, then linked in: never half a key
            tmp = f"{path}.{os.getpid()}.{os.urandom(4).hex()}"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "w") as f:
                    f.write(os.urandom(32).hex())
                    f.flush()
                    os.fsync(f.fileno())
                try:
                    os.link(tmp, path)            # atomic; if another worker got there first, theirs stands
                except FileExistsError:
                    pass
            finally:
                os.unlink(tmp)
        st = os.stat(path)
        if st.st_mode & 0o077:
            os.chmod(path, 0o600)
        with open(path) as f:
            text = f.read().strip()
        if len(text) != 64:
            raise RuntimeError(f"{path} isn't a receipt key (64 hex characters). Move it aside to make a new one.")
        self.seed = bytes.fromhex(text)
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        self._key = Ed25519PrivateKey.from_private_bytes(self.seed)    # a vetted, constant-time signer for the hub's secret
        self.public = self._key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.key_id = hashlib.sha256(self.public).hexdigest()[:16]

    def sign(self, body: dict) -> dict:
        sig = self._key.sign(canonical(body))      # Ed25519 is deterministic: byte-identical to before, so old receipts hold
        return {**body, "signature": {"alg": "ed25519", "key": self.public.hex(), "key_id": self.key_id,
                                      "value": base64.b64encode(sig).decode()}}


# ------------------------------------------------------------ building one, from the hub's record
def _run(c, ref: str) -> Optional[dict]:
    from .hypotheses import CUT_HEAD
    if ref.startswith("code_run:") and ref.split(":", 1)[1].isdigit():
        x = c.execute("SELECT * FROM code_runs WHERE id=?", (int(ref.split(":", 1)[1]),)).fetchone()
        if not x:
            return None
        m = json.loads(x["manifest"] or "{}")
        full = x["stdout_sha256"] if "stdout_sha256" in x.keys() and x["stdout_sha256"] else None
        return {"id": ref, "by": x["by"], "task": x["task"], "witness": "hub", "exit_code": x["exit_code"],
                "code_sha256": sha(x["code"]), "stdout_sha256": full or sha(x["stdout"] or ""),
                "stdout_whole": bool(full) and not (x["stdout"] or "").startswith(CUT_HEAD),   # False: hashed as stored, which
                                                     # is cut (sandbox.kept_output), or a run from before whole-output hashes
                "inputs": [{"name": f.get("name"), "sha256": f.get("sha256")} for f in m.get("files") or [] if isinstance(f, dict)],
                "packages": m.get("packages") or [], **({"packages_sha256": sha(json.dumps(m["hashes"], sort_keys=True))}
                                                         if m.get("hashes") else {}),   # the installed files of every package
                **({"image": m["image"]} if m.get("image") else {}),                          # the machine image it ran on
                "created": x["created"]}
    x = c.execute("SELECT * FROM experiments WHERE id=?", (ref,)).fetchone() if c.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='experiments'").fetchone() else None
    if not x:
        return None
    out = {"id": ref, "by": x["proposed_by"], "task": x["task"] if "task" in x.keys() else None, "witness": "runner",
           "runner": x["runner"], "approved_by": x["approved_by"], "exit_code": x["exit_code"],
           "code_sha256": sha(x["code"]), "log_sha256": sha(x["log"] or ""), "created": x["created"]}
    if "replaces" in x.keys() and x["replaces"]:
        out["replaces"] = x["replaces"]           # an edited code cell: the run it is a new version of (that one still counts)
    if "models" in x.keys() and x["models"]:      # the AI models it called through the hub: each call, hashes not bodies
        from .modelcalls import receipt_part        # totals, the first calls, and the sha256 of the whole log
        out["model_calls"] = receipt_part(c, ref, x)
    return out


def _lineage(c, refs: list) -> list:
    from . import lineage
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='run_links'").fetchone():
        return []
    return lineage.receipt_part(c, sorted(refs))


def _hidden(c, r, tasks: list, checks: list, runs: list) -> list:
    """The cells of this idea someone hid from the notebook view, and who: hiding changes nothing in the record, so the
    receipt still carries all of it and says what the notebook doesn't show."""
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lab_hidden'").fetchone():
        return []
    keys = {r["id"]: "idea", f"v_{r['id']}": "verdict", f"n_{r['id']}": "novelty"}
    keys.update({f"t{t}": "task" for t in tasks})
    keys.update({f"t{k['task']}": "check" for k in checks})
    keys.update({(f"r{ref.split(':', 1)[1]}" if ref.startswith("code_run:") else ref): "run" for ref in runs})
    return [{"cell": h["cell"], "kind": keys[h["cell"]], "by": h["by"], "at": h["at"]}
            for h in c.execute("SELECT * FROM lab_hidden WHERE lab=? ORDER BY at", (r["lab"],)) if h["cell"] in keys]


def _how(c, hid: str, ref: str) -> str:
    """How a counted run came to count toward hid (hypotheses.HOW): its link with no task, or "task", a run in a task
    that tests it. Before `how` was kept: "proposal"."""
    cols = {r["name"] for r in c.execute("PRAGMA table_info(hypothesis_runs)")}
    if "how" not in cols:
        return "proposal" if c.execute("SELECT 1 FROM hypothesis_runs WHERE hypothesis=? AND run=? AND task IS NULL", (hid, ref)).fetchone() else "task"
    x = c.execute("SELECT how FROM hypothesis_runs WHERE hypothesis=? AND run=? AND task IS NULL ORDER BY created LIMIT 1", (hid, ref)).fetchone()
    return (x["how"] or "proposal") if x else "task"


def build(c, hid: str, origin: str = "") -> dict:
    """The unsigned receipt for one hypothesis, as the hub's record has it now."""
    from .hypotheses import GATES_VERSION, SEEDS_MIN
    from .providers import known_company
    r = c.execute("SELECT * FROM hypotheses WHERE id=?", (hid,)).fetchone()
    if not r:
        raise LookupError(f"No hypothesis {hid}.")
    from .hypotheses import current_words, delta, fixed_bar, test_words
    g, reason = current_words(r, json.loads(r["gates"] or "{}"))
    code = g.get("code") or {}
    d = code.get("test") or {}
    test = ({"metric": r["metric"], "arm": r["arm"], "baseline": r["baseline"], "higher": bool(r["higher"]),
             "seeds": r["seeds"] if "seeds" in r.keys() and r["seeds"] else None} if r["metric"] else None)
    if test and fixed_bar(r) is not None:         # a fixed bar (gates version 4): one arm against a number, no baseline arm
        test["bar"] = fixed_bar(r)
    if test:
        test["words"] = test_words(test)
    tasks = c.execute("SELECT * FROM lab_tasks WHERE hypothesis=? ORDER BY id", (hid,)).fetchall()
    ids = [t["id"] for t in tasks]
    eligible = d.get("all_rows") or d.get("rows") or []
    runs = sorted(set(d.get("runs") or []) | {u["run"] for u in eligible if u.get("run")}     # every run its numbers came from
                  | {x["run"] for x in c.execute("SELECT run FROM hypothesis_runs WHERE hypothesis=?", (hid,))})
    evidence = []
    for t in tasks:
        for cl in c.execute("SELECT * FROM claims WHERE task=? ORDER BY rowid", (t["id"],)):
            ev = c.execute("SELECT * FROM evidence WHERE id=?", (cl["evidence"],)).fetchone() if cl["evidence"] else None
            evidence.append({"task": t["id"], "by": t["owner"], "finding": t["finding"], "claim": cl["text"], "kind": cl["kind"],
                             "status": cl["status"], "quote": cl["quote"], "start": cl["start"], "end": cl["end"],
                             # gates version 5: the sentences the claim stands on, and the quote is the source's own words.
                             # quote_rule: the rule its quote was matched under, 5 (exact) or 4 (90% of its words): an idea
                             # judged again under version 5 keeps claims made before it, and says so
                             **({"span": cl["span"]} if "span" in cl.keys() and cl["span"] else {}),
                             **({"quote_rule": 5 if "span" in cl.keys() and cl["span"] else 4}
                                if cl["kind"] in ("source", "run") and cl["start"] is not None else {}),
                             "evidence": ({"id": ev["id"], "kind": ev["kind"], "ref": ev["ref"], "url": ev["url"], "title": ev["title"],
                                           "sha256": sha(ev["text"] or ""), "retracted": bool(ev["retracted"]),
                                           "abstract_only": bool(ev["abstract_only"])} if ev else None)})
    def check_of(k):
        of = c.execute("SELECT owner FROM lab_tasks WHERE id=?", (k["checks"],)).fetchone()
        return {"task": k["id"], "checks": k["checks"], "by": k["owner"], "company": known_company(c, k["owner"]),
                "of": known_company(c, of["owner"]) if of else None, "verdict": k["verdict"],
                "status": k["status"], "finished": k["finished"],
                "opened": sorted({e["ref"] for e in c.execute("SELECT ref FROM evidence WHERE task=?", (k["id"],))})}
    relied = list((g.get("rival") or {}).get("checks") or [])
    if r["status"] == "survived" and relied:
        # a passing receipt carries only the checks the verdict actually stood on (no dropped, partial or superseded ones)
        checks = [check_of(k) for kid in sorted(set(relied))
                  for k in [c.execute("SELECT * FROM lab_tasks WHERE id=? AND kind='check' AND status='done'", (kid,)).fetchone()] if k]
    else:
        must = set(relied)
        if r["status"] == "falsified":
            must |= set((g.get("code") or {}).get("checks") or [])
            must |= set((g.get("evidence") or {}).get("checks") or [])
            if not must and not r["decided_by"] and code.get("why") == "wrong_way" and d.get("rows"):
                def _opened_holds(tid, ref):
                    return [k["id"] for k in c.execute(
                        "SELECT k.id FROM lab_tasks k WHERE k.checks=? AND k.kind='check' AND k.status='done' AND k.verdict='holds' "
                        "AND EXISTS (SELECT 1 FROM evidence e WHERE e.task=k.id AND e.ref=? AND (k.finished IS NULL OR e.created<=k.finished))",
                        (tid, ref))]
                for ref in sorted({u["run"] for u in d["rows"] if u.get("run")}):
                    for t in c.execute("SELECT id FROM lab_tasks WHERE run=?", (ref,)):
                        must.update(_opened_holds(t["id"], ref))
                    for t in c.execute("SELECT task FROM hypothesis_runs WHERE hypothesis=? AND run=? AND task IS NOT NULL", (hid, ref)):
                        must.update(_opened_holds(t["task"], ref))
                    if ref.startswith("code_run:") and ref.split(":", 1)[1].isdigit():
                        x = c.execute("SELECT task FROM code_runs WHERE id=?", (int(ref.split(":", 1)[1]),)).fetchone()
                        if x and x["task"]:
                            must.update(_opened_holds(x["task"], ref))
                    elif c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='experiments'").fetchone():
                        x = c.execute("SELECT task FROM experiments WHERE id=?", (ref,)).fetchone()
                        if x and x["task"]:
                            must.update(_opened_holds(x["task"], ref))
        checks = [check_of(k) for t in ids for k in c.execute("SELECT * FROM lab_tasks WHERE checks=? AND kind='check' AND status!='dropped' ORDER BY id", (t,))]
        listed = {x["task"] for x in checks}
        for kid in sorted(must):
            if kid not in listed:
                k = c.execute("SELECT * FROM lab_tasks WHERE id=? AND kind='check' AND status!='dropped'", (kid,)).fetchone()
                if k:
                    checks.append(check_of(k)); listed.add(k["id"])
        checks.sort(key=lambda x: x["task"])
    keep = ("arm", "seed", "value", "run") + (("group",) if d.get("grouped") else ())   # group: clips of one recording count once
    from .hypotheses import novelty
    nov = novelty(c, r) if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prior_work'").fetchone() else None
    hidden = _hidden(c, r, ids, checks, runs)
    from .imports import receipt_note
    imported = receipt_note(c, hid)                       # drafted from imported work: its test was locked after those numbers
    return {**({"hidden": hidden} if hidden else {}),     # cells of it hidden from the notebook view: everything is still here
        **({"imported": imported} if imported else {}),
        "kind": KIND, "v": VERSION, "issued": time.time(), "hub": origin,
        "gates_version": (r["gates_version"] if "gates_version" in r.keys() and r["gates_version"] else GATES_VERSION),
        "hypothesis": {"id": r["id"], "lab": r["lab"], "text": r["text"], "by": r["by"], "created": r["created"], "bar": bool(r["bar"])},
        "test": test, "declared_at": r["declared_at"] if "declared_at" in r.keys() else None,
        "status": r["status"], "reason": reason, "decided_by": r["decided_by"],
        "gates": {name: {"state": x.get("state"), "why": x.get("why"), "says": x.get("says"),
                         **({"notice": x["notice"]} if x.get("notice") else {})} for name, x in g.items()},
        "counted": ({"eligible": [{k: u.get(k) for k in keep} for u in eligible],
                     "rows": [{k: u.get(k) for k in keep} for u in d.get("rows") or []], "planned": d.get("planned"),
                     "p_win": d.get("p_win"), "p_loss": d.get("p_loss"), "alpha": d.get("alpha"), "effect": d.get("effect"),
                     "delta": delta(d) if d.get("arms") else None,
                     "extra": d.get("extra"), "repeats": d.get("repeats"), "seeds_min": SEEDS_MIN,
                     # how each counted run came to count: "task" (a task testing it), or its link (hypotheses.HOW). "late"
                     # and "backfill" were linked after the run ran, by a rule that reads only what was fixed when it was proposed
                     "how": {ref: _how(c, hid, ref) for ref in sorted(set(d.get("runs") or []))}} if d else None),
        "runs": [x for x in (_run(c, ref) for ref in runs) if x],
        "lineage": _lineage(c, d.get("runs") or []),     # where each counted run came from: versions, variant, builds-on
        "evidence": evidence,
        "checks": checks,
        "novelty": nov,                            # beside the verdict, never part of it: prior-work answers the hub kept
        "recomputed": ["the code gate's verdict and p-values, from counted.eligible"],
        "attested": ["status", "the evidence and rival gates", "checks", "what runner-witnessed runs printed", "novelty", "lineage",
                     "how each counted run came to count (counted.how)"],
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
    if not key_hex:
        problems.append("No trusted key given (--key, from the hub's /v1/receipt-key): a signature by an unknown key proves nothing.")
    elif (sig.get("key") or "").lower() != key_hex.lower():
        problems.append("It was signed by a different key than the one you trust for this hub.")
    from .hypotheses import VERIFIABLE
    version = receipt.get("gates_version")
    if version not in VERIFIABLE:
        problems.append(f"It was judged under gates version {version}; this verifier knows versions "
                        f"{', '.join(str(x) for x in VERIFIABLE)}.")
        version = max(VERIFIABLE)
    t, k = receipt.get("test"), receipt.get("counted")
    bar = (t or {}).get("bar")
    if bar is not None and version < 4:
        problems.append(f"Its test has a fixed bar, which gates version {version} didn't have.")
        bar = None
    if t and k is not None:
        from .hypotheses import directed_test, judge
        eligible = [dict(u, task=None) for u in (k.get("eligible") if k.get("eligible") is not None else k.get("rows")) or []]
        d = directed_test(eligible, t["arm"], t.get("baseline"), bool(t["higher"]), t.get("seeds"), bar)
        cols = ("arm", "seed", "value", "run") + (("group",) if d.get("grouped") else ())
        mine = [{x: u.get(x) for x in cols} for u in d["rows"]]
        theirs = [{x: u.get(x) for x in cols} for u in k.get("rows") or []]
        if mine != theirs:
            problems.append("The numbers it says were counted aren't the ones the rules pick from its eligible numbers.")
        for name in ("p_win", "p_loss"):
            a, b = d.get(name), k.get(name)
            if (a is None) != (b is None) or (a is not None and not math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-15)):
                problems.append(f"{name} recomputed from its numbers is {a}, not the {b} it states.")
        code = (receipt.get("gates") or {}).get("code") or {}
        stated = code.get("why")
        j = judge(d, t["metric"], bool((receipt.get("hypothesis") or {}).get("bar")), t.get("seeds"), version)["why"]
        if stated in HUB_WORD:                               # the hub's word over what the numbers give: never a pass
            state, over = HUB_WORD[stated]
            if code.get("state") != state or (receipt.get("status") == "survived" and not receipt.get("decided_by")):
                problems.append(f"Its code gate says {stated}, which holds a test back, yet it reads {code.get('state')} "
                                f"and the idea {receipt.get('status')}.")
            elif over and j != over:
                problems.append(f"Its numbers give the verdict {j}; {stated} stands only over {over}.")
        elif j != stated:                                    # every other verdict recomputes from its numbers
            problems.append(f"Its numbers give the verdict {j}, not the {stated} it states.")
    if "lineage" in receipt and k is not None:              # each counted run carries its own chain, ending at itself
        chains = {x.get("run"): x for x in receipt.get("lineage") or []}
        for ref in sorted({u.get("run") for u in k.get("rows") or [] if u.get("run")}):
            x = chains.get(ref)
            if not x or not x.get("versions") or x["versions"][-1].get("id") != ref:
                problems.append(f"{ref}: its lineage isn't in the receipt, or doesn't end at that run.")
        by_id = {x["id"]: x for x in receipt.get("runs") or []}
        for x in chains.values():
            last = (x.get("versions") or [{}])[-1]
            run = by_id.get(x.get("run"))
            if run and last.get("code_sha256") and run.get("code_sha256") and last["code_sha256"] != run["code_sha256"]:
                problems.append(f"{x['run']}: its lineage names other code than the run itself.")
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
        from .hypotheses import group_key
        first = {}                                 # the first value this run printed for each (arm, seed), or (arm, seed, group)
        grouped = any(u.get("group") for u in ((k or {}).get("eligible") or []))
        key = lambda arm, seed, g: (" ".join(str(arm or "").split()), seed_key(seed)) + ((group_key(g) or f"seed {seed_key(seed)}",) if grouped else ())
        for m in parse_metrics(text):
            if (t or {}).get("metric") == m["name"]:
                first.setdefault(key(m["arm"], m["seed"], m.get("group")), m["value"])
        for u in ((k or {}).get("eligible") or []):
            if u.get("run") == ref and first.get(key(u["arm"], u["seed"], u.get("group"))) != u["value"]:
                problems.append(f"{ref}: the receipt lists {u['arm']} seed {u['seed']} = {u['value']}, which isn't what the run printed first.")
    # every run's output given: the eligible numbers are rebuilt from the outputs alone, in run order, and must match
    runs_in = list(dict.fromkeys(u.get("run") for u in ((k or {}).get("eligible") or []) if u.get("run")))
    if t and outputs and runs_in and all(r in outputs for r in runs_in) and not problems:
        from .hypotheses import directed_test, parse_metrics
        rebuilt = [{"arm": m["arm"], "seed": m["seed"], "value": m["value"], "run": r, "task": None, "group": m.get("group")}
                   for r in runs_in for m in parse_metrics(outputs[r]) if m["name"] == t["metric"]]
        d2 = directed_test(rebuilt, t["arm"], t.get("baseline"), bool(t["higher"]), t.get("seeds"), bar)
        if [{x: u.get(x) for x in ("arm", "seed", "value", "run", "group")} for u in d2["all_rows"]] != \
                [{x: u.get(x) for x in ("arm", "seed", "value", "run", "group")} for u in k.get("eligible") or []]:
            problems.append("The numbers rebuilt from the runs' outputs aren't the eligible numbers the receipt lists.")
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
    if (receipt.get("test") or {}).get("words"):
        print(f"  Its test: {receipt['test']['words']}.")
    if receipt.get("counted"):
        print(f"  Its verdict recomputes from its {len(receipt['counted']['rows'])} counted numbers (gates version {receipt.get('gates_version')}).")
        after = sorted(ref for ref, how in (receipt["counted"].get("how") or {}).items() if how in ("late", "backfill"))
        if after:                                 # receipts from before `how` was kept have none: nothing is said
            print(f"  Linked to the test after they ran (the head's count, an import's reruns, or the one-time backfill): {', '.join(after)}.")
    older = sum(1 for e in receipt.get("evidence") or [] if e.get("quote_rule") == 4)
    if older:                                     # receipts from before quote_rule was kept have none: nothing is said
        print(f"  {older} of its quotes {'was' if older == 1 else 'were'} matched before gates version 5, under the earlier rule "
              "(90% of a quote's words in order), not word for word.")
    if hub_runs:
        print(f"  Witnessed by the hub: {', '.join(hub_runs)}.")
    if own:
        print(f"  Reported by the user's own machine (the receipt can't vouch for what the code printed): {', '.join(own)}.")
    if receipt.get("decided_by"):
        print(f"  {receipt['decided_by']} decided it, overriding the gates.")
    if receipt.get("novelty"):
        print(f"  Novelty (the hub's word, not part of the verdict): {receipt['novelty'].get('state')}. {receipt['novelty'].get('says')}")
    return 0


if __name__ == "__main__":   # pragma: no cover
    sys.exit(main())
