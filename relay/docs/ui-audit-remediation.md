# UI audit remediation

The December 9 audit lists 67 issues. The rollout starts with the paths that prevent someone from opening a notebook, understanding its state, or choosing where code will run.

## First pass

| Audit findings | Change | Acceptance check |
| --- | --- | --- |
| F-01, F-02, D-03, D-06 | Repair command-based computer setup. Explain Cloud and local setup, validate the name beside the field, and confirm changes to where code runs. | A valid name returns a copyable command. Successful pairing makes the computer available. Cancelling a change leaves the selection alone. |
| F-03, P-04 | Give the initial notebook request a deadline, show a recovery screen and keep the join flow for access errors. | A failed read offers Retry and another notebook. A later successful response opens the intended notebook. Old reads cannot replace a different navigation. |
| D-01, F-10, C-01 | Start at the question and show the current step with the next decision. Keep the lead's update in the composer and remove the repeated question there. | The question and next action are visible on open. Cell links still open at their target. New work still follows the reader at the bottom. |
| D-02, F-06, F-07 | Translate the reported data-inspection, model-provider and number-serialization errors. Identify model and run approvals and retain the run's known model-spend cap. | The displayed error identifies the problem and a way forward. Run and model actions have distinct labels. |
| V-01, V-02, V-10 | Bound palette columns, stack them at phone width and give titles room for a second line. | Long labels and notebook names stay in their own column or row at desktop and 390 px. |
| F-05, F-09, F-22, P-03 | Add visible contributions and a person filter, index the notebook question and title, and validate input in the creation form. | A title-only query finds the notebook question. A person can open the activity filtered to a collaborator. The form explains invalid papers or emails and blocks submission until corrected. |

## Approval queue follow-up

The browser title and File menu use the hub's total. The notebook and switcher show the same per-notebook count, computed before the palette preview is capped at 50. The hub counts pending decisions such as run approvals and web access requests. A locally dismissed proposal or a diagnostic can still appear as notebook context without changing the hub count.

Additional run approvals fold into a group. Reviewing a run shows the configured time limit, any model-spend cap, and what happens when the user keeps waiting or declines. Each approval still applies to one run. Budget notices explain whose account can be charged and that completed work is kept.

## Onboarding and accessibility follow-up

- P-07, F-10, F-19. The landing page links to a public example using simulated data. The first-notebook guide links to the six-stage explanation and remembers when someone reads or dismisses it on this browser. The landing page offers to open notebooks when this browser has a saved sign-in.
- P-05, V-05, V-06. The Ask box has a skip link, and `/` works from notebook controls while preserving drafts. Agent menus fit inside their dialog, and the creation form opens its method selector upward on desktop when there is room.
- F-11, F-12, F-17, F-23, V-16. The plan names the method, the switcher shows questions and notebook state, the Files panel gives an upload example, and both creation actions explain what they start.
- F-13, F-14, F-18, P-02, P-08, P-10. The desktop account menu is labeled, account information replaces the owner-only delete dead end, destructive commands sort last, and Share shows current members and roles. Autopilot explains both modes in visible text. Notifications explain how the daily email differs from device notifications.

- F-20, F-24, P-05. The four idea checks have visible names, and the creation form shows agent status even when ready and explains the availability labels.
- P-01. The owner can check whether the notebook can be deleted before confirming. A notebook with research records offers Archive, and the File menu exposes Restore from archive. Empty notebook deletion is permanent.

## Release sequence

1. Complete pricing and approval details (F-06, F-08, D-04, C-02, P-06). Add reliable estimates where the provider and the planned work supply enough information. Cover other approval types, including model changes and proposals, and verify what can be estimated for connected agents.
2. Complete recovery and setup (F-02, F-03, F-07, D-05, P-08). Verify a real remote computer end to end, design the runner pairing handoff, measure failed notebook loads, and implement immediate email as an opt-in if needed. Confirm which failure page Railway serves when the application itself is unreachable.
3. Sweep the remaining presentation and navigation findings with populated fixtures. Include duplicate notebook names, long questions, busy and stuck agents, the bottom composer, notification and agent submenus, and the landing page. Check desktop and phone viewports with keyboard and touch input.
4. Specify changes to permissions, recoverable deletion and history separately (P-01, P-02, P-09, P-10). Confirm what can be restored, what counts as immutable evidence, and who can change access before implementing those changes.

The exam-scores notebook's unrelated source material is a content finding. Verify the intended sources with its owner before editing the notebook.
