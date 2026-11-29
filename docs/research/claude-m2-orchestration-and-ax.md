# Claude Code M2 orchestration and agent experience

Reviewed 2026-11-27, Asia/Seoul. This review complements the [72-work research catalog](automated-research-update-2026-11-27.md) and the [implementation and validation record](../exec-plans/active/006-claude-code-research-system.md).

## Role and tool design

| Request | Shortest route | Delegation criterion |
| --- | --- | --- |
| A single query, quote check, or cycle read | Lead uses the specific MCP tool. It returns control if approval is pending. | An independent question or separate evidence set must justify the handoff. |
| Multiple literature questions | Lead assigns nonoverlapping query scopes to scouts. Each receipt preserves the submitted queries, source IDs, screening reasons and gaps. | Parallelize independent searches. The lead redeems approvals and reuses the identical results in later briefs. |
| Full-text interpretation and citation checking | Analyst interprets selected pages. Citation checker verifies the passage and reports semantic support separately. | Request independent verification only when an error could change a contribution judgment. |
| Hypothesis review and revisions | Builder proposes a falsifiable claim. Verifier receives the final card and evidence without the author's discussion. | Read only missing source material and record the strongest unresolved objection before another iteration. |
| Learning across cycles | Curator proposes lessons. Lead records chosen lessons, failures and cycle state. | Review recurring failures or a consequential correction. A routine lookup needs no curation. |

The lead has sole project-role access to transfer redemption and research record writes. Workers return pending request identifiers and stop. The interactive user's approval path is the local app. A session capability and a one-use receipt preserve scope across subagents without handing operational secrets to the model. Existing app-run status and new cycle storage have separate skills. The cycle skill is concise and uses explicit identifiers and revisions. Role-specific page reading and gap skills remain scoped to the appropriate workers. [Role definitions](../../.claude/agents/), [Project skills](../../.claude/skills/), [Claude Code capability scoping](https://code.claude.com/docs/en/sub-agents)

In a delegated Claude Code 2.1.319 session, an explicit worker server declaration exposed all 30 project MCP tools to the worker model despite its tool list. Inheriting the project connection restored tool filtering. A project hook also checks the allowlist on every worker MCP invocation. The permission checks and current tool schemas are validated separately.

## Research evidence and limitations

| Primary research | Conclusion used here |
| --- | --- |
| [Towards a Science of Scaling Agent Systems](https://arxiv.org/abs/2512.08296) | Controlled comparisons find that task structure and tool overhead change the value of collaboration. This supports keeping direct tool use as a baseline and delegating independent work. |
| [Lost in Delegation](https://arxiv.org/abs/2611.16526) | Generative search showed no consistent accuracy benefit from delegation. Distorted queries and lost information motivate retaining exact queries and provider IDs. |
| [When Does LLM Orchestration Pay Off?](https://arxiv.org/abs/2608.00685) | Difficulty and cost affect the measured value of extra inference in the authors' benchmark domains. Use same-model, same-budget comparisons before increasing the number of review passes. |
| [DiscoveryAgent](https://arxiv.org/abs/2611.21950) | Independent audit of checkpointed evidence supported scientist oversight in the authors' tasks. This motivates a reviewer who receives evidence and a final artifact. |
| [LINEAGE](https://arxiv.org/abs/2611.25845) | Its empirical lineage benchmark distinguishes methods actually used as baselines from topically relevant citations. Preserve that distinction in verifier receipts. |
| [MCP-Atlas](https://arxiv.org/abs/2602.00933) | Human-written tasks require discovery and composition of real MCP tools. Validate target use cases and observed tool calls in addition to static schemas. |
| [MCP Tool Descriptions Are Smelly](https://arxiv.org/abs/2602.14878) | The audit of 856 tools motivates giving each description a specific use case, inputs, outputs, and recovery behavior. |
| [MCP-GRANITE](https://arxiv.org/abs/2609.24161) | Interface granularity changes argument accuracy and resource use in edge and IoT tasks. Bounded page grouping is a concrete local optimization. The benchmark does not determine an ideal tool count for EasyResearch. |
| [SkillsBench](https://arxiv.org/abs/2602.12670) | Curated procedural skills have task-dependent effects even under deterministic outcome checks. Evaluate a new skill against the same task without it. |
| [More Skills, Worse Agents?](https://arxiv.org/abs/2605.24050) and [Lost in Implicit Routing](https://arxiv.org/abs/2610.18522) | Large catalogs introduced selection and context overhead in the tested harnesses. Keep the relevant preload explicit and avoid proliferating similar skills. |
| [Subagents vs Agent Skills](https://arxiv.org/abs/2609.09233) | Explicit input and output contracts can make isolated execution useful when the work has a clear interface. Use durable cycle receipts rather than passing complete transcripts. |
| [Skill Coverage](https://arxiv.org/abs/2606.20659) | A successful final answer does not establish that intermediate gates were exercised. Test pending, denied, expired, approved and conflict branches. |
| [What You Approve Is What Executes](https://arxiv.org/abs/2606.02668) | Bind confirmation to the actual action and render details locally. Its reported prototype assumes parts of the trusted mediation path. EasyResearch applies the design to the fixed project MCP operations and their snapshots. |

The arXiv sources above are cited as preprints. These studies inform design decisions. They do not establish an accuracy or latency improvement for this project.

## Verification and measurement

- **Agent experience:** express date/source bounds, physical page numbering, approval/result states and idempotent retry contracts at the tool boundary. For one transfer, use one approval identifier. Duplicate pending snapshots coalesce, and reading several pages from one paper can use one preview. No external request is made during preview. A quote match reports extracted-text alignment separately from semantic support.
- **Observed request reduction:** three individual synthetic page reads produced three review requests. One grouped read produced one review request for the same three pages. Repeating the pending grouped read retained the same identifier.
- **Human accessibility:** the approval page presents a labeled destination, the full selectable preview, and keyboard-accessible rejection and approval. Focus moves to the opened preview and returns to the request refresh button after approval. Feedback uses status roles and research-cycle details have headings. The [W3C status-message guidance](https://www.w3.org/WAI/WCAG22/Understanding/status-messages.html) informs this focused check.
- **Quality and cost evaluation:** use a direct-tool baseline and a bounded scout plus review route on the same synthetic and approved public corpus. Record correct tool choice, valid arguments, duplicate requests, number of valid evidence claims, accepted unsupported claims, time to user decision, model calls, and tokens. Use subject-specific reference artifacts. The present synthetic validation measures integration behavior. It leaves model-level quality and cost comparison to a separate run.
