"""Exercise the CLI hook transport using synthetic foreground tool events."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / ".claude" / "hooks" / "verifier_receipt.py"


class VerifierHookTests(unittest.TestCase):
    def test_successful_foreground_call_is_bound_to_cycle_revision_and_tool_id(self):
        token = "e" * 64
        call = {"subagent_type": "verifier", "prompt": "EasyResearch verification synthetic-cycle revision 8\nReview evidence."}
        base = {"hook_event_name": "PostToolUse", "tool_name": "Agent", "agent_type": "research-lead",
                "tool_input": call, "tool_response": {"status": "completed"}, "tool_use_id": "toolu_synthetic"}
        for changes, signed in [({}, True), ({"hook_event_name": "PostToolUseFailure"}, False),
                                ({"tool_input": {**call, "run_in_background": True}}, False),
                                ({"tool_input": {**call, "subagent_type": "literature-scout"}}, False),
                                ({"agent_id": "worker"}, False), ({"tool_response": {}}, False)]:
            with self.subTest(changes=changes):
                process = subprocess.run([sys.executable, "-B", str(HOOK)], input=json.dumps({**base, **changes}),
                                         capture_output=True, text=True, check=True,
                                         env={**os.environ, "EASYRESEARCH_CLAUDE_SESSION_TOKEN": token})
                if signed:
                    context = json.loads(process.stdout)["hookSpecificOutput"]["additionalContext"]
                    message = b'["easyresearch-verifier-v1","synthetic-cycle",8,"toolu_synthetic"]'
                    self.assertIn(hmac.new(token.encode(), message, hashlib.sha256).hexdigest(), context)
                    self.assertNotIn(token, context)
                else:
                    self.assertEqual(process.stdout, "")
