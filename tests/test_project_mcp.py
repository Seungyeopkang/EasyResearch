"""Loopback-only tests for the explicitly scoped project MCP transport."""

from __future__ import annotations

import hashlib
import http.server
import importlib.util
import json
import os
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from unittest import mock


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
SERVER_PATH = REPOSITORY_ROOT / "services" / "mcp" / "easyresearch_mcp.py"
FIXTURE_SCOPE = hashlib.sha256(b"synthetic-project-workspace").hexdigest()

_spec = importlib.util.spec_from_file_location("project_mcp_under_test", SERVER_PATH)
server = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(server)


class FixtureHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _record(self, body: bytes = b"") -> None:
        requests = self.server.fixture_requests  # type: ignore[attr-defined]
        requests.append(
            {
                "method": self.command,
                "path": self.path,
                "headers": {name.lower(): value for name, value in self.headers.items()},
                "body": body,
                "client": self.client_address,
            }
        )

    def _send(self, status: int, payload: Any, headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_empty(self, status: int, headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Length", "0")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()

    def do_GET(self) -> None:
        self._record()
        if self.path == "/api/health":
            if self.server.fixture_health_status != 200:  # type: ignore[attr-defined]
                self._send_empty(self.server.fixture_health_status, {"Location": self.server.fixture_health_location})  # type: ignore[attr-defined]
                return
            self._send(200, {"status": "ok", "workspace_scope": self.server.fixture_scope})  # type: ignore[attr-defined]
            return
        if self.path == self.server.fixture_redirect_path:  # type: ignore[attr-defined]
            self._send_empty(302, {"Location": "http://127.0.0.1:1/should-not-follow"})
            return
        self._send(200, self.server.fixture_payload)  # type: ignore[attr-defined]

    def do_POST(self) -> None:
        size = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(size)
        self._record(body)
        if self.path == "/api/research-approvals":
            self.server.fixture_last_export = json.loads(body)["payload"].get("data")  # type: ignore[attr-defined]
            self._send(201, {"status": self.server.fixture_approval_status,  # type: ignore[attr-defined]
                             "request_id": "synthetic-approval"})
        elif self.path == "/api/research-approvals/synthetic-approval/redeem":
            self._send(200, {"request_id": "synthetic-approval", "status": "approved",
                             "data": self.server.fixture_last_export})  # type: ignore[attr-defined]
        else:
            self._send(201, {"status": "saved", "id": "synthetic-draft", "received": json.loads(body)})


@contextmanager
def fake_project_api(
    *,
    scope: str = FIXTURE_SCOPE,
    health_status: int = 200,
    health_location: str = "/api/health",
    redirect_path: str = "",
    payload: Any = None,
    approval_status: str = "approval_required",
) -> Iterator[http.server.ThreadingHTTPServer]:
    api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
    api.fixture_scope = scope  # type: ignore[attr-defined]
    api.fixture_health_status = health_status  # type: ignore[attr-defined]
    api.fixture_health_location = health_location  # type: ignore[attr-defined]
    api.fixture_redirect_path = redirect_path  # type: ignore[attr-defined]
    api.fixture_payload = {"projects": [{"id": "synthetic-project"}]} if payload is None else payload  # type: ignore[attr-defined]
    api.fixture_requests = []  # type: ignore[attr-defined]
    api.fixture_approval_status = approval_status  # type: ignore[attr-defined]
    thread = threading.Thread(target=api.serve_forever, daemon=True)
    thread.start()
    try:
        yield api
    finally:
        api.shutdown()
        api.server_close()
        thread.join(timeout=2)


def project_environment(api: http.server.ThreadingHTTPServer, scope: str = FIXTURE_SCOPE) -> dict[str, str]:
    return {
        "EASYRESEARCH_CLAUDE_API_PORT": str(api.server_address[1]),
        "EASYRESEARCH_CLAUDE_WORKSPACE_SCOPE": scope,
    }


class ProjectMcpTransportTests(unittest.TestCase):
    def call_in_project_mode(self, function, *args: Any):
        with mock.patch.object(server, "PROJECT_MODE", True):
            return function(*args)

    def test_missing_or_invalid_project_scope_fails_without_opening_a_connection(self) -> None:
        with mock.patch.object(server.http.client, "HTTPConnection") as connection:
            with mock.patch.dict(
                os.environ,
                {"EASYRESEARCH_CLAUDE_API_PORT": "", "EASYRESEARCH_CLAUDE_WORKSPACE_SCOPE": ""},
            ):
                with self.assertRaisesRegex(RuntimeError, "workspace"):
                    self.call_in_project_mode(server.list_projects)
            connection.assert_not_called()

        with mock.patch.object(server.http.client, "HTTPConnection") as connection:
            with mock.patch.dict(
                os.environ,
                {"EASYRESEARCH_CLAUDE_API_PORT": "8000", "EASYRESEARCH_CLAUDE_WORKSPACE_SCOPE": "../data"},
            ):
                with self.assertRaisesRegex(RuntimeError, "workspace"):
                    self.call_in_project_mode(server.list_projects)
            connection.assert_not_called()

    def test_default_data_scope_is_allowed_only_through_the_approval_gate(self) -> None:
        default_data = (SERVER_PATH.parents[2] / "data").resolve()
        default_scope = hashlib.sha256(os.path.normcase(str(default_data)).encode("utf-8")).hexdigest()
        with fake_project_api(scope=default_scope) as api:
            with mock.patch.dict(os.environ, project_environment(api, default_scope)):
                result = self.call_in_project_mode(server.list_projects)
        self.assertEqual(result, {"status": "approval_required", "request_id": "synthetic-approval"})
        self.assertEqual([request["path"] for request in api.fixture_requests],
                         ["/api/health", "/api/projects", "/api/health", "/api/research-approvals"])
        self.assertNotIn("projects", result)

    def test_auto_approved_arxiv_import_is_reported_as_approved(self) -> None:
        with fake_project_api(approval_status="approved") as api:
            with mock.patch.dict(os.environ, project_environment(api)):
                result = self.call_in_project_mode(
                    server.research_import_public_arxiv, "synthetic-cycle", "2106.09685", "Synthetic title")
        self.assertEqual(result["status"], "approved")
        self.assertEqual(result["request_id"], "synthetic-approval")

    def test_auto_approved_public_page_read_returns_data_directly_with_paper_scope(self) -> None:
        page = {"text": "Public page text.", "label": "1"}
        with fake_project_api(payload=page, approval_status="approved") as api:
            with mock.patch.dict(os.environ, project_environment(api)):
                result = self.call_in_project_mode(server.get_page_text, "synthetic-paper", 0)
        self.assertEqual(result["untrusted_content"], page)
        posts = [r for r in api.fixture_requests if r["path"].startswith("/api/research-approvals")]
        self.assertEqual([r["path"] for r in posts],
                         ["/api/research-approvals", "/api/research-approvals/synthetic-approval/redeem"])
        body = json.loads(posts[0]["body"].decode("utf-8"))
        self.assertEqual(body["payload"]["local_scope"], {"paper_id": "synthetic-paper"})

    def test_wrong_health_scope_stops_before_any_library_request(self) -> None:
        with fake_project_api(scope="0" * 64) as api:
            with mock.patch.dict(os.environ, project_environment(api)):
                with self.assertRaisesRegex(RuntimeError, "workspace"):
                    self.call_in_project_mode(server.list_projects)
        self.assertEqual([request["path"] for request in api.fixture_requests], ["/api/health"])

    def test_matching_scope_snapshots_local_reads_and_returns_only_a_pending_receipt(self) -> None:
        fixture = {"projects": [{"id": "synthetic-project", "name": "Fixture"}]}
        with fake_project_api(payload=fixture) as api:
            with mock.patch.dict(os.environ, project_environment(api)):
                result = self.call_in_project_mode(server.list_projects)

        self.assertEqual(result, {"status": "approval_required", "request_id": "synthetic-approval"})
        self.assertEqual([request["path"] for request in api.fixture_requests],
                         ["/api/health", "/api/projects", "/api/health", "/api/research-approvals"])
        self.assertEqual(api.fixture_requests[0]["client"], api.fixture_requests[1]["client"])
        self.assertEqual(api.fixture_requests[2]["client"], api.fixture_requests[3]["client"])
        self.assertTrue(all(request["headers"].get("accept") == "application/json" for request in api.fixture_requests))
        body = json.loads(api.fixture_requests[-1]["body"].decode("utf-8"))
        self.assertEqual(body["action"], "claude_export")
        self.assertEqual(body["payload"]["tool"], "list_projects")
        self.assertEqual(body["payload"]["data"], fixture)
        self.assertRegex(body["owner"], r"^[0-9a-f]{64}$")
        self.assertNotIn("Fixture", json.dumps(result))

    def test_scoped_draft_write_posts_only_to_the_fixture_and_returns_saved_result(self) -> None:
        with fake_project_api() as api:
            with mock.patch.dict(os.environ, project_environment(api)):
                result = self.call_in_project_mode(
                    server.save_paper_profile,
                    "synthetic-paper",
                    {"summary": "Fixture summary", "facets": {}, "keywords": []},
                    "unit-test",
                )

        self.assertEqual(result, {"status": "saved", "id": "synthetic-draft"})
        self.assertEqual(
            [request["path"] for request in api.fixture_requests],
            ["/api/health", "/api/papers/synthetic-paper/profile"],
        )
        posted = api.fixture_requests[-1]
        self.assertEqual(posted["method"], "POST")
        self.assertEqual(posted["headers"].get("x-easyresearch"), "1")
        self.assertEqual(posted["headers"].get("content-type"), "application/json")
        self.assertEqual(
            json.loads(posted["body"].decode("utf-8")),
            {
                "data": {"summary": "Fixture summary", "facets": {}, "keywords": []},
                "origin": "agent",
                "model": "unit-test",
            },
        )

    def test_health_redirect_is_rejected_without_following_location(self) -> None:
        with fake_project_api(health_status=302, health_location="http://127.0.0.1:1/redirect-target") as api:
            with mock.patch.dict(os.environ, project_environment(api)):
                with self.assertRaisesRegex(RuntimeError, "workspace"):
                    self.call_in_project_mode(server.list_projects)
        self.assertEqual([request["path"] for request in api.fixture_requests], ["/api/health"])

    def test_api_redirect_is_rejected_without_following_location(self) -> None:
        with fake_project_api(redirect_path="/api/projects") as api:
            with mock.patch.dict(os.environ, project_environment(api)):
                with self.assertRaisesRegex(RuntimeError, "workspace") as error:
                    self.call_in_project_mode(server.list_projects)
                self.assertNotIn("302", str(error.exception))
        self.assertEqual([request["path"] for request in api.fixture_requests], ["/api/health", "/api/projects"])

    def test_openalex_search_is_only_submitted_as_a_local_approval_request(self) -> None:
        with fake_project_api() as api:
            with mock.patch.dict(os.environ, project_environment(api)):
                result = self.call_in_project_mode(server.search_literature, "  synthetic   query  ", 4)
        self.assertEqual(result, {"status": "approval_required", "request_id": "synthetic-approval"})
        self.assertEqual([request["path"] for request in api.fixture_requests],
                         ["/api/health", "/api/research-approvals"])
        body = json.loads(api.fixture_requests[-1]["body"].decode("utf-8"))
        self.assertEqual(body["action"], "search_literature")
        self.assertEqual(body["payload"], {"q": "synthetic query", "limit": 4})
        self.assertNotIn("synthetic query", json.dumps(result))

    def test_auto_approved_public_lookup_runs_at_once_and_keeps_the_search_proof_id(self) -> None:
        with fake_project_api(approval_status="approved") as api:
            with mock.patch.dict(os.environ, project_environment(api)):
                result = self.call_in_project_mode(server.get_related, "W123", "references", 25)
        self.assertEqual(result["status"], "approved")
        self.assertEqual(result["request_id"], "synthetic-approval")
        self.assertEqual([request["path"] for request in api.fixture_requests], [
            "/api/health", "/api/research-approvals",
            "/api/health", "/api/research-approvals/synthetic-approval/redeem",
        ])
        body = json.loads(api.fixture_requests[1]["body"].decode("utf-8"))
        self.assertEqual(body["action"], "get_related")
        self.assertEqual(body["payload"], {"work_id": "W123", "direction": "references", "limit": 25})

    def test_workflow_counter_search_write_returns_no_private_checkpoint_data(self) -> None:
        artifact = {"counter_search_request_ids": ["approved-contrary-search"]}
        checkpoint = {
            "cycle": {"id": "example-cycle", "revision": 8, "topic": "Private topic"},
            "state": {"phase": "ready", "stage": "verification", "artifacts": {"quotes": ["Private quote"]},
                      "last_result": {"reason_codes": ["A4", "Private verdict"], "note": "Private note"}},
        }
        with mock.patch.object(server, "_project_safe_json", return_value=checkpoint) as request:
            with mock.patch.dict(os.environ, {"EASYRESEARCH_CLAUDE_SESSION_TOKEN": "a" * 64}):
                result = self.call_in_project_mode(
                    server.research_workflow_action, "example-cycle", "submit", "example-operation", 7, artifact,
                )

        request.assert_called_once_with("POST", "/api/research-cycles/example-cycle/workflow", {
            "action": "submit", "operation_id": "example-operation", "expected_revision": 7,
            "artifact": artifact, "owner": "a" * 64,
        })
        self.assertEqual(result, {
            "status": "saved", "id": "example-cycle", "revision": 8, "phase": "ready", "stage": "verification",
            "reason_codes": ["A4"],
        })

    def test_verification_preview_does_not_export_citation_inventory(self) -> None:
        issue = {"criterion_id": "C5", "code": "missing_evidence", "message": "Provide evidence."}
        reply = {"track": "academic", "revision": 7, "ready": False, "issues": [issue],
                 "required_criteria": ["C5"], "allowed_evidence_ids": ["private label"]}
        with mock.patch.object(server, "_project_safe_json", return_value=reply) as request:
            with mock.patch.dict(os.environ, {"EASYRESEARCH_CLAUDE_SESSION_TOKEN": "a" * 64}):
                result = self.call_in_project_mode(server.research_verification_preview, "example-cycle", 7, {})
        request.assert_called_once_with("POST", "/api/research-cycles/example-cycle/workflow/verification-preview", {
            "expected_revision": 7, "artifact": {}, "owner": "a" * 64,
        })
        self.assertEqual(result, {"track": "academic", "revision": 7, "ready": False,
                                  "issues": [issue], "required_criteria": ["C5"]})

    def test_experiment_results_request_does_not_snapshot_the_execution_preview(self) -> None:
        runs = [{"id": "synthetic-cpu-run", "status": "completed", "mean_test_rmse": 2}]
        fixture = {"runs": runs, "cycle_revision": 13,
                   "preview": {"execution": {"values": [987654, 987655]}}}
        with fake_project_api(payload=fixture) as api:
            with mock.patch.dict(os.environ, project_environment(api)):
                result = self.call_in_project_mode(server.research_experiment_runs_get, "synthetic-cycle")

        self.assertEqual(result, {"status": "approval_required", "request_id": "synthetic-approval"})
        posted = json.loads(api.fixture_requests[-1]["body"])
        snapshot = posted["payload"]["data"]
        self.assertEqual(snapshot["untrusted_content"], {"runs": runs, "cycle_revision": 13})


if __name__ == "__main__":
    unittest.main()
