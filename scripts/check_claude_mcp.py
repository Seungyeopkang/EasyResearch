"""Verify project MCP stdio against a fresh EasyResearch API and synthetic data."""

import argparse
import asyncio
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]
TITLE = "Synthetic EasyResearch MCP control"
SUMMARY = "Synthetic profile summary"


def read_port(output, ports):
    for line in output:
        match = re.search(r"Uvicorn running on http://127\.0\.0\.1:(\d+)", line)
        if match:
            ports.put(match[1])
    ports.put(None)


def api_json(port, path, payload=None, *, method=None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, method=method,
        headers={"X-EasyResearch": "1", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def local_decision(port, request_id, decision):
    preview = api_json(port, f"/api/research-approvals/{request_id}")
    if preview.get("status") != "approval_required" or not isinstance(preview.get("hash"), str):
        raise RuntimeError("Local approval preview was not available")
    receipt = api_json(port, f"/api/research-approvals/{request_id}/decision", {
        "hash": preview["hash"], "decision": decision,
    })
    if receipt.get("status") != ("approved" if decision == "approve" else "denied"):
        raise RuntimeError("Local approval decision did not commit")
    return preview


async def redeem(session, request_id):
    result = await session.call_tool("approval_status", {"request_id": request_id})
    if result.isError:
        raise RuntimeError("Approval request could not be redeemed")
    return json.loads(result.content[0].text)


async def check_tools(port, scope, paper_id):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-B", str(ROOT / "services/mcp/easyresearch_mcp.py"), "--project"],
        env={"EASYRESEARCH_CLAUDE_API_PORT": port, "EASYRESEARCH_CLAUDE_WORKSPACE_SCOPE": scope},
    )
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            initialized = await session.initialize()
            tools = (await session.list_tools()).tools
            reads = [tool for tool in tools if tool.annotations.readOnlyHint is True]
            writes = [tool for tool in tools if tool.annotations.readOnlyHint is False]
            names = {tool.name for tool in tools}
            expected_project = {
                "search_literature", "get_related", "verify_quote", "read_paper_pages",
                "approval_status", "research_cycle_create", "research_cycle_list",
                "research_cycle_get", "research_cycle_append_event", "failure_ledger_read",
                "failure_ledger_append", "lessons_read", "lessons_append", "gate_policy_get",
                "experiment_plan_get", "experiment_plan_save", "research_workflow_get", "research_workflow_action",
                "research_approved_guidance", "research_improvement_propose",
                "research_experiment_runs_get",
            }
            if len(tools) != 35 or len(reads) != 12 or len(writes) != 23 or not expected_project <= names:
                raise RuntimeError("Unexpected MCP tool inventory")
            if not any(tool.name == "get_page_text" and tool.outputSchema for tool in reads):
                raise RuntimeError("Missing page-text output schema")
            approval_tool = next((tool for tool in tools if tool.name == "approval_status"), None)
            if approval_tool is None or approval_tool.annotations.readOnlyHint is not False:
                raise RuntimeError("Approval redemption must be marked as a stateful action")
            guidance = await session.call_tool("research_approved_guidance")
            if guidance.isError or json.loads(guidance.content[0].text) != {"items": []}:
                raise RuntimeError("A new workspace must return no active guidance or transfer approval")
            history = api_json(port, "/api/research-cycles", {
                "topic": "Synthetic improvement evidence", "operation_id": "mcp-improvement-cycle",
            })["cycle"]["id"]
            api_json(port, f"/api/research-cycles/{history}/failures", {
                "operation_id": "mcp-improvement-failure", "action": "record", "reason_code": "A2",
                "evidence": {"note": "Synthetic private evidence"},
            })
            proposal = await session.call_tool("research_improvement_propose", {"cycle_id": history})
            receipt = json.loads(proposal.content[0].text)
            if proposal.isError or receipt.get("status") != "saved" or not receipt.get("id") or "evidence" in receipt:
                raise RuntimeError("Proposal tool must return only a draft receipt")
            drafts = api_json(port, "/api/research-improvements")["items"]
            if not any(draft["id"] == receipt["id"] and draft["status"] == "draft" for draft in drafts):
                raise RuntimeError("Proposal was not stored as an unevaluated draft")
            result = await session.call_tool("list_library_papers")
            if result.isError:
                raise RuntimeError("Project read did not return an approval request")
            pending = json.loads(result.content[0].text)
            if (set(pending) != {"status", "request_id", "review_url"} or
                    pending.get("status") != "approval_required" or
                    pending.get("review_url") != f"http://127.0.0.1:{port}/#/claude-research/{pending.get('request_id')}"):
                raise RuntimeError("Project read exposed data before local approval")
            preview = local_decision(port, pending["request_id"], "approve")
            if preview.get("status") != "approval_required" or TITLE not in preview.get("preview", ""):
                raise RuntimeError("Local approval preview did not contain the synthetic snapshot")
            approved = await redeem(session, pending["request_id"])
            exact_snapshot = json.loads(preview["preview"])
            if approved.get("status") != "approved" or approved.get("data") != exact_snapshot:
                raise RuntimeError("Approval did not release the exact reviewed snapshot")
            if TITLE not in json.dumps(approved["data"], ensure_ascii=False):
                raise RuntimeError("Synthetic library data was not released after approval")
            second_result = await redeem(session, pending["request_id"])
            if second_result.get("status") == "approved" or "data" in second_result:
                raise RuntimeError("Approved snapshot was released more than once")

            created = await session.call_tool("research_cycle_create", {
                "topic": "Synthetic resumable cycle", "operation_id": "mcp-smoke-cycle-create",
            })
            cycle_receipt = json.loads(created.content[0].text)
            if created.isError or cycle_receipt.get("status") != "saved" or not cycle_receipt.get("id"):
                raise RuntimeError("Research cycle creation did not return a minimal receipt")
            cycle_id = cycle_receipt["id"]
            appended = await session.call_tool("research_cycle_append_event", {
                "cycle_id": cycle_id, "operation_id": "mcp-smoke-cycle-event",
                "expected_revision": 0, "stage": "planning", "kind": "plan",
                "artifact": {"summary": "Synthetic plan"},
            })
            event_receipt = json.loads(appended.content[0].text)
            if appended.isError or event_receipt.get("status") != "saved" or event_receipt.get("revision") != 1:
                raise RuntimeError("Research cycle event did not append atomically")
            cycle_read = await session.call_tool("research_cycle_get", {"cycle_id": cycle_id})
            cycle_pending = json.loads(cycle_read.content[0].text)
            if cycle_read.isError or cycle_pending.get("status") != "approval_required":
                raise RuntimeError("Cycle read was not held for local approval")
            cycle_preview = local_decision(port, cycle_pending["request_id"], "approve")
            cycle_released = await redeem(session, cycle_pending["request_id"])
            cycle_data = cycle_released.get("data", {}).get("untrusted_content", {})
            if (cycle_released.get("status") != "approved" or "Synthetic resumable cycle" not in cycle_preview.get("preview", "")
                    or not cycle_data.get("events")):
                raise RuntimeError("Approved cycle snapshot did not preserve its event")

            api_json(port, "/api/research-gate-policy", {
                "mode": "careful", "overrides": {}, "expected_revision": 0,
            }, method="PUT")
            created = await session.call_tool("research_cycle_create", {
                "topic": "Synthetic managed cycle", "operation_id": "mcp-managed-create",
            })
            managed_id = json.loads(created.content[0].text)["id"]
            path = f"/api/research-cycles/{managed_id}/workflow"
            for action, revision, artifact, phase in (
                ("start", 0, None, "ready"),
                ("submit", 1, {"queries": [f"synthetic planning query {i}" for i in range(1, 4)]}, "awaiting_approval"),
                ("pause", 2, None, "paused"),
                ("resume", 3, None, "awaiting_approval"),
            ):
                params = {
                    "cycle_id": managed_id, "action": action, "expected_revision": revision,
                    "operation_id": f"mcp-managed-{action}",
                }
                if artifact is not None:
                    params["artifact"] = artifact
                result = await session.call_tool("research_workflow_action", params)
                receipt = json.loads(result.content[0].text)
                if result.isError or receipt.get("phase") != phase or receipt.get("revision") != revision + 1:
                    raise RuntimeError(f"Unexpected workflow receipt for {action}")
                if "synthetic planning query" in json.dumps(receipt):
                    raise RuntimeError("Workflow write receipt exposed research content")
            workflow = api_json(port, path)["state"]
            decision = api_json(port, path + "/decision", {
                "operation_id": "mcp-managed-approve", "expected_revision": 4,
                "decision": "approve", "hash": workflow["pending"]["hash"],
            })
            if decision["state"]["stage"] != "literature_search":
                raise RuntimeError("Local approval did not advance the resumed workflow")

            cpu_cycle = api_json(port, "/api/research-cycles", {
                "topic": "Synthetic M5 CPU smoke", "operation_id": "mcp-m5-cycle",
            })["cycle"]["id"]
            cpu_path = f"/api/research-cycles/{cpu_cycle}"
            locked = api_json(port, cpu_path + "/experiment-plan", {
                "operation_id": "mcp-m5-lock", "expected_revision": 0, "lock": True,
                "plan": {
                    "hypothesis": "A constant synthetic series has zero held-out error.",
                    "baseline": "Training mean", "metrics": ["test_rmse"], "data": "Synthetic constant series",
                    "expected_results": "Zero RMSE", "failure_criteria": "RMSE exceeds zero",
                    "execution": {"kind": "cpu_train_mean_v1", "values": [812345.125] * 4,
                                  "seeds": [7], "max_test_rmse": 0},
                },
            })["plan"]
            cpu_preview = api_json(port, cpu_path + "/experiment-runs")["preview"]
            if cpu_preview is None or cpu_preview["plan_hash"] != locked["plan_hash"]:
                raise RuntimeError("Locked CPU plan failed to produce a matching execution preview")
            cpu_run = api_json(port, cpu_path + "/experiment-runs", {
                "operation_id": "mcp-m5-execute", "plan_hash": cpu_preview["plan_hash"],
                "preview_hash": cpu_preview["preview_hash"],
            })["run"]
            if cpu_run["status"] != "completed" or cpu_run["mean_test_rmse"] != 0:
                raise RuntimeError("Real synthetic CPU baseline did not complete with zero RMSE")
            cpu_result = await session.call_tool("research_experiment_runs_get", {"cycle_id": cpu_cycle})
            cpu_pending = json.loads(cpu_result.content[0].text)
            if cpu_result.isError or cpu_pending.get("status") != "approval_required":
                raise RuntimeError("CPU experiment results must require transfer approval")
            cpu_export = local_decision(port, cpu_pending["request_id"], "approve")
            cpu_released = await redeem(session, cpu_pending["request_id"])
            cpu_data = cpu_released.get("data", {}).get("untrusted_content", {})
            if (cpu_released.get("status") != "approved" or cpu_data.get("runs", [{}])[0].get("id") != cpu_run["id"]
                    or "812345.125" in cpu_export.get("preview", "")):
                raise RuntimeError("Approved CPU results must omit the locked input values")

            quote_check = await session.call_tool("verify_quote", {
                "paper_id": paper_id, "page": 1, "quote": "absent synthetic quote",
            })
            quote_pending = json.loads(quote_check.content[0].text)
            quote_preview = local_decision(port, quote_pending["request_id"], "approve")
            quote_released = await redeem(session, quote_pending["request_id"])
            quote_data = quote_released.get("data", {})
            if (quote_check.isError or quote_released.get("status") != "approved"
                    or quote_data.get("status") != "unavailable" or "absent synthetic quote" in quote_preview.get("preview", "")):
                raise RuntimeError("Quote verification did not return a private-text-free unavailable result")

            external = await session.call_tool("search_literature", {
                "q": "local approval denial smoke", "limit": 1,
            })
            external_pending = json.loads(external.content[0].text)
            external_preview = local_decision(port, external_pending["request_id"], "reject")
            if (external.isError or external_pending.get("status") != "approval_required"
                    or "api.openalex.org/works?search=local+approval+denial+smoke" not in external_preview.get("preview", "")):
                raise RuntimeError("OpenAlex search scope was not shown for local review")
            denied = await redeem(session, external_pending["request_id"])
            if denied.get("status") != "denied" or "data" in denied:
                raise RuntimeError("Denied literature search released data")
            result = await session.call_tool("save_paper_profile", {
                "paper_id": paper_id,
                "profile": {"summary": SUMMARY, "facets": {}, "keywords": []},
            })
            if result.isError:
                raise RuntimeError("MCP draft write did not succeed")
            receipt = json.loads(result.content[0].text)
            if receipt.get("status") != "saved" or "untrusted_content" in receipt:
                raise RuntimeError("Project write returned more than a minimal receipt")
            print(f"MCP {initialized.protocolVersion}: {len(reads)} reads, {len(writes)} stateful tools, local snapshot approval")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-python", default="python", help="Python interpreter with the API dependencies")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="easyresearch-mcp-smoke-") as data_dir:
        with subprocess.Popen(
            [args.api_python, "-B", "-u", "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "0"],
            cwd=ROOT / "services/api", env=dict(os.environ, EASYRESEARCH_DATA_DIR=data_dir),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        ) as api:
            ports = queue.Queue()
            output_reader = threading.Thread(target=read_port, args=(api.stdout, ports), daemon=True)
            output_reader.start()
            try:
                port = ports.get(timeout=15)
                if not port:
                    raise RuntimeError("Synthetic API did not start")
                scope = api_json(port, "/api/health")["workspace_scope"]
                paper_id = api_json(port, "/api/papers", {"title": TITLE})["id"]
                asyncio.run(asyncio.wait_for(check_tools(port, scope, paper_id), timeout=30))
                saved = api_json(port, f"/api/papers/{paper_id}/profile")["profile"]
                if (saved["origin"], saved["status"], saved["data"]["summary"]) != ("agent", "draft", SUMMARY):
                    raise RuntimeError("The profile was not recorded as an agent draft")
                print("Verified local approval preview, exact one-use release, output schema and minimal agent draft receipt")
            finally:
                api.terminate()
                api.wait(timeout=10)
                output_reader.join(timeout=2)


if __name__ == "__main__":
    main()
