# Relay (BouncingMoon Lab) — System Design & UX Redo Specification

> **Handoff brief for Claude:** This document catalogs every architectural flaw, workflow dead-end, and UX issue currently preventing Relay from functioning as a real tool for researchers, along with concrete specifications for what requires a **system-level redo** versus a **targeted UX fix**.
>
> **Note on naming in the working tree:** User-facing strings are actively being rebranded from `Relay` to `BouncingMoon`, while module paths (`relay/`), CSS paths (`/static/relay.css`), storage keys (`relay_key`), token prefixes (`rly_*`), and the system sender constant (`hub.SYSTEM = "relay"`) remain `relay`. Keep wire/storage/protocol identifiers stable so existing sessions, assets, and tests do not break, while keeping user-facing copy consistent.

---

## Executive Diagnosis: Why This Won't Produce Research Results Today

Relay's core thesis—**multi-provider AI agents taking adversarial research roles (lead, researcher, skeptic, fact-checker, statistician, writer), following an explicit method with human sign-off gates, and running reproducible code**—is strong.

However, **~80% of its current failures come from a core system-design mismatch**:
1. **A Research Lab was bolted onto a Chat Message Bus.** A lab is stored as a chat thread (`labs.thread`), lab files are chat attachments (`message_media`), step transitions only post a chat message, and `lab_tasks.result` truncates findings to a 240-character first line because the backend assumes *"the conversation stays the full record."* Chat is an unstructured stream; research requires a **state machine over structured artifacts, full evidence, and shared files**.
2. **One `agents` table hides three incompatible execution models:** (a) passive MCP chat apps (`claude.ai`, `ChatGPT`) that cannot wake up unless a human manually types *"Check Relay"* in another app, (b) active server-hosted worker loops (`hosted.py`) with a **crippled subset of tools**, and (c) Linux compute runners (`caps=["experiment"]`).
3. **Storage, Compute, and Agent Context are disconnected silos.** Uploaded lab files are never mounted into cloud sandboxes; hosted agents cannot pass `preset` (GPU/data), `requirements`, or `inputs` to `run_experiment`; 3 of 4 AI providers have zero web/literature access; and no hosted agent can view generated plots or PDF figures.

---

## Part 1 — System Design Redos (Core Architecture)

### Redo 1: Replace 240-Char Chat Snippets with Full Structured Lab State & Step Context
**Files:** `relay/tasks.py`, `relay/labs.py`, `relay/hosted.py`, `relay/connector.py`

#### Current Bugs
1. **240-character truncation destroys findings and fact-checking:**
   - `tasks.py:62-64` defines `first_line(text, n=240)`.
   - `tasks.py:248-249` writes `first_line(result)` into `lab_tasks.result` instead of the full result.
   - Downstream, `tasks.start()` (`tasks.py:225-228`), `hosted.task_text()` (`hosted.py:761-764`), and `connector.py:1061-1065` pass `t["result"]` into `ctx["checking"]`. **Every `fact-checker` or `skeptic` checking a task only receives the first 240 characters of line 1—stripping away all citations, URLs, tables, and arguments.**
   - In the UI, `taskScreen()` (`web/app.js:4406-4407`) also displays `t.result`, hiding 95% of the agent's output behind a one-line snippet.
2. **Agents wake up in a context vacuum:**
   - `hosted.system_prompt()` (`hosted.py:727-742`) and `labs.briefing()` (`labs.py:502-549`) give an agent the lab's question, step name, rules, and member list, **but zero completed task results from the current or prior steps and zero recent lab messages**.
   - During Step 4 (*Debate*) or Step 9 (*Write-up*), an agent has no idea what Step 2 (*Search alone*) or Step 3 (*Share*) found unless it guesses exact keywords for `search_lab`.

#### Required Redo
- **Schema & `tasks.py`:**
  - Store the **full** `result` text (up to e.g. 32,000 chars) in `lab_tasks.result`, and add a separate `summary TEXT` column (populated via `first_line(result, 240)`) for compact list rows (`taskRow` in `web/app.js:4303`).
  - Add structured `sources TEXT DEFAULT '[]'` (JSON array of `{url, title, quote}` or file/experiment refs) to `lab_tasks` and `finish_task` so citations are first-class data, not just prose.
  - In `tasks.start()` (`tasks.py:225-228`), pass the **full** `result`, `sources`, and extracted text/digests of attached `files` in `ctx["checking"]`.
- **Step Context Injection (`labs.py` + `hosted.py`):**
  - Extend `labs.briefing()` (or a new `labs.step_context(c, lab_id)`) to automatically include:
    1. Structured summaries/results of **all completed tasks in the current step** (except during blind steps like `"Search alone"`, where isolation is intentional—add a `blind: bool = False` flag to `StepIn` in `labs.py:78-83`, enabled on `"Search alone"`!).
    2. A persisted **Step Synthesis** per completed prior step (`lab_step_notes(lab, step, summary, updated)`), written when a step finishes or advances.
    3. The last ~10 human/high-signal messages in the lab thread so human steering in chat is never missed.

---

### Redo 2: Build a Real Lab Orchestrator & Role-Aware Step Engine
**Files:** `relay/labs.py`, `relay/hosted.py`, `relay/tasks.py`, `relay/connector.py`

#### Current Bugs
1. **Labs start dead:** `labs.create()` (`labs.py:333-361`) inserts the lab at Step 0 (`Plan`) and posts a system message, creating **zero tasks**. Even with a `lead` agent whose role says *"breaks each step into tasks and gives them out"* (`labs.py:35`), nothing runs.
2. **`hosted.py` is missing `next_step`:** External MCP agents have `tool_next_step` (`connector.py:1094-1112`), which calls `hub.tasks.ask_signoff()` at sign-off steps or `hub.labs.move()` otherwise. **Relay-run agents (`hosted.py:75-103`) do not have `next_step` in `TOOLS` at all.** Hosted labs can never advance steps or request head sign-off on their own.
3. **`labs.move()` doesn't wake hosted agents:** Moving to a step (`labs.py:472-500`) only calls `hub.post()`, which does not enqueue any `lab_tasks`, so every step transition stalls until a human manually intervenes.
4. **`hosted.run_step()` ignores roles:** `hosted.run_step()` (`hosted.py:466-489`) gives *every* hosted member in the lab the exact same generic task (`"<Step name>: <Step about>"`), causing `writer`, `statistician`, `skeptic`, and `lead` to run duplicate generic prompts simultaneously.
5. **Chat `@mentions` to hosted agents black-hole:** Posting `@claude what about X?` in the lab conversation (`POST /messages`) never triggers `hosted.py` (`on_turn` only fires on `tasks.give`).

#### Required Redo
- **Add `next_step` to `hosted.py` `TOOLS` (`hosted.py:75-103` & `call()` at `682-724`):**
  - Mirror `connector.py:1094-1112`: refuse if open tasks remain in the step; if `current["signoff"]` is true, call `hub.tasks.ask_signoff(c, me, lab)` (with a synthesized step summary, not concatenated 1-liners); if `signoff` is false, advance `hub.labs.move()` and trigger the next step's kickoff.
- **Role-driven Orchestration on Lab Start & Step Entry (`labs.py` + `hosted.py`):**
  - Define an orchestrator hook on **Lab Creation** (when `question` is non-empty and hosted agents exist) and **Step Transition** (`labs.move` forward):
    - **If the lab has a hosted `lead`:** Give the `lead` a coordinator task for the newly entered step: *"Step N (<name>): <about>. Review prior findings, break this step into specific tasks for the right roles (`give_task`), or synthesize and call `next_step` when complete."*
    - **If `run_step` is pressed (or no `lead` exists):** Dispatch tasks **by role affinity** for that step (e.g., `Search alone` → `researcher`s; `Debate` → `skeptic` + `researcher`s; `Experiment` → `statistician`/`lead`; `Write-up` → `writer`/`lead`), rather than sending identical prompts to irrelevant roles.
- **Route `@mentions` of hosted agents in Lab threads (`hub.py` `post_hooks` / `tasks.py`):**
  - When a human `@mentions` a hosted member inside a lab's conversation (`reply_to` in `lab.thread`) without an existing task hook, automatically create a `work` task in the current step from that message text so the hosted agent actually answers in-thread and records the work cleanly.

---

### Redo 3: Provider Capability Parity — Web Search, Academic Literature, Vision & Pricing
**Files:** `relay/hosted.py`, `relay/memory.py`, `relay/media.py`, new `relay/literature.py`

#### Current Bugs
1. **75% of providers cannot browse the web or open cited URLs:**
   - `hosted.py:139-142` and `729-731` enable `web_search` / `web_fetch` **only for `claude`**. OpenAI (`GPT`), Google (`Gemini`), and xAI (`Grok`) get `"You can't browse the web."`
   - Assigning Gemini as `fact-checker` (*"Opens every cited source and checks that it really says what was claimed"*, `labs.py:38`) or GPT as `researcher` guarantees failure or hallucination.
2. **Zero scholarly literature tools:**
   - General web search struggles with paywalled papers, arXiv preprints, citation graphs, retraction checks, and exact BibTeX/DOI verification.
3. **Hosted agents are completely blind to images, plots, and PDF figures:**
   - `hosted.py:701-703` (`read_file`) only calls `hub.media.doc_text(mid)` and returns `"That file has no text"` for images/plots. When `run_code` outputs `out/loss_curve.png`, **no hosted agent can see the plot it just generated**.
   - `memory.py:233` instructs agents: `"Open a document with view_media, an experiment with experiment_status"`—**neither tool exists in `hosted.py`!**
4. **Lexical-only `search_lab` (`memory.py`):**
   - `memory.py:87-99` runs pure SQLite FTS5 exact-token matching (`unicode61`), missing synonyms/paraphrases (`"curriculum learning"` vs `"short-first ordering"`), and keeps all superseded file versions (`v1`, `v2`, `v3`) mixed together in `lab_memory` without marking outdated versions.
5. **Broken cost accounting & rigid 14-turn cutoff:**
   - `hosted.py:43` (`PRICES`) only lists `claude-*`. **OpenAI, Gemini, and Grok calculate `cost = 0.0` (`hosted.py:613`)**, never incrementing `labs.spent` and bypassing `labs.budget`!
   - `TURNS_MAX = 14` (`hosted.py:44`) aborts legitimate multi-paper verification or iterative code-debugging runs as `Stuck`.

#### Required Redo
- **Build Relay-native Research Tools in `hosted.py` (and `connector.py`) for ALL providers:**
  1. `search_papers(query, year_from?, limit?)` (`relay/literature.py`): Query **OpenAlex**, **Semantic Scholar**, and **arXiv** APIs directly from the hub (no user API key needed; optional polite-pool email/key). Return structured `{title, authors, year, venue, doi, arxiv_id, url, pdf_url, citation_count, is_retracted, abstract}`.
  2. `fetch_url(url)` / `web_search(query)`: Provide hub-side safe HTTP reader (reusing Relay's existing public-IP/SSRF guards + HTML-to-text/PDF extractor in `media.py`) for **all** providers (`openai`, `gemini`, `grok`, `claude`), plus native provider search grounding (OpenAI web search / Gemini Google Search grounding / xAI live search) or a pluggable search key (Brave/Tavily/Exa) so every `fact-checker` can actually open every cited URL and DOI.
  3. `view_file(id, page_or_at?)` & `experiment_status(id)`: Add both tools to `hosted.py` `TOOLS`. Support returning multimodal image content blocks (PNG plots from `/work/out`, rendered PDF pages from `media.py`, contact sheets) to `ClaudeChat` and `OpenAIChat`/`GeminiChat`/`GrokChat` vision inputs. Fix `memory.py:233` tool names to match.
- **Upgrade `memory.py`:**
  - Filter out or clearly tag superseded document versions (`v1` when `v2` exists in the lab) during `search()`.
  - Add Porter stemming (`tokenize='porter unicode61 remove_diacritics 2'`) to `lab_memory` FTS5 as an immediate zero-dependency recall boost, plus optional embedding rerank when an OpenAI/Gemini key is saved.
- **Fix `PRICES` & `TURNS_MAX` in `hosted.py`:**
  - Populate pricing tables (or pattern-matched per-family rates + fallback conservative estimate) for `gpt-*`, `o*`, `gemini-*`, and `grok-*` so `labs.spent` and `labs.budget` actually govern every provider.
  - Raise `TURNS_MAX` from `14` to `32` (with duplicate-tool-call loop detection so genuinely stuck loops fail fast without killing deep research).

---

### Redo 4: Shared Lab Workspace & Real Research Compute
**Files:** `relay/sandbox.py`, `relay/experiments.py`, `relay/hosted.py`

#### Current Bugs
1. **Cloud sandboxes cannot read the lab's own files OR external data:**
   - `ModalBox` (`sandbox.py:64-85`) runs with `block_network=True` **and never copies any lab files into `/work`**.
   - Neither `Cloud.run_code()` (`sandbox.py:180-213`) nor `Cloud._experiment()` (`sandbox.py:251-289`—which completely ignores `x["inputs"]`!) mounts `lab_files` into the sandbox. If a researcher uploads `dataset.csv` to the lab's `Files` tab, Python code in `run_code` or `run_experiment` gets `FileNotFoundError`.
2. **Hosted agents cannot use GPUs, `data` preset, pip packages, or input files on runners:**
   - Compare `ExperimentIn` (`experiments.py:75-87`) with `hosted.py`'s `run_experiment` tool (`hosted.py:87-90` & `719-721`):
     - `ExperimentIn` supports `preset` (`python`, `data`, `pytorch-gpu`), `requirements`, `inputs`, and `filename` (`.py`, `.ipynb`).
     - `hosted.py` strips ALL of those out, hardcoding defaults (`preset="python"`, `requirements=[]`, `inputs=[]`, `filename="main.py"`).
     - `preset="python"` is bare `python:3.12-slim` with **zero packages** (`experiments.py:52`)—**not even `numpy` or `pandas`, and `gpu=False`!** Even when a researcher connects an RTX 4090 runner, every experiment proposed by a Relay-run agent crashes on `import numpy` or `import torch`.
3. **Hardcoded 6 CPU packages in Cloud (`sandbox.py:40-41`):**
   - `Cloud._experiment()` (`sandbox.py:265-269`) logs *"Extra packages (...) need a machine of your own for now"* and runs the code anyway without installing `requirements`, guaranteeing an `ImportError`.

#### Required Redo
- **Mount Lab Files into Every Run (`/work` / `/work/files`):**
  - Before first execution in `ModalBox` (`sandbox.py`) and `LocalBox` (for tests/demos), automatically stage the lab's current files (`labs.files` up to a sensible size cap, plus any explicit `inputs` media IDs) into `/work/` (or `/work/data/`, listed in the system prompt so agents know exact paths like `data/order-1b.csv`).
  - In `Cloud._experiment()` (`sandbox.py:251-289`), stage `x["inputs"]` (and lab files) into `/work/` just like `experiments.claim()` provides `input_files` to external runners (`experiments.py:382-388`).
- **Expose Full `run_experiment` Schema in `hosted.py` (`hosted.py:87-90, 718-723`):**
  - Add `preset` (`enum: ["python", "data", "pytorch-gpu"]`, default `"data"` instead of bare `"python"`!), `requirements` (`array` of package specs), `inputs` (`array` of `m_…` IDs), and `filename` to `hosted.py`'s `run_experiment` schema and pass them through to `ExperimentIn`.
- **Upgrade `ModalBox` (`sandbox.py:62-98`):**
  - Support dynamic `requirements` in `ModalBox` by building `modal.Image.debian_slim(python_version="3.12").pip_install(*( list(PACKAGES) + reqs ))` (Modal caches image layers automatically by package tuple!).
  - Support GPU selection (`gpu="T4" | "A10G" | "A100"`) on Modal for approved `pytorch-gpu` experiments when the lab's runtime is `cloud`, showing estimated Modal GPU rate on the approval card before the head clicks **Approve and run**.
  - Allow controlled network access (`network: bool = False`) on **explicitly human-approved** `run_experiment` runs when code needs to pull public HuggingFace/OpenML/arXiv datasets, displaying `"Network: Needs internet (stated why)"` prominently on `expCard`.

---

### Redo 5: Cleanly Separate Autonomous Lab Agents, External Chat Apps, and Compute Machines
**Files:** `relay/hub.py`, `relay/labs.py`, `relay/experiments.py`, `relay/web/app.js`

#### Current Problem
- `GET /agents` returns humans, autonomous `hosted` agents, passive MCP OAuth connectors (`when_asked`), woken CLI agents, and Linux Docker runners (`caps=["experiment"]`) in one flat table.
- Users connect ChatGPT/Claude via OAuth thinking they added lab workers, put them in a lab, and hit `"No one here works on their own"` (`labs.py:224-229`). Conversely, to add a GPU machine, users are told to go to **Agents → Add → Other** (`web/app.js:4644`).

#### Required Redo
- Treat the three concepts distinctly in API metadata and UI IA:
  1. **Lab Models / Agents (`Runs in lab`):** Server-run models (`hosted.py`) or verified active helper daemons (`listening == true`) that execute lab tasks immediately.
  2. **Compute Machines (`Machines`):** Dedicated `/machines` / `add/machine` creation & listing flow (never mixed into "Add an MCP chat app").
  3. **Connected Chat Apps (`Connectors`):** Positioned under Integrations / Side-door apps for pulling lab context into Claude Desktop, Cursor, or ChatGPT—not confused with autonomous lab staff.

---

## Part 2 — UX, Onboarding & Screen-Level Issues

Each item below specifies whether it is a **Quick Fix** (can be patched immediately) or **Tied to Redo** above.

### UX-1: Sign-In & Default Navigation Drop Users Into `Agents` Instead of `Labs`
- **Type:** Quick Fix + IA Redo
- **Where:**
  - `relay/web/app.html:1100-1103` (`Agents` button has `aria-pressed="true"` by default)
  - `relay/web/app.js:695` (`let route = "agents"`), `924` (fallback `#agents`), `986`, `1300`, `1363`, `1443`, `1477`, `1479`, `5019-5020`, `5027` (`goTab(agents)`)
- **Why it hurts:** `landing.html` sells a shared research lab, but signing in drops every user onto `Agents → "Connect your first AI"` (`firstApp()`, `app.js:1572-1575`), pushing them straight into passive MCP OAuth app setup instead of starting a lab.
- **Fix:** Make `labs` (`goTab(labsList)`) the default post-sign-in route and fallback route across desktop and mobile. Keep `Labs` first in `topseg` and `rail` (already first visually, just never selected on boot!).

### UX-2: Cold-Start Setup Tax & Dead-End `New Lab` Member Picker
- **Type:** UX Redo
- **Where:** `relay/web/app.js:4103-4167` (`newLab()`), `4473-4523` (`hostedAdd()`), `4652-4678` (`cloudSetup()`)
- **Why it hurts:**
  - In `newLab()` (`app.js:4165`), if a new user clicks **Start a lab** before configuring agents, `"Who's in it"` simply renders plain text: `"Connect an agent first: it joins the lab with a role"`—with **no button** to add an agent inline and no default team template!
  - Getting a multi-provider lab with compute requires pasting keys from up to 4 AI consoles + a 2-part Modal token before seeing a single result.
- **Fix:**
  1. Inside `newLab()`, add one-click **Starter Lab Rosters** (e.g., *"Quick Research Team: Lead + Researcher + Fact-Checker + Skeptic"*) and inline key/model setup (even with **1 single AI key** to start—e.g. spinning up `claude-lead`, `claude-skeptic`, `claude-checker` with distinct role prompts immediately, then layering in OpenAI/Gemini/Grok keys when available).
  2. Provide a zero-Modal **built-in lightweight Python sandbox** option (or pre-configured hub Modal key when the hub owner sets `RELAY_MODAL_TOKEN` at the server level) so invited lab members/students don't each have to create their own Modal account just to run a `pandas` script.

### UX-3: Passive Chat Connectors (`when_asked`) Allowed Into Labs Without Warning + Dropped `ask_app` Card
- **Type:** Quick Fix
- **Where:**
  - `relay/web/app.js:4129-4147` (`newLab` member list)
  - `relay/web/app.js:4336-4367` (`needsYou()`) vs. `relay/tasks.py:413-417` (`work()`)
- **Why it hurts:**
  1. `newLab()` lists passive OAuth chat apps (`ChatGPT`, `Claude` app) identically to autonomous `Runs in Relay` agents (`"Person"` vs `"Anthropic"`/`"OpenAI"`), giving zero hint that OAuth chat apps **cannot run tasks automatically**.
  2. `tasks.py:417` emits `{"kind": "ask_app", "agent": agent, "tasks": ids}` in `work.needs_you` when a passive chat app has open tasks, **but `needsYou()` in `web/app.js:4336-4358` only handles `"signoff"`, `"run"`, and `"yours"`, silently dropping `"ask_app"`!** If a lab mixes 1 hosted agent and 1 passive chat agent, `nobody_runs` doesn't fire and `needsYou` never tells the user how to wake the passive agent.
- **Fix:**
  1. Render `ask_app` cards in `needsYou()` (with a one-tap button to switch that role to a hosted agent or copy the prompt).
  2. In `newLab()` and `Members`, badge each agent clearly as `Autonomous` vs `Manual (only runs when you open its app)` and group Autonomous agents at the top.

### UX-4: Misleading Global `"Web search on"` Toggle & `$0.00` Spend Illusion
- **Type:** Quick Fix + Redo 3
- **Where:** `relay/web/app.js:4525-4542` (`spendLine()`), `relay/hosted.py:43, 729`
- **Why it hurts:** `spendLine()` renders `AI spend $0.00 of $5.00 · Web search on · turn off` on the lab header even when (a) every agent in the lab is GPT/Gemini/Grok (which currently cannot search the web at all AND report `$0.00` spend regardless of token usage), and (b) hitting the `$5.00` limit triggers `problemCard` (`web/app.js:4382`) where `budget: null` renders **no button** to raise the limit!
- **Fix:**
  1. Wire `budget` in `problemCard()` (`web/app.js:4382`) to open the spending-limit `confirmSheet` right from the alert card.
  2. Alongside Redo 3 (giving all providers search & real pricing), show honest capability badges per member if any model lacks web/vision.

### UX-5: Lab Conversation Composer Mislabels Hosted Agents & Silently Drops Messages
- **Type:** Quick Fix + Redo 2
- **Where:** `relay/web/app.js:3702-3706` (`helloNote`), `3784-3795` (`answersDot`, `paintGoes`), `3801-3809` (`paintPick`)
- **Why it hurts:** All four functions check `a.answers === "instantly"` and **forget `a.answers === "relay"`**! When a researcher clicks **Open the lab's conversation** (`app.js:4249`) and types a message or `@mentions` a hosted agent:
  - The UI bar above the input falsely says **`"Reads it when you ask"`** (treating hosted agents like asleep chat apps), AND
  - Sending the message never wakes `hosted.py` anyway.
- **Fix:** Treat `a.answers === "relay"` (when `hosted.state === "ready"`) as immediate alongside `"instantly"` in `answersDot`, `paintGoes`, `paintPick`, and `helloNote`, and hook lab-thread `@mentions` into `hosted.py` (Redo 2).

### UX-6: Proposed Experiments Force Context-Switching Into Raw Chat Scroll
- **Type:** UX Redo
- **Where:** `relay/web/app.js:4253-4261` (`labHome` `runsBlock` and `asks`), `4408-4410` (`taskScreen` `runsSec`), `4913-4974` (`expCard`)
- **Why it hurts:** When an agent proposes an experiment, `labHome` shows `"Needs your OK → Review it"`, and clicking **Review it** (or clicking any finished run under **Runs**!) executes `nav("activity/" + lab.thread)`—dumping the researcher out of the Lab and into the bottom of a long raw chat transcript where they have to scroll up to locate the `Experiment:` bubble!
- **Fix:** Add a dedicated **`labs/<lab_id>/runs/<eid>`** screen (or inline expandable `expCard` directly inside `labHome`'s `needsok` card and `Runs` list) showing full code, diff/inputs, preset/GPU/network badges, **Approve and run / Decline / Stop**, live log readout, and output plots/files **without leaving the Lab**.

### UX-7: Task Screen Hides Full Output, Citations & Plots
- **Type:** UX Redo (paired with Redo 1)
- **Where:** `relay/web/app.js:4391-4471` (`taskScreen`)
- **Why it hurts:** `taskScreen` renders `t.result` in a plain `<p class="tres">` (currently 240 chars, unformatted) and says `"2 files with it, in the lab's Files"` as unclickable hint text (`app.js:4407`), forcing the user to back out, switch tabs to `Files`, and hunt for which file came from that task.
- **Fix:** Render the full task result with `richText()` / Markdown formatting, clickable source links, and actual `fileCard()` components (including inline plot thumbnails) right inside `taskScreen`.

### UX-8: Adding a GPU Machine Is Hidden Under `"Agents → Add → Other"`
- **Type:** UX Redo (paired with Redo 5)
- **Where:** `relay/web/app.js:4639-4647` (`labRuntime`), `1594` (`APPS` `"other"`)
- **Why it hurts:** In `Where this lab runs`, clicking `"Use a computer of your own"` tells the researcher: *"1. On the computer, connect it like any agent: Add → Other. 2. There, run `python3 cli.py --as its-name runner`."* `"Add → Other"` asks them to configure a *"remote MCP server (Streamable HTTP)"* (`allowGuide`, `app.js:1645`)—which isn't even how `cli.py join` works unless they expand *Advanced → Use a token* or create an invite! That flow is completely broken for non-owners and confusing even for owners.
- **Fix:** Create a dedicated **`labs/<id>/machine/new`** (or **`add/machine`**) screen that asks one question (*"Name this machine, e.g. lab-4090"*), creates a runner invite/token with `experiment` capability pre-attached, and gives **one copy-paste terminal command** (`curl -fsSL <origin>/install.sh | sh -s -- <code_or_token> runner`) while polling `/runner/machines` until the machine lights up green and auto-selects it for the lab.

### UX-9: Shared Read-Only Lab Page (`/l/{token}`) Is Missing Structured Research Output
- **Type:** UX Redo
- **Where:** `relay/share.py:120-167` (`snapshot`), `214-284` (`lab_body`), `358-360` (`shared_page`)
- **Why it hurts:**
  1. `share.py` was written before `tasks.py` and `sandbox.py` (`code_runs`): **a shared lab page shows zero `lab_tasks`, zero fact-check verdicts (`holds` / `partly` / `fails`), and zero cloud `code_runs`!** Instead, it dumps up to 300 raw chat messages (`Task 1 for @claude...`, `Task 1 done...`).
  2. `share.py:359` hardcodes *"Experiments run on `<head>`'s own machine, only after `<head>` approves each one"*, which is false when `runtime == "cloud"` with `cloud_rule` enabled.
- **Fix:** Redesign `share.py` as a clean **Read-Only Research Notebook**:
  - Question + Current Stance + *"What would change our mind"*
  - Step-by-step Findings & Synthesis (each step's completed tasks, inline plots/files, `code_runs` cells, and fact-check verdicts)
  - Approved Experiments (`runs`), Versioned Files, and accurate Runtime provenance (Cloud Modal sandbox vs. `<head>`'s machine)
  - Fold raw chat messages into a collapsed `<details><summary>Full lab transcript</summary>` at the bottom.

---

## Part 3 — Phased Implementation Plan for Claude

Execute these changes in 5 testable phases so the test suite (`pytest relay/tests`) stays green at every checkpoint:

### Phase 1: Fix Data Truncation, Task Context, Budget & Immediate UX Bugs
- [ ] **`relay/tasks.py`**: Keep full `result` (up to 32k chars) in `lab_tasks.result`; add `summary` column (`ALTER TABLE` migration) for 240-char list previews. Pass full `result` + attached file digests in `ctx["checking"]`.
- [ ] **`relay/labs.py` + `relay/hosted.py`**: Inject current-step completed task results (unless step is marked `blind`), prior-step summaries, and recent thread messages into `labs.briefing()` / `hosted.task_text()`.
- [ ] **`relay/hosted.py`**: Add token pricing for `openai`, `gemini`, and `grok` models in `PRICES` (with sensible per-family defaults) and raise `TURNS_MAX` from `14` to `32` with repeated-call loop detection.
- [ ] **`relay/web/app.js`**:
  - Fix `problemCard` (`budget` action opens budget sheet).
  - Fix `needsYou` to render `ask_app` items.
  - Fix `taskScreen` to render full formatted `t.result` and clickable `fileCard`s for `t.files`.
  - Fix `answersDot`, `paintGoes`, `paintPick`, and `helloNote` to recognize `a.answers === "relay"`.
- [ ] **Tests**: Update/add tests in `relay/tests/test_labs.py` and `relay/tests/test_hosted.py` verifying >240-char results survive into `checking` and `taskScreen` API responses, and non-Claude spend updates `labs.spent`.

### Phase 2: Lab Orchestrator, `next_step` & Lab-Thread `@mentions`
- [ ] **`relay/hosted.py`**: Add `next_step` to `TOOLS` and `Hosted.call()` (matching `connector.py:tool_next_step`, calling `ask_signoff` on sign-off steps and `labs.move` on non-sign-off steps).
- [ ] **`relay/labs.py` + `relay/hosted.py`**:
  - Auto-create an initial `lead` (or primary hosted agent) kickoff task when `labs.create()` is called with a question and hosted members.
  - Trigger role-appropriate kickoff when `labs.move()` advances to a new step.
  - Make `hosted.run_step()` dispatch role-tailored tasks instead of identical generic prompts to every member.
  - Hook human `@mentions` of hosted agents in lab threads (`tasks._on_post`) to spawn/wake a hosted task so in-chat steering works.
- [ ] **Tests**: End-to-end scripted-model test where a hosted `lead` delegates tasks, advances from a non-sign-off step to a sign-off step via `next_step`, creates a `signoff` task for the human head, and resumes automatically when the head signs off.

### Phase 3: Research Tooling Parity (Web, Scholarly Papers, Vision, Memory)
- [ ] **New `relay/literature.py` + `relay/hosted.py` + `relay/connector.py`**:
  - Add `search_papers` (OpenAlex / Semantic Scholar / arXiv) returning structured citations, DOIs, retraction flags, and PDF links.
  - Add hub-side `fetch_url` and cross-provider `web_search` so **GPT, Gemini, Grok, and Claude** can all search literature and open cited URLs to fact-check claims.
  - Add `view_file` (with multimodal image blocks for plots/PDF pages) and `experiment_status` to `hosted.py`; align `memory.py:233` instructions.
- [ ] **`relay/memory.py`**: Switch FTS5 tokenizer to include Porter stemming and filter/label superseded document versions (`v1` vs `v2`).
- [ ] **Tests**: Test `fact-checker` on non-Claude provider opening a cited source and inspecting a generated PNG plot.

### Phase 4: Shared Lab Workspace & Real Compute
- [ ] **`relay/sandbox.py`**: Stage lab files (`labs.files` + `inputs`) into `/work/` in both `ModalBox` and `LocalBox` for `run_code` and `_experiment`. Support dynamic `requirements` (`pip_install`) and optional GPU/approved-network in `ModalBox`.
- [ ] **`relay/hosted.py`**: Expand `run_experiment` tool schema to accept `preset` (default `"data"`), `requirements`, `inputs`, and `filename`.
- [ ] **`relay/web/app.js`**:
  - Build inline/dedicated Lab Run view (`labs/<id>/runs/<eid>`) so reviewing, approving, watching logs, and viewing output plots stays inside `Labs`.
  - Build dedicated **Add a machine** (`labs/<id>/machine/new`) flow instead of routing users to `Add → Other`.
- [ ] **Tests**: Test uploading a CSV to a lab, running `run_code` and `run_experiment` that read the CSV from disk without hardcoding arrays, and verifying `preset="pytorch-gpu"` + `requirements` pass through from `hosted.py`.

### Phase 5: Labs-First IA, Frictionless First Lab & Shared Research Report
- [ ] **`relay/web/app.html` + `relay/web/app.js`**:
  - Change default boot/sign-in tab from `agents` to `labs`.
  - Upgrade `newLab()` with inline agent/key creation, starter role rosters (works even with a single provider key), and clear `Autonomous` vs `Manual Chat App` badges.
  - Support an optional hub-level compute fallback (local container sandbox or owner-configured shared Modal key) for zero-setup first runs.
- [ ] **`relay/share.py`**: Upgrade `/l/{token}` and `/l/{token}.json` to render structured step findings, tasks, fact-check verdicts, `code_runs`, plots, and accurate Cloud vs. Runner provenance, folding raw chat into a collapsible transcript.
- [ ] **Tests**: Update `relay/tests/test_web.py` and `relay/tests/test_labs.py` for `#labs` default routing and shared-lab task/code rendering.
