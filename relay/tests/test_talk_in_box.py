"""The notebook's chat box as a conversation: a person's message reaches their agent as a teammate's turn (talk first,
act on their go, no report template), and it carries what the two said before in that notebook."""
from relay.tests.test_connector import H, call, hub, lab_with   # noqa: F401  (hub is a fixture)


def _say(hub, kobby, lab, to, what):
    r = hub.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": to, "what": what})
    assert r.status_code == 200, r.text
    return r.json()["task"]["id"]


def _reply(hub, tok, n, text):
    assert not call(hub, tok, "start_task", {"task": n})["isError"]
    done = call(hub, tok, "finish_task", {"task": n, "result": text})
    assert not done["isError"], done


def test_a_message_in_the_box_is_a_turn_of_a_conversation(hub):
    kobby, t, lab = lab_with(hub, "claude", "codex")
    _reply(hub, t["claude"], _say(hub, kobby, lab, "claude", "Where do audio-visual models fail most?"),
           "Mostly on timing: they place events in the wrong second. Want me to look for tests that separate the two?")
    _reply(hub, t["codex"], _say(hub, kobby, lab, "codex", "A note only for codex"), "Noted.")      # another agent's thread
    n = _say(hub, kobby, lab, "claude", "Yes, but skip speech-only papers")
    text = call(hub, t["claude"], "start_task", {"task": n})["content"][0]["text"]
    assert "kobby wrote to you: “Yes, but skip speech-only papers”" in text
    assert "Be their teammate in a conversation" in text and "don't apply: talk like a person, not a report" in text
    assert ("Your conversation with them in this notebook so far, oldest first:\n"
            "kobby: Where do audio-visual models fail most?\n"
            "You: Mostly on timing: they place events in the wrong second. Want me to look for tests that separate the two?") in text
    convo = text.split("Your conversation with them in this notebook so far, oldest first:\n", 1)[1].split("\n\n")[0]
    assert "A note only for codex" not in convo and "Noted." not in convo


def test_the_conversation_is_only_the_persons_own_words_and_stays_short(hub):
    kobby, t, lab = lab_with(hub, "claude", "codex")
    given = call(hub, t["codex"], "give_task", {"lab": lab["id"], "to": "claude", "what": "An agent's request, not the person's"})
    hub.post(f"/tasks/{given['structuredContent']['id']}/ok", headers=H(kobby), json={})
    for i in range(8):
        _reply(hub, t["claude"], _say(hub, kobby, lab, "claude", f"Question {i}"), "x" * 900 if i == 7 else f"Answer {i}")
    n = _say(hub, kobby, lab, "claude", "And now?")
    x = hub.app.state.tasks.start("claude", n)
    said = [c["said"] for c in x["conversation"]]
    assert said == [f"Question {i}" for i in range(2, 8)]                       # the last 6, oldest first
    assert len(x["conversation"][-1]["reply"]) == 601 and x["conversation"][-1]["reply"].endswith("…")
    assert not any("An agent's request" in s for s in said)


def test_a_first_message_carries_no_conversation(hub):
    kobby, t, lab = lab_with(hub, "claude")
    text = call(hub, t["claude"], "start_task", {"task": _say(hub, kobby, lab, "claude", "Hi, where are we?")})["content"][0]["text"]
    assert "Be their teammate" in text and "Your conversation with them" not in text


def test_work_taken_back_and_the_hubs_own_tasks_are_not_turns(hub):
    kobby, t, lab = lab_with(hub, "claude")
    _reply(hub, t["claude"], _say(hub, kobby, lab, "claude", "First question"), "First answer")
    gone = _say(hub, kobby, lab, "claude", "Never mind this one")
    assert hub.post(f"/tasks/{gone}/drop", headers=H(kobby)).status_code == 200
    opened = call(hub, t["claude"], "start_task", {"lab": lab["id"], "what": "Work opened from a chat"})["structuredContent"]["task"]["id"]
    call(hub, t["claude"], "finish_task", {"task": opened, "result": "Done."})
    n = _say(hub, kobby, lab, "claude", "Second question")
    x = hub.app.state.tasks.start("claude", n)
    assert [c["said"] for c in x["conversation"]] == ["First question"]


def test_the_notebook_marks_a_message_and_its_reply_as_a_turn(hub):
    kobby, t, lab = lab_with(hub, "claude", "codex")
    mine = _say(hub, kobby, lab, "claude", "hey")
    _reply(hub, t["claude"], mine, "Hey! Want me to read the results first?")
    given = call(hub, t["claude"], "give_task", {"lab": lab["id"], "to": "codex", "what": "Check the results table."})["structuredContent"]["id"]
    cells = {c.get("task"): c for c in hub.get(f"/labs/{lab['id']}/notebook", headers=H(kobby)).json()["cells"] if c["kind"] == "task"}
    assert cells[mine].get("talk") is True                  # the app draws it as a turn: your words, its whole reply
    assert not cells[given].get("talk")                     # an agent's request is work
