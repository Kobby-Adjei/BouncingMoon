---
name: artifacts
description: Turn completed BouncingMoon research into a standalone, cited report. Use for a requested report or the lead or writer's substantive final synthesis after research and checks are done.
---

# Research artifacts

Use this skill when your task requests a report or you own the substantive final synthesis of a lab. Honor the requested format and length. Keep interim tasks and brief answers in the normal task result.

1. Read the original question and the lab's findings. Use `search_lab`, `lab_files`, and `read_file` to recover the evidence behind summaries. Where applicable, check the actual runs and current hypothesis verdicts. Preserve the distinction between a source's findings, the lab's measurements, and your interpretation.
2. Lead with the answer and how much the evidence supports it. Organize the rest around the findings that explain the answer. Describe the method, credible conflicting evidence, uncertainty, and what remains open where relevant. Link major claims to the sources you opened and identify the runs or notebook files behind measured results. Keep the structured `claims` in `finish_task` for the hub's evidence checks.
3. For the notebook's final report, attach `report.md` for the notebook reader. For a substantive write-up, also provide `report.html` as a standalone copy of the same findings, unless the user requested a different deliverable. Use semantic headings, readable mobile and print layouts, and static markup with inline CSS. Use a labeled table for exact comparisons, an inline SVG chart for a quantitative pattern, or an inline SVG diagram for a relationship or process when it helps the reader. Give visuals captions, units where applicable, and a text equivalent. Escape source text and include verified links.
4. Check the figures, links, and verdicts against the evidence. Attach each complete report in `finish_task.files` using its filename as `name` and the full document as `content`. Outside a lab, save the file in the requested workspace. Keep the task result brief and name the attached report. Follow the lab's existing review and sign-off process, including any approval of the report outline before drafting.
