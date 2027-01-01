"""A task too big for the helper's time limit was woken, stopped at the limit, and woken again from the beginning,
over and over (one night: 18 tries in 4.5 hours, no result, and a message given after it never started). Now the
helper hands it back stuck after two timeouts in a row, the person sees why with one tap to have it done in smaller
steps, the app itself isn't called broken, and the next task gets its turn."""
import pytest
from fastapi.testclient import TestClient

from relay import cli
from relay.hub import create_app
from relay.narrate import stuck_card
from relay.tests.test_helper import fake_bin, home  # noqa: F401  (fixtures)
from relay.tests.test_hosted import ADMIN, H, FakeChat


class TCHub:
    """cli.Hub's calls, over the test hub."""
    url = "https://hub.example.com"

    def __init__(self, c, token):
        self.c, self.h = c, H(token)

    def _out(self, r):
        if r.status_code >= 400:
            raise cli.BouncingMoonError(f"-> {r.status_code}: {r.text[:200]}")
        return r.json()

    def get(self, path, **params):
        params.pop("wait", None)
        return self._out(self.c.get(path, params=params, headers=self.h))

    def post(self, path, body=None):
        return self._out(self.c.post(path, json=body or {}, headers=self.h))

    def put(self, path, body):
        return self._out(self.c.put(path, json=body, headers=self.h))


@pytest.fixture
def lab(tmp_path, monkeypatch):
    app = create_app(data_dir=str(tmp_path / "hub"), admin_token=ADMIN, file_threads=False, hosted_workers=False,
                     hosted_chats={p: FakeChat for p in ("claude", "openai", "gemini", "grok")})
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    inv = c.post("/helpers/invite", headers=H(kobby), json={"name": "cc", "app": "claude-code"}).json()
    cc = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    c.put("/agents/me/listener", headers=H(cc), json={"app": "claude-code"})
    lab_ = c.post("/labs", headers=H(kobby), json={"name": "Big", "question": "Does a long task finish?",
                                                   "members": [{"handle": "cc", "role": "lead"}]}).json()
    n = c.post(f"/labs/{lab_['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "build the whole harness"}).json()["task"]["id"]
    later = c.post(f"/labs/{lab_['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "any new updates"}).json()["task"]["id"]
    monkeypatch.setattr(cli, "HEALTH", {})
    monkeypatch.setattr(cli, "TIMEOUTS", {})
    return c, kobby, cc, n, later


def status(c, kobby, n):
    return c.get(f"/tasks/{n}", headers=H(kobby)).json()


def test_a_task_that_keeps_running_out_of_time_is_handed_back_stuck(home, fake_bin, lab, monkeypatch):
    c, kobby, cc, n, later = lab
    hub = TCHub(c, cc)
    woke = []

    def wake(run, app, hub_, me, env, out, timeout, log, batch, started):
        woke.append([t["id"] for t in batch])
        hub_.post(f"/tasks/{n}/start")                     # it starts the big one, works, and is stopped at the limit
        return 124
    monkeypatch.setattr(cli, "_wake", wake)
    said = []
    cli.listen(hub, app="claude-code", once=True, log=said.append)
    assert status(c, kobby, n)["status"] == "working" and cli.TIMEOUTS == {n: 1}     # once: it gets another go
    assert status(c, kobby, later)["status"] == "waiting" and cli.TIMEOUTS.get(later) is None   # it never started that one
    assert cli.HEALTH["claude-code"]["ok"]                  # the app works: the task was long, it isn't "not working"
    cli.listen(hub, app="claude-code", once=True, log=said.append)
    t = status(c, kobby, n)
    assert t["status"] == "stuck" and "ran past its 15-minute time limit 2 times in a row" in t["result"]
    assert any("handed it back stuck" in s for s in said) and cli.TIMEOUTS == {}
    card = stuck_card({**t, "kind": "task"})
    assert card["action"] == "split" and card["alt"] == "give" and card["what"] == "Stopped: it ran out of time 2 times in a row (15 minutes each)."
    assert status(c, kobby, later)["status"] == "waiting"  # the message after it is still there for the next wake
    assert [x["id"] for x in c.get("/tasks/mine", params={"after": 0}, headers=H(cc)).json()["tasks"]] == [later]
    assert woke == [[n, later], [n, later]]


def test_the_one_tap_sends_it_back_to_do_in_smaller_steps_with_fresh_tries(home, fake_bin, lab, monkeypatch):
    c, kobby, cc, n, later = lab
    hub = TCHub(c, cc)
    hub.post(f"/tasks/{n}/start")
    cli._timed_out(hub, [{"id": n}], 3600, lambda m: None)
    assert cli._timed_out(hub, [{"id": n}], 3600, lambda m: None) == [n]
    assert "60-minute" in status(c, kobby, n)["result"]
    r = c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": "You ran out of time on this. Do it in smaller steps: do only the "
                                                                      "first part now, finish with what you have and say what's left, then carry on in the next part."})
    assert r.status_code == 200, r.text
    assert status(c, kobby, n)["status"] in ("waiting", "working") and cli.TIMEOUTS == {}   # back with it, two fresh tries


def test_a_wake_that_finishes_clears_the_count_and_only_started_tasks_count(home, fake_bin, lab, monkeypatch):
    c, kobby, cc, n, later = lab
    hub = TCHub(c, cc)
    assert cli._timed_out(hub, [{"id": n}, {"id": later}], 900, lambda m: None) == []    # none started: both count
    assert cli.TIMEOUTS == {n: 1, later: 1}
    monkeypatch.setattr(cli, "_wake", lambda *a: 0)
    cli.listen(hub, app="claude-code", once=True, log=lambda m: None)
    assert cli.TIMEOUTS == {}                                                              # a good wake starts the count over
    hub.post(f"/tasks/{n}/start")
    cli._timed_out(hub, [{"id": n}, {"id": later}], 900, lambda m: None)
    assert cli.TIMEOUTS == {n: 1}                                                          # it worked on one: only that one counts
    c.post(f"/tasks/{n}/drop", headers=H(kobby))
    assert cli._timed_out(hub, [{"id": n}], 900, lambda m: None) == [] and n not in cli.TIMEOUTS   # closed meanwhile: forgotten


def test_a_timeout_isnt_called_a_broken_app_but_a_crash_still_is(home, fake_bin, monkeypatch):
    monkeypatch.setattr(cli, "HEALTH", {})
    monkeypatch.setattr(cli, "app_health", lambda app: {"ok": True, "reason": None})
    monkeypatch.setattr(cli, "_helper_state", lambda *a, **k: None)
    assert cli._check_health("cc", "claude-code", lambda m: None, 124) == {"ok": True, "reason": None}
    assert cli._check_health("cc", "claude-code", lambda m: None, 1) == {"ok": False, "reason": "last_failed"}
