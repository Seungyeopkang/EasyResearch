"""M3 black-box workflow, gate, evidence, resume, and boundary contracts.

These cases use a temporary library, a mocked OpenAlex provider, and synthetic
PDF page text. They exercise the public API and existing M2 approval paths.
"""
import hashlib
import hmac
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import scholarly, storage
from app.main import app


HEADERS = {"X-EasyResearch": "1"}
OWNER = "c" * 64
PLAN = {
    "hypothesis": "A synthetic intervention improves measured precision.",
    "baseline": "Compare against the unchanged synthetic baseline.",
    "metrics": ["precision"],
    "data": "Use the fixed synthetic two-page fixture.",
    "expected_results": "Precision improves by at least five percentage points.",
    "failure_criteria": "Reject if the measured improvement is below five points.",
}
INITIAL_SEARCHES = (
    ("synthetic intervention query alpha", "W901"),
    ("synthetic intervention query beta", "W902"),
    ("synthetic intervention query gamma", "W903"),
)
PLANNING_ARTIFACT = {"queries": [query for query, _ in INITIAL_SEARCHES]}


class ResearchM3WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="easyresearch-m3-workflow-")
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"EASYRESEARCH_DATA_DIR": self.temp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.close_client)
        self.provider_calls = []
        self.provider_responses = []
        self.initial_work_ids = []
        self.initial_search_request_ids = []
        scholarly.clear_openalex_cache()
        scholarly._budget = None
        self.get_patch = patch.object(scholarly, "_get", side_effect=self.fake_get)
        self.get_patch.start()
        self.addCleanup(self.get_patch.stop)
        self.paper_id, self.pdf_path, self.pdf_hash = self.make_synthetic_paper()

    def tearDown(self):
        scholarly.clear_openalex_cache()
        scholarly._budget = None

    def close_client(self):
        self.client.__exit__(None, None, None)

    def restart_server(self):
        self.client.__exit__(None, None, None)
        self.client = TestClient(app)
        self.client.__enter__()

    def fake_get(self, source, url, headers=None, *, allow_redirects=True):
        self.provider_calls.append({"source": source, "url": url,
                                    "allow_redirects": allow_redirects})
        body = self.provider_responses.pop(0) if self.provider_responses else self.openalex_result("W990")
        if isinstance(body, BaseException):
            raise body
        return body

    @staticmethod
    def openalex_result(work_id):
        return json.dumps({"results": [{
            "id": f"https://openalex.org/{work_id}",
            "display_name": f"Synthetic result {work_id}",
            "publication_year": 2025,
            "doi": None,
            "authorships": [],
            "abstract_inverted_index": {"Synthetic": [0], "abstract": [1], "result": [2]},
            "best_oa_location": None,
        }]}).encode("utf-8")

    def queue_search_result(self, work_id):
        self.provider_responses.append(self.openalex_result(work_id))

    def make_synthetic_paper(self):
        pdf_data = b"%PDF-1.4\nsynthetic M3 source; immutable fixture\n%%EOF\n"
        sha, size, key = storage.store_stream(io.BytesIO(pdf_data))
        paper_id = "synthetic-paper-m3"
        page_texts = [
            ("iv", "The synthetic intervention improves measured precision by five points."),
            ("17", "A second physical page contains a distinct synthetic result."),
        ]
        with storage.transaction() as con:
            con.execute("INSERT INTO files(id,sha256,size,storage_key) VALUES(?,?,?,?)",
                        ("synthetic-file-m3", sha, size, key))
            con.execute("INSERT INTO papers(id,file_id,title,page_count) VALUES(?,?,?,?)",
                        (paper_id, "synthetic-file-m3", "Synthetic M3 citation fixture", len(page_texts)))
            con.executemany("INSERT INTO pages(paper_id,page_index,label,text,status) VALUES(?,?,?,?,?)",
                            [(paper_id, index, label, text, "done")
                             for index, (label, text) in enumerate(page_texts)])
            con.execute("INSERT INTO evidence(id,paper_id,page_index,quote,note,status) VALUES(?,?,?,?,?,?)",
                        ("synthetic-evidence-m3", paper_id, 0,
                         "The synthetic intervention improves measured precision", "preserve M3 note", "verified"))
            con.execute("INSERT INTO evidence_provenance(evidence_id,capture_method,original_checked,file_sha256) "
                        "VALUES(?,?,?,?)",
                        ("synthetic-evidence-m3", "synthetic_original", 1, sha))
        path = storage.file_path(key)
        self.assertEqual(path.read_bytes(), pdf_data)
        return paper_id, path, sha

    def source_snapshot(self):
        with storage.transaction() as con:
            file_row = tuple(con.execute("SELECT * FROM files WHERE id=?", ("synthetic-file-m3",)).fetchone())
            paper_row = tuple(con.execute("SELECT * FROM papers WHERE id=?", (self.paper_id,)).fetchone())
            pages = [tuple(row) for row in con.execute(
                "SELECT * FROM pages WHERE paper_id=? ORDER BY page_index", (self.paper_id,))]
            evidence = [tuple(row) for row in con.execute(
                "SELECT * FROM evidence WHERE id=?", ("synthetic-evidence-m3",))]
            provenance = [tuple(row) for row in con.execute(
                "SELECT * FROM evidence_provenance WHERE evidence_id=?", ("synthetic-evidence-m3",))]
        return file_row, paper_row, pages, evidence, provenance

    def create_cycle(self, operation_id="m3-cycle-create", topic="Synthetic M3 workflow"):
        response = self.client.post("/api/research-cycles", json={
            "topic": topic, "operation_id": operation_id,
        }, headers=HEADERS)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["cycle"]["id"]

    def set_policy(self, mode, overrides=None):
        current = self.client.get("/api/research-gate-policy")
        self.assertEqual(current.status_code, 200, current.text)
        response = self.client.put("/api/research-gate-policy", json={
            "mode": mode,
            "overrides": overrides or {},
            "expected_revision": current.json()["revision"],
        }, headers=HEADERS)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def workflow(self, cycle_id):
        response = self.client.get(f"/api/research-cycles/{cycle_id}/workflow")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["state"]

    def act(self, cycle_id, action, operation_id, *, revision=None, artifact=None):
        if revision is None:
            revision = self.workflow(cycle_id)["revision"]
        body = {
            "action": action,
            "operation_id": operation_id,
            "expected_revision": revision,
            "owner": OWNER,
        }
        if artifact is not None:
            body["artifact"] = artifact
        return self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json=body, headers=HEADERS)

    def submit(self, cycle_id, operation_id, artifact, *, revision=None):
        if revision is None:
            revision = self.workflow(cycle_id)["revision"]
        if (artifact.get("verdict") == "pass" and artifact.get("verifier_run_id")
                and "verifier_receipt" not in artifact):
            artifact = self.with_verifier_receipt(cycle_id, revision, artifact)
        return self.act(cycle_id, "submit", operation_id, revision=revision, artifact=artifact)

    @staticmethod
    def with_verifier_receipt(cycle_id, revision, artifact):
        run_id = artifact["verifier_run_id"]
        content = json.dumps(["easyresearch-verifier-v1", cycle_id, revision, run_id],
                             ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        receipt = hmac.new(OWNER.encode("ascii"), content, hashlib.sha256).hexdigest()
        return {**artifact, "verifier_receipt": receipt}

    def decide(self, cycle_id, state, decision, operation_id, *, digest=None, revision=None):
        body = {
            "operation_id": operation_id,
            "expected_revision": state["revision"] if revision is None else revision,
            "hash": digest if digest is not None else state["pending"]["hash"],
            "decision": decision,
        }
        return self.client.post(f"/api/research-cycles/{cycle_id}/workflow/decision",
                                json=body, headers=HEADERS)

    def review(self, cycle_id, decision, operation_id, note, *, revision=None):
        if revision is None:
            revision = self.workflow(cycle_id)["revision"]
        return self.client.post(f"/api/research-cycles/{cycle_id}/workflow/review", json={
            "operation_id": operation_id,
            "expected_revision": revision,
            "decision": decision,
            "note": note,
        }, headers=HEADERS)

    def start(self, cycle_id, operation_id="m3-start"):
        response = self.act(cycle_id, "start", operation_id, revision=0)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["state"]

    def commit_stage(self, cycle_id, operation_id, artifact):
        """Submit an artifact and approve a policy gate when one is required."""
        response = self.submit(cycle_id, operation_id, artifact)
        self.assertEqual(response.status_code, 200, response.text)
        state = response.json()["state"]
        if state["phase"] == "awaiting_approval":
            decision = self.decide(cycle_id, state, "approve", operation_id + "-approve")
            self.assertEqual(decision.status_code, 200, decision.text)
            state = decision.json()["state"]
        return state

    def start_at_search(self, cycle_id):
        self.start(cycle_id)
        state = self.commit_stage(cycle_id, "m3-plan", PLANNING_ARTIFACT)
        self.assertEqual(state["stage"], "literature_search")
        return state

    def approved_search(self, query, work_id):
        scholarly.clear_openalex_cache()
        calls_before = len(self.provider_calls)
        self.queue_search_result(work_id)
        requested = self.client.post("/api/research-approvals", json={
            "action": "search_literature", "payload": {"q": query, "limit": 1}, "owner": OWNER,
        }, headers=HEADERS)
        self.assertEqual(requested.status_code, 201, requested.text)
        self.assertEqual(len(self.provider_calls), calls_before,
                         "OpenAlex must not run before the exact request is approved and redeemed")
        request_id = requested.json()["request_id"]
        preview = self.client.get(f"/api/research-approvals/{request_id}")
        self.assertEqual(preview.status_code, 200, preview.text)
        approved = self.client.post(f"/api/research-approvals/{request_id}/decision", json={
            "hash": preview.json()["hash"], "decision": "approve",
        }, headers=HEADERS)
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertEqual(len(self.provider_calls), calls_before,
                         "approving a preview alone must not execute the external search")
        redeemed = self.client.post(f"/api/research-approvals/{request_id}/redeem",
                                    json={"owner": OWNER}, headers=HEADERS)
        self.assertEqual(redeemed.status_code, 200, redeemed.text)
        self.assertEqual(redeemed.json()["data"]["status"], "ok")
        self.assertEqual(len(self.provider_calls), calls_before + 1)
        return request_id

    def valid_search_artifact(self):
        searches = INITIAL_SEARCHES
        request_ids = [self.approved_search(query, work_id) for query, work_id in searches]
        self.initial_work_ids = [work_id for _, work_id in searches]
        self.initial_search_request_ids = list(request_ids)
        return {"request_ids": request_ids, "owner": OWNER}

    def passing_verification_artifact(self, hypothesis, evaluation_id="synthetic-evaluation-m3",
                                      verifier_run_id=None):
        counter_query = "synthetic contradictory counter search " + evaluation_id
        counter_search_id = self.approved_search(counter_query, "W904")
        criteria = []
        for criterion_id in ("C1", "C2", "C3", "C5", "C6"):
            criteria.append({"id": criterion_id, "verdict": "pass",
                             "evidence_ids": ["synthetic-citation-m3"]})
        criteria.append({"id": "C4", "verdict": "pass",
                         "evidence_ids": list(self.initial_work_ids)})
        criteria.append({"id": "C7", "verdict": "pass", "evidence_ids": ["W904"]})
        nearest = [
            {"work_id": work_id, "difference": f"Synthetic distinction for {work_id}."}
            for work_id in self.initial_work_ids
        ]
        return {
            "evaluation_id": evaluation_id,
            "verifier_run_id": verifier_run_id or f"synthetic-verifier-run-{evaluation_id}",
            "hypothesis_id": hypothesis["hypothesis_id"],
            "verdict": "pass",
            "threshold": hypothesis["threshold"],
            "criteria": criteria,
            "nearest_prior_works": nearest,
            "counter_search_queries": [counter_query],
            "counter_search_request_ids": [counter_search_id],
        }

    def rejecting_verification_artifact(self, hypothesis, evaluation_id, reason_code):
        return {
            "evaluation_id": evaluation_id,
            "hypothesis_id": hypothesis["hypothesis_id"],
            "verdict": "reject",
            "reason_code": reason_code,
            "note": "Synthetic verifier rejection with a complete evidence rubric.",
            "threshold": hypothesis["threshold"],
        }

    def valid_citation_artifact(self):
        return {"citations": [{
            "id": "synthetic-citation-m3",
            "paper_id": self.paper_id,
            "page": 1,
            "quote": "The synthetic intervention improves measured precision by five points",
        }]}

    def reach_verification(self, cycle_id):
        self.start_at_search(cycle_id)
        searched = self.commit_stage(cycle_id, "m3-search", self.valid_search_artifact())
        self.assertEqual(searched["stage"], "close_reading")
        read = self.commit_stage(cycle_id, "m3-reading", self.valid_citation_artifact())
        self.assertEqual(read["stage"], "hypothesis")
        hypothesis = {
            "hypothesis_id": "synthetic-hypothesis-m3",
            "claim": PLAN["hypothesis"],
            "evidence_ids": ["synthetic-citation-m3"],
            "metric": "precision",
            "threshold": 0.05,
        }
        state = self.commit_stage(cycle_id, "m3-hypothesis", hypothesis)
        self.assertEqual(state["stage"], "verification")
        return state, hypothesis

    def create_reviewable_cycle_with_retry_budget(self, prefix="m3-manual-review"):
        """Reach needs_review through a failed hypothesis after consuming retry budget."""
        self.set_policy("careful")
        cycle_id = self.create_cycle(operation_id=prefix + "-cycle")
        _, hypothesis = self.reach_verification(cycle_id)

        for index in range(2):
            rejected = self.submit(
                cycle_id, f"{prefix}-reject-{index}",
                self.rejecting_verification_artifact(
                    hypothesis, f"{prefix}-evaluation-{index}", f"{prefix}-reason-{index}"))
            self.assertEqual(rejected.status_code, 200, rejected.text)
            pending = rejected.json()["state"]
            self.assertEqual(pending["phase"], "awaiting_approval")
            rollback = self.decide(cycle_id, pending, "approve", f"{prefix}-approve-rollback-{index}")
            self.assertEqual(rollback.status_code, 200, rollback.text)
            self.assertEqual(rollback.json()["state"]["stage"], "hypothesis")
            drafted = self.commit_stage(cycle_id, f"{prefix}-redraft-{index}", hypothesis)
            self.assertEqual(drafted["stage"], "verification")

        capped = self.submit(
            cycle_id, f"{prefix}-reject-for-review",
            self.rejecting_verification_artifact(
                hypothesis, f"{prefix}-evaluation-for-review", f"{prefix}-reason-for-review"))
        self.assertEqual(capped.status_code, 200, capped.text)
        state = capped.json()["state"]
        self.assertEqual(state["phase"], "needs_review")
        self.assertEqual(state["retries"]["total"], 2)
        self.assertEqual(state["retries"]["by_hypothesis"][hypothesis["hypothesis_id"]], 2)
        return cycle_id, hypothesis, state

    def test_policy_snapshot_hash_revision_and_approval_rejection_gate_the_next_stage(self):
        initial = self.set_policy("careful", {"lesson_append": False})
        cycle_id = self.create_cycle()
        started = self.start(cycle_id)
        self.assertEqual(started["phase"], "ready")
        self.assertEqual(started["stage"], "planning")
        self.assertEqual(started["policy"]["revision"], initial["revision"])
        self.assertEqual(started["policy"]["overrides"], {"lesson_append": False})
        self.assertTrue(started["policy"]["effective"]["research_plan"])
        self.assertFalse(started["policy"]["effective"]["lesson_append"])

        pending_response = self.submit(cycle_id, "m3-plan-proposal", PLANNING_ARTIFACT)
        self.assertEqual(pending_response.status_code, 200, pending_response.text)
        pending = pending_response.json()["state"]
        self.assertEqual(pending["phase"], "awaiting_approval")
        self.assertEqual(pending["pending"]["kind"], "research_plan")
        self.assertRegex(pending["pending"]["hash"], r"^[0-9a-f]{64}$")
        self.assertEqual(pending["pending"]["next_stage"], "literature_search")

        newer_policy = self.set_policy("mostly_automatic")
        still_pending = self.workflow(cycle_id)
        self.assertEqual(still_pending["policy"]["revision"], initial["revision"])
        self.assertEqual(still_pending["policy"]["mode"], "careful")
        self.assertGreater(newer_policy["revision"], initial["revision"])

        blocked_next = self.submit(cycle_id, "m3-premature-search", {"request_ids": [], "owner": OWNER})
        self.assertEqual(blocked_next.status_code, 409, blocked_next.text)
        stale_decision = self.decide(cycle_id, pending, "approve", "m3-stale-approval",
                                     revision=pending["revision"] - 1)
        self.assertEqual(stale_decision.status_code, 409, stale_decision.text)
        wrong_hash = self.decide(cycle_id, pending, "approve", "m3-wrong-hash", digest="0" * 64)
        self.assertEqual(wrong_hash.status_code, 409, wrong_hash.text)
        self.assertEqual(self.workflow(cycle_id)["phase"], "awaiting_approval")

        rejected = self.decide(cycle_id, pending, "reject", "m3-plan-reject")
        self.assertEqual(rejected.status_code, 200, rejected.text)
        after_reject = rejected.json()["state"]
        self.assertEqual(after_reject["phase"], "ready")
        self.assertEqual(after_reject["stage"], "planning")
        self.assertIsNone(after_reject["pending"])

        resubmitted = self.submit(cycle_id, "m3-plan-resubmit", PLANNING_ARTIFACT)
        self.assertEqual(resubmitted.status_code, 200, resubmitted.text)
        approved = self.decide(cycle_id, resubmitted.json()["state"], "approve", "m3-plan-approve")
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertEqual(approved.json()["state"]["stage"], "literature_search")

    def test_restart_preserves_pending_approval_and_pause_then_resume_checkpoint(self):
        self.set_policy("careful")
        cycle_id = self.create_cycle()
        self.start(cycle_id)
        pending_response = self.submit(cycle_id, "m3-plan-before-restart", PLANNING_ARTIFACT)
        self.assertEqual(pending_response.status_code, 200, pending_response.text)
        pending = pending_response.json()["state"]
        self.assertEqual(pending["phase"], "awaiting_approval")

        paused_pending = self.act(cycle_id, "pause", "m3-pause-pending", revision=pending["revision"])
        self.assertEqual(paused_pending.status_code, 200, paused_pending.text)
        self.assertEqual(paused_pending.json()["state"]["pending"]["hash"], pending["pending"]["hash"])
        paused_again = self.act(cycle_id, "pause", "m3-pause-pending-again",
                                revision=paused_pending.json()["state"]["revision"])
        self.assertIn(paused_again.status_code, (200, 409), paused_again.text)
        paused_again_state = (paused_again.json()["state"] if paused_again.status_code == 200
                              else self.workflow(cycle_id))
        self.assertEqual(paused_again_state["phase"], "paused")
        self.assertEqual(paused_again_state["pending"]["hash"], pending["pending"]["hash"])

        self.restart_server()
        restored = self.workflow(cycle_id)
        self.assertEqual(restored["revision"], paused_again_state["revision"])
        self.assertEqual(restored["pending"]["hash"], pending["pending"]["hash"])
        self.assertEqual(restored["stage"], "planning")
        self.assertEqual(restored["phase"], "paused")
        resumed_pending = self.act(cycle_id, "resume", "m3-resume-pending",
                                   revision=restored["revision"])
        self.assertEqual(resumed_pending.status_code, 200, resumed_pending.text)
        self.assertEqual(resumed_pending.json()["state"]["phase"], "awaiting_approval")
        self.assertEqual(resumed_pending.json()["state"]["pending"]["hash"], pending["pending"]["hash"])
        approved = self.decide(cycle_id, resumed_pending.json()["state"], "approve", "m3-plan-after-restart")
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertEqual(approved.json()["state"]["stage"], "literature_search")

        paused = self.act(cycle_id, "pause", "m3-pause", revision=approved.json()["state"]["revision"])
        self.assertEqual(paused.status_code, 200, paused.text)
        pause_state = paused.json()["state"]
        self.assertEqual(pause_state["phase"], "paused")
        self.restart_server()
        persisted = self.workflow(cycle_id)
        self.assertEqual(persisted["phase"], "paused")
        self.assertEqual(persisted["stage"], "literature_search")
        resumed = self.act(cycle_id, "resume", "m3-resume", revision=persisted["revision"])
        self.assertEqual(resumed.status_code, 200, resumed.text)
        self.assertEqual(resumed.json()["state"]["phase"], "ready")
        self.assertEqual(resumed.json()["state"]["stage"], "literature_search")

        searched = self.submit(cycle_id, "m3-search-before-proof-restart", self.valid_search_artifact())
        self.assertEqual(searched.status_code, 200, searched.text)
        self.assertEqual(searched.json()["state"]["stage"], "close_reading")
        paused_after_search = self.act(cycle_id, "pause", "m3-pause-after-search",
                                       revision=searched.json()["state"]["revision"])
        self.assertEqual(paused_after_search.status_code, 200, paused_after_search.text)
        self.restart_server()
        proof_state = self.workflow(cycle_id)
        self.assertEqual(proof_state["phase"], "paused")
        self.assertEqual(proof_state["stage"], "close_reading")
        reopened = self.act(cycle_id, "resume", "m3-resume-after-search", revision=proof_state["revision"])
        self.assertEqual(reopened.status_code, 200, reopened.text)
        self.assertEqual(reopened.json()["state"]["stage"], "close_reading")
        read = self.submit(cycle_id, "m3-reading-after-search-restart", self.valid_citation_artifact())
        self.assertEqual(read.status_code, 200, read.text)
        self.assertEqual(read.json()["state"]["stage"], "hypothesis",
                         "accepted search proof must be durable across server restart")

    def test_search_proofs_require_consumed_approved_requests_and_three_distinct_queries(self):
        self.set_policy("mostly_automatic")
        cycle_id = self.create_cycle()
        self.start_at_search(cycle_id)

        fake_id = self.submit(cycle_id, "m3-fake-search-proof", {
            "request_ids": ["not-an-approved-request"], "owner": OWNER,
        })
        self.assertEqual(fake_id.status_code, 200, fake_id.text)
        unchanged = self.workflow(cycle_id)
        self.assertEqual(unchanged["stage"], "literature_search")
        self.assertEqual(unchanged["phase"], "ready")
        self.assertEqual(unchanged["last_result"]["reason_codes"], ["A3"])
        self.assertEqual(self.provider_calls, [], "unrecognized proof IDs must not trigger provider calls")

        one_search = self.approved_search(INITIAL_SEARCHES[0][0], "W911")
        too_few = self.submit(cycle_id, "m3-one-search-proof", {
            "request_ids": [one_search], "owner": OWNER,
        })
        self.assertEqual(too_few.status_code, 200, too_few.text)
        too_few_state = too_few.json()["state"]
        self.assertEqual(too_few_state["stage"], "literature_search",
                         "A3 must route the workflow back to literature search")
        self.assertNotEqual(too_few_state["phase"], "completed")

        valid = self.valid_search_artifact()
        accepted = self.submit(cycle_id, "m3-three-search-proofs", valid)
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertEqual(accepted.json()["state"]["stage"], "close_reading")
        self.assertEqual(len(self.provider_calls), 4)

    def test_unverified_quote_cannot_unlock_hypothesis_and_original_evidence_is_preserved(self):
        self.set_policy("mostly_automatic")
        before_rows = self.source_snapshot()
        before_hash = hashlib.sha256(self.pdf_path.read_bytes()).hexdigest()
        cycle_id = self.create_cycle()
        self.start_at_search(cycle_id)
        searched = self.commit_stage(cycle_id, "m3-search", self.valid_search_artifact())
        self.assertEqual(searched["stage"], "close_reading")

        invalid = self.submit(cycle_id, "m3-invalid-citation", {"citations": [{
            "id": "citation-absent", "paper_id": self.paper_id, "page": 1,
            "quote": "This sentence does not exist in the synthetic PDF.",
        }]})
        self.assertEqual(invalid.status_code, 200, invalid.text)
        failed_state = invalid.json()["state"]
        self.assertEqual(failed_state["stage"], "close_reading")
        self.assertNotEqual(failed_state["phase"], "completed")

        read = self.submit(cycle_id, "m3-valid-citation", self.valid_citation_artifact())
        self.assertEqual(read.status_code, 200, read.text)
        self.assertEqual(read.json()["state"]["stage"], "hypothesis")
        self.assertEqual(self.source_snapshot(), before_rows)
        after_hash = hashlib.sha256(self.pdf_path.read_bytes()).hexdigest()
        self.assertEqual(after_hash, before_hash)
        self.assertEqual(after_hash, self.pdf_hash)

    def test_metadata_only_hypothesis_evidence_triggers_a7_even_if_an_unrelated_quote_exists(self):
        self.set_policy("mostly_automatic")
        cycle_id = self.create_cycle()
        self.start_at_search(cycle_id)
        searched = self.commit_stage(cycle_id, "m3-a7-search", self.valid_search_artifact())
        self.assertEqual(searched["stage"], "close_reading")
        read = self.commit_stage(cycle_id, "m3-a7-unrelated-quote", self.valid_citation_artifact())
        self.assertEqual(read["stage"], "hypothesis")

        metadata_only = self.submit(cycle_id, "m3-a7-metadata-only-card", {
            "hypothesis_id": "synthetic-metadata-only-hypothesis",
            "claim": "A synthetic intervention changes a measured outcome.",
            "evidence_ids": ["W901"],
            "metric": "precision",
            "threshold": 0.05,
        })
        self.assertEqual(metadata_only.status_code, 200, metadata_only.text)
        failed = metadata_only.json()["state"]
        self.assertEqual(failed["stage"], "close_reading")
        self.assertEqual(failed["last_result"]["reason_codes"], ["A7"])

    def test_automatic_hypothesis_rules_route_threshold_novelty_and_missing_evidence(self):
        self.set_policy("mostly_automatic")
        cycle_id = self.create_cycle()
        self.start_at_search(cycle_id)
        searched = self.commit_stage(cycle_id, "m3-auto-rules-search", self.valid_search_artifact())
        self.assertEqual(searched["stage"], "close_reading")
        read = self.commit_stage(cycle_id, "m3-auto-rules-reading", self.valid_citation_artifact())
        self.assertEqual(read["stage"], "hypothesis")

        threshold = self.submit(cycle_id, "m3-auto-a5", {
            "hypothesis_id": "synthetic-auto-a5",
            "claim": "A synthetic method changes precision.",
            "evidence_ids": ["synthetic-citation-m3"], "metric": "precision", "threshold": None,
        })
        self.assertEqual(threshold.status_code, 200, threshold.text)
        self.assertEqual(threshold.json()["state"]["stage"], "hypothesis")
        self.assertEqual(threshold.json()["state"]["last_result"]["reason_codes"], ["A5"])

        novelty = self.submit(cycle_id, "m3-auto-a6", {
            "hypothesis_id": "synthetic-auto-a6",
            "claim": "This is the first study of a synthetic method.",
            "evidence_ids": ["synthetic-citation-m3"], "metric": "precision", "threshold": 0.05,
        })
        self.assertEqual(novelty.status_code, 200, novelty.text)
        self.assertEqual(novelty.json()["state"]["stage"], "hypothesis")
        self.assertEqual(novelty.json()["state"]["last_result"]["reason_codes"], ["A6"])

        missing_evidence = self.submit(cycle_id, "m3-auto-a1", {
            "hypothesis_id": "synthetic-auto-a1",
            "claim": "A synthetic method changes precision.",
            "evidence_ids": ["unknown-evidence"], "metric": "precision", "threshold": 0.05,
        })
        self.assertEqual(missing_evidence.status_code, 200, missing_evidence.text)
        self.assertEqual(missing_evidence.json()["state"]["stage"], "close_reading")
        self.assertEqual(missing_evidence.json()["state"]["last_result"]["reason_codes"], ["A1"])

    def test_rejecting_a_rollback_gate_sends_the_cycle_to_human_review(self):
        self.set_policy("careful")
        cycle_id = self.create_cycle()
        _, hypothesis = self.reach_verification(cycle_id)
        rejected = self.submit(cycle_id, "m3-reject-rollback-gate",
                               self.rejecting_verification_artifact(
                                   hypothesis, "synthetic-rollback-gate-evaluation", "unsupported_claim"))
        self.assertEqual(rejected.status_code, 200, rejected.text)
        pending = rejected.json()["state"]
        self.assertEqual(pending["pending"]["kind"], "rollback_after_reject")
        decision = self.decide(cycle_id, pending, "reject", "m3-human-review-rollback-gate")
        self.assertEqual(decision.status_code, 200, decision.text)
        self.assertEqual(decision.json()["state"]["phase"], "needs_review")

    def test_human_review_replan_preserves_rejection_history_and_requires_fresh_search(self):
        cycle_id, hypothesis, reviewable = self.create_reviewable_cycle_with_retry_budget()
        old_revision = reviewable["revision"]
        rejection_history = reviewable["rejections"]
        rejected_previews = reviewable["rejected_previews"]
        retry_budget = reviewable["retries"]
        policy_snapshot = reviewable["policy"]
        failure_history = reviewable["artifacts"]["evaluations"]
        old_search_ids = list(self.initial_search_request_ids)
        note = "Reframe the hypothesis and search a new literature set."

        replanned = self.review(cycle_id, "replan", "m3-review-replan", note,
                                revision=old_revision)
        self.assertEqual(replanned.status_code, 200, replanned.text)
        self.assertFalse(replanned.json()["replayed"])
        state = replanned.json()["state"]
        self.assertEqual(state["phase"], "ready")
        self.assertEqual(state["stage"], "planning")
        self.assertEqual(state["revision"], old_revision + 1)
        self.assertEqual(state["rejections"], rejection_history,
                         "manual replan must retain failed-hypothesis signatures")
        self.assertEqual(state["rejected_previews"], rejected_previews,
                         "manual replan must retain the declined rollback record")
        self.assertEqual(state["retries"], retry_budget,
                         "manual replan must not replenish the consumed retry budget")
        self.assertEqual(state["policy"], policy_snapshot,
                         "manual replan must keep the cycle's original policy snapshot")
        self.assertEqual(state["last_result"], {
            "verdict": "human_review", "decision": "replan", "note": note,
        }, "the human decision note must be recorded in the workflow state")
        archived_searches = [item for item in state["artifacts"]["searches"]
                             if item["request_id"] in old_search_ids]
        self.assertEqual(len(archived_searches), len(old_search_ids))
        self.assertTrue(all(item["stage"] == "review_history"
                            and item["review_history_stage"] == "literature_search"
                            for item in archived_searches),
                        "replan should preserve old searches as history, outside the active search stage")
        self.assertEqual(state["artifacts"]["evaluations"], [],
                         "a new plan must not carry failed evaluations into active work")
        self.assertIsNone(state.get("candidate_hypothesis_id"),
                          "the failed candidate must not remain active after replan")
        event_history = self.client.get(f"/api/research-cycles/{cycle_id}?limit=200")
        self.assertEqual(event_history.status_code, 200, event_history.text)
        historical_review_state = next(
            event["artifact"] for event in event_history.json()["events"]
            if event["kind"] == "workflow_v1" and event["artifact"].get("revision") == old_revision)
        self.assertEqual(historical_review_state["artifacts"]["evaluations"], failure_history,
                         "replanning must leave the failed evaluation in immutable cycle history")

        replay = self.review(cycle_id, "replan", "m3-review-replan", note,
                             revision=old_revision)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertTrue(replay.json()["replayed"])
        self.assertEqual(replay.json()["state"]["revision"], state["revision"])

        reused_operation = self.review(cycle_id, "replan", "m3-review-replan",
                                       note + " Different request.", revision=old_revision)
        self.assertEqual(reused_operation.status_code, 409, reused_operation.text)
        stale = self.review(cycle_id, "cancel", "m3-review-stale", "Stale decision.",
                            revision=old_revision)
        self.assertEqual(stale.status_code, 409, stale.text)
        wrong_phase = self.review(cycle_id, "cancel", "m3-review-not-needed",
                                  "Review is no longer pending.", revision=state["revision"])
        self.assertEqual(wrong_phase.status_code, 409, wrong_phase.text)

        self.restart_server()
        restored = self.workflow(cycle_id)
        self.assertEqual(restored["revision"], state["revision"])
        self.assertEqual(restored["phase"], "ready")
        self.assertEqual(restored["stage"], "planning")
        replay_after_restart = self.review(cycle_id, "replan", "m3-review-replan", note,
                                           revision=old_revision)
        self.assertEqual(replay_after_restart.status_code, 200, replay_after_restart.text)
        self.assertTrue(replay_after_restart.json()["replayed"])
        self.assertEqual(replay_after_restart.json()["state"]["revision"], state["revision"])

        new_queries = ["replanned synthetic search alpha", "replanned synthetic search beta",
                       "replanned synthetic search gamma"]
        proposed = self.submit(cycle_id, "m3-review-new-plan", {"queries": new_queries})
        self.assertEqual(proposed.status_code, 200, proposed.text)
        plan_state = proposed.json()["state"]
        self.assertEqual(plan_state["phase"], "awaiting_approval")
        approved_plan = self.decide(cycle_id, plan_state, "approve", "m3-review-approve-new-plan")
        self.assertEqual(approved_plan.status_code, 200, approved_plan.text)
        self.assertEqual(approved_plan.json()["state"]["stage"], "literature_search")

        old_search = self.submit(cycle_id, "m3-review-old-search", {
            "request_ids": old_search_ids, "owner": OWNER,
        })
        self.assertEqual(old_search.status_code, 200, old_search.text)
        rejected_old_search = old_search.json()["state"]
        self.assertEqual(rejected_old_search["stage"], "literature_search")
        self.assertEqual(rejected_old_search["phase"], "ready")
        self.assertEqual(rejected_old_search["last_result"]["reason_codes"], ["A3"])
        self.assertEqual(rejected_old_search["last_result"]["distinct_queries"], 0)

        fresh_ids = [self.approved_search(query, f"W98{index}")
                     for index, query in enumerate(new_queries)]
        fresh_search = self.submit(cycle_id, "m3-review-fresh-search", {
            "request_ids": fresh_ids, "owner": OWNER,
        })
        self.assertEqual(fresh_search.status_code, 200, fresh_search.text)
        self.assertEqual(fresh_search.json()["state"]["stage"], "close_reading")
        self.assertIsNone(fresh_search.json()["state"].get("candidate_hypothesis_id"))

    def test_human_review_cancel_is_terminal_and_keeps_failure_history(self):
        cycle_id, _, reviewable = self.create_reviewable_cycle_with_retry_budget("m3-review-cancel")
        note = "Stop this research cycle after human review."
        cancelled = self.review(cycle_id, "cancel", "m3-review-cancel-op", note,
                                revision=reviewable["revision"])
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        state = cancelled.json()["state"]
        self.assertEqual(state["phase"], "cancelled")
        self.assertEqual(state["rejections"], reviewable["rejections"])
        self.assertEqual(state["retries"], reviewable["retries"])
        self.assertEqual(state["last_result"], {
            "verdict": "human_review", "decision": "cancel", "note": note,
        })

        cannot_resume = self.act(cycle_id, "resume", "m3-review-cancel-resume",
                                 revision=state["revision"])
        self.assertEqual(cannot_resume.status_code, 409, cannot_resume.text)
        cannot_review_again = self.review(cycle_id, "replan", "m3-review-cancel-again",
                                          "A cancelled cycle stays closed.",
                                          revision=state["revision"])
        self.assertEqual(cannot_review_again.status_code, 409, cannot_review_again.text)
        cannot_submit = self.submit(cycle_id, "m3-review-cancel-submit", PLANNING_ARTIFACT,
                                    revision=state["revision"])
        self.assertEqual(cannot_submit.status_code, 409, cannot_submit.text)

    def test_replan_requires_new_approval_even_for_previously_unused_search(self):
        cycle_id, _, reviewable = self.create_reviewable_cycle_with_retry_budget("m3-unused-search")
        queries = ["unused review query a", "unused review query b", "unused review query c"]
        old = [self.approved_search(query, f"W99{i}") for i, query in enumerate(queries)]
        decision = self.review(cycle_id, "replan", "m3-unused-replan", "Repeat with a fresh check.",
                               revision=reviewable["revision"])
        self.assertEqual(decision.status_code, 200, decision.text)
        self.commit_stage(cycle_id, "m3-unused-plan", {"queries": queries})
        result = self.submit(cycle_id, "m3-unused-stale-search", {"request_ids": old, "owner": OWNER})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["state"]["last_result"]["distinct_queries"], 0)

    def test_human_review_rejects_invalid_request_shape_and_note(self):
        cycle_id = self.create_cycle(operation_id="m3-review-contract-cycle")
        started = self.start(cycle_id)
        base = {
            "operation_id": "m3-review-contract",
            "expected_revision": started["revision"],
            "decision": "replan",
            "note": "A valid human review note.",
        }
        invalid_bodies = [
            {key: value for key, value in base.items() if key != "note"},
            {**base, "note": "   "},
            {**base, "note": "x" * 501},
            {**base, "decision": "approve"},
            {**base, "unexpected": "extra fields are forbidden"},
        ]
        for body in invalid_bodies:
            with self.subTest(body=body):
                response = self.client.post(
                    f"/api/research-cycles/{cycle_id}/workflow/review", json=body, headers=HEADERS)
                self.assertEqual(response.status_code, 422, response.text)
        max_note = self.client.post(f"/api/research-cycles/{cycle_id}/workflow/review", json={
            **base, "operation_id": "m3-review-contract-max-note", "note": "x" * 500,
        }, headers=HEADERS)
        self.assertEqual(max_note.status_code, 409,
                         "a 500-character note is valid; this cycle rejects review only because it is not pending: "
                         + max_note.text)

    def test_rejected_hypothesis_signature_cannot_become_a_contribution(self):
        self.set_policy("careful")
        cycle_id = self.create_cycle()
        _, hypothesis = self.reach_verification(cycle_id)
        rejected = self.submit(cycle_id, "m3-eligibility-reject",
                               self.rejecting_verification_artifact(
                                   hypothesis, "synthetic-eligibility-rejected", "unsupported_claim"))
        self.assertEqual(rejected.status_code, 200, rejected.text)
        pending = rejected.json()["state"]
        self.assertEqual(pending["phase"], "awaiting_approval")
        rolled_back = self.decide(cycle_id, pending, "approve", "m3-eligibility-rollback")
        self.assertEqual(rolled_back.status_code, 200, rolled_back.text)
        self.assertEqual(rolled_back.json()["state"]["stage"], "hypothesis")

        redraft = self.commit_stage(cycle_id, "m3-eligibility-redraft", hypothesis)
        self.assertEqual(redraft["stage"], "verification")
        passed = self.submit(cycle_id, "m3-eligibility-pass-first",
                             self.passing_verification_artifact(
                                 hypothesis, "synthetic-eligibility-pass-first"))
        self.assertEqual(passed.status_code, 200, passed.text)
        blocked = passed.json()["state"]
        self.assertEqual(blocked["phase"], "needs_review")
        self.assertNotEqual(blocked["stage"], "contribution",
                            "an unchanged rejected hypothesis must not become eligible")
        second_pass = self.submit(cycle_id, "m3-eligibility-pass-second",
                                  self.passing_verification_artifact(
                                      hypothesis, "synthetic-eligibility-pass-second"))
        self.assertEqual(second_pass.status_code, 409, second_pass.text)
        final = self.workflow(cycle_id)
        self.assertEqual(final["phase"], "needs_review")
        self.assertNotEqual(final["stage"], "contribution")

    def test_verifier_rejection_rolls_back_and_repeated_hypothesis_reason_requires_review(self):
        self.set_policy("careful")
        cycle_id = self.create_cycle()
        state, hypothesis = self.reach_verification(cycle_id)
        rejected = self.submit(cycle_id, "m3-first-rejection",
                               self.rejecting_verification_artifact(
                                   hypothesis, "synthetic-rejection-evaluation-1", "unsupported_claim"))
        self.assertEqual(rejected.status_code, 200, rejected.text)
        rollback = rejected.json()["state"]
        self.assertEqual(rollback["phase"], "awaiting_approval")
        self.assertEqual(rollback["pending"]["kind"], "rollback_after_reject")
        rolled_back = self.decide(cycle_id, rollback, "approve", "m3-approve-first-rollback")
        self.assertEqual(rolled_back.status_code, 200, rolled_back.text)
        self.assertEqual(rolled_back.json()["state"]["stage"], "hypothesis")

        revised = self.submit(cycle_id, "m3-resubmit-same-hypothesis", hypothesis)
        self.assertEqual(revised.status_code, 200, revised.text)
        revised_state = revised.json()["state"]
        if revised_state["phase"] == "awaiting_approval":
            approved_hypothesis = self.decide(cycle_id, revised_state, "approve", "m3-approve-revised-hypothesis")
            self.assertEqual(approved_hypothesis.status_code, 200, approved_hypothesis.text)
        repeated = self.submit(cycle_id, "m3-repeated-hypothesis-reason",
                               self.rejecting_verification_artifact(
                                   hypothesis, "synthetic-rejection-evaluation-2", "unsupported_claim"))
        self.assertEqual(repeated.status_code, 200, repeated.text)
        self.assertEqual(repeated.json()["state"]["phase"], "needs_review")

    def test_hypothesis_rollback_cap_allows_two_revisions_then_requires_review(self):
        self.set_policy("careful")
        cycle_id = self.create_cycle()
        _, hypothesis = self.reach_verification(cycle_id)

        for index in range(2):
            rejected = self.submit(cycle_id, f"m3-per-hypothesis-reject-{index}",
                                   self.rejecting_verification_artifact(
                                       hypothesis, f"synthetic-per-hypothesis-evaluation-{index}",
                                       f"distinct_reason_{index}"))
            self.assertEqual(rejected.status_code, 200, rejected.text)
            pending = rejected.json()["state"]
            self.assertEqual(pending["phase"], "awaiting_approval")
            rollback = self.decide(cycle_id, pending, "approve", f"m3-per-hypothesis-rollback-{index}")
            self.assertEqual(rollback.status_code, 200, rollback.text)
            self.assertEqual(rollback.json()["state"]["stage"], "hypothesis")
            drafted = self.commit_stage(cycle_id, f"m3-per-hypothesis-redraft-{index}", hypothesis)
            self.assertEqual(drafted["stage"], "verification")

        capped = self.submit(cycle_id, "m3-per-hypothesis-third-reject",
                             self.rejecting_verification_artifact(
                                 hypothesis, "synthetic-per-hypothesis-evaluation-third",
                                 "third_distinct_reason"))
        self.assertEqual(capped.status_code, 200, capped.text)
        self.assertEqual(capped.json()["state"]["phase"], "needs_review")

    def test_global_rollback_cap_moves_to_human_review(self):
        self.set_policy("careful")
        cycle_id = self.create_cycle()
        state, hypothesis = self.reach_verification(cycle_id)

        current_hypothesis_id = hypothesis["hypothesis_id"]
        for index in range(10):
            if index:
                current_hypothesis_id = f"synthetic-hypothesis-cap-{index}"
                draft = {**hypothesis, "hypothesis_id": current_hypothesis_id}
                submitted = self.submit(cycle_id, f"m3-cap-hypothesis-{index}", draft)
                self.assertEqual(submitted.status_code, 200, submitted.text)
                state = submitted.json()["state"]
                if state["phase"] == "awaiting_approval":
                    approval = self.decide(cycle_id, state, "approve", f"m3-cap-hypothesis-approve-{index}")
                    self.assertEqual(approval.status_code, 200, approval.text)
            cap_hypothesis = {**hypothesis, "hypothesis_id": current_hypothesis_id}
            rejected = self.submit(cycle_id, f"m3-cap-reject-{index}",
                                   self.rejecting_verification_artifact(
                                       cap_hypothesis, f"synthetic-cap-evaluation-{index}",
                                       f"cap_reason_{index}"))
            self.assertEqual(rejected.status_code, 200, rejected.text)
            state = rejected.json()["state"]
            self.assertEqual(state["phase"], "awaiting_approval")
            rollback = self.decide(cycle_id, state, "approve", f"m3-cap-approve-{index}")
            self.assertEqual(rollback.status_code, 200, rollback.text)
            state = rollback.json()["state"]
            self.assertEqual(state["stage"], "hypothesis")

        final_draft = {**hypothesis, "hypothesis_id": "synthetic-hypothesis-global-cap"}
        current_hypothesis_id = final_draft["hypothesis_id"]
        submitted = self.submit(cycle_id, "m3-global-cap-hypothesis", final_draft)
        self.assertEqual(submitted.status_code, 200, submitted.text)
        state = submitted.json()["state"]
        if state["phase"] == "awaiting_approval":
            approval = self.decide(cycle_id, state, "approve", "m3-global-cap-hypothesis-approve")
            self.assertEqual(approval.status_code, 200, approval.text)
        capped = self.submit(cycle_id, "m3-global-cap-eleventh-reject",
                             self.rejecting_verification_artifact(
                                 final_draft, "synthetic-cap-evaluation-last", "cap_reason_last"))
        self.assertEqual(capped.status_code, 200, capped.text)
        self.assertEqual(capped.json()["state"]["phase"], "needs_review")

    def test_academic_preflight_reports_missing_evidence_before_a1_rollback(self):
        self.set_policy("mostly_automatic")
        cycle_id = self.create_cycle()
        checkpoint, hypothesis = self.reach_verification(cycle_id)
        artifact = self.passing_verification_artifact(hypothesis)
        for criterion in artifact["criteria"]:
            if criterion["id"] in {"C5", "C6"}:
                criterion["evidence_ids"] = []
        response = self.client.post(f"/api/research-cycles/{cycle_id}/workflow/verification-preview",
                                    headers=HEADERS, json={"expected_revision": checkpoint["revision"],
                                                           "artifact": artifact, "owner": OWNER})
        self.assertEqual(response.status_code, 200, response.text)
        preview = response.json()
        self.assertEqual(preview["track"], "academic")
        self.assertFalse(preview["ready"])
        self.assertEqual({(entry["criterion_id"], entry["code"]) for entry in preview["issues"]},
                         {("C5", "empty_evidence_ids"), ("C6", "empty_evidence_ids")})
        self.assertEqual(self.workflow(cycle_id), checkpoint)
        submitted = self.submit(cycle_id, "m3-academic-missing-evidence", artifact)
        self.assertEqual(submitted.status_code, 200, submitted.text)
        last_result = submitted.json()["state"]["last_result"]
        self.assertEqual(last_result["reason_codes"], ["A1"])
        self.assertEqual(last_result["verification_issues"], preview["issues"])

    def test_missing_counter_proof_can_be_corrected_for_same_hypothesis(self):
        self.set_policy("mostly_automatic")
        cycle_id = self.create_cycle()
        _, hypothesis = self.reach_verification(cycle_id)
        complete = self.passing_verification_artifact(
            hypothesis, "synthetic-counter-proof-initial", "synthetic-verifier-counter-initial")
        request_ids = list(complete["counter_search_request_ids"])
        missing_proof = {**complete, "counter_search_request_ids": []}

        first = self.submit(cycle_id, "m3-counter-proof-missing", missing_proof)
        self.assertEqual(first.status_code, 200, first.text)
        failed_state = first.json()["state"]
        self.assertEqual(failed_state["stage"], "verification")
        self.assertEqual(failed_state["phase"], "ready")
        self.assertEqual(failed_state["last_result"]["reason_codes"], ["A3"])
        self.assertIn("counter_search_required", {
            issue["code"] for issue in failed_state["last_result"]["verification_issues"]})
        self.assertEqual(failed_state["rejections"][-1]["reason_code"], "A3")
        self.assertNotIn("hypothesis_signature", failed_state["rejections"][-1],
                         "a missing counter-search receipt must not reject the hypothesis itself")

        corrected = {**complete,
                     "evaluation_id": "synthetic-counter-proof-corrected",
                     "verifier_run_id": "synthetic-verifier-counter-corrected",
                     "counter_search_request_ids": request_ids}
        recovered = self.submit(cycle_id, "m3-counter-proof-corrected", corrected)
        self.assertEqual(recovered.status_code, 200, recovered.text)
        recovered_state = recovered.json()["state"]
        self.assertEqual(recovered_state["stage"], "verification")
        self.assertEqual(recovered_state["last_result"]["verdict"], "pass")
        self.assertEqual(recovered_state["last_result"]["consistent_checks"], 1)
        self.assertEqual(recovered_state["rejections"], failed_state["rejections"])

    def test_successful_workflow_requires_verified_search_quote_and_locked_plan(self):
        self.set_policy("mostly_automatic")
        before_rows = self.source_snapshot()
        before_hash = hashlib.sha256(self.pdf_path.read_bytes()).hexdigest()
        cycle_id = self.create_cycle()
        self.start_at_search(cycle_id)

        searched = self.commit_stage(cycle_id, "m3-search", self.valid_search_artifact())
        self.assertEqual(searched["stage"], "close_reading")
        read = self.commit_stage(cycle_id, "m3-reading", self.valid_citation_artifact())
        self.assertEqual(read["stage"], "hypothesis")
        hypothesis = {
            "hypothesis_id": "synthetic-final-hypothesis",
            "claim": PLAN["hypothesis"], "evidence_ids": ["synthetic-citation-m3"],
            "metric": "precision", "threshold": 0.05,
        }
        drafted = self.commit_stage(cycle_id, "m3-final-hypothesis", hypothesis)
        self.assertEqual(drafted["stage"], "verification")
        first_evaluation_artifact = self.passing_verification_artifact(
            hypothesis, "synthetic-evaluation-m3-1", "synthetic-verifier-invocation-1")
        stale = self.with_verifier_receipt(cycle_id, drafted["revision"] - 1, first_evaluation_artifact)
        stale_response = self.submit(cycle_id, "m3-stale-worker-receipt", stale)
        self.assertEqual(stale_response.status_code, 422, stale_response.text)
        self.assertEqual(self.workflow(cycle_id)["revision"], drafted["revision"])
        first_evaluation = self.submit(cycle_id, "m3-final-verdict-first", first_evaluation_artifact)
        self.assertEqual(first_evaluation.status_code, 200, first_evaluation.text)
        self.assertEqual(first_evaluation.json()["state"]["stage"], "verification")
        self.assertNotEqual(first_evaluation.json()["state"]["phase"], "completed")
        normalized_duplicate = {**first_evaluation_artifact,
                                "evaluation_id": first_evaluation_artifact["evaluation_id"] + " "}
        duplicate_response = self.submit(cycle_id, "m3-final-verdict-first-normalized-duplicate",
                                         normalized_duplicate)
        self.assertEqual(duplicate_response.status_code, 409, duplicate_response.text)
        repeated_invocation = self.passing_verification_artifact(
            hypothesis, "synthetic-evaluation-m3-2-reused", "synthetic-verifier-invocation-1")
        blocked_second = self.submit(cycle_id, "m3-final-verdict-second-reused", repeated_invocation)
        self.assertEqual(blocked_second.status_code, 422, blocked_second.text)
        self.assertIn("fresh independent verifier invocation", blocked_second.text)
        self.assertEqual(self.workflow(cycle_id), first_evaluation.json()["state"])

        verified = self.commit_stage(cycle_id, "m3-final-verdict-second",
                                     self.passing_verification_artifact(
                                         hypothesis, "synthetic-evaluation-m3-2",
                                         "synthetic-verifier-invocation-2"))
        self.assertEqual(verified["stage"], "contribution")
        contribution = self.commit_stage(cycle_id, "m3-final-contribution", {
            "summary": "The synthetic intervention has a measurable precision effect.",
        })
        self.assertEqual(contribution["stage"], "experiment_plan")

        proposed_plan = self.submit(cycle_id, "m3-final-plan", PLAN)
        self.assertEqual(proposed_plan.status_code, 200, proposed_plan.text)
        pending_plan = proposed_plan.json()["state"]
        self.assertEqual(pending_plan["phase"], "awaiting_approval")
        self.assertEqual(pending_plan["pending"]["kind"], "experiment_plan_lock")
        self.assertRegex(pending_plan["pending"]["hash"], r"^[0-9a-f]{64}$")
        approved_plan = self.decide(cycle_id, pending_plan, "approve", "m3-final-plan-lock")
        self.assertEqual(approved_plan.status_code, 200, approved_plan.text)
        report = self.commit_stage(cycle_id, "m3-final-report", {
            "summary": "Synthetic evidence supports the predeclared precision criterion.",
        })
        self.assertEqual(report["stage"], "lessons")
        completed_response = self.submit(cycle_id, "m3-final-lesson", {
            "lesson": "Keep the citation tied to the verified physical page.",
        })
        self.assertEqual(completed_response.status_code, 200, completed_response.text)
        completed = completed_response.json()["state"]
        self.assertEqual(completed["phase"], "completed")
        self.assertEqual(completed["stage"], "lessons")

        saved_plan = self.client.get(f"/api/research-cycles/{cycle_id}/experiment-plan")
        self.assertEqual(saved_plan.status_code, 200, saved_plan.text)
        plan = saved_plan.json()["plan"]
        self.assertTrue(plan["locked"])
        self.assertRegex(plan["plan_hash"], r"^[0-9a-f]{64}$")
        self.assertEqual(plan["plan"], PLAN)
        lessons = self.client.get(f"/api/research-cycles/{cycle_id}/lessons?limit=10")
        self.assertEqual(lessons.status_code, 200, lessons.text)
        self.assertEqual(lessons.json()["total"], 1)
        self.assertEqual(lessons.json()["items"][0]["lesson"],
                         "Keep the citation tied to the verified physical page.")
        self.assertEqual(self.source_snapshot(), before_rows)
        final_hash = hashlib.sha256(self.pdf_path.read_bytes()).hexdigest()
        self.assertEqual(final_hash, before_hash)
        self.assertEqual(final_hash, self.pdf_hash)

    def test_managed_cycle_rejects_manual_m2_writes_and_reserved_kind_cannot_be_forged(self):
        managed = self.create_cycle(operation_id="managed-cycle")
        self.start(managed)
        event = self.client.post(f"/api/research-cycles/{managed}/events", json={
            "operation_id": "m3-bypass-event", "expected_revision": 1,
            "stage": "literature_search", "kind": "search_query",
            "artifact": {"query": "synthetic bypass"}, "status": "recorded",
        }, headers=HEADERS)
        self.assertEqual(event.status_code, 409, event.text)
        lesson = self.client.post(f"/api/research-cycles/{managed}/lessons", json={
            "operation_id": "m3-bypass-lesson", "pattern": "bypass",
            "lesson": "Cannot write outside workflow.", "evidence": {},
        }, headers=HEADERS)
        self.assertEqual(lesson.status_code, 409, lesson.text)
        plan = self.client.post(f"/api/research-cycles/{managed}/experiment-plan", json={
            "operation_id": "m3-bypass-plan", "expected_revision": 1,
            "plan": PLAN, "lock": True,
        }, headers=HEADERS)
        self.assertEqual(plan.status_code, 409, plan.text)

        ordinary = self.create_cycle(operation_id="ordinary-m2-cycle")
        forged = self.client.post(f"/api/research-cycles/{ordinary}/events", json={
            "operation_id": "m3-forged-reserved-kind", "expected_revision": 0,
            "stage": "planning", "kind": "workflow_v1", "artifact": {}, "status": "recorded",
        }, headers=HEADERS)
        self.assertIn(forged.status_code, (409, 422), forged.text)
        legacy_event = self.client.post(f"/api/research-cycles/{ordinary}/events", json={
            "operation_id": "m2-ordinary-event", "expected_revision": 0,
            "stage": "planning", "kind": "planning_note", "artifact": {"note": "synthetic"},
            "status": "recorded",
        }, headers=HEADERS)
        self.assertEqual(legacy_event.status_code, 200, legacy_event.text)
        cannot_take_over = self.act(ordinary, "start", "m3-cannot-take-over-m2-cycle", revision=0)
        self.assertEqual(cannot_take_over.status_code, 409, cannot_take_over.text)

        planned_cycle = self.create_cycle(operation_id="m2-plan-cycle")
        old_plan = self.client.post(f"/api/research-cycles/{planned_cycle}/experiment-plan", json={
            "operation_id": "m2-plan-before-workflow", "expected_revision": 0,
            "plan": PLAN, "lock": False,
        }, headers=HEADERS)
        self.assertEqual(old_plan.status_code, 200, old_plan.text)
        cannot_take_over_plan = self.act(planned_cycle, "start", "m3-cannot-take-over-m2-plan", revision=0)
        self.assertEqual(cannot_take_over_plan.status_code, 409, cannot_take_over_plan.text)

    def test_workflow_checkpoint_survives_v8_backup_and_excludes_owner_token(self):
        cycle_id = self.create_cycle()
        started = self.start(cycle_id)
        paused = self.act(cycle_id, "pause", "m3-backup-pause", revision=started["revision"])
        self.assertEqual(paused.status_code, 200, paused.text)
        self.assertEqual(paused.json()["state"]["phase"], "paused")

        backup = self.client.post("/api/backups", headers=HEADERS)
        self.assertEqual(backup.status_code, 201, backup.text)
        downloaded = self.client.get(backup.json()["download_url"])
        self.assertEqual(downloaded.status_code, 200, downloaded.text)
        with zipfile.ZipFile(io.BytesIO(downloaded.content)) as archive:
            self.assertIsNone(archive.testzip())
            database = Path(self.temp.name) / "m3-backup.sqlite3"
            database.write_bytes(archive.read("library.sqlite3"))
        with closing(sqlite3.connect(str(database))) as con:
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 8)
            rows = con.execute("SELECT kind,artifact_json FROM cycle_events WHERE cycle_id=?",
                               (cycle_id,)).fetchall()
            checkpoints = [json.loads(artifact) for kind, artifact in rows if kind == "workflow_v1"]
            self.assertTrue(checkpoints, "M3 workflow checkpoint must be included in the v8 backup")
            serialized = json.dumps(checkpoints, ensure_ascii=False, sort_keys=True)
            self.assertIn("paused", serialized)
            self.assertNotIn(OWNER, serialized)
        self.assertNotIn(OWNER.encode("ascii"), database.read_bytes())

        restored = self.client.post("/api/backups/restore", headers=HEADERS,
                                    files={"file": ("synthetic-m3-backup.zip", downloaded.content,
                                                    "application/zip")})
        self.assertEqual(restored.status_code, 201, restored.text)
        restored_root = Path(restored.json()["restore_path"])
        with closing(sqlite3.connect(str(restored_root / "library.sqlite3"))) as con:
            restored_checkpoint = con.execute(
                "SELECT artifact_json FROM cycle_events WHERE cycle_id=? AND kind='workflow_v1' ORDER BY revision DESC LIMIT 1",
                (cycle_id,),
            ).fetchone()
            self.assertIsNotNone(restored_checkpoint)
            self.assertIn("paused", restored_checkpoint[0])
            self.assertNotIn(OWNER, restored_checkpoint[0])

    def test_operation_replay_is_idempotent_and_concurrent_revision_winner_is_unique(self):
        self.set_policy("mostly_automatic")
        cycle_id = self.create_cycle()
        first = self.act(cycle_id, "start", "m3-start-idempotent", revision=0)
        self.assertEqual(first.status_code, 200, first.text)
        first_state = first.json()["state"]
        replay = self.act(cycle_id, "start", "m3-start-idempotent", revision=0)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertTrue(replay.json()["replayed"])
        self.assertEqual(replay.json()["state"]["revision"], first_state["revision"])
        self.assertEqual(self.workflow(cycle_id)["revision"], first_state["revision"])

        plan_artifact = PLANNING_ARTIFACT
        submitted = self.submit(cycle_id, "m3-plan-idempotent", plan_artifact,
                                revision=first_state["revision"])
        self.assertEqual(submitted.status_code, 200, submitted.text)
        submitted_state = submitted.json()["state"]
        self.assertEqual(submitted_state["stage"], "literature_search")
        replayed_artifact = self.submit(cycle_id, "m3-plan-idempotent", plan_artifact,
                                        revision=first_state["revision"])
        self.assertEqual(replayed_artifact.status_code, 200, replayed_artifact.text)
        self.assertTrue(replayed_artifact.json()["replayed"])
        self.assertEqual(replayed_artifact.json()["state"]["revision"], submitted_state["revision"])
        changed_artifact = self.submit(cycle_id, "m3-plan-idempotent", {
            "queries": ["changed query one", "changed query two", "changed query three"]},
                                       revision=first_state["revision"])
        self.assertEqual(changed_artifact.status_code, 409, changed_artifact.text)

        revision = submitted_state["revision"]
        def pause(operation_id):
            return self.act(cycle_id, "pause", operation_id, revision=revision).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(pause, ("m3-concurrent-pause-a", "m3-concurrent-pause-b")))
        self.assertEqual(sorted(results), [200, 409])
        final = self.workflow(cycle_id)
        self.assertEqual(final["phase"], "paused")
        self.assertEqual(final["revision"], revision + 1)

    def test_cancelled_workflow_is_terminal(self):
        cycle_id = self.create_cycle()
        started = self.start(cycle_id)
        cancelled = self.act(cycle_id, "cancel", "m3-cancel", revision=started["revision"])
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual(cancelled.json()["state"]["phase"], "cancelled")
        cannot_resume = self.act(cycle_id, "resume", "m3-resume-cancelled",
                                 revision=cancelled.json()["state"]["revision"])
        self.assertEqual(cannot_resume.status_code, 409, cannot_resume.text)
        cannot_restart = self.act(cycle_id, "start", "m3-restart-cancelled", revision=0)
        self.assertEqual(cannot_restart.status_code, 409, cannot_restart.text)


if __name__ == "__main__":
    unittest.main()
