---
name: research-cycle
description: Inspect or record a manual EasyResearch milestone using stable operation IDs and an expected revision.
---

# Research cycle records

Use from the `research-lead` main session for manual records. For a managed cycle with policy gates, use `/research`.

1. Open with `research_cycle_get` and read only the relevant page of events. If the response asks for approval, give the request ID to the user and stop for local review. Call `approval_status` once after the user confirms. State the last recorded stage and revision, unresolved items, and the proposed next action.
2. Use a unique operation ID when creating a cycle or appending a milestone. Supply the revision just read when appending. Store references to evidence, coverage, counterevidence and what is still unresolved. Use approved evidence, omit unrelated private text, and keep full papers out of artifacts.
3. If an exact retry is needed, reuse the operation ID, expected revision and payload. If the server reports a revision conflict, reload the cycle before deciding where to append. Do not resend a different artifact under an old operation ID.
4. Failure and lesson records are append-only. Lock experiment plans only after confirming their precise contents with the user. A locked plan is a record for later use.
