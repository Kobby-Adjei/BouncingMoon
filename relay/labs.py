"""Labs: people and their agents from different companies doing research together.

A lab is a research question, its members (people and agents, each with a role and what they are working on
now), and a method: the steps the research follows, its rules, and the steps that need a person's sign-off.
Agents move the lab along; they can never move it past a sign-off step. A lab also keeps its files (documents
people add, what agents write, datasets, run outputs) and its activity: one line for everything that happened
in it. Its tasks are in tasks.py, its hypotheses in hypotheses.py, its runs in experiments.py. See docs/lab.md.

`labs.thread` is the lab's number: a short handle for it beside its id (experiments are filed under it). On a
hub from before, it is the number of the conversation the lab once had.
"""
from __future__ import annotations

import json
import os
import re
import threading
import uuid
from pathlib import Path
from typing import Annotated, Optional

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from . import providers
from .keys import KEYS

# A person acting through their own Claude or another app (person_mcp.py): `person` is set on the thread doing the act, and
# each activity line written by them meanwhile ends in `words` (VIA_WORDS for a pasted key; " (via ChatGPT)" and so on for
# an app connected with Allow), so the notebook's history says how it was done.
VIA = threading.local()
VIA_WORDS = " (via Claude)"


def via_words() -> str:
    return getattr(VIA, "words", None) or VIA_WORDS

ARTIFACTS_SKILL = Path(__file__).with_name("skills") / "artifacts" / "SKILL.md"
ARTIFACTS = ARTIFACTS_SKILL.read_text(encoding="utf-8").split("---", 2)[2].strip()

SCHEMA = """
-- a signed-in person who isn't in a notebook asks its head to let them in (the head sees it in Next step)
CREATE TABLE IF NOT EXISTS lab_join_asks(lab TEXT NOT NULL, handle TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY(lab, handle));
-- the head said no: the same person can't ask that notebook again for a day (JOIN_DECLINE_HOURS)
CREATE TABLE IF NOT EXISTS lab_join_declines(lab TEXT NOT NULL, handle TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY(lab, handle));
-- a person in a notebook offers it their own compute: a runner of theirs (its handle) or their Modal cloud ("cloud:<person>").
-- The head accepts (accepted set) or declines (the row goes), and the person takes it back whenever they like. An accepted
-- machine runs only the runs the head sends to it, and its person pays for them.
CREATE TABLE IF NOT EXISTS lab_machines(lab TEXT NOT NULL, machine TEXT NOT NULL, by TEXT NOT NULL, at REAL NOT NULL,
  accepted REAL, PRIMARY KEY(lab, machine));
CREATE TABLE IF NOT EXISTS labs(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, question TEXT NOT NULL DEFAULT '', thread INTEGER NOT NULL UNIQUE,
  head TEXT NOT NULL, method_name TEXT NOT NULL, steps TEXT NOT NULL, rules TEXT NOT NULL DEFAULT '[]',
  step INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, updated REAL NOT NULL,
  stance TEXT NOT NULL DEFAULT '', would_change TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS lab_members(
  lab TEXT NOT NULL, handle TEXT NOT NULL, role TEXT NOT NULL, task TEXT, task_time REAL, joined REAL NOT NULL,
  PRIMARY KEY(lab, handle));
CREATE INDEX IF NOT EXISTS lab_members_by_handle ON lab_members(handle);
CREATE TABLE IF NOT EXISTS methods(
  id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL, steps TEXT NOT NULL, rules TEXT NOT NULL DEFAULT '[]',
  created REAL NOT NULL, updated REAL NOT NULL);
-- the lab's activity: who did what, when (a member joined, the lab moved on, a task was given or finished, a run
-- was approved or ended, a night's summary). Hypotheses' own moves are kept in hypothesis_events (record.py).
CREATE TABLE IF NOT EXISTS lab_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, lab TEXT NOT NULL, at REAL NOT NULL, by TEXT, kind TEXT NOT NULL,
  text TEXT NOT NULL, ref TEXT);
CREATE INDEX IF NOT EXISTS lab_events_by_lab ON lab_events(lab, id);
-- the lab's files: which stored files (files.py) are in which lab, who added each, and the task or run it came from
CREATE TABLE IF NOT EXISTS lab_files(
  id INTEGER PRIMARY KEY AUTOINCREMENT, lab TEXT NOT NULL, file TEXT NOT NULL, by TEXT NOT NULL, at REAL NOT NULL,
  task INTEGER, run TEXT);
CREATE INDEX IF NOT EXISTS lab_files_by_lab ON lab_files(lab, at);
CREATE INDEX IF NOT EXISTS lab_files_by_file ON lab_files(file);
-- a task's files: a notebook read asks for each task's (a big notebook has hundreds of tasks and thousands of files)
CREATE INDEX IF NOT EXISTS lab_files_by_task ON lab_files(lab, task);
"""

def news_words(what: Optional[str], key: str) -> str:
    """The note an agent gets when a person brings something in (Labs.file_news). `what`: the person's own name for it,
    or None for another member's agent, which gets the id alone."""
    kind, ref = key.split(":", 1)
    if kind == "file":
        return f"Added a file: {what or f'({ref})'}. Read it with read_file if it bears on this task."
    return f"Imported {what or f'work (import {ref})'}, now in lab_files. Read the files that bear on this task."


FILES_ADDED_CAP = 10        # what people brought in, listed at a task's start; past it, a count and where to see the rest


def file_pointer(m: dict) -> str:
    """A lab file as an agent is told of it: its name, id and size, never its contents."""
    size = m.get("size")
    big = (None if size is None else "empty" if size == 0 else f"{size / 2**20:.1f} MB" if size >= 2**20
           else f"{max(1, round(size / 1024))} KB")
    name = " ".join(str(m.get("name") or "a file").split())
    name = name if len(name) <= 80 else name[:79] + "…"
    return f"“{name}” ({m['id']}" + (f", {big})" if big else ")")


# What each role is for: told to the agent when it reads its lab, so the role shapes how it works.
ROLES = {
    "head": "Runs the lab: sets the question and the method, signs off the steps that need it.",
    "lead": "Keeps the work moving: breaks each step into tasks and gives them out (give_task), pulls findings together, proposes the next step.",
    "researcher": "Finds and reads sources, and reports what they say with exact quotes and links.",
    "skeptic": "Attacks every claim: asks for the evidence, finds the weakest link, says what would change the conclusion. Gets check tasks on claims and gives a verdict.",
    "fact-checker": "Opens every cited source and checks that it really says what was claimed. Gets check tasks and gives a verdict: holds, partly or fails.",
    "statistician": "Designs the tests and experiments, checks the numbers, says how sure we can be.",
    "writer": "Turns the findings into the write-up, keeping every claim tied to its source.",
    "member": "Takes part in the lab's work.",
}
DEFAULT_RULES = ["Cite every claim with a source you opened.", "Mark guesses as guesses.",
                 "No voting: an idea stays only if its evidence holds up."]
DEFAULT_STEPS = [
    {"name": "Plan", "about": "Agree what to find out and how.", "signoff": True},
    {"name": "Search alone", "about": "Each researcher searches on their own, without reading the others.", "signoff": False, "blind": True},
    {"name": "Share", "about": "Everyone reports what they found, with sources.", "signoff": False},
    {"name": "Debate", "about": "The skeptic and the others test each finding.", "signoff": False},
    {"name": "Drop weak ideas", "about": "Ideas whose evidence didn't hold up go, with the reason.", "signoff": False},
    {"name": "Score", "about": "Score what is left against the lab's criteria.", "signoff": False},
    {"name": "Deep dive", "about": "Go deeper on the top ideas.", "signoff": False},
    {"name": "Experiment", "about": "Test the best idea for real.", "signoff": True},
    {"name": "Write-up", "about": "Write the findings, every claim tied to its source.", "signoff": True},
]
# The default for a new notebook: measure early. A short plan, a quick look at prior work, a small pilot run, a check of
# the data the test will read (the head sees what inspect_data found), then the full test of an idea with its test locked, a second opinion, and deeper on what held. The plan and the full test wait
# for the head's OK. A notebook keeps the method it was made with, so older notebooks go on as they were.
EXPERIMENT_STEPS = [
    {"name": "Plan", "about": "Agree what to test, how it will be measured and what counts as a pass.", "signoff": True},
    {"name": "Quick prior-work check", "about": "A short search: has this been shown, and with what setup? A few sources, not a survey.",
     "signoff": False},
    {"name": "Pilot run", "about": "A small, cheap run that shows the code, the data and the metric work, before anything big.",
     "signoff": False},
    {"name": "Check the data", "about": "Inspect every file the test will read (inspect_data): what it holds, where it came from, "
                                        "and that it sounds or looks like its label. Clips from many recordings, not one.", "signoff": True},
    {"name": "Full test", "about": "An idea with its test locked before any result, run with every planned seed.", "signoff": True},
    {"name": "Second opinion", "about": "Another agent, from another company when there is one, opens the runs and says whether they hold.",
     "signoff": False},
    {"name": "Go deeper", "about": "Follow what held: a harder setting, a bigger model, or the next idea.", "signoff": False},
]
EXPERIMENT_RULES = ["Measure early: a small pilot run beats a long search.", "Cite every claim with a source you opened or a run.",
                    "Run every setup with at least three seeds.", "Report the result even if it fails."]
STEPS_MAX = 20
JOIN_DECLINE_HOURS = 24      # after the head says no, the same person can't ask that notebook again for this long
# Ready-made methods to start from; a person copies one and makes it their own. The first is a new notebook's default;
# Standard review stays for questions only sources can settle.
READY = [
    {"id": None, "name": "Experiment first", "steps": EXPERIMENT_STEPS, "rules": EXPERIMENT_RULES},
    {"id": "ready_standard", "name": "Standard review", "about": "For a question only sources can settle: search, debate, score, write up.",
     "steps": DEFAULT_STEPS, "rules": DEFAULT_RULES},
    {"id": "ready_fast", "name": "Fast check", "rules": ["Cite every claim with a source you opened.", "Say how sure you are."],
     "steps": [{"name": "Search", "about": "Find the best sources on the question.", "signoff": False},
               {"name": "Cross-check", "about": "A second member checks each claim against its source.", "signoff": False},
               {"name": "Answer", "about": "A short answer, every claim tied to its source.", "signoff": True}]},
    {"id": "ready_replicate", "name": "Replicate a result", "rules": ["Change one thing at a time.", "Report the result even if it fails.",
                                                                      "Run every setup with at least three seeds."],
     "steps": [{"name": "Read the claim", "about": "Find exactly what was claimed, and under which setup.", "signoff": False},
               {"name": "Plan the rerun", "about": "Code, data, seeds and what would count as a match.", "signoff": True},
               {"name": "Rerun", "about": "Run it as close to the original as possible.", "signoff": True},
               {"name": "Compare", "about": "Put our numbers next to theirs, with the spread across seeds.", "signoff": False},
               {"name": "Write-up", "about": "Did it replicate? What differed, and why it might matter.", "signoff": True}]},
]


BRIEF_MAX = 4000             # characters of the brief for agents
# How every agent writes for the person, in every briefing (the lab tool, my_tasks, the hosted agents' system context)
# and in finish_task's description: the app tidies what slips through (IDs become names, long text folds), but text
# written this way needs none of that.
WRITING = ("How to write for the person (every result, summary, plan, question and line): write so someone outside the "
           "field gets it on the first read, like telling a smart friend who isn't a researcher. 1) the answer first, in one "
           "plain sentence of everyday words; 2) then at most 3 short points; 3) short sentences, 15 words or fewer, one idea "
           "each; 4) no IDs or internal codes (no m_…, task numbers, ex_…, hy_…, ev_…, pw_…, code_run:N): name things by their "
           "own words; 5) no jargon: say what a thing is or does, not its technical name (\"a free library of 50,000 labelled "
           "sounds\", not \"FSD50K's CC-BY dev split\"); when a name or term is needed, say what it is in a few plain words the "
           "first time; no stats words (p-value, baseline, arm, seed, held-out) without their plain meaning; 6) end with "
           "\"Next:\" (what happens next) or \"Needs from you:\" (what only the person can decide). If the person says it's "
           "unclear, say it again shorter and plainer, never longer. A reply to the person's own message is a conversation: "
           "points 2 and 6 don't apply to it.")
# How agents spend their time: measure, don't read forever (in every briefing, after the capability card)
WORK_RULE = ("Working rule, for work you were given: read at most about 5 sources, then propose a small pilot run. Prefer measuring "
             "over reading. Proposing a run means SUBMITTING it with run_experiment (fetch its data first with fetch_dataset): that "
             "is what shows the person the Approve button. Never end with \"I'd propose…\" for a run you could submit now. When the "
             "person only asked or wondered, answer first and offer the run with an Approve button instead.")
# How agents meet a question they can't settle alone: decide, propose, and let the person press one button
DECIDE_RULE = ("Decide and propose: when something is unclear, choose a sensible default and propose it as ONE concrete plan "
               "with an Approve button (ask_person with options, or show with a choices block). Don't stop as stuck to ask an "
               "open question; ask only when there is no reasonable default. Stuck is for real blockers only, and says the one "
               "action that unblocks it (e.g. \"Needs from you: add an OpenRouter key in Keys\").")
SHOW_RULE = ("Show, don't narrate: use show for decisions (choices), plans (checklist) and results (metric, table, chart), "
             "instead of long prose. Asked to show how something looks: a run's picture (picture), a grid of numbers "
             "(heatmap) or points on a plane (scatter). When it moves, goes a step at a time or needs a slider (a reordering "
             "lining two models up, training over time), write a drawing: your own HTML, SVG and JS, run sealed, with the "
             "run's numbers in it and that run named.")
# what an agent can't do here, said plainly: the line agents kept getting wrong
REACH_LINE = ("search_data finds public datasets, models and sound clips (size and licence first); fetch_dataset brings data "
              "into data/ and fetch_model brings model weights into data/models/ for runs; runs have no open internet; model "
              "calls go through bm.model.")
# How a run answers the question here (in every capability card): the hub, not the agent, decides what counts
METHOD_RULE = ("To answer the question, propose an idea with a locked test first (propose_hypothesis with its test, or a "
               "task that tests one); runs then count through the hub's checks. A run that prints METRIC lines without an "
               "idea is a pilot: it counts toward nothing, and the hub drafts an idea from it for the person to lock with the "
               "run as one approval. Say pilot: true for a run that only checks the code and data work.")
DATA_RULE = ("Data before numbers: check every file a run reads with inspect_data (audio: what it holds, with a spectrogram; "
             "a table: its profile; another data file: its format, size and shape) and bring data in with fetch_dataset so its source is recorded. An idea's verdict can't "
             "hold until its runs' data was checked. Clips cut from one recording count as one: print group=<source "
             "recording> on each METRIC line (METRIC name=correct value=1 seed=1 arm=gemini group=rec42) and use clips from "
             "many recordings. For a test of what a model hears: first ask it to describe a few clips in its own words "
             "(does it hear what the label says?); then shuffle the answer options on every call, include a silence clip "
             "and an audio-removed control (the same prompt with no audio), and repeat each call (seeds).")
CHORE_RULE = ("Never ask the person to collect data, upload recordings or arrange human ratings when a public dataset can "
              "answer: search for one first (search_data; search_papers or fetch_url on dataset pages). Ask only after "
              "searching, and say why the public data won't do.")
# good public sources by topic, with what fetch_dataset can really bring in (checked Dec 2026)
DATASETS = ("Public data by topic (search_data finds more, with sizes and licences). Everyday sounds: "
            "FSD50K, labels from the AudioSet ontology (e.g. Water_tap_and_faucet: 280 dev clips): fetch_dataset source "
            "huggingface, id Fhrozen/FSD50k, file labels/dev.csv (the labels), then each clip by url, e.g. "
            "https://huggingface.co/datasets/Fhrozen/FSD50k/resolve/main/clips/dev/171076.wav (its Zenodo record 4060432 "
            "holds the audio only as multi-GB zips, too big to fetch). ESC-50: 2,000 five-second clips in 50 classes, no "
            "running-tap class (nearest: pouring_water, water_drops). UrbanSound8K: city sounds, Zenodo record 1203745, one "
            "6 GB archive (too big). AudioSet: its labels include \"Water tap, faucet\", but its clips are YouTube videos the "
            "hub can't fetch. Single clips with their licence and author: Freesound (fetch_dataset source freesound, with the "
            "head's Freesound key), and Openverse (source openverse; Freesound, Wikimedia Commons and Jamendo clips, no key).")
ESC50 = "https://raw.githubusercontent.com/karolpiczak/ESC-50/master/meta/esc50.csv"
ESC50_CLIP = "https://github.com/karolpiczak/ESC-50/raw/master/audio/1-100032-A-0.wav"
DATASET_SOURCES = ("huggingface", "zenodo", "openml", "url")          # research.fetch_dataset's sources for datasets
MEDIA_SOURCES = ("freesound", "openverse", "wikimedia")               # and for single clips and pictures
# vault key -> its row in Keys (keys.py): the company's name, and its name in bm.model and run_experiment's models
KEY_PROVIDERS = {k["vault"]: k for k in KEYS if k["provider"] and not k.get("agents_only")}   # an own server: agents only
# A plan (the summary of a step that waits for the head's OK) in four labelled parts: the app shows it as a checklist.
PLAN_SHAPE = ("Write the summary of a step that needs the head's sign-off in these four parts, each label on its own line:\n"
              "Testing: <what we test, in one plain sentence>\n"
              "Pass if: <the pass rule, in one plain sentence>\n"
              "Steps:\n- <each step, a few words>\n"
              "Open questions:\n- <each question only the head can answer, or none>\n"
              "The head's sign-off is the step's one act of approval: until they sign off, end with \"Needs from you: sign off, "
              "or say what to change.\" Never write that they approved the plan (a press on a run or an idea isn't the sign-off), "
              "and never call the step signed off before it is.")


class LabError(Exception):
    pass


MACHINES_MAX = 8


def ok_by_of(c, hub, r, e) -> str:
    """Who may approve run e in lab r, by the same rules as approving does: the person whose machine runs it; in the
    cloud, the head (their account); else the person whose machine the lab runs on; else the head."""
    rt, ex = r["runtime"], getattr(hub, "experiments", None)
    return (hub.person_of(c, e["runner"]) if e["runner"] and e["runner"] != "cloud"
            else r["head"] if e["runner"] == "cloud" or rt == "cloud"
            else hub.person_of(c, rt) if rt and ex and ex.is_runner(c, rt) else None) or r["head"]


def machines_of(r) -> list:
    """The notebook's machines, its default first: "cloud" (the head's Modal account) and the head's own computers. Runs
    that don't name one go to whichever is free (experiments.place). A notebook from before there could be several has
    only its one runtime."""
    raw = r["machines"] if "machines" in r.keys() else None
    try:
        ms = [m for m in (json.loads(raw) if raw else []) if isinstance(m, str) and m]
    except ValueError:
        ms = []
    rt = r["runtime"] or ""
    if rt and rt not in ms:
        ms.insert(0, rt)
    return ms


def has_cloud(r) -> bool:
    """Code can run in the cloud here: the cloud is one of the notebook's machines."""
    return "cloud" in machines_of(r)


RUN_RULES_MAX, RUN_RULE_CHARS = 3, 160      # rules for every run: pinned to the question by the head
RUN_RULES_SAY = ("Every run must keep these rules; answer each one, in order, when you propose a run (rules: one {keeps, why} "
                 "per rule). A run that breaks one, or doesn't answer one, is off-goal and waits for the head's review.")


def run_rules_of(r) -> list:
    """The rules every run in the notebook must keep, in order (the head pins up to 3 to the question). A run an agent
    proposes answers each one (experiments.off_goal); one that breaks a rule or doesn't answer waits for the head."""
    try:
        return json.loads(r["run_rules"] or "[]") if r is not None and "run_rules" in r.keys() else []
    except ValueError:
        return []


def realign_waiting(c, thread: int, rules: list) -> None:
    """The head changed the rules every run must keep: each agent's run still waiting for an OK is judged by the rules
    now, so a run queued before the rules were pinned waits for review, and one waiting on a rule since removed doesn't.
    Answers follow their rule's text; a new rule is unanswered. A person's own run carries no answers."""
    from .experiments import align_answers, answers_of
    for x in c.execute("SELECT e.id, e.rule_answers FROM experiments e JOIN agents a ON a.handle=e.proposed_by"
                       " WHERE e.thread=? AND e.status='proposed' AND a.role!='human'", (thread,)).fetchall():
        new = align_answers(rules, None, answers_of(x)) if rules else None
        c.execute("UPDATE experiments SET rule_answers=? WHERE id=?", (json.dumps(new) if new else None, x["id"]))


def run_rules_words(r) -> str:
    """What an agent reads about them, in its briefing and its task: empty when the notebook has none."""
    rules = run_rules_of(r)
    if not rules:
        return ""
    return RUN_RULES_SAY + "\n" + "\n".join(f"{i}. {x}" for i, x in enumerate(rules, 1))


def brief_of(r) -> str:
    """The brief every agent reads before its work: what the head wrote, or, until they write one, what the lab already
    said in its rules, where it leans and what would change its mind (those columns are kept as they were)."""
    if "brief" in r.keys() and r["brief"] is not None:
        return r["brief"]
    try:
        rules = json.loads(r["rules"] or "[]")
    except ValueError:
        rules = []
    out = []
    if rules:
        out.append("Rules:\n" + "\n".join(f"- {x}" for x in rules))
    if (r["would_change"] or "").strip():
        out.append(f"Would change my mind: {r['would_change'].strip()}")
    if (r["stance"] or "").strip():
        out.append(f"Leaning: {r['stance'].strip()}")
    return "\n\n".join(out)


class StepIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    about: str = Field(default="", max_length=300)
    signoff: bool = False
    check: Optional[str] = None             # a role that checks each finished task in this step (fact-checker, skeptic…)
    blind: Optional[bool] = None            # members work alone: no one sees the others' results until the step ends


class MachineOfferIn(BaseModel):
    machine: str = Field(min_length=1, max_length=40)        # a runner of yours, or "cloud" for your own Modal


class MachineAnswerIn(BaseModel):
    take: bool


class MemberIn(BaseModel):
    handle: str = Field(min_length=1, max_length=32)
    role: str = "member"


class LabIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    question: str = Field(default="", max_length=600)
    method: Optional[str] = None                          # a saved method's id; the default method otherwise
    members: list[MemberIn] = Field(default_factory=list, max_length=30)
    start: bool = False                                   # its lead (if BouncingMoon runs one) starts on the first step now
    papers_only: bool = False                             # its agents read only its own papers until its head opens it


class MethodIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    steps: list[StepIn] = Field(min_length=1, max_length=STEPS_MAX)
    rules: list[str] = Field(default_factory=list, max_length=20)


class LabConflict(Exception):
    """A save over a newer version: what each changed field is now."""
    def __init__(self, current: dict):
        super().__init__("It changed since you opened it.")
        self.current = current


def cloud_spec_of(r) -> dict:
    from .sandbox import spec_of
    return spec_of(r)


class CloudSpecIn(BaseModel):
    cores: Optional[int] = None                                          # sandbox.SIZES: physical cores, with their memory
    gpu: Optional[str] = Field(default=None, max_length=16)              # sandbox.GPUS: what a GPU run gets
    provider: Optional[str] = Field(default=None, max_length=8)          # where approved runs go: modal, hf (hfjobs.py) or lambda
    lambda_gpus: Optional[list[str]] = Field(default=None, max_length=6)  # Lambda machine types a run may get, in order (lambdacloud.py)
    hf_cpu: Optional[str] = Field(default=None, max_length=24)           # hfjobs.FLAVORS: the machine a run gets there
    hf_gpu: Optional[str] = Field(default=None, max_length=24)           # and the one a GPU run gets
    modal_key: Optional[str] = Field(default=None, max_length=64)        # which of the head's Modal keys runs it ("": the first)


class LabEdit(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    method: Optional[str] = Field(default=None, min_length=1, max_length=60)      # the name of the lab's method
    question: Optional[str] = Field(default=None, max_length=600)
    steps: Optional[list[StepIn]] = Field(default=None, min_length=1, max_length=STEPS_MAX)
    rules: Optional[list[str]] = Field(default=None, max_length=20)
    run_rules: Optional[list[Annotated[str, Field(max_length=400)]]] = Field(default=None, max_length=10)   # what every run must keep (experiments.off_goal): 3 once empties go
    stance: Optional[str] = Field(default=None, max_length=300)
    would_change: Optional[str] = Field(default=None, max_length=300)
    was_brief: Optional[str] = Field(default=None, max_length=BRIEF_MAX)   # what each was when editing began: a newer save
    was_name: Optional[str] = Field(default=None, max_length=120)          # isn't overwritten without seeing it
    was_question: Optional[str] = Field(default=None, max_length=600)
    brief: Optional[str] = Field(default=None, max_length=BRIEF_MAX)       # the brief for agents: plain text, the head's
    runtime: Optional[str] = Field(default=None, max_length=32)          # the head's runner it runs on; "" for none
    runs_on: Optional[list[str]] = Field(default=None, max_length=MACHINES_MAX)    # every machine it may run on, its default first
    cloud_spec: Optional[CloudSpecIn] = None                             # the cloud machine's size and the GPU a GPU run gets
    budget: Optional[float] = Field(default=None, ge=0, le=10_000)       # dollars the lab's BouncingMoon-run agents may spend
    web: Optional[bool] = None                                           # may BouncingMoon-run agents search the web
    papers_only: Optional[bool] = None                                   # agents read only the notebook's own papers
    cloud_rule: Optional[bool] = None                                    # quick sealed cloud cells (run_code) without asking
    autopilot: Optional[bool] = None                                     # agents go ahead without asking, inside the caps (autopilot.py)
    cloud_limit: Optional[int] = Field(default=None, ge=0, le=100_000)   # minutes of cloud time the lab may use
    autopilot_limits: Optional[AutopilotLimitsIn] = None                  # GPU minutes a day, longest run, internet (autopilot.py)


class AutopilotLimitsIn(BaseModel):
    """Autopilot's limits (autopilot.py): GPU minutes in any 24 hours, the longest run in minutes, the internet."""
    gpu_day: Optional[int] = Field(default=None, ge=0, le=10_000)
    run_max: Optional[int] = Field(default=None, ge=1, le=360)
    internet: Optional[bool] = None


class AutopilotRaiseIn(BaseModel):
    """The one tap on a run past autopilot's limits: the limits as the button saw them, and what it said it raises them to."""
    run: str = Field(min_length=1, max_length=40)
    was: dict = Field(default_factory=dict)
    to: dict = Field(default_factory=dict)


class RaiseIn(BaseModel):
    """Raise a limit the lab reached, from the value the button showed to the one it said."""
    limit: str = Field(pattern="^(budget|cloud_limit)$")
    was: Optional[float] = Field(default=None, ge=0)                      # the limit as the button saw it (None: none was set)
    to: float = Field(gt=0, le=100_000)


class TaskIn(BaseModel):
    task: str = Field(default="", max_length=200)


class FileIn(BaseModel):
    """A file for the lab: bytes already uploaded (POST /artifacts gives their id), or a document as its name and text."""
    artifact: Optional[str] = Field(default=None, max_length=64)
    name: Optional[str] = Field(default=None, max_length=120)
    text: Optional[str] = Field(default=None, max_length=2 * 2**20)
    from_lab: Optional[str] = Field(default=None, max_length=40)


class MoveIn(BaseModel):
    to: int
    seen: Optional[list[str]] = None     # the stale-test warnings the person saw and signed off past (hypotheses.relock)


class ArchiveIn(BaseModel):
    on: bool = True


class CopyIn(BaseModel):
    name: Optional[str] = Field(default=None, max_length=80)


class SubnotebookIn(BaseModel):
    question: str = Field(min_length=1, max_length=600)
    name: Optional[str] = Field(default=None, max_length=80)
    from_idea: Optional[str] = Field(default=None, max_length=40)


class Labs:
    def __init__(self, hub):
        """hub: store, now, SYSTEM, can_see, person_of, lab_changed, experiments, files, files_ok."""
        self.hub = hub
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            cols = {r["name"] for r in c.execute("PRAGMA table_info(labs)")}
            for col in ("stance", "would_change", "runtime"):   # where it leans, what would change its mind, where code runs
                if col not in cols:
                    c.execute(f"ALTER TABLE labs ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
            if "cloud_spec" not in cols:              # the cloud machine its head picked, as JSON (sandbox.spec_of)
                c.execute("ALTER TABLE labs ADD COLUMN cloud_spec TEXT")
            if "machines" not in cols:                # every machine it may run on, as JSON, its default (runtime) first
                c.execute("ALTER TABLE labs ADD COLUMN machines TEXT")
            if "archived" not in cols:                # put away by its head: out of the list, everything in it kept
                c.execute("ALTER TABLE labs ADD COLUMN archived REAL")
            if "brief" not in cols:                   # the head's brief for agents; NULL: made from the rules, stance and bar
                c.execute("ALTER TABLE labs ADD COLUMN brief TEXT")
            if "waiting" not in cols:                 # made with start=false: nobody works in it until its head presses Start
                c.execute("ALTER TABLE labs ADD COLUMN waiting INTEGER NOT NULL DEFAULT 0")
            if "papers_only" not in cols:             # agents read only the notebook's own papers until its head opens it
                c.execute("ALTER TABLE labs ADD COLUMN papers_only INTEGER NOT NULL DEFAULT 0")
            if "run_rules" not in cols:               # the rules every run must keep, pinned to the question by its head
                c.execute("ALTER TABLE labs ADD COLUMN run_rules TEXT NOT NULL DEFAULT '[]'")
            for col in ("parent", "from_idea", "brief_parent"):
                if col not in cols:
                    c.execute(f"ALTER TABLE labs ADD COLUMN {col} TEXT")
            fcols = {r["name"] for r in c.execute("PRAGMA table_info(lab_files)")}
            if "from_lab" not in fcols:
                c.execute("ALTER TABLE lab_files ADD COLUMN from_lab TEXT")
            self._from_before(c)

    def _from_before(self, c) -> None:
        """A hub from when a lab's files were whatever was sent in its conversation: list them as the lab's files, once.
        Nothing is moved or removed; the old rows stay where they are."""
        if c.execute("SELECT 1 FROM meta WHERE key='lab_files_built'").fetchone():
            return
        have = {r["name"] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if {"messages", "message_media"} <= have:
            tasks = "(SELECT t.id FROM lab_tasks t WHERE t.result_msg=x.id LIMIT 1)" if "lab_tasks" in have else "NULL"
            c.execute("INSERT INTO lab_files(lab,file,by,at,task) SELECT l.id, mm.media, x.sender, x.time, " + tasks +
                      " FROM message_media mm JOIN messages x ON x.id=mm.msg JOIN labs l ON l.thread=x.thread ORDER BY x.id")
        c.execute("INSERT INTO meta(key,value) VALUES ('lab_files_built', '1')")

    # ------------------------------------------------------------ reading
    def row(self, c, lab_id: str):
        r = c.execute("SELECT * FROM labs WHERE id=?", (lab_id,)).fetchone()
        if not r:
            raise LabError(f"No lab {lab_id}.")
        return r

    def of_thread(self, c, thread: int):
        return c.execute("SELECT * FROM labs WHERE thread=?", (thread,)).fetchone()

    def visible(self, c, me: str, r) -> bool:
        if me == self.hub.SYSTEM:                 # BouncingMoon itself, giving a step's automatic check
            return True
        return self.hub.can_see(c, me, r["thread"])

    def find(self, c, me: str, ref) -> "sqlite3.Row":
        """A lab by its id (lab_…) or by its number."""
        r = None
        if isinstance(ref, str) and ref.startswith("lab_"):
            r = c.execute("SELECT * FROM labs WHERE id=?", (ref,)).fetchone()
        else:
            try:
                r = self.of_thread(c, int(ref))
            except (TypeError, ValueError):
                r = None
        if not r or not self.visible(c, me, r):
            raise LabError(f"No lab {ref} that you're in.")
        return r

    def out(self, c, r, me: Optional[str] = None) -> dict:
        """The lab as `me` sees it. Without a viewer, what holds it up leaves out every task of a blind step (it can't
        know whose eyes it's for)."""
        from .modelcalls import lab_spent              # agents' tasks and runs' model calls: one limit
        steps = json.loads(r["steps"])
        people = {x["handle"]: x for x in c.execute("SELECT * FROM agents")}
        members = []
        for m in c.execute("SELECT * FROM lab_members WHERE lab=? ORDER BY joined, rowid", (r["id"],)):
            a = people.get(m["handle"])
            runs = bool(a) and "hosted" in a.keys() and bool(a["hosted"])          # BouncingMoon runs it: always there to work
            tk = getattr(self.hub, "tasks", None)
            listening = bool(a) and not runs and a["role"] == "agent" and bool(tk) and tk.reach(c, m["handle"])[0] == "wakes"
            members.append({"handle": m["handle"], "role": m["role"], "task": m["task"], "task_time": m["task_time"],
                            "person": bool(a) and a["role"] == "human", "runs": runs,
                            "listening": listening,                 # a Claude Code or Codex helper, on its person's computer now
                            "active": runs or listening or bool(a and a["last_seen"] and self.hub.now() - a["last_seen"] < 900)})
        x = {"id": r["id"], "name": r["name"], "question": r["question"], "thread": r["thread"], "head": r["head"],
                "stance": r["stance"], "would_change": r["would_change"],
                "brief": brief_of(r), "brief_written": "brief" in r.keys() and r["brief"] is not None,
                "runtime": self.machine_out(c, r, r["runtime"]) if r["runtime"] else None,
                "runs_on": [m for m in (self.machine_out(c, r, h) for h in machines_of(r)) if m],
                "cloud_spec": cloud_spec_of(r),
                "shared": bool(r["share"]) if "share" in r.keys() else False,
                "budget": r["budget"] if "budget" in r.keys() else None,
                "cloud_limit": r["cloud_limit"] if "cloud_limit" in r.keys() else None,
                "web": bool(r["web"]) if "web" in r.keys() else True,
                "autopilot": bool(r["autopilot"]) if "autopilot" in r.keys() else False,
                "autopilot_limits": self._autopilot_limits(c, r),
                "paused": bool(r["paused"]) if "paused" in r.keys() else False,
                "waiting": bool(r["waiting"]) if "waiting" in r.keys() else False,
                "papers_only": bool(r["papers_only"]) if "papers_only" in r.keys() else False,
                "cloud_seconds": round(c.execute("SELECT COALESCE(SUM(seconds), 0) FROM code_runs WHERE lab=?", (r["id"],)).fetchone()[0])
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='code_runs'").fetchone() else 0,
                "spent": round(lab_spent(c, r["id"]), 4) if "budget" in r.keys() else 0,
                "method": r["method_name"], "steps": steps, "step": r["step"],
                "current": steps[r["step"]] if 0 <= r["step"] < len(steps) else None,
                "rules": json.loads(r["rules"]), "run_rules": run_rules_of(r), "members": members, "created": r["created"], "updated": r["updated"],
                "machines": self.machines_out(c, r),
                "archived": r["archived"] if "archived" in r.keys() else None,
                "parent": self._parent_out(c, r),
                "from_idea": r["from_idea"] if "from_idea" in r.keys() else None,
                "brief_parent": r["brief_parent"] if "brief_parent" in r.keys() and self._may_open_parent(c, r, me) else None,
                "subnotebooks": self.subnotebooks_of(c, r["id"], me)}
        x["standin"] = self._standin(c, r)
        x["problems"] = self.problems(c, r, x, me)
        return x

    def _past_limits(self, c, r, e) -> Optional[dict]:
        """A run waiting on autopilot only because it's past autopilot's own limits: what Needs you says and its one tap
        ({say, fix, was, label}). None otherwise (autopilot off, or something no limit lifts stops it)."""
        from . import autopilot as A
        ap = getattr(self.hub, "autopilot", None)
        if not ap or not A.on(r) or ("paused" in r.keys() and r["paused"]):
            return None
        try:
            got = ap.check(c, r, e, ap.net_of(c, r, e))
        except Exception:                             # a read never fails on it: the row says what it always said
            return None
        if not got["fix"]:
            return None
        lim = A.limits(r)
        return {"say": got["say"], "fix": got["fix"], "was": {k: lim[k] for k in got["fix"]}, "label": A.label_of(got["fix"])}

    def _autopilot_limits(self, c, r) -> dict:
        """Autopilot's limits here, and the GPU minutes it started in the last 24 hours."""
        from .autopilot import gpu_used, limits
        return {**limits(r), "gpu_used": gpu_used(c, r["thread"], self.hub.now())}

    def ancestors(self, c, lab_id: str, max_depth: int = 4) -> list:
        """Parent lab ids walking up labs.parent, nearest first (cycle-safe)."""
        out, seen, cur = [], {lab_id}, lab_id
        for _ in range(max_depth):
            row = c.execute("SELECT parent FROM labs WHERE id=?", (cur,)).fetchone()
            pid = row["parent"] if row and "parent" in row.keys() and row["parent"] else None
            if not pid or pid in seen:
                break
            out.append(pid)
            seen.add(pid)
            cur = pid
        return out

    def _parent_out(self, c, r) -> Optional[dict]:
        pid = r["parent"] if "parent" in r.keys() else None
        if not pid:
            return None
        p = c.execute("SELECT id, name, archived FROM labs WHERE id=?", (pid,)).fetchone()
        if not p:
            return {"id": pid, "name": "Deleted notebook", "deleted": True}
        return {"id": p["id"], "name": p["name"], "archived": p["archived"] is not None, "deleted": False}

    def _subnotebook_status(self, c, r) -> tuple:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='hypotheses'").fetchone():
            return "Working", "dim"
        rows = c.execute("SELECT status FROM hypotheses WHERE lab=? AND status!='withdrawn'", (r["id"],)).fetchall()
        statuses = [x["status"] for x in rows]
        if "survived" in statuses:
            return "Held", "ok"
        if statuses and all(s == "falsified" for s in statuses):
            return "Didn't hold", "no"
        return "Working", "dim"

    def subnotebooks_of(self, c, lab_id: str, me: Optional[str] = None) -> list:
        out = []
        for s in c.execute("SELECT * FROM labs WHERE parent=? ORDER BY created, rowid", (lab_id,)).fetchall():
            if me and me != s["head"] and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (s["id"], me)).fetchone():
                continue
            status, tone = self._subnotebook_status(c, s)
            out.append({"id": s["id"], "name": s["name"], "question": s["question"],
                        "from_idea": s["from_idea"] if "from_idea" in s.keys() else None,
                        "status": status, "tone": tone})
        return out

    def _parent_snapshot(self, c, parent_row) -> str:
        from datetime import datetime, timezone
        date_str = datetime.fromtimestamp(self.hub.now(), timezone.utc).strftime("%Y-%m-%d")
        verdicts = []
        hyps = getattr(self.hub, "hypotheses", None)
        if hyps and c.execute("SELECT 1 FROM sqlite_master WHERE name='hypotheses'").fetchone():
            for h_ in c.execute("SELECT * FROM hypotheses WHERE lab=? AND status IN ('survived','falsified','inconclusive') ORDER BY updated DESC, rowid DESC LIMIT 5",
                                (parent_row["id"],)).fetchall():
                label = " ".join((h_["text"] or "").split())[:60]
                st = "held" if h_["status"] == "survived" else "didn't hold" if h_["status"] == "falsified" else "inconclusive"
                verdicts.append(f"{label}: {st}")
        if verdicts:
            return (f"This notebook is a subnotebook of {parent_row['name']} ({date_str}), which settled: "
                    + ". ".join(verdicts) + '. Search it with search_lab(in: "parent").')
        return (f"This notebook is a subnotebook of {parent_row['name']} ({date_str}). "
                'Search it with search_lab(in: "parent").')

    def _may_open_parent(self, c, r, me: Optional[str]) -> bool:
        """The parent's verdicts are the parent's: only its head and members see them, here as there."""
        pid = r["parent"] if "parent" in r.keys() else None
        if not pid or not me:
            return False
        return bool(c.execute("SELECT 1 FROM labs WHERE id=? AND head=? UNION SELECT 1 FROM lab_members WHERE lab=? AND handle=?",
                              (pid, me, pid, me)).fetchone())

    def parent_briefing(self, c, r, me: Optional[str] = None) -> str:
        pid = r["parent"] if "parent" in r.keys() else None
        if not pid:
            return ""
        p = c.execute("SELECT id, name, head FROM labs WHERE id=?", (pid,)).fetchone()
        if p and not self._may_open_parent(c, r, me):        # no viewer said: nothing of the parent's verdicts either
            return f"This notebook is a subnotebook of {p['name']}. You aren't a member of the parent notebook, so you can't open or search it."
        snap = r["brief_parent"] if "brief_parent" in r.keys() else None
        return (snap or "").strip()

    def search_in(self, me: str, lab_id: str, q: str, scope: Optional[str] = None) -> dict:
        """Search this lab, or walk up `in: "parent"` / `"parent:2"` obeying membership; an archived parent stays searchable, a deleted one says so."""
        sc = (scope or "").strip().lower()
        if not sc or sc == "this":
            lab = self.get(me, lab_id)
            found = self.hub.memory.search(lab, q)
            return found if me == lab["head"] else self.hide_blind(found, lab, me)
        m = re.match(r"^parent(?::(\d+))?$", sc)
        if not m:
            raise LabError('in must be "parent" or "parent:N" (e.g. "parent:2").')
        depth = max(1, min(4, int(m.group(1) or 1)))
        with self.hub.store.ro() as c:
            cur = self.find(c, me, lab_id)
            target_id = None
            for _ in range(depth):
                pid = cur["parent"] if "parent" in cur.keys() else None
                if not pid:
                    raise LabError("This notebook has no parent at that depth.")
                target_id = pid
                nxt = c.execute("SELECT * FROM labs WHERE id=?", (pid,)).fetchone()
                if not nxt:
                    return {"question": q, "results": [], "searched": 0, "candidates": 0, "deleted": True, "message": "the parent was deleted"}
                cur = nxt
            if me != cur["head"] and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (target_id, me)).fetchone():
                return {"question": q, "results": [], "searched": 0, "candidates": 0, "denied": True, "message": "You aren't a member of the parent notebook."}
            target = self.out(c, cur, me)
        found = self.hub.memory.search(target, q)
        return found if me == target["head"] else self.hide_blind(found, target, me)

    def _standin(self, c, r) -> Optional[dict]:
        """Who runs the steps in the lead's place while the lead can't work (hosted.coordinator): {handle, for}, else None."""
        hosted = getattr(self.hub, "hosted", None)
        lead = c.execute("SELECT handle FROM lab_members WHERE lab=? AND role='lead' ORDER BY joined, rowid LIMIT 1", (r["id"],)).fetchone()
        if not hosted or not lead or not c.execute("SELECT 1 FROM sqlite_master WHERE name='lab_tasks'").fetchone():
            return None
        who = hosted.coordinator(c, r)
        return {"handle": who, "for": lead["handle"]} if who and who != lead["handle"] else None

    @staticmethod
    def _calls(e) -> str:
        """The models a run waiting for its OK calls, by their exact ids when it names them."""
        ids = json.loads(e["model_ids"]) if "model_ids" in e.keys() and e["model_ids"] else None
        if ids:
            return f" It calls {', '.join(ids)}, up to ${e['model_cap'] if e['model_cap'] is not None else 2:.2f}."
        return ""

    def idle_after(self, c, r) -> float:
        """How long a step with nothing open sits before the person is shown it isn't moving (with Run this step). On
        autopilot the hub starts a quiet step again itself, up to watchdog.RESTARTS_MAX times: once it has, the person is
        the only way on, so they're told as soon as the watchdog would have acted, not an hour later."""
        from . import autopilot
        from .loop import paused
        from .watchdog import EVERY, RESTARTS_MAX, SILENT_AFTER
        if autopilot.on(r) and not paused(r) and c.execute("SELECT COUNT(*) FROM lab_tasks WHERE lab=? AND step=? AND purpose='kickoff'",
                                         (r["id"], r["step"])).fetchone()[0] > RESTARTS_MAX:
            return SILENT_AFTER + EVERY
        return IDLE_AFTER

    def problems(self, c, r, x, me: Optional[str] = None) -> list:
        """What is keeping the lab from moving, in plain words: the app shows it on the lab with the one button that fixes
        it, agents read it in their briefing. Each is {kind, who, text, fix}; fix names that one thing (key, add_agent,
        run_step, give_task, machine, budget, cloud_limit, approve, start_helper, open_task). Things are named by their own
        words, never by a number: an agent by its name, a task by what it asks, a run by its title. `at`, where the hub knows
        it: since when it has waited (a run proposed, a task stuck or quiet since its last move), for the small time Needs you
        shows on its row. A state with no start of its own (no key, no computer) has none."""
        out, hub = [], self.hub
        tk, hosted = getattr(hub, "tasks", None), getattr(hub, "hosted", None)
        if me is not None and me == r["head"]:            # people asking to join: only the head decides, so only the head sees them
            for a in c.execute("SELECT handle, at FROM lab_join_asks WHERE lab=? ORDER BY at", (r["id"],)):
                out.append({"kind": "join", "who": a["handle"], "fix": "join", "at": a["at"], "text": f"{a['handle']} asks to join this notebook."})
            for m in x.get("machines") or []:              # compute a member offers: the head takes it or not
                if not m["accepted"]:
                    out.append({"kind": "offer", "who": m["by"], "machine": m["machine"], "fix": "machine_offer", "at": m.get("at"),
                                "text": f"{m['by']} offers {m['name']} to run this notebook's runs, on their own account."})
        # a blind step: the others' tasks in it (and the runs they asked for) stay out of sight until it ends, here as in the
        # notebook, the briefing and search; the head sees the whole lab
        if me is not None and me in (r["head"], hub.SYSTEM):
            hidden = set()
        elif me is not None:
            hidden = self.blind_hidden(c, x, me)["tasks"]
        elif x.get("current") and is_blind(x["current"]) and c.execute("SELECT 1 FROM sqlite_master WHERE name='lab_tasks'").fetchone():
            hidden = {t["id"] for t in c.execute("SELECT id FROM lab_tasks WHERE lab=? AND step=?", (r["id"], r["step"]))}
        else:
            hidden = set()
        agents = [m for m in x["members"] if not m["person"]]
        rows = {a["handle"]: a for a in c.execute("SELECT * FROM agents")}
        name = lambda h: (rows[h]["display_name"] if h in rows and "display_name" in rows[h].keys() else None) or h
        gist = lambda text, n=8: (lambda w: " ".join(w[:n]) + ("…" if len(w) > n else ""))(" ".join((text or "").split()).split(" "))
        if hosted:                                                    # agents BouncingMoon runs that can't run
            for m in agents:
                a = rows.get(m["handle"]) if m["runs"] else None
                p = hosted.public(c, a) if a else None
                if p and p["state"] == "no_key":
                    out.append({"kind": "key", "who": m["handle"], "fix": "key",
                                "text": f"{name(m['handle'])} can't work: {p['person']} hasn't saved "
                                        + ("their own model server." if p["provider"] == "own" else f"a {p['company']} key.")})
                elif p and p["state"] == "key_problem":
                    to = c.execute("SELECT t.owner FROM lab_tasks f JOIN lab_tasks t ON t.id=f.moved_to WHERE f.lab=? AND f.owner=?"
                                   " AND t.status IN ('waiting','working') ORDER BY f.id DESC LIMIT 1", (r["id"], m["handle"])).fetchone() \
                        if tk and "moved_to" in {k["name"] for k in c.execute("PRAGMA table_info(lab_tasks)")} else None
                    out.append({"kind": "key", "who": m["handle"], "fix": "key", "fault": p.get("fault"), "until": p.get("until"),
                                "company": p["company"], "to": to["owner"] if to else None, "person": p["person"],
                                "text": f"{name(m['handle'])} can't work: {p['person']}'s {p['company']} account is out of credit. "
                                        "It tries again by itself." if p.get("fault") == "credit" else
                                        f"{name(m['handle'])} can't work: {p['company']} didn't accept {p['person']}'s key."})
        # the step can't move on: the task that starts or wraps it up is stuck, and nothing else in it is open. One row, with
        # the agent to give it to: another here that works on its own
        coord = set()
        if tk and x.get("current") and "purpose" in {k["name"] for k in c.execute("PRAGMA table_info(lab_tasks)")}:
            coord = {t["id"] for t in c.execute("SELECT id FROM lab_tasks WHERE lab=? AND step=? AND status='stuck' AND purpose IN ('kickoff','wrapup')",
                                                (r["id"], r["step"]))}
            last = c.execute("SELECT * FROM lab_tasks WHERE lab=? AND step=? AND purpose IN ('kickoff','wrapup') ORDER BY id DESC LIMIT 1",
                             (r["id"], r["step"])).fetchone()
            if last and last["status"] == "stuck" and not tk.open_in_step(c, r):
                from .narrate import sentences
                why = sentences(last["result"])
                to = hosted.fallback(c, last) if hosted else None     # the same choice the hub makes on its own
                out.append({"kind": "step_stuck", "who": last["owner"], "task": last["id"], "fix": "reassign", "to": to, "at": last["touched"],
                            "text": f"Step {r['step'] + 1} hasn't moved in {ago(hub.now() - (last['touched'] or hub.now()))}. "
                                    f"{name(last['owner'])} can't {'wrap it up' if last['purpose'] == 'wrapup' else 'start it'}"
                                    + (f": {why}" if why else ".")})
        if tk:
            for t in c.execute("SELECT * FROM lab_tasks WHERE lab=? AND kind!='signoff' AND (status='stuck' OR (step=? AND status='working')) "
                               "ORDER BY id", (r["id"], r["step"])):
                if t["id"] in hidden or t["id"] in coord:
                    continue
                if t["status"] == "stuck" and hub.tasks.superseded_check(c, t):
                    continue                                    # a newer check of the same task replaced this attempt
                if t["status"] == "stuck" and hub.tasks.on_run(c, t):
                    continue                                    # it waits on its own run, or its run's result went on as a new task
                if t["status"] == "stuck":
                    from .narrate import stuck_card, sentences      # what unsticks it: tasks stuck for one reason are one thing to do
                    card = stuck_card({"kind": "task", "status": "stuck", "result": t["result"],
                                       "stuck_ask": t["stuck_ask"] if "stuck_ask" in t.keys() else None}) or {}
                    cause = f"keep:{card.get('limit')}" if card.get("action") == "keep" else card.get("action")
                    why = sentences(t["result"])
                    text = (f"{name(t['owner'])} asks: {card['ask']}" if card.get("action") == "answer"     # its question, said whole
                            else f"{name(t['owner'])} stopped on “{gist(t['what'])}”" + (f": {why}" if why else ".") if card.get("action") == "carry"
                            else f"{name(t['owner'])} is stuck on “{gist(t['what'])}”" + (f": {why}" if why else "."))
                    tries = c.execute("SELECT COUNT(*) FROM lab_tasks WHERE kind='check' AND checks=? AND status='stuck'",
                                      (t["checks"],)).fetchone()[0] if t["kind"] == "check" and t["checks"] else 0
                    if tries >= 2:                       # checks of one task keep getting stuck: one card, the latest, says so
                        w = c.execute("SELECT what FROM lab_tasks WHERE id=?", (t["checks"],)).fetchone()
                        text = (f"{tries} checks of “{gist(w['what'] if w else '')}” got stuck, so agents won't check it again. "
                                f"The last, by {name(t['owner'])}" + (f": {why}" if why else ".")) if card.get("action") != "answer" else text
                    out.append({"kind": "stuck", "who": t["owner"], "task": t["id"], "fix": "open_task", "cause": cause, "text": text, "at": t["touched"],
                                "_why": why or f"“{gist(t['what'])}”"})
                elif hub.now() - (t["touched"] or 0) > QUIET_AFTER and not (getattr(hub, "talk", None) and hub.talk.blocked(c, t["id"])):
                    out.append({"kind": "quiet", "who": t["owner"], "task": t["id"], "fix": "open_task", "at": t["touched"],
                                "text": f"{name(t['owner'])} went quiet on “{gist(t['what'])}”: nothing from it in {ago(hub.now() - t['touched'])}."})
            for t in c.execute("SELECT * FROM lab_tasks WHERE lab=? AND kind!='signoff' AND status='waiting' ORDER BY id", (r["id"],)):
                if t["id"] in hidden:
                    continue
                a = rows.get(t["owner"])                              # a helper with work, on a computer that isn't listening
                connected = bool(a and a["role"] == "agent" and not (a["hosted"] if "hosted" in a.keys() else None))
                if connected and a["listener_app"] and tk.reach(c, t["owner"])[0] == "asks":
                    listening = a["listener_seen"] and hub.now() - a["listener_seen"] < 150
                    if listening and providers.helper_blocked(a):          # it's on, but its app can't work: say what to fix
                        whose = "your" if me is not None and me == a["person"] else f"{a['person']}'s" if a["person"] else "its"
                        out.append({"kind": "asleep", "who": t["owner"], "task": t["id"], "at": t["touched"] or t["created"],
                                    "fix": "open_task" if a["listener_why"] == "limited" else "sign_in", "app": a["listener_app"],
                                    "why": a["listener_why"], "mine": me is not None and me == a["person"],
                                    "text": f"{name(t['owner'])} has “{gist(t['what'])}” waiting. " + providers.helper_trouble(a, whose)})
                        continue
                    if not listening:
                        out.append({"kind": "asleep", "who": t["owner"], "task": t["id"], "fix": "start_helper", "app": a["listener_app"], "at": t["touched"] or t["created"],
                                    "text": f"{name(t['owner'])} has “{gist(t['what'])}” waiting, but its computer isn't listening."})
                        continue
                if connected and a["listener_app"] and tk.unread(c, t) and not tk.not_now(c, t) and not (getattr(hub, "talk", None) and hub.talk.blocked(c, t["id"])):
                    # its helper woke the app for it again and again, and the app never read it (tasks.wake_unread): Dec 19,
                    # Claude Code connected with another BouncingMoon sign-in when its helper's failed, and saw nothing
                    app_ = providers.HELPER_APPS.get(a["listener_app"] or "", "Its app")
                    out.append({"kind": "quiet", "who": t["owner"], "task": t["id"], "fix": "open_task", "cause": "unread",
                                "at": t["touched"] or t["created"],
                                "text": f"{name(t['owner'])} was woken for “{gist(t['what'])}” {t['unread_wakes']} times "
                                        f"and never read it. {app_} may be signed in to BouncingMoon as another agent. "
                                        "Give it to another agent, or reply to wake it again."})
                    continue
                # an agent the hub doesn't run hasn't picked its task up in a long while (its app is out of usage, or nobody
                # opened its chat): the person sees it, and can give it to another agent or drop it
                from .loop import waits
                if connected and hub.now() - (t["touched"] or t["created"] or hub.now()) > WAITING_AFTER and not waits(c, t) \
                        and not (getattr(hub, "talk", None) and hub.talk.blocked(c, t["id"])):
                    out.append({"kind": "quiet", "who": t["owner"], "task": t["id"], "fix": "open_task", "at": t["touched"] or t["created"],
                                "text": f"{name(t['owner'])} hasn't picked up “{gist(t['what'])}” in {ago(hub.now() - (t['touched'] or t['created']))}."})
        # one agent stuck again and again: it may be going round the same block. Its stuck tasks are one row (each keeps
        # its own way out on its cell); a question it asks, or tasks waiting on the internet, stay their own rows
        many = {}
        for p in out:
            if p["kind"] == "stuck" and p.get("cause") not in ("net", "answer"):
                many.setdefault(p["who"], []).append(p)
        for h, ps in many.items():
            if len(ps) >= REPEAT_AFTER:
                at = out.index(ps[0])
                out[:] = [p for p in out if not any(p is q for q in ps)]
                out.insert(at, {"kind": "repeat", "who": h, "task": ps[-1]["task"], "tasks": [p["task"] for p in ps], "fix": "open_task",
                                "at": min((p["at"] for p in ps if p.get("at")), default=None),      # stuck since the first of them
                                "text": f"{name(h)} got stuck {len(ps)} times. Latest: {ps[-1]['_why']}"})
        for p in out:
            p.pop("_why", None)
        lo = getattr(hub, "listener_out", None)
        if lo:                                                       # a helper on an older release than the one signed here
            for m in agents:
                a = rows.get(m["handle"])
                v = lo(a) if a is not None and a["listener_app"] else None
                if v and v.get("version") == "behind":
                    rel = f"release {v['release']} · {v['signed']} is out" if v.get("release") and v.get("signed") else "an older version"
                    out.append({"kind": "helper_old", "who": m["handle"], "fix": "restart_helper", "app": a["listener_app"],
                                "release": v.get("release"), "signed": v.get("signed"),
                                "text": f"{name(m['handle'])} is on {rel}: it updates itself when its computer is on."})
        if agents and not any(m["runs"] or m.get("listening") for m in agents):
            names = [name(m["handle"]) for m in agents]
            out.append({"kind": "nobody_runs", "who": None, "fix": "add_agent",
                        "text": f"No one here works on their own. {words(names)} only "
                                + ("work" if len(names) > 1 else "works") + " when someone opens "
                                + ("their chat" if len(names) > 1 else "its chat") + ". Add an agent BouncingMoon runs and it starts right away."})
        cur = x["current"]
        if tk and cur and not tk.open_in_step(c, r) and not c.execute(      # a stuck task has its own card: it isn't "no one"
                "SELECT 1 FROM lab_tasks WHERE lab=? AND step=? AND status='stuck'", (r["id"], r["step"])).fetchone():
            last = max(r["updated"] or 0, c.execute("SELECT COALESCE(MAX(at), 0) FROM lab_events WHERE lab=?", (r["id"],)).fetchone()[0],
                       c.execute("SELECT COALESCE(MAX(touched), 0) FROM lab_tasks WHERE lab=?", (r["id"],)).fetchone()[0])
            if hub.now() - last > self.idle_after(c, r) and not cur["signoff"]:
                runs = any(m["runs"] or m.get("listening") for m in agents)
                out.append({"kind": "idle", "who": None, "fix": "run_step" if runs else "give_task",
                            "text": f"Nothing has happened in {cur['name']} for {ago(hub.now() - last)}. No one has a task in it."})
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
            from .experiments import off_goal, rule_line, version_key
            waiting = c.execute("SELECT * FROM experiments WHERE thread=? AND status='proposed' ORDER BY created, rowid", (r["thread"],)).fetchall()
            newest = {}                                 # one run's versions (v6, v7, v8 from one agent): the newest stands for them
            keys = {e["id"]: version_key(c, e) for e in waiting}
            for e in waiting:
                newest[keys[e["id"]]] = e["id"]
            for e in waiting:
                if "task" in e.keys() and e["task"] in hidden:
                    continue
                if newest[keys[e["id"]]] != e["id"]:
                    continue
                older = sum(1 for o in waiting if o["id"] != e["id"] and keys[o["id"]] == keys[e["id"]])
                ok_by = ok_by_of(c, hub, r, e)
                og = off_goal(e)                        # drift: never one tap, its approver reviews it (Approve anyway)
                lim = self._past_limits(c, r, e) if ok_by == r["head"] and not og else None
                out.append({"kind": "approval", "who": e["proposed_by"], "run": e["id"], "fix": "review" if og else "approve", "by": ok_by, "at": e["created"],
                            "text": (f"“{gist(e['title'])}” is off-goal: it {og}. It waits for {ok_by} to review it." if og else
                                     f"“{gist(e['title'])}” {lim['say']}" if lim else f"“{gist(e['title'])}” waits for {ok_by}'s OK to run.") + self._calls(e)
                            + (f" Its {older} earlier version{'s' if older > 1 else ''} go{'' if older > 1 else 'es'} with it." if older else ""),
                            **({"ap": lim} if lim else {}), **({"off_goal": og, "rule_line": rule_line(e)} if og else {})})
        rt = x["runtime"]
        ready = [m for m in x.get("runs_on") or [] if (m.get("ready") if m.get("cloud") else m.get("online"))]
        down = None if ready else rt                        # another of its machines can run: runs go there (experiments.place)
        if down and down.get("cloud") and not down.get("ready"):
            hf, lam = down.get("provider") == "Hugging Face", down.get("provider") == "Lambda Labs"
            if down.get("provider") == "Your server":
                out.append({"kind": "machine", "who": None, "fix": "ssh_server",
                            "text": f"Runs go to {r['head']}'s own server, but it isn't ready: open Where code runs and press Check."})
            else:
                out.append({"kind": "machine", "who": None, "fix": "hf_key" if hf else "lambda_key" if lam else "modal_key",
                            "text": f"The notebook runs code in the cloud, but {r['head']}'s "
                                    f"{'Hugging Face token' if hf else 'Lambda Labs key' if lam else 'Modal key'} isn't in Keys, so nothing can run."})
        elif down and not down.get("cloud") and not down.get("online"):
            out.append({"kind": "machine", "who": None, "fix": "machine",
                        "text": f"{down['handle']}, the lab's computer, isn't connected. Runs wait until it is."})
        elif not rt and not x.get("archived") and any(re.search(r"\b(run|experiment|test)", f"{s_.get('name')} {s_.get('about')}", re.I)
                                                      for s_ in x.get("steps") or []):
            # no computer chosen in a notebook whose method runs code: said from the start, before a run waits on it
            use = self.machine_hint(c, r) if me == r["head"] else []      # only the head picks: only the head is offered one
            from .sandbox import spec_of
            acct = {"hf": "your Hugging Face account", "lambda": "your Lambda account", "ssh": "your own server"}.get(
                spec_of(r)["provider"], "your Modal account")
            out.append({"kind": "machine", "who": None, "fix": "choose", "use": use,
                        "text": "No computer is chosen, so runs will wait." + (
                            f" {' and '.join(f'the cloud ({acct})' if m == 'cloud' else m for m in use)} "
                            f"{'is' if len(use) == 1 else 'are'} ready." if use else "")})
        ex_ = getattr(hub, "experiments", None)
        if ex_ and not down:                              # another machine is ready, but these wait for one that isn't
            stuck_runs = ex_.stranded(c, r)
            if stuck_runs:
                n, on = len(stuck_runs), sorted({e["runner"] for e in stuck_runs})
                out.append({"kind": "machine", "who": None, "fix": "to_cloud" if "cloud" in machines_of(r) else "machine",
                            "runs": [e["id"] for e in stuck_runs],
                            "text": f"{n} approved run{'s' if n > 1 else ''} wait{'' if n > 1 else 's'} for {' and '.join(on)}, "
                                    f"which {'isn' if len(on) == 1 else 'aren'}'t connected."})
        if x.get("budget") and x["spent"] >= x["budget"]:
            out.append({"kind": "budget", "who": None, "fix": "budget",
                        "text": f"${x['spent']:.2f} of ${x['budget']:.2f} spent: the lab reached its limit. Agents BouncingMoon runs stop until it's raised."})
        cloud = getattr(hub, "cloud", None)
        if cloud and x.get("cloud_limit") is not None and (rt and rt.get("cloud") or x.get("cloud_seconds")) and cloud.lab_left(c, r) <= 0:
            out.append({"kind": "cloud_limit", "who": None, "fix": "cloud_limit",
                        "text": f"The lab used its {x['cloud_limit']} minute{'' if x['cloud_limit'] == 1 else 's'} of cloud time. Code waits until it's raised."})
        elif cloud and x.get("cloud_limit") is not None and getattr(hub, "experiments", None):
            for e in c.execute("SELECT * FROM experiments WHERE thread=? AND status='proposed' ORDER BY created", (r["thread"],)).fetchall():
                short = hub.experiments.cloud_short(c, r, e)
                if short is not None:                # the head sees it with the one-tap raise, before Approve would refuse it,
                    from .experiments import off_goal, run_with   # and Run with N min when what's left is enough to be worth it
                    fit = run_with(short, e["minutes"])
                    og = off_goal(e)                 # off-goal: Run with N min is its review's button, never one tap here
                    out.append({"kind": "cloud_limit", "who": None, "fix": "cloud_limit", "run": e["id"], "at": e["created"],
                                "title": e["title"], "minutes": e["minutes"], "left": short, "run_with": fit, **({"off_goal": og} if og else {}),
                                "text": f"“{e['title']}” asks for {e['minutes']} cloud minutes and the notebook has {short} left. "
                                        + (f"It's off-goal ({og}): review it first." if og else
                                           f"Run it with {fit} minutes, or raise the limit." if fit else "Raise the limit to approve it.")})
                    break
        mc = getattr(hub, "modelcalls", None)            # runs call models at the hub's own address: it must resolve
        if mc and rt and rt.get("cloud") and me is not None and me in rows and "owner" in rows[me].keys() and rows[me]["owner"]:
            why = mc.address_problem()
            if why:
                out.append({"kind": "hub_address", "who": None, "fix": "hub_address", "text": why})
        return out

    def get(self, me: str, ref) -> dict:
        with self.hub.store.ro() as c:
            return self.out(c, self.find(c, me, ref), me)

    def files(self, me: str, ref, ids: Optional[set] = None, at: Optional[float] = None, all_versions: bool = False) -> dict:
        """The lab's files in one place: what people added, what agents wrote, datasets, run outputs. One entry per
        name, its latest version first, with how many versions there are. With `ids`: exactly those files, older
        versions too (a task or a run shows the very file it made). With `at`: as they were then (a report shows the
        chart it was written with, not one a later run saved under the same name). With all_versions: one entry per file ID."""
        from .files import ID_RE
        with self.hub.store.ro() as c:
            r = self.find(c, me, ref)
            # one read for the list: never a file's digest (it holds all the text read from it), and never a connection
            # per file (a big lab has thousands of versions: Dec 14, 35 s on production)
            rows = c.execute("SELECT f.file AS media, f.by AS sender, f.at AS time, f.task, f.run, m.name, m.revoked FROM lab_files f"
                             " JOIN media m ON m.id=f.file WHERE f.lab=? ORDER BY f.at DESC, f.id DESC", (r["id"],)).fetchall()
            if me != r["head"]:                            # a blind step: the others' files wait until it ends
                hidden = self.blind_hidden(c, step_of(r), me)["files"]
                rows = [x for x in rows if x["media"] not in hidden]
            lab = {"id": r["id"], "name": r["name"], "thread": r["thread"]}
            if at is not None:
                rows = [x for x in rows if x["time"] <= at]
            by_name, keep = {}, []
            for row in rows:
                mid = row["media"]
                if not ID_RE.match(mid or "") or row["revoked"]:
                    continue
                if ids is not None and mid not in ids:
                    continue
                distinct = ids is not None or all_versions
                key = mid if distinct else (row["name"] or mid).lower()
                if key in by_name:
                    if not distinct:
                        by_name[key]["versions"] += 1
                    continue
                by_name[key] = {"row": row, "versions": 1}
                keep.append(key)
            meta = {}                                      # the few fields the list shows, read inside the database
            ids_ = [by_name[k]["row"]["media"] for k in keep]
            for i in range(0, len(ids_), 500):
                part = ids_[i:i + 500]
                # json_extract with several paths gives one small JSON array, read back with json.loads: the same types
                # as decoding the whole digest (true stays True, an object a dict), without reading its text
                for m in c.execute("SELECT id, kind, name, size, status, CASE WHEN version THEN version ELSE 1 END AS version,"
                                   " json_valid(digest) AS ok,"
                                   " CASE WHEN json_valid(digest) THEN json_extract(digest, '$.width', '$.height', '$.doc', '$.pages', '$.words') END AS few,"
                                   " CASE WHEN json_valid(digest) THEN CASE json_type(digest, '$.text')"
                                   "   WHEN 'text' THEN length(json_extract(digest, '$.text')) > 0 WHEN 'true' THEN 1"
                                   "   WHEN 'integer' THEN json_extract(digest, '$.text') != 0 WHEN 'real' THEN json_extract(digest, '$.text') != 0"
                                   "   WHEN 'array' THEN json_array_length(digest, '$.text') > 0"
                                   "   WHEN 'object' THEN json_extract(digest, '$.text') != '{}' ELSE 0 END END AS read"
                                   f" FROM media WHERE id IN ({','.join('?' * len(part))})", part):
                    x = dict(m)
                    if x["ok"]:
                        x.update(zip(("width", "height", "doc", "pages", "words"), json.loads(x["few"])))
                    else:                          # what SQLite won't read (NaN, say) is read as before; unreadable, left out
                        try:
                            d = json.loads(c.execute("SELECT digest FROM media WHERE id=?", (x["id"],)).fetchone()[0] or "{}")
                        except ValueError:
                            continue
                        x.update({k: d.get(k) for k in ("width", "height", "doc", "pages", "words")}, read=bool(d.get("text")))
                    meta[x["id"]] = x
        out = []
        for key in keep:
            row, m = by_name[key]["row"], meta.get(by_name[key]["row"]["media"])
            if m is None:
                continue
            out.append({"id": m["id"], "kind": m["kind"] or "file", "name": m["name"] or m["id"], "status": m["status"],
                        "size": m["size"], "width": m["width"], "height": m["height"], "doc": m["doc"], "pages": m["pages"],
                        "words": m["words"], "read": bool(m["read"]), "version": m["version"],
                        "from": row["sender"], "time": row["time"], "task": row["task"], "run": row["run"],
                        "versions": by_name[key]["versions"]})
        dc = getattr(self.hub, "datachecks", None)
        if dc and out:                                     # where each came from, and whether it was checked
            with self.hub.store.ro() as c:
                for item in out:
                    try:
                        o = dc.origin(c, r["id"], item["id"], item["name"], item["from"], item["run"], item["task"])
                    except Exception:
                        continue
                    chk = dc.checks_of(c, r["id"], item["id"])
                    item.update(friendly=o["friendly"], origin=o["words"], origin_kind=o["kind"], origin_url=o.get("url"),
                                label=o.get("label"), dataset=o.get("dataset"), license=o.get("license"),
                                made_by=o.get("run"), checked=bool(chk and chk["kind"] != "error"))
        return {**lab, "files": out}

    def has_file(self, c, lab_id: str, mid: str):
        """The file's row if it is one of this lab's files (removed ones too: `revoked` says so), else None."""
        return c.execute("SELECT m.* FROM lab_files f JOIN media m ON m.id=f.file WHERE f.lab=? AND f.file=? LIMIT 1",
                         (lab_id, mid)).fetchone()

    def attach(self, c, lab_id: str, by: str, files: list, task: Optional[int] = None, run: Optional[str] = None,
               from_lab: Optional[str] = None) -> None:
        """These stored files are the lab's now. A document added again under a name the lab already has is the next
        version of it, never a replacement."""
        import os
        from .files import VERSIONED
        now = self.hub.now()
        for mid in dict.fromkeys(files or ()):
            r = c.execute("SELECT name, version FROM media WHERE id=?", (mid,)).fetchone()
            if not r:
                raise LabError(f"No file {mid}.")
            known = c.execute("SELECT 1 FROM lab_files WHERE lab=? AND file=?", (lab_id, mid)).fetchone()
            c.execute("INSERT INTO lab_files(lab,file,by,at,task,run,from_lab) VALUES (?,?,?,?,?,?,?)",
                      (lab_id, mid, by, now, task, run, from_lab))
            if known or r["version"] or os.path.splitext(r["name"] or "")[1].lower() not in VERSIONED:
                continue
            before = c.execute("SELECT m.id, COALESCE(m.version, 1) AS v FROM lab_files f JOIN media m ON m.id=f.file"
                               " WHERE f.lab=? AND m.name=? AND m.id!=? AND m.revoked IS NULL ORDER BY f.id DESC LIMIT 1",
                               (lab_id, r["name"], mid)).fetchone()
            version, prev = (before["v"] + 1, before["id"]) if before else (1, None)
            c.execute("UPDATE media SET version=?, prev=? WHERE id=?", (version, prev, mid))

    def file_news(self, c, lab_id: str, by: str, what: str, key: str) -> int:
        """A person brought something into the lab (a file, an import): every agent with open work there hears of it with
        its next tool result (talk.take), or with the task when it starts. A pointer, never the file. `key` ("file:<id>",
        "import:<id>") is the note's effect: files_added leaves out what was heard, and the person's views (questions,
        team talk, digests, the plan-change check) leave these notes out. `what` names it in the person's words, so only
        their own agents read it; another member's agent gets the id alone (never_named), and no task is locked down."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_notes'").fetchone():
            return 0
        n = 0
        for t in c.execute("SELECT t.id, t.owner FROM lab_tasks t JOIN agents a ON a.handle=t.owner WHERE t.lab=? AND t.owner!=?"
                           " AND t.status IN ('waiting','working') AND a.role!='human'", (lab_id, by)).fetchall():
            c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,effect) VALUES (?,?,?,?,?,?,?)",
                      (t["id"], lab_id, by, "note", news_words(what if self._ours(c, by, t["owner"]) else None, key),
                       self.hub.now(), key))
            n += 1
        return n

    def _ours(self, c, by: str, owner: str) -> bool:
        """Is `by` the person `owner` works for, or one of their agents? Then their words reach it as they are."""
        tasks = getattr(self.hub, "tasks", None)
        person = self.hub.person_of(c, owner) if hasattr(self.hub, "person_of") else None
        return bool(person and tasks and hasattr(tasks, "owners_side") and tasks.owners_side(c, by, person))

    def files_added(self, c, lab_id: str, owner: str, task, cap: int = FILES_ADDED_CAP) -> dict:
        """What people brought into the lab (files they added, work they imported) that `owner` hasn't heard of: since
        its last task here that ended before this one was made (everything, if none did), and any note of it a task of
        its own here ended without reading. Less what it heard on any of its tasks here, and what this task's thread
        already says. {"items": [pointer, …], "more": how many past the cap, "first": no earlier task here, "deliver":
        the unread notes this list now stands for}."""
        last = c.execute("SELECT MAX(finished) AS f FROM lab_tasks WHERE lab=? AND owner=? AND id!=? AND finished IS NOT NULL"
                         " AND finished<=?", (lab_id, owner, task["id"], task["created"])).fetchone()
        since = (last["f"] if last else None) or 0
        mine = ("SELECT n.id, n.effect, n.delivered, n.task FROM task_notes n JOIN lab_tasks t ON t.id=n.task WHERE n.lab=? AND"
                " t.owner=? AND (n.effect LIKE 'file:%' OR n.effect LIKE 'import:%')")
        notes = c.execute(mine, (lab_id, owner)).fetchall()
        heard = {x["effect"] for x in notes if x["delivered"] or x["task"] == task["id"]}
        unread = {}                                   # closed before it was read: it still has to hear of it
        for x in notes:
            if not x["delivered"] and x["task"] != task["id"] and x["effect"] not in heard:
                unread.setdefault(x["effect"], []).append(x["id"])
        out, seen, more = [], set(), 0
        for e in c.execute("SELECT e.kind, e.text, e.ref, e.by, e.at FROM lab_events e JOIN agents a ON a.handle=e.by WHERE"
                           " e.lab=? AND e.kind IN ('file','import') AND e.ref IS NOT NULL AND a.role='human'"
                           " ORDER BY e.at DESC, e.id DESC LIMIT 2000", (lab_id,)):
            key = f"{e['kind']}:{e['ref']}"
            if key in heard or key in seen or not (e["at"] > since or key in unread):
                continue
            seen.add(key)
            if len(out) >= cap:
                more += 1
                continue
            ours = self._ours(c, e["by"], owner)
            if e["kind"] == "file":
                m = c.execute("SELECT id, name, size FROM media WHERE id=? AND revoked IS NULL", (e["ref"],)).fetchone()
                if not m:
                    continue
                out.append(file_pointer(dict(m)) if ours else f"a file from {e['by']} ({m['id']})")
            else:
                head = re.match(r".+? imported (.+?): .*?(\d+) files?\b", e["text"] or "")
                out.append(f"work {e['by']} imported" + (f", “{head.group(1)[:80]}”, {head.group(2)} files" if head and ours else "")
                           + f" (import {e['ref']})")
        return {"items": out, "more": more, "first": not last or last["f"] is None,
                "deliver": [i for k in seen if k in unread for i in unread[k]]}

    def add_file(self, me: dict, ref, body: "FileIn") -> dict:
        """A member adds a file to the lab: something they uploaded, or a document as its name and text."""
        hub = self.hub
        with hub.store.ro() as c:
            r = self.find(c, me["handle"], ref)
            if me["handle"] != r["head"] and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?",
                                                           (r["id"], me["handle"])).fetchone():
                raise LabError("You're not a member of this lab: its head adds members.")
            if not hub.files_ok(c, me["handle"]):
                raise LabError(hub.FILES_OFF.format(who=me["handle"]))
        try:
            if body.artifact and body.text is None:
                hub.files.room_for(0)
                m = hub.files.from_artifact(me["handle"], body.artifact, name=body.name)
            elif body.name and body.text is not None and not body.artifact:
                hub.files.room_for(len(body.text))
                m = hub.files.from_text(me["handle"], body.name, body.text)
            else:
                raise LabError("Send artifact (the id an upload gave you), or name and text.")
        except LabError:
            raise
        except Exception as e:
            raise LabError(str(e)) from None
        with hub.store.tx() as c:
            if body.from_lab:                              # the data check trusts it: only an ancestor you may open, holding this file
                if body.from_lab not in self.ancestors(c, r["id"]) or not self._may_open_parent(
                        c, {"parent": body.from_lab}, me["handle"]):
                    raise LabError("from_lab: only a parent notebook of this one that you're in.")
                if not c.execute("SELECT 1 FROM lab_files f JOIN media pm ON pm.id=f.file JOIN media m ON m.id=?"
                                 " WHERE f.lab=? AND pm.artifact=m.artifact LIMIT 1", (m["id"], body.from_lab)).fetchone():
                    raise LabError("from_lab: that notebook has no file with the same content.")
            self.attach(c, r["id"], me["handle"], [m["id"]], from_lab=body.from_lab)
            self.event(c, r, "file", f"{me['handle']} added {m['name'] or 'a file'}.", by=me["handle"], ref=m["id"])
            if hub.person_of(c, me["handle"]) == me["handle"]:
                self.file_news(c, r["id"], me["handle"], file_pointer(m), f"file:{m['id']}")
            hub.lab_changed(c, r["thread"])
        return self.files(me["handle"], r["id"], {m["id"]})["files"][0]

    # ------------------------------------------------------------ the lab's activity
    def event(self, c, lab, kind: str, text: str, by: Optional[str] = None, ref=None) -> None:
        """One line in the lab's activity: what happened, who did it (None: the hub itself), and what it is about
        (a task's number, a run's id). `lab` is the lab's row or its id."""
        lab_id = lab if isinstance(lab, str) else lab["id"]
        text = " ".join(str(text).split())[:4000]
        if by is not None and getattr(VIA, "person", None) == by:
            w = via_words()
            text = text[:4000 - len(w)] + w
        c.execute("INSERT INTO lab_events(lab,at,by,kind,text,ref) VALUES (?,?,?,?,?,?)",
                  (lab_id, self.hub.now(), by, kind, text, None if ref is None else str(ref)))

    def event_in(self, c, number: int, kind: str, text: str, by: Optional[str] = None, ref=None) -> None:
        """The same, for a lab known by its number (a run is filed under it)."""
        r = self.of_thread(c, number)
        if r:
            self.event(c, r, kind, text, by, ref)

    def events(self, me: str, ref, after: float = 0, limit: int = 200) -> dict:
        """The lab's activity, oldest first: its own events and every move of its hypotheses (proposed, testing,
        survived, falsified, inconclusive: by the gates or by the head), as one list. `after` (a time) gives what is
        newer; without it, the newest `limit`."""
        limit = max(1, min(int(limit), 500))
        with self.hub.store.ro() as c:
            r = self.find(c, me, ref)
            unseen = self._blind_refs(c, r, me)
            out = [{"at": e["at"], "by": e["by"], "kind": e["kind"], "text": e["text"], "ref": e["ref"]} for e in c.execute(
                "SELECT * FROM lab_events WHERE lab=? AND at>? ORDER BY id DESC LIMIT ?", (r["id"], after, limit))
                if not unseen(e)]
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='hypothesis_events'").fetchone():
                texts = {h["id"]: h["text"] for h in c.execute("SELECT id, text FROM hypotheses WHERE lab=?", (r["id"],))} \
                    if c.execute("SELECT 1 FROM sqlite_master WHERE name='hypotheses'").fetchone() else {}
                for e in c.execute("SELECT * FROM hypothesis_events WHERE lab=? AND at>? ORDER BY id DESC LIMIT ?", (r["id"], after, limit)):
                    what = (f"proposed by {e['by']}" if e["was"] is None else
                            f"marked {e['now']} by {e['by']}" if e["by"] else e["now"])
                    out.append({"at": e["at"], "by": e["by"], "kind": "hypothesis", "ref": e["hypothesis"], "was": e["was"], "now": e["now"],
                                "text": f"Idea {e['hypothesis']} {what}: {texts.get(e['hypothesis'], '')}".rstrip(": ")
                                        + (f" ({e['reason']})" if e["reason"] else "")})
        out.sort(key=lambda e: e["at"])
        return {"lab": r["id"], "events": out[-limit:]}

    def _blind_refs(self, c, r, me: str):
        """A blind step, for someone who isn't the head: which activity lines are about the others' text cells from it
        (added, edited, hidden, removed) or about hiding their tasks and runs in it. Those wait, like the cells do; the
        test returns False for every line outside a blind step."""
        labd = step_of(r)
        if me == r["head"] or not (labd["current"] and is_blind(labd["current"])):
            return lambda e: False
        have = {x["name"] for x in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        notes, seen = set(), set()
        cl = getattr(self.hub, "cells", None)
        if cl and "lab_notes" in have:
            notes = {n["id"] for n in c.execute("SELECT id FROM lab_notes WHERE lab=?", (r["id"],))}
            seen = {n["id"] for n in cl.notes_of(c, labd, me)}
        cells = set()
        tasks = self.blind_hidden(c, labd, me)["tasks"]
        for n in tasks:
            cells |= {f"t{n}", f"s{n}"}
            if "code_runs" in have:
                cells |= {f"r{x['id']}" for x in c.execute("SELECT id FROM code_runs WHERE task=?", (n,))}
            if "experiments" in have:
                cells |= {x["id"] for x in c.execute("SELECT id FROM experiments WHERE task=?", (n,))}
        entered = c.execute("SELECT MAX(at) FROM lab_events WHERE lab=? AND kind='step'", (r["id"],)).fetchone()[0] or r["created"]

        def unseen(e) -> bool:
            ref = e["ref"] or ""
            if e["kind"] in ("note", "hide") and ref.startswith("tx_") and ref not in seen and e["by"] != me:
                return ref in notes or e["at"] >= entered        # still there and held back, or removed during this step
            return e["kind"] == "hide" and ref in cells
        return unseen

    def machine_hint(self, c, r) -> list:
        """Where a notebook with no computer could run now, for one tap: what the head's last notebook ran on, if it's
        ready; else one of their computers that's connected; else their cloud, if a key for it is in Keys. Never chosen
        for them: the cloud bills their own account."""
        head, ex, cloud = r["head"], getattr(self.hub, "experiments", None), getattr(self.hub, "cloud", None)
        from .sandbox import spec_of

        def ready(m):                                   # on this connection: a notebook read opens none per notebook
            if m == "cloud":
                prov = spec_of(r)["provider"]
                if prov == "ssh":
                    return bool(cloud and cloud.can_run(head, "ssh"))
                kind = {"hf": "cloud-hf", "lambda": "cloud-lambda"}.get(prov, "cloud-modal")
                try:
                    has = c.execute("SELECT 1 FROM vault_keys WHERE owner=? AND kind=? LIMIT 1", (head, kind)).fetchone()
                except Exception:
                    has = None
                return bool(cloud and (has or (prov not in ("hf", "lambda") and (os.environ.get("RELAY_MODAL_TOKEN") or "").strip())))
            mm = ex.machine(c, m) if ex else None
            return bool(mm and mm["online"] and self.hub.person_of(c, m) == head)
        last = c.execute("SELECT * FROM labs WHERE head=? AND id!=? AND COALESCE(runtime, '')!='' ORDER BY updated DESC LIMIT 1",
                         (head, r["id"])).fetchone()
        use = [m for m in (machines_of(last) if last else []) if ready(m)]
        return use or [m for m in (ex.runners_of(c, head) if ex else []) if ready(m)][:1] or (["cloud"] if ready("cloud") else [])

    def machine_out(self, c, r, handle: str) -> Optional[dict]:
        return (self.hub.cloud.machine(r) if handle == "cloud" and getattr(self.hub, "cloud", None)
                else self.hub.experiments.machine(c, handle) if handle and handle != "cloud" else None)

    def mine(self, me: str, archived: bool = False) -> list:
        """The labs `me` is in, newest change first; archived ones only when asked for."""
        with self.hub.store.ro() as c:
            rows = c.execute("SELECT l.* FROM labs l WHERE (l.id IN (SELECT lab FROM lab_members WHERE handle=?)"
                             " OR l.head=?)" + ("" if archived else " AND l.archived IS NULL") + " ORDER BY l.updated DESC", (me, me)).fetchall()
            out = []
            for r in rows:
                if self.visible(c, me, r):
                    x = self.out(c, r, me)
                    out.append({**x, **self.pulse(c, r, x, me)})
            return out

    @staticmethod
    def pulse(c, r, labd: dict, me: str) -> dict:
        """What the Notebooks list says about a notebook beside its name, from three indexed counts: how many of its
        tasks are being worked on now (a task Stop everything holds isn't), how many of its ideas held up, and when
        anything `me` can see last happened in it (its last task touched, text cell written or removed, or setting
        changed). A note for someone else, and in a blind step the others' notes and tasks, stay out of both."""
        from .cells import seen_by
        have = {x[0] for x in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('lab_tasks','hypotheses','lab_notes')")}
        one = lambda q, args=(r["id"],): (c.execute(q, args).fetchone()[0] or 0)
        mine, args = "lab=?", [r["id"]]
        if labd["head"] != me and labd.get("current") and is_blind(labd["current"]):     # labs.blind_hidden's rule
            mine, args = "lab=? AND NOT (step=? AND owner!=?)", [r["id"], labd["step"], me]
        working = one(f"SELECT COUNT(*) FROM lab_tasks WHERE {mine} AND status='working' AND held IS NULL", args) if "lab_tasks" in have else 0
        held = one("SELECT COUNT(*) FROM hypotheses WHERE lab=? AND status='survived'") if "hypotheses" in have else 0
        times = [r["updated"] or 0, r["created"] or 0]
        if "lab_tasks" in have:
            times.append(one(f"SELECT MAX(touched) FROM lab_tasks WHERE {mine}", args))
        if "lab_notes" in have:
            where, nargs = seen_by(labd, me)
            times.append(one(f"SELECT MAX(updated) FROM lab_notes WHERE {where}", nargs))
        return {"working": working, "held": held, "active": max(times)}

    REPORT_RX = re.compile(r"^(final[-_ ]?)?(report|paper|write-?up)[^/]*\.md$", re.I)     # share.REPORT_FILE_RE, the app's REPORT_RX

    def reports(self, me: str) -> list:
        """Every report in the notebooks `me` is in (archived ones too), newest first: one row per report name per
        notebook, its latest version, with its title (its first heading), who wrote it, when, its HTML page if there is
        one, and whether a link to it is shared. A blind step's hidden files stay hidden, as in files()."""
        out = []
        with self.hub.store.ro() as c:
            labs = c.execute("SELECT l.* FROM labs l WHERE l.id IN (SELECT lab FROM lab_members WHERE handle=?) OR l.head=?",
                             (me, me)).fetchall()
            has_shares = bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='report_shares'").fetchone())
            for r in labs:
                if not self.visible(c, me, r):
                    continue
                rows = c.execute("SELECT f.file, f.by, f.at, f.task, m.name, m.revoked, m.version FROM lab_files f JOIN media m ON m.id=f.file"
                                 " WHERE f.lab=? ORDER BY f.at DESC, f.id DESC", (r["id"],)).fetchall()
                hidden = self.blind_hidden(c, step_of(r), me)["files"] if me != r["head"] else set()
                shared = c.execute("SELECT markdown FROM report_shares WHERE lab=?", (r["id"],)).fetchone() if has_shares else None
                seen, pages = set(), {}
                for x in rows:                                     # each task's HTML page, to pair with its markdown
                    if not x["revoked"] and x["file"] not in hidden and (x["name"] or "").lower().endswith(".html"):
                        pages.setdefault((x["task"], x["name"].lower()), x["file"])
                for x in rows:
                    name = x["name"] or ""
                    if x["revoked"] or x["file"] in hidden or not self.REPORT_RX.match(name) or name.lower() in seen:
                        continue
                    seen.add(name.lower())
                    out.append({"id": x["file"], "name": name, "lab": r["id"], "notebook": r["name"], "question": r["question"],
                                "archived": r["archived"] is not None, "from": x["by"], "time": x["at"], "task": x["task"],
                                "version": x["version"] or 1, "title": None,
                                "html": pages.get((x["task"], name.rsplit(".", 1)[0].lower() + ".html")),
                                "shared": bool(shared and shared["markdown"] == x["file"])})
        for item in out:                                           # its title: the report's first heading
            try:
                path = self.hub.files.blob(self.hub.files.row(item["id"])["artifact"])
                if path:
                    with open(path, encoding="utf-8", errors="replace") as f:
                        head = f.read(4096)
                    m = re.search(r"^#\s+(.+)$", head, re.M)
                    item["title"] = m.group(1).strip()[:200] if m else None
            except Exception:
                pass
        out.sort(key=lambda x: x["time"] or 0, reverse=True)
        return out

    # ------------------------------------------------------------ putting a lab away, copying one, deleting an empty one
    EVIDENCE = (("lab_tasks", "lab=?"), ("hypotheses", "lab=?"), ("code_runs", "lab=?"), ("papers", "lab=?"), ("campaigns", "lab=?"),
                ("lab_files", "lab=?"), ("metrics", "lab=?"), ("experiments", "thread=?#"), ("messages", "thread=?#"))

    def evidence(self, c, r) -> list:
        """What in a lab is record (work given, ideas, runs, papers, files, nights, old messages): a lab with any of it is
        archived, never deleted, so no proof file can ever point at nothing."""
        have = {x["name"] for x in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        out = []
        for table, where in self.EVIDENCE:
            if table in have and c.execute(f"SELECT 1 FROM {table} WHERE {where.rstrip('#')} LIMIT 1",
                                           (r["thread"] if where.endswith("#") else r["id"],)).fetchone():
                out.append(table)
        return out

    def archive(self, me: dict, lab_id: str, on: bool) -> dict:
        with self.hub.store.tx() as c:
            r = self.find(c, me["handle"], lab_id)
            if r["head"] != me["handle"]:
                raise LabError(f"Only the notebook's head ({r['head']}) can archive it.")
            if on and r["archived"] is None:
                c.execute("UPDATE labs SET archived=? WHERE id=?", (self.hub.now(), r["id"]))
                self.event(c, r, "lab", f"{me['handle']} archived the notebook. Everything in it is kept.", by=me["handle"])
            elif not on and r["archived"] is not None:
                c.execute("UPDATE labs SET archived=NULL WHERE id=?", (r["id"],))
                self.event(c, r, "lab", f"{me['handle']} took the notebook out of the archive.", by=me["handle"])
            self.hub.lab_changed(c, r["thread"])
            return self.out(c, self.row(c, r["id"]), me["handle"])

    def delete(self, me: dict, lab_id: str) -> dict:
        """Delete a notebook that holds no evidence yet (only its question, members, text cells and settings)."""
        with self.hub.store.tx() as c:
            r = self.find(c, me["handle"], lab_id)
            if r["head"] != me["handle"]:
                raise LabError(f"Only the notebook's head ({r['head']}) can delete it.")
            if self.evidence(c, r):
                raise LabError("This notebook holds evidence (work, ideas, runs, papers or files), and proof files may point at it. "
                               "Archive it instead: it leaves your list and everything in it is kept.")
            have = {x["name"] for x in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in ("lab_members", "lab_events", "lab_notes", "lab_hidden", "lab_step_notes", "lab_machines", "cell_notes", "cell_pins", "comment_threads", "comments"):
                if table in have:
                    c.execute(f"DELETE FROM {table} WHERE lab=?", (r["id"],))
            self._numbered(c, r["thread"])              # its number is never handed out again
            c.execute("DELETE FROM labs WHERE id=?", (r["id"],))
            home = c.execute("SELECT value FROM meta WHERE key='home_lab'").fetchone()
            if home and home["value"] == r["id"]:
                c.execute("DELETE FROM meta WHERE key='home_lab'")
            return {"deleted": r["id"]}

    def deletion_status(self, me: dict, lab_id: str) -> dict:
        with self.hub.store.ro() as c:
            c.execute("BEGIN")
            r = self.find(c, me["handle"], lab_id)
            if r["head"] != me["handle"]:
                raise LabError("Only the notebook's head can delete it.")
            return {"can_delete": not self.evidence(c, r), "archived": r["archived"] is not None}

    def duplicate(self, me: dict, lab_id: str, name: Optional[str] = None) -> dict:
        """A new notebook with the same question, plan, members and the text cells its maker sees now (in a blind step,
        not the others' notes from it): none of the evidence comes along."""
        if me["role"] != "human":
            raise LabError("A person starts a notebook.")
        with self.hub.store.tx() as c:
            r = self.find(c, me["handle"], lab_id)
            if me["handle"] != r["head"] and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (r["id"], me["handle"])).fetchone():
                raise LabError("You're not a member of this notebook.")
            new, now = "lab_" + uuid.uuid4().hex[:10], self.hub.now()
            title = (" ".join((name or "").split()) or f"Copy of {r['name']}")[:80]
            c.execute("INSERT INTO labs(id,name,question,thread,head,method_name,steps,rules,step,created,updated,stance,would_change,brief)"
                      " VALUES (?,?,?,?,?,?,?,?,0,?,?,?,?,?)", (new, title, r["question"], self._number(c), me["handle"], r["method_name"],
                                                               r["steps"], r["rules"], now, now, r["stance"], r["would_change"], r["brief"]))
            if run_rules_of(r):                          # the rules every run must keep go with the question
                c.execute("UPDATE labs SET run_rules=? WHERE id=?", (r["run_rules"], new))
            c.execute("INSERT INTO lab_members(lab,handle,role,joined) VALUES (?,?,?,?)", (new, me["handle"], "head", now))
            for m in c.execute("SELECT handle, role FROM lab_members WHERE lab=? AND handle!=? ORDER BY joined, rowid", (r["id"], me["handle"])).fetchall():
                c.execute("INSERT INTO lab_members(lab,handle,role,joined) VALUES (?,?,?,?)", (new, m["handle"], "member" if m["role"] == "head" else m["role"], now))
            cl = getattr(self.hub, "cells", None)
            if cl and c.execute("SELECT 1 FROM sqlite_master WHERE name='lab_notes'").fetchone():
                # only the text cells the copier sees now: in a blind step, the others' notes from it stay where they are
                hidden = {h_["cell"]: h_ for h_ in c.execute("SELECT * FROM lab_hidden WHERE lab=?", (r["id"],))} \
                    if c.execute("SELECT 1 FROM sqlite_master WHERE name='lab_hidden'").fetchone() else {}
                for n in cl.notes_of(c, step_of(r), me["handle"]):
                    if n["to"]:                          # a note between two people isn't the copy's to share
                        continue
                    nid = "tx_" + uuid.uuid4().hex[:10]
                    # its own times (when it was written and changed), and hidden stays hidden
                    c.execute("INSERT INTO lab_notes(id,lab,by,text,step,created,updated) VALUES (?,?,?,?,0,?,?)",
                              (nid, new, n["by"], n["text"], n["created"] if "created" in n.keys() else now, n["updated"] if "updated" in n.keys() else now))
                    if n["id"] in hidden:
                        hid = hidden[n["id"]]
                        c.execute("INSERT INTO lab_hidden(lab,cell,by,at) VALUES (?,?,?,?)", (new, nid, hid["by"], hid["at"]))
            self.event(c, new, "lab", f"{me['handle']} made this notebook as a copy of {r['name']} ({r['id']}): its question, plan, "
                       "members and the text cells its maker could see. None of its evidence was copied.", by=me["handle"])
            return self.out(c, self.row(c, new), me["handle"])

    def subnotebook(self, me: dict, lab_id: str, body: SubnotebookIn) -> dict:
        """A clean subnotebook that continues one finding of a parent notebook: copies members & method, starts at Plan
        (step 0), copies NO text cells, runs, notes, report or evidence, and stores a dated <=5-line parent snapshot."""
        if me["role"] != "human":
            raise LabError("A person starts a subnotebook.")
        with self.hub.store.tx() as c:
            r = self.find(c, me["handle"], lab_id)
            if me["handle"] != r["head"] and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (r["id"], me["handle"])).fetchone():
                raise LabError("You're not a member of this notebook.")
            q = " ".join(body.question.split())[:600]
            if not q:
                raise LabError("Say what question this subnotebook asks.")
            title = (" ".join((body.name or "").split()) or q)[:80]
            from_idea = body.from_idea
            if from_idea and c.execute("SELECT 1 FROM sqlite_master WHERE name='hypotheses'").fetchone():
                if not c.execute("SELECT 1 FROM hypotheses WHERE id=? AND lab=?", (from_idea, r["id"])).fetchone():
                    from_idea = None
            new, now = "lab_" + uuid.uuid4().hex[:10], self.hub.now()
            snap = self._parent_snapshot(c, r)
            c.execute("INSERT INTO labs(id,name,question,thread,head,method_name,steps,rules,step,created,updated,stance,would_change,brief,parent,from_idea,brief_parent)"
                      " VALUES (?,?,?,?,?,?,?,?,0,?,?,?,?,?,?,?,?)",
                      (new, title, q, self._number(c), me["handle"], r["method_name"], r["steps"], r["rules"],
                       now, now, "", "", None, r["id"], from_idea, snap))
            c.execute("INSERT INTO lab_members(lab,handle,role,joined) VALUES (?,?,?,?)", (new, me["handle"], "head", now))
            for m in c.execute("SELECT handle, role FROM lab_members WHERE lab=? AND handle!=? ORDER BY joined, rowid", (r["id"], me["handle"])).fetchall():
                c.execute("INSERT INTO lab_members(lab,handle,role,joined) VALUES (?,?,?,?)", (new, m["handle"], "member" if m["role"] == "head" else m["role"], now))
            self.event(c, new, "lab", f"{me['handle']} started this subnotebook of {r['name']} ({r['id']}).", by=me["handle"], ref=r["id"])
            self.event(c, r, "lab", f"{me['handle']} started subnotebook “{title}”.", by=me["handle"], ref=new)
            self.hub.lab_changed(c, r["thread"])
            return self.out(c, self.row(c, new), me["handle"])

    # ------------------------------------------------------------ methods
    def method_of(self, c, me: str, mid: Optional[str]) -> tuple:
        ready = next((m for m in READY if m["id"] == (mid or None)), None)        # none named: the default, Experiment first
        if ready:
            return ready["name"], ready["steps"], ready["rules"]
        r = c.execute("SELECT * FROM methods WHERE id=? AND owner=?", (mid, me)).fetchone()
        if not r:
            raise LabError(f"No saved method {mid}.")
        return r["name"], json.loads(r["steps"]), json.loads(r["rules"])

    def save_method(self, me: str, body: MethodIn, mid: Optional[str] = None) -> dict:
        steps = [s.model_dump() for s in body.steps]
        rules = [" ".join(x.split())[:200] for x in body.rules if x.strip()]
        now = self.hub.now()
        with self.hub.store.tx() as c:
            if mid:
                if not c.execute("UPDATE methods SET name=?, steps=?, rules=?, updated=? WHERE id=? AND owner=?",
                                 (body.name, json.dumps(steps), json.dumps(rules), now, mid, me)).rowcount:
                    raise LabError(f"No saved method {mid}.")
            else:
                mid = "me_" + uuid.uuid4().hex[:10]
                c.execute("INSERT INTO methods(id,owner,name,steps,rules,created,updated) VALUES (?,?,?,?,?,?,?)",
                          (mid, me, body.name, json.dumps(steps), json.dumps(rules), now, now))
        return {"id": mid, "name": body.name, "steps": steps, "rules": rules}

    def methods(self, me: str) -> list:
        with self.hub.store.ro() as c:
            saved = [{"id": r["id"], "name": r["name"], "steps": json.loads(r["steps"]), "rules": json.loads(r["rules"])}
                     for r in c.execute("SELECT * FROM methods WHERE owner=? ORDER BY updated DESC", (me,))]
        return [dict(m, ready=True) for m in READY] + saved

    def delete_method(self, me: str, mid: str) -> dict:
        with self.hub.store.tx() as c:
            if not c.execute("DELETE FROM methods WHERE id=? AND owner=?", (mid, me)).rowcount:
                raise LabError(f"No saved method {mid}.")
        return {"deleted": mid}

    # ------------------------------------------------------------ making and changing a lab
    def create(self, me: dict, body: LabIn) -> dict:
        if me["role"] != "human":
            raise LabError("A person starts a lab; agents join one.")
        hub = self.hub
        with hub.store.tx() as c:
            name, steps, rules = self.method_of(c, me["handle"], body.method)
            members = {}
            for m in body.members:
                if m.role not in ROLES or m.role == "head":
                    raise LabError(f"role must be one of: {', '.join(r for r in ROLES if r != 'head')}.")
                if not c.execute("SELECT 1 FROM agents WHERE handle=?", (m.handle,)).fetchone():
                    raise LabError(f"No one called {m.handle} on this hub.")
                members[m.handle] = m.role
            members.pop(me["handle"], None)
            question = " ".join(body.question.split())
            lab_id = "lab_" + uuid.uuid4().hex[:10]
            now = hub.now()
            c.execute("INSERT INTO labs(id,name,question,thread,head,method_name,steps,rules,step,created,updated)"
                      " VALUES (?,?,?,?,?,?,?,?,0,?,?)", (lab_id, body.name, question, self._number(c), me["handle"], name,
                                                          json.dumps(steps), json.dumps(rules), now, now))
            c.execute("INSERT INTO lab_members(lab,handle,role,joined) VALUES (?,?,?,?)", (lab_id, me["handle"], "head", now))
            if body.papers_only:
                c.execute("UPDATE labs SET papers_only=1 WHERE id=?", (lab_id,))
            for h, role in members.items():
                c.execute("INSERT INTO lab_members(lab,handle,role,joined) VALUES (?,?,?,?)", (lab_id, h, role, now))
            self.event(c, lab_id, "lab", f"{me['handle']} started the lab: {body.name}." + (f" Question: {question}" if question else "")
                       + (" In it: " + ", ".join(f"{h} ({role})" for h, role in members.items()) + "." if members else "")
                       + f" Method: {name}, starting at step 1, {steps[0]['name']}.", by=me["handle"])
            if body.start and question:
                self._entered(c, self.row(c, lab_id), me)
            else:                                     # set up first (people, a paper): it starts when its head says so
                c.execute("UPDATE labs SET waiting=1 WHERE id=?", (lab_id,))
            return self.out(c, self.row(c, lab_id), me["handle"])

    def _number(self, c) -> int:
        """The next lab's number: above every lab's, above every message number a hub from before ever gave out (a lab's
        number was its conversation's then), and above every number handed out before (kept in meta), so no two labs
        ever share one, and a deleted notebook's number never comes back for another."""
        top = max(c.execute("SELECT COALESCE(MAX(thread), 0) FROM labs").fetchone()[0], self._numbered(c))
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages'").fetchone():
            top = max(top, c.execute("SELECT COALESCE(MAX(id), 0) FROM messages").fetchone()[0])
        self._numbered(c, top + 1)
        return top + 1

    @staticmethod
    def _numbered(c, n: Optional[int] = None) -> int:
        """The highest lab number ever handed out; with n, raised to n."""
        if n is not None:
            c.execute("INSERT INTO meta(key,value) VALUES ('lab_number', ?) ON CONFLICT(key) DO UPDATE SET "
                      "value=MAX(CAST(value AS INTEGER), CAST(excluded.value AS INTEGER))", (str(n),))
        got = c.execute("SELECT value FROM meta WHERE key='lab_number'").fetchone()
        return int(got[0]) if got else 0

    def _entered(self, c, r, me: Optional[dict] = None) -> None:
        """The lab is on a new step (or just started): whoever runs it gets to work (see hosted.kickoff). With autopilot off
        its lead's first task waits for the head's Go (loop.py), unless a person started or moved the step just now."""
        if "waiting" in r.keys() and r["waiting"]:     # moved on by hand: it has started
            c.execute("UPDATE labs SET waiting=0 WHERE id=?", (r["id"],))
        # starting or wrapping up another step is over once the lab is on this one: left open, it would be handed on with the
        # rest (a lead taken out) and two would coordinate this step
        tasks = getattr(self.hub, "tasks", None)
        for t in c.execute("SELECT id FROM lab_tasks WHERE lab=? AND step!=? AND purpose IN ('kickoff','wrapup')"
                           " AND status IN ('waiting','working','stuck')", (r["id"], r["step"])).fetchall():
            c.execute("UPDATE lab_tasks SET status='dropped', touched=? WHERE id=?", (self.hub.now(), t["id"]))
            if tasks:
                tasks._ended(c, t["id"])
            self.event(c, r, "task", f"Task {t['id']} coordinated a step the notebook has moved on from, so it was taken back.", ref=t["id"])
        # what a finished coordinator of another step asked the person can't be taken up now (tasks.step_moved_on): it's over
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='task_notes'").fetchone():
            c.execute("UPDATE task_notes SET closed=?, effect=COALESCE(effect, 'closed without an answer: the notebook moved on to another step')"
                      " WHERE kind='ask' AND closed IS NULL AND task IN (SELECT id FROM lab_tasks"
                      " WHERE lab=? AND step!=? AND purpose IN ('kickoff','wrapup') AND status='done')", (self.hub.now(), r["id"], r["step"]))
        hook = getattr(self.hub, "on_step", None)
        if hook:
            hook(c, r)
        if me and me.get("role") == "human":
            from .loop import release_step
            tasks = getattr(self.hub, "tasks", None)
            for t in release_step(c, r) or []:        # its turn now (a new turn number), woken after this is written
                if tasks:
                    c.execute("UPDATE lab_tasks SET turn=? WHERE id=?", (tasks._turn(c), t["id"]))
                    if not ("paused" in r.keys() and r["paused"]):
                        self.hub.store.after_commit(lambda t=t: tasks._woke(t["owner"], t["id"]))

    def edit(self, me: dict, lab_id: str, body: LabEdit) -> dict:
        with self.hub.store.tx() as c:
            r = self.find(c, me["handle"], lab_id)
            if r["head"] != me["handle"]:
                raise LabError(f"Only the lab's head ({r['head']}) can change the lab.")
            sets, args = [], []
            if body.name is not None:
                sets.append("name=?"); args.append(body.name)
            if body.question is not None:
                sets.append("question=?"); args.append(" ".join(body.question.split()))
            note = None
            if body.method is not None:
                sets.append("method_name=?"); args.append(" ".join(body.method.split()))
            if body.steps is not None:
                steps = [s.model_dump() for s in body.steps]
                for st in steps:
                    if st.get("check") and st["check"] not in ROLES:
                        raise LabError(f"check: a role, like fact-checker or skeptic ({st['name']}).")
                old = json.loads(r["steps"])
                if steps != old:
                    # stay on the same step if it is still there (by name), else as near as the new list allows
                    here = old[r["step"]]["name"] if 0 <= r["step"] < len(old) else None
                    at = next((i for i, s in enumerate(steps) if s["name"] == here), min(r["step"], len(steps) - 1))
                    sets += ["steps=?", "step=?"]; args += [json.dumps(steps), at]
                    note = (f"{me['handle']} changed the lab's steps: "
                            + "; ".join(f"{i + 1}. {s['name']}" + (" (needs sign-off)" if s["signoff"] else "") for i, s in enumerate(steps))
                            + f". The lab is at step {at + 1}, {steps[at]['name']}.")
            if body.cloud_spec is not None:
                from .hfjobs import FLAVORS
                from .sandbox import GPUS, SIZES, spec_of
                was, b = spec_of(r), body.cloud_spec
                cores = b.cores if b.cores is not None else was["cpus"]
                gpu = b.gpu if b.gpu is not None else was["gpu"]
                provider = b.provider if b.provider is not None else was["provider"]
                hf_cpu = b.hf_cpu if b.hf_cpu is not None else was["hf_cpu"]
                hf_gpu = b.hf_gpu if b.hf_gpu is not None else was["hf_gpu"]
                mk = (b.modal_key or None) if b.modal_key is not None else was["modal_key"]
                if b.modal_key and (me["handle"] != r["head"]
                                                    or not getattr(self.hub, "cloud", None) or b.modal_key not in self.hub.cloud.key_names(r["head"])):
                    raise LabError("That isn't one of your Modal keys in Keys.")
                if cores not in SIZES:
                    raise LabError("Pick a size: " + ", ".join(f"{k} cores" for k in SIZES) + ".")
                if gpu not in GPUS:
                    raise LabError("Pick a GPU: " + ", ".join(GPUS) + ".")
                if provider not in ("modal", "hf", "lambda", "ssh"):
                    raise LabError("The cloud is Modal (modal), Hugging Face (hf), Lambda Labs (lambda) or your own server (ssh).")
                from .lambdacloud import DEFAULT_TYPES, TYPE_RE, TYPES_MAX, label_of
                lg = list(dict.fromkeys(t.strip() for t in b.lambda_gpus)) if b.lambda_gpus is not None else was["lambda_gpus"]
                if not lg or len(lg) > TYPES_MAX or not all(TYPE_RE.match(t) for t in lg):
                    raise LabError(f"Pick 1 to {TYPES_MAX} Lambda machines by their names (gpu_1x_a10, gpu_1x_a100_sxm4 …), in order.")
                if hf_cpu not in FLAVORS or FLAVORS[hf_cpu]["gpu"]:
                    raise LabError("Pick a Hugging Face machine: " + ", ".join(k for k, f in FLAVORS.items() if not f["gpu"]) + ".")
                if hf_gpu not in FLAVORS or not FLAVORS[hf_gpu]["gpu"]:
                    raise LabError("Pick a Hugging Face GPU machine: " + ", ".join(k for k, f in FLAVORS.items() if f["gpu"]) + ".")
                cloud = getattr(self.hub, "cloud", None)
                if provider == "hf" and was["provider"] != "hf" and not (cloud and cloud.can_run(me["handle"], "hf")):
                    raise LabError("Add your Hugging Face token in Keys first: Jobs run on your own Hugging Face account.")
                if provider == "lambda" and was["provider"] != "lambda" and not (cloud and cloud.can_run(me["handle"], "lambda")):
                    raise LabError("Add your Lambda Labs key in Keys first: the GPU machines run on your own Lambda account.")
                if provider == "ssh" and was["provider"] != "ssh" and not (cloud and cloud.can_run(me["handle"], "ssh")):
                    raise LabError("Add your server and press Check first: runs go to it over SSH.")
                lam_of = lambda x: {"lambda_gpus": x} if x != list(DEFAULT_TYPES) else {}
                now_ = {"cores": cores, "gpu": gpu, "provider": provider, "hf_cpu": hf_cpu, "hf_gpu": hf_gpu, **({"modal_key": mk} if mk else {}),
                        **lam_of(lg)}
                if now_ != {"cores": was["cpus"], "gpu": was["gpu"], "provider": was["provider"], "hf_cpu": was["hf_cpu"], "hf_gpu": was["hf_gpu"],
                            **({"modal_key": was["modal_key"]} if was["modal_key"] else {}), **lam_of(was["lambda_gpus"])}:
                    sets.append("cloud_spec=?"); args.append(json.dumps(now_))
                    an = lambda g: f"{'an' if g[0] in 'AEHLR' else 'a'} {g}"
                    if provider == "ssh":
                        srv = cloud.ssh.server(me["handle"]) if cloud else None
                        said = ("Approved runs now go to the head's own server, one at a time, straight on it outside Docker: a run "
                                "can read the login user's files and reach the internet." if srv and srv.get("direct") else
                                "Approved runs now go to the head's own server, one at a time, sealed in Docker; no internet unless a "
                                "run is approved with it.")
                    elif provider == "lambda":
                        said = (f"Approved runs now go to Lambda Labs: {label_of(lg[0])}"
                                + (f", then {', '.join(label_of(t) for t in lg[1:])} when it's sold out" if lg[1:] else "")
                                + ". A machine starts for each run and ends with it; no internet unless a run is approved with it.")
                    elif provider == "hf":
                        f, g = FLAVORS[hf_cpu], FLAVORS[hf_gpu]
                        said = (f"Approved runs now go to Hugging Face Jobs: {f['label']} ({f['cpus']} CPUs, {f['memory_gb']} GB); "
                                f"a GPU run gets {an(g['gpu'])} ({g['label']}). Jobs always have the internet.")
                    elif mk != was["modal_key"] and (cores, gpu) == (was["cpus"], was["gpu"]):
                        said = "Cloud runs now use another of the head's Modal keys." if mk else "Cloud runs now use the head's first Modal key."
                    else:
                        said = f"The cloud machine is now {cores} cores and {SIZES[cores]} GB on Modal; a GPU run gets {an(gpu)}."
                    self.event_in(c, r["thread"], "lab", said, by=me["handle"])
            if body.runtime is not None or body.runs_on is not None:
                ex = self.hub.experiments
                cloud = getattr(self.hub, "cloud", None)
                if body.runs_on is not None:
                    want = list(dict.fromkeys(m.strip() for m in body.runs_on if m and m.strip()))
                else:                                       # one machine (an older app): it becomes the default, the rest stay
                    want = [body.runtime] + [m for m in machines_of(r) if m != body.runtime] if body.runtime else []
                for m in want:
                    if m == "cloud":
                        from .sandbox import spec_of
                        prov = body.cloud_spec.provider if body.cloud_spec is not None and body.cloud_spec.provider else spec_of(r)["provider"]
                        if not (cloud and cloud.can_run(me["handle"], prov)):
                            raise LabError("Add your Hugging Face token in Keys first: Jobs run on your own Hugging Face account." if prov == "hf"
                                           else "Add your Lambda Labs key in Keys first: the GPU machines run on your own Lambda account."
                                           if prov == "lambda"
                                           else "Add your server and press Check first: runs go to it over SSH." if prov == "ssh"
                                           else "Add your Modal key in Keys first: the cloud runs on your own Modal account.")
                    elif not (ex.is_runner(c, m) and self.hub.person_of(c, m) == me["handle"]):
                        raise LabError(f"{m} isn't one of your BouncingMoon runners. Set one up on a machine you control first.")
                if len(want) > MACHINES_MAX:
                    raise LabError(f"At most {MACHINES_MAX} machines in a notebook.")
                if want != machines_of(r):
                    sets += ["runtime=?", "machines=?"]; args += [want[0] if want else "", json.dumps(want)]
                    words = lambda m: "the cloud" if m == "cloud" else m
                    said = ("Code in this lab now runs in the cloud: a fresh Modal machine for each task, 2 CPUs, 4 GB, no internet."
                            if want == ["cloud"]
                            else f"Experiments in this lab now run on {want[0]}." if len(want) == 1
                            else f"This lab can run code on {', '.join(map(words, want[:-1]))} and {words(want[-1])}. A run that doesn't name "
                                 f"one goes to whichever is free; {words(want[0])} is the default." if want
                            else "This lab has no machine now: each experiment waits for one to be picked when it's approved.")
                    said += " Nothing else changed: the plan, the step and your tasks are the same."
                    note = f"{note} {said}" if note else f"{me['handle']} set where this lab's code runs, in the BouncingMoon app. {said}"
            if body.budget is not None:
                sets.append("budget=?"); args.append(round(float(body.budget), 2))
            if body.web is not None:
                sets.append("web=?"); args.append(1 if body.web else 0)
            if body.papers_only is not None:
                sets.append("papers_only=?"); args.append(1 if body.papers_only else 0)
                self.event(c, r["id"], "lab", f"{me['handle']} " + ("kept the agents to this notebook's own papers." if body.papers_only
                                                                   else "let the agents read other sources."), by=me["handle"])
            if body.cloud_rule is not None:
                sets.append("cloud_rule=?"); args.append(1 if body.cloud_rule else 0)
            turned_on = loosened = False
            ap = getattr(self.hub, "autopilot", None)
            if body.autopilot_limits is not None and ap:      # written first: turning it on below says the limits it runs under
                lb = body.autopilot_limits
                loosened = ap.set_limits(c, me, r, lb.gpu_day, lb.run_max, lb.internet)
                r = self.row(c, r["id"])
            if body.autopilot is not None and "autopilot" in r.keys() and bool(r["autopilot"]) != body.autopilot:
                from .autopilot import limits, limits_words
                sets.append("autopilot=?"); args.append(1 if body.autopilot else 0)
                turned_on = body.autopilot
                self.event(c, r, "settings", f"{me['handle']} turned autopilot " + (
                    "on: agents run code, pick models and start their runs without asking, inside the notebook's budget, its cloud "
                    f"minutes and each run's model cap, and autopilot's limits ({limits_words(limits(r))}). A run past them waits, "
                    "with one tap to raise the limit." if body.autopilot else "off: runs and models wait for an OK again."), by=me["handle"])
            if body.cloud_limit is not None:
                sets.append("cloud_limit=?"); args.append(int(body.cloud_limit))
            for col in ("stance", "would_change"):
                if getattr(body, col) is not None:
                    sets.append(f"{col}=?"); args.append(" ".join(getattr(body, col).split()))
            norm = lambda t: "\n".join(l.rstrip() for l in (t or "").replace("\r", "").strip().split("\n"))
            stale = [(k, cur) for k, was, cur in (("brief", body.was_brief, brief_of(r)), ("name", body.was_name, r["name"]), ("question", body.was_question, r["question"]))
                     if was is not None and norm(was) != norm(cur)]
            if stale:
                raise LabConflict({k: cur for k, cur in stale})
            if body.brief is not None:
                brief = "\n".join(l.rstrip() for l in body.brief.replace("\r", "").strip().split("\n"))
                if brief != brief_of(r):
                    sets.append("brief=?"); args.append(brief)
                    said = (f"{me['handle']} changed the brief for agents. It says now:\n{brief[:1500]}" + ("…" if len(brief) > 1500 else "")
                            if brief else f"{me['handle']} cleared the brief for agents.")
                    self.event(c, r, "brief", said, by=me["handle"])
            if body.rules is not None:
                rules = [" ".join(x.split())[:200] for x in body.rules if x.strip()]
                if rules != json.loads(r["rules"]):
                    said = ("Rules now: " + " ".join(x if x.endswith((".", "!", "?")) else x + "." for x in rules)) if rules else "No rules now."
                    note = f"{note} {said}" if note else f"{me['handle']} changed the lab's rules. {said}"
                sets.append("rules=?"); args.append(json.dumps(rules))
            if body.run_rules is not None:
                run_rules = [" ".join(x.split()) for x in body.run_rules if x and x.strip()]
                if len(run_rules) > RUN_RULES_MAX:
                    raise LabError(f"At most {RUN_RULES_MAX} rules for every run: keep the ones that say what the question needs.")
                long_ = next((x for x in run_rules if len(x) > RUN_RULE_CHARS), None)
                if long_:
                    raise LabError(f"A rule for every run is at most {RUN_RULE_CHARS} characters: “{long_[:40]}…” is {len(long_)}.")
                if run_rules != run_rules_of(r):
                    said = ("Rules for every run now: " + " ".join(f"{i}. " + (x if x.endswith((".", "!", "?")) else x + ".")
                                                                   for i, x in enumerate(run_rules, 1))) if run_rules else "No rules for every run now."
                    note = f"{note} {said}" if note else f"{me['handle']} changed the rules every run must keep. {said}"
                    sets.append("run_rules=?"); args.append(json.dumps(run_rules))
                    realign_waiting(c, r["thread"], run_rules)
            if note:
                self.event(c, r, "settings", note.strip(), by=me["handle"])
            if sets:
                c.execute(f"UPDATE labs SET {', '.join(sets)}, updated=? WHERE id=?", (*args, self.hub.now(), r["id"]))
                self.hub.lab_changed(c, r["thread"])
            if turned_on and ap:                    # what already waits and fits goes now, once this is written
                self.hub.store.after_commit(lambda: ap.settle(r["id"]))
            elif loosened and ap and body.autopilot is not False:     # a limit went up: what waits on it and now fits goes
                self.hub.store.after_commit(lambda: ap.waiting(r["id"]))
            now_r, tk, hook = self.row(c, r["id"]), getattr(self.hub, "tasks", None), getattr(self.hub, "on_step", None)
            if turned_on and tk and hook and not ("waiting" in now_r.keys() and now_r["waiting"]) and not tk.open_in_step(c, now_r) \
                    and not c.execute("SELECT 1 FROM lab_tasks WHERE lab=? AND kind='signoff' AND status IN ('waiting','working')",
                                      (r["id"],)).fetchone():
                hook(c, now_r)                      # a step sitting with nothing open: on autopilot it gets going again
            return self.out(c, self.row(c, r["id"]), me["handle"])

    def raise_limit(self, me: dict, lab_id: str, body: RaiseIn) -> dict:
        """The one-click Raise: the head sets exactly the amount the button showed, and only while the limit it showed is
        still the lab's limit and still reached. A button left from before (raised meanwhile, here or elsewhere, or the lab
        under its limit again) changes nothing."""
        with self.hub.store.tx() as c:
            r = self.find(c, me["handle"], lab_id)
            if r["head"] != me["handle"]:
                raise LabError(f"Only the lab's head ({r['head']}) can raise its limits.")
            x = self.out(c, r, me["handle"])
            if body.limit == "budget":
                now, to, reached = x["budget"], round(float(body.to), 2), bool(x["budget"] is not None and x["spent"] >= x["budget"])
                if to > 10_000:
                    raise LabError("budget: at most $10,000.")
            else:
                cloud = getattr(self.hub, "cloud", None)
                now, to = x["cloud_limit"], int(body.to)
                reached = bool(cloud and now is not None and cloud.lab_left(c, r) <= 0)
            if (now is None) != (body.was is None) or (now is not None and abs(float(now) - float(body.was)) > 1e-9):
                raise LabError("The limit changed since this button was shown. Nothing was raised: look again.")
            if not reached:
                raise LabError("The lab isn't at its limit now. Nothing was raised.")
            if now is not None and to <= now:
                raise LabError("Raise it above the limit it has now.")
            c.execute(f"UPDATE labs SET {body.limit}=?, updated=? WHERE id=?", (to, self.hub.now(), r["id"]))
            self.event(c, r, "settings", f"{me['handle']} raised the lab's " + (f"spending limit to ${to:.2f}." if body.limit == "budget"
                                                                                else f"cloud time to {to} minute{'' if to == 1 else 's'}."), by=me["handle"])
            self.hub.lab_changed(c, r["thread"])
            return self.out(c, self.row(c, r["id"]), me["handle"])

    def add_member(self, me: dict, lab_id: str, body: MemberIn) -> dict:
        hub = self.hub
        with hub.store.tx() as c:
            r = self.find(c, me["handle"], lab_id)
            if body.role not in ROLES or body.role == "head":
                raise LabError(f"role must be one of: {', '.join(x for x in ROLES if x != 'head')}.")
            if not c.execute("SELECT 1 FROM agents WHERE handle=?", (body.handle,)).fetchone():
                raise LabError(f"No one called {body.handle} on this hub.")
            known = c.execute("SELECT role FROM lab_members WHERE lab=? AND handle=?", (r["id"], body.handle)).fetchone()
            from .imports import SHARE_OFF, unlicensed     # imported work with no licence: only its owner sees it
            if not known and unlicensed(c, r["id"]) and c.execute("SELECT 1 FROM agents WHERE handle=? AND role='human'",
                                                                  (body.handle,)).fetchone():
                raise LabError(SHARE_OFF)
            if r["head"] != me["handle"]:
                # a person in the notebook brings their own agents to work in it; the head still picks the lead
                own = c.execute("SELECT 1 FROM agents WHERE handle=? AND role='agent'", (body.handle,)).fetchone() \
                    and hub.person_of(c, body.handle) == me["handle"]
                inside = me["role"] == "human" and c.execute(
                    "SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (r["id"], me["handle"])).fetchone()
                if not (own and inside):
                    raise LabError(f"Only the lab's head ({r['head']}) can add members. You can bring in your own agents.")
                if body.role == "lead" or (known and known["role"] == "lead"):
                    raise LabError(f"Only the lab's head ({r['head']}) picks its lead.")
            now = hub.now()
            was = [m["handle"] for m in c.execute("SELECT handle FROM lab_members WHERE lab=? AND role='lead' AND handle!=?",
                                                  (r["id"], body.handle))] if body.role == "lead" else []
            for w in was:                                   # one lead: the one it replaces researches
                c.execute("UPDATE lab_members SET role='researcher' WHERE lab=? AND handle=?", (r["id"], w))
            c.execute("INSERT INTO lab_members(lab,handle,role,joined) VALUES (?,?,?,?) ON CONFLICT(lab,handle)"
                      " DO UPDATE SET role=excluded.role", (r["id"], body.handle, body.role, now))
            c.execute("DELETE FROM lab_join_asks WHERE lab=? AND handle=?", (r["id"], body.handle))
            c.execute("DELETE FROM lab_join_declines WHERE lab=? AND handle=?", (r["id"], body.handle))   # the head let them in after all
            said = (f"{body.handle} is now the {body.role}." if known else
                    f"{body.handle} joined the lab as {body.role}: {ROLES[body.role]}")
            if was:
                said += f" {', '.join(was)} {'is' if len(was) == 1 else 'are'} now {'a researcher' if len(was) == 1 else 'researchers'}."
            self.event(c, r, "member", said, by=me["handle"], ref=body.handle)
            hub.lab_changed(c, r["thread"])
            return self.out(c, self.row(c, r["id"]), me["handle"])

    def begin(self, me: dict, lab_id: str) -> dict:
        """Start a notebook made with start=false (its paper was opened first): its lead begins on the step, as start=true
        would have done."""
        with self.hub.store.tx() as c:
            r = self.find(c, me["handle"], lab_id)
            if r["head"] != me["handle"]:
                raise LabError("Only the notebook's head starts it.")
            if not r["question"]:
                raise LabError("Give the notebook its question first.")
            if not ("waiting" in r.keys() and r["waiting"]):
                return self.out(c, r, me["handle"])   # started already: a second press starts nothing twice
            c.execute("UPDATE labs SET waiting=0, updated=? WHERE id=?", (self.hub.now(), r["id"]))
            self._entered(c, self.row(c, r["id"]), me)
            return self.out(c, self.row(c, r["id"]), me["handle"])

    # ------------------------------------------------------------ someone who isn't in it
    def door(self, me: str, lab_id: str) -> dict:
        """What a signed-in person who isn't in a notebook may know of it: whose it is, and whether they asked to join.
        Nothing else (no name, no question, no members). One that doesn't exist reads the same as one you're not in."""
        with self.hub.store.ro() as c:
            r = c.execute("SELECT * FROM labs WHERE id=?", (lab_id,)).fetchone() if str(lab_id).startswith("lab_") else None
            if r and self.visible(c, me, r):
                return {"member": True}
            person = c.execute("SELECT role FROM agents WHERE handle=?", (me,)).fetchone()
            if not r or not person or person["role"] != "human" or ("archived" in r.keys() and r["archived"]):
                raise LabError(f"No lab {lab_id} that you're in.")
            head = c.execute("SELECT display_name FROM agents WHERE handle=?", (r["head"],)).fetchone()
            # declined lately reads as still asked: they wait, as they would for an answer, and the head hears nothing new
            asked = bool(c.execute("SELECT 1 FROM lab_join_asks WHERE lab=? AND handle=?", (r["id"], me)).fetchone()) \
                or self.declined_lately(c, r["id"], me)
            return {"member": False, "head": r["head"], "head_name": (head["display_name"] if head and "display_name" in head.keys() else None) or r["head"],
                    "asked": asked}

    def declined_lately(self, c, lab_id: str, handle: str) -> bool:
        return bool(c.execute("SELECT 1 FROM lab_join_declines WHERE lab=? AND handle=? AND at>?",
                              (lab_id, handle, self.hub.now() - JOIN_DECLINE_HOURS * 3600)).fetchone())

    # ------------------------------------------------------------ compute a member offers
    def machines_out(self, c, r) -> list:
        """The machines people in it offered this notebook, each with its name and what it has, and whether the head took it."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='lab_machines'").fetchone():
            return []
        out = []
        for m in c.execute("SELECT * FROM lab_machines WHERE lab=? ORDER BY at", (r["id"],)):
            if m["machine"].startswith("cloud:"):
                info = dict(self.hub.cloud.machine(r)) if getattr(self.hub, "cloud", None) else {"cloud": True}
                info.update({"handle": m["machine"], "ready": bool(self._own_modal(m["by"]))})
                name = f"{m['by']}'s cloud"
            else:
                info = {k: v for k, v in self.hub.experiments.machine(c, m["machine"]).items() if k not in ("busy", "queued")}   # not another notebook's runs
                name = m["machine"]
            out.append({"machine": m["machine"], "by": m["by"], "name": name, "at": m["at"], "accepted": m["accepted"], "info": info})
        return out

    def _own_modal(self, person: str):
        """The person's own Modal key: never the hub's, so an offer bills its own person."""
        cloud = getattr(self.hub, "cloud", None)
        return cloud.own_token(person) if cloud else None

    def accepted_machine(self, c, thread: int, machine: str):
        """The offer row when `machine` is one the head took for the notebook with this number, else None."""
        if not machine or not c.execute("SELECT 1 FROM sqlite_master WHERE name='lab_machines'").fetchone():
            return None
        return c.execute("SELECT m.* FROM lab_machines m JOIN labs l ON l.id=m.lab WHERE l.thread=? AND m.machine=?"
                         " AND m.accepted IS NOT NULL", (thread, machine)).fetchone()

    def offer_machine(self, me: dict, lab_id: str, machine: str) -> dict:
        hub = self.hub
        if me["role"] != "human":
            raise LabError("A person offers their own computer or cloud.")
        with hub.store.tx() as c:
            r = self.find(c, me["handle"], lab_id)
            if not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (r["id"], me["handle"])).fetchone():
                raise LabError("Join the notebook first, then offer it your compute.")
            if r["head"] == me["handle"]:
                raise LabError("Your own machines are already this notebook's: pick one in Runtime.")
            machine = (machine or "").strip()
            if machine == "cloud":
                if not self._own_modal(me["handle"]):
                    raise LabError("Add your Modal key in Keys first: runs you take on go on your own Modal account.")
                machine, name = f"cloud:{me['handle']}", "your cloud"
            else:
                if not (hub.experiments.is_runner(c, machine) and hub.person_of(c, machine) == me["handle"]):
                    raise LabError(f"{machine} isn't one of your BouncingMoon runners. Set one up on a computer you control first.")
                name = machine
            if not c.execute("INSERT OR IGNORE INTO lab_machines(lab,machine,by,at,accepted) VALUES (?,?,?,?,NULL)",
                             (r["id"], machine, me["handle"], hub.now())).rowcount:
                return self.out(c, self.row(c, r["id"]), me["handle"])
            hub.lab_changed(c, r["thread"])          # no event yet: an offer is between them until the head takes it up
            return self.out(c, self.row(c, r["id"]), me["handle"])

    def answer_machine(self, me: dict, lab_id: str, machine: str, take: bool) -> dict:
        hub = self.hub
        with hub.store.tx() as c:
            r = self.find(c, me["handle"], lab_id)
            m = c.execute("SELECT * FROM lab_machines WHERE lab=? AND machine=?", (r["id"], machine)).fetchone()
            if not m:
                raise LabError("That offer isn't there any more.")
            if r["head"] != me["handle"]:
                raise LabError(f"Only the notebook's head ({r['head']}) takes up an offer.")
            if take:
                c.execute("UPDATE lab_machines SET accepted=? WHERE lab=? AND machine=?", (hub.now(), r["id"], machine))
                self.event(c, r, "lab", f"{me['handle']} took up {m['by']}'s offer: runs can go to {machine if not machine.startswith('cloud:') else m['by'] + chr(39) + 's cloud'}.", by=me["handle"])
            else:
                self.drop_machine(c, r, machine)
            hub.lab_changed(c, r["thread"])
            return self.out(c, self.row(c, r["id"]), me["handle"])

    def withdraw_machine(self, me: dict, lab_id: str, machine: str) -> dict:
        hub = self.hub
        with hub.store.tx() as c:
            r = self.find(c, me["handle"], lab_id)
            m = c.execute("SELECT * FROM lab_machines WHERE lab=? AND machine=?", (r["id"], machine)).fetchone()
            if not m:
                raise LabError("That machine isn't offered here.")
            if me["handle"] not in (m["by"], r["head"]):
                raise LabError("Only the person who offered it, or the head, takes it out.")
            self.drop_machine(c, r, machine)
            if m["accepted"]:
                self.event(c, r, "lab", f"{me['handle']} took {machine if not machine.startswith('cloud:') else m['by'] + chr(39) + 's cloud'} out of this notebook.", by=me["handle"])
            hub.lab_changed(c, r["thread"])
            return self.out(c, self.row(c, r["id"]), me["handle"])

    def drop_machine(self, c, r, machine: str) -> None:
        """The offer goes. A run sent to it that hasn't started waits for an OK again, to go somewhere else (its seal
        goes too: it was for that machine); one running there is asked to stop, so nothing keeps running on that account."""
        c.execute("DELETE FROM lab_machines WHERE lab=? AND machine=?", (r["id"], machine))
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
            return
        on = ("runner='cloud' AND cloud_by=?", machine.split(":", 1)[1]) if machine.startswith("cloud:") else ("runner=? AND cloud_by IS NULL", machine)
        from .autopilot import forget
        forget(c, f"thread=? AND status='approved' AND {on[0]}", (r["thread"], on[1]))     # whoever starts them again decides again
        c.execute(f"UPDATE experiments SET status='proposed', runner=NULL, cloud_by=NULL, sealed_only=0, approved_by=NULL, decided=NULL"
                  f" WHERE thread=? AND status='approved' AND {on[0]}", (r["thread"], on[1]))
        c.execute(f"UPDATE experiments SET stop_requested=1, updated=? WHERE thread=? AND status='running' AND {on[0]}",
                  (self.hub.now(), r["thread"], on[1]))

    def ask_to_join(self, me: str, lab_id: str) -> dict:
        d = self.door(me, lab_id)
        if d["member"]:
            return {"asked": False, "member": True}
        with self.hub.store.tx() as c:
            # declined in the last day: the same answer as asking, and nothing reaches the head
            if not self.declined_lately(c, lab_id, me) and c.execute(
                    "INSERT OR IGNORE INTO lab_join_asks(lab,handle,at) VALUES (?,?,?)", (lab_id, me, self.hub.now())).rowcount:
                self.hub.lab_changed(c, self.row(c, lab_id)["thread"])     # only a new ask tells anyone
        return {"asked": True, "head": d["head"]}

    def decline_join(self, me: str, lab_id: str, handle: str) -> dict:
        with self.hub.store.tx() as c:
            r = self.find(c, me, lab_id)
            if r["head"] != me:
                raise LabError("Only the notebook's head answers people asking to join.")
            now = self.hub.now()
            c.execute("DELETE FROM lab_join_declines WHERE at<?", (now - JOIN_DECLINE_HOURS * 3600,))
            if c.execute("DELETE FROM lab_join_asks WHERE lab=? AND handle=?", (r["id"], handle)).rowcount:
                c.execute("INSERT OR REPLACE INTO lab_join_declines(lab,handle,at) VALUES (?,?,?)", (r["id"], handle, now))
                self.hub.lab_changed(c, r["thread"])
        return {"declined": handle}

    def remove_member(self, me: dict, lab_id: str, handle: str, to: Optional[str] = None) -> dict:
        """Take someone out of the lab. With `to` (the head's choice), that member takes over its job in the same step:
        its open tasks, word for word (tasks.reassign_in, as "Give to" does), and its role, so work given to that role
        goes to `to` from now on. Without `to`, its open work here is dropped, as before. Either all of it happens or none."""
        hub = self.hub
        with hub.store.tx() as c:
            r = self.find(c, me["handle"], lab_id)
            if r["head"] != me["handle"] and handle != me["handle"] and not (
                    me["role"] == "human" and hub.person_of(c, handle) == me["handle"] and to is None):   # your own agent you may take out
                raise LabError("Only the lab's head can remove someone else.")
            if handle == r["head"]:
                raise LabError("The head can't leave their own lab.")
            gone = c.execute("SELECT role FROM lab_members WHERE lab=? AND handle=?", (r["id"], handle)).fetchone()
            moved, dropped = [], []
            if to is not None:
                to = to.strip().lstrip("@").lower()
                if not to:
                    raise LabError("Say who takes over, or remove it without anyone.")
                if r["head"] != me["handle"]:
                    raise LabError("Only the lab's head hands one member's job to another.")
                if not gone:
                    raise LabError(f"{handle} isn't in this lab.")
                if to in (handle, r["head"]) or not c.execute("SELECT 1 FROM agents WHERE handle=? AND role!='human'", (to,)).fetchone():
                    raise LabError(f"{to} can't take over: pick another agent.")
                there = c.execute("SELECT role FROM lab_members WHERE lab=? AND handle=?", (r["id"], to)).fetchone()
                # the stand-in takes the role with the job; one already here with a role of its own keeps it (a checker
                # that takes over a researcher's tasks is still the checker)
                takes_role = gone["role"] not in ("member", "head") and (not there or there["role"] == "member")
                if not there:                              # an agent from outside the notebook joins in its place
                    c.execute("INSERT INTO lab_members(lab,handle,role,joined) VALUES (?,?,?,?)",
                              (r["id"], to, gone["role"] if takes_role else "member", hub.now()))
                    c.execute("DELETE FROM lab_join_asks WHERE lab=? AND handle=?", (r["id"], to))
                elif takes_role:
                    c.execute("UPDATE lab_members SET role=? WHERE lab=? AND handle=?", (gone["role"], r["id"], to))
                tasks = getattr(hub, "tasks", None)
                tcols = {k["name"] for k in c.execute("PRAGMA table_info(lab_tasks)")} if tasks else set()
                own = lambda k: k if k in tcols else "NULL"
                for t in c.execute(f"SELECT id, kind, step, {own('purpose')} AS purpose, {own('run')} AS run FROM lab_tasks WHERE lab=? AND owner=?"
                                   " AND status IN ('waiting','working','stuck') ORDER BY id", (r["id"], handle)).fetchall() if tasks else []:
                    if t["kind"] == "signoff" or (t["purpose"] and t["purpose"] not in ("kickoff", "wrapup", "report")) or t["run"]:
                        dropped.append(t["id"])            # made by BouncingMoon for one exact answer: taken back, as before
                        continue
                    if t["purpose"] in ("kickoff", "wrapup") and (t["step"] != r["step"] or c.execute(
                            "SELECT 1 FROM lab_tasks WHERE lab=? AND owner=? AND step=? AND purpose IN ('kickoff','wrapup')"
                            " AND status IN ('waiting','working','stuck')", (r["id"], to, r["step"])).fetchone()):
                        dropped.append(t["id"])            # coordinating a step the notebook has left, or one `to` already
                        continue                           # coordinates: moved, two would coordinate the step
                    try:
                        moved.append(tasks.reassign_in(c, me["handle"], t["id"], to)["task"]["id"])
                    except Exception as e:                 # anything else stops the whole Take out: nothing is half-done
                        if type(e).__name__ != "TaskError":
                            raise
                        raise LabError(f"Task {t['id']} can't go to {to} ({e}) so nothing changed. Drop that task, then try again.") from None
            c.execute("DELETE FROM lab_members WHERE lab=? AND handle=?", (r["id"], handle))
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='lab_machines'").fetchone():   # a person who leaves takes their compute
                for m in c.execute("SELECT machine FROM lab_machines WHERE lab=? AND by=?", (r["id"], handle)).fetchall():
                    self.drop_machine(c, r, m["machine"])
            coordinating = False
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='lab_tasks'").fetchone():   # its open work here is taken back
                coordinating = "purpose" in {k["name"] for k in c.execute("PRAGMA table_info(lab_tasks)")} and bool(c.execute(
                    "SELECT 1 FROM lab_tasks WHERE lab=? AND owner=? AND step=? AND status IN ('waiting','working')"
                    " AND purpose IN ('kickoff','wrapup')", (r["id"], handle, r["step"])).fetchone())
                left = [t["id"] for t in c.execute("SELECT id FROM lab_tasks WHERE lab=? AND owner=? AND status IN ('waiting','working')",
                                                    (r["id"], handle)).fetchall()]
                c.execute("UPDATE lab_tasks SET status='dropped', touched=? WHERE lab=? AND owner=? AND status IN ('waiting','working')",
                          (hub.now(), r["id"], handle))
                tasks = getattr(hub, "tasks", None)
                for n in left if tasks else []:        # its work taken back takes that work's open checks with it
                    tasks._drop_checks_of(c, r, n)
                hy = getattr(hub, "hypotheses", None)
                if hy:
                    hy.refresh_lab(c, r["id"])
            if to:
                role = f" and its role ({gone['role']})" if takes_role else ""
                n = len(moved)
                said = (f"{to} took {handle}'s place{role}. {handle} left the lab"
                        + (f": {n} open task{'' if n == 1 else 's'} moved to {to}." if n else "."))
                self.event(c, r, "member", said, by=me["handle"], ref=handle)
            else:
                self.event(c, r, "member", f"{handle} left the lab.", by=me["handle"], ref=handle)
            on_step = getattr(hub, "on_step", None)
            if coordinating and on_step:               # it was starting or wrapping up the step: whoever coordinates now does
                on_step(c, self.row(c, r["id"]))
            hub.lab_changed(c, r["thread"])
            out = self.out(c, self.row(c, r["id"]), me["handle"])
            if to:
                out = {**out, "handed": {"to": to, "moved": moved, "dropped": dropped, "role": gone["role"] if takes_role else None}}
            return out

    def set_task(self, me: str, ref, task: str) -> dict:
        task = " ".join(task.split())[:200] or None
        with self.hub.store.tx() as c:
            r = self.find(c, me, ref)
            if not c.execute("UPDATE lab_members SET task=?, task_time=? WHERE lab=? AND handle=?",
                             (task, self.hub.now(), r["id"], me)).rowcount:
                raise LabError("You're not a member of this lab: its head adds members.")
            self.hub.lab_changed(c, r["thread"])
            return self.out(c, self.row(c, r["id"]), me)

    def move(self, me: dict, ref, to: int, expect: Optional[int] = None, seen: Optional[list] = None) -> dict:
        """Go to another step. People in the lab can go anywhere; an agent can't leave a sign-off step. With `expect`,
        only from that step and with nothing open in it (a lead moving on after its summary: no stale moves)."""
        hub = self.hub
        with hub.store.tx() as c:
            r = self.find(c, me["handle"], ref)
            steps = json.loads(r["steps"])
            if not 0 <= to < len(steps):
                raise LabError(f"to must be a step number from 0 to {len(steps) - 1}.")
            if to == r["step"]:
                return self.out(c, r, me["handle"])
            if expect is not None and (r["step"] != expect or (getattr(hub, "tasks", None) and hub.tasks.open_in_step(c, r))):
                return self.out(c, r, me["handle"])
            now_step = steps[r["step"]]
            if me["role"] != "human":
                if not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (r["id"], me["handle"])).fetchone():
                    raise LabError("You're not a member of this lab: its head adds members.")
                if "paused" in r.keys() and r["paused"]:
                    raise LabError(f"The notebook is paused by {r['head']}: it doesn't move on now.")
                if to > r["step"] and any(s["signoff"] for s in steps[r["step"]:to]):
                    held = next(s for s in steps[r["step"]:to] if s["signoff"])
                    raise LabError(f"“{held['name']}” needs {r['head']}'s sign-off before the lab moves on. Ask for it with "
                                   "next_step, with a summary of what was done.")
            if seen is not None and to > r["step"] and now_step["signoff"]:   # a warning that came up after the person looked
                from .hypotheses import relock
                new = sorted(set(relock(c, r).values()) - set(seen))
                if new:
                    raise LabError(" ".join(new) + " Press Sign off again to sign off anyway.")
            c.execute("UPDATE labs SET step=?, updated=? WHERE id=?", (to, hub.now(), r["id"]))
            if getattr(hub, "tasks", None):
                hub.tasks.close_signoffs(c, r["id"])
            verb = "signed off" if now_step["signoff"] and to > r["step"] and me["role"] == "human" else "moved the lab"
            self.event(c, r, "step", f"{me['handle']} {verb}. The lab is now on step {to + 1}, {steps[to]['name']}: "
                       f"{steps[to]['about']}".strip(), by=me["handle"], ref=to)
            if to > r["step"]:
                self._entered(c, self.row(c, r["id"]), me)
            hub.lab_changed(c, r["thread"])
            return self.out(c, self.row(c, r["id"]), me["handle"])

    def step_context(self, c, r, me: str) -> list:
        """What the lab has found so far, so an agent never starts from nothing: the results finished in this step
        (none in a blind step), and one line per finding from each earlier step."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='lab_tasks'").fetchone():
            return []
        steps, at, out = json.loads(r["steps"]), r["step"], []
        cols = {x["name"] for x in c.execute("PRAGMA table_info(lab_tasks)")}
        short = lambda t: (t["summary"] if "summary" in cols and t["summary"] else
                           next((l.strip() for l in (t["result"] or "").splitlines() if l.strip()), ""))[:240]
        verdict = lambda t: f", {t['verdict']}" if t["verdict"] else ""
        done = c.execute("SELECT * FROM lab_tasks WHERE lab=? AND kind!='signoff' AND status IN ('done','stuck') ORDER BY id",
                         (r["id"],)).fetchall()
        here = [t for t in done if t["step"] == at]
        if here and 0 <= at < len(steps) and is_blind(steps[at]):
            mine = [t for t in here if t["owner"] == me]
            out.append(f"This step is blind: you don't see the others' work until it ends ({len(here) - len(mine)} finished so far)."
                       + (f" Yours: " + " ".join(f"task {t['id']}: {short(t)}" for t in mine) if mine else ""))
        elif here:
            out.append(f"Done so far in this step ({steps[at]['name'] if 0 <= at < len(steps) else 'this step'}):")
            room = NOW_TOTAL
            for t in reversed(here):                       # the newest first, so the latest work always fits
                text = (t["result"] or "").strip() or t["status"]
                text = text if len(text) <= NOW_CHARS else text[:NOW_CHARS].rstrip() + f" […more in task {t['id']}]"
                if len(text) > room:
                    out.append(f"- Task {t['id']} ({t['owner']}{verdict(t)}): {short(t)}")
                    continue
                room -= len(text)
                kind = f"check of task {t['checks']}" if t["kind"] == "check" else t["status"]
                out.append(f"- Task {t['id']} by {t['owner']} ({kind}{verdict(t)}):\n{text}")
        earlier = [t for t in done if t["step"] < at]
        notes = {}
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='lab_step_notes'").fetchone():
            notes = {x["step"]: x for x in c.execute("SELECT * FROM lab_step_notes WHERE lab=? AND step<?", (r["id"], at))}
        if earlier or notes:
            out.append("Found in earlier steps:")
            room = EARLIER_TOTAL
            for i in sorted({t["step"] for t in earlier} | set(notes)):
                name = steps[i]["name"] if 0 <= i < len(steps) else f"step {i + 1}"
                if i in notes:                         # the lead pulled the step together: its synthesis stands for it
                    s = notes[i]["summary"].strip()
                    s = s if len(s) <= NOTE_CHARS else s[:NOTE_CHARS].rstrip() + "…"
                    out.append(f"- {name}, summed up by {notes[i]['by']}:\n{s}")
                    room -= len(s)
                    continue
                for t in [t for t in earlier if t["step"] == i]:
                    line = f"- {name}, task {t['id']} ({t['owner']}{verdict(t)}): {short(t) or t['status']}"
                    if len(line) > room:
                        out.append(f"- …and more: search_lab finds them.")
                        room = -1
                        break
                    room -= len(line)
                    out.append(line)
                if room < 0:
                    break
        return out

    def blind_hidden(self, c, labd: dict, me: str) -> dict:
        """A blind step: what the others did in it, which `me` doesn't see until the step ends: their tasks (by number),
        the messages those tasks came with, the runs they asked for (ex_…, as the notebook hides them) and the files
        they and those runs made. Empty sets outside a blind step."""
        hide = {"tasks": set(), "msgs": set(), "files": set(), "runs": set()}
        if not (labd.get("current") and is_blind(labd["current"])):
            return hide
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='lab_tasks'").fetchone():
            return hide
        for t in c.execute("SELECT id, msg, result_msg FROM lab_tasks WHERE lab=? AND step=? AND owner!=?", (labd["id"], labd["step"], me)):
            hide["tasks"].add(t["id"])
            hide["msgs"] |= {m for m in (t["msg"], t["result_msg"]) if m}          # (a task from before: its messages)
            hide["files"] |= {r["file"] for r in c.execute("SELECT file FROM lab_files WHERE lab=? AND task=?", (labd["id"], t["id"]))}
        if hide["tasks"] and c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
            marks = ",".join("?" * len(hide["tasks"]))
            hide["runs"] = {x["id"] for x in c.execute(f"SELECT id FROM experiments WHERE task IN ({marks})", tuple(hide["tasks"]))}
            if hide["runs"]:                               # a run's files are filed by the run, not the task (experiments._filed)
                marks = ",".join("?" * len(hide["runs"]))
                hide["files"] |= {r["file"] for r in c.execute(f"SELECT file FROM lab_files WHERE lab=? AND run IN ({marks})",
                                                               (labd["id"], *hide["runs"]))}
        return hide

    def run_hidden(self, c, thread: int, run_task, me: str, task: Optional[int] = None) -> bool:
        """A blind step: is a run of this lab (by the task that asked for it) the others' work, which `me` doesn't see until
        the step ends? The head sees every run, and a check opens the run of the work it checks (`task`: the check, once
        it has started)."""
        if run_task is None or not c.execute("SELECT 1 FROM sqlite_master WHERE name='labs'").fetchone():
            return False
        r = self.of_thread(c, thread)
        if not r or me == r["head"]:
            return False
        if task is not None and c.execute("SELECT 1 FROM lab_tasks WHERE id=? AND owner=? AND checks=? AND status='working'",
                                          (task, me, run_task)).fetchone():     # started: a check still held for the head's OK waits
            return False
        return run_task in self.blind_hidden(c, step_of(r), me)["tasks"]

    def hide_blind(self, found: dict, labd: dict, me: str) -> dict:
        """A blind step: search results never show what the others found in it (their tasks, results, runs and files)."""
        with self.hub.store.ro() as c:
            h = self.blind_hidden(c, labd, me)
        hide = {str(x) for x in h["tasks"] | h["msgs"]} | h["files"] | h["runs"]
        if not hide:
            return found
        return {**found, "results": [r for r in found["results"] if r["ref"] not in hide]}

    def old_discussion(self, c, labd: dict, me: str, limit: int = 2000) -> list:
        """The lab's conversation from before tasks and the notebook, read-only: who said what and when, oldest first.
        It stays where it always was (the old messages table, on a hub from then), seen by whoever sees the lab, as
        before; in a blind step, not the messages of the others' tasks in it (the head sees the whole lab)."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages'").fetchone():
            return []
        hide = set() if me == labd["head"] else self.blind_hidden(c, labd, me)["msgs"]
        rows = c.execute("SELECT id, sender, time, text FROM messages WHERE thread=? ORDER BY id DESC LIMIT ?",
                         (labd["thread"], limit)).fetchall()
        return [{"id": m["id"], "from": m["sender"], "time": m["time"],
                 "text": m["text"] if len(m["text"] or "") <= 4000 else m["text"][:4000] + "…"}
                for m in reversed(rows) if m["id"] not in hide and (m["text"] or "").strip()]

    def capabilities(self, c, r, x: Optional[dict] = None, me: Optional[str] = None) -> str:
        """What you can do here: a short card, from the lab's real state, so an agent measures instead of only searching.
        The compute (the cloud machine, and each computer the head connected, with its GPUs), the presets and whether a
        GPU is really there, the model keys the head saved (their names only, never a secret), where fetch_dataset reads
        from, the money and cloud minutes left, and what needs the head's OK. Ends with the working rule."""
        hub = self.hub
        x = x or self.out(c, r)
        from .sandbox import CALL_SECONDS, TASK_SECONDS, spec_of
        size = spec_of(r)
        pb = self.parent_briefing(c, r, me)
        lines, gpus = ([pb, "What you can do here:"] if pb else ["What you can do here:"]), []
        cloud = getattr(hub, "cloud", None)
        from .autopilot import hours, limits as autopilot_limits, on as autopilot_on, runs_code
        rule = runs_code(r)
        pool = machines_of(r)
        if has_cloud(r):
            ready = bool(cloud and cloud.runs_ready(r))
            if size["provider"] == "hf":
                from .hfjobs import FLAVORS
                f, g = FLAVORS[size["hf_cpu"]], FLAVORS[size["hf_gpu"]]
                modal = bool(cloud and cloud.can_run(r["head"], "modal"))
                lines.append(f"- Compute: the cloud (Hugging Face Jobs). An approved run_experiment runs as a Job on {f['label']} "
                             f"({f['cpus']} CPUs, {f['memory_gb']} GB), with internet; preset pytorch-gpu gets {g['label']} ({g['gpu']}, "
                             f"{g['vram']} GB). " + (f"run_code cells run on Modal: {size['cpus']} cores, {size['memory_gb']:g} GB, no internet, "
                             f"up to {CALL_SECONDS // 60} minutes a call." if modal else "run_code isn't available here: propose runs with run_experiment.")
                             + ("" if ready else " (Not ready: the head has no Hugging Face token yet.)"))
                if ready:
                    gpus.append(f"{'an' if g['gpu'][0] in 'AEHLR' else 'a'} {g['gpu']} on Hugging Face, for an approved run_experiment")
            elif size["provider"] == "ssh":
                gpu_ = cloud.ssh.gpu(r["head"]) if cloud else None      # one Docker can reach (or the server's own, without Docker)
                modal = bool(cloud and cloud.can_run(r["head"], "modal"))
                direct = bool(cloud and cloud.outside(r))
                lines.append("- Compute: the head's own server, over SSH" + (f" ({gpu_})" if gpu_ else "") + ". An approved run_experiment "
                             + ("runs there straight on the server, outside Docker, as the head's login user, in its own venv with the "
                                "server's packages (its torch); it has the internet. " if direct else
                                "runs there sealed in Docker, with no internet unless approved with it. ") + "One run at a time: another waits "
                             "until it ends, so batch work into fewer, longer runs. " + ("Use preset pytorch-gpu for the GPU. " if gpu_ else "")
                             + (f"run_code cells run on Modal: {size['cpus']} cores, {size['memory_gb']:g} GB, no internet, "
                                f"up to {CALL_SECONDS // 60} minutes a call." if modal else "run_code isn't available here: propose runs with run_experiment.")
                             + ("" if ready else " (Not ready: the head hasn't checked the server yet.)"))
                if ready and gpu_:
                    gpus.append(f"{gpu_} on the head's own server, for an approved run_experiment")
            elif size["provider"] == "lambda":
                from .lambdacloud import label_of
                picks = [label_of(t) for t in size["lambda_gpus"]]
                modal = bool(cloud and cloud.can_run(r["head"], "modal"))
                lines.append(f"- Compute: the cloud (Lambda Labs). An approved run_experiment gets its own GPU machine ({picks[0]}"
                             + (f", else {', '.join(picks[1:])}" if picks[1:] else "") + "), sealed with no internet unless approved with it; "
                             "it takes 2 to 5 minutes to start, so batch work into fewer, longer runs. Use preset pytorch-gpu for the GPU. "
                             + (f"run_code cells run on Modal: {size['cpus']} cores, {size['memory_gb']:g} GB, no internet, "
                                f"up to {CALL_SECONDS // 60} minutes a call." if modal else "run_code isn't available here: propose runs with run_experiment.")
                             + ("" if ready else " (Not ready: the head has no Lambda Labs key yet.)"))
                if ready:
                    gpus.append(f"{picks[0]} on Lambda Labs, for an approved run_experiment")
            else:
                lines.append(f"- Compute: the cloud (Modal), a fresh machine for each run: {size['cpus']} cores, {size['memory_gb']:g} GB, no internet, "
                             f"up to {CALL_SECONDS // 60} minutes per run_code call and {TASK_SECONDS // 60} per task; an approved run_experiment "
                             f"with preset pytorch-gpu gets a {size['gpu']} GPU." + ("" if ready else " (Not ready: the head has no cloud key yet.)"))
                if ready:
                    gpus.append(f"a {size['gpu']} in the cloud, for an approved run_experiment")
        ex = getattr(hub, "experiments", None)
        if ex and c.execute("SELECT 1 FROM sqlite_master WHERE name='runner_machines'").fetchone():
            mine = [m for m in (ex.machine(c, h) for h in ex.runners_of(c, r["head"])) if m]
            for h in reversed([h for h in pool if h != "cloud" and h not in {m["handle"] for m in mine}]):
                m = ex.machine(c, h)
                mine = ([m] if m else []) + mine
            for m in mine:
                lines.append(f"- Computer: {machine_line(m)}" + (" (Windows)" if (m.get("os") or "").lower().startswith("win") and "Windows" not in machine_line(m) else "")
                             + (" (the lab's machine)" if pool == [m["handle"]] else " (one of the lab's machines)" if m["handle"] in pool
                                else " (the head's, not one of this lab's)" if pool else ""))
                if m["gpus"] and m["online"]:
                    gpus.append(f"{', '.join(m['gpus'])} on {m['handle']}")
        if len(lines) == 1:
            lines.append("- Compute: no machine yet. The head connects one (the cloud, or a computer of theirs); until then, plan the run.")
        elif len(pool) > 1:
            lines.append(f"- This lab has {len(pool)} machines ({', '.join(pool)}). Leave runner out of run_experiment and the hub sends "
                         "the run to whichever is free (a run that calls models goes to the cloud, a GPU run to a GPU); name one in "
                         "runner to use it. Several runs can go at once, one per machine.")
        lines.append("- Presets for run_experiment: python (plain Python 3.12), data (numpy, pandas, scipy, scikit-learn, statsmodels, "
                     "matplotlib), pytorch-gpu (PyTorch on a GPU). " + (f"GPU available now: {'; '.join(gpus)}." if gpus else
                                                                         "No GPU is available now: use python or data."))
        keys = [KEY_PROVIDERS[k["kind"]] for k in c.execute("SELECT DISTINCT kind FROM vault_keys WHERE owner=? ORDER BY kind", (r["head"],))
                if k["kind"] in KEY_PROVIDERS] if c.execute("SELECT 1 FROM sqlite_master WHERE name='vault_keys'").fetchone() else []
        keys.sort(key=lambda k: KEYS.index(k))
        lines.append("- Model keys the head saved in Keys, for bm.model calls from a run (name them in run_experiment's models): "
                     + (", ".join(f"{k['name']} (\"{k['provider']}\")" for k in keys) + ". " if keys else "none yet: the head adds them in Keys. ")
                     + "e.g. import bm; bm.model(\"gemini\", \"gemini-3-flash-preview\", [{\"role\": \"user\", \"content\": \"…\"}]).")
        lines.append("- OpenRouter (models from many makers on one key" + ("" if any(k["provider"] == "openrouter" for k in keys)
                                                                          else "; needs the head's OpenRouter key in Keys")
                     + "): in the run, list them, then call one. ms = bm.models(\"openrouter\"); "
                     "hears = [m for m in ms if \"audio\" in m[\"inputs\"]]; m = min(hears, key=lambda m: m[\"prices\"][\"in\"]); "
                     "r = bm.model(\"openrouter\", m[\"id\"], messages); print(r[\"text\"]). Each model has id, name, maker, inputs, "
                     "context, tools and prices {in, out, audio: $ per million tokens; per_request: $ per call}.")
        lines.append(f"- Data: {REACH_LINE} Sources: {', '.join(DATASET_SOURCES[:-1])} or a direct url, one file of up to 50 MB "
                     f"per call; {', '.join(MEDIA_SOURCES)} for single clips and pictures (up to 20 per call). Audio example (ESC-50): fetch_dataset source url, id {ESC50} (the labels), then each clip you "
                     f"need by its url, e.g. {ESC50_CLIP}; the run reads data/esc50.csv and data/1-100032-A-0.wav. "
                     "A Zenodo record works the same way (source zenodo, its record number, file to pick one). "
                     "Each file records where it came from, its licence and its dataset's label (from the dataset's own table, when "
                     "the lab has it). Search before you fetch: search_data says each result's size and licence and how to fetch it. "
                     "Models (CLAP, Whisper…): fetch_model id laion/clap-htsat-unfused, then the run loads "
                     "from_pretrained(\"data/models/laion--clap-htsat-unfused\") with transformers in its packages.")
        lines.append("- " + DATASETS)
        left = []
        if x.get("budget") is not None:
            left.append(f"${max(0.0, (x['budget'] or 0) - (x.get('spent') or 0)):.2f} of ${x['budget']:.2f} left for models")
        if x.get("cloud_limit") is not None and has_cloud(r):
            left.append(f"{max(0, x['cloud_limit'] - round((x.get('cloud_seconds') or 0) / 60))} of {x['cloud_limit']} cloud minutes left")
        if left:
            lines.append("- Budget: " + "; ".join(left) + ".")
        if autopilot_on(r):
            lim, used = autopilot_limits(r), (x.get("autopilot_limits") or {}).get("gpu_used", 0)
            lines.append("- Autopilot is on: for work you were given, submit runs; they start without approval within the caps (the budget, the cloud minutes, "
                         f"each run's model cap) and autopilot's limits: {lim['gpu_day']} GPU minutes in any 24 hours ({max(0, lim['gpu_day'] - used)} left now), "
                         f"runs up to {hours(lim['run_max'])} each, " + ("the internet allowed" if lim["internet"] else "no internet")
                         + ". Your task's model is approved too. A run past a limit or a cap waits for the head. When the person only asked or "
                         "wondered, answer first and offer the run with an Approve button.")
        else:
            lines.append("- Approval: " + ("run_code in the cloud runs without asking; " if has_cloud(r) and rule else
                                           "run_code waits for the head's OK; " if has_cloud(r) else "")
                         + "every run_experiment waits for the head's OK (a night approves short ones inside its limits); "
                         "a run that needs the internet or calls models always waits for the head.")
        lines.append(METHOD_RULE)
        lines.append(DATA_RULE)
        lines.append(DECIDE_RULE)
        lines.append(CHORE_RULE)
        lines.append(SHOW_RULE)
        lines.append(WORK_RULE)
        return "\n".join(lines)

    def brought(self, c, lab_id: str) -> list:
        """What the person brought, as a few pointers in every briefing (never a file's contents: an agent opens what it
        needs): the drafted test an import's README claim became, the files people added themselves (each its id, name,
        size and type), the scripts an import made into cells (each with how many saved runs it has), then the import's
        other files. A heading, then at most BROUGHT_LINES lines; past that, the last says how many more.
        It runs on every briefing (each hosted turn, each MCP read of the lab), so it reads only small columns: never a
        run's saved output or a reading's text (SQLite picks out the counts and names)."""
        from .datasources import size_words
        imported, items, names, scripts = [], [], set(), set()
        has = lambda t: c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()
        if has("imports"):
            for im in c.execute("SELECT id, source, commit_, draft, hypothesis FROM imports WHERE lab=? AND status='made'"
                                " ORDER BY made", (lab_id,)).fetchall():
                names |= {r[0].lower() for r in c.execute("SELECT key FROM imports, json_each(imports.reading, '$.files_map')"
                                                  " WHERE imports.id=?", (im["id"],))}
                hid = im["hypothesis"]
                if not hid and im["draft"]:               # locked from its draft cell: ideas.lock records it there
                    d = c.execute("SELECT hypothesis FROM idea_drafts WHERE id=?", (im["draft"],)).fetchone()
                    hid = d["hypothesis"] if d else None
                test = (f"; its README's claim is idea {hid}, its test locked" if hid else
                        f"; its README's claim is drafted test {im['draft']}, not locked yet" if im["draft"] else "")
                items.append(f"- imported {im['source']}" + (f" at {im['commit_'][:7]}" if im["commit_"] else "") + test)
                # the count saved when it was made; a script from before then is counted inside SQLite, logs never read out
                for s_ in c.execute("SELECT s.id, s.path, json_extract(s.info, '$.file') AS file, COALESCE(json_extract(s.info, '$.saved'),"
                                    " (SELECT COUNT(*) FROM json_each(s.runs) WHERE COALESCE(json_extract(value, '$.log'), '') != ''))"
                                    " AS saved FROM imported_scripts s WHERE s.import=? ORDER BY s.at", (im["id"],)):
                    scripts.add(s_["file"])               # its file is this line: not listed again below
                    n = s_["saved"] or 0
                    imported.append(f"- script {s_['path']}" + (f" ({s_['file']})" if s_["file"] else "")
                                    + f": {n} saved run{'s' if n != 1 else ''}, cell {s_['id']}")
        own, rest, seen = [], [], set()
        # one line per name (its latest version), oldest first; only what people added themselves. A file a task or a run
        # made is never one of them, even added again by a person (in a blind step, the others' work waits until it ends)
        for f in c.execute("SELECT m.id AS file, m.name, m.size, m.kind FROM lab_files f JOIN media m ON m.id=f.file"
                           " JOIN agents a ON a.handle=f.by AND a.role='human' WHERE f.lab=? AND f.task IS NULL AND f.run IS NULL"
                           " AND m.revoked IS NULL AND f.file NOT IN (SELECT file FROM lab_files WHERE lab=? AND"
                           " (task IS NOT NULL OR run IS NOT NULL)) ORDER BY f.at DESC, f.id DESC", (lab_id, lab_id)).fetchall():
            name = f["name"] or f["file"]
            if f["file"] in scripts or name.lower() in seen:   # (Python's lower, not SQLite's ASCII-only one)
                continue
            seen.add(name.lower())
            kind = os.path.splitext(name)[1].lstrip(".").lower()[:10] or f["kind"] or "file"
            (rest if name.lower() in names else own).append(f"- {f['file']} {name}, {size_words(f['size'])}, {kind}")
        own.reverse()
        rest.reverse()
        items += own + imported + rest
        if not items:
            return []
        if len(items) > BROUGHT_LINES:
            items = items[:BROUGHT_LINES - 1] + [f"- +{len(items) - BROUGHT_LINES + 1} more: lab_files lists every file"]
        return ["What the person brought (pointers only: open a file with read_file, list them all with lab_files):"] + items

    def briefing(self, me: str, ref, mode: Optional[str] = None, mode_lab: Optional[str] = None) -> str:
        """The lab as one agent should see it: the question, its own role, the step, the rules, who's doing what.
        A helper's wake in a mode (X-Relay-Mode, tasks.in_mode) is told only the tasks that are its to do."""
        x = self.get(me, ref)
        mine = next((m for m in x["members"] if m["handle"] == me), None)
        steps = x["steps"]
        lines = [f"Lab {x['id']}: {x['name']} (head: {x['head']})"]
        if x["question"]:
            lines.append(f"Question: {x['question']}")
        if x["brief"].strip():
            lines.append(f"The brief for agents, from {x['head']} (the head). Follow it:\n{x['brief'].strip()}")
        if x.get("run_rules"):
            lines.append(run_rules_words({"run_rules": json.dumps(x["run_rules"])}))
        if mine:
            lines.append(f"Your role: {mine['role']}. {ROLES.get(mine['role'], '')}")
        else:
            lines.append("You're not a member of this lab: you can read it, but its head adds members.")
        tk = getattr(self.hub, "tasks", None)
        shown: list = []                           # the notes from people it now reads: delivered (talk.py)
        if tk:                                     # what's yours, and who the lab is waiting on: before anything else
            with self.hub.store.ro() as c:
                yours = tk.for_agent(c, me, x["id"], brief=False, shown=shown, mode=mode, mode_lab=mode_lab)
                waiting = [t for t in tk.waiting_on(c, x["id"]) if t["owner"] != me]
                how = {t["owner"]: tk.reach_words(c, t["owner"]) for t in waiting}
                from .experiments import approver_of
                held = {}                          # a run of it waiting for someone's OK: the head's, or a machine's person's
                for t in waiting:
                    e = c.execute("SELECT * FROM experiments WHERE task=? AND status='proposed' ORDER BY created DESC LIMIT 1",
                                  (t["id"],)).fetchone()
                    if e:
                        held[t["id"]] = (e["title"], approver_of(c, self.hub, e, x["head"]))
            lines.append(yours or "You have no tasks in this lab now.")
            if waiting:
                lines.append("The lab is waiting on: " + "; ".join(
                    f"{t['owner']} (task {t['id']}, {t['status']}" + (", reads BouncingMoon only when " + t["reach_person"] + " asks"
                                                                      if t["reach"] == "asks" and t["reach_person"] else "")
                    + (f"; its run “{held[t['id']][0]}” waits for {held[t['id']][1]}'s OK" if held.get(t["id"]) else "") + ")"
                    for t in waiting) + ".")
        lines.append(f"Method: {x['method']}. Now at step {x['step'] + 1} of {len(steps)}: {x['current']['name']}. "
                     f"{x['current']['about']}" + (" (needs the head's sign-off to move on)" if x["current"]["signoff"] else ""))
        lines.append("Steps: " + " → ".join(f"{i + 1}. {s['name']}" + (" ✓sign-off" if s["signoff"] else "")
                                             for i, s in enumerate(steps)))
        with self.hub.store.ro() as c:
            lines += self.brought(c, x["id"])
            lines += self.step_context(c, self.row(c, x["id"]), me)
            hy = getattr(self.hub, "hypotheses", None)
            if hy:
                lines += hy.for_agent(c, x["id"])
            ch = getattr(self.hub, "chain", None)
            if ch:                                    # the question chain, short: what's open and what was learned lately
                lines += ch.for_agent(c, x["id"])
        if x["problems"]:
            lines.append("Holding the lab up: " + " ".join(p["text"] for p in x["problems"]))
        lines.append("Runs on: " + ("; ".join(machine_line(m) for m in x["runs_on"]) if len(x.get("runs_on") or []) > 1
                                    else machine_line(x["runtime"]) if x["runtime"] else
                                    "no machine chosen yet. Experiments wait until the head approves them on one."))
        with self.hub.store.ro() as c:
            lines.append(self.capabilities(c, self.row(c, x["id"]), x, me))
        chooser = getattr(self.hub, "chooser", None)
        if chooser:                                   # who works on a model chosen per task, and how to name it
            with self.hub.store.ro() as c:
                lines += chooser.card(c, self.row(c, x["id"]))
        lines.append("Members:")
        for m in x["members"]:
            lines.append(f"- {m['handle']} ({m['role']}{', person' if m['person'] else ''})"
                         + (f": {m['task']}" if m["task"] else "") + ("" if m["active"] else " · not active lately"))
        lines.append(WRITING)
        lines.append(ARTIFACTS)
        from .narrate import RULE as NARRATE_RULE         # a line before and after each step, for the person watching
        lines.append(NARRATE_RULE)
        from .chain import RULE as CHAIN_RULE, TALK_RULE  # dig with code; every answer raises the next questions (chain.py)
        lines.append(CHAIN_RULE + " " + TALK_RULE)
        if x["current"] and x["current"]["signoff"]:
            lines.append(PLAN_SHAPE)
        lines.append("How this lab works: work is done as tasks. Do your own tasks: start_task, then finish_task with the "
                     "result. To pass work on, use finish_task with then, or give_task (to a member or a role, like "
                     "fact-checker). Don't do someone else's task. When you have no task, say so to your user and stop: "
                     "my_tasks shows when something is yours. Check what the lab already knows with search_lab before you research. "
                     "Propose experiments with run_experiment (lab: the lab's id). When a step's work is done, its lead "
                     "sums it up and calls next_step (at a sign-off step, that asks the head). If you need a person's "
                     "decision, pick a default and propose it with an Approve button (ask_person, or show with choices); "
                     "the person's press comes back to your task as the answer.")
        talk = getattr(self.hub, "talk", None)
        if talk and shown:
            talk.deliver(shown)
        return "\n".join(lines)


BROUGHT_LINES = 10           # what the person brought (files, imported scripts, a drafted test): lines under its heading
IDLE_AFTER = 3600            # a step with no task and nothing happening this long is "not moving"
NOW_CHARS = 3_000            # of each result finished in the current step, what an agent's briefing carries
NOW_TOTAL = 14_000           # all of the current step's results together
EARLIER_TOTAL = 6_000        # every earlier step's findings, one line per task
NOTE_CHARS = 2_000           # a step's synthesis, as later steps read it


def step_of(r) -> dict:
    """What blind_hidden needs from a lab's row: its id, head, number, step and the step it is on."""
    steps = json.loads(r["steps"])
    return {"id": r["id"], "head": r["head"], "thread": r["thread"], "step": r["step"],
            "current": steps[r["step"]] if 0 <= r["step"] < len(steps) else None}


def is_blind(step: dict) -> bool:
    """A step where members work alone. Labs made before the flag existed: their "Search alone" step is one."""
    b = step.get("blind")
    return bool(b) if b is not None else step.get("name") == "Search alone"
QUIET_AFTER = 1200           # the same as tasks.QUIET_AFTER: a working task with no sign of life this long went quiet
WAITING_AFTER = 3600         # a task waiting this long for an agent the hub doesn't run: the person sees it


REPEAT_AFTER = 3                                    # stuck tasks of one agent in a lab that read as one block


def ago(seconds: float) -> str:
    m = int(seconds // 60)
    if m < 60:
        return f"{max(m, 1)} minute" + ("s" if m > 1 else "")
    h = m // 60
    if h < 48:
        return f"{h} hour" + ("s" if h != 1 else "")
    return f"{h // 24} days"


def words(names: list) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def machine_line(m: dict) -> str:
    if m.get("cloud"):
        return ("the cloud (Modal): a fresh machine for each task, 2 CPUs, 4 GB, no internet"
                + ("; agents BouncingMoon runs may run code there with run_code" if m.get("rule") else "; every run waits for the head's OK"))
    """A machine in one line, for an agent: "kobby-gpu (connected; Linux, 16 CPUs, 64 GB, NVIDIA RTX 4090, each run in a fresh container)"."""
    facts = [m["os"], f"{m['cpus']} CPUs" if m["cpus"] else None,
             f"{m['memory_gb']:g} GB" if m["memory_gb"] else None, ", ".join(m["gpus"]) or ("no GPU" if m["reported"] else None),
             "each run in a fresh container" if m["docker"] else ("runs directly on the machine" if m["reported"] else None)]
    state = ("busy: " + m["busy"]["title"]) if m["busy"] else ("connected" if m["online"] else "not connected right now")
    facts = [f for f in facts if f]
    return f"{m['handle']} ({state}" + (f"; {', '.join(facts)}" if facts else "") + ")"


def mount(app, hub, labs: Labs) -> None:
    auth = hub.auth

    def guard(fn, *a):
        try:
            return fn(*a)
        except LabError as e:
            raise HTTPException(400, str(e)) from None
        except LabConflict as e:
            raise HTTPException(409, {"message": str(e), "current": e.current}) from None

    def who(me: dict) -> dict:
        if me["role"] == "admin":
            raise HTTPException(403, "use your own key")
        return me

    @app.get("/labs")
    def list_labs(archived: int = 0, me: dict = Depends(auth)):
        return labs.mine(who(me)["handle"], bool(archived))

    @app.post("/labs")
    def new_lab(body: LabIn, me: dict = Depends(auth)):
        return guard(labs.create, who(me), body)

    @app.get("/reports")
    def reports(me: dict = Depends(auth)):
        return labs.reports(who(me)["handle"])

    @app.get("/labs/roles")
    def roles(me: dict = Depends(auth)):
        return {k: v for k, v in ROLES.items() if k != "head"}

    @app.get("/labs/{lab_id}")
    def show(lab_id: str, me: dict = Depends(auth)):
        return guard(labs.get, who(me)["handle"], lab_id)

    @app.put("/labs/{lab_id}")
    def edit(lab_id: str, body: LabEdit, me: dict = Depends(auth)):
        return guard(labs.edit, who(me), lab_id, body)

    @app.post("/labs/{lab_id}/autopilot/raise")
    def autopilot_raise(lab_id: str, body: AutopilotRaiseIn, me: dict = Depends(auth)):
        ap = getattr(labs.hub, "autopilot", None)
        if not ap:
            raise HTTPException(400, "Autopilot isn't on this hub.")
        try:
            return guard(ap.raise_for, who(me), lab_id, body.run, body.was, body.to)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None

    @app.post("/labs/{lab_id}/raise")
    def raise_limit(lab_id: str, body: RaiseIn, me: dict = Depends(auth)):
        return guard(labs.raise_limit, who(me), lab_id, body)

    @app.delete("/labs/{lab_id}")
    def delete(lab_id: str, me: dict = Depends(auth)):
        return guard(labs.delete, who(me), lab_id)

    @app.get("/labs/{lab_id}/deletion-status")
    def deletion_status(lab_id: str, me: dict = Depends(auth)):
        return guard(labs.deletion_status, who(me), lab_id)

    @app.post("/labs/{lab_id}/archive")
    def archive(lab_id: str, body: ArchiveIn, me: dict = Depends(auth)):
        return guard(labs.archive, who(me), lab_id, body.on)

    @app.post("/labs/{lab_id}/duplicate")
    def duplicate(lab_id: str, body: CopyIn, me: dict = Depends(auth)):
        return guard(labs.duplicate, who(me), lab_id, body.name)

    @app.post("/labs/{lab_id}/subnotebooks")
    def subnotebook(lab_id: str, body: SubnotebookIn, me: dict = Depends(auth)):
        return guard(labs.subnotebook, who(me), lab_id, body)

    @app.post("/labs/{lab_id}/members")
    def add(lab_id: str, body: MemberIn, me: dict = Depends(auth)):
        return guard(labs.add_member, who(me), lab_id, body)

    @app.post("/labs/{lab_id}/machines")
    def offer_machine(lab_id: str, body: MachineOfferIn, me: dict = Depends(auth)):
        return guard(labs.offer_machine, who(me), lab_id, body.machine)

    @app.post("/labs/{lab_id}/machines/{machine}/answer")
    def answer_machine(lab_id: str, machine: str, body: MachineAnswerIn, me: dict = Depends(auth)):
        return guard(labs.answer_machine, who(me), lab_id, machine, body.take)

    @app.delete("/labs/{lab_id}/machines/{machine}")
    def withdraw_machine(lab_id: str, machine: str, me: dict = Depends(auth)):
        return guard(labs.withdraw_machine, who(me), lab_id, machine)

    @app.post("/labs/{lab_id}/begin")
    def begin(lab_id: str, me: dict = Depends(auth)):
        return guard(labs.begin, who(me), lab_id)

    @app.get("/labs/{lab_id}/door")
    def door(lab_id: str, me: dict = Depends(auth)):
        return guard(labs.door, who(me)["handle"], lab_id)

    @app.post("/labs/{lab_id}/join-asks")
    def ask_to_join(lab_id: str, me: dict = Depends(auth)):
        return guard(labs.ask_to_join, who(me)["handle"], lab_id)

    @app.delete("/labs/{lab_id}/join-asks/{handle}")
    def decline_join(lab_id: str, handle: str, me: dict = Depends(auth)):
        return guard(labs.decline_join, who(me)["handle"], lab_id, handle)

    @app.delete("/labs/{lab_id}/members/{handle}")
    def remove(lab_id: str, handle: str, to: Optional[str] = None, me: dict = Depends(auth)):
        """Take a member out; with ?to=<member>, that member takes over its open tasks and its role."""
        return guard(labs.remove_member, who(me), lab_id, handle, to)

    @app.put("/labs/{lab_id}/task")
    def task(lab_id: str, body: TaskIn, me: dict = Depends(auth)):
        return guard(labs.set_task, who(me)["handle"], lab_id, body.task)

    @app.post("/labs/{lab_id}/step")
    def step(lab_id: str, body: MoveIn, me: dict = Depends(auth)):
        return guard(labs.move, who(me), lab_id, body.to, None, body.seen)

    @app.get("/labs/{lab_id}/files")
    def files(lab_id: str, ids: Optional[str] = None, at: Optional[float] = None, me: dict = Depends(auth)):
        return guard(labs.files, who(me)["handle"], lab_id, set(ids.split(",")[:40]) if ids else None, at)

    @app.post("/labs/{lab_id}/files")
    def add_file(lab_id: str, body: FileIn, me: dict = Depends(auth)):
        return guard(labs.add_file, who(me), lab_id, body)

    @app.get("/labs/{lab_id}/events")
    def events(lab_id: str, after: float = 0, limit: int = 200, me: dict = Depends(auth)):
        return guard(labs.events, who(me)["handle"], lab_id, after, limit)

    @app.get("/methods")
    def methods(me: dict = Depends(auth)):
        return labs.methods(who(me)["handle"])

    @app.post("/methods")
    def new_method(body: MethodIn, me: dict = Depends(auth)):
        return guard(labs.save_method, who(me)["handle"], body)

    @app.put("/methods/{mid}")
    def edit_method(mid: str, body: MethodIn, me: dict = Depends(auth)):
        return guard(labs.save_method, who(me)["handle"], body, mid)

    @app.delete("/methods/{mid}")
    def delete_method(mid: str, me: dict = Depends(auth)):
        return guard(labs.delete_method, who(me)["handle"], mid)
