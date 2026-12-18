"""Autopilot: one switch per notebook, its head's, for "agents may go ahead without asking".

Off (the default) is the approvals as they always were: each run an agent proposes waits for the head's OK, and a model
an agent's task needs is asked of its person (unless it's under their own "OK under $X" price). Quick sealed cells in the
cloud (run_code: under 10 minutes, no internet) run without asking only while the head leaves that on (labs.cloud_rule).

On, inside the notebook's caps (its AI budget, its cloud minutes, each run's model cap):
  - agents run code in the cloud with run_code;
  - a model an agent's task needs, or a switch it asks for, is approved (by the hub, said in the activity);
  - a run an agent proposes, a follow-up run included, is approved and starts.
Some things still stop and ask, even on autopilot: a run on a GPU, a run that needs the internet, a run asking for more
than LONG_MINUTES, a run that would go past a cap, a run for a machine that isn't the notebook's own, and a run on a
computer that can't keep it off the internet. Every step autopilot takes is a line in the activity ("Ran on autopilot:
…"), and the head is told when spending crosses half and 90% of the budget (needs.py, kind "spend").

An overnight run (campaigns.py) approves its own work under the limits set for that night, with the same lines in the
activity; outside its own tasks, the notebook's autopilot rule applies, night or day.
"""
from __future__ import annotations

import json
from typing import Optional

LONG_MINUTES = 30            # a run asking for more than this waits for the head, autopilot or not
GPU_PRESET = "pytorch-gpu"
STILL_ASKS = (f"Runs on a GPU, runs that need the internet, runs over {LONG_MINUTES} minutes, and anything that would go past a "
              "cap still wait for you.")


def ensure(c) -> None:
    """The column, on a hub from before autopilot: off everywhere until a head turns it on."""
    if "autopilot" not in {r["name"] for r in c.execute("PRAGMA table_info(labs)")}:
        c.execute("ALTER TABLE labs ADD COLUMN autopilot INTEGER NOT NULL DEFAULT 0")


def on(lab) -> bool:
    return bool(lab is not None and "autopilot" in lab.keys() and lab["autopilot"])


def runs_code(lab) -> bool:
    """May agents run code in the lab's cloud machine (run_code) without asking: on autopilot, or while the head leaves
    quick sealed cells on; never while the notebook is paused."""
    if lab is not None and "paused" in lab.keys() and lab["paused"]:
        return False
    return on(lab) or bool(lab["cloud_rule"] if "cloud_rule" in lab.keys() else True)


def models_ok(c, lab_id: str) -> bool:
    """May a task's model be approved on autopilot now: the notebook is on autopilot and has budget left."""
    from .modelcalls import lab_spent
    lab = c.execute("SELECT * FROM labs WHERE id=?", (lab_id,)).fetchone()
    return on(lab) and lab_spent(c, lab_id) < (lab["budget"] if "budget" in lab.keys() and lab["budget"] is not None else 0)


class Autopilot:
    def __init__(self, hub):
        """hub: store, now, labs, experiments, cloud (optional), person_of, lab_changed, chooser (set later)."""
        self.hub = hub
        with hub.store.tx() as c:
            ensure(c)

    # ------------------------------------------------------------ runs an agent proposes
    def net_grant(self, c, x) -> bool:
        """The head let this run's task download once (Let it download, on the stuck task): a run its owner proposed for
        it that asks for the internet goes without asking again, autopilot or not."""
        if not ("network" in x.keys() and x["network"] and "task" in x.keys() and x["task"]):
            return False
        t = c.execute("SELECT owner, status, net_ok FROM lab_tasks WHERE id=?", (x["task"],)).fetchone()
        return bool(t and t["net_ok"] and t["owner"] == x["proposed_by"] and t["status"] in ("waiting", "working"))

    def blocks(self, c, lab, x, net: bool = False) -> Optional[str]:
        """Why a proposed run still waits for the head on autopilot, or None when autopilot may start it. `net`: the head
        already let it use the internet."""
        from .modelcalls import lab_spent
        hub = self.hub
        a = c.execute("SELECT role FROM agents WHERE handle=?", (x["proposed_by"],)).fetchone()
        if not a:
            return "the agent that proposed it was removed."
        if a["role"] == "human":
            return "a person proposed it."
        if "paused" in lab.keys() and lab["paused"]:
            return "the notebook is paused."
        from .experiments import twin_of
        twin = twin_of(c, x)
        if twin:
            return (f"its twin “{twin['title']}” ({twin['id']}) is still {twin['status']} with the same models for the same "
                    "work, and a second would pay twice.")
        t = c.execute("SELECT purpose FROM lab_tasks WHERE id=?", (x["task"],)).fetchone() if "task" in x.keys() and x["task"] else None
        if t and t["purpose"] == "night":
            return "it's tonight's work, and tonight's limits decide it."
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='idea_drafts'").fetchone() and c.execute(
                "SELECT 1 FROM idea_drafts WHERE run=? AND status IN ('drafting','ready')", (x["id"],)).fetchone():
            return "its idea's test isn't locked yet: lock it and the run starts with it, so its numbers count."
        if x["preset"] == GPU_PRESET:
            return "it runs on a GPU."
        if "network" in x.keys() and x["network"] and not net:
            return "it needs the internet."
        if x["minutes"] > LONG_MINUTES:
            return f"it asks for {x['minutes']} minutes, over {LONG_MINUTES}."
        from .labs import machines_of
        pool = machines_of(lab)
        if not pool:
            return "the notebook has no machine yet."
        if x["runner"] not in (None, "") and x["runner"] not in pool:
            return f"it's for {x['runner']}, not one of the notebook's machines."
        ex = hub.experiments
        runtime = self.target(c, lab, x, net)
        if not runtime:
            return "none of the notebook's machines can take it now."
        if runtime != "cloud":
            if hub.person_of(c, runtime) != lab["head"]:
                return f"{runtime} isn't {lab['head']}'s machine."
            if not net and not ex.runner_sealed(c, runtime):
                return f"{runtime} runs code without a container, so it couldn't be kept off the internet."
        else:
            cloud = getattr(hub, "cloud", None)
            models = bool("models" in x.keys() and x["models"] and json.loads(x["models"]))
            if not (cloud and cloud.runs_ready(lab, models)):
                return ("it calls AI models, which run only on Modal, and there's no Modal key in Keys." if models
                        else "the cloud has no key.")
            from .sandbox import spec_of
            if spec_of(lab)["provider"] == "hf" and not models and not net and not ("network" in x.keys() and x["network"]):
                return "the notebook's cloud is Hugging Face, whose Jobs always have the internet."
            held = c.execute("SELECT COALESCE(SUM(minutes), 0) FROM experiments WHERE thread=? AND runner='cloud' AND status='approved'",
                             (lab["thread"],)).fetchone()[0]
            if cloud.lab_left(c, lab) - held * 60 < x["minutes"] * 60:
                return f"it could run past the notebook's {lab['cloud_limit']} cloud minutes."
        models = json.loads(x["models"] or "[]") if "models" in x.keys() and x["models"] else []
        if models:
            cap = x["model_cap"] or 0
            if lab_spent(c, lab["id"]) + cap > (lab["budget"] or 0):
                return f"its ${cap:.2f} model cap could go past the notebook's ${lab['budget']:.2f} budget."
            try:
                ex.models_ready(c, lab, models)
            except Exception as e:
                return str(e).rstrip(".") + "."
        return None

    def target(self, c, lab, x, net: bool = False) -> Optional[str]:
        """The machine autopilot starts it on: the one it names, the cloud when it may use the internet (only a fresh
        cloud machine is let online), else the free one among the notebook's machines (experiments.place)."""
        from .labs import machines_of
        pool = machines_of(lab)                     # none free: the default, so what stops it is said by name
        models = "models" in x.keys() and bool(json.loads(x["models"] or "[]"))
        if models and not x["runner"]:               # only the cloud has the keys: never another machine, so what stops it is the cloud's
            return "cloud"
        return "cloud" if net else x["runner"] or self.hub.experiments.place(c, lab, x, sealed=True) or (pool[0] if pool else None)

    def on_proposed(self, eid: str) -> None:
        """A run was proposed (and an overnight run didn't take it): on autopilot, it starts now if it fits, approved for
        the head; else it waits for them, and the activity says why."""
        start = self._take(eid)
        if start:
            go = getattr(self.hub.experiments.hub, "on_cloud_run", None)
            if go:
                go(eid)

    def _take(self, eid: str, c=None) -> bool:
        """Approve one waiting run on autopilot. True when it goes to the cloud (the caller starts it after the commit)."""
        hub = self.hub
        def go(c):
            x = c.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone()
            lab = c.execute("SELECT * FROM labs WHERE thread=?", (x["thread"],)).fetchone() if x else None
            if not lab or x["status"] != "proposed":
                return False
            from .labs import has_cloud
            net = self.net_grant(c, x) and has_cloud(lab) and x["runner"] in (None, "", "cloud")   # online only in a fresh cloud machine
            if not on(lab) and not net:
                return False
            why = self.blocks(c, lab, x, net)
            if why:
                if c.execute("SELECT 1 FROM agents WHERE handle=? AND role!='human'", (x["proposed_by"],)).fetchone():
                    hub.labs.event(c, lab, "run", f"Autopilot left “{x['title']}” for {lab['head']}: {why}", ref=eid)
                return False
            runner = self.target(c, lab, x, net)
            now = hub.now()
            c.execute("UPDATE experiments SET status='approved', runner=?, approved_by=?, decided=?, updated=?, sealed_only=?"
                      " WHERE id=? AND status='proposed'", (runner, lab["head"], now, now, 0 if net else 1, eid))
            if net:                                   # once: the next run that wants the internet asks again
                c.execute("UPDATE lab_tasks SET net_ok=0 WHERE id=?", (x["task"],))
            hub.labs.event(c, lab, "run", f"Started “{x['title']}” with internet, up to {x['minutes']} min, on {runner}: {lab['head']} let task {x['task']} download."
                           if net else f"Ran on autopilot: “{x['title']}”, up to {x['minutes']} min, no internet, on {runner}.", ref=eid)
            hub.lab_changed(c, lab["thread"])
            return runner == "cloud"
        if c is not None:
            return go(c)
        with hub.store.tx() as c_:
            return go(c_)

    # ------------------------------------------------------------ turning it on
    def settle(self, lab_id: str) -> None:
        """Autopilot just went on: what already waits and fits goes now. Runs agents proposed, then model proposals."""
        hub = self.hub
        with hub.store.ro() as c:
            lab = c.execute("SELECT * FROM labs WHERE id=?", (lab_id,)).fetchone()
            if not on(lab):
                return
            waiting = [r["id"] for r in c.execute("SELECT id FROM experiments WHERE thread=? AND status='proposed' ORDER BY created",
                                                  (lab["thread"],))]
        for eid in waiting:
            self.on_proposed(eid)
        chooser = getattr(hub, "chooser", None)
        if chooser:
            chooser.settle_autopilot(lab_id)
        loop = getattr(hub, "loop", None)
        if loop:                                      # what was held for an OK goes now (loop.py)
            loop.release_all(lab_id)
        chain = getattr(hub, "chain", None)
        if chain:                                     # the question chain goes on to its next question (chain.py)
            with hub.store.tx() as c:
                chain.pick(c, lab_id)
