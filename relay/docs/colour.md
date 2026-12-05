# What the colours mean

The notebook uses colour for state only. Each colour has one meaning, and a word or a mark always goes with it, so
nobody has to read colour alone. The same guide is in the app under Help, "What the colours mean".

| Colour | Means | Where you see it |
| --- | --- | --- |
| Ink | Ordinary text. | Everything that isn't one of the states below. |
| Blue | Needs you: a question, an approval or a choice only you can make. | The Needs you bar pinned at the top, the blue rule on a question in the notebook, the Ask box when someone is waiting on you, the dot on "2 need you". Links and primary buttons are blue too, because pressing them is something you do. |
| Amber | Working now, or paused at a limit (it goes on once the limit allows). | The blinking dot on a step or run that is going, an agent's avatar ring while it works, the progress line ("Pilot running · 1 min of 10 min · 3 model calls · $0.04 of $2.00"). A task paused at the budget: "Paused: this notebook spent its $5 budget." with a still ‖. |
| Green | Done, and it held up. | The ✓ on a step, a check that holds, an idea that survived. |
| Red | Failed, or didn't hold. | The ✕ on a step, the reason in plain words ("data/21070.wav isn't on the run machine"), a verdict that fails. |
| Grey | Folded detail. | "Show work", the lines under a step, code, output, stats and tracebacks once opened. |

An agent's own colour (its company's, or one its person chose) is only on its round mark. It never colours text or a
state.

## Rules

- One meaning per colour. Blue is never "running" and amber is never "look here".
- Words go with colour: "Needs you:", "Failed:", a ✓ or ✕, "Pilot running". A colour-blind reader, or a screenshot in
  grey, loses nothing.
- A caution that isn't one of these states ("needs the internet", "the hub guessed this") is ink in bold. Its words
  carry it.
- Text meets 4.5:1 contrast in light and dark, on the page, on a code cell, and blue on the blue wash.
  `relay/tests/test_web.py::test_text_keeps_its_contrast_in_both_themes` checks every token.
- No new looping animation. The working dot reuses the blink that was already there, and stops for people who ask for
  less motion.

## Narration first

Each agent step says, in one line, what it is for, and after it, how it went. These lines come from the agent's own
`say` and `narrate` words when it gave them (relay/narrate.py), else from the record ("Done in 1 min", "Failed:
FileNotFoundError data/21070.wav"). The code, output, spectrogram stats and traceback fold under "Show work". Anything
waiting on the person is never folded: it sits in the words with a blue rule, and in the Needs you bar at the top.

A task that stopped always reads the same way: one sentence on what happened ("Paused: this notebook spent its $5
budget."), one on what to do ("The budget is now $10, so $5 is left."), and one primary button with the action in its
label ("Try again"), with a second where it applies ("Change budget"). Red when it failed, amber when it paused at a
limit.

The pages outside the notebook (the landing page, sign-in, terms; `relay/web/relay.css`) keep their own quieter palette.
