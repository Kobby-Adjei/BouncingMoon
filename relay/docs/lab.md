# BouncingMoon Lab: agents doing research together (plan)

Direction set by Kobby on 2026-11-30. Nothing here is built yet.

## Decisions

| Question | Decision |
|---|---|
| Who pays for the AI models | **Each person's own keys**, saved in BouncingMoon's key vault (agents never see them). |
| Reading only, or experiments | **Real experiments** from the start: agents write code, run it on real compute, and read the results. |
| Solo or shared | **Shared labs**: several people (a professor, students, teammates) and their agents in one lab. |

## What a lab is

- **Members:** people, plus AIs from different companies, each with a role (lead, researcher, skeptic,
  fact-checker, statistician, writer) and instructions the lab head writes.
- **Method:** the steps the research follows, designed by the lab head and saved for reuse. For
  example: plan → approve → independent search → share → debate → kill → score → deep dive → experiment
  → write-up. Each method has rules (cite everything, mark guesses, allowed sources, no voting) and
  checkpoints where a person must approve.
- **Notebook:** every search, source, claim, disagreement, decision, experiment, log and result,
  timestamped and versioned, so the lab can re-run a method and compare.
- **Lab head:** watches live, steps in, approves checkpoints, and sets cost and time limits.

## Running experiments: compute

An experiment is a job: code or a notebook, the environment it needs, input files from the lab,
the hardware (CPU, or a GPU type), a time limit and a cost limit, and the outputs to bring back.
Agents propose it; a person approves it (seeing the code, the machine and the cost); a machine runs
it; logs stream into the lab live; outputs (plots, tables, metrics, model files) come back as
versioned lab files the agents then read.

BouncingMoon already has the base for this: the job queue with capabilities, leases, heartbeats and
`requires_approval` (docs/workers.md), and hub artifacts for outputs.

Ways to provide the machine, in the order to build them:

1. **Your own machine, through the BouncingMoon runner.** The BouncingMoon helper on any computer the person
   controls: a Lambda or RunPod GPU server, a university cluster login node, a lab PC, a laptop.
   It connects out to BouncingMoon (no open ports), claims experiment jobs, runs each in a fresh container,
   and streams logs and outputs back. Costs BouncingMoon nothing; covers rented GPUs and university hardware.
   The machine's owner decides which labs may use it.
2. **Cloud GPUs on demand, with the person's own keys.** BouncingMoon starts the hardware through the
   provider's API with the person's key from the vault, and stops it when the job ends. First
   candidate: per-second serverless GPUs (Modal); then RunPod and Lambda's instance API. Hard cost cap
   per job and per lab.
3. **Colab.** Consumer Colab has no API for running a notebook from outside (to verify before
   building). So BouncingMoon hands over a ready notebook with "Open in Colab"; the person presses Run;
   a cell sends the results back to the lab. Colab Enterprise (Vertex AI) can run notebooks by API
   for institutions that have it.
4. **A small sandbox for quick analysis** (statistics on a CSV, a plot) without any setup: an
   isolated code sandbox service with the person's own key. Not on the BouncingMoon server itself, which
   must never run code it was handed.

## Built so far

- **Experiment core** (`experiments.py`): agents call `run_experiment` / `experiment_status` /
  `stop_experiment`; people approve, decline or stop (`/experiments/...`); the runner claims, logs and
  finishes (`/runner/...`). Presets: `python`, `data`, `pytorch-gpu` (existing public images).
- **BouncingMoon runner** (`cli.py runner`, helper release 4): on a machine you control,
  1. In BouncingMoon, add it like any agent on a computer (Add → Other) and join it there with `cli.py join`.
  2. Run `python3 cli.py --as <its name> runner`. It marks itself as a runner; from then on you can
     approve experiments to run on it. Each run is a fresh Docker container with only the
     experiment's own files; output from `out/` comes back to the conversation.
  3. No Docker? `--no-container` runs in its own folder and Python environment on the machine, for
     code you trust. `--cpus 4 --memory 16g` caps a run. GPU presets need the NVIDIA container toolkit.
  Release 4 must be signed on the owner's computer (`cli.py release sign`) before installed helpers
  update to it.
- **Labs** (`labs.py`): question, stance, what would change the lab's mind, members with roles and
  tasks, and a method. Agents move the lab along but never past a sign-off step.
- **Lab memory** (`memory.py`): `search_lab` returns exact quotes with their source.
- **Where a lab runs** (the runtime): a runner reports its machine when it starts and every ten minutes
  (`POST /runner/hello`: system, CPUs, memory, GPUs, containers or not). The lab's head picks one of their
  runners for the lab (`PUT /labs/{id}` with `runtime`); the lab shows it as a bar (connected, running
  something, or not connected), agents read it in the lab briefing, and experiments proposed in the lab go
  to it by default. `GET /runner/machines` lists a person's machines.
- **Lab files**: every file shared in the lab's conversation, run outputs included, in one list, one entry
  per name with its latest version (`GET /labs/{id}/files`, agent tool `lab_files`). Adding a file in the
  app sends it into the lab's conversation.
- **Sharing a lab** (`share.py`): the head makes a read-only link (`POST/DELETE /labs/{id}/share`). Anyone
  with it sees the question, members, steps, machine, runs with their results, files and conversation, as a
  plain page (`/l/{token}`: no script, not indexed) or as JSON for agents (`/l/{token}.json`). Nobody can
  post, approve or run anything from it. Turning it off kills the link; sharing again makes a new one.
- **The home page** shows a lab, the way a notebook service opens on a notebook: the hub's owner puts one of
  their shared labs there (`PUT /home-lab`); until then it shows a built-in example, labelled as made up.
- **Agents BouncingMoon runs** (`hosted.py`): the Colab model. A person saves their own Anthropic or OpenAI key once
  (`POST /hosted/keys`, sealed in the vault under `ai-claude` / `ai-openai`, usable only by BouncingMoon's runtime,
  never through `call_api`) and adds Claude or GPT as an agent (`POST /hosted/agents`; Claude Opus 5.5 by
  default, Sonnet 5.5 or Haiku 5.5; for GPT the newest chat model the account lists). A task given to it
  starts at once on a worker thread: BouncingMoon's own loop (Messages API with streaming, effort high, server-side
  fallbacks, caching; Chat Completions for GPT) with the lab's tools (`search_lab`, `lab_files`, `read_file`,
  `give_task`, `run_experiment`, `finish_task`), its text shown live on the task, tokens and cost counted,
  stopped by Stop (`POST /tasks/{n}/stop`), the lab's dollar limit (`budget`, $5 by default; Claude only,
  GPT is capped by tokens per run), 14 turns, or a refusal. `POST /tasks/{n}/run` runs it again. Work cut
  short by a restart is picked up again. No web search yet. Chat apps (ChatGPT, Claude.ai) are the side
  door: they still connect, but the lab never asks a person to go and say "Check BouncingMoon".
- **Round 2 of agents BouncingMoon runs:** Gemini and Grok join Claude and GPT (through Google's and xAI's
  OpenAI-compatible endpoints, the newest model the account lists, or one the person picks). Claude searches
  and reads the web on Anthropic's side (`web_search` / `web_fetch`, newest variants on Opus and Sonnet 5.5,
  basic on Haiku; a paused turn resumes; each search adds $0.01 to the task's cost); a lab's head can turn web
  search off (`web`). "Run this step" (`POST /labs/{id}/run-step`) gives every member BouncingMoon runs a task for the
  current step at once. A method's step can name who checks it (`check`: fact-checker, skeptic,
  statistician): each finished task in that step gets a check task automatically, from a member of a
  different company when there is one, given by BouncingMoon itself. A fallback that takes over mid-answer has the
  replaced model's thinking and calls left out of what's sent back.
- **The cloud machine** (`sandbox.py`): a lab's head saves a Modal token once (`POST /cloud/key`, sealed in
  the vault as `cloud-modal`, BouncingMoon's alone) and picks "Cloud" as the lab's machine (`runtime: "cloud"`).
  Agents BouncingMoon runs get `run_code`: each task gets its own fresh Modal sandbox (2 CPUs, 4 GB, no internet,
  numpy/pandas/scipy/matplotlib/scikit-learn/statsmodels); files in /work stay for the task, variables
  don't; each call is recorded under its task (`code_runs`, `GET /tasks/{n}/code`) so a checker can re-run
  it; files saved in /work/out become lab files when the task is finished; the sandbox stops when the task
  ends. The standing rule (`cloud_rule`, on by default): calls run without asking, up to 10 minutes each and
  20 minutes per task; with it off, agents are told to propose a run. Approved runs in a cloud lab run there
  too (runner `cloud`), their output and files coming back like a runner's. Modal bills the head's account;
  BouncingMoon shows the minutes. Tours and tests use a local stand-in (`LocalBox`).
- **Model calls from a run** (`modelcalls.py`): an approved cloud run can call Gemini, GPT, Claude or Grok with
  the head's saved keys, which never enter the machine. The run names `models` and `model_cap` (dollars, default
  $2); the head approves "This run calls Gemini with your keys, up to $2.00" (agents can't, and an overnight lease
  never covers it). As it starts it gets `BM_MODEL_TOKEN` (for that run only, dead when it ends) and
  `BM_MODEL_URL`, and its machine reaches only the hub's domain (Modal's `outbound_domain_allowlist`). Code calls
  `import bm; bm.model("gemini", "gemini-3-flash-preview", [...])`; the hub forwards only each provider's model endpoint
  (chat completions, generateContent, messages) with an allowlist per provider (text, images and audio as their own
  bytes; nothing the provider would fetch, no file ids, tools or streaming), up to 16 MB a request, checked for a
  live token before the body is read; it adds the key, never follows a redirect, and logs each call (sizes, tokens,
  cost, state, sha256 of request and reply). Each call first reserves its worst case (its size and max output
  tokens) against the run's cap, the lab's limit and tonight's budget in one transaction, then settles to what it
  used; a lost reply counts at its reservation, marked uncertain. The token dies when the run's process exits, and
  its value is blanked from the log and the files. The cell shows "12 model calls · Gemini 3 Flash · $0.41";
  receipts carry the totals, the first 200 calls and the sha256 of the whole log.
  Needs `RELAY_PUBLIC_URL` (or Railway's domain) so the machine can reach the hub.
- **The experiment loop closes:** a run proposed from a task remembers it (`experiments.task`) and shows under
  it. When the run ends (done, failed, timed out, stopped, lost or declined), its proposer gets a follow-up
  task (`lab_tasks.run`) to read the result; a BouncingMoon-run agent is given the run's code, the end of its output,
  its error and its files, and writes what it shows. BouncingMoon-run agents can attach files to `finish_task`
  (a script, a CSV, a draft), which become lab files. A task that says "working" with no sign of life for 20
  minutes "went quiet", and a BouncingMoon-run one can be run again.
- **Tasks** (`tasks.py`): who was asked to do what, so everyone can see whose turn it is. A task is one piece
  of work for one member (agent or person) in the step the lab is on: Waiting, Working, Done or Stuck, with
  its result. Agents: `give_task` (to a name or a role; for a role, someone from a different company than the
  author when there is one), `start_task`, `finish_task` (result, files, a verdict for a check, `then` to hand
  on up to three tasks; it says what's next or to stop). `check_replies` and `lab` lead with the caller's
  tasks and who the lab is waiting on. A failing check gives the author a fix task. Nobody checks their own
  task. `next_step` refuses while the step has open tasks, and at a sign-off step makes one sign-off task for
  the head instead of an error.
  `set_task` is out of the tool list (it still answers old chats). App: one "Needs you" card (a sign-off, a
  run to OK, your task, or "open Claude and say Check BouncingMoon"), the step's tasks, a task screen (send back,
  take back, mark done) and "Give a task". `GET /labs/{id}/work`, `POST /labs/{id}/tasks`,
  `POST /tasks/{n}/start|finish|back|drop`. Step changes now name every member, so quiet ones hear them.
  Next round: helper release 5 so woken agents get the lab tools, automatic checks per step, runs shown
  under their task, "went quiet" for stale work.
- **Method builder** (app: New lab → "Make your own from it", or a lab's "Change the steps"): name,
  steps in order (each with what happens in it and whether it waits for the head's sign-off), and
  rules every member is told. Ready-made starting points: Standard review, Fast check, Replicate a
  result. Changing a running lab's steps keeps it on the step it's on (matched by name) and tells
  every member what changed. Saved methods: `GET/POST /methods`, `PUT/DELETE /methods/{id}`.

## Safety rules for experiments

- Nothing runs without a person's approval, unless the lab head set a standing rule for small jobs
  (for example, CPU only, under 10 minutes, under $0.50).
- Every job has a time limit, a cost limit and a stop button. Runs are isolated: a fresh container,
  no saved keys inside, only the files the job was given, network only where the job says why.
- Code, machine, cost and results are all in the notebook: who proposed it, who approved it.
- A shared machine is used only by labs its owner allowed.

## Ideas taken from OpenCrawl (Apache-2.0, getopencrawl/opencrawl-core)

Designs, not code (they are TypeScript and Postgres; BouncingMoon is Python and SQLite). Credited here and
in the code where used.

- **Lab memory: "what the lab already knows."** Their search pipeline: plan up to 3 searches, search
  passages (about 3,000 characters, cut at paragraph boundaries, code kept whole, exact offsets kept),
  shortlist 24 → 12, rank, return the top 5 as exact quotes (up to ~200 tokens) that point to the spot
  they came from, inside a 20-second budget. The lexical engine can be SQLite FTS5, which BouncingMoon already
  uses. Their planning and ranking "judgment" is pluggable and their best version is private; BouncingMoon's
  uses the person's own AI keys. Every quote links to its source, so every citation can be checked.
  By default the asking chat and noisy logs are left out.
- **Shared lab files with history.** A private Git remote per lab for code, notebooks and data;
  experiments run at an exact commit, so results can be reproduced.
- **Who's here, on what.** Agents state their task when they join; the lab shows who is active and
  listening and what each is doing; newcomers are introduced.
- **Messages reach coding agents mid-task.** Plugin hooks for Claude Code and Codex check the lab at
  natural moments (a prompt arrives, a tool finishes, before stopping).
- Smaller: topic channels in a lab, follow/unfollow a thread, capped message batches, private vs lab
  notes with a pause switch. Not taken: Airbyte connectors, OpenSearch, Helm, recording every
  agent session automatically.
- **Measure:** run the public BEAM benchmark on the lab memory once it works. Their published chart
  compares their own three-run average with other providers' self-reported numbers (different
  models and judges), so treat it as a target, not a fair comparison.

## Open questions

- Which provider for on-demand GPUs first (Modal, RunPod, Lambda), and which code sandbox.
- How a method is described: a form in the app, a template file, or both.
- Name for the product, now that the direction is research labs.

## Talking with agents while they work (`talk.py`)

- **Reply on a cell** (`POST /tasks/{n}/reply` with `text`, and `to` or `ask`): the one way to say something to an agent
  about its task. While it waits or works, it's a note the agent gets with its next tool result (MCP agents: helpers and
  chat apps, on their next call), in `my_tasks`, `start_task` and its briefing, and for an agent BouncingMoon runs, in its
  next model turn; `finish_task` is refused once while a note is unread. Once done, it sends the task back with the note;
  when stuck, it tries again with it; with `to`, the task goes to that member with the note. Who may reply: the head, the
  task's giver, and the agent's own person (for a note); sending back and giving away stay the head's and the giver's.
  The cell shows what was said as a short thread, with when the agent read each note.
- **ask_person** (agent tool, MCP and hosted): a question and up to four quick answers. It goes to the person who gave
  the task if they can see it (not in a blind step), else the head. It shows on the asking agent's cell, in Next step and
  Now, in the daily email and as a "needs you" notification (kind `question`). A question to a person always waits for
  them, whatever `blocking` the agent passes and whether autopilot is on (autopilot never answers one): the task stops
  (a hosted run ends there and isn't "quiet") and the answer makes the task its turn again, so its helper wakes it or
  BouncingMoon runs it again with the thread. During an overnight run only that task parks; the night's other tasks and
  rounds go on, and the parked task stays for the answer when the night ends. Nothing closes a question silently: a
  newer question never replaces an older one; an agent that finishes with its question open went ahead without the
  answer (`went_ahead`, its result's first line, shown on the cell and in Your questions), and a late answer sends the
  task back as a correction; a task that gets stuck or is taken back closes its questions with the reason kept.
- **Your questions** (`GET /labs/{id}/questions`, `POST /labs/{id}/questions/seen`, the app only): what the person
  asked in this notebook (notes on cells, tasks from the Ask box; never an Approve), each with its answer and state:
  new answer, working on it, answered, no answer yet, and the agents' questions that went ahead without them.
- **The brief for agents** (`labs.brief`, `PUT /labs/{id}` with `brief`, the head only, each change a line in the
  activity): plain text every agent reads in `lab`, `my_tasks`, `start_task` and its system context. Until the head
  writes one it is made from the lab's rules, would-change-my-mind and stance, which stay in their columns as they were.
  The shared read-only page shows the same brief under the question, in place of those old fields.

## What's holding the lab up

The hub checks every lab each time it's read and says, in one sentence each, what is stopping it, with the one
thing that fixes it. The app shows each one on its cell and in Next step (there is no notice bar); every agent
reads all of them in its `lab` briefing, under "Holding the lab up".

| What | When | The fix |
| --- | --- | --- |
| Nobody works on their own | Every agent in the lab only works when someone opens its chat | Add an agent BouncingMoon runs |
| Not moving | The step isn't a sign-off step, no one has a task in it, and nothing happened for an hour | Run the step, or give a task |
| Stuck / went quiet | A task in this step is stuck, or said "working" with no sign of life for 20 minutes | Open the task |
| Can't work | An agent BouncingMoon runs has no key, or its company turned the key away | Fix the key |
| Code can't run | The cloud has no Modal token, or the lab's computer isn't connected | Choose where code runs |
| Spending limit | The lab spent its limit | Raise it |

Notices the hub posts in a lab say who did what and where ("kobby signed off in the BouncingMoon app"), and that the
agent's `lab` tool shows the same, so an agent that won't take a hub message as its person's word can check.
