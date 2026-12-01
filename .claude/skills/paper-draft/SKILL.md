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
   - For split-based measurements, use the execution receipt's `method_protocol` and seed records for the split, holdout size, measurements and hashes. Use approved citation evidence for dataset provenance and units. For historical records, check available structured evidence and flag missing methods or conflicts with plan prose. Use full recorded hashes if required.
   - In a reproduction cycle cite both recorded run IDs from `report.run` and `report.repeat_run`. Include every recorded seed and its RMSE, the recorded mean and the predeclared mean threshold. State the scope of the repeatability result and distinguish it from statistical stability or reproduction of a metric in the source paper. A technical demonstration supports no claim of academic novelty.
4. Give `citation-checker` each consequential claim, its paper ID and physical page, the approved exact excerpt and match receipt when available, and the supporting run fields for numerical claims. Request a judgment of what the supplied evidence supports. If evidence is missing, let the worker identify the smallest required source. The lead requests any new transfer and waits for approval. After redeeming it, send the approved excerpt or match receipt back to a fresh foreground citation-checker along with the original claims. Do this before treating the worker's check as complete. Reuse the approval for the current session and say which claims are supported, qualified, or unresolved. The user controls any manuscript edits or export.

After the last approval, return the complete requested section with the checker status and unresolved items, even if an earlier reply showed a draft.

Use only approved evidence from this cycle and the requested bibliography. Research-system design references do not belong in unrelated manuscripts.
