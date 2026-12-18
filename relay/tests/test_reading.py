"""What the notebook read carries so the app can show a result, not an output: a long printout keeps its own METRIC and
SUMMARY lines (the tail the cell carries would lose them), and a data check says what its file is (a model's file, its
version and size). The browser half is test_reading_browser.py, on the same notebook."""
import json
import tempfile
import time

from fastapi.testclient import TestClient

from relay.hub import create_app
from relay.notebook import TEXT_MAX, _kept

ADMIN = "r-admin"
H = lambda t: {"Authorization": f"Bearer {t}"}
RULES = "\n".join(["- Cite every claim with a source you opened.", "- Use Pythia-70m, seeds 1 to 5.", "- Wikipedia text for the test.",
                   "- No model calls in runs.", "- Keep runs under 10 minutes.", "- Say what you changed.", "Would change my mind: a rotation that closes the gap."])
RUN_CODE = """# Run 17 · rotation vs reordering
import torch
import numpy as np
from transformers import AutoModelForCausalLM
print("SUMMARY: Rotation lines the copies up far better.")
"""
ARMS = {"early": (7.50, 5.21, 5.70), "middle": (11.54, 7.02, 6.43), "late": (21.65, 14.10, 7.90)}
RUN_OUT = ("SUMMARY: Rotation lines the copies up far better.\n"
           + "".join(f"METRIC name=pred_error value={v} seed=1 arm={arm} layer={layer}\n"
                     for layer, vals in ARMS.items() for arm, v in zip(("reordering", "rotation", "deleted"), vals))
           + "SUMMARY: Prediction error on Wikipedia text, lower is better. The model's own layer scores 4.1.\n"
           + "".join(f"row {i}: The Battle of Hastings was fought on 14 October 1066 between the Norman-French army...\n" for i in range(200)))
FILES = ([("wiki_test.jsonl", "table", None, None, 4_200_000, {"rows": 2000, "columns": 3, "duplicates": 0})]
         + [(f"seed{s}/{n}", "table", "EleutherAI/pythia-70m", "a1b2c3d4e5f6a7b8", 2_100_000 if n == "tokenizer.json" else 600, {"rows": 1, "columns": 40})
            for s in range(1, 6) for n in ("config.json", "tokenizer.json")]
         + [(f"scores_{k}.csv", "table", None, None, 3_000, {"rows": 45, "columns": 4, "duplicates": 0}) for k in ("a", "b")])


def make_hub(data_dir=None):
    """A notebook long enough to scroll, with a run, a batch of data checks, rules and a stuck task: (app, client, kobby,
    tokens, lab)."""
    app = create_app(data_dir=data_dir or tempfile.mkdtemp(), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    tok = {"claudebob": c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"],
           "my-codex": c.post("/agents", headers=H(kob), json={"handle": "my-codex"}).json()["token"]}
    lab = c.post("/labs", headers=H(kob), json={"name": "Shared inner structure", "question": "Do two separately trained copies of a model share one inner structure?",
                                                "members": [{"handle": "claudebob", "role": "lead"}, {"handle": "my-codex", "role": "skeptic"}]}).json()["id"]
    assert c.put(f"/labs/{lab}", headers=H(kob), json={"brief": RULES}).status_code == 200
    give = lambda to, what: c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": to, "what": what}).json()["task"]["id"]
    work = lambda who, n, result, **kw: (c.post(f"/tasks/{n}/start", headers=H(tok[who])), c.post(f"/tasks/{n}/finish", headers=H(tok[who]), json={"result": result, **kw}))
    going = []                                    # two tasks still working: what a live update finishes, above and at what you read
    for i in range(10):
        n = give("claudebob", f"Look at layer {i}: how close are the two copies there?")
        if i in (2, 6):
            c.post(f"/tasks/{n}/start", headers=H(tok["claudebob"]))
            going.append(n)
        else:
            work("claudebob", n, f"Layer {i}: the copies agree on about {20 + i}% of channels.\n\n" + "More detail. " * 25)
    app.state.reading_going = going
    # a batch of data checks, as inspect_data records them, and where each file came from
    d = give("my-codex", "Check the data")
    c.post(f"/tasks/{d}/start", headers=H(tok["my-codex"]))
    now = time.time()
    with app.state.store.tx() as db:
        for i, (name, kind, ds, rec, size, rep) in enumerate(FILES):
            mid = f"m_{i:08x}feed"
            db.execute("INSERT INTO media(id, kind, name, size, created_by, created, updated, status) VALUES (?, 'file', ?, ?, 'my-codex', ?, ?, 'ready')", (mid, name, size, now, now))
            db.execute("INSERT INTO lab_files(lab, file, by, at) VALUES (?, ?, 'my-codex', ?)", (lab, mid, now))
            if ds:
                db.execute("INSERT INTO file_sources(file, lab, source, dataset, record, url, license, original, by, at) VALUES (?, ?, 'huggingface-model', ?, ?, ?, 'apache-2.0', ?, 'my-codex', ?)",
                           (mid, lab, ds, rec, f"https://huggingface.co/{ds}", name.split("/")[-1], now))
            db.execute("INSERT INTO data_checks(lab, file, by, task, kind, report, words, at) VALUES (?, ?, 'my-codex', ?, ?, ?, ?, ?)",
                       (lab, mid, d, kind, json.dumps(rep), f"{name}: {rep.get('rows')} rows, {rep.get('columns')} columns.\ncolumn stats for every column " * 3, now + i * 1e-6))
    c.post(f"/tasks/{d}/finish", headers=H(tok["my-codex"]), json={"result": "All 13 files read cleanly."})
    # a run that reported its numbers as METRIC lines, and printed a lot besides
    r = give("claudebob", "Rotation against reordering, on three layers")
    c.post(f"/tasks/{r}/start", headers=H(tok["claudebob"]))
    with app.state.store.tx() as db:
        db.execute("INSERT INTO code_runs(task, lab, by, code, stdout, stderr, exit_code, seconds, created) VALUES (?, ?, 'claudebob', ?, ?, '', 0, 166, ?)",
                   (r, lab, RUN_CODE, RUN_OUT, time.time()))
    c.post(f"/tasks/{r}/finish", headers=H(tok["claudebob"]), json={"result": "Rotation closes most of the gap."})
    for i in range(4):
        work("claudebob", give("claudebob", f"Why only a little, part {i}?"), "Lining up helps only a little because we only reordered the parts. " * 4)
    s = give("my-codex", "Coordinate step 4, Check the data")           # a stuck task, recent and on screen: the box never takes it by itself
    work("my-codex", s, "It ran out of memory on the small machine.", stuck=True)
    return app, c, kob, tok, lab


def test_a_long_printout_keeps_its_result_lines():
    assert _kept("METRIC name=a value=1\nhello\n") is None                          # short: the cell carries it whole
    long = "SUMMARY: it worked\nMETRIC name=a value=1 arm=x\nnoise line\n" + "row of text\n" * (TEXT_MAX // 10)
    assert _kept(long) == "SUMMARY: it worked\nMETRIC name=a value=1 arm=x"
    assert _kept("noise\n" * TEXT_MAX) is None


def test_the_notebook_read_carries_what_the_app_shows():
    app, c, kob, tok, lab = make_hub()
    cells = c.get(f"/labs/{lab}/notebook", headers=H(kob)).json()["cells"]
    run = next(x for x in cells if x["kind"] == "run")
    assert "Battle of Hastings" in run["stdout"] and "METRIC" not in run["stdout"]       # the tail lost them
    assert run["kept"].count("METRIC name=pred_error") == 9 and run["kept"].startswith("SUMMARY: Rotation lines the copies up far better.")
    checks = [x for x in cells if x["kind"] == "datacheck"]
    assert len(checks) == 13
    model = next(x for x in checks if x["name"] == "seed1/tokenizer.json")
    assert model["model"] and model["dataset"] == "EleutherAI/pythia-70m" and model["record"] == "a1b2c3d4e5f6a7b8" and model["size"] == 2_100_000
    plain = next(x for x in checks if x["name"] == "wiki_test.jsonl")
    assert not plain["model"] and plain["dataset"] is None and plain["size"] == 4_200_000
