"""What the app shows and does about duty passing: one lead per notebook, who stands in for a lead that can't work,
what the Needs you row knows (when it tries again, who has the work), and Try now."""
from relay.tests.test_duty_dec11 import BROKE, CALLS, H, give, key_row, make_lab, quiet, tasks, two_keys, until  # noqa: F401  (fixtures)
from relay.tests.test_hosted import lab  # noqa: F401  (fixture)


def lab_out(c, kobby, labx):
    return c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()


def test_a_new_lead_makes_the_old_one_a_researcher(two_keys):
    c, app, kobby, A = two_keys
    labx = make_lab(c, kobby, autopilot=False)
    r = c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "kimi", "role": "lead"})
    assert r.status_code == 200
    roles = {m["handle"]: m["role"] for m in r.json()["members"]}
    assert roles["kimi"] == "lead" and roles["glm"] == "researcher"
    assert list(roles.values()).count("lead") == 1
    with app.state.store.ro() as cx:
        said = cx.execute("SELECT text FROM lab_events WHERE lab=? AND kind='member' ORDER BY rowid DESC LIMIT 1", (labx["id"],)).fetchone()["text"]
    assert "kimi is now the lead" in said and "glm is now a researcher" in said
    # the same lead again changes nothing else
    r = c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "kimi", "role": "lead"})
    assert {m["handle"]: m["role"] for m in r.json()["members"]} == roles


def test_an_out_of_credit_lead_shows_its_stand_in_when_it_tries_again_and_who_has_its_work(two_keys):
    c, app, kobby, A = two_keys
    BROKE.add(A)
    labx = make_lab(c, kobby, autopilot=True)
    give(c, kobby, labx, "glm", "Find papers.")
    until(lambda: next((t for t in tasks(app, labx) if t["what"] == "Find papers." and t["owner"] == "kimi"), None), 10)
    x = lab_out(c, kobby, labx)
    assert x["standin"] == {"handle": "kimi", "for": "glm"}
    row = next(p for p in x["problems"] if p["kind"] == "key")
    assert (row["who"], row["fault"], row["company"], row["person"]) == ("glm", "credit", "Anthropic", "kobby")
    assert row["until"] == key_row(app)["rest_until"]
    assert row["to"] in ("kimi", None)                 # kimi, while the moved task is still open
    until(lambda: quiet(app, labx), 10)


def test_try_now_ends_the_rest_and_one_waiting_task_tries(two_keys):
    c, app, kobby, A = two_keys
    BROKE.add(A)
    labx = make_lab(c, kobby, autopilot=True)
    give(c, kobby, labx, "glm", "One.")
    until(lambda: key_row(app)["fault"] == "credit", 10)
    until(lambda: quiet(app, labx), 10)
    BROKE.discard(A)                                   # topped up
    assert c.post("/hosted/agents/glm/try-now", headers=H(kobby)).json()["woke"] is True
    assert key_row(app)["rest_until"] <= app.state.hosted.hub.now()
    n = give(c, kobby, labx, "glm", "After the top-up.")
    until(lambda: next((t for t in tasks(app, labx) if t["id"] == n and t["status"] == "done" and t["owner"] == "glm"), None), 15)
    k = key_row(app)
    assert (k["problem"], k["fault"]) == (None, None)
    assert "standin" in lab_out(c, kobby, labx) and lab_out(c, kobby, labx)["standin"] is None
    # nothing resting: nothing to do
    assert c.post("/hosted/agents/glm/try-now", headers=H(kobby)).json()["woke"] is False


def test_only_the_agents_person_asks_it_to_try_now(two_keys):
    from relay.tests.test_cells import person
    c, app, kobby, A = two_keys
    ama = person(c, kobby, "ama")
    assert c.post("/hosted/agents/glm/try-now", headers=H(ama)).status_code >= 400
    assert c.post("/hosted/agents/nobody/try-now", headers=H(kobby)).status_code >= 400
