"""Autopilot: one switch per notebook, its head's, for "agents may go ahead without asking", and the limits that go with it.

Off (the default) is the approvals as they always were: each run an agent proposes waits for the head's OK, and a model
an agent's task needs is asked of its person (unless it's under their own "OK under $X" price). Quick sealed cells in the
cloud (run_code: under 10 minutes, no internet) run without asking only while the head leaves that on (labs.cloud_rule).

On, inside the notebook's caps (its AI budget, its cloud minutes, each run's model cap) and autopilot's own limits, which
the head sets once per notebook (LIMITS: GPU minutes in any 24 hours, the longest single run, and whether runs may use
the internet):
  - agents run code in the cloud with run_code;
  - a model an agent's task needs, or a switch it asks for, is approved (by the hub, said in the activity);
  - a run an agent proposes, a GPU run and a follow-up run included, is approved and starts, day or night.
A run past one of autopilot's limits waits for the head, and its row in Needs you names the limit and offers one tap that
raises it just enough and starts the run (raise_for). Some things always wait, whatever the limits: a run a person
proposed, the notebook's budget or cloud minutes, a machine that isn't the notebook's own, a missing key, a run that
belongs to tonight's overnight run, and a run whose idea's test the head hasn't locked yet (the person locks the test an
idea is judged by: the gates). Every step autopilot takes is a line in the activity ("Ran on autopilot: …"), and the head
is told when spending crosses half and 90% of the budget (needs.py, kind "spend").

GPU minutes are counted from the runs autopilot started (experiments.auto, the limits it started each one under): a run
still going holds every minute it asked for, a finished one the minutes it really ran.

An overnight run (campaigns.py) approves its own work under the limits set for that night, with the same lines in the
activity, and takes its GPU minutes and longest run from these limits unless the head sets them for the night; outside
its own tasks, the notebook's autopilot rule applies, night or day.
"""
from __future__ import annotations

import json
import math
from typing import Optional

GPU_PRESET = "pytorch-gpu"
DAY = 86400
GPU_DAY_MAX, RUN_MAX_MAX = 10_000, 360          # the most each limit can be set to (labs.AutopilotLimitsIn)
# autopilot's limits: column, default, bounds
LIMITS = {"gpu_day": ("ap_gpu_day", 60), "run_max": ("ap_run_max", 120), "internet": ("ap_internet", 0)}
GPU_DAY_MAX, RUN_MAX_MAX = 10_000, 360          # experiments.MINUTES_MAX: no run asks for longer


def ensure(c) -> None:
    """The columns, on a hub from before autopilot or its limits: off everywhere until a head turns it on, with the
    default limits."""
    cols = {r["name"] for r in c.execute("PRAGMA table_info(labs)")}
    if "autopilot" not in cols:
        c.execute("ALTER TABLE labs ADD COLUMN autopilot INTEGER NOT NULL DEFAULT 0")
    for col, default in LIMITS.values():
        if col not in cols:
            c.execute(f"ALTER TABLE labs ADD COLUMN {col} INTEGER NOT NULL DEFAULT {int(default)}")
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='experiments'").fetchone() and \
            "auto" not in {r["name"] for r in c.execute("PRAGMA table_info(experiments)")}:
        c.execute("ALTER TABLE experiments ADD COLUMN auto TEXT")      # the limits autopilot started it under (JSON)


def on(lab) -> bool:
    return bool(lab is not None and "autopilot" in lab.keys() and lab["autopilot"])


def limits(lab) -> dict:
    """Autopilot's limits in this notebook: GPU minutes in any 24 hours, the longest run in minutes, the internet."""
    keys = lab.keys() if lab is not None else ()
    got = {k: (lab[col] if col in keys and lab[col] is not None else default) for k, (col, default) in LIMITS.items()}
    return {"gpu_day": int(got["gpu_day"]), "run_max": int(got["run_max"]), "internet": bool(got["internet"])}


def hours(m: int) -> str:
    """Minutes as a person says them: 3 h, 90 min."""
    return f"{m // 60} h" if m >= 60 and m % 60 == 0 else f"{m} min"


def label_of(fix: dict) -> str:
    """The one button that raises what a run is past: "Raise GPU minutes to 90", "Allow runs up to 3 h"…"""
    parts = []
    if "gpu_day" in fix:
        parts.append(f"Raise GPU minutes to {fix['gpu_day']}")
    if "run_max" in fix:
        parts.append(f"Allow runs up to {hours(fix['run_max'])}")
    if fix.get("internet"):
        parts.append("Let runs use the internet")
    return " and ".join(p if i == 0 else p[0].lower() + p[1:] for i, p in enumerate(parts))


def limits_words(lim: dict) -> str:
    return (f"{lim['gpu_day']} GPU minutes a day, runs up to {hours(lim['run_max'])}, "
            + ("with the internet" if lim["internet"] else "no internet"))


def ran_minutes(r, at: float) -> int:
    """GPU minutes a run autopilot started holds at time `at`: what it asked for while it may still run, the minutes it
    really ran once it finished, none when it ended before it started."""
    if r["finished"] is not None and r["finished"] <= at:
        if r["started"] is None:
            return 0
        return min(int(r["minutes"]), max(1, math.ceil((r["finished"] - r["started"]) / 60)))
    return int(r["minutes"])


def gpu_used(c, thread: int, at: float, skip: Optional[str] = None, upto: Optional[int] = None) -> int:
    """GPU minutes started without the person in this notebook in the 24 hours up to `at`: by autopilot, and by an
    overnight run's lease (campaigns.py), one pool, so night and day together keep to the limit. rules.py reads it the
    same way, for the moment one run was started: `upto`, its rowid, leaves out runs started later in the same instant."""
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='experiments'").fetchone() or \
            "auto" not in {r["name"] for r in c.execute("PRAGMA table_info(experiments)")}:
        return 0
    night = " OR id IN (SELECT experiment FROM campaign_runs WHERE gpu=1)" if c.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_runs'").fetchone() else ""
    return sum(ran_minutes(r, at) for r in c.execute(
        "SELECT rowid, id, minutes, started, finished, decided FROM experiments WHERE thread=? AND preset=?"
        f" AND (auto IS NOT NULL{night}) AND decided>? AND decided<=?", (thread, GPU_PRESET, at - DAY, at))
        if r["id"] != skip and (upto is None or r["decided"] < at or r["rowid"] <= upto))


def forget(c, where: str, args: tuple) -> None:
    """Runs going back to wait (their machine went, or only the cloud can take them): what autopilot started them
    under no longer holds. Whoever starts them next decides again, and only autopilot's own count as its."""
    if "auto" in {r["name"] for r in c.execute("PRAGMA table_info(experiments)")}:
        c.execute(f"UPDATE experiments SET auto=NULL WHERE {where}", args)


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
        return self.check(c, lab, x, net)["why"]

    def check(self, c, lab, x, net: bool = False, lim: Optional[dict] = None) -> dict:
        """Why a proposed run waits for the head on autopilot, and what would start it:
        {why: the reason in the activity's words, or None when autopilot may start it now; say: the same for Needs you;
         fix: the limits to raise, just enough, when only autopilot's own limits stop it, else None}.
        A stop that no limit lifts (a person's run, a cap, another's machine, a missing key, an unlocked test) is named
        before any limit: raising a limit wouldn't start it. `lim`: the limits to judge by (the notebook's, else)."""
        from .modelcalls import lab_spent
        hub = self.hub
        lim = lim or limits(lab)
        stop = lambda why, say=None: {"why": why, "say": say or f"waits for {lab['head']}'s OK to run.", "fix": None}
        a = c.execute("SELECT role FROM agents WHERE handle=?", (x["proposed_by"],)).fetchone()
        if not a:
            return stop("the agent that proposed it was removed.")
        if a["role"] == "human":
            return stop("a person proposed it.")
        from .experiments import off_goal
        og = off_goal(x)
        if og:                                        # drift: no limit lifts it, its approver reviews it (Approve anyway)
            return stop(f"it's off-goal: it {og}.",
                        f"is off-goal: it {og}. It waits for {lab['head']}'s review.")
        if "paused" in lab.keys() and lab["paused"]:
            return stop("the notebook is paused.")
        from .experiments import twin_of
        twin = twin_of(c, x)
        if twin:
            return stop(f"its twin “{twin['title']}” ({twin['id']}) is still {twin['status']} with the same models for the same "
                        "work, and a second would pay twice.")
        t = c.execute("SELECT purpose FROM lab_tasks WHERE id=?", (x["task"],)).fetchone() if "task" in x.keys() and x["task"] else None
        if t and t["purpose"] == "night":
            return stop("it's tonight's work, and tonight's limits decide it.")
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='idea_drafts'").fetchone() and c.execute(
                "SELECT 1 FROM idea_drafts WHERE run=? AND status IN ('drafting','ready')", (x["id"],)).fetchone():
            return stop("its idea's test isn't locked yet: lock it and the run starts with it, so its numbers count.")
        past = []                                     # autopilot's own limits it's past: (limit, why, say, raised to)
        gpu = x["preset"] == GPU_PRESET
        wants_net = bool("network" in x.keys() and x["network"]) and not net
        online = net or lim["internet"]               # it may use the internet where it runs
        if wants_net and not lim["internet"]:
            past.append(("internet", "it needs the internet, and autopilot keeps runs offline.",
                         "needs the internet. Autopilot keeps runs offline.", True))
        if x["minutes"] > RUN_MAX_MAX:
            return stop(f"it asks for {hours(x['minutes'])}, longer than autopilot's longest run can be ({hours(RUN_MAX_MAX)}).")
        if x["minutes"] > lim["run_max"]:
            past.append(("run_max", f"it asks for {hours(x['minutes'])}, and autopilot starts runs up to {hours(lim['run_max'])}.",
                         f"asks for {hours(x['minutes'])}. Autopilot starts runs up to {hours(lim['run_max'])}.", int(x["minutes"])))
        if gpu:
            used = gpu_used(c, lab["thread"], hub.now(), skip=x["id"])
            if used + x["minutes"] > GPU_DAY_MAX:     # past what any setting allows: the head's own OK, no raise
                return stop(f"it needs {x['minutes']} GPU minutes on top of {used} used in the last 24 hours, more than autopilot's limit can be.")
            if used + x["minutes"] > lim["gpu_day"]:
                left = max(0, lim["gpu_day"] - used)
                past.append(("gpu_day", f"it needs {x['minutes']} GPU minutes, and {left} of its {lim['gpu_day']} a day are left.",
                             f"needs {x['minutes']} GPU minutes. Autopilot has {left} of its {lim['gpu_day']} a day left.", used + int(x["minutes"])))
        from .labs import machines_of
        pool = machines_of(lab)
        if not pool:
            return stop("the notebook has no machine yet.")
        if x["runner"] not in (None, "") and x["runner"] not in pool:
            return stop(f"it's for {x['runner']}, not one of the notebook's machines.")
        ex = hub.experiments
        runtime = self.target(c, lab, x, online)
        if not runtime:
            return stop("none of the notebook's machines can take it now.")
        if runtime != "cloud":
            if hub.person_of(c, runtime) != lab["head"]:
                return stop(f"{runtime} isn't {lab['head']}'s machine.")
            m = ex.machine(c, runtime)
            if gpu and not (m and m["gpus"]):
                return stop(f"it runs on a GPU, and {runtime} has none." + (" The notebook's cloud has one: name runner cloud."
                                                                             if "cloud" in pool and x["runner"] else ""))
            if not online and not ex.runner_sealed(c, runtime):
                past.append(("internet", f"{runtime} runs code without a container, so it couldn't be kept off the internet.",
                             f"would run on {runtime}, which can't keep a run offline. Autopilot keeps runs offline.", True))
        else:
            cloud = getattr(hub, "cloud", None)
            models = bool("models" in x.keys() and x["models"] and json.loads(x["models"]))
            if not (cloud and cloud.runs_ready(lab, models)):
                return stop("it calls AI models, which run only on Modal, and there's no Modal key in Keys." if models
                            else "the cloud has no key.")
            from .sandbox import spec_of
            if spec_of(lab)["provider"] == "hf" and not models and not online and not ("network" in x.keys() and x["network"]):
                past.append(("internet", "the notebook's cloud is Hugging Face, whose Jobs always have the internet.",
                             "would run on Hugging Face, whose Jobs always have the internet. Autopilot keeps runs offline.", True))
            held = c.execute("SELECT COALESCE(SUM(minutes), 0) FROM experiments WHERE thread=? AND runner='cloud' AND status='approved'"
                             " AND id!=?", (lab["thread"], x["id"])).fetchone()[0]
            if cloud.lab_left(c, lab) - held * 60 < x["minutes"] * 60:
                return stop(f"it could run past the notebook's {lab['cloud_limit']} cloud minutes.")
        models = json.loads(x["models"] or "[]") if "models" in x.keys() and x["models"] else []
        if models:
            cap = x["model_cap"] or 0
            if lab_spent(c, lab["id"]) + cap > (lab["budget"] or 0):
                return stop(f"its ${cap:.2f} model cap could go past the notebook's ${lab['budget']:.2f} budget.")
            try:
                ex.models_ready(c, lab, models)
            except Exception as e:
                return stop(str(e).rstrip(".") + ".")
        if not past:
            return {"why": None, "say": None, "fix": None}
        fix = {}
        for k, _, _, to in past:
            fix[k] = max(fix.get(k, to), to) if k != "internet" else True
        after = self.check(c, lab, x, net, {**lim, **fix})
        if after["why"]:                              # raised, it would still wait: that is what stops it, and no tap would start it
            return {**after, "fix": None}
        seen, says = set(), []                        # each limit it's past, named once
        for k, _, say, _ in past:
            if k not in seen:
                seen.add(k)
                says.append(say if not says else "It also " + say)
        return {"why": past[0][1], "say": " ".join(says), "fix": fix}

    def target(self, c, lab, x, online: bool = False) -> Optional[str]:
        """The machine autopilot starts it on: the one it names; the cloud for a run that asks for the internet (only a
        fresh cloud machine is let online) or calls models; else the free one among the notebook's machines
        (experiments.place), sealed unless runs may use the internet; a GPU run the cloud, when no computer of the
        notebook's has a GPU free."""
        from .labs import machines_of
        pool = machines_of(lab)                     # none free: the default, so what stops it is said by name
        models = "models" in x.keys() and bool(json.loads(x["models"] or "[]"))
        if models and not x["runner"]:               # only the cloud has the keys: never another machine, so what stops it is the cloud's
            return "cloud"
        if online and "network" in x.keys() and x["network"] and "cloud" in pool and x["runner"] in (None, "", "cloud"):
            return "cloud"
        got = x["runner"] or self.hub.experiments.place(c, lab, x, sealed=not online)
        if got:
            return got
        if x["preset"] == GPU_PRESET and "cloud" in pool:
            return "cloud"
        return pool[0] if pool else None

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
            net = self.net_of(c, lab, x)
            if not on(lab) and not net:
                return False
            lim = limits(lab)
            why = self.check(c, lab, x, net, lim)["why"]
            if why:
                if c.execute("SELECT 1 FROM agents WHERE handle=? AND role!='human'", (x["proposed_by"],)).fetchone():
                    said = f"Autopilot left “{x['title']}” for {lab['head']}: {why}"
                    last = c.execute("SELECT text FROM lab_events WHERE lab=? AND ref=? AND text LIKE 'Autopilot left %' ORDER BY id DESC LIMIT 1",
                                     (lab["id"], eid)).fetchone()
                    if not last or last["text"] != said:      # said once: looked at again, the same reason isn't said again
                        hub.labs.event(c, lab, "run", said, ref=eid)
                return False
            online = net or lim["internet"]
            runner = self.target(c, lab, x, online)
            sealed = not online or (runner != "cloud" and not ("network" in x.keys() and x["network"])
                                    and hub.experiments.runner_sealed(c, runner))
            now = hub.now()
            c.execute("UPDATE experiments SET status='approved', runner=?, approved_by=?, decided=?, updated=?, sealed_only=?"
                      " WHERE id=? AND status='proposed'", (runner, lab["head"], now, now, 1 if sealed else 0, eid))
            if on(lab):                               # started under autopilot's limits: what it counts against
                c.execute("UPDATE experiments SET auto=? WHERE id=?", (json.dumps({**lim, "grant": bool(net)}), eid))
            if net:                                   # once: the next run that wants the internet asks again
                c.execute("UPDATE lab_tasks SET net_ok=0 WHERE id=?", (x["task"],))
            gpu = x["preset"] == GPU_PRESET
            if net:
                said = f"Started “{x['title']}” with internet, up to {x['minutes']} min, on {runner}: {lab['head']} let task {x['task']} download."
            else:
                said = (f"Ran on autopilot: “{x['title']}”, up to {x['minutes']} min" + (" on a GPU" if gpu else "")
                        + (", no internet" if sealed else ", with internet") + f", on {runner}.")
                if gpu:
                    said += f" {gpu_used(c, lab['thread'], now)} of {lim['gpu_day']} GPU minutes used in the last 24 hours."
            hub.labs.event(c, lab, "run", said, ref=eid)
            hub.lab_changed(c, lab["thread"])
            return runner == "cloud"
        if c is not None:
            return go(c)
        with hub.store.tx() as c_:
            return go(c_)

    def net_of(self, c, lab, x) -> bool:
        """Does this run go online on the head's "Let it download": only in a fresh cloud machine (_take, the raise
        button and the Needs-you row all ask this one question)."""
        from .labs import has_cloud
        return bool(self.net_grant(c, x) and has_cloud(lab) and x["runner"] in (None, "", "cloud"))

    def waiting(self, lab_id: str) -> None:
        """Look again at every run waiting in the notebook (autopilot just went on, or a limit was raised): what fits goes."""
        with self.hub.store.ro() as c:
            lab = c.execute("SELECT * FROM labs WHERE id=?", (lab_id,)).fetchone()
            if not on(lab):
                return
            ids = [r["id"] for r in c.execute("SELECT id FROM experiments WHERE thread=? AND status='proposed' ORDER BY created",
                                              (lab["thread"],))]
        for eid in ids:
            self.on_proposed(eid)

    # ------------------------------------------------------------ the one tap past a limit
    def raise_for(self, me: dict, lab_id: str, run: str, was: dict, to: dict) -> dict:
        """The head's one tap on a run waiting past autopilot's limits: the limits it named are raised to exactly what the
        button said (never lowered), and the run starts. Only while the limits are still what the button saw and the run
        still needs exactly that: a button from before changes nothing and says to look again. A run that fits by now
        (GPU minutes came free) just starts, and nothing is raised."""
        hub = self.hub
        with hub.store.tx() as c:
            lab = hub.labs.find(c, me["handle"], lab_id)
            if lab["head"] != me["handle"]:
                raise ValueError(f"Only the notebook's head ({lab['head']}) changes autopilot's limits.")
            if not on(lab):
                raise ValueError("Autopilot is off here now, so the run waits for your OK. Nothing was raised.")
            x = c.execute("SELECT * FROM experiments WHERE id=? AND thread=?", (run, lab["thread"])).fetchone()
            if not x or x["status"] != "proposed":
                raise ValueError("That run isn't waiting any more. Nothing was raised.")
            lim = limits(lab)
            got = self.check(c, lab, x, self.net_of(c, lab, x), lim)
            new, said = lim, None
            if got["fix"] or got["why"]:
                if any(k not in lim or lim[k] != v for k, v in (was or {}).items()):
                    raise ValueError("Autopilot's limits changed since this button was shown. Nothing was raised: look again.")
                if not got["fix"]:
                    raise ValueError("It doesn't wait on autopilot's limits now: " + got["why"])
                if got["fix"] != to:
                    raise ValueError(f"It needs another raise now ({label_of(got['fix'])}). Nothing was raised: look again.")
                new = {**lim, **{k: (max(lim[k], v) if k != "internet" else True) for k, v in got["fix"].items()}}
                c.execute("UPDATE labs SET ap_gpu_day=?, ap_run_max=?, ap_internet=?, updated=? WHERE id=?",
                          (new["gpu_day"], new["run_max"], int(new["internet"]), hub.now(), lab["id"]))
                words = [f"GPU minutes to {new['gpu_day']} a day" if "gpu_day" in got["fix"] else None,
                         f"longest run to {hours(new['run_max'])}" if "run_max" in got["fix"] else None]
                words = [w for w in words if w]
                net_only = not words
                ev = (f"{me['handle']} let autopilot's runs use the internet" if net_only else
                      f"{me['handle']} raised autopilot's " + " and ".join(words)
                      + (", and let its runs use the internet" if got["fix"].get("internet") else ""))
                hub.labs.event(c, lab, "settings", f"{ev}, so “{x['title']}” could start.", by=me["handle"], ref=run)
                now_words = [f"GPU minutes are {new['gpu_day']} a day" if "gpu_day" in got["fix"] else None,
                             f"runs may take up to {hours(new['run_max'])}" if "run_max" in got["fix"] else None,
                             "runs may use the internet" if got["fix"].get("internet") else None]
                said = " and ".join(w for w in now_words if w)
                said = said[0].upper() + said[1:]
            cloud_run = self._take(run, c)
            st = c.execute("SELECT status, runner FROM experiments WHERE id=?", (run,)).fetchone()
            hub.lab_changed(c, lab["thread"])
        if cloud_run:
            go = getattr(hub.experiments.hub, "on_cloud_run", None)
            if go:
                go(run)
        if said:
            self.waiting(lab_id)                      # what else now fits goes too
        started = st["status"] != "proposed"
        # its first sentence is the word the row leaves behind in Needs you (app.js leaveDone)
        head = ("Raised, it runs" if started else "Raised, it still waits") if said else ("It fits now, it runs" if started else "It still waits")
        then = f"“{x['title']}” started on {st['runner']}" if started else f"“{x['title']}” waits for something else: look again"
        return {"limits": new, "run": run, "started": started, "raised": bool(said),
                "said": f"{head}. " + (f"{said}. " if said else "") + then}

    def set_limits(self, c, me: dict, lab, gpu_day: Optional[int] = None, run_max: Optional[int] = None,
                   internet: Optional[bool] = None) -> bool:
        """The head sets autopilot's limits (in the notebook's settings, labs.edit). True when any went up, so waiting runs
        are looked at again. Said in the activity."""
        lim = limits(lab)
        new = {"gpu_day": lim["gpu_day"] if gpu_day is None else int(gpu_day),
               "run_max": lim["run_max"] if run_max is None else int(run_max),
               "internet": lim["internet"] if internet is None else bool(internet)}
        if new == lim:
            return False
        c.execute("UPDATE labs SET ap_gpu_day=?, ap_run_max=?, ap_internet=? WHERE id=?",
                  (new["gpu_day"], new["run_max"], int(new["internet"]), lab["id"]))
        self.hub.labs.event(c, lab, "settings", f"{me['handle']} set autopilot's limits: {limits_words(new)}.", by=me["handle"])
        self.hub.lab_changed(c, lab["thread"])        # every open view of the notebook shows the new limits
        return new["gpu_day"] > lim["gpu_day"] or new["run_max"] > lim["run_max"] or (new["internet"] and not lim["internet"])

    # ------------------------------------------------------------ turning it on
    def settle(self, lab_id: str) -> None:
        """Autopilot just went on: what already waits and fits goes now. Runs agents proposed, then model proposals."""
        hub = self.hub
        with hub.store.ro() as c:
            lab = c.execute("SELECT * FROM labs WHERE id=?", (lab_id,)).fetchone()
            if not on(lab):
                return
        self.waiting(lab_id)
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
