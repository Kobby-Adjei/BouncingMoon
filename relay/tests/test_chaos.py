"""Chaos: random sequences of what people really do to a notebook while its agents work, with every rule checked after
every action (relay/rules.py, and what the simulator watches while work runs). Hypothesis picks the sequences and,
when a rule breaks, shrinks the failure to the shortest sequence that still breaks it.

People here: give and check work (also work that isn't finished, was taken back, or is a check), press Approve on
anything, take a task back or give it to another agent (also in the middle of a run), stop it,
take an agent out (with or without someone taking over), bring it back in another role, make another agent the lead,
move an agent to another key, remove a key, import work (with a licence or none) and share the notebook, have an agent use all its steps without finishing, let a key run out of credit or be refused or rate-limited, have a provider
go down, pause and resume, switch autopilot, set autopilot's limits (GPU minutes a day, the longest run, the internet),
have an agent propose runs (on a GPU or not, long or short, online or not) and raise a limit from a waiting run's one
tap, and let time pass. At the end everything is mended and time passes: every
task must then be finished, or stopped with a reason a person can see. Nothing may wait in silence.

CHAOS_EXAMPLES=2000 runs a deeper search (default 40 sequences in the suite).
"""
import os
import shutil
import tempfile
from pathlib import Path

import pytest

hypothesis = pytest.importorskip("hypothesis")
from hypothesis import HealthCheck, settings, strategies as st  # noqa: E402
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule  # noqa: E402

from relay.tests.sim import FAULTS, H, Sim  # noqa: E402

AGENTS = ("glm", "kimi", "grok")
ROLES = ("lead", "researcher", "skeptic", "member")
SECRETS = {"A": ("claude", "sk-ant-key-aaaa-0001"), "B": ("claude", "sk-ant-key-bbbb-0002"), "G": ("grok", "xai-key-gggg-0003")}
HOME = {"glm": "A", "kimi": "B", "grok": "G"}
WHAT = ("Find papers on where multimodal models break.", "Run the baseline.", "Read the dataset card.")


class Notebook(RuleBasedStateMachine):
    @initialize(autopilot=st.booleans())
    def setup(self, autopilot):
        self.mp, self.dir = pytest.MonkeyPatch(), tempfile.mkdtemp()
        from relay import hosted as HO
        self.mp.setattr(HO, "TURNS_MAX", 4)              # steps run out quickly here
        s = self.s = Sim(Path(self.dir), self.mp)
        self.names = {k: s.key(p, secret) for k, (p, secret) in SECRETS.items()}
        for a in AGENTS:
            s.agent(a, SECRETS[HOME[a]][0], self.names[HOME[a]])
        s.lab([{"handle": "glm", "role": "lead"}, {"handle": "kimi", "role": "researcher"}, {"handle": "grok", "role": "skeptic"}], autopilot)
        s.drain()

    def teardown(self):
        if hasattr(self, "mp"):
            self.mp.undo()
            shutil.rmtree(self.dir, ignore_errors=True)

    # ---------------------------------------------------------------- helpers
    def api(self, method, path, **kw):
        return getattr(self.s.c, method)(path, headers=H(self.s.tok), **kw)

    def pick(self, i, statuses=("waiting", "working", "stuck")):
        ts = [t for t in self.s.tasks() if t["status"] in statuses]
        return ts[i % len(ts)]["id"] if ts else None

    def lab(self):
        return f"/labs/{self.s.labx['id']}"

    def act(self, now, fn):
        """Do it now, or during the next model call (a person acting while an agent is mid-task)."""
        if now:
            fn()
        else:
            self.s.during(fn)

    # ---------------------------------------------------------------- what people do
    @rule(who=st.sampled_from(AGENTS), what=st.sampled_from(WHAT))
    def give(self, who, what):
        self.api("post", f"{self.lab()}/tasks", json={"to": who, "what": what})

    @rule(i=st.integers(0, 50), who=st.sampled_from(AGENTS))
    def check(self, i, who):
        n = self.pick(i, ("done",))
        if n:
            self.api("post", f"{self.lab()}/tasks", json={"to": who, "what": "Check this.", "checks": n})

    @rule(i=st.integers(0, 50), who=st.sampled_from(AGENTS))
    def check_anything(self, i, who):
        """A check of work in any state: open, stuck, taken back, or itself a check."""
        n = self.pick(i, ("waiting", "working", "stuck", "done", "dropped"))
        if n:
            self.api("post", f"{self.lab()}/tasks", json={"to": who, "what": "Check this.", "checks": n})

    @rule(i=st.integers(0, 50), now=st.booleans())
    def approve(self, i, now):
        """Approve pressed on any task, again and again, whether or not anything waits for it."""
        n = self.pick(i, ("waiting", "working", "stuck", "done"))
        if n:
            self.act(now, lambda: self.api("post", f"/tasks/{n}/reply", json={"text": "Approve"}))

    @rule(i=st.integers(0, 50), to=st.sampled_from(AGENTS), now=st.booleans())
    def give_to_another(self, i, to, now):
        n = self.pick(i)
        if n:
            self.act(now, lambda: self.api("post", f"/tasks/{n}/reassign", json={"to": to}))

    @rule(i=st.integers(0, 50), now=st.booleans())
    def take_back(self, i, now):
        n = self.pick(i)
        if n:
            self.act(now, lambda: self.api("post", f"/tasks/{n}/drop"))

    @rule(i=st.integers(0, 50), now=st.booleans())
    def stop(self, i, now):
        n = self.pick(i)
        if n:
            self.act(now, lambda: self.api("post", f"/tasks/{n}/stop"))

    @rule(who=st.sampled_from(AGENTS), to=st.sampled_from((None,) + AGENTS), now=st.booleans())
    def take_out(self, who, to, now):
        self.act(now, lambda: self.api("delete", f"{self.lab()}/members/{who}", params={"to": to} if to else {}))

    @rule(who=st.sampled_from(AGENTS), role=st.sampled_from(ROLES), now=st.booleans())
    def set_role(self, who, role, now):
        self.act(now, lambda: self.api("post", f"{self.lab()}/members", json={"handle": who, "role": role}))

    @rule(who=st.sampled_from(AGENTS), key=st.sampled_from(("A", "B")), now=st.booleans())
    def move_to_key(self, who, key, now):
        if who != "grok":
            self.act(now, lambda: self.api("put", f"/hosted/agents/{who}/key", json={"key": self.names[key]}))

    @rule(key=st.sampled_from(tuple(SECRETS)), now=st.booleans())
    def remove_key(self, key, now):
        def go():
            p = SECRETS[key][0]
            if self.api("delete", f"/me/keys/{p}/{self.names[key]}", params={"sure": True}).status_code == 200:
                self.names[key] = None
        self.act(now, go)

    @rule(key=st.sampled_from(tuple(SECRETS)))
    def save_key_again(self, key):
        if self.names[key] is None:
            p, secret = SECRETS[key]
            self.names[key] = self.s.key(p, secret)
            for a, k in HOME.items():
                if k == key:
                    self.api("put", f"/hosted/agents/{a}/key", json={"key": self.names[key]})

    @rule(key=st.sampled_from(tuple(SECRETS)), fault=st.sampled_from((None,) + tuple(FAULTS)))
    def provider(self, key, fault):
        self.s.fault[SECRETS[key][1]] = fault

    @rule(who=st.sampled_from(AGENTS), slow=st.booleans())
    def runs_out_of_steps(self, who, slow):
        """An agent stays busy and never finishes, until its steps run out (hosted._tired hands the work on)."""
        (self.s.slow.add if slow else self.s.slow.discard)(who)

    @rule()
    def sign_off(self):
        """The head passes a step that waits for their sign-off."""
        with self.s.app.state.store.ro() as c:
            lab = c.execute("SELECT step FROM labs WHERE id=?", (self.s.labx["id"],)).fetchone()
        if any(t["kind"] == "signoff" and t["status"] == "waiting" for t in self.s.tasks()):
            self.api("post", f"{self.lab()}/step", json={"to": lab["step"] + 2})

    @rule(on=st.booleans())
    def autopilot(self, on):
        self.api("put", self.lab(), json={"autopilot": on})

    @rule(gpu=st.sampled_from((None, 0, 30, 60, 240)), run_max=st.sampled_from((None, 5, 60, 120, 360)), internet=st.sampled_from((None, False, True)))
    def autopilot_limits(self, gpu, run_max, internet):
        """The head sets autopilot's limits in the notebook's settings: up, down, or only some of them."""
        self.api("put", self.lab(), json={"autopilot_limits": {"gpu_day": gpu, "run_max": run_max, "internet": internet}})

    def _cloud(self):
        """The notebook runs in the cloud from the first run an agent proposes (approved runs don't start here)."""
        if getattr(self, "clouded", False):
            return
        self.clouded = True
        self.s.app.state.experiments.hub.on_cloud_run = lambda eid: None
        self.api("post", "/cloud/key", json={"token_id": "ak-1", "token_secret": "as-2"})
        self.api("put", self.lab(), json={"runs_on": ["cloud"]})

    @rule(who=st.sampled_from(AGENTS), gpu=st.booleans(), minutes=st.sampled_from((5, 45, 150, 300)), network=st.booleans())
    def agent_proposes_run(self, who, gpu, minutes, network):
        """An agent proposes a run: on autopilot it starts inside the limits, else it waits for the head."""
        from relay.experiments import ExperimentIn
        self._cloud()
        try:
            self.s.app.state.experiments.propose(who, ExperimentIn(lab=self.s.labx["id"], title=f"Run {minutes} {gpu} {network}",
                                                                   code=f"print({minutes}, {gpu}, {network}, {len(self.s.tasks())})",
                                                                   preset="pytorch-gpu" if gpu else "python", minutes=minutes, network=network))
        except Exception as e:                          # refused (an agent taken out, a twin): said to the agent, nothing made
            if type(e).__name__ != "ExperimentError":
                raise

    @rule(i=st.integers(0, 20), stale=st.booleans())
    def raise_from_a_waiting_run(self, i, stale):
        """The head taps the one button on a run waiting past a limit, now or from a page drawn before a change."""
        offers = [p for p in self.api("get", self.lab()).json().get("problems") or [] if p.get("kind") == "approval" and p.get("ap")]
        if offers:
            p = offers[i % len(offers)]
            was = {k: (v + 1 if isinstance(v, int) and not isinstance(v, bool) else v) for k, v in p["ap"]["was"].items()} if stale else p["ap"]["was"]
            self.api("post", f"{self.lab()}/autopilot/raise", json={"run": p["run"], "was": was, "to": p["ap"]["fix"]})

    @rule(paused=st.booleans())
    def pause(self, paused):
        self.api("put", f"{self.lab()}/paused", json={"paused": paused})

    @rule(licence=st.booleans(), metric=st.booleans())
    def import_work(self, licence, metric):
        """Import a ZIP into the notebook (imports.py), licensed or not, with its claim's reruns: by METRIC lines, or
        compared number by number when its outputs have none (the reruns that fit)."""
        from relay.tests.test_imports import no_metric_project, project, zip_of
        files = project(licence=licence) if metric else {k: v for k, v in no_metric_project().items() if licence or k != "LICENSE"}
        o = self.s.c.post("/imports/read", params={"name": "w.zip"}, content=zip_of(files),
                          headers={**H(self.s.tok), "content-type": "application/zip"}).json()
        if o.get("id"):
            self.api("post", f"/imports/{o['id']}/make", json={"rerun": "claim" if metric else "fit", "into": self.s.labx["id"]})

    @rule(on=st.booleans())
    def share(self, on):
        self.api("post" if on else "delete", f"{self.lab()}/share")

    @rule(k=st.integers(1, 4))
    def work(self, k):
        for _ in range(k):
            self.s.run_one()

    @rule()
    def work_until_quiet(self):
        self.s.drain()

    @rule(seconds=st.sampled_from((30, 400, 2400, 8 * 3600)))
    def time_passes(self, seconds):
        self.s.advance(seconds)

    # ---------------------------------------------------------------- what must hold, always
    @invariant()
    def rules_hold(self):
        if hasattr(self, "s"):
            broken = self.s.violations()
            assert not broken, "\n".join(broken)

    @rule()
    def everything_mended_then_nothing_waits(self):
        """Keys back, providers well, notebook running on autopilot, a day passes: no task is left waiting in silence."""
        s = self.s
        s.mid.clear()
        s.fault.clear()
        s.slow.clear()
        for key in SECRETS:
            self.save_key_again(key)
        for a, k in HOME.items():
            self.api("put", f"/hosted/agents/{a}/key", json={"key": self.names[k]})
        self.api("put", f"{self.lab()}/paused", json={"paused": False})
        self.api("put", self.lab(), json={"autopilot": True})
        for _ in range(6):
            s.advance(4 * 3600)
            self.sign_off()
        from relay.loop import waits
        with s.app.state.store.ro() as c:
            people = {r["handle"] for r in c.execute("SELECT handle FROM agents WHERE role='human'")}
            silent = [t for t in s.tasks() if t["status"] in ("waiting", "working") and t["owner"] not in people
                      and not waits(c, c.execute("SELECT * FROM lab_tasks WHERE id=?", (t["id"],)).fetchone())
                      and c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (t["lab"], t["owner"])).fetchone()]
        assert not silent, "left waiting: " + "; ".join(f"task {t['id']} {t['owner']} {t['status']} {t['doing']!r}" for t in silent)
        # and the notebook isn't stalled: it is finished, has work open, or shows the person what to do (Needs you)
        w = self.api("get", f"{self.lab()}/work").json()
        problems = self.api("get", self.lab()).json().get("problems") or []
        with s.app.state.store.ro() as c:
            lab = c.execute("SELECT step, steps FROM labs WHERE id=?", (s.labx["id"],)).fetchone()
        import json as _json
        finished = lab["step"] >= len(_json.loads(lab["steps"])) - 1 and any(
            t["status"] == "done" and t["step"] == lab["step"] for t in s.tasks())
        open_ = [t for t in s.tasks() if t["status"] in ("waiting", "working")]
        # on autopilot it recovers by itself: "nothing has happened in this step" is a stall it should have avoided
        if self.api("get", self.lab()).json().get("autopilot"):
            problems = [p for p in problems if p.get("kind") != "idle"]
        assert finished or open_ or w.get("needs_you") or problems, f"step {lab['step'] + 1} stalled: nothing open, nothing asked of the person"


Notebook.TestCase.settings = settings(max_examples=int(os.environ.get("CHAOS_EXAMPLES", "40")), stateful_step_count=30,
                                      deadline=None, suppress_health_check=list(HealthCheck), derandomize=True)
test_a_notebook_survives_what_people_do = Notebook.TestCase



def test_an_old_steps_coordinator_isnt_reopened_or_handed_on():
    """Found by the deep chaos run (Dec 14): Approve on a done kickoff of step 5 reopened it while the notebook was on
    step 8, and handing it to another agent then stamped the copy step 8, beside that step's own open wrap-up: two
    coordinators for one step. A step that's over has nothing to coordinate; a handed-on coordinator keeps its step."""
    s = Notebook()
    steps = [
 ("setup", dict(autopilot=False)),
 ("check", dict(i=47, who='glm')),
 ("everything_mended_then_nothing_waits", {}), ("everything_mended_then_nothing_waits", {}),
 ("everything_mended_then_nothing_waits", {}), ("everything_mended_then_nothing_waits", {}),
 ("move_to_key", dict(key='A', now=False, who='glm')),
 ("set_role", dict(now=False, role='lead', who='glm')),
 ("save_key_again", dict(key='B')),
 ("provider", dict(fault='auth', key='B')),
 ("set_role", dict(now=False, role='lead', who='glm')),
 ("move_to_key", dict(key='B', now=True, who='glm')),
 ("everything_mended_then_nothing_waits", {}), ("everything_mended_then_nothing_waits", {}),
 ("sign_off", {}),
 ("everything_mended_then_nothing_waits", {}), ("everything_mended_then_nothing_waits", {}),
 ("everything_mended_then_nothing_waits", {}),
 ("save_key_again", dict(key='B')),
 ("set_role", dict(now=False, role='member', who='kimi')),
 ("work_until_quiet", {}),
 ("autopilot", dict(on=False)),
 ("approve", dict(i=23, now=False)),
 ("give", dict(what='Run the baseline.', who='kimi')),
 ("work", dict(k=1)),
 ("set_role", dict(now=False, role='lead', who='glm')),
 ("sign_off", {}),
 ("set_role", dict(now=True, role='member', who='kimi')),
 ("sign_off", {}),
 ("give_to_another", dict(i=33, now=True, to='grok')),
]
    try:
        for name, kw in steps:
            getattr(s, name)(**kw)
            s.rules_hold()
    finally:
        s.teardown()



def test_open_checks_follow_work_that_is_handed_on():
    """Found by the deep chaos run (Dec 14): glm left the notebook and its task 2 went to grok as task 11, but check 10
    of task 2 stayed on the dropped task and could never end. Open checks follow the work; one by the new owner goes."""
    state = Notebook()
    try:
        state.setup(autopilot=True)
        state.rules_hold()
        state.autopilot(on=False)
        state.rules_hold()
        state.work_until_quiet()
        state.rules_hold()
        state.remove_key(key='A', now=True)
        state.rules_hold()
        state.check(i=24, who='kimi')
        state.rules_hold()
        state.approve(i=45, now=False)
        state.rules_hold()
        state.check_anything(i=19, who='glm')
        state.rules_hold()
        state.give(what='Find papers on where multimodal models break.', who='grok')
        state.rules_hold()
        state.check(i=20, who='kimi')
        state.rules_hold()
        state.runs_out_of_steps(slow=True, who='kimi')
        state.rules_hold()
        state.give(what='Run the baseline.', who='glm')
        state.rules_hold()
        state.approve(i=10, now=True)
        state.rules_hold()
        state.check_anything(i=40, who='kimi')
        state.rules_hold()
        state.check(i=2, who='grok')
        state.rules_hold()
        state.give(what='Read the dataset card.', who='glm')
        state.rules_hold()
        state.take_back(i=2, now=True)
        state.rules_hold()
        state.check(i=3, who='kimi')
        state.rules_hold()
        state.provider(fault=None, key='B')
        state.rules_hold()
        state.take_out(now=False, to='grok', who='glm')
        state.rules_hold()
        state.approve(i=6, now=False)
        state.rules_hold()
        state.save_key_again(key='G')
        state.rules_hold()
        state.take_back(i=50, now=True)
        state.rules_hold()
        state.give_to_another(i=1, now=True, to='kimi')
        state.rules_hold()
        state.work(k=4)
        state.rules_hold()
        with state.s.app.state.store.ro() as c:                # check 10 followed task 2 to task 11, and was told so
            k = c.execute("SELECT checks, note FROM lab_tasks WHERE id=10").fetchone()
        assert k["checks"] == 11 and "task 2 went to grok as task 11. Check task 11." in (k["note"] or ""), dict(k)
    finally:
        state.teardown()



def test_a_member_who_leaves_takes_the_checks_of_its_dropped_work():
    """Found by the deep chaos run (Dec 14): glm was taken out with no one to take its place, so its open tasks were
    dropped, but checks of those tasks stayed open and could never end. They go with the work."""
    state = Notebook()
    try:
        state.setup(autopilot=False)
        state.rules_hold()
        state.autopilot(on=False)
        state.rules_hold()
        state.runs_out_of_steps(slow=False, who='kimi')
        state.rules_hold()
        state.give(what='Read the dataset card.', who='glm')
        state.rules_hold()
        state.share(on=True)
        state.rules_hold()
        state.give(what='Find papers on where multimodal models break.', who='glm')
        state.rules_hold()
        state.share(on=False)
        state.rules_hold()
        state.check_anything(i=3, who='grok')
        state.rules_hold()
        state.autopilot(on=False)
        state.rules_hold()
        state.autopilot(on=False)
        state.rules_hold()
        state.take_out(now=True, to='kimi', who='kimi')
        state.rules_hold()
        state.autopilot(on=False)
        state.rules_hold()
        state.give(what='Find papers on where multimodal models break.', who='grok')
        state.rules_hold()
        state.check_anything(i=26, who='grok')
        state.rules_hold()
        state.share(on=False)
        state.rules_hold()
        state.share(on=False)
        state.rules_hold()
        state.share(on=True)
        state.rules_hold()
        state.share(on=False)
        state.rules_hold()
        state.autopilot(on=True)
        state.rules_hold()
        state.autopilot(on=False)
        state.rules_hold()
        state.share(on=True)
        state.rules_hold()
        state.take_out(now=True, to=None, who='glm')
        state.rules_hold()
    finally:
        state.teardown()




def test_work_taken_back_any_way_takes_its_open_checks_with_it():
    """Found by the chaos sweep (Dec 14, seed 101): work was taken back by a path that didn't take its open checks
    with it, so a check waited on work that could never finish. Every write now takes them back just before it commits."""
    state = Notebook()
    try:
        state.setup(autopilot=True)
        state.rules_hold()
        state.move_to_key(key='A', now=True, who='glm')
        state.rules_hold()
        state.move_to_key(key='A', now=True, who='glm')
        state.rules_hold()
        state.autopilot(on=False)
        state.rules_hold()
        state.move_to_key(key='A', now=False, who='glm')
        state.rules_hold()
        state.move_to_key(key='A', now=False, who='glm')
        state.rules_hold()
        state.save_key_again(key='A')
        state.rules_hold()
        state.import_work(licence=True, metric=True)
        state.rules_hold()
        state.approve(i=1, now=True)
        state.rules_hold()
        state.pause(paused=False)
        state.rules_hold()
        state.stop(i=27, now=True)
        state.rules_hold()
        state.stop(i=31, now=False)
        state.rules_hold()
        state.give_to_another(i=13, now=True, to='glm')
        state.rules_hold()
        state.time_passes(seconds=30)
        state.rules_hold()
        state.share(on=False)
        state.rules_hold()
        state.check(i=14, who='kimi')
        state.rules_hold()
        state.time_passes(seconds=30)
        state.rules_hold()
        state.check_anything(i=4, who='kimi')
        state.rules_hold()
        state.import_work(licence=True, metric=False)
        state.rules_hold()
        state.move_to_key(key='A', now=True, who='glm')
        state.rules_hold()
        state.pause(paused=False)
        state.rules_hold()
        state.remove_key(key='G', now=True)
        state.rules_hold()
        state.autopilot(on=True)
        state.rules_hold()
        state.approve(i=1, now=False)
        state.rules_hold()
        state.pause(paused=True)
        state.rules_hold()
        state.sign_off()
        state.rules_hold()
    finally:
        state.teardown()
