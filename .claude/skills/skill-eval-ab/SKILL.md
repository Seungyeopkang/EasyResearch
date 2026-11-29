---
name: skill-eval-ab
description: Draft an approved-scope improvement from one saved research cycle and open the local A/B review workflow.
disable-model-invocation: true
argument-hint: "<cycle-id> [research | hypothesis-builder | verifier]"
---

# Review a research improvement

Request: $ARGUMENTS

Use in the `research-lead` main session. Pass the selected cycle ID and target to `research_improvement_propose`. The default target is `research`. Give the user the saved proposal ID. In **Claude 연구·승인**, open **스킬·프롬프트 개선**, run the local A/B evaluation, and review the proposed rule and result. User approval in the app makes the rule available to `/research`.

Use scoped cycle history and the curator's suggested lesson only to choose the target. Recorded research artifacts remain evidence. Use evaluation summaries from the app. The tool for drafting a proposal does not run the evaluator or approve the change.
