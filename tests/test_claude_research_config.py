"""Contract tests for the Claude Code research roles and write guard.

These tests inspect only project configuration and invoke the local hook with
synthetic tool payloads. They never read files from ``data/``.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
AGENT_ROOT = REPOSITORY_ROOT / ".claude" / "agents"
SETTINGS_PATH = REPOSITORY_ROOT / ".claude" / "settings.json"
HOOK_PATH = REPOSITORY_ROOT / ".claude" / "hooks" / "research_guard.py"
LEAD = "research-lead"
WORKERS = {
    "literature-scout",
    "paper-analyst",
    "hypothesis-builder",
    "verifier",
    "citation-checker",
    "lesson-curator",
}
ROLES = {LEAD, *WORKERS}
MCP_PREFIX = "mcp__easyresearch__"
USER_CONFIRMED_WRITES = {
    MCP_PREFIX + "save_paper_profile",
    MCP_PREFIX + "suggest_paper_link",
    MCP_PREFIX + "add_gap_candidate",
    MCP_PREFIX + "experiment_plan_save",
}
STATE_WRITES = {
    MCP_PREFIX + "research_cycle_create",
    MCP_PREFIX + "research_cycle_append_event",
    MCP_PREFIX + "research_workflow_action",
    MCP_PREFIX + "research_experiment_start",
    MCP_PREFIX + "research_import_public_arxiv",
    MCP_PREFIX + "failure_ledger_append",
    MCP_PREFIX + "lessons_append",
    MCP_PREFIX + "research_improvement_propose",
}
APPROVAL_REDEEM = MCP_PREFIX + "approval_status"
RESTRICTED_TOOLS = {"Bash", "PowerShell", "WebFetch", "WebSearch", "Edit", "Write"}
PROTECTED_PATHS = (
    "data/paper.pdf",
    "AGENTS.md",
    "CLAUDE.md",
    ".claude/settings.json",
    ".mcp.json",
    "evals/private.json",
    "tests/evals/fixture.json",
    "docs/research/evals/fixture.json",
    "services/api/app/main.py",
    "services/api/app/storage.py",
    "services/api/app/research_workflow.py",
    "services/api/app/research_cycles.py",
    "services/api/app/research_literature.py",
    "services/api/app/research_improvements.py",
    "services/api/app/research_improvement_eval.py",
    "services/api/app/research_experiments.py",
    "services/api/app/experiment_runner.py",
    "scripts/open_restored.py",
)
EXPECTED_PROJECT_TOOLS = {
    LEAD: {
        MCP_PREFIX + name for name in (
            "search_literature", "get_related", "verify_quote", "read_paper_pages",
            "research_cycle_list", "research_cycle_get", "failure_ledger_read", "lessons_read",
            "gate_policy_get", "experiment_plan_get", "approval_status", "research_cycle_create",
            "research_cycle_append_event", "failure_ledger_append", "lessons_append", "experiment_plan_save",
            "research_workflow_get", "research_experiment_plan_contract",
            "research_workflow_action", "research_verification_preview",
            "research_approved_guidance", "research_improvement_propose",
            "research_experiment_runs_get",
            "research_experiment_status", "research_experiment_start", "research_import_public_arxiv",
        )
    },
    "literature-scout": {MCP_PREFIX + "search_literature", MCP_PREFIX + "get_related"},
    "paper-analyst": {MCP_PREFIX + "read_paper_pages"},
    "hypothesis-builder": {MCP_PREFIX + "failure_ledger_read", MCP_PREFIX + "lessons_read"},
    "verifier": {MCP_PREFIX + "verify_quote"},
    "citation-checker": {MCP_PREFIX + "verify_quote"},
    "lesson-curator": {
        MCP_PREFIX + "research_cycle_get", MCP_PREFIX + "failure_ledger_read", MCP_PREFIX + "lessons_read",
    },
}
OFFICIAL_AGENT_FIELDS = {
    "name",
    "description",
    "tools",
    "disallowedTools",
    "model",
    "permissionMode",
    "maxTurns",
    "skills",
    "mcpServers",
    "hooks",
    "memory",
    "effort",
    "color",
}


def parse_frontmatter(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        raise AssertionError(f"{path.name} has no YAML frontmatter")
    end = text.find("\n---", 4)
    if end < 0:
        raise AssertionError(f"{path.name} has no closing frontmatter delimiter")
    result: dict[str, str] = {}
    current_key: str | None = None
    for line in text[4:end].splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[:1].isspace():
            if current_key is not None:
                result[current_key] = f"{result[current_key]}\n{line.strip()}"
            continue
        key, separator, value = line.partition(":")
        if not separator:
            raise AssertionError(f"invalid frontmatter line in {path.name}: {line!r}")
        current_key = key.strip()
        result[current_key] = value.strip()
    return result


def list_field(value: str | None) -> set[str]:
    if not value:
        return set()
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    yaml_items = [line.strip()[2:] for line in value.splitlines() if line.strip().startswith("- ")]
    if yaml_items:
        return {item.strip().strip("\"'") for item in yaml_items if item.strip()}

    parts: list[str] = []
    start = 0
    depth = 0
    for index, character in enumerate(value):
        if character == "(":
            depth += 1
        elif character == ")":
            depth = max(0, depth - 1)
        elif character == "," and depth == 0:
            parts.append(value[start:index])
            start = index + 1
    parts.append(value[start:])
    return {part.strip().strip("\"'") for part in parts if part.strip()}


def load_hook():
    spec = importlib.util.spec_from_file_location("research_guard_under_test", HOOK_PATH)
    if spec is None or spec.loader is None:
        raise AssertionError("could not load research guard module")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard = load_hook()


def hook_payload(tool: str, *, role: str | None = None, **values: Any) -> dict[str, Any]:
    return {
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "tool_input": values.pop("tool_input", {}),
        "cwd": str(REPOSITORY_ROOT),
        **({"agent_type": role} if role else {}),
        **values,
    }


def invoke_hook(payload: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(HOOK_PATH)],
        cwd=REPOSITORY_ROOT,
        input=json.dumps(payload) if not isinstance(payload, str) else payload,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


class ResearchRoleConfigurationTests(unittest.TestCase):
    def test_six_workers_and_lead_have_official_frontmatter_and_scoped_tools(self) -> None:
        files = {path.stem: path for path in AGENT_ROOT.glob("*.md")}
        self.assertEqual(set(files), ROLES)

        legacy_read, legacy_write, project_read, project_write = load_server_tool_names()
        all_server_tools = legacy_read | legacy_write | project_read | project_write
        for name, path in files.items():
            with self.subTest(agent=name):
                fields = parse_frontmatter(path)
                self.assertLessEqual(set(fields), OFFICIAL_AGENT_FIELDS)
                self.assertEqual(fields.get("name"), name)
                tools = list_field(fields.get("tools"))
                denied = list_field(fields.get("disallowedTools"))
                self.assertTrue(fields.get("description"))
                self.assertGreater(int(fields.get("maxTurns", "0")), 0)
                self.assertTrue(RESTRICTED_TOOLS <= denied)

                mcp_tools = {tool for tool in tools if tool.startswith("mcp__easyresearch__")}
                self.assertTrue(mcp_tools <= all_server_tools)
                if name == LEAD:
                    expected_delegation = (
                        "Agent(literature-scout, paper-analyst, hypothesis-builder, verifier, "
                        "citation-checker, lesson-curator)"
                    )
                    self.assertEqual(
                        tools - mcp_tools,
                        {expected_delegation, "AskUserQuestion", "Skill"},
                    )
                    self.assertTrue(legacy_write <= mcp_tools)
                    self.assertTrue(project_write <= mcp_tools)
                else:
                    self.assertTrue(tools <= mcp_tools)
                    self.assertTrue(mcp_tools <= legacy_read | project_read)
                    self.assertFalse(mcp_tools & (legacy_write | project_write))
                expected_project_tools = EXPECTED_PROJECT_TOOLS[name]
                observed_project_tools = mcp_tools & (project_read | project_write)
                self.assertEqual(observed_project_tools, expected_project_tools)
                expected_servers = {"easyresearch"} if name == LEAD else set()
                self.assertEqual(list_field(fields.get("mcpServers")), expected_servers)

    def test_draft_writes_are_ask_gated_and_workers_do_not_receive_them(self) -> None:
        settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        permissions = settings["permissions"]
        self.assertEqual(set(permissions.get("ask", [])), USER_CONFIRMED_WRITES)

        for path in sorted(AGENT_ROOT.glob("*.md")):
            tools = list_field(parse_frontmatter(path).get("tools"))
            mcp_tools = {tool for tool in tools if tool.startswith("mcp__easyresearch__")}
            with self.subTest(agent=path.stem):
                if path.stem == LEAD:
                    self.assertTrue(USER_CONFIRMED_WRITES <= mcp_tools)
                else:
                    self.assertFalse(USER_CONFIRMED_WRITES & mcp_tools)

    def test_project_settings_disable_implicit_mcp_and_set_single_worker_depth(self) -> None:
        settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        self.assertIs(settings.get("enableAllProjectMcpServers"), False)
        self.assertEqual(settings.get("env", {}).get("CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH"), "1")
        hooks = settings.get("hooks", {}).get("PreToolUse", [])
        self.assertTrue(hooks)
        self.assertTrue(any("mcp__.*" in entry.get("matcher", "") for entry in hooks))
        self.assertTrue(any("research_guard.py" in json.dumps(entry) for entry in hooks))
        self.assertTrue(any("onFailure\": \"block\"" in json.dumps(entry) for entry in hooks))
        skill_hooks = settings.get("hooks", {}).get("PreSkillShellCommand", [])
        self.assertTrue(skill_hooks)
        self.assertTrue(any("research_guard.py" in json.dumps(entry) for entry in skill_hooks))
        self.assertTrue(any("onFailure\": \"block\"" in json.dumps(entry) for entry in skill_hooks))

        denied = set(settings.get("permissions", {}).get("deny", []))
        for relative_path in PROTECTED_PATHS:
            relative = Path(relative_path).as_posix()
            if relative.startswith("data/"):
                expected = "Edit(/data/**)"
            elif relative in {"evals/private.json", "tests/evals/fixture.json", "docs/research/evals/fixture.json", ".claude/settings.json"}:
                parent = relative.rsplit("/", 1)[0]
                expected = f"Edit(/{parent}/**)"
            else:
                expected = f"Edit(/{relative})"
            with self.subTest(deny_path=relative):
                self.assertIn(expected, denied)
        self.assertIn("Read(/data)", denied)
        self.assertIn("Read(/data/**)", denied)

    def test_project_mcp_config_is_explicit_and_uses_project_mode(self) -> None:
        config = json.loads((REPOSITORY_ROOT / ".mcp.json").read_text(encoding="utf-8"))
        servers = config.get("mcpServers", {})
        self.assertEqual(set(servers), {"easyresearch"})
        easyresearch = servers["easyresearch"]
        self.assertEqual(easyresearch.get("type"), "stdio")
        self.assertTrue(easyresearch.get("alwaysLoad"))
        self.assertIn("--project", easyresearch.get("args", []))

    def test_server_tool_lists_are_taken_from_the_current_stdio_server(self) -> None:
        legacy_read, legacy_write, project_read, project_write = load_server_tool_names()
        prefix = "mcp__easyresearch__"
        self.assertEqual(
            legacy_read | legacy_write,
            {
                prefix + name
                for name in (
                    "list_projects", "get_project_context", "search_library",
                    "get_paper_evidence", "get_page_text", "list_library_papers",
                    "get_paper_profile", "get_library_graph", "list_gaps",
                    "list_research_runs", "get_research_run", "save_paper_profile",
                    "suggest_paper_link", "add_gap_candidate",
                )
            },
        )
        self.assertEqual(project_read, {prefix + name for name in (
            "search_literature", "get_related", "verify_quote", "read_paper_pages",
            "research_cycle_list", "research_cycle_get", "failure_ledger_read", "lessons_read",
            "gate_policy_get", "experiment_plan_get", "research_workflow_get", "research_approved_guidance",
            "research_experiment_plan_contract",
            "research_verification_preview",
            "research_experiment_runs_get",
            "research_experiment_status",
        )})
        self.assertEqual(project_write, {prefix + name for name in (
            "approval_status", "research_cycle_create", "research_cycle_append_event",
            "failure_ledger_append", "lessons_append", "experiment_plan_save", "research_workflow_action",
            "research_improvement_propose",
            "research_experiment_start", "research_import_public_arxiv",
        )})


def load_server_tool_names() -> tuple[set[str], set[str], set[str], set[str]]:
    spec = importlib.util.spec_from_file_location(
        "easyresearch_mcp_contract_under_test",
        REPOSITORY_ROOT / "services" / "mcp" / "easyresearch_mcp.py",
    )
    if spec is None or spec.loader is None:
        raise AssertionError("could not load EasyResearch MCP server")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    prefix = "mcp__easyresearch__"
    return (
        {prefix + function.__name__ for function in module.READ_ONLY_TOOLS},
        {prefix + function.__name__ for function in module.DRAFT_WRITE_TOOLS},
        {prefix + function.__name__ for function in module.PROJECT_ONLY_READ_TOOLS},
        {prefix + function.__name__ for function in module.PROJECT_ONLY_WRITE_TOOLS},
    )


class ResearchGuardBehaviorTests(unittest.TestCase):
    def test_research_roles_cannot_use_shell_or_web_tools(self) -> None:
        for role in sorted(ROLES):
            for tool in ("Bash", "PowerShell", "WebFetch", "WebSearch", "Monitor"):
                with self.subTest(role=role, tool=tool):
                    self.assertIsNotNone(guard.deny_reason(hook_payload(tool, role=role)))

    def test_worker_mcp_allowlist_matches_frontmatter_and_blocks_scoped_out_tools(self) -> None:
        legacy_read, _, project_read, _ = load_server_tool_names()
        for role in sorted(WORKERS):
            fields = parse_frontmatter(AGENT_ROOT / f"{role}.md")
            listed = {tool[len(MCP_PREFIX):] for tool in list_field(fields.get("tools"))
                      if tool.startswith(MCP_PREFIX)}
            self.assertEqual(listed, guard.WORKER_TOOLS[role])

            for name in sorted(listed):
                with self.subTest(role=role, tool=name):
                    self.assertIsNone(guard.deny_reason(hook_payload(MCP_PREFIX + name, role=role)))

            out_of_scope = (legacy_read | project_read) - {MCP_PREFIX + name for name in listed}
            for tool in sorted(out_of_scope | {"mcp__other_service__read_record"}):
                with self.subTest(role=role, denied_tool=tool):
                    self.assertIsNotNone(guard.deny_reason(hook_payload(tool, role=role)))

    def test_only_main_lead_can_delegate_to_one_of_the_six_workers(self) -> None:
        for tool in ("Agent", "Task"):
            for worker in sorted(WORKERS):
                self.assertIsNone(
                    guard.deny_reason(
                        hook_payload(tool, role=LEAD, tool_input={"subagent_type": worker})
                    )
                )
            self.assertIsNotNone(
                guard.deny_reason(hook_payload(tool, role=LEAD, tool_input={"subagent_type": "general-purpose"}))
            )
            self.assertIsNotNone(
                guard.deny_reason(hook_payload(tool, role=LEAD, agent_id="nested", tool_input={"subagent_type": "verifier"}))
            )
            for worker in sorted(WORKERS):
                with self.subTest(worker=worker, tool=tool):
                    self.assertIsNotNone(
                        guard.deny_reason(
                            hook_payload(tool, role=worker, tool_input={"subagent_type": "verifier"})
                        )
                    )

    def test_only_main_research_lead_can_preview_verification(self) -> None:
        tool = MCP_PREFIX + "research_verification_preview"
        self.assertIsNone(guard.deny_reason(hook_payload(tool, role=LEAD)))
        for role in (*WORKERS, None):
            self.assertIsNotNone(guard.deny_reason(hook_payload(tool, role=role)))
        self.assertIsNotNone(guard.deny_reason(hook_payload(tool, role=LEAD, agent_id="nested")))

    def test_private_data_reads_are_blocked_for_every_role(self) -> None:
        for role in sorted(ROLES):
            with self.subTest(role=role):
                self.assertIsNotNone(
                    guard.deny_reason(
                        hook_payload("Read", role=role, tool_input={"file_path": str(REPOSITORY_ROOT / "data" / "paper.pdf")})
                    )
                )
        self.assertIsNotNone(
            guard.deny_reason(
                hook_payload("Read", tool_input={"file_path": str(REPOSITORY_ROOT / "data" / "paper.pdf")})
            )
        )

    def test_held_out_evaluation_is_hidden_from_claude_read_tools(self) -> None:
        for relative in ("evals/research_improvement/holdout.json", "services/api/app/research_improvement_eval.py"):
            with self.subTest(path=relative):
                self.assertIsNotNone(guard.deny_reason(hook_payload(
                    "Read", tool_input={"file_path": str(REPOSITORY_ROOT / relative)},
                )))

    def test_only_main_lead_can_request_each_draft_write(self) -> None:
        for tool in sorted(USER_CONFIRMED_WRITES):
            with self.subTest(tool=tool):
                self.assertIsNone(guard.deny_reason(hook_payload(tool, role=LEAD)))
                self.assertIsNone(
                    guard.deny_reason(hook_payload(tool, role=LEAD, permission_mode="default"))
                )
                self.assertIsNotNone(guard.deny_reason(hook_payload(tool, role=LEAD, agent_id="child")))
                self.assertIsNotNone(
                    guard.deny_reason(
                        hook_payload(tool, role=LEAD, permission_mode="bypassPermissions")
                    )
                )
                for worker in WORKERS:
                    self.assertIsNotNone(guard.deny_reason(hook_payload(tool, role=worker)))

    def test_cycle_writes_and_approval_redemption_are_main_lead_only(self) -> None:
        for tool in sorted(STATE_WRITES | {APPROVAL_REDEEM}):
            with self.subTest(tool=tool):
                self.assertIsNone(guard.deny_reason(hook_payload(tool, role=LEAD)))
                self.assertIsNotNone(guard.deny_reason(hook_payload(tool, role=LEAD, agent_id="child")))
                self.assertIsNotNone(guard.deny_reason(
                    hook_payload(tool, role=LEAD, permission_mode="bypassPermissions")))
                for worker in sorted(WORKERS):
                    self.assertIsNotNone(guard.deny_reason(hook_payload(tool, role=worker)))

    def test_research_skill_shell_commands_are_denied(self) -> None:
        for role in sorted(ROLES):
            payload = {
                "hook_event_name": "PreSkillShellCommand",
                "agent_type": role,
                "command": "echo synthetic",
            }
            with self.subTest(role=role):
                self.assertIsNotNone(guard.deny_reason(payload))

        self.assertIsNone(
            guard.deny_reason(
                {
                    "hook_event_name": "PreSkillShellCommand",
                    "agent_type": "developer",
                    "command": "echo synthetic",
                }
            )
        )

    def test_every_contractual_protected_path_is_denied_for_file_writes(self) -> None:
        for relative_path in PROTECTED_PATHS:
            for tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
                with self.subTest(path=relative_path, tool=tool):
                    payload = hook_payload(tool, tool_input={"file_path": str(REPOSITORY_ROOT / relative_path)})
                    self.assertIsNotNone(guard.deny_reason(payload))

    def test_protection_covers_case_variants_and_traversal(self) -> None:
        for path in (
            str(REPOSITORY_ROOT / ".CLAUDE" / "SETTINGS.JSON"),
            str(REPOSITORY_ROOT / "services" / "api" / "app" / "MAIN.PY"),
            str(REPOSITORY_ROOT / "safe" / ".." / "AGENTS.md"),
            str(REPOSITORY_ROOT / "safe" / ".." / "data" / "paper.pdf"),
        ):
            with self.subTest(path=path):
                self.assertIsNotNone(
                    guard.deny_reason(hook_payload("Write", tool_input={"file_path": path}))
                )

    def test_symlink_to_protected_tree_is_denied_when_platform_allows_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            (root / ".git").write_text("fixture\n", encoding="utf-8")
            (root / "data").mkdir()
            (root / "data" / "fixture.txt").write_text("synthetic\n", encoding="utf-8")
            (root / "safe").mkdir()
            alias = root / "safe" / "linked-data"
            try:
                alias.symlink_to(root / "data", target_is_directory=True)
            except (OSError, NotImplementedError):
                # Windows commonly disables symlink creation for unprivileged
                # users; a junction exercises the same resolve() guard without
                # requiring Developer Mode or an elevated test process.
                quote_ps = lambda path: "'" + str(path).replace("'", "''") + "'"
                command = (
                    f"New-Item -ItemType Junction -Path {quote_ps(alias)} "
                    f"-Target {quote_ps(root / 'data')} | Out-Null"
                )
                try:
                    junction = subprocess.run(
                        ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        check=False,
                    )
                except OSError as error:
                    self.skipTest(f"symlinks unavailable and PowerShell junction creation failed: {error}")
                if junction.returncode != 0 or not alias.exists():
                    self.skipTest("symlink and junction creation are unavailable to this test process")

            payload = {
                "hook_event_name": "PreToolUse",
                "tool_name": "Write",
                "tool_input": {"file_path": str(alias / "new.txt")},
                "cwd": str(root),
            }
            self.assertIsNotNone(guard.deny_reason(payload))

    def test_unprotected_development_edits_and_nonresearch_use_remain_available(self) -> None:
        dev_file = str(REPOSITORY_ROOT / "services" / "api" / "app" / "ordinary_module.py")
        for tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
            with self.subTest(tool=tool):
                self.assertIsNone(guard.deny_reason(hook_payload(tool, tool_input={"file_path": dev_file})))
        self.assertIsNone(guard.deny_reason(hook_payload("Bash", tool_input={"command": "python -V"})))
        self.assertIsNone(guard.deny_reason(hook_payload("WebSearch")))
        self.assertIsNone(
            guard.deny_reason(
                hook_payload("Read", tool_input={"file_path": str(REPOSITORY_ROOT / "README.md")})
            )
        )

    def test_malformed_hook_payloads_fail_closed(self) -> None:
        malformed = (
            "not-json",
            "[]",
            {},
            {"hook_event_name": "PostToolUse", "tool_name": "Write", "tool_input": {}, "cwd": str(REPOSITORY_ROOT)},
            hook_payload("Write", tool_input={"file_path": ""}),
            hook_payload("Write", tool_input={"file_path": "x\x00y"}),
            {"hook_event_name": "PreToolUse", "tool_name": "Write", "tool_input": {"file_path": "x"}, "cwd": "relative"},
            {"hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": None, "cwd": str(REPOSITORY_ROOT), "agent_type": LEAD},
        )
        for payload in malformed:
            with self.subTest(payload=payload):
                result = invoke_hook(payload)
                self.assertEqual(result.returncode, 2, f"stdout={result.stdout!r}, stderr={result.stderr!r}")
                self.assertIn("could not verify", result.stderr)


if __name__ == "__main__":
    unittest.main()
