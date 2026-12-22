# BouncingMoon — Platform Architecture, Tools & Environments

> **In one sentence:** BouncingMoon is a shared research lab where AIs from different companies test ideas on your real data and papers, check each other's work so nothing is made up, and leave a reproducible record of what worked and what didn't.

> **Status (Dec 1 2026):** this is a design document, not a description of what runs. Built today: the gates (quote checks,
> declared tests judged by Welch's t at p < 0.01, rival checks), the record, overnight runs, Environment 1 (code on the
> lab's cloud machine or the user's own runner), data and model search and fetching with a shared cache (section 5),
> and MCP tools that give connected agents what hosted ones have. Not built:
> Environments 2–5, `paper_citations`, `check_stats` and `export_lab`. Each section below says which.

---

## 1. What BouncingMoon Does (In Plain Words)

1. **You bring a hard question and your data** — plus the AI accounts and computers you already use.
2. **Different AIs explore and try to prove each other wrong** — searching real papers, running real code, and throwing out ideas that don't hold up, asking your OK before anything costly or external runs.
3. **You get findings you can actually trust and re-run** — every empirical number tied to the exact code run that produced it, every citation tied to an archived source quote, and every dead end saved so nobody in your lab wastes time testing it twice.

### Who Wins With This (And Who Doesn't)
* **Not built for:** Casual *"summarize 10 papers on topic X"* queries — single-tab ChatGPT or Claude Research already handles quick summaries well enough.
* **Built for:** Computational and empirical researchers where **being wrong costs weeks or credibility** — ML/AI labs running ablations, bioinformatics & computational biology, economics/quant research, PhD students + PIs, and technical R&D teams working over real datasets, repositories, and literature.

---

## 2. Our Moat: Why Model Vendors & Colab Don't Own This

"Autonomous AI + human check-ins" alone is not a moat. Our moat is the combination of **four things none of the frontier model companies can or will ship together**:

1. **Cross-Company Adversarial Falsification:**
   * Anthropic will not build a product that pays GPT and Grok to tear apart Claude's hypotheses; OpenAI will not ship Claude and Gemini to audit GPT.
   * Single-vendor swarms share training blind spots and rubber-stamp plausible-sounding errors. BouncingMoon pits rival model families against each other so only claims that survive adversarial checks reach the human.
2. **Autonomous Breadth × Deterministic Reality Gates:**
   * Without hard reality checks, letting AI run autonomously for hours compounds small hallucinations into slop.
   * Because the hub enforces mechanical checks in code (archived quote verification, retraction checks, multi-seed code execution), agents can test 10–20 angles overnight, kill the failures automatically, and wake the human **only when something clears the bar**.
3. **Human Collaboration Built Around *Scientific Taste*, Not Babysitting:**
   * Humans set the falsification bar (*"What would change our mind"*), inject domain intuition, directly edit/re-run code when needed, and sign off on expensive compute — instead of copying and pasting between ChatGPT, SSH, and Colab.
4. **Compounding Negative-Result & Institutional Lab Memory:**
   * In real research, 80% of value is knowing **what your lab already tried that failed and why**. Every falsified hypothesis, dataset version, script, and critique stays searchable across the group's labs.

---

## 3. Where We Have Control vs. Where We Don't

| Full Platform Control (Guaranteed by Our Code) | Outside Our Control (Honest Boundaries) |
|---|---|
| **Verification gates:** Checking quotes against fetched snapshots, flagging retracted DOIs, requiring real runs behind empirical metrics, and ensuring no model grades its own work. | **Raw model intelligence & vendor terms:** Model reasoning ceilings, API pricing/uptime, and vendor rules (e.g., subscription logins like Claude Code/Codex must run on the user's machine, not our server). |
| **Context & blindness:** Enforcing blind independent search so models don't anchor on each other's first guess, and injecting prior dead ends. | **"Real code, flawed experimental design":** Code running cleanly proves *what the script printed*, not that the script lacked subtle data leakage or a weak baseline (rival AI + human review catch those, not `if` statements). |
| **Isolation, secrets & spend:** Sealing keys in `vault.py`, container and network isolation in the cloud (a user's own runner keeps whatever internet that machine has), hard minute/dollar caps, and human sign-off gates. | **Closed-world walls:** Publisher paywalls without institutional access, and physical wet-lab / clinical / hardware experiments outside software. |
| **Reproducibility:** Pinning exact code, input file `sha256` hashes, package lockfiles, logs, and archived web/PDF snapshots. | **User hardware & input quality:** Laptop sleep on local helpers/runners, broken local Docker installs, or biased input CSVs (*garbage in, garbage out*). |

**Product promise:** Never promise *"AI guaranteed to find truth."* Promise **zero fabricated citations, zero phantom numbers, zero single-model rubber-stamping, bounded spend, and a lab record anyone can re-run.**

---

## 4. Core System Design: "Git + CI + Peer Review for Hypotheses"

### Avoiding the Rigid-Harness Trap
If the platform hardcodes a rigid linear script (`Step 1 Plan → Step 2 Search → … → Step 9 Write-up`), two bad things happen:
1. **Serendipity dies:** Agents optimize for checking off the current step instead of chasing an unexpected anomaly in an experiment log.
2. **The Bitter Lesson:** Over-prescribed prompt choreography ages poorly as models get better at planning, and strict naive rules trigger Goodhart's Law (agents making timid, verbatim-quotable claims instead of bold testable hypotheses).

**Design principle:** **Define the *Laws of Evidence*, not the *Path of Thought*.** Keep workflow fluid (templates like *Standard review* are optional starter playbooks, not handcuffs) while enforcing strict merge gates into the lab's Findings.

### Four Core Stateful Objects
1. **Question & Falsification Bar (`main` branch):** The open question, current `stance`, and `would_change` criteria.
2. **Hypotheses / Claims (Branches & PRs):** Any human or agent can open a hypothesis, chase an anomaly, or challenge an existing claim in any order. States: `Untested` → `Testing` → `Survived` | `Falsified` (retained in dead-end memory).
3. **Immutable Runs & Source Snapshots (Commits & Artifacts):** Content-hashed runs (`code` + exact input `media_id`/`sha256` manifest + `pip freeze` + `stdout`/plots) and timestamped web/PDF/arXiv snapshots.
4. **Three Hard Gates Before Entering Findings (CI + Review):**
   * **Code Gate:** Empirical claims must point to a recorded run artifact.
   * **Source Gate:** Literature claims must match a span in a fetched, non-retracted source snapshot.
   * **Rival Gate:** An agent from a *different model family* (or human reviewer) receives the full code, data, and source to attempt falsification, and **cannot submit a `"holds"` verdict unless its own tool log shows it opened the source or inspected/ran the code**.

### Four Guardrails When Implementing Mechanical Verification
1. **Fuzzy normalized quote matching (not brittle `str in str`):** `pdftotext` breaks hyphenated line wraps, ligatures (`ﬁ`), and two-column layouts. Normalize whitespace/hyphens/ligatures and match token spans (≥90% sequence match, saving page/char offsets). Since gates version 5: exact after normalising, or a sentence pointer, with the source's own words kept.
2. **Paywall & abstract awareness:** When full PDFs return `403`, verify against archived OpenAlex/Semantic Scholar/PubMed abstracts and stamp the claim `Checked against the abstract (full text paywalled)` rather than failing the task.
3. **Typed claim provenance (never regex-police prose numbers):** Every claim declares `kind: "source" | "run" | "inference"`. An agent's own reasoning is allowed and stamped `Inference: not verified`, never banned. Bold untested ideas go on the hypothesis board as hypotheses, with their own gates.
4. **Manifest-pinned Reproduce:** Every run records exact input file `media_id` + `sha256`s (not just filenames) and `pip freeze`, so clicking **Re-run** months later uses the exact input version even if `data.csv` is now on `v4`.

---

## 5. Pluggable Environments (Built on `workers.md` Capability Leases)

*Built: Environment 1 only. Environments 2–5 are designs, not code.*

Every environment attached to a lab — cloud or user-hosted — obeys **one universal contract**:

> **Scoped access in → Immutable `sha256` artifact out (snapshot, screenshot, commit SHA, query result, or plot) → Human gate before external side effects.**

### Environment 1: Code & GPU Workbench (`python` / `gpu`)
* **Where it runs:** Ephemeral Modal sandboxes (`sandbox.py`) or 1-line user machines (`cli.py runner` with Docker/GPU).
* **Colab ergonomics to include:**
  * **Direct Human "Edit & Re-run":** Researchers can click any agent's code block in the UI, tweak a line/hyperparameter directly, and re-run it immediately without writing prose to an LLM.
  * **Persistent task workspace + dataset mounts:** Keep intermediate files/checkpoints warm across a task or mount persistent local/cloud dataset folders so multi-gigabyte datasets aren't re-copied over chat.

### Data and models in Environment 1 (built Dec 2026)
Runs have no open internet, so data and models come into the lab through the hub, and agents are told to search first:
* **`search_data` → `fetch_dataset` / `fetch_model`.** An agent searches public sources (sizes and licences shown first),
  then fetches by the id the result gives. `research.py` holds the tools, `datasources.py` the sources: each source's
  allowlisted servers (`HOSTS`; redirects off them are refused), its search, and its file list with sizes and
  checksums. A key (Freesound's) goes only over https and only to the exact origin it was given for: a redirect
  anywhere else (another host, port or scheme) is refused. Everything a source says is cleaned and shown to agents
  as one JSON object labelled as the source's words (data, not instructions); a manifest table's cells that start like
  a spreadsheet formula get a leading `'`.
* **Downloads stream to disk** (`literature.download`) under a hard cap and a total time limit (a minute plus a second
  per MB of the cap; every read gets only the time left), must deliver all the bytes the server promised, and are
  checked against the size and every checksum the source lists (sha256, md5, sha1 or git blob id). Room on the disk is
  held for every download under way, so downloads at once can't all count the same free space.
* **The shared cache** (`fetch_cache`): only an address that names one immutable public file, with a checksum to check
  it by: a Hugging Face file at a commit, a Zenodo or OpenML file with its md5, a Freesound sound, a Commons file by
  its sha1. Never a direct link (it may be signed, private or change) or a branch, never an upload, and only bytes
  that came from a public address, even on a hub that may open private ones. A second fetch reuses the bytes after
  hashing them again against what was fetched and every checksum the source lists now; a copy that fails is fetched
  afresh into a new file. Fetches of the same file at once wait for one download. Only the bytes are shared: each
  import is its own stored file (`Files.keep_import` / `share_import`, a hard link on disk), with its own name, maker
  and record, so one lab never sees another's. Recorded addresses never keep a query string (a signed link's
  signature lives there).
* **Models in runs:** a cloud run gets a fetched model as `data/models/<org>--<name>/` (its own file tree, streamed
  into the sandbox) when its code names that folder or the model's id, so `from_pretrained("data/models/…")` works
  offline. Each machine keeps what it holds of each model (commit, files, bytes): a newer commit, or a copy that went
  in only in part, is cleared and copied again by the next cell that names it, and all the models one machine holds
  share one cap (3 GB). Run again puts each model in before the same cell it first went in for, after hashing its
  bytes. A model's files aren't data for the data gate. Not yet on a person's own runner (the signed helper places
  files flat in `data/`; it needs a release to recreate folders).
* **Freesound** needs a key in Keys (the lab head's; `RELAY_FREESOUND_KEY` as the hub's own). Clips come as Freesound's
  high-quality previews (originals need the uploader's OAuth sign-in). Without a key, Openverse still finds many
  Freesound clips. Wikimedia Commons asks automated clients for a contact: set `RELAY_CONTACT_EMAIL`.
* **Not yet for helper-launched apps:** Claude Code or Codex started by the helper (`cli.py`, `HELPER_TOOLS`) see only
  the tools its signed release lists, so `search_data` and `fetch_model` reach them after the next signed release.
  Connected MCP apps and hosted agents have them now.

### Environment 2: Browser Environments (`browser-clean` & `browser-linked`)
Plain HTTP (`fetch_url`) fails on JS-rendered portals, interactive supplementary tables, and institutional journal logins. Provide two distinct browser tiers:
* **Tier A — Clean Cloud Browser (`browser-clean`, sandboxed Playwright, zero cookies):**
  * Navigates dynamic scientific portals (ClinicalTrials.gov, patent/gov registries, interactive tables, GitHub), downloads supplementary CSVs, and archives **both rendered DOM text + a full-page screenshot** into the lab's evidence store for vision models and human audit.
* **Tier B — User-Linked Browser Node (`browser-linked`, e.g. `ego lite` via `cli.py`):**
  * Lets researchers legally use their existing **university library SSO** (`Nature`, `Science`, `Elsevier`, `IEEE`, `JSTOR`) and logged-in portals from their own machine.
  * **Strict `vault.py`-style rules:** Explicit domain allowlists, read-only extraction by default, mandatory human **Approve** before any form submit or state-changing click, visible handoff to the user whenever SSO login or human verification appears (never bypassing anti-bot gates), and zero cookie/credential extraction.

### Environment 3: Multi-File Git Repository Sandbox (`repo`)
* Real computational papers ship as multi-file GitHub repositories, not 40-line scripts.
* Clones a target repo at a pinned commit SHA inside an isolated container, lets agents inspect the full tree, run tests/benchmarks, patch bugs, and record exact `git diff` + commit SHA + output logs to verify whether published claims actually replicate.

### Environment 4: Read-Only SQL & Big-Data Warehouse (`sql`)
* DuckDB over S3/Parquet + vaulted read-only connectors to Postgres, BigQuery, or Snowflake for 100 GB–5 TB clinical, financial, or telemetry datasets that cannot be copied into containers.
* Logs exact SQL queries, schema hashes, row counts, and result tables as reproducible artifacts.

### Environment 5: Formal & Domain Verifiers (`formal` / `bio` / `chem`)
* **Formal proof checkers (`Lean 4`, `Z3`, `SymPy`):** Gives 100% deterministic mathematical verification for theorem, logic, and symbolic derivations.
* **Domain container presets:** Pre-cached images for `ml-gpu` (PyTorch, HuggingFace), `stats-econ` (statsmodels, linearmodels, PyMC), and `bio-chem` (Biopython, Scanpy, RDKit).

---

## 6. Platform Tools & Resources Catalog

*Not built: `paper_citations`, `check_stats`, `export_lab`. The rest of the catalogue is in `relay/connector.py` (TOOLS).*

### A. Tools Provided to Lab Agents & Humans

| Category | Tool | What It Provides |
|---|---|---|
| **Literature & Integrity** | `search_papers` | OpenAlex + Semantic Scholar + arXiv + **PubMed / Europe PMC** + **Crossref** (DOIs, venues, citation counts, open-access PDFs). |
| | `paper_citations` | Citation-graph walk (forward citations & backward references), highlighting papers that report replications, extensions, or contradictions. |
| | `read_arxiv_source` | Downloads raw `.tex` source from `arxiv.org/e-print/<id>` for lossless equations, tables, and numbers without PDF layout corruption. |
| | `check_integrity` | Checks Crossref/OpenAlex retraction notices, errata, and whether an arXiv preprint changed conclusions in its peer-reviewed version. |
| | `fetch_url` / `verify_quote` | Archives web/PDF snapshots (`sha256` + timestamp) and verifies normalized quote spans in code. |
| **Data & Sanity Checks** | `search_data` | **Search before fetching.** Hugging Face datasets and models, Zenodo, OpenML (by name or tag: its API has no text search), Freesound (with the head's Freesound key) and Openverse (open audio and images, Wikimedia Commons' among them). Each result: source, the id `fetch_dataset`/`fetch_model` takes, title, size (when the source says), licence, tags and a short description. Every source is asked at once with its own time limit; one that fails or is slow is named and the rest still answer. |
| | `fetch_dataset` | Pulls public data into `data/` from Hugging Face (pinned to the dataset's commit), Zenodo, OpenML or a direct link, and single clips or pictures from Freesound, Openverse or Wikimedia Commons (with their author, tags and page kept beside them, plus a table of them in the lab's files). A file over 50 MB is refused before it's fetched when the source lists its size; each file's checksum is checked against what its source lists. |
| | `fetch_model` | Hugging Face model weights at one commit (default: what loading it needs, in one weights format), up to `RELAY_MODEL_MAX_MB` (1024 MB by default) per model, refused above it before any download. Records the repo, commit sha, licence and files. Cloud runs get it as `data/models/<org>--<name>/` when their code names it. |
| | `profile_data` | Deterministic pre-run check on datasets: schema, missingness, duplicate rows, train/test split leakage, and target-leakage warnings. |
| **Execution & Stats** | `run_code` / `run_experiment` | Isolated execution on Cloud or GPU runner with manifest-pinned inputs, `pip freeze` capture, and output plots. |
| | `check_stats` | Standard multi-seed spread, bootstrap CI, and multiple-testing helpers so noise isn't reported as discovery. |
| | `call_api` | Queries user-saved external APIs via `vault.py` with sealed keys and human approval gates. |
| **Export & Interop** | `export_lab` | One-click export of surviving findings into a clean `.ipynb` notebook + `requirements.txt` + verified `.bib` BibTeX bundle (or paper draft). |

### B. First-Class Subscription Agent Support (`Claude Code` & `Codex`)
Researchers who already pay for **Claude Pro/Max** or **ChatGPT Plus/Pro** can run multi-company labs at **\$0 API cost** via the existing local Helper (`cli.py` / `docs/helper.md`) with four small wiring updates:
1. Expand `HELPER_TOOLS` & `HELPER_PROMPT` in `cli.py` (release 5, signed via `cli.py release sign`) to allow the lab & research MCP tools while keeping local shell/files disabled.
2. Expose `search_papers` and `fetch_url` in `connector.py` so MCP helpers get full literature parity with `hosted.py`.
3. Update `_lead()`, `run_step()` (`hosted.py`), and `labs.problems()` (`labs.py`) to treat live woken helpers (`can_wake == True`) as autonomous workers alongside API-key `hosted` agents.
4. Surface **Use Claude Code / Codex on my computer** directly in `New Lab` (for any lab member, not only the hub owner), clearly labeled *`Free with your plan · pauses when your computer sleeps`*.

### C. Compounding Platform Resources
1. **Tamper-Proof Source Vault:** Permanent, link-rot-proof snapshots of every cited PDF, `.tex` source, and web page with highlighted quote offsets.
2. **Group-Wide Dead-End & Result Registry:** Searchable memory across a team's labs of every tested hypothesis, dataset hash, plot, and negative result.
3. **Curated Container Presets:** Instant-start scientific environments (`data`, `pytorch-gpu`, `stats-econ`, `bio-chem`, `formal`).
4. **Forkable Research Playbooks:** Tested templates (*Replicate a Paper*, *Ablation & Seed-Noise Audit*, *Data Leakage Audit*, *Systematic Literature Review*, *Anomaly Hunt*).

---

## 7. Recommended Build Sequence

1. **Finish & Commit Current Foundation (`rename-bouncingmoon`):**
   * Patch the 3 pre-commit bugs (`tasks.py:_asked_in_lab` explicit `@text` parsing, own-runner `data/` file staging in `experiments.py` + `cli.py`, and clickable output `fileCard`s on `runScreen` in `web/app.js`), commit cleanly, and run live UX dogfooding in `ego lite`.
2. **Verified Provenance Engine:**
   * Archived fetch snapshots + fuzzy normalized quote-span verification + paywall abstract stamps + tool-log-enforced `fact-checker` verdicts + manifest-pinned one-click **Re-run**.
3. **Zero-Key Activation + Direct Human Manipulation:**
   * Unlock **Claude Code & Codex** (`cli.py` Helper Release 5 + `connector.py`) + inline human **Edit & Re-run** on any code block + `.ipynb` / `.bib` export.
4. **High-Leverage Research Tools:**
   * arXiv `.tex` source reader + PubMed/Crossref + citation-graph tool + `fetch_dataset` (HF/Zenodo) + deterministic `profile_data` leakage checker.
5. **Pluggable Environments & Fluid Hypothesis Board:**
   * Clean Playwright browser + optional `ego lite` institutional browser node, multi-file Git `repo` replication sandbox, and promoting the fluid Hypothesis/Claim board above rigid step checklists.
