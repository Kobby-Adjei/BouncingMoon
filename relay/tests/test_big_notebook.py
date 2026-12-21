"""A big notebook opens fast, whatever lab it is: a 3,000-cell lab (the shape of the biggest real one, Dec 14, beside other
labs' runs) builds in well under the limit, its list read stays small, no query of the build reads a whole big table,
and the lean cells of the list read fill back to exactly the cells a whole read has.

The hub and its lab are seeded once for the module by the bench itself (relay/tools/notebook_load.py)."""
import gzip
import importlib.util
import json
import os
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from relay import notebook as NB
from relay.hub import Store, create_app

BENCH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "notebook_load.py")
BUILD_MAX_MS = 3000          # generous: about 300 ms on a laptop, 10 s on the hub before (Dec 14)
BODY_MAX = 4_000_000         # bytes of the list read, as JSON (18 MB before)
BIG = ("code_runs", "lab_tasks", "experiments", "claims", "metrics")


def bench():
    spec = importlib.util.spec_from_file_location("notebook_load", BENCH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def big(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    for k in ("RELAY_BACKUPS", "RELAY_DIGEST", "RELAY_WATCH", "RELAY_NEEDS", "RELAY_SHARE_CACHE"):
        mp.setenv(k, "0")
    d = str(tmp_path_factory.mktemp("big"))
    b = bench()
    key, lab = b.seed(d, runs=1817, other_runs=600, tasks_n=475, checks_n=37, experiments_n=242, datachecks_n=569, ideas_n=48)
    app = create_app(data_dir=d, admin_token=b.ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    with app.state.store.ro() as cx:
        me = dict(cx.execute("SELECT * FROM agents WHERE handle='kobby'").fetchone())
    yield c, app, key, lab, me
    c.close()
    mp.undo()


def H(key):
    return {"Authorization": f"Bearer {key}"}


def timing(r) -> dict:
    out = {}
    for part in r.headers["server-timing"].split(","):
        name, _, dur = part.strip().partition(";dur=")
        out[name] = float(dur)
    return out


def bust(app, lab):
    with app.state.store.tx() as db:                     # any write: the kept read is stale, so the next read builds
        db.execute("UPDATE labs SET updated=updated+1 WHERE id=?", (lab,))


def test_a_3000_cell_notebook_builds_in_time_and_its_list_read_stays_small(big):
    c, app, key, lab, me = big
    took, body = [], None
    for _ in range(2):
        bust(app, lab)
        r = c.get(f"/labs/{lab}/notebook", headers={**H(key), "Accept-Encoding": "gzip"})
        assert r.status_code == 200 and r.headers["content-encoding"] == "gzip"
        took.append(sum(v for k, v in timing(r).items() if k != "gzip"))
        body = r.content                                 # unpacked by the client
    nb = json.loads(body)
    assert len(nb["cells"]) >= 3000
    assert min(took) < BUILD_MAX_MS, f"the build took {min(took):.0f} ms"
    assert len(body) < BODY_MAX, f"the list read is {len(body) / 1e6:.1f} MB"
    assert nb["lean"] > 2500 and len(gzip.compress(body)) < len(body) / 4


def test_lean_cells_fill_back_to_exactly_the_whole_cells(big):
    c, app, key, lab, me = big
    bust(app, lab)
    listed = c.get(f"/labs/{lab}/notebook", headers=H(key)).json()["cells"]
    whole = NB.build(NB.parts(app), me, lab)["cells"]
    assert [x["id"] for x in listed] == [x["id"] for x in whole]
    newest = {x["id"] for x in listed[-NB.LEAN_KEEP:]}
    for x, w in zip(listed, whole):
        if not NB.settled(w):
            assert "lean" not in x and "fp" not in x and x == w       # open work always comes whole, as it is
        elif x["id"] in newest:
            assert "lean" not in x and x["fp"] == NB.fingerprint(w)
        else:
            assert x["lean"] == NB.fingerprint(w) and all(x[k] != w[k] for k in ("stdout",) if w.get(k))
    lean = [x for x in listed if x.get("lean")]
    kinds = {x["kind"] for x in lean}
    assert {"run", "experiment", "task", "datacheck"} <= kinds
    sample = lean[:40] + [x for x in lean if x["kind"] != "run"][:40]
    got = c.get(f"/labs/{lab}/notebook/cells", params={"ids": ",".join(x["id"] for x in sample)}, headers=H(key)).json()["cells"]
    by_id = {w["id"]: w for w in whole}
    assert {g["id"] for g in got} == {x["id"] for x in sample}
    for g in got:
        stub = next(x for x in sample if x["id"] == g["id"])
        assert g["fp"] == stub["lean"]                   # the same text the stub stands for
        assert {k: v for k, v in g.items() if k != "fp"} == by_id[g["id"]]
        # the app's fill: the stub, with what it left out put back from the whole cell (app.js fillLean)
        filled = {**stub, **{k: g[k] for k in NB.LEAN if k in g}}
        filled.pop("lean")
        if stub.get("versions"):
            filled["versions"] = [{**v, **{k: w[k] for k in NB.LEAN if k in w}} for v, w in zip(stub["versions"], g["versions"])]
        assert filled == by_id[g["id"]]


def test_a_changed_cell_gets_a_new_fingerprint_so_kept_text_is_never_used(big):
    c, app, key, lab, me = big
    bust(app, lab)
    first = next(x for x in c.get(f"/labs/{lab}/notebook", headers=H(key)).json()["cells"] if x.get("lean") and x["kind"] == "run")
    with app.state.store.tx() as db:
        db.execute("UPDATE code_runs SET stdout=stdout || 'one more line' WHERE id=?", (first["run"],))
    again = next(x for x in c.get(f"/labs/{lab}/notebook", headers=H(key)).json()["cells"] if x["id"] == first["id"])
    assert again["lean"] != first["lean"]
    got = c.get(f"/labs/{lab}/notebook/cells", params={"ids": first["id"]}, headers=H(key)).json()["cells"]
    assert got[0]["fp"] == again["lean"] and got[0]["stdout"].endswith("one more line")


def test_the_full_read_is_whole(big):
    c, app, key, lab, me = big
    nb = c.get(f"/labs/{lab}/notebook?full=1", headers=H(key)).json()
    assert not any(x.get("lean") for x in nb["cells"]) and not nb.get("lean")
    with app.state.store.ro() as db:
        code = {f"r{r['id']}": r["code"] for r in db.execute("SELECT id, code FROM code_runs WHERE lab=?", (lab,))}
    runs = [x for x in nb["cells"] if x["kind"] == "run"]
    assert runs and all(x["code"] == code[x["id"]] and x["stdout"] for x in runs)


def test_someone_outside_the_lab_gets_no_cells(big):
    c, app, key, lab, me = big
    inv = c.post("/invites", headers=H(key), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    for path in ("/notebook", "/notebook/cells?ids=r1"):
        r = c.get(f"/labs/{lab}{path}", headers=H(ama))
        assert r.status_code == 400 and '"cells"' not in r.text


def test_the_indexes_a_notebook_read_needs_are_there(big):
    c, app, key, lab, me = big
    with app.state.store.ro() as db:
        names = {r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"code_runs_by_lab", "code_reruns_by_run", "lab_tasks_by_hypothesis", "metrics_by_lab", "claims_by_task",
            "experiments_by_task", "lab_tasks_by_checks", "lab_tasks_by_moved_to", "lab_tasks_by_from_task", "metrics_by_run"} <= names


def test_no_query_in_the_build_reads_a_whole_big_table(big, monkeypatch):
    """A missing index can't come back unseen: every statement the build runs is planned again here, and none may scan
    code_runs, lab_tasks, experiments, claims or metrics (it must SEARCH them by an index). The head's read asks of each
    run that may count toward a locked test where its task came from and what it recorded: on the hub those two asks read
    every lab's tasks and numbers, hundreds of times a read (Dec 21, lab_beddd498f4: 0.7 s of a 1 s build here, 5 to 7 s
    there)."""
    c, app, key, lab, me = big
    seen, real = [], Store._connect

    def connect(self):
        cx = real(self)
        cx.set_trace_callback(seen.append)
        return cx
    monkeypatch.setattr(Store, "_connect", connect)
    nb = NB.build(NB.parts(app), me, lab)
    monkeypatch.setattr(Store, "_connect", real)
    assert len(nb["cells"]) > 3000
    selects = sorted({q for q in seen if re.match(r"\s*(SELECT|WITH)\b", q, re.I)})
    assert selects
    db = sqlite3.connect(app.state.store.db_path)
    bad = []
    for q in selects:
        plan = " | ".join(r[3] for r in db.execute("EXPLAIN QUERY PLAN " + q))
        if re.search(r"\bSCAN (%s)\b" % "|".join(BIG), plan):
            bad.append(f"{q[:160]}  ->  {plan}")
    db.close()
    assert not bad, "\n".join(bad)
    # and the build asks a bounded number of questions, not a few per cell
    assert len(seen) < len(nb["cells"]), len(seen)


def test_the_app_fills_lean_cells_only_by_fingerprint_and_widens_its_window_to_reach_a_cell():
    """The app's side (web/app.js; there is no browser in the suite: relay/tools/notebook_load.py --browser opens it in
    Chrome). It leaves out exactly what the hub leaves out, fills a lean cell only from text kept under the same
    fingerprint, asks for anything else whole before drawing it, and every way to a cell widens the window first."""
    js = open(os.path.join(os.path.dirname(BENCH), "..", "web", "app.js"), encoding="utf-8").read()
    fields = re.search(r"const LEAN_F = \[([^\]]*)\]", js).group(1)
    assert [f.strip().strip('"') for f in fields.split(",")] == list(NB.LEAN)
    fill = js[js.index("function fillLean("):js.index("let wholeAsk")]
    assert "k.fp !== c.lean" in fill and "return;" in fill
    draw = js[js.index("function draw(opts)"):js.index("// the lead's own housekeeping, by step")]
    assert "if (c.lean)" in draw and "leanCell(" in draw and "fetchWhole(" in draw and "earlierLine(from)" in draw
    jump = js[js.index("const jump = (id) =>"):js.index("// Where a link lands")]
    assert "reveal(id)" in jump
    target = js[js.index("function goTarget()"):js.index("// ------------------------------------------------------------------ a new notebook's team")]
    assert "reveal(t.cell)" in target
    find = js[js.index("function findPanel()"):js.index("// the matching words inside a cell")]
    assert "fetchWhole(lean)" in find and "Promise.resolve(jump(" in find
    assert "k.lean ||" in js[js.index("async function exported()"):js.index("async function downloadIpynb()")]


def test_a_normal_read_never_reads_the_runs_manifests(big, monkeypatch):
    """A run's manifest lists every file and package its sandbox held (tens of KB each): reading 1,817 of them was most
    of a 3.5 s build on the hub (Dec 14). A list read takes can_rerun from its own column; only the export reads them."""
    c, app, key, lab, me = big
    seen, real = [], Store._connect

    def connect(self):
        cx = real(self)
        cx.set_trace_callback(seen.append)
        return cx
    monkeypatch.setattr(Store, "_connect", connect)
    nb = NB.build(NB.parts(app), me, lab)
    runs_read = [q for q in seen if re.search(r"\bFROM code_runs\b", q) and re.match(r"\s*SELECT\b", q, re.I)]
    assert runs_read and not any(re.search(r"\bmanifest\b|SELECT \*", q) for q in runs_read), runs_read
    assert any(x["kind"] == "run" and x["can_rerun"] for x in nb["cells"])
    seen.clear()
    whole = NB.build(NB.parts(app), me, lab, full=True, whole_output=True)
    monkeypatch.setattr(Store, "_connect", real)
    assert any(re.search(r"\bmanifest\b", q) for q in seen if re.search(r"\bFROM code_runs\b", q))
    assert any(x["kind"] == "run" and "packages" in x for x in whole["cells"])


def test_can_rerun_follows_the_manifest_whoever_writes_the_run(big):
    c, app, key, lab, me = big
    boxed = lambda db, i: bool(db.execute("SELECT 1 FROM code_run_boxes WHERE run=?", (i,)).fetchone())
    with app.state.store.tx() as db:
        add = lambda m: db.execute("INSERT INTO code_runs(task, lab, by, code, seconds, created, manifest) VALUES (1, ?, 'kobby', "
                                   "'print(1)', 1, 1, ?)", (lab, m)).lastrowid
        ids = {m: add(m) for m in ('{"box": "b1", "files": []}', '{"box": ""}', '{}', "not json", None)}
        assert {m: boxed(db, i) for m, i in ids.items()} == {'{"box": "b1", "files": []}': True, '{"box": ""}': False, '{}': False,
                                                              "not json": False, None: False}
        db.execute("UPDATE code_runs SET manifest='{\"box\": \"b2\"}' WHERE id=?", (ids["{}"],))
        db.execute("UPDATE code_runs SET manifest='{}' WHERE id=?", (ids['{"box": "b1", "files": []}'],))
        assert boxed(db, ids["{}"]) and not boxed(db, ids['{"box": "b1", "files": []}'])
        db.execute("DELETE FROM code_runs WHERE id IN (%s)" % ",".join(str(i) for i in ids.values()))
        assert not boxed(db, ids["{}"])


def test_a_hub_from_before_fills_the_rerunnable_runs_once_from_their_manifests(tmp_path):
    d = str(tmp_path)
    app = create_app(data_dir=d, admin_token="x" * 40, file_threads=False, hosted_workers=False)
    with app.state.store.tx() as db:
        for m in ({"box": "b1"}, {}, {"box": "b2", "packages": ["numpy==2.1"]}):
            db.execute("INSERT INTO code_runs(task, lab, by, code, seconds, created, manifest) VALUES (1, 'lab_x', 'kobby', 'print(1)', 1, 1, ?)",
                       (json.dumps(m),))
        for t in ("insert", "update", "delete"):
            db.execute(f"DROP TRIGGER code_run_boxes_{t}")
        db.execute("DROP TABLE code_run_boxes")                    # as a hub from before this change has it
    app2 = create_app(data_dir=d, admin_token="x" * 40, file_threads=False, hosted_workers=False)
    with app2.state.store.ro() as db:
        assert [r[0] for r in db.execute("SELECT run FROM code_run_boxes ORDER BY run")] == [1, 3]
