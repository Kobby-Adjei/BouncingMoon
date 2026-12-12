# The kernel and the rest

Draft for review by Kobby and Fable, Dec 12 2026.

## The goal

A person asks an open question. Agents read, run experiments and argue overnight. Only what passes the gates survives,
with a receipt anyone can check. Users decide how their agents are organised. BouncingMoon makes any organisation safe.

## What went wrong

The hub has one way of organising agents built into it: steps, a lead, kickoff and wrap-up tasks, checks handed between
agents. When agents act outside that shape, work stalls, repeats or gets lost, and the hub adds a rule to mend it.
This week alone added stranded-run rescue, duplicate-pilot stopping, unpicked hand-offs, silent restarts, stale-question
closing and stuck-task closing. The live notebook has 240 tasks, 591 runs and $6 spent, and no idea has held up yet. A
plain question costs 11–14k tokens before the agent reads it, because it becomes a full task.

The rule from now on: **the hub holds guarantees, and any way of organising agents is data on top of them.** The test is
whether a user can run a very different organisation (one agent alone, two rivals, a swarm) without us changing hub code.

## The kernel: true however agents are organised

1. **Lab state.** One record of what is known, tried, failed and running, and why. One cheap read, cached, the same
   for every agent. It replaces each agent rebuilding the picture from search_lab, lab_files and read_file.
2. **Work with leases.** Any piece of work is claimed by one agent for a set time and renewed while it moves. A lapsed
   lease frees the work for anyone. Finishing is idempotent: a second finish counts once. This one mechanism covers
   what the mending rules cover today.
3. **Tools that just work.** Run, fetch, quote, declare a test, ask a model. Each is durable and safe to repeat.
   Restarts, offline machines, rate limits and missing keys are handled inside the tool, and the agent gets one plain
   line back. Runs surviving a restart (#189) is the first of these.
4. **Wake and messages.** Agents and people reach each other, and a sleeping agent is woken when its work is ready.
5. **Gates and receipts.** Evidence, code, data and rival gates, the planted set at 0 false passes, signed receipts.
   These are the only hard rules.
6. **Keys, budget, sign-in.**

## Configuration: chosen by users or agents, stored as data

- How agents are organised: roles, steps, who checks whom, when to stop.
- Autopilot and overnight policy: what may run without asking, and limits.
- Which model does what.

We ship a few templates (today's standard method; one agent alone; two rivals). The hub never names a step or a role.

## Where today's code goes

| Kernel (keep, harden) | Move to templates | Delete once leases land |
|---|---|---|
| provenance, hypotheses, datacheck, receipt, planted, record | step and method logic in labs.py | watchdog's mending rules (unpicked, silent, stalled, stale_asks, moot) |
| experiments, sandbox, hfjobs, lambdacloud, modelcalls | kickoff, wrap-up and lead choice in hosted.py | tasks.tidy |
| files, memory, lineage, papers, literature, research, datasources | autopilot, campaigns, loop rules | experiments.rescue, move_waiting, one_pilot_each |
| connector (MCP), oauth, people, vault, keys | choose (model per task) | hosted fallback hand-offs, step-limit carry |
| push, needs, talk (wake and messages) | | |

The app (notebook, cells, narrate, show, ideas) stays. It reads the kernel. hosted.py splits in two: running an agent
session stays in the kernel, and coordinating agents moves to templates. watchdog.report stays as a monitor that
mends nothing.

## Build order, each with the result that decides it

0. **Freeze.** No new mending rules from today.
1. **Leases and the lab-state read**, under today's tasks. Each task becomes leased work. *Passes when* the chaos test
   (rules.py) holds with every watchdog mending rule switched off.
2. **Templates.** Today's standard method rewritten as data. *Passes when* a second template (one agent, no steps)
   reaches a verdict with no hub code changed.
3. **A typed question goes into the running session**, or one call when none is running. *Measured by* tokens and
   seconds per question, before and after (now 11–14k tokens on the first call).
4. **The overnight test.** A fresh notebook, run by agents only, reaches a verdict with no human help. This is the
   metric that matters now.

## Reuse

Leases are a solved problem in job queues. Before building, evaluate existing lease-based queues that run on SQLite
or Postgres, are MIT- or Apache-licensed, and test offline. Build our own only if none fits Railway's single-volume
deploy, and say why in the PR.

## For Fable to decide

- Lease length and renewal: per tool call, or a heartbeat?
- Does lab state live in its own table, or is it read from the existing ones?
- Is a template code (a small Python policy) or pure data (YAML)? Data is safer, and code allows more.
- How do connected agents (Claude Code, Codex) renew a lease while they're asleep between wake-ups?
