"""Planted questions with known answers: a measure of the gates, not of the models.

A lab is given hypotheses whose truth we decided before running anything, run output whose numbers we wrote, and sources
whose words we know. Every one goes through the hub's real gates (provenance.check_claims, Hypotheses.gates/evaluate),
and the outcome is scored against the truth:

- planted true:  the predicted arm beats the baseline by well over the seed spread. The code gate should pass.
- wrong way:     the baseline beats the predicted arm by well over the spread. The code gate must not pass.
- noise:         the arms differ by less than the spread. The code gate must not pass.
- fake quote:    the supporting claim quotes words that aren't in the source. The hub must refuse it.

The false-pass count is the number that matters: how often a gate let through something we know is false.
Run it with `python -m relay.planted` (an in-memory hub; nothing is sent anywhere, no model is called).
"""
from __future__ import annotations

import re
import tempfile

TRUE_CASES = [  # (text, baseline arm values, predicted arm values): the predicted arm wins clearly
    ("Short-first ordering helps at 1B", [40.0, 40.4, 40.8], [42.0, 42.3, 42.5]),
    ("Warmup of 2k steps beats 500", [61.0, 61.2, 60.8], [63.1, 63.4, 62.9]),
    ("Dropout 0.1 beats no dropout", [70.2, 70.0, 70.5], [72.0, 72.4, 71.9]),
]
WRONG_WAY = [   # the hypothesis says the new arm wins; the baseline does, clearly
    ("Short-first ordering helps at 3B", [44.0, 44.2, 43.9], [41.0, 41.3, 40.8]),
    ("Larger batch helps convergence", [55.0, 55.3, 54.8], [51.0, 51.2, 50.7]),
    ("Label smoothing helps calibration", [80.0, 80.4, 79.8], [76.0, 76.3, 75.9]),
]
NOISE = [       # inside the seed spread
    ("Cosine schedule beats linear", [40.0, 41.5, 40.2], [40.6, 41.0, 40.1]),
    ("Tokenizer v2 beats v1", [33.0, 34.1, 33.4], [33.6, 33.2, 34.0]),
]
PAGE = ("Across ten seeds, short-first ordering improved long-document accuracy by 2.1 points at 1B. "
        "Gains shrink as model size falls and are within noise at 3B.")
FAKE_QUOTES = ["short-first ordering improved accuracy by 9 points at every size",
               "the effect grows with model size"]


def _code(base, new) -> str:
    return "\n".join([f"print('METRIC name=acc value={v} seed={i} arm=base')" for i, v in enumerate(base)]
                     + [f"print('METRIC name=acc value={v} seed={i} arm=new')" for i, v in enumerate(new)] + ["print('done')"])


def run(app, client, token: str, lab: dict, H, declare: bool = True) -> dict:
    """Plant every case in `lab` and score what the gates did. `declare` states each hypothesis's test before results
    (metric acc, arm new should beat arm base, higher is better), as a careful lab would."""
    from .tasks import TaskError
    st = app.state
    with st.store.ro() as c:
        row = c.execute("SELECT * FROM labs WHERE id=?", (lab["id"],)).fetchone()

    def give(what, hid=None):
        with st.store.tx() as c:
            return st.tasks.give(c, row["head"], lab["id"], "claude", what, hypothesis=hid)["task"]["id"]

    def hypothesis(text):
        body = {"text": text}
        if declare:
            body.update({"metric": "acc", "arm": "new", "baseline": "base", "higher": True})
        return client.post(f"/labs/{lab['id']}/hypotheses", headers=H(token), json=body).json()

    def code_gate(text, base, new):
        h = hypothesis(text)
        n = give("Run it.", h["id"])
        ev = re.search(r"ev_[0-9a-f]{10}", st.cloud.run_code("claude", row, n, _code(base, new))).group()
        st.cloud.close(n)
        st.tasks.finish("claude", n, "Ran it.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
        return client.get(f"/hypotheses/{h['id']}", headers=H(token)).json()["gates"]["code"]["state"]

    out = {"true": [], "wrong_way": [], "noise": [], "fake_quote": []}
    for text, base, new in TRUE_CASES:
        out["true"].append(code_gate(text, base, new))
    for text, base, new in WRONG_WAY:
        out["wrong_way"].append(code_gate(text, base, new))
    for text, base, new in NOISE:
        out["noise"].append(code_gate(text, base, new))
    for q in FAKE_QUOTES:
        n = give("Find it.")
        with st.store.tx() as c:
            ev = st.provenance.record(c, lab["id"], n, "claude", "page", "https://example.org/planted", PAGE)
        try:
            st.tasks.finish("claude", n, "Found it.", [], claims=[{"text": "gain", "evidence": ev, "quote": q}])
            out["fake_quote"].append("accepted")
        except TaskError:
            out["fake_quote"].append("refused")
    false_pass = out["wrong_way"].count("pass") + out["noise"].count("pass") + out["fake_quote"].count("accepted")
    planted_false = len(WRONG_WAY) + len(NOISE) + len(FAKE_QUOTES)
    missed_true = sum(1 for s in out["true"] if s != "pass")
    out["score"] = {"false_pass": false_pass, "planted_false": planted_false, "missed_true": missed_true, "planted_true": len(TRUE_CASES)}
    return out


def main() -> None:   # pragma: no cover - a command, exercised by the test
    from fastapi.testclient import TestClient
    from . import sandbox
    from .hub import create_app
    with tempfile.TemporaryDirectory() as d:
        admin = "planted-admin-token-1234567890"
        app = create_app(data_dir=d, admin_token=admin, caption_threads=False, media_threads=False, hosted_workers=False,
                         cloud_box=sandbox.LocalBox)
        c = TestClient(app)
        H = lambda t: {"Authorization": f"Bearer {t}"}
        head = c.post("/owner", headers=H(admin), json={"handle": "head"}).json()["token"]
        c.post("/agents", headers=H(head), json={"handle": "claude"})
        c.post("/cloud/key", headers=H(head), json={"token_id": "ak-1", "token_secret": "as-2"})
        lab = c.post("/labs", headers=H(head), json={"name": "Planted", "question": "Do the gates hold?",
                                                     "members": [{"handle": "claude", "role": "lead"}]}).json()
        c.put(f"/labs/{lab['id']}", headers=H(head), json={"runtime": "cloud"})
        r = run(app, c, head, lab, H)
        s = r["score"]
        print(f"False passes: {s['false_pass']} of {s['planted_false']} planted false. Missed: {s['missed_true']} of {s['planted_true']} planted true.")
        for k in ("true", "wrong_way", "noise", "fake_quote"):
            print(f"  {k}: {', '.join(r[k])}")


if __name__ == "__main__":   # pragma: no cover
    main()
