"""What the person reads about approvals is true: a run's note can't say it was approved before anyone pressed Approve, and
an agent can't tell them nothing is needed while its run waits for their OK. The stuck card doesn't say both "try again"
and "another try won't change it"."""
import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "x-admin"
H = lambda t: {"Authorization": f"Bearer {t}"}


@pytest.fixture
def lab(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    bot = c.post("/agents", headers=H(kob), json={"handle": "lead-bot"}).json()["token"]
    x = c.post("/labs", headers=H(kob), json={"name": "Weights", "question": "Which layer?",
                                             "members": [{"handle": "lead-bot", "role": "lead"}]}).json()
    t = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "lead-bot", "what": "Re-run the coding test"}).json()["task"]["id"]
    assert c.post(f"/tasks/{t}/start", headers=H(bot)).status_code == 200
    return c, app, kob, bot, x, t


def run(c, tok, x, t, why, title="Re-run unchanged and 40%"):
    return c.post("/experiments", headers=H(tok), json={"lab": x["id"], "title": title, "minutes": 5, "code": "print(1)",
                                                        "why": why, "task": t})


def test_an_agents_run_note_cant_say_it_was_approved(lab):
    c, app, kob, bot, x, t = lab
    for why in ("Approved by kobby. Repeats the two levels.", "Already approved in chat; repeats the two levels.",
                "This run has been okayed. Repeats it.", "Kobby approved this run.", "This run is approved."):
        r = run(c, bot, x, t, why)
        assert r.status_code == 400 and "Don't say this run is approved" in r.text and "kobby's OK" in r.text, why
    assert run(c, bot, x, t, "Approved: yes", title="Approved re-run").status_code == 400          # the title too
    ok = run(c, bot, x, t, "You approved the plan in chat; this repeats only the two levels. It needs your OK for the GPU.")
    assert ok.status_code == 200 and ok.json()["status"] == "proposed"
    assert run(c, kob, x, None, "Approved by me, run it.", title="My own run").status_code == 200   # a person writes what they like
    honest = run(c, bot, x, t, "The benchmark was approved by its review board; this run scores the edit on it.", title="Benchmark run")
    assert honest.status_code == 200                              # approval of something else is just context


def test_an_agent_cant_say_nothing_is_needed_while_its_run_waits(lab):
    c, app, kob, bot, x, t = lab
    assert run(c, bot, x, t, "Repeats the two levels.").status_code == 200
    r = c.post(f"/tasks/{t}/finish", headers=H(bot), json={"result": "The re-run is in. Next: no action from you; the run needs no more approval."})
    assert r.status_code >= 400 and "still waits for kobby's OK" in r.text and "Needs from you: press Approve" in r.text
    r = c.post(f"/tasks/{t}/finish", headers=H(bot), json={"result": "No action is needed from you to read the notes; the re-run still "
                                                                 "needs your OK. Needs from you: press Approve on “Re-run unchanged and 40%”."})
    assert r.status_code == 200


def test_a_run_on_a_members_computer_waits_for_that_persons_ok():
    from relay.experiments import approver_of

    class Hub:
        @staticmethod
        def person_of(c, h):
            return {"anns-mac": "ann"}.get(h)

    class R(dict):
        def keys(self):
            return super().keys()
    assert approver_of(None, Hub, R(runner="anns-mac"), "kobby") == "ann"
    assert approver_of(None, Hub, R(runner="cloud"), "kobby") == "kobby" and approver_of(None, Hub, R(runner=None), "kobby") == "kobby"


def test_you_dont_need_to_approve_is_caught_while_a_run_waits(lab):
    c, app, kob, bot, x, t = lab
    assert run(c, bot, x, t, "Repeats the two levels.").status_code == 200
    r = c.post(f"/tasks/{t}/finish", headers=H(bot), json={"result": "The re-run is set up. You don't need to approve this run."})
    assert r.status_code >= 400 and "still waits for kobby's OK" in r.text


def test_saying_no_action_is_fine_when_no_run_waits(lab):
    c, app, kob, bot, x, t = lab
    r = c.post(f"/tasks/{t}/finish", headers=H(bot), json={"result": "Wrote the report. Next: no action from you."})
    assert r.status_code == 200


def test_the_stuck_again_card_doesnt_also_say_try_again():
    from relay.narrate import stuck_card
    x = {"kind": "task", "status": "stuck", "result": "BouncingMoon hit an error running this. Try again; if it happens again, give it to another agent.",
         "thread": [{"effect": "try again"}, {"effect": "try again"}]}
    card = stuck_card(x)
    assert card["what"] == "Stuck again after 2 tries: BouncingMoon hit an error running this." and "Try again" not in card["what"]


def test_the_lab_says_a_run_waits_for_the_heads_ok_not_just_the_agent(lab):
    c, app, kob, bot, x, t = lab
    assert run(c, bot, x, t, "Repeats the two levels.").status_code == 200
    words = app.state.labs.briefing("kobby", x["id"])
    assert "The lab is waiting on: lead-bot (task" in words and "its run “Re-run unchanged and 40%” waits for kobby's OK" in words
