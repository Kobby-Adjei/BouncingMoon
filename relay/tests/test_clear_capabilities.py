"""Agents know what they can do: every briefing (the lab tool, my_tasks, the hosted agents' system context) carries a
short "What you can do here" card worked out from the lab's real state (the cloud machine, the computers the head
connected and their GPUs, the presets and whether a GPU is really there, the model keys the head saved, by name only,
fetch_dataset's sources, the money and cloud minutes left, what needs the head's OK) and the working rule: read about
five sources, then propose a small pilot run."""
from fastapi.testclient import TestClient

from relay.hub import create_app
from relay.labs import WORK_RULE
from relay.tests.test_hosted import H, SCRIPT, SEEN, lab, setup, until  # noqa: F401  (lab is a fixture)

ADMIN = "cap-admin"
SECRET = "sk-gemini-very-secret-4242"


def mcp(c, tok, name, args):
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    return r.json()["result"]["content"][0]["text"]


def card_of(text: str) -> str:
    start = text.index("What you can do here:")
    return text[start:text.index(WORK_RULE, start) + len(WORK_RULE)]


def test_the_card_says_what_the_lab_really_has(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    codex = c.post("/agents", headers=H(kobby), json={"handle": "codex"}).json()["token"]
    labx = c.post("/labs", headers=H(kobby), json={"name": "Order", "question": "Does order matter?",
                                                    "members": [{"handle": "codex", "role": "lead"}]}).json()
    # nothing connected yet: it says so, and that no GPU is there
    card = card_of(mcp(c, codex, "lab", {"lab": labx["id"]}))
    assert "Compute: no machine yet." in card and "No GPU is available now: use python or data." in card
    assert "Model keys the head saved in Keys, for bm.model calls from a run (name them in run_experiment's models): none yet: the head adds them in Keys." in card
    assert "huggingface, zenodo, openml or a direct url" in card and card.endswith(WORK_RULE)
    assert "gemini-3-flash-preview" in card and "gemini-2.5" not in card
    # a GPU box and a Windows PC of the head's, a saved key, a budget
    for handle, info in (("kobby-gpu", {"os": "Linux", "cpus": 16, "memory_gb": 64, "gpus": ["NVIDIA RTX 4090"], "docker": True}),
                         ("kobby-pc", {"os": "Windows", "cpus": 8, "memory_gb": 32, "gpus": [], "docker": False})):
        t = c.post("/agents", headers=H(kobby), json={"handle": handle}).json()["token"]
        c.put("/agents/me/caps", headers=H(t), json={"caps": ["experiment"]})
        assert c.post("/runner/hello", headers=H(t), json=info).status_code == 200
    app.state.vault.save_ai_key("kobby", "ai-gemini", "generativelanguage.googleapis.com", SECRET)
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"budget": 10})
    text = mcp(c, codex, "lab", {"lab": labx["id"]})
    card = card_of(text)
    assert "- Computer: kobby-gpu (connected; Linux, 16 CPUs, 64 GB, NVIDIA RTX 4090, each run in a fresh container)" in card
    assert "- Computer: kobby-pc (connected; Windows, 8 CPUs, 32 GB, no GPU, runs directly on the machine)" in card
    assert "GPU available now: NVIDIA RTX 4090 on kobby-gpu." in card and "pytorch-gpu (PyTorch on a GPU)" in card
    assert "Model keys the head saved in Keys, for bm.model calls from a run (name them in run_experiment's models): Google (\"gemini\")." in card
    assert SECRET not in text and SECRET[-4:] not in text                                    # the name only, never the key
    assert "$10.00 of $10.00 left for models" in card and "every run_experiment waits for the head's OK" in card
    # my_tasks carries it too, for each lab with a task
    c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "codex", "what": "Find the two best papers."})
    mine = mcp(c, codex, "my_tasks", {})
    assert "What you can do here:" in mine and "NVIDIA RTX 4090 on kobby-gpu" in mine and WORK_RULE in mine and SECRET not in mine


def test_a_cloud_lab_says_its_machine_minutes_and_rule_to_a_hosted_agent(lab):
    c, app, kobby = lab
    SCRIPT["claude"] = [{"calls": [("f", "finish_task", {"result": "Planned."})]}]
    labx = setup(c, kobby)
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud", "cloud_limit": 120})
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Plan a pilot."}).json()["task"]["id"]
    until(lambda: c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "done")
    card = card_of(SEEN["claude"]["system"])
    assert "Compute: the cloud (Modal), a fresh machine for each run: 2 cores, 4 GB, no internet, up to 10 minutes per run_code call" in card
    assert "a T4 GPU" in card and "GPU available now: a T4 in the cloud, for an approved run_experiment." in card
    assert "120 of 120 cloud minutes left" in card and "run_code in the cloud runs without asking" in card
    assert "Model keys the head saved in Keys, for bm.model calls from a run (name them in run_experiment's models): Anthropic (\"claude\")." in card
    assert "sk-ant-real-secret-123" not in SEEN["claude"]["system"]
