"""Attach a scoped invocation receipt to a foreground verifier tool result."""
import hashlib
import hmac
import json
import os
import re
import sys


def receipt(event, token):
    args = event.get("tool_input") or {}
    output = event.get("tool_response")
    if (event.get("hook_event_name") != "PostToolUse" or event.get("tool_name") not in {"Agent", "Task"}
            or event.get("agent_type") != "research-lead" or event.get("agent_id")
            or args.get("subagent_type") != "verifier" or args.get("run_in_background")
            or args.get("resume") or args.get("team_name") or not output
            or (isinstance(output, dict) and output.get("status") not in {None, "completed"})
            or not re.fullmatch(r"[a-f0-9]{64}", token)):
        return None
    first_line = str(args.get("prompt", "")).split("\n", 1)[0].strip()
    scope = re.fullmatch(r"EasyResearch verification ([A-Za-z0-9_-]{1,128}) revision ([0-9]{1,12})", first_line)
    run_id = event.get("tool_use_id")
    if not scope or not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", run_id):
        return None
    payload = ["easyresearch-verifier-v1", scope[1], int(scope[2]), run_id]
    content = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return {"verifier_run_id": run_id,
            "verifier_receipt": hmac.new(token.encode("ascii"), content, hashlib.sha256).hexdigest()}


if __name__ == "__main__":
    proof = receipt(json.load(sys.stdin), os.environ.get("EASYRESEARCH_CLAUDE_SESSION_TOKEN", ""))
    if proof:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse",
                          "additionalContext": "Completed verifier invocation: " + json.dumps(proof)}}))
