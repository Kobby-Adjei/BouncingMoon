"""Told when something breaks: a backup that didn't happen, the disk filling up. The owner sees the hub's health in
the app, and a problem is in their daily email."""
import json

import pytest
from fastapi.testclient import TestClient

from relay import media as M
from relay.hub import create_app

ADMIN = "admin-test-token"


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_BACKUPS", "1")                      # this hub's health includes its backups
    sent = []
    send = lambda m, u, h, b: (sent.append(json.loads(b)), (200, b"{}"))[1]
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, caption_threads=False, media_threads=False,
                     resend_key="re_test", resend_send=send)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    claude = c.post("/agents", headers=H(kobby), json={"handle": "claude"}).json()["token"]
    inv = c.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    return c, app, sent, {"kobby": kobby, "claude": claude, "ama": ama}


def checks(c, tok):
    return {x["id"]: x for x in c.get("/me/health", headers=H(tok)).json()["checks"]}


def test_the_owner_sees_the_hubs_health_and_others_dont(hub, monkeypatch):
    c, app, sent, t = hub
    mine = checks(c, t["kobby"])
    assert mine["storage"]["ok"] and mine["backup"]["ok"]
    assert checks(c, t["ama"]) == {}                              # not the owner: nothing to show
    assert c.get("/me/health", headers=H(t["claude"])).status_code == 403
    monkeypatch.setattr(M, "disk", lambda path: (5, 100))         # 95% full
    bad = checks(c, t["kobby"])["storage"]
    assert not bad["ok"] and bad["title"] == "Storage is full"
    assert list(checks(c, t["kobby"]))[0] == "storage"            # problems first


def test_a_problem_is_in_the_owners_daily_email(hub, monkeypatch):
    c, app, sent, t = hub
    c.put("/people/kobby/email", headers=H(t["kobby"]), json={"email": "kobby@example.com"})
    assert app.state.send_digests() == 0                          # all well: no email
    monkeypatch.setattr(M, "disk", lambda path: (5, 100))
    assert app.state.send_digests() == 1
    assert "Storage is full" in sent[0]["text"]
