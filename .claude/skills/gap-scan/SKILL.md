---
name: gap-scan
description: Identify read-only candidate research gaps across an explicitly selected set of local library papers, with page-grounded evidence, counterevidence, and uncertainty. Use before considering a separate draft save.
---

# Gap scan (read-only)

Use the paper IDs supplied by the user or lead. If the brief only gives a query, return it to the lead for catalog resolution. Inspect at most 20 selected papers. Use supplied approved profiles and request page text only for passages necessary to check a candidate. Return pending approval IDs to the lead.

Group evidence-supported possibilities such as a stated limitation, repeated limitation, untested setting, different evaluation conditions, or conflicting findings. For each candidate, separate:

- **source existence** from quote accuracy and claim support;
- explicitly stated limitations from your cross-paper inference;
- closest empirical baselines from general related citations;
- supporting evidence from counterevidence and missing coverage.

Check `list_gaps` for duplicates only when a specific `paper_id` or `project_id` was supplied. Never call it without an identifier; if the candidate is cross-project or no ID was supplied, report that duplicate checking was not available.

Use evidence IDs, exact quotes where available, paper IDs, and 1-based physical PDF page numbers (`page_index` from retrieval is zero-based; printed labels remain separate). Drop unsupported candidates. A limitation in one paper does not prove that the field has no solution. Do not claim novelty, completeness, or a gap outside the selected local papers. If text is unavailable, label the candidate unverified.

Return candidates in chat with type, paper IDs, support, counterevidence, uncertainty, and unresolved baseline checks. Saving is a separate user-invoked action in `/gap-save` and always requires a preview and confirmation.
