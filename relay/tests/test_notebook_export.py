import io
import json
from pathlib import Path
from zipfile import ZipFile

from relay import receipt
from relay.tests.test_hosted import H
from relay.tests.test_hypotheses import board, give  # noqa: F401 (board is a fixture)


def invite(client, owner, handle):
    result = client.post("/invites", headers=H(owner), json={"handle": handle, "role": "human"}).json()
    return client.post("/invites/claim", json={"code": result["code"]}).json()["token"]


def attach(client, owner, lab, name, content):
    artifact = client.post("/artifacts", params={"name": name, "mime": "text/csv"},
                           headers=H(owner), content=content).json()["id"]
    response = client.post(f"/labs/{lab}/files", headers=H(owner), json={"artifact": artifact, "name": name})
    assert response.is_success, response.text
    return response.json()["id"]


def test_zip_contains_method_code_proofs_and_each_attachment_version(board):
    client, app, owner, lab = board
    lab_id = lab["id"]
    first = attach(client, owner, lab_id, "scores.csv", b"score\n1\n")
    second = attach(client, owner, lab_id, "scores.csv", b"score\n2\n")
    missing = attach(client, owner, lab_id, "missing.csv", b"not collected\n")
    while app.state.files.run_once():
        pass
    Path(app.state.files.blob(app.state.files.row(missing)["artifact"])).unlink()

    idea = client.post(f"/labs/{lab_id}/hypotheses", headers=H(owner), json={
        "text": "The new test improves accuracy", "metric": "accuracy", "arm": "new",
        "baseline": "old", "higher": True, "seeds": 3,
    }).json()
    code = "# " + "x" * 13_000 + "\nprint('result')"
    run = client.post("/experiments", headers=H(owner), json={
        "lab": lab_id, "title": "Compare both groups", "code": code,
    })
    assert run.is_success, run.text
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET log=? WHERE id=?", ("first line\n" + "x" * 13_000, run.json()["id"]))

    url = f"/labs/{lab_id}/notebook.zip"
    assert client.get(url).status_code == 401
    outsider = invite(client, owner, "outsider")
    assert client.get(url, headers=H(outsider)).status_code == 404
    response = client.get(url, headers=H(owner))
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["x-relay-missing-files"] == "1"
    assert int(response.headers["content-length"]) == len(response.content)
    with ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.testzip() is None
        record = json.loads(archive.read("research-record.json"))
        assert record["lab"]["method"] and record["lab"]["steps"]
        ipynb = json.loads(archive.read("notebook.ipynb"))
        cell = next(c for c in ipynb["cells"] if c["cell_type"] == "code")
        assert cell["source"] == code
        assert cell["outputs"][0]["text"].startswith("first line")
        key = json.loads(archive.read("proof/public-key.json"))["key"]
        assert not receipt.verify(json.loads(archive.read(f"proof/{idea['id']}.json")), key_hex=key)
        files = {f["id"]: f for f in json.loads(archive.read("files.json"))}
        assert archive.read(files[first]["path"]) == b"score\n1\n"
        assert archive.read(files[second]["path"]) == b"score\n2\n"
        assert files[missing]["path"] is None and files[missing]["export_error"]


def test_zip_respects_blind_research(board):
    client, app, owner, _ = board
    member = invite(client, owner, "ama")
    notebook = client.post("/labs", headers=H(owner), json={
        "name": "Blind notebook", "method": "ready_standard", "question": "Does it work?",
        "members": [{"handle": "claude", "role": "lead"}, {"handle": "ama", "role": "member"}],
    }).json()
    lab = notebook["id"]
    assert client.post(f"/labs/{lab}/step", headers=H(owner), json={"to": 1}).is_success
    task = give(app, lab, "claude", "Private blind work")
    secret = attach(client, owner, lab, "blind.csv", b"secret blind finding")
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_files SET task=? WHERE lab=? AND file=?", (task, lab, secret))
    result = client.get(f"/labs/{lab}/notebook.zip", headers=H(member))
    assert result.status_code == 200, result.text
    with ZipFile(io.BytesIO(result.content)) as archive:
        assert b"Private blind work" not in archive.read("research-record.json")
        assert not any(name.startswith(f"files/{secret}/") for name in archive.namelist())
        assert "proof/README.txt" in archive.namelist()
