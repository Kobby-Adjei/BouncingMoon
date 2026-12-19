"""A named send (X-Relay-Once) is done once (hub.send_once, Dec 19): the app sends again while BouncingMoon restarts, and
a try whose answer was lost must not become a second task. The same name gets the first answer; a name still going
gets a 409."""
import hashlib
import time

from relay.tests.test_helpers_in_labs import helper, hub  # noqa: F401  (hub is a fixture)
from relay.tests.test_hosted import H


def tasks_of(app, lab):
    with app.state.store.ro() as cx:
        return [r["what"] for r in cx.execute("SELECT what FROM lab_tasks WHERE lab=? ORDER BY id", (lab,))]


def test_the_same_named_send_is_done_once_and_answered_the_same(hub):
    c, app, kobby = hub
    helper(c, kobby, "cc", "claude-code")
    lab = c.post("/labs", headers=H(kobby), json={"name": "Taps", "question": "Can models hear tap water?",
                                                  "members": [{"handle": "cc", "role": "lead"}]}).json()["id"]
    once = {**H(kobby), "X-Relay-Once": "a1b2c3d4-name-one"}
    first = c.post(f"/labs/{lab}/tasks", headers=once, json={"to": "cc", "what": "Read the clips list."})
    again = c.post(f"/labs/{lab}/tasks", headers=once, json={"to": "cc", "what": "Read the clips list."})
    assert first.status_code == again.status_code == 200 and first.json() == again.json()
    assert tasks_of(app, lab).count("Read the clips list.") == 1
    other = c.post(f"/labs/{lab}/tasks", headers={**H(kobby), "X-Relay-Once": "a1b2c3d4-name-two"},
                   json={"to": "cc", "what": "Read the clips list."})
    assert other.json()["task"]["id"] != first.json()["task"]["id"]           # another message: its own name
    plain = [c.post(f"/labs/{lab}/tasks", headers=H(kobby), json={"to": "cc", "what": "Count them."}) for _ in range(2)]
    assert tasks_of(app, lab).count("Count them.") == 2                       # unnamed sends are as before
    assert all(p.status_code == 200 for p in plain)
    bad = c.post(f"/labs/{lab}/tasks", headers=once, json={"to": "nobody", "what": "x"})
    assert bad.json() == first.json()                                         # the name is taken: the first answer, whatever is sent


def test_a_refusal_is_kept_and_a_send_still_going_gets_a_409(hub):
    c, app, kobby = hub
    lab = c.post("/labs", headers=H(kobby), json={"name": "Taps", "question": "Can models hear tap water?"}).json()["id"]
    once = {**H(kobby), "X-Relay-Once": "refused-0001"}
    no = c.post(f"/labs/{lab}/tasks", headers=once, json={"to": "nobody", "what": "x"})
    assert 400 <= no.status_code < 500
    assert c.post(f"/labs/{lab}/tasks", headers=once, json={"to": "nobody", "what": "x"}).json() == no.json()
    with app.state.store.tx() as cx:                                          # a try still running (or cut off by a restart)
        key = hashlib.sha256((kobby + "|going-0001").encode()).hexdigest()
        cx.execute("INSERT INTO sent_once(key, at) VALUES (?, ?)", (key, time.time()))
    going = c.post(f"/labs/{lab}/tasks", headers={**H(kobby), "X-Relay-Once": "going-0001"}, json={"to": "kobby", "what": "y"})
    assert going.status_code == 409 and "still being sent" in going.json()["detail"], going.text
    assert "y" not in tasks_of(app, lab)
