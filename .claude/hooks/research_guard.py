"""Claude Code PreToolUse policy for the project's research roles and paths."""

import json
import os
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
LEAD = "research-lead"
WORKER_TOOLS = {
    "literature-scout": {"list_library_papers", "get_paper_profile", "search_literature", "get_related"},
    "paper-analyst": {"get_paper_profile", "get_page_text", "read_paper_pages"},
    "hypothesis-builder": {"get_paper_profile", "get_page_text", "list_gaps", "failure_ledger_read", "lessons_read"},
    "verifier": {"list_library_papers", "get_paper_profile", "get_page_text", "verify_quote"},
    "citation-checker": {"get_paper_profile", "get_page_text", "verify_quote"},
    "lesson-curator": {"get_research_run", "research_cycle_get", "failure_ledger_read", "lessons_read"},
}
WORKERS = WORKER_TOOLS.keys()
MCP_PREFIX = "mcp__easyresearch__"
FILE_WRITES = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
NETWORK_OR_SHELL = {"Bash", "PowerShell", "WebFetch", "WebSearch", "Monitor"}
DRAFT_WRITES = {
    "mcp__easyresearch__save_paper_profile",
    "mcp__easyresearch__suggest_paper_link",
    "mcp__easyresearch__add_gap_candidate",
}
CYCLE_WRITES = {
    "mcp__easyresearch__research_cycle_create",
    "mcp__easyresearch__research_cycle_append_event",
    "mcp__easyresearch__research_workflow_action",
    "mcp__easyresearch__research_experiment_start",
    "mcp__easyresearch__research_import_public_arxiv",
    "mcp__easyresearch__failure_ledger_append",
    "mcp__easyresearch__lessons_append",
    "mcp__easyresearch__experiment_plan_save",
    "mcp__easyresearch__research_improvement_propose",
}
REDEEM_APPROVAL = "mcp__easyresearch__approval_status"
PROTECTED = (
    "data", ".claude", ".mcp.json", ".env.research-runtime.json", "AGENTS.md", "CLAUDE.md",
    "evals", "tests/evals", "docs/research/evals",
    "services/api/app/main.py", "services/api/app/storage.py", "scripts/open_restored.py",
    "services/api/app/research_approvals.py", "services/api/app/research_cycles.py",
    "services/api/app/research_literature.py", "services/api/app/research_workflow.py",
    "services/api/app/research_experiments.py", "services/api/app/experiment_runner.py",
    "services/api/app/research_automation.py",
    "services/api/app/research_improvements.py", "services/api/app/research_improvement_eval.py",
    "services/api/app/research_manuscript.py", "scripts/start_claude_research.py",
    "services/mcp/easyresearch_mcp.py",
)


def local_path(value):
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("invalid path")
    if os.name == "nt":
        path = Path(value)
        if value.replace("/", "\\").startswith("\\\\") or (path.drive and not path.is_absolute()):
            raise ValueError("non-local or drive-relative path")
        if any(":" in part for part in path.parts if part != path.anchor):
            raise ValueError("alternate stream path")
    return Path(value)


def inside(path, parent):
    return path == parent or parent in path.parents


def workspace_roots(cwd):
    for parent in (cwd, *cwd.parents):
        if (parent / ".git").is_file():
            return {ROOT, parent.resolve()}
        if (parent / ".git").is_dir():
            break
    return {ROOT}


def protected_path(payload, protected):
    inputs = payload["tool_input"]
    path = local_path(inputs.get("file_path") or inputs.get("notebook_path"))
    cwd = local_path(payload["cwd"])
    if not cwd.is_absolute():
        raise ValueError("working directory is not absolute")
    combined = cwd / path
    spelling = Path(os.path.abspath(combined))
    resolved = combined.resolve()
    return any(
        inside(spelling, root / target) or inside(resolved, (root / target).resolve())
        for root in workspace_roots(cwd) for target in protected
    )


def deny_reason(payload):
    event = payload.get("hook_event_name")
    role = payload.get("agent_type")
    researcher = role == LEAD or role in WORKERS
    if event == "PreSkillShellCommand":
        return "Research skills cannot run shell commands." if researcher else None
    if event != "PreToolUse":
        raise ValueError("unexpected event")
    tool = payload["tool_name"]
    if tool.startswith("mcp__") and role in WORKERS:
        if not tool.startswith(MCP_PREFIX) or tool[len(MCP_PREFIX):] not in WORKER_TOOLS[role]:
            return "This MCP tool is outside the research worker's scope."
    if tool in NETWORK_OR_SHELL and researcher:
        return "Research roles use EasyResearch MCP for evidence."
    if tool in {"Agent", "Task"} and researcher:
        if role != LEAD or payload.get("agent_id") or payload["tool_input"].get("subagent_type") not in WORKERS:
            return "Only the main research lead can delegate to a project research worker."
    if tool == MCP_PREFIX + "research_verification_preview" and (role != LEAD or payload.get("agent_id")):
        return "Only the main research lead can preview a verification submission."
    if tool in DRAFT_WRITES or tool in CYCLE_WRITES or tool == REDEEM_APPROVAL:
        if role != LEAD or payload.get("agent_id"):
            return "Only the main research lead can write research records or redeem an approved transfer."
        if payload.get("permission_mode") == "bypassPermissions":
            return "Research writes and transfer redemption require a mode that can ask for confirmation."
    if tool in FILE_WRITES and (researcher or protected_path(payload, PROTECTED)):
        return "The requested file is protected from Claude Code writes."
    if tool == "Read" and (researcher or protected_path(payload, ("data", "evals", "services/api/app/research_improvement_eval.py"))):
        return "Use the scoped project MCP for research data."
    return None


def main():
    try:
        reason = deny_reason(json.load(sys.stdin))
    except (KeyError, AttributeError, TypeError, ValueError, OSError, RuntimeError):
        reason = "The EasyResearch policy could not verify this tool request."
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
