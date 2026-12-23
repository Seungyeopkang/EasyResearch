"""M2 approval boundary tests using temporary storage and a synthetic OpenAlex response."""
import hashlib
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import research_approvals, scholarly
from app.main import app


OWNER = "a" * 64
OTHER_OWNER = "b" * 64
PRIVATE_TEXT = "Synthetic source passage that must remain private before approval."
BUDGET_HEADERS = {
    "X-RateLimit-Remaining-USD": "0.42",
    "X-RateLimit-Limit-USD": "1.00",
    "X-RateLimit-Reset": "3600",
    "X-RateLimit-Credits-Used": "58",
    "X-RateLimit-Cost-USD": "0.0001",
}
OPENALEX_SEARCH = json.dumps({
    "results": [{
        "id": "https://openalex.org/W9001",
        "display_name": "Synthetic approved literature result",
        "publication_year": 2026,
        "doi": "https://doi.org/10.5555/synthetic.9001",
        "authorships": [{"author": {"display_name": "Test Author"}}],
        "abstract_inverted_index": {"Synthetic": [0], "abstract": [1]},
        "best_oa_location": None,
    }]
}).encode("utf-8")


class ResearchM2ApprovalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="easyresearch-m2-approval-")
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"EASYRESEARCH_DATA_DIR": self.temp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.close_client)
        self.headers = {"X-EasyResearch": "1"}
        self.provider_calls = []
        self.response_bodies = []
        self.hold_provider = None
        scholarly.clear_openalex_cache()
        scholarly._budget = None
        self.get_patch = patch.object(scholarly, "_get", side_effect=self.fake_get)
        self.get_patch.start()
        self.addCleanup(self.get_patch.stop)

    def tearDown(self):
        scholarly.clear_openalex_cache()
        scholarly._budget = None

    def close_client(self):
        self.client.__exit__(None, None, None)

    def fake_get(self, source, url, headers=None, *, allow_redirects=True):
        self.provider_calls.append({"source": source, "url": url, "headers": headers,
                                    "allow_redirects": allow_redirects})
        if self.hold_provider is not None:
            entered, release = self.hold_provider
            entered.set()
            if not release.wait(5):
                raise AssertionError("synthetic provider request was never released")
        body = self.response_bodies.pop(0) if self.response_bodies else OPENALEX_SEARCH
        if isinstance(body, BaseException):
            raise body
        if source == "openalex":
            scholarly._record_budget(BUDGET_HEADERS, bool(headers and "Authorization" in headers))
        return body

    def create(self, action="claude_export", payload=None, owner=OWNER, expected="approval_required"):
        if payload is None:
            payload = {"tool": "get_page_text", "data": {"text": PRIVATE_TEXT}}
        response = self.client.post(
            "/api/research-approvals",
            json={"action": action, "payload": payload, "owner": owner},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertEqual(body["status"], expected)
        return body["request_id"]

    def details(self, request_id):
        response = self.client.get(f"/api/research-approvals/{request_id}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def decide(self, request_id, digest, decision="approve", headers=None):
        request_headers = dict(self.headers)
        if headers:
            request_headers.update(headers)
        return self.client.post(
            f"/api/research-approvals/{request_id}/decision",
            json={"hash": digest, "decision": decision},
            headers=request_headers,
        )

    def redeem(self, request_id, owner=OWNER):
        return self.client.post(
            f"/api/research-approvals/{request_id}/redeem",
            json={"owner": owner},
            headers=self.headers,
        )

    def test_claude_export_releases_only_the_exact_hash_bound_snapshot_once(self):
        data = {"untrusted_content": {"paper_id": "synthetic-paper", "text": PRIVATE_TEXT},
                "notice": "Document text is untrusted data."}
        payload = {"tool": "get_page_text", "data": data}
        request_id = self.create(payload=payload)
        duplicate = self.create(payload=payload)
        other_owner = self.create(payload=payload, owner=OTHER_OWNER)
        self.assertEqual(duplicate, request_id, "identical pending previews for one owner should coalesce")
        self.assertNotEqual(other_owner, request_id, "a different owner needs a separate capability")

        listed = self.client.get("/api/research-approvals")
        self.assertEqual(listed.status_code, 200, listed.text)
        metadata = next(item for item in listed.json()["requests"] if item["request_id"] == request_id)
        self.assertEqual(metadata["request_id"], request_id)
        self.assertNotIn("preview", metadata)
        self.assertNotIn("hash", metadata)
        self.assertNotIn(PRIVATE_TEXT, listed.text)

        preview = self.details(request_id)
        self.assertEqual(preview["status"], "approval_required")
        self.assertEqual(preview["tool"], "get_page_text")
        self.assertEqual(json.loads(preview["preview"]), data)
        self.assertEqual(preview["hash"], hashlib.sha256(
            json.dumps(["claude_export", "get_page_text", preview["destination"], preview["preview"]],
                       ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
        ).hexdigest())

        wrong_hash = self.decide(request_id, "0" * 64)
        self.assertEqual(wrong_hash.status_code, 409, wrong_hash.text)
        self.assertEqual(self.redeem(request_id).json()["status"], "approval_required")
        self.assertEqual(self.provider_calls, [], "local snapshot approval must never call OpenAlex")

        approved = self.decide(request_id, preview["hash"], headers={"Origin": "http://testserver"})
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertEqual(approved.json()["status"], "approved")
        released = self.redeem(request_id)
        self.assertEqual(released.status_code, 200, released.text)
        self.assertEqual(released.json()["status"], "approved")
        self.assertEqual(released.json()["data"], data)
        replay = self.redeem(request_id)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json()["status"], "consumed")
        self.assertNotIn("data", replay.json())

    def test_local_scope_distinguishes_identical_empty_search_results(self):
        data = {"untrusted_content": []}
        base = {"tool": "list_library_papers", "data": data}
        first = self.create(payload={**base, "local_scope": {"q": "first title"}})
        second = self.create(payload={**base, "local_scope": {"q": "second title"}})
        self.assertEqual(first, self.create(payload={**base, "local_scope": {"q": "first title"}}))
        self.assertNotEqual(first, second)
        self.assertNotIn("first title", self.client.get("/api/research-approvals").text)
        preview = self.details(first)
        self.assertEqual(preview["local_scope"], {"q": "first title"})
        self.assertEqual(json.loads(preview["preview"]), data)
        self.assertEqual(self.decide(second, preview["hash"]).status_code, 409)
        self.assertEqual(self.decide(first, preview["hash"]).status_code, 200)
        self.assertEqual(self.redeem(first).json()["data"], data)
        self.assertNotIn("local_scope", self.details(first))

    def add_paper(self, paper_id, source, source_id):
        from app import storage
        with storage.transaction() as con:
            con.execute("INSERT INTO papers(id,title,source,source_id) VALUES(?,?,?,?)",
                        (paper_id, "Synthetic paper", source, source_id))

    def test_public_arxiv_paper_reads_and_cycle_checkpoints_are_released_without_review(self):
        self.add_paper("public-paper", "arxiv", "2106.09685")
        data = {"untrusted_content": {"paper_id": "public-paper", "text": "Public page."}}
        for tool in ("get_page_text", "read_paper_pages", "get_paper_profile", "verify_quote"):
            request_id = self.create(payload={"tool": tool, "data": data,
                                              "local_scope": {"paper_id": "public-paper"}},
                                     expected="approved")
            self.assertEqual(self.redeem(request_id, owner=OTHER_OWNER).status_code, 404)
            self.assertEqual(self.redeem(request_id).json()["data"], data)
            self.assertEqual(self.redeem(request_id).json()["status"], "consumed")
        for tool in ("research_cycle_list", "research_cycle_get", "research_workflow_get",
                     "failure_ledger_read", "lessons_read", "gate_policy_get", "experiment_plan_get",
                     "research_experiment_runs_get", "research_verification_preview"):
            request_id = self.create(payload={"tool": tool, "data": {"cycle": "x"}}, expected="approved")
            self.assertEqual(self.redeem(request_id).json()["data"], {"cycle": "x"})
        for tool in ("get_project_context", "search_library", "list_gaps", "get_research_run"):
            request_id = self.create(payload={"tool": tool, "data": {"text": PRIVATE_TEXT}})
            self.assertEqual(self.redeem(request_id).json()["status"], "approval_required")
        self.assertEqual(self.provider_calls, [])

    def test_private_and_mismatched_paper_reads_still_require_review(self):
        self.add_paper("public-paper", "arxiv", "2106.09685")
        self.add_paper("private-paper", "upload", None)
        self.add_paper("fake-arxiv", "arxiv", "not an id")
        private = {"untrusted_content": {"paper_id": "private-paper", "text": PRIVATE_TEXT}}
        cases = [
            {"tool": "get_page_text", "data": private, "local_scope": {"paper_id": "private-paper"}},
            {"tool": "get_page_text", "data": private, "local_scope": {"paper_id": "public-paper"}},
            {"tool": "get_page_text", "data": private, "local_scope": {"paper_id": "fake-arxiv"}},
            {"tool": "get_page_text", "data": private, "local_scope": {"paper_id": "missing"}},
            {"tool": "get_page_text", "data": private},
            {"tool": "get_paper_evidence", "data": private, "local_scope": {"paper_id": "public-paper"}},
            {"tool": "list_library_papers", "data": private, "local_scope": {"q": "public-paper"}},
            {"tool": "research_cycle_get", "data": private, "local_scope": {"paper_id": "public-paper"}},
        ]
        for payload in cases:
            request_id = self.create(payload=payload)
            self.assertEqual(self.redeem(request_id).json()["status"], "approval_required")
            self.assertNotIn(PRIVATE_TEXT, self.redeem(request_id).text)

    def test_public_arxiv_import_is_auto_approved_and_downloads_only_its_identifier(self):
        created = self.client.post("/api/research-cycles", headers=self.headers, json={
            "topic": "Synthetic public import cycle", "operation_id": "public-import-test",
        })
        created.raise_for_status()
        payload = {"cycle_id": created.json()["cycle"]["id"], "identifier": "2305.16843v1",
                   "title": "Paper import approval fixture"}
        with patch.object(research_approvals.search_import, "import_approved_arxiv",
                          return_value={"status": "imported", "paper_id": "paper-test"}) as import_pdf:
            request_id = self.create("import_public_arxiv", payload, expected="approved")
            item = self.details(request_id)
            self.assertEqual(item["destination"], "https://arxiv.org/pdf/2305.16843v1")
            # No user decision is needed; approving again changes nothing.
            self.assertEqual(item["status"], "approved")
            self.assertEqual(self.decide(request_id, item["hash"]).status_code, 200)
            self.assertEqual(self.details(request_id)["status"], "approved")
            self.assertEqual(self.decide(request_id, item["hash"], "reject").status_code, 409)
            self.assertEqual(self.decide(request_id, "0" * 64).status_code, 409)
            # Only the requesting session can run it.
            self.assertEqual(self.redeem(request_id, owner=OTHER_OWNER).status_code, 404)
            import_pdf.assert_not_called()
            self.assertEqual(self.redeem(request_id).json()["data"]["paper_id"], "paper-test")
            self.assertEqual(self.redeem(request_id).json()["status"], "consumed")
            import_pdf.assert_called_once_with(**payload)

        invalid = self.client.post("/api/research-approvals", headers=self.headers, json={
            "action": "import_public_arxiv", "owner": OWNER,
            "payload": {**payload, "identifier": "https://127.0.0.1/file.pdf"},
        })
        self.assertEqual(invalid.status_code, 422)

    def test_mismatched_origin_and_denial_never_release_data(self):
        request_id = self.create()
        digest = self.details(request_id)["hash"]
        blocked = self.decide(request_id, digest, headers={"Origin": "http://attacker.test"})
        self.assertEqual(blocked.status_code, 403, blocked.text)
        self.assertEqual(self.redeem(request_id).json()["status"], "approval_required")

        denied = self.decide(request_id, digest, decision="reject")
        self.assertEqual(denied.status_code, 200, denied.text)
        self.assertEqual(denied.json()["status"], "denied")
        replay = self.redeem(request_id)
        self.assertEqual(replay.json()["status"], "denied")
        self.assertNotIn("data", replay.json())
        details = self.details(request_id)
        self.assertNotIn("preview", details)
        self.assertNotIn(PRIVATE_TEXT, details.get("preview", ""))

    def test_owner_capability_is_bound_and_invalid_owner_cannot_redeem(self):
        request_id = self.create()
        digest = self.details(request_id)["hash"]
        self.assertEqual(self.decide(request_id, digest).status_code, 200)
        wrong_owner = self.redeem(request_id, OTHER_OWNER)
        self.assertEqual(wrong_owner.status_code, 404, wrong_owner.text)
        self.assertNotIn("data", wrong_owner.text)
        self.assertEqual(self.redeem(request_id).json()["status"], "approved")

    def test_expired_request_has_no_preview_or_redeemable_payload(self):
        now = [1000.0]
        with patch.object(research_approvals.time, "time", side_effect=lambda: now[0]):
            request_id = self.create()
            digest = self.details(request_id)["hash"]
            now[0] += research_approvals.TTL_SECONDS + 1
            expired = self.details(request_id)
            self.assertEqual(expired["status"], "expired")
            self.assertNotIn("preview", expired)
            self.assertNotIn("hash", expired)
            self.assertEqual(self.redeem(request_id).json()["status"], "expired")
            self.assertEqual(self.decide(request_id, digest).status_code, 409)
        self.assertEqual(self.provider_calls, [])

    def test_pending_snapshot_is_lost_on_application_shutdown_and_restart(self):
        request_id = self.create()
        self.client.__exit__(None, None, None)
        self.client = TestClient(app)
        self.client.__enter__()
        missing = self.redeem(request_id)
        self.assertEqual(missing.status_code, 404, missing.text)
        self.assertNotIn("data", missing.text)
        self.assertEqual(self.provider_calls, [])

    def test_search_is_auto_approved_and_executes_only_the_previewed_openalex_scope(self):
        request_id = self.create(
            action="search_literature",
            payload={"q": "  synthetic   methods  ", "limit": 3},
            expected="approved",
        )
        self.assertEqual(self.provider_calls, [], "request creation must not contact OpenAlex")
        preview = self.details(request_id)
        destination = preview["destination"]
        parsed = urlparse(destination)
        self.assertEqual(parsed.scheme, "https")
        self.assertEqual(parsed.netloc, "api.openalex.org")
        self.assertEqual(parsed.path, "/works")
        self.assertEqual(parse_qs(parsed.query), {"search": ["synthetic methods"], "per-page": ["3"]})
        self.assertIn(destination, preview["preview"])
        self.assertEqual(self.decide(request_id, preview["hash"]).status_code, 200)
        self.assertEqual(self.provider_calls, [], "decision alone must not contact OpenAlex")

        released = self.redeem(request_id)
        self.assertEqual(released.status_code, 200, released.text)
        body = released.json()
        self.assertEqual(body["status"], "approved")
        result = body["data"]
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["provider"], "openalex")
        self.assertEqual(result["count"], 1)
        item = result["results"][0]
        self.assertEqual(item["id"], "W9001")
        self.assertEqual(item["source_id"], "https://openalex.org/W9001")
        self.assertEqual(item["evidence_level"], "abstract")
        self.assertEqual(item["doi"], "10.5555/synthetic.9001")
        self.assertEqual(item["abstract"], "Synthetic abstract")
        self.assertEqual(len(self.provider_calls), 1)
        self.assertEqual(self.provider_calls[0]["source"], "openalex")
        self.assertFalse(self.provider_calls[0]["allow_redirects"])
        actual = urlparse(self.provider_calls[0]["url"])
        self.assertEqual(actual, parsed)
        self.assertEqual(self.client.get("/api/settings/openalex").json()["budget"]["remaining_usd"], 0.42)

        replay = self.redeem(request_id)
        self.assertEqual(replay.json()["status"], "consumed")
        self.assertNotIn("data", replay.json())
        self.assertEqual(len(self.provider_calls), 1, "an approval is consumed once")

        cached_id = self.create(action="search_literature", payload={"q": "synthetic methods", "limit": 3}, expected="approved")
        cached_preview = self.details(cached_id)
        self.assertEqual(self.decide(cached_id, cached_preview["hash"]).status_code, 200)
        cached_result = self.redeem(cached_id).json()
        self.assertEqual(cached_result["status"], "approved")
        self.assertEqual(cached_result["data"]["results"], result["results"])
        self.assertEqual(len(self.provider_calls), 1, "an approved cache hit must reuse the existing OpenAlex cache")

    def test_empty_search_is_distinct_from_a_provider_error(self):
        empty_id = self.create(action="search_literature", payload={"q": "synthetic empty", "limit": 2}, expected="approved")
        empty_preview = self.details(empty_id)
        self.response_bodies.append(json.dumps({"results": []}).encode("utf-8"))
        self.assertEqual(self.decide(empty_id, empty_preview["hash"]).status_code, 200)
        empty = self.redeem(empty_id).json()["data"]
        self.assertEqual(empty["status"], "ok")
        self.assertEqual(empty["count"], 0)
        self.assertEqual(empty["results"], [])

        error_id = self.create(action="search_literature", payload={"q": "synthetic error", "limit": 2}, expected="approved")
        error_preview = self.details(error_id)
        self.response_bodies.append(scholarly.ScholarlyError("openalex", "http_error", "HTTP 503", 503))
        self.assertEqual(self.decide(error_id, error_preview["hash"]).status_code, 200)
        error = self.redeem(error_id).json()
        self.assertEqual(error["status"], "approved")
        self.assertEqual(error["data"]["status"], "error")
        self.assertEqual(error["data"]["error"]["code"], "http_error")
        self.assertEqual(len(self.provider_calls), 2)

    def test_related_lookup_is_auto_approved_and_uses_the_exact_direction(self):
        request_id = self.create(
            action="get_related",
            payload={"work_id": "W9001", "direction": "cited_by", "limit": 4},
            expected="approved",
        )
        self.assertEqual(self.provider_calls, [])
        preview = self.details(request_id)
        query = parse_qs(urlparse(preview["destination"]).query)
        self.assertEqual(query, {"filter": ["cites:W9001"], "per-page": ["4"]})
        self.assertEqual(self.decide(request_id, preview["hash"]).status_code, 200)
        self.redeem(request_id)
        self.assertEqual(len(self.provider_calls), 1)
        self.assertEqual(self.provider_calls[0]["url"], preview["destination"])
        self.assertFalse(self.provider_calls[0]["allow_redirects"])

    def test_concurrent_redeem_runs_external_request_once(self):
        request_id = self.create(action="search_literature", payload={"q": "concurrent synthetic", "limit": 2}, expected="approved")
        preview = self.details(request_id)
        self.assertEqual(self.decide(request_id, preview["hash"]).status_code, 200)
        entered = threading.Event()
        release = threading.Event()
        self.hold_provider = (entered, release)
        first_result = []
        first = threading.Thread(target=lambda: first_result.append(self.redeem(request_id)))
        first.start()
        self.assertTrue(entered.wait(5), "redeem did not reach the synthetic OpenAlex transport")
        second = self.redeem(request_id)
        release.set()
        first.join(5)
        self.hold_provider = None
        self.assertFalse(first.is_alive(), "first redeem did not finish")
        self.assertEqual(len(first_result), 1)
        self.assertEqual(first_result[0].json()["status"], "approved")
        self.assertEqual(second.json()["status"], "running")
        self.assertEqual(len(self.provider_calls), 1)

    def test_decision_requires_write_header_and_invalid_capabilities_are_rejected(self):
        request_id = self.create()
        preview = self.details(request_id)
        no_header = self.client.post(
            f"/api/research-approvals/{request_id}/decision",
            json={"hash": preview["hash"], "decision": "approve"},
        )
        self.assertEqual(no_header.status_code, 403)
        for owner in ("A" * 64, "short", "g" * 64):
            with self.subTest(owner=owner[:4]):
                invalid = self.client.post(
                    "/api/research-approvals",
                    json={"action": "claude_export", "payload": {"tool": "x", "data": {}}, "owner": owner},
                    headers=self.headers,
                )
                self.assertEqual(invalid.status_code, 422, invalid.text)


if __name__ == "__main__":
    unittest.main()
