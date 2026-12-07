"""What was sent never comes back where it shouldn't: a refused key isn't repeated in the 422, Modal's error words lose
the Modal key before they're kept, ffmpeg reads uploads as files only, and a receipt names the hub's configured
address rather than whatever Host a request says."""
import json
import types

import pytest

from relay import datacheck as DC
from relay import files as F
from relay import sandbox as SB
from relay.tests.test_hosted import H, lab, setup, until  # noqa: F401  (lab is a fixture)
from relay.tests.test_hypotheses import board  # noqa: F401  (board is a fixture)
from relay.tests.test_receipt import _survivor


# ---------------------------------------------------------------- the 422 names the field, never the value
def test_a_refused_key_is_never_repeated_in_the_422(lab):
    c, app, kobby = lab
    secret = "sk-ant-api03-" + "S" * 400                        # one character too long: a paste with trailing junk
    r = c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": secret})
    assert r.status_code == 422 and "SSSSSSSS" not in r.text, r.text
    modal = "as-" + "M" * 400
    r2 = c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-12345", "token_secret": modal})
    assert r2.status_code == 422 and "MMMMMMMM" not in r2.text and "ak-12345" not in r2.text, r2.text
    # still useful: which field, and what's wrong with it
    d = r2.json()["detail"]
    assert d and d[0]["loc"] == ["body", "token_secret"] and "400" in d[0]["msg"] and "input" not in d[0]
    bad_json = c.post("/hosted/keys", headers={**H(kobby), "Content-Type": "application/json"}, content=b'{"key": "sk-ant-half')
    assert bad_json.status_code == 422 and "sk-ant-half" not in bad_json.text


# ---------------------------------------------------------------- Modal's error words lose the Modal key
TID, SECRET = "ak-modal-id-777", "as-modal-secret-999"


class Leaky(SB.LocalBox):
    """A cloud machine that can't be made, and whose error repeats the key (as a client library might)."""
    def __init__(self, token, *a, **kw):
        raise RuntimeError(f"auth failed for {token} (id {token.split(':')[0]}, secret {token.split(':')[1]})")


def test_a_cloud_machine_error_is_kept_without_the_modal_key(lab):
    c, app, kobby = lab
    labx = setup(c, kobby)
    assert c.post("/cloud/key", headers=H(kobby), json={"token_id": TID, "token_secret": SECRET}).status_code == 200
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"})
    app.state.cloud.Box = Leaky
    x = c.post("/experiments", headers=H(kobby), json={"lab": labx["id"], "title": "Means", "code": "print(1)"}).json()
    assert c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={}).status_code == 200
    e = until(lambda: (lambda r: r if r["status"] == "failed" else None)(c.get(f"/experiments/{x['id']}", headers=H(kobby)).json()))
    assert "auth failed" in e["error"] and SECRET not in e["error"] and TID not in e["error"], e["error"]


def test_a_modal_machine_that_ends_mid_run_says_so_without_the_key():
    class Proc:
        @property
        def stdout(self):
            raise RuntimeError(f"connection lost (token {TID}:{SECRET})")
    box = object.__new__(SB.ModalBox)
    box.token, box.env = f"{TID}:{SECRET}", {}
    box.sb = types.SimpleNamespace(filesystem=types.SimpleNamespace(write_text=lambda *a: None),
                                   exec=lambda *a, **kw: Proc(), terminate=lambda: None)
    r = box.run("print(1)", 60)
    assert r["exit_code"] == -1 and "connection lost" in r["stderr"]
    assert SECRET not in r["stderr"] and TID not in r["stderr"], r["stderr"]


# ---------------------------------------------------------------- ffmpeg reads an upload as a file, nothing more
def test_ffmpeg_and_ffprobe_read_untrusted_files_from_disk_only(monkeypatch, tmp_path):
    seen = []

    def fake_run(cmd, *a, **kw):
        seen.append(list(cmd))
        return types.SimpleNamespace(returncode=0, stdout=b"{}" if not kw.get("text") else "{}", stderr=b"" if not kw.get("text") else "")
    monkeypatch.setattr(DC.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(DC.subprocess, "run", fake_run)
    monkeypatch.setattr(F.subprocess, "run", fake_run)
    path = str(tmp_path / "clip.wav")
    DC._probe(path)
    DC._decode(path, 16000, 1)
    F._ff(10, "-i", path, "out.jpg")
    F._run(["ffprobe", "-v", "error", *F.LOCAL_ONLY, path], 10)
    ff = [x for x in seen if x[0] in ("ffmpeg", "ffprobe")]
    assert len(ff) == 5
    for cmd in ff:
        i = cmd.index("-protocol_whitelist")
        assert cmd[i + 1] == "file,pipe" and (path not in cmd[:i])     # set before the input it guards
    import inspect
    assert "*LOCAL_ONLY" in inspect.getsource(F.Files._image).split('"ffprobe"')[1][:40]   # the image's ffprobe too


@pytest.mark.skipif(not DC.shutil.which("ffmpeg"), reason="no ffmpeg here")
def test_a_real_clip_still_decodes_with_the_whitelist(tmp_path):
    import struct
    import wave
    path = str(tmp_path / "tone.wav")
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(b"".join(struct.pack("<h", (i % 50) * 100) for i in range(16000)))
    p = DC._probe(path)
    assert p.get("rate") == 16000 and p.get("channels") == 1, p
    a, m = DC._decode(path, 16000, 1)
    assert len(a) == 16000 and len(m) == 16000


# ---------------------------------------------------------------- the receipt names the configured hub
def test_a_receipt_names_the_configured_hub_never_the_requests_host(board, monkeypatch):
    c, app, kobby, labx = board
    won, _ = _survivor(c, app, kobby, labx)
    monkeypatch.delenv("RELAY_PUBLIC_URL", raising=False)
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "hub.example.org")
    r = c.get(f"/hypotheses/{won['id']}/receipt", headers={**H(kobby), "Host": "evil.example"}).json()
    assert r["hub"] == "https://hub.example.org", r["hub"]
    monkeypatch.delenv("RAILWAY_PUBLIC_DOMAIN")
    r = c.get(f"/hypotheses/{won['id']}/receipt", headers={**H(kobby), "Host": "evil.example"}).json()
    assert r["hub"] == "" and "evil" not in str(r)                               # unknown: no address rather than a made-up one
    from relay import receipt as RC
    assert RC.verify(r, c.get("/v1/receipt-key").json()["key"]) == []            # still checks offline


# ---------------------------------------------------------------- review fixes: what the first pass missed
def _tone(path, n=16000):
    import struct
    import wave
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(b"".join(struct.pack("<h", (i % 50) * 100) for i in range(n)))


def test_ffmpeg_and_ffprobe_open_only_real_audio_containers(monkeypatch, tmp_path):
    seen = []

    def fake_run(cmd, *a, **kw):
        seen.append(list(cmd))
        return types.SimpleNamespace(returncode=0, stdout=b"{}", stderr=b"")
    monkeypatch.setattr(DC.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(DC.subprocess, "run", fake_run)
    path = str(tmp_path / "clip.wav")
    DC._probe(path)
    DC._decode(path, 16000, 1)
    assert len(seen) == 3
    for cmd in seen:
        i = cmd.index("-format_whitelist")
        allowed = cmd[i + 1].split(",")
        assert "wav" in allowed and "concat" not in allowed and "hls" not in allowed and i < cmd.index(path)


@pytest.mark.skipif(not DC.shutil.which("ffmpeg"), reason="no ffmpeg here")
def test_a_concat_playlist_named_wav_never_reads_the_recording_beside_it(tmp_path):
    _tone(str(tmp_path / "private.wav"))                       # another lab's blob, in the same storage folder
    play = tmp_path / "upload.wav"
    play.write_text("ffconcat version 1.0\nfile 'private.wav'\n")
    r = DC.measure(str(play))
    assert r.get("error") and "png" not in r and "rate" not in r, r
    play.write_text("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nprivate.wav\n#EXT-X-ENDLIST\n")
    r = DC.measure(str(play))
    assert r.get("error") and "png" not in r, r
    ok = DC.measure(str(tmp_path / "private.wav"))               # a real clip is still measured
    assert not ok.get("error"), ok


def test_a_modal_error_while_writing_the_cell_loses_the_key():
    def leak(*a):
        raise RuntimeError(f"write failed (token {TID}:{SECRET})")
    box = object.__new__(SB.ModalBox)
    box.token, box.env = f"{TID}:{SECRET}", {}
    box.sb = types.SimpleNamespace(filesystem=types.SimpleNamespace(write_text=leak),
                                   exec=lambda *a, **kw: None, terminate=lambda: None)
    r = box.run("print(1)", 60)
    assert r["exit_code"] == -1 and "write failed" in r["stderr"]
    assert SECRET not in r["stderr"] and TID not in r["stderr"], r["stderr"]


def test_a_422_never_repeats_a_submitted_dict_key(lab):
    c, app, kobby = lab
    key = "sk-ant-api03-pasted-into-the-wrong-box"
    r = c.put("/me/prefs", headers=H(kobby), json={"notify": {"kinds": {key: "maybe"}}})
    assert r.status_code == 422 and key not in r.text, r.text
    d = r.json()["detail"]
    assert d[0]["loc"] == ["body", "notify", "kinds", "(key)"] and d[0]["msg"]
    r = c.put("/me/prefs", headers=H(kobby), json={"tz": "east"})           # declared names still come back
    assert r.status_code == 422 and r.json()["detail"][0]["loc"] == ["body", "tz"]


def test_run_again_is_not_the_same_when_an_earlier_cell_failed_or_changed(lab):
    from relay.tests.test_hosted import setup as _setup
    c, app, kobby = lab
    labx = _setup(c, kobby)
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"})
    c.post("/agents", headers=H(kobby), json={"handle": "cc"})
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "cc", "role": "member"})
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "Count."}).json()["task"]["id"]
    with app.state.store.ro() as cx:
        lab_row = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
    cloud = app.state.cloud
    cloud.run_code("cc", lab_row, n, "open('step.txt','w').write('1')")
    cloud.run_code("cc", lab_row, n, "print('total', 3)")
    cloud.close(n)
    last = c.get(f"/tasks/{n}/code", headers=H(kobby)).json()[1]
    assert last["stdout"].strip() == "total 3"
    plain = cloud.Box

    def again():
        assert c.post(f"/code-runs/{last['id']}/rerun", headers=H(kobby)).json()["status"] == "running"
        return until(lambda: (lambda x: x if x and x["status"] != "running" else None)(
            c.get(f"/tasks/{n}/code", headers=H(kobby)).json()[1]["rerun"]), 30)

    class Flaky(plain):                        # the machine drops under the first cell; the last still prints the same
        def run(self, code, *a, **kw):
            if "step.txt" in code:
                return {"stdout": "", "stderr": "The cloud machine stopped: rpc reset", "exit_code": -1}
            return super().run(code, *a, **kw)
    cloud.Box = Flaky
    x = again()
    assert x["same"] != 1 and x["status"] == "failed" and "rpc reset" in x["stderr"], x

    class Raises(plain):                       # the first cell errors this time (exit 1), the last still prints the same
        def run(self, code, *a, **kw):
            if "step.txt" in code:
                code = "raise SystemExit(1)"
            return super().run(code, *a, **kw)
    cloud.Box = Raises
    x = again()
    assert x["status"] == "done" and x["same"] == 0 and x["stdout"].strip() == "total 3", x
    cloud.Box = plain
    x = again()
    assert x["status"] == "done" and x["same"] == 1, x                      # a faithful replay still counts
    from relay import record as RD
    with app.state.store.ro() as cx:
        assert RD._reproduced(cx, f"code_run:{last['id']}")
    first = c.get(f"/tasks/{n}/code", headers=H(kobby)).json()[0]["id"]
    with app.state.store.tx() as cx:                                          # its first run's machine failed under cell 1 too
        cx.execute("UPDATE code_runs SET exit_code=-1 WHERE id=?", (first,))
    cloud.Box = Flaky
    x = again()
    assert x["status"] == "failed" and x["same"] != 1, x                    # two failures are not a reproduction
    with app.state.store.ro() as cx:                                          # the latest replay decides the record
        assert not RD._reproduced(cx, f"code_run:{last['id']}")


def test_the_mcp_receipt_names_the_configured_hub(board, monkeypatch):
    c, app, kobby, labx = board
    won, _ = _survivor(c, app, kobby, labx)
    monkeypatch.delenv("RELAY_PUBLIC_URL", raising=False)
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "hub.example.org")
    res = c.post("/mcp", headers={**H(kobby), "Host": "evil.example"}, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "receipt", "arguments": {"id": won["id"]}}}).json()["result"]
    assert not res.get("isError"), res
    r = res.get("structuredContent") or json.loads(res["content"][-1]["text"])
    assert r["hub"] == "https://hub.example.org" and "evil" not in str(r), r["hub"]
    assert r["hub"] == c.get(f"/hypotheses/{won['id']}/receipt", headers=H(kobby)).json()["hub"]


def test_any_modal_error_in_a_cell_loses_the_key(lab, monkeypatch):
    c, app, kobby = lab
    labx = setup(c, kobby)
    assert c.post("/cloud/key", headers=H(kobby), json={"token_id": TID, "token_secret": SECRET}).status_code == 200
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"})
    with app.state.store.ro() as cx:
        lab_row = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
    cloud = app.state.cloud

    def clearing_a_model_fails(*a, **kw):                                     # remove_path under stage_models, say
        raise RuntimeError(f"remove failed for {TID}:{SECRET}")
    monkeypatch.setattr(cloud, "_run_code", clearing_a_model_fails)
    with pytest.raises(RuntimeError) as e:
        cloud.run_code("kobby", lab_row, 1, "print(1)")
    assert "remove failed" in str(e.value) and SECRET not in str(e.value) and TID not in str(e.value), str(e.value)
