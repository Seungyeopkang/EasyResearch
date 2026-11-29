"""Validate the one-command launcher without starting Claude or a user library."""

import contextlib
import io
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import start_claude_research as launcher


class StartClaudeResearchTests(unittest.TestCase):
    def test_existing_app_constrains_mcp_to_that_workspace_and_creates_private_token(self):
        output = io.StringIO()
        with patch.dict(os.environ, {}, clear=True), contextlib.redirect_stdout(output), \
             patch.object(launcher.shutil, "which", return_value="claude"), \
             patch.object(launcher, "workspace_at", return_value="a" * 64), \
             patch.object(launcher.secrets, "token_hex", return_value="b" * 64), \
             patch.object(launcher.webbrowser, "open") as browser, \
             patch.object(launcher.subprocess, "run", return_value=Mock(returncode=0)) as run, \
             patch.object(launcher.subprocess, "Popen") as start:
            self.assertEqual(launcher.main(["--port", "8766"]), 0)
        start.assert_not_called()
        browser.assert_called_once_with("http://127.0.0.1:8766/#/claude-research")
        command = run.call_args.args[0]
        self.assertEqual(command, ["claude", "--strict-mcp-config", "--mcp-config", ".mcp.json",
                                   "--agent", "research-lead"])
        env = run.call_args.kwargs["env"]
        self.assertEqual(env["EASYRESEARCH_CLAUDE_API_PORT"], "8766")
        self.assertEqual(env["EASYRESEARCH_CLAUDE_WORKSPACE_SCOPE"], "a" * 64)
        self.assertEqual(env["EASYRESEARCH_CLAUDE_SESSION_TOKEN"], "b" * 64)
        self.assertNotIn("b" * 64, output.getvalue())

    def test_explicit_library_mismatch_does_not_launch_claude(self):
        with patch.dict(os.environ, {"EASYRESEARCH_DATA_DIR": "synthetic"}, clear=True), \
             contextlib.redirect_stderr(io.StringIO()), \
             patch.object(launcher.shutil, "which", return_value="claude"), \
             patch.object(launcher, "workspace_at", return_value="a" * 64), \
             patch.object(launcher.subprocess, "run") as run:
            self.assertEqual(launcher.main([]), 1)
        run.assert_not_called()

    def test_starting_local_app_ends_only_its_own_process(self):
        process = Mock(**{"poll.return_value": None})
        with patch.dict(os.environ, {}, clear=True), contextlib.redirect_stdout(io.StringIO()), \
             patch.object(launcher.shutil, "which", return_value="claude"), \
             patch.object(launcher, "workspace_at", side_effect=[None, "a" * 64]), \
             patch.object(launcher, "expected_workspace", return_value=("a" * 64, Path("synthetic"))), \
             patch.object(launcher, "missing_packages", return_value=[]), \
             patch.object(launcher.webbrowser, "open"), \
             patch.object(launcher.subprocess, "Popen", return_value=process) as start, \
             patch.object(launcher.subprocess, "run", return_value=Mock(returncode=0)):
            self.assertEqual(launcher.main([]), 0)
        self.assertIn("127.0.0.1", start.call_args.args[0])
        process.terminate.assert_called_once()
        process.wait.assert_called_once_with(timeout=5)
