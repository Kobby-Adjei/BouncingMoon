"""As a hub fills up: an open app hears about a change in one of its labs at once, and only about its own."""
import threading
import time as _t

import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "scale-admin"


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture
def hub(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    claude = c.post("/agents", headers=H(kobby), json={"handle": "claude"}).json()["token"]
    codex = c.post("/agents", headers=H(kobby), json={"handle": "codex"}).json()["token"]
    inv = c.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    return c, app, tmp_path, {"kobby": kobby, "claude": claude, "codex": codex, "ama": ama}


def test_the_app_hears_about_a_change_at_once_and_only_its_own(hub):
    c, _, _, t = hub
    lab = c.post("/labs", headers=H(t["kobby"]), json={"name": "Private", "members": [
        {"handle": "claude", "role": "lead"}, {"handle": "codex", "role": "skeptic"}]}).json()   # ama isn't in it
    first = c.get("/changes", headers=H(t["kobby"])).json()["state"]          # no `since`: at once
    assert c.get(f"/changes?since={first}&wait=0", headers=H(t["kobby"])).json()["state"] == first
    got = {}

    def wait(who):
        t0 = _t.monotonic()
        r = c.get(f"/changes?since={states[who]}&wait=6", headers=H(t[who])).json()
        got[who] = (r["state"], _t.monotonic() - t0)
    states = {"kobby": first, "ama": c.get("/changes", headers=H(t["ama"])).json()["state"]}
    ths = [threading.Thread(target=wait, args=(w,)) for w in ("kobby", "ama")]
    for th in ths:
        th.start()
    _t.sleep(0.5)
    r = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["claude"]), json={"to": "codex", "what": "Check the numbers"})
    assert r.status_code == 200, r.text
    ths[0].join(5)
    assert got["kobby"][0] != first and got["kobby"][1] < 3                  # kobby: at once
    ths[1].join(8)
    assert got["ama"] == (states["ama"], got["ama"][1]) and got["ama"][1] >= 5.5   # ama: nothing to see, waited it out
