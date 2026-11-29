---
name: paper-draft
description: Draft manuscript sections from an existing EasyResearch report and its approved evidence.
disable-model-invocation: true
argument-hint: "<cycle-id> [section]"
---

# Manuscript drafting

Use in the main `research-lead` session. Input: $ARGUMENTS

1. Request `research_workflow_get` for the exact cycle. Present the returned local approval link and wait. Redeem it once in this session. If there is no saved report, stop and explain which research stage remains.
2. Outline the requested section. List the supporting citation IDs, physical PDF pages, and relevant recorded experiment receipt. Identify any unsupported statement before drafting. A failed, interrupted, or absent run cannot support a numerical result. Keep claims about novelty and superiority tied to actual comparisons.
3. Draft in formal English with established terminology. Use complete forms and avoid colons, semicolons, and parenthetical dashes in prose. Preserve the recorded outcome, limits, and scope. Use explicit placeholders for missing evidence, methods, or results. Do not invent authors, DOI values, results, or bibliographic details.
   - For split-based measurements, preserve the exact subset, units, split method, and holdout size when recorded. A seed alone does not define the split. Identify the dataset source separately from a paper that studies a different data version.
   - In a reproduction cycle cite both recorded run IDs from `report.run` and `report.repeat_run`. Include every recorded seed and its RMSE, the recorded mean and the predeclared mean threshold. State the scope of the repeatability result and distinguish it from statistical stability or reproduction of a metric in the source paper. A technical demonstration supports no claim of academic novelty.
4. Ask `citation-checker` to verify passages germane to major claims. Give the worker only the claim, paper ID, physical page, and approved excerpt if needed. Wait for the result and distinguish a matching passage from support for the claim. Review the result independently and present the draft alongside unresolved items. The user controls any subsequent manuscript edits or export.

Use only approved evidence from this cycle and the requested bibliography. Research-system design references do not belong in unrelated manuscripts.
