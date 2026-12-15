"""Run again installs the versions a cloud run had; these tests are about whether it also got the same files.

Every new cloud machine records, per package, a hash of the files pip installed (its RECORD). Run again checks that
before any cell runs, and a receipt pins it, so "the same output" means the same code on the same installed files."""
import json
import os
import subprocess
import sys

from relay import receipt as R
from relay import sandbox as SB
from relay.tests.test_hosted import H, lab, setup, until  # noqa: F401  (lab is a fixture)


def fake_site(tmp, record_hash: str, requested: bool) -> str:
    """A site directory with one installed package, demo-pkg 1.0, whose demo.py has the given hash in RECORD."""
    site = os.path.join(tmp, "site")
    info = os.path.join(site, "demo_pkg-1.0.dist-info")
    os.makedirs(info)
    with open(os.path.join(info, "METADATA"), "w") as f:
        f.write("Metadata-Version: 2.1\nName: demo-pkg\nVersion: 1.0\n")
    rows = [f"demo.py,sha256={record_hash},10", "demo_pkg-1.0.dist-info/METADATA,sha256=m,40",
            "demo_pkg-1.0.dist-info/INSTALLER,sha256=pip,4", "demo_pkg-1.0.dist-info/RECORD,,",
            "__pycache__/demo.cpython-312.pyc,,"]
    if requested:
        rows.append("demo_pkg-1.0.dist-info/REQUESTED,sha256=e,0")
    with open(os.path.join(info, "RECORD"), "w") as f:
        f.write("\n".join(rows) + "\n")
    return site


def freeze_in(site: str) -> tuple:
    p = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {site!r})\n" + SB.FREEZE],
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    return SB.read_frozen(p.stdout)


def test_the_same_version_with_other_files_is_told_apart_and_the_installers_own_files_are_not(tmp_path):
    a = freeze_in(fake_site(str(tmp_path / "a"), "aaa", requested=True))
    b = freeze_in(fake_site(str(tmp_path / "b"), "aaa", requested=False))   # pinned as a dependency the second time
    c = freeze_in(fake_site(str(tmp_path / "c"), "bbb", requested=True))    # same version, another build of demo.py
    assert "demo-pkg==1.0" in a[0] and "demo-pkg==1.0" in a[1]
    assert a[1]["demo-pkg==1.0"] == b[1]["demo-pkg==1.0"]                   # REQUESTED, INSTALLER, RECORD don't count
    assert a[1]["demo-pkg==1.0"] != c[1]["demo-pkg==1.0"]
    assert SB.env_differs(a[1], c[1]) == ["demo-pkg==1.0"] and SB.env_differs(a[1], b[1]) == []
    assert SB.env_differs(a[1], {**a[1], "extra==2.0": "x"}) == ["extra==2.0"]       # a package there only now counts too


def test_a_second_copy_further_down_the_path_is_hashed_but_not_pinned(tmp_path):
    first, second = fake_site(str(tmp_path / "a"), "aaa", True), fake_site(str(tmp_path / "b"), "bbb", True)
    p = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path[:0] = [{first!r}, {second!r}]\n" + SB.FREEZE],
                       capture_output=True, text=True, timeout=60)
    packages, hashes = SB.read_frozen(p.stdout)
    assert packages.count("demo-pkg==1.0") == 1 and {"demo-pkg==1.0", "demo-pkg==1.0 (shadowed)"} <= set(hashes)
    assert hashes["demo-pkg==1.0"] != hashes["demo-pkg==1.0 (shadowed)"]


def test_a_machine_with_many_packages_keeps_every_pin_and_hash():
    many = {"packages": [f"p{i}==1" for i in range(900)], "hashes": {f"p{i}==1": "h" for i in range(900)}}
    packages, hashes = SB.read_frozen(json.dumps(many))
    assert len(packages) == 900 and len(hashes) == 900


def test_a_machine_recorded_before_hashes_reads_as_versions_only():
    assert SB.read_frozen("numpy==2.1.0\nfoo @ git+https://x\n") == (["numpy==2.1.0"], {})


def test_run_again_refuses_other_package_files_before_any_cell_runs_and_the_receipt_pins_them(lab):
    c, app, kobby = lab
    labx = setup(c, kobby)
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"})
    c.post("/agents", headers=H(kobby), json={"handle": "cc"})                       # a connected agent: nothing runs it but this test
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "cc", "role": "member"})
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "Count."}).json()["task"]["id"]
    with app.state.store.ro() as cx:
        lab_row = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
    app.state.cloud.run_code("cc", lab_row, n, "open('ran.txt', 'a').write('x')\nprint('METRIC n=1')")
    app.state.cloud.close(n)
    run = c.get(f"/tasks/{n}/code", headers=H(kobby)).json()[0]
    with app.state.store.ro() as cx:
        m = json.loads(cx.execute("SELECT manifest FROM code_runs WHERE id=?", (run["id"],)).fetchone()["manifest"])
        rec = R._run(cx, f"code_run:{run['id']}")
    assert m["hashes"] and m["packages"]
    key = next(k for k in m["hashes"] if k.lower().startswith("fastapi=="))
    assert rec["packages_sha256"] == R.sha(json.dumps(m["hashes"], sort_keys=True))

    assert c.post(f"/code-runs/{run['id']}/rerun", headers=H(kobby)).json()["status"] == "running"   # same files: the same run
    same = until(lambda: (lambda x: x if x and x["status"] != "running" else None)(c.get(f"/tasks/{n}/code", headers=H(kobby)).json()[0]["rerun"]), 30)
    assert same["status"] == "done" and same["same"] == 1

    m["hashes"][key] = "0" * 64                                                        # as if fastapi came as another build
    with app.state.store.tx() as cx:
        cx.execute("UPDATE code_runs SET manifest=? WHERE id=?", (json.dumps(m), run["id"]))
    assert c.post(f"/code-runs/{run['id']}/rerun", headers=H(kobby)).json()["status"] == "running"
    again = until(lambda: (lambda x: x if x and x["status"] != "running" and x["id"] != same["id"] else None)(
        c.get(f"/tasks/{n}/code", headers=H(kobby)).json()[0]["rerun"]), 30)
    assert again["status"] == "failed" and again["same"] is None and again["stdout"] == ""
    assert "didn't install the same files" in again["stderr"] and key in again["stderr"]
