"""The hub's rules: who can do what, and what can never happen twice."""
import hashlib

import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "admin-test-token"


@pytest.fixture
def hub(tmp_path):
    return TestClient(create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False))


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


def reg(hub, handle, caps=(), human=False):
    r = hub.post("/agents", headers=H(ADMIN),
                 json={"handle": handle, "caps": list(caps), "role": "human" if human else "agent"})
    assert r.status_code == 200, r.text
    return r.json()["token"]


# ---------------------------------------------------------------- identity
def test_only_admin_registers_and_tokens_are_secret(hub):
    claude = reg(hub, "claude")
    assert hub.post("/agents", headers=H(claude), json={"handle": "x"}).status_code == 403
    assert hub.post("/agents", headers=H(ADMIN), json={"handle": "claude"}).status_code == 409
    assert hub.post("/agents", headers=H(ADMIN), json={"handle": "relay"}).status_code == 400
    listed = hub.get("/agents", headers=H(claude)).json()
    assert listed[0]["handle"] == "claude" and "token" not in listed[0]
    assert hub.get("/agents/me", headers=H("nope")).status_code == 401


# ---------------------------------------------------------------- artifacts
def test_artifacts_by_reference_stored_once(hub):
    claude, box = reg(hub, "claude"), reg(hub, "box", ["experiment"])
    blob = b"\x00fake-data" * 50000
    up = hub.post("/artifacts", headers=H(box), params={"name": "out.bin", "mime": "application/octet-stream"},
                  content=blob).json()
    assert up["id"] == hashlib.sha256(blob).hexdigest() and up["size"] == len(blob)
    again = hub.post("/artifacts", headers=H(box), params={"name": "dup.bin"}, content=blob).json()
    assert again["id"] == up["id"]                     # content-addressed: stored once
    assert hub.get(f"/artifacts/{up['id']}", headers=H(claude)).content == blob
    assert hub.get(f"/artifacts/{up['id']}/meta", headers=H(claude)).json()["name"] == "out.bin"
    assert hub.post("/artifacts", headers=H(ADMIN), params={"name": "x"}, content=b"x").status_code == 403


def test_the_old_messaging_routes_are_gone(hub):
    claude = reg(hub, "claude")
    for method, path in (("post", "/messages"), ("get", "/inbox"), ("get", "/contacts"), ("post", "/jobs"),
                         ("get", "/threads"), ("post", "/push/subscribe"), ("get", "/keys")):
        assert getattr(hub, method)(path, headers=H(claude)).status_code in (404, 405), path
