# EasyResearch Claude skills

Project skills now live in the repository at [`../../../.claude/skills/`](../../../.claude/skills/). The former `easyresearch-*` source copies have been retired so the project has one canonical Claude Code installation.

| Project skill | Intent | Write access |
| --- | --- | --- |
| `paper-deep-read` | Read one selected paper with page-grounded evidence | None |
| `gap-scan` | Scan a selected paper set for evidence-backed gap candidates | None |
| `gap-save` | Save explicitly selected gap candidates after exact preview and confirmation | `add_gap_candidate` only, in the `research-lead` main session |
| `idea-refiner` | Refine a user idea into a testable question | None |
| `research-app-run` | Inspect the status of an existing app run | None |
| `research-cycle` | Open, resume, or record an explicit cycle milestone | Research record tools in the `research-lead` main session |

Start the coordinator from the repository root with `claude --agent research-lead`. Follow [the project MCP setup](../README.md). Use an isolated library fixture for tests.

The project MCP supports approved literature searches, extracted-text quote checks, and persistent research-cycle records. The lead handles transfer redemption and record writes. Workers return bounded receipts and pending request identifiers.
