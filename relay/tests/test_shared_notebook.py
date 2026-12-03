"""A shared lab reads like a research notebook: each step's findings with their checks and the code they ran,
where code really runs, and the lab's activity folded away at the bottom. The app opens on Labs, and a hub's
owner can give every lab cloud compute without anyone making a Modal account."""
import pathlib

from relay.tests.test_hosted import H, SCRIPT, lab, setup, until  # noqa: F401  (lab is a fixture)

WEB = pathlib.Path(__file__).resolve().parent.parent / "web"


def test_a_shared_lab_shows_its_findings_checks_and_code(lab):
    c, app, kobby = lab
    labx = setup(c, kobby)
    lid = labx["id"]
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{lid}", headers=H(kobby), json={"runtime": "cloud"})
    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "openai", "key": "sk-openai-test-123"}).json()["saved"]
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "openai", "name": "gpt"})
    c.post(f"/labs/{lid}/members", headers=H(kobby), json={"handle": "gpt", "role": "fact-checker"})
    SCRIPT["claude"] = [{"calls": [("r", "run_code", {"code": "print('spread', round(42.0 - 40.6, 1))"})]},
                        {"calls": [("f", "finish_task", {"result": "No gain at 1B: the gain (0.3) is inside the seed spread (1.4)."})]}]
    n = c.post(f"/labs/{lid}/tasks", headers=H(kobby), json={"to": "claude", "what": "Measure the seed spread."}).json()["task"]["id"]
    until(lambda: c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "done")
    SCRIPT["gpt"] = [{"calls": [("v", "finish_task", {"result": "The numbers match the run.", "verdict": "holds"})]}]
    k = c.post(f"/labs/{lid}/tasks", headers=H(kobby), json={"to": "fact-checker", "what": "Check it.", "checks": n}).json()["task"]["id"]
    until(lambda: c.get(f"/tasks/{k}", headers=H(kobby)).json()["status"] == "done")
    token = c.post(f"/labs/{lid}/share", headers=H(kobby)).json()["url"].rsplit("/l/", 1)[1]
    snap = c.get(f"/l/{token}.json").json()
    plan = snap["findings"][0]
    assert plan["name"] == "Plan" and plan["tasks"][0]["owner"] == "claude"
    assert plan["tasks"][0]["checks"] == [{"by": "gpt", "verdict": "holds"}]
    assert "spread 1.4" in plan["tasks"][0]["code"][0]["output"]
    assert snap["runtime"]["cloud"] is True
    page = c.get(f"/l/{token}").text
    assert "No gain at 1B: the gain (0.3) is inside the seed spread (1.4)." in page and "gpt: holds" in page
    assert "Code runs on fresh cloud machines (Modal)" in page and "own machine" not in page      # where code really runs
    assert "<details><summary><h2>Activity" in page                                              # findings first, the activity folded
    assert page.index("Measure the seed spread") < page.index("<h2>Activity")


def test_the_app_opens_on_a_notebook():
    js = (WEB / "app.js").read_text()
    # no notebook named: the one last open, else the newest, else a blank one with the question first
    assert "LABS.find((l) => l.id === last) || LABS[0]" in js and 'go(pick ? `n/${pick.id}` : "new", true)' in js
    assert 'text: "What do you want to find out?"' in js and 'placeholder: "e.g. Can frontier models tell which of two sounds came first?"' in js


def test_a_hub_owner_can_give_every_lab_cloud_time(lab, monkeypatch):
    c, app, kobby = lab
    cloud = app.state.cloud
    assert not cloud.has_key("kobby")
    monkeypatch.setenv("RELAY_MODAL_TOKEN", "ak-hub:as-hub")
    assert cloud.has_key("kobby") and cloud.token("kobby") == "ak-hub:as-hub"
    labx = setup(c, kobby)
    assert c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"}).json()["runtime"]["ready"]
