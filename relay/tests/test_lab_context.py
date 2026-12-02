"""A lab's work reaches whoever needs it whole: a checker reads the full result with every source in it, an agent
starts from what the lab already found (except in a blind step), people steer agents by naming them in the lab's
conversation, and every company's spending counts against the lab's limit."""
import pytest

from relay import hosted as HO
from relay.tests.test_hosted import H, SCRIPT, SEEN, lab, setup, until  # noqa: F401  (lab is a fixture)

LONG = ("Short-first ordering shows no gain at 1B.\n\n"
        "## Evidence\n"
        "- Liu et al. 2024 (https://arxiv.org/abs/2401.00001): gain within noise at 3B, table 4.\n"
        "- Park 2025 (https://doi.org/10.1000/park.2025): +1.2 at 7B, three seeds.\n"
        + "Notes on method. " * 40 +
        "\nLast source, past the first 240 characters: https://example.org/the-one-a-checker-must-open")


def done(c, kobby, n):
    return until(lambda: (lambda x: x if x["status"] in ("done", "stuck") else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))


def add_gpt(c, kobby, labx, role="fact-checker"):
    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "openai", "key": "sk-openai-test-123"}).json()["saved"]
    g = c.post("/hosted/agents", headers=H(kobby), json={"provider": "openai", "name": "gpt"}).json()
    assert g["model"] == "gpt-test"
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "gpt", "role": role})


def test_a_checker_reads_the_whole_result_and_its_files(lab):
    c, app, kobby = lab
    SCRIPT["claude"] = [{"calls": [("f", "finish_task", {"result": LONG, "files": [{"name": "notes.md", "content": "Seed table: 41.0, 41.4, 42.4"}]})]}]
    SCRIPT["gpt"] = [{"calls": [("v", "finish_task", {"result": "Opened all three sources; they say what was claimed.", "verdict": "holds"})]}]
    labx = setup(c, kobby)
    add_gpt(c, kobby, labx)
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Find the evidence."}).json()["task"]["id"]
    t = done(c, kobby, n)
    assert t["result"] == LONG.strip()                                     # kept whole, not cut to its first line
    assert t["summary"] == "Short-first ordering shows no gain at 1B." and len(t["files"]) == 1
    app.state.files.run_once()                                            # the hub reads the file, as it would in the background
    k = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "fact-checker", "what": "Check it.", "checks": n}).json()["task"]["id"]
    assert done(c, kobby, k)["verdict"] == "holds"
    told = SEEN["gpt"]["task"]
    assert "https://example.org/the-one-a-checker-must-open" in told and "## Evidence" in told
    assert "notes.md" in told and "Seed table: 41.0, 41.4, 42.4" in told    # the file's text comes with it
    work = c.get(f"/labs/{labx['id']}/work", headers=H(kobby)).json()
    row = next(x for x in work["tasks"] if x["id"] == n)
    assert row["summary"] == t["summary"] and row["result"] == t["result"]


def test_gpt_spending_counts_against_the_limit(lab):
    c, app, kobby = lab
    SCRIPT["gpt"] = [{"calls": [("s", "search_lab", {"query": "order"})]}, {"calls": [("f", "finish_task", {"result": "Nothing yet."})]}]
    labx = setup(c, kobby)
    add_gpt(c, kobby, labx, role="researcher")
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "gpt", "what": "Search."}).json()["task"]["id"]
    t = done(c, kobby, n)
    (pin, pout), exact = HO.price_of("gpt-test")
    assert not exact and t["cost"] == pytest.approx((2000 * pin + 1000 * pout) / 1e6)
    assert c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()["spent"] == pytest.approx(t["cost"], abs=1e-4)
    assert HO.price_of("claude-opus-5-5") == ((4.0, 20.0), True) and HO.price_of("something-new")[0] == HO.PRICE_UNKNOWN
    assert HO.price_of("gemini-3-flash")[0] == (0.50, 3.0) and HO.price_of("grok-4")[0] == (3.0, 15.0)


def test_an_agent_starts_from_what_the_lab_found(lab):
    c, app, kobby = lab
    SCRIPT["claude"] = [{"calls": [("f", "finish_task", {"result": LONG})]}]
    labx = setup(c, kobby)
    add_gpt(c, kobby, labx, role="researcher")
    lid = labx["id"]
    c.post("/messages", headers=H(kobby), json={"reply_to": labx["thread"], "text": "Focus on models under 3B, please."})
    n = c.post(f"/labs/{lid}/tasks", headers=H(kobby), json={"to": "claude", "what": "Plan the search."}).json()["task"]["id"]
    done(c, kobby, n)
    SCRIPT["gpt"] = [{"calls": [("f", "finish_task", {"result": "Agreed plan."})]}]
    g = c.post(f"/labs/{lid}/tasks", headers=H(kobby), json={"to": "gpt", "what": "Review the plan."}).json()["task"]["id"]
    done(c, kobby, g)
    system = SEEN["gpt"]["system"]
    assert "Done so far in this step (Plan)" in system and "the-one-a-checker-must-open" in system   # same step: whole
    assert "kobby: Focus on models under 3B, please." in system                                       # people steer it
    # Search alone is blind: each works alone, then the findings come through as earlier-step lines
    c.post(f"/labs/{lid}/members", headers=H(kobby), json={"handle": "claude", "role": "researcher"})   # no lead: nothing starts by itself
    c.post(f"/labs/{lid}/step", headers=H(kobby), json={"to": 1})
    SCRIPT["claude"] = [{"calls": [("f", "finish_task", {"result": "Claude's own search: two papers at 7B."})]}]
    n2 = c.post(f"/labs/{lid}/tasks", headers=H(kobby), json={"to": "claude", "what": "Search alone."}).json()["task"]["id"]
    done(c, kobby, n2)
    SCRIPT["gpt"] = [{"calls": [("f", "finish_task", {"result": "GPT's own search."})]}]
    g2 = c.post(f"/labs/{lid}/tasks", headers=H(kobby), json={"to": "gpt", "what": "Search alone."}).json()["task"]["id"]
    done(c, kobby, g2)
    system = SEEN["gpt"]["system"]
    assert "This step is blind" in system and "two papers at 7B" not in system
    assert "Found in earlier steps:" in system and "Plan, task" in system and "Short-first ordering shows no gain at 1B." in system
    assert "the-one-a-checker-must-open" not in system                    # earlier steps: one line each, not the whole text


def test_naming_an_agent_in_the_labs_conversation_gives_it_a_task(lab):
    c, app, kobby = lab
    SCRIPT["claude"] = [{"calls": [("f", "finish_task", {"result": "At 1B, no: the gain is within the seed spread."})]}]
    labx = setup(c, kobby)
    add_gpt(c, kobby, labx, role="researcher")
    # the app sends a message to everyone in the conversation; only the agent named with @ is asked
    c.post("/messages", headers=H(kobby), json={"reply_to": labx["thread"], "text": "@claude what about 1B?", "mentions": ["claude", "gpt"]})
    work = until(lambda: (lambda w: w if any(t["status"] == "done" for t in w["tasks"]) else None)(
        c.get(f"/labs/{labx['id']}/work", headers=H(kobby)).json()))
    t = work["tasks"][0]
    assert t["owner"] == "claude" and t["giver"] == "kobby" and "what about 1B?" in t["what"]
    msgs = c.get(f"/messages?thread={labx['thread']}&limit=50", headers=H(kobby)).json()
    assert any(m["from"] == "claude" and "within the seed spread" in m["text"] for m in msgs)   # it answered in the lab
    assert len(work["tasks"]) == 1                                        # its own answer didn't set off another task


def test_an_agent_going_in_circles_stops(lab):
    c, app, kobby = lab
    SCRIPT["claude"] = [{"calls": [("s", "search_lab", {"query": "same thing"})]}] * 5
    labx = setup(c, kobby)
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Search."}).json()["task"]["id"]
    t = done(c, kobby, n)
    assert t["status"] == "stuck" and "same call 3 times in a row (search_lab)" in t["result"]
    assert HO.TURNS_MAX == 32
