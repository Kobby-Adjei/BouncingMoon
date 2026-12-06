"""What was sent never comes back where it shouldn't: a refused key isn't repeated in the 422, Modal's error words lose
the Modal key before they're kept, ffmpeg reads uploads as files only, and a receipt names the hub's configured
address rather than whatever Host a request says."""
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
