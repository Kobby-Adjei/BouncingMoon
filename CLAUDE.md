# BouncingMoon: notes for Claude

BouncingMoon is a lab for open research questions. A person (the lab's head) directs it; AI agents from different
companies (hosted on the user's keys, or connected over MCP: Claude Code, Codex, chat apps) read sources and run
experiments. Code decides what survives: the gates. The theme is finding what nobody knows yet.

Code: `relay/` (FastAPI and SQLite hub, vanilla JS app in `relay/web/`). Production runs on Railway and deploys
`master` automatically.

## Who does what

- **Codex reviews everything:** every change and every PR, UI included, before merge.
- **Fable (the fable model) leads engineering:** architecture, build order, each phase's bar and kill criterion.
- **The founder's priority is UI/UX:** mock every screen first, lead with visuals, review UI at detail level.
- **Reuse before building, in all engineering.** Before writing any non-trivial component, look for mature
  open-source code or a proven architecture that already does it. Choose by the stated tradeoffs: accuracy, weight
  and ops on Railway, licence (no AGPL or GPL in the hub), maintenance, lock-in, and whether it tests offline.
  Build our own only for the core difference (the gates, receipts) or when nothing fits, and say why in the PR.
- **Borrow, then improve, by a number.** For anything borrowed, look for an improvement that shows up in a metric
  (accuracy, false matches, latency, cost, coverage). If one exists, build it and report the number before and after
  in the PR. If none does, leave the borrowed part as it is. Codex cross-checks every claimed improvement and its metric.

## How to work here

- **Commits and PRs carry no Claude attribution.** No "Co-Authored-By: Claude" and no "Generated with Claude Code".
- **Merge only after the full suite passes:**
  `python3 -m pytest relay/tests -q -p no:cacheprovider --deselect relay/tests/test_oauth.py::test_the_official_mcp_client_connects_through_oauth`
  It takes about 10 minutes, with around 490 tests.
- **Every PR gets a high-rigor Codex review.** Fix what it confirms; add one fix-check pass only when the fix was large.
- **After merging, verify the deploy:** `/health` is ok, and the served `/static/app.js` (or a new route) shows the change.
- **Stop and ask the owner instead of guessing** on:
  - anything destructive;
  - changes to auth or billing;
  - anything that needs the owner's keys. For example, `relay/cli.py` is signed with the owner's release key
    (`cli.sig.json`), so editing `cli.py` means it must be re-signed.
- **New hub modules must be added to `relay/Dockerfile`'s COPY line.** A test catches it if you forget.

## The gates (GATES_VERSION 5: exact quotes and sentence pointers; 4 added a fixed bar, 3 the data gate and METRIC group=)

- **Evidence:** claims quote text the hub itself opened (`relay/provenance.py`).
  - A claim cites sentences by pointer (`ev_…#s12-14`, from `find_in_source`) or quotes them exactly, piece by piece
    (pieces split by "…"), after case, spacing, punctuation and PDF damage are evened out. No fuzzy match.
  - Numbers and negation are checked against the whole sentences, and a source claim's numbers must be in them.
  - The claim's own words are held against those sentences too: a dropped negation, a reversed direction or an added
    "always" is refused. Anything subtler in the claim's wording is the rival's to judge.
  - Claims keep and show the source's own words, never the agent's typing.
- **Code:** a declared test (metric, arm, baseline, which way is better, seeds per arm, declared before any numbers).
  - Every METRIC row from any linked task counts, and the first value per (arm, seed) stands.
  - The test is a one-sided Welch t at p < 0.01, taken on the planned seeds (`relay/hypotheses.py`: `directed_test`,
    `judge`). With a fixed `bar` instead of a baseline, it is a one-sided one-sample t of the arm against the number, under
    the same rules; a baseline named like a bar (bar_80) is never a measured arm. Receipts verify by their own version.
- **Data:** every data file an idea's counted runs read was inspected (inspect_data) and its source is known
  (`relay/datacheck.py`). Clips that share a `group=` (one source recording) count as one unit.
- **Rival:** another company's agent opens the work and its check holds.
- **A loss is "falsified" only after a rival check of each counted run.** Noise never falsifies.
- **The same rule is available without a lab** (`POST /v1/verdict`, `/v1/quote-check`, MCP `verdict`).
- **Signed receipts** (`relay/receipt.py`, `python -m relay.receipt verify --key`) let anyone check a verdict offline.
- **The planted set measures the gates:** `python -m relay.planted`. It must stay at 0 false passes.

## Product direction

- The reality check (Dec 2026): "a product with an infra-grade kernel". These three moves have shipped:
  1. MCP parity for connected agents;
  2. the open gate API;
  3. signed receipts.
- **The metric that matters now:** real outside researchers each finishing an overnight run, ideally with no hosted
  agents.
- **Don't build, until outside researchers are using it:**
  - more UI polish;
  - more gate hardening;
  - growing `hosted.py`;
  - media and bus features;
  - the unbuilt environments in `relay/PLATFORM.md`.
- **Open follow-ups:**
  - nights with only connected agents depend on their wake-up helpers: unpicked work goes to one listening now, and waits when none is;
  - packages: cloud cells record each package's installed files (RECORD hashes), Run again refuses other files and receipts pin them; runs on people's own machines and HF/Lambda jobs record versions only;
  - reruns: cloud cells rerun on the first run's exact image; when the cloud no longer has it, nothing runs and the person can choose a rebuilt machine (labelled so).

## Design and words (`relay/web/`)

- **Own element library and visuals first, plain words.**
  - Avoid AI-made patterns: pills, stat tiles, decorative orbs, rows of word buttons, card soup.
  - Borrow from known companies, but don't copy them.
- **No narrow centred columns.** Screens spread across the width.
- **Progressive disclosure:** each screen does one job, and the rest lives in menus, sheets and dropdowns. Settings
  stay visible and obvious.
- **Type scale:** 32/24/18 serif, 16/15/13.5 sans. Nothing readable below 13.5px.
- **Palette:** ink on paper, colour for state only (relay/docs/colour.md): blue needs you, amber is working now, green
  done and held up, red failed or didn't hold, grey folded detail. A word or mark always goes with the colour.
- **Copy avoids AI phrasing:** parallel triplets, "not X but Y", rhetorical questions, colon or dash reveals, slogans.

## Testing notes

- **Passing duty between agents is held by rules, not by care.** `relay/rules.py` lists what must always be true (one
  coordinator per step, open work belongs to a member, a hand-off keeps everything incl. the working log, nobody
  checks their own work). `relay/tests/sim.py` runs a whole hub on a simulated clock with fake models, and
  `relay/tests/test_chaos.py` (Hypothesis) plays random sequences of what people do (reassign mid-task, take out,
  change roles, remove keys, run out of credit, pause) and checks every rule after every action, then that nothing is
  left waiting in silence. Any change to tasks, hand-offs, roles, keys or coordination: run it deep first,
  `CHAOS_EXAMPLES=500 python3 -m pytest relay/tests/test_chaos.py -q -p no:cacheprovider`. A new way people can change
  a notebook gets a rule in the chaos test; a new invariant goes in rules.py with a planted case in test_rules.py.

- Test hubs don't start the idle nightly-backup and daily-email loops (`relay/tests/conftest.py`). Hundreds of hubs
  otherwise hit the process's thread limit.
- When a test races a hosted agent, give the task to a connected agent (`POST /agents`) instead. Nothing runs a
  connected agent except the test.
