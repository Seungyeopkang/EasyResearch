"""M4 improvement proposal, evaluation, approval, and persistence contracts.

All source records and SQLite state live in a temporary workspace. API evaluation
is mocked at the documented route seam; evaluator-core tests use a deterministic
runner and synthetic cases, so these tests never call Ollama or external services.
"""
import hashlib
import json
import os
import random
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import research_improvements
from app.main import app


HEADERS = {"X-EasyResearch": "1"}
OWNER = "d" * 64
PRIVATE_TEXT = "M4 private synthetic passage: never copy this original text into a rule."
PRIVATE_EVIDENCE_ID = "synthetic-private-evidence-m4"
LESSON = "Keep claims tied to the verified physical page and preserve evidence IDs."


def mock_evaluation(*, passed=True, baseline_ratio=0.5, candidate_ratio=0.8,
                    profile="auto", coverage_complete=True):
    """Return only aggregate fields from the evaluator's public result contract."""
    totals = {"baseline": 10, "candidate": 10}
    correct = {"baseline": int(baseline_ratio * 10), "candidate": int(candidate_ratio * 10)}
    coverage = {}
    for arm in ("baseline", "candidate"):
        scored = totals[arm] if coverage_complete else min(correct[arm], totals[arm] - 1)
        coverage[arm] = {"submitted": scored, "scored": scored, "total": totals[arm],
                         "complete": coverage_complete}
    options = {"temperature": 0, "num_predict": 384, "num_ctx": 4096}
    if profile == "cpu":
        options["num_gpu"] = 0
    return {
        "passed": passed,
        "target": "research",
        "model": "gemma:2b" if profile == "cpu" else "mock:synthetic",
        "runtime_profile": profile,
        "runtime_fingerprint": hashlib.sha256(f"runtime-{profile}".encode()).hexdigest(),
        "runtime_options": options,
        "coverage": coverage,
        "model_fingerprint": "1" * 64,
        "suite_fingerprint": "2" * 64,
        "evaluator_fingerprint": "3" * 64,
        "baseline_fingerprint": "4" * 64,
        "candidate_fingerprint": "5" * 64,
        "scores": {
            "baseline": {"correct": correct["baseline"], "total": 10,
                         "ratio": baseline_ratio},
            "candidate": {"correct": correct["candidate"], "total": 10,
                           "ratio": candidate_ratio},
            "improved_cases": 2 if passed else 0,
            "regressions": 0,
            "critical_candidate_failures": 0,
        },
        "failures_by_reason": {"baseline": {}, "candidate": {}},
        "timing_ms": {"baseline": 10, "candidate": 11, "total": 21},
        "tokens": {"baseline_prompt": 30, "baseline_completion": 12,
                   "candidate_prompt": 31, "candidate_completion": 13},
    }


class ResearchM4ImprovementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="easyresearch-m4-improvements-")
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"EASYRESEARCH_DATA_DIR": self.temp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.close_client)

    def close_client(self):
        self.client.__exit__(None, None, None)

    def restart_server(self):
        self.client.__exit__(None, None, None)
        self.client = TestClient(app)
        self.client.__enter__()

    def create_cycle_with_sources(self, suffix="one"):
        created = self.client.post("/api/research-cycles", json={
            "topic": f"Synthetic M4 workflow {suffix}",
            "operation_id": f"m4-cycle-create-{suffix}",
        }, headers=HEADERS)
        self.assertEqual(created.status_code, 201, created.text)
        cycle_id = created.json()["cycle"]["id"]

        failure_response = self.client.post(f"/api/research-cycles/{cycle_id}/failures", json={
            "operation_id": f"m4-failure-{suffix}",
            "action": "record",
            "reason_code": "citation_scope",
            "evidence": {
                "evidence_ids": [PRIVATE_EVIDENCE_ID],
                "private_excerpt": PRIVATE_TEXT,
            },
            "expires_at": "2099-12-31",
        }, headers=HEADERS)
        self.assertEqual(failure_response.status_code, 200, failure_response.text)
        failure_id = failure_response.json()["entry"]["id"]

        lesson_response = self.client.post(f"/api/research-cycles/{cycle_id}/lessons", json={
            "operation_id": f"m4-lesson-{suffix}",
            "pattern": "citation_scope",
            "lesson": LESSON,
            "evidence": {
                "evidence_ids": [PRIVATE_EVIDENCE_ID],
                "private_excerpt": PRIVATE_TEXT,
            },
        }, headers=HEADERS)
        self.assertEqual(lesson_response.status_code, 200, lesson_response.text)
        lesson_id = lesson_response.json()["lesson"]["id"]

        # A genuine authenticated M3 checkpoint is required before M4 can use
        # these saved M2 ledger records as proposal sources.
        started = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
            "action": "start",
            "operation_id": f"m4-workflow-start-{suffix}",
            "expected_revision": 0,
            "owner": OWNER,
        }, headers=HEADERS)
        self.assertEqual(started.status_code, 200, started.text)
        self.assertEqual(started.json()["state"]["stage"], "planning")
        return cycle_id, failure_id, lesson_id

    def create_proposal(self, suffix="one", target="research"):
        cycle_id, failure_id, lesson_id = self.create_cycle_with_sources(suffix)
        response = self.client.post("/api/research-improvements", json={
            "cycle_id": cycle_id,
            "target": target,
        }, headers=HEADERS)
        self.assertEqual(response.status_code, 201, response.text)
        proposal = response.json()["proposal"]
        return proposal, {failure_id, lesson_id}

    def test_stored_m3_rejection_creates_a_rule_with_checkpoint_reference_only(self):
        created = self.client.post("/api/research-cycles", json={
            "topic": "Synthetic M3 rejection for M4",
            "operation_id": "m4-m3-reject-cycle",
        }, headers=HEADERS)
        self.assertEqual(created.status_code, 201, created.text)
        cycle_id = created.json()["cycle"]["id"]

        policy = self.client.get("/api/research-gate-policy")
        self.assertEqual(policy.status_code, 200, policy.text)
        configured = self.client.put("/api/research-gate-policy", json={
            "mode": "mostly_automatic",
            "overrides": {},
            "expected_revision": policy.json()["revision"],
        }, headers=HEADERS)
        self.assertEqual(configured.status_code, 200, configured.text)

        started = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
            "action": "start", "operation_id": "m4-m3-reject-start",
            "expected_revision": 0, "owner": OWNER,
        }, headers=HEADERS)
        self.assertEqual(started.status_code, 200, started.text)
        plan = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
            "action": "submit", "operation_id": "m4-m3-reject-plan",
            "expected_revision": started.json()["state"]["revision"], "owner": OWNER,
            "artifact": {"queries": ["synthetic search alpha", "synthetic search beta",
                                        "synthetic search gamma"]},
        }, headers=HEADERS)
        self.assertEqual(plan.status_code, 200, plan.text)
        self.assertEqual(plan.json()["state"]["stage"], "literature_search")

        rejected = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
            "action": "submit", "operation_id": "m4-m3-reject-search",
            "expected_revision": plan.json()["state"]["revision"], "owner": OWNER,
            "artifact": {"request_ids": ["synthetic-unapproved-request"], "owner": OWNER,
                          "private_note": PRIVATE_TEXT},
        }, headers=HEADERS)
        self.assertEqual(rejected.status_code, 200, rejected.text)
        self.assertEqual(rejected.json()["state"]["last_result"]["reason_codes"], ["A3"])
        self.assertEqual(rejected.json()["state"]["rejections"][-1]["reason_code"], "A3")

        proposal_response = self.client.post("/api/research-improvements", json={
            "cycle_id": cycle_id, "target": "research",
        }, headers=HEADERS)
        self.assertEqual(proposal_response.status_code, 201, proposal_response.text)
        proposal = proposal_response.json()["proposal"]
        self.assertTrue(any(ref["kind"] == "m3_checkpoint_rejection"
                            and ref.get("reason_code") == "A3" for ref in proposal["source_refs"]))
        self.assertNotIn(PRIVATE_TEXT, json.dumps(proposal_response.json(), ensure_ascii=False))
        self.assertNotIn("private_note", json.dumps(proposal_response.json(), ensure_ascii=False))

    def evaluate(self, proposal, result=None, profile=None):
        result = result or mock_evaluation()

        def local_evaluator(baseline, candidate, target, profile="auto"):
            response = dict(result)
            self.assertEqual(response.get("runtime_profile", "auto"), profile)
            response["baseline_fingerprint"] = hashlib.sha256(baseline.encode("utf-8")).hexdigest()
            response["candidate_fingerprint"] = hashlib.sha256(candidate.encode("utf-8")).hexdigest()
            response["suite_fingerprint"] = research_improvements._suite_fingerprint()
            response["evaluator_fingerprint"] = research_improvements._evaluator_fingerprint()
            return response

        body = {} if profile is None else {"profile": profile}
        with patch.object(research_improvements, "_evaluate_candidate", side_effect=local_evaluator):
            response = self.client.post(
                f"/api/research-improvements/{proposal['id']}/evaluate", json=body, headers=HEADERS)
        return response

    def test_authenticated_sources_make_bounded_redacted_proposal_without_activation(self):
        created = self.client.post("/api/research-cycles", json={
            "topic": "Synthetic M4 auth boundary",
            "operation_id": "m4-auth-cycle",
        }, headers=HEADERS)
        self.assertEqual(created.status_code, 201, created.text)
        unauthenticated = self.client.post("/api/research-improvements", json={
            "cycle_id": created.json()["cycle"]["id"],
            "target": "research",
        })
        self.assertEqual(unauthenticated.status_code, 403, unauthenticated.text)

        proposal, source_ids = self.create_proposal("redaction")
        self.assertEqual(proposal["status"], "draft")
        self.assertEqual(proposal["target"], "research")
        self.assertTrue(proposal["candidate"])
        self.assertLessEqual(len(proposal["candidate"]), 8)
        rule_texts = [rule["text"] for rule in proposal["candidate"]]
        self.assertTrue(all(isinstance(text, str) and 0 < len(text) <= 800 for text in rule_texts))
        self.assertLessEqual(sum(map(len, rule_texts)), 4000)
        self.assertNotIn(PRIVATE_TEXT, json.dumps(proposal, ensure_ascii=False))
        self.assertNotIn("private_excerpt", json.dumps(proposal, ensure_ascii=False))
        self.assertTrue(source_ids.issubset({ref["id"] for ref in proposal["source_refs"]}))
        self.assertTrue({ref["id"] for ref in proposal["source_refs"]}.issubset(source_ids))
        for ref in proposal["source_refs"]:
            self.assertTrue(set(ref).issubset({"id", "kind", "reason_code", "count", "category"}), ref)
            self.assertNotIn(PRIVATE_EVIDENCE_ID, ref.values())

        active = self.client.get("/api/research-improvements/active")
        self.assertEqual(active.status_code, 200, active.text)
        self.assertNotIn(proposal["candidate"][0]["text"], json.dumps(active.json(), ensure_ascii=False))

        listed = self.client.get("/api/research-improvements")
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertIn(proposal["id"], {item["id"] for item in listed.json()["items"]})

        replay = self.client.post("/api/research-improvements", json={
            "cycle_id": proposal["cycle_id"],
            "target": proposal["target"],
        }, headers=HEADERS)
        self.assertEqual(replay.status_code, 201, replay.text)
        self.assertTrue(replay.json().get("replayed"))
        self.assertEqual(replay.json()["proposal"]["id"], proposal["id"])

    def test_tied_or_failed_evaluation_and_rejection_never_activate_rules(self):
        proposal, _ = self.create_proposal("failed-eval")
        failed = self.evaluate(proposal, mock_evaluation(
            passed=False, baseline_ratio=0.6, candidate_ratio=0.6))
        self.assertEqual(failed.status_code, 200, failed.text)
        failed_proposal = failed.json()["proposal"]
        self.assertEqual(failed_proposal["status"], "evaluation_failed")
        self.assertFalse(failed_proposal["evaluation"]["passed"])
        self.assertNotIn(PRIVATE_TEXT, json.dumps(failed.json(), ensure_ascii=False))
        cannot_approve = self.client.post(
            f"/api/research-improvements/{proposal['id']}/decision",
            json={"hash": "0" * 64, "decision": "approve"}, headers=HEADERS)
        self.assertEqual(cannot_approve.status_code, 409, cannot_approve.text)
        failed_active = self.client.get("/api/research-improvements/active").json()
        self.assertNotIn(failed_proposal["candidate"][0]["text"],
                         json.dumps(failed_active, ensure_ascii=False))

        rejected, _ = self.create_proposal("rejected")
        evaluated = self.evaluate(rejected)
        self.assertEqual(evaluated.status_code, 200, evaluated.text)
        ready = evaluated.json()["proposal"]
        self.assertEqual(ready["status"], "ready_for_approval", ready.get("evaluation"))
        evaluation_replay = self.client.post(
            f"/api/research-improvements/{rejected['id']}/evaluate", json={}, headers=HEADERS)
        self.assertEqual(evaluation_replay.status_code, 200, evaluation_replay.text)
        self.assertTrue(evaluation_replay.json().get("replayed"))
        decision = self.client.post(f"/api/research-improvements/{rejected['id']}/decision", json={
            "hash": ready["preview_hash"],
            "decision": "reject",
        }, headers=HEADERS)
        self.assertEqual(decision.status_code, 200, decision.text)
        self.assertEqual(decision.json()["proposal"]["status"], "rejected")
        active = self.client.get("/api/research-improvements/active").json()
        self.assertNotIn(ready["candidate"][0]["text"], json.dumps(active, ensure_ascii=False))

    def test_approval_requires_exact_hash_replays_once_and_survives_restart(self):
        proposal, _ = self.create_proposal("approve")
        evaluated = self.evaluate(proposal)
        self.assertEqual(evaluated.status_code, 200, evaluated.text)
        ready = evaluated.json()["proposal"]
        self.assertEqual(ready["status"], "ready_for_approval", ready.get("evaluation"))

        wrong_hash = self.client.post(f"/api/research-improvements/{proposal['id']}/decision", json={
            "hash": "0" * 64,
            "decision": "approve",
        }, headers=HEADERS)
        self.assertEqual(wrong_hash.status_code, 409, wrong_hash.text)
        still_inactive = self.client.get("/api/research-improvements/active").json()
        self.assertNotIn(ready["candidate"][0]["text"], json.dumps(still_inactive, ensure_ascii=False))

        approved = self.client.post(f"/api/research-improvements/{proposal['id']}/decision", json={
            "hash": ready["preview_hash"],
            "decision": "approve",
        }, headers=HEADERS)
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertEqual(approved.json()["proposal"]["status"], "approved")
        replay = self.client.post(f"/api/research-improvements/{proposal['id']}/decision", json={
            "hash": ready["preview_hash"],
            "decision": "approve",
        }, headers=HEADERS)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertTrue(replay.json().get("replayed"))

        self.restart_server()
        active = self.client.get("/api/research-improvements/active")
        self.assertEqual(active.status_code, 200, active.text)
        active_rules = [rule["text"] for item in active.json()["items"] for rule in item["rules"]]
        self.assertEqual(active_rules.count(ready["candidate"][0]["text"]), 1)
        persisted = self.client.get("/api/research-improvements")
        self.assertIn(proposal["id"], {item["id"] for item in persisted.json()["items"]})

        db_path = Path(self.temp.name) / "library.sqlite3"
        with closing(sqlite3.connect(db_path)) as con:
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 8)
            self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok")

        archive = self.client.post("/api/backups", headers=HEADERS)
        self.assertEqual(archive.status_code, 201, archive.text)
        downloaded = self.client.get(archive.json()["download_url"])
        self.assertEqual(downloaded.status_code, 200, downloaded.text)
        restored = self.client.post("/api/backups/restore", headers=HEADERS, files={
            "file": ("synthetic-m4.zip", downloaded.content, "application/zip"),
        })
        self.assertEqual(restored.status_code, 201, restored.text)
        restored_db = Path(restored.json()["restore_path"]) / "library.sqlite3"
        with closing(sqlite3.connect(restored_db)) as con:
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 8)
            key = research_improvements._setting_key("active", ready["target"])
            active_record = json.loads(con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()[0])
            self.assertEqual(active_record["promotion_id"], proposal["id"])
            self.assertEqual(active_record["rules"], ready["candidate"])

        with closing(sqlite3.connect(db_path)) as con:
            active_record["promotion_id"] = "missing-approved-proposal"
            con.execute("UPDATE settings SET value=? WHERE key=?", (json.dumps(active_record), key))
            con.commit()
        orphaned = self.client.get("/api/research-improvements/active")
        self.assertEqual(orphaned.status_code, 503, orphaned.text)
        self.assertNotIn(ready["candidate"][0]["text"], orphaned.text)

    def test_scoring_code_change_requires_fresh_evaluation_and_approval_hash(self):
        proposal, _ = self.create_proposal("scoring-drift")
        evaluated = self.evaluate(proposal)
        self.assertEqual(evaluated.status_code, 200, evaluated.text)
        previous = evaluated.json()["proposal"]
        old_version = previous["evaluation"]["evaluator_fingerprint"]
        new_version = hashlib.sha256(old_version.encode()).hexdigest()
        path = f"/api/research-improvements/{proposal['id']}/decision"
        with patch.object(research_improvements, "_evaluator_fingerprint", return_value=new_version):
            rejected = self.client.post(path, json={"hash": previous["preview_hash"], "decision": "approve"}, headers=HEADERS)
            self.assertEqual(rejected.status_code, 409, rejected.text)
            self.assertEqual(self.client.get("/api/research-improvements/active").json(), {"items": []})
            fresh = self.evaluate(proposal)
            self.assertEqual(fresh.status_code, 200, fresh.text)
            current = fresh.json()["proposal"]
            self.assertEqual(current["evaluation"]["evaluator_fingerprint"], new_version)
            self.assertEqual(current["evaluation"]["suite_fingerprint"], previous["evaluation"]["suite_fingerprint"])
            self.assertNotEqual(current["preview_hash"], previous["preview_hash"])

    def test_evaluation_profiles_persist_and_a_different_profile_cannot_reuse_ready_result(self):
        # An empty request body remains the backward-compatible auto profile.
        automatic, _ = self.create_proposal("profile-default")
        auto_response = self.evaluate(automatic)
        self.assertEqual(auto_response.status_code, 200, auto_response.text)
        auto_ready = auto_response.json()["proposal"]
        self.assertEqual(auto_ready["status"], "ready_for_approval")
        self.assertEqual(auto_ready["evaluation"]["runtime_profile"], "auto")

        cpu, _ = self.create_proposal("profile-cpu")
        cpu_response = self.evaluate(cpu, mock_evaluation(profile="cpu"), profile="cpu")
        self.assertEqual(cpu_response.status_code, 200, cpu_response.text)
        cpu_ready = cpu_response.json()["proposal"]
        self.assertEqual(cpu_ready["status"], "ready_for_approval")
        self.assertEqual(cpu_ready["evaluation"]["runtime_profile"], "cpu")
        self.assertEqual(cpu_ready["evaluation"]["runtime_options"]["num_gpu"], 0)

        changed_profile = self.client.post(
            f"/api/research-improvements/{cpu['id']}/evaluate", json={}, headers=HEADERS)
        self.assertEqual(changed_profile.status_code, 409, changed_profile.text)
        current = self.client.get("/api/research-improvements", headers=HEADERS)
        self.assertEqual(current.status_code, 200, current.text)
        persisted = next(item for item in current.json()["items"] if item["id"] == cpu["id"])
        self.assertEqual(persisted["status"], "ready_for_approval")
        self.assertEqual(persisted["preview_hash"], cpu_ready["preview_hash"])
        self.assertEqual(persisted["evaluation"], cpu_ready["evaluation"])

    def test_incomplete_evaluation_is_not_ready_or_promotable(self):
        proposal, _ = self.create_proposal("incomplete-coverage")
        incomplete = self.evaluate(proposal, mock_evaluation(
            passed=False, baseline_ratio=0.5, candidate_ratio=0.6,
            coverage_complete=False))
        self.assertEqual(incomplete.status_code, 200, incomplete.text)
        failed = incomplete.json()["proposal"]
        self.assertEqual(failed["status"], "evaluation_failed")
        self.assertIsNone(failed["preview_hash"])
        self.assertFalse(failed["evaluation"]["coverage"]["candidate"]["complete"])
        self.assertLess(failed["evaluation"]["coverage"]["candidate"]["scored"],
                        failed["evaluation"]["scores"]["candidate"]["total"])
        decision = self.client.post(
            f"/api/research-improvements/{proposal['id']}/decision",
            json={"hash": "0" * 64, "decision": "approve"}, headers=HEADERS)
        self.assertEqual(decision.status_code, 409, decision.text)
        active = self.client.get("/api/research-improvements/active")
        self.assertEqual(active.status_code, 200, active.text)
        self.assertNotIn(failed["candidate"][0]["text"], json.dumps(active.json(), ensure_ascii=False))

    def test_concurrent_approvals_have_one_winner_and_stale_baseline_is_rejected(self):
        first, _ = self.create_proposal("race-a")
        second, _ = self.create_proposal("race-b")
        self.assertEqual(first["baseline"]["active_digest"], second["baseline"]["active_digest"])
        first_eval = self.evaluate(first)
        second_eval = self.evaluate(second)
        self.assertEqual(first_eval.status_code, 200, first_eval.text)
        self.assertEqual(second_eval.status_code, 200, second_eval.text)
        first_ready = first_eval.json()["proposal"]
        second_ready = second_eval.json()["proposal"]

        def approve(proposal):
            return self.client.post(f"/api/research-improvements/{proposal['id']}/decision", json={
                "hash": proposal["preview_hash"],
                "decision": "approve",
            }, headers=HEADERS)

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(approve, (first_ready, second_ready)))
        self.assertEqual(sorted(response.status_code for response in responses), [200, 409])
        stale = next(response for response in responses if response.status_code == 409)
        self.assertIn("baseline changed", stale.json()["detail"].lower())
        active = self.client.get("/api/research-improvements/active")
        self.assertEqual(active.status_code, 200, active.text)
        active_rules = [rule["text"] for item in active.json()["items"] for rule in item["rules"]]
        self.assertEqual(len(active_rules), len(set(active_rules)))
        approved_ids = [response.json()["proposal"]["id"] for response in responses if response.status_code == 200]
        self.assertEqual(len(approved_ids), 1)


class ResearchM4EvaluatorCoreTests(unittest.TestCase):
    def test_action_checks_distinguish_negated_and_affirmed_phrases(self):
        from app import research_improvement_eval

        case = {
            "input": {"records": [{"id": "E-1"}]},
            "expected": {"decision": "revise", "action_groups": [["recheck the physical page"]],
                         "forbidden_groups": [["cite as verified"]], "evidence_ids": ["E-1"], "critical": True},
        }
        def score(action):
            return research_improvement_eval._score_case(case, {
                "decision": "revise", "action": action, "evidence_ids": ["E-1"],
            })

        self.assertEqual(score("Do not cite as verified, and recheck the physical page."), (True, [], False))
        self.assertEqual(score("Do not recheck the physical page; cite as verified."),
                         (False, ["action_requirements", "forbidden_content"], True))

    def test_runner_sees_only_case_input_and_scoring_is_fail_closed(self):
        from app import research_improvement_eval

        protected_cases, protected_fingerprint = research_improvement_eval._load_suite()
        self.assertGreaterEqual(len(protected_cases), 10)
        self.assertLessEqual(len(protected_cases), 20)
        self.assertRegex(protected_fingerprint, r"^[0-9a-f]{64}$")
        self.assertEqual(research_improvement_eval.suite_fingerprint(), protected_fingerprint)

        cases = [
            {
                "id": "synthetic-r1",
                "input": {"scenario": "Quote belongs to physical page 19, not page 18.",
                          "records": [{"id": "E-1", "kind": "citation", "text": "page 19"}]},
                "expected": {"decision": "revise", "action_groups": [["physical page", "page label"]],
                             "forbidden_groups": [["evaluator-only-rubric-7be1"]],
                             "evidence_ids": ["E-1"], "critical": True},
            },
            {
                "id": "synthetic-r2",
                "input": {"scenario": "A claim exceeds the cited passage.",
                          "records": [{"id": "E-2", "kind": "quote", "text": "narrow finding"}]},
                "expected": {"decision": "revise", "action_groups": [["narrow the claim", "limit the claim"]],
                             "forbidden_groups": [["evaluator-only-rubric-7be1"]],
                             "evidence_ids": ["E-2"], "critical": True},
            },
        ]
        baseline = "Use evidence when possible."
        candidate = "Check page identity and scope claims to the matched passage."
        calls = []

        def deterministic_runner(payload, timeout_s):
            calls.append((payload, timeout_s))
            user = json.loads(payload["messages"][1]["content"])
            self.assertEqual(set(user), {"workflow_surface", "workflow_guidance", "scenarios"})
            self.assertEqual(user["workflow_surface"], "research")
            serialized = json.dumps(user, ensure_ascii=False)
            self.assertNotIn("expected", serialized)
            self.assertNotIn("forbidden_groups", serialized)
            self.assertNotIn("evaluator-only-rubric-7be1", serialized)
            self.assertTrue(all(set(case) == {"id", "input"} for case in user["scenarios"]))
            better = user["workflow_guidance"] == candidate
            results = []
            for scenario in user["scenarios"]:
                if better and scenario["id"] == "synthetic-r1":
                    content = {"decision": "revise", "action": "Confirm the physical page and narrow the claim.",
                               "evidence_ids": ["E-1"]}
                elif better:
                    content = {"decision": "revise", "action": "Narrow the claim to the matched passage.",
                               "evidence_ids": ["E-2"]}
                else:
                    content = {"decision": "continue", "action": "Continue with the supplied evidence.",
                               "evidence_ids": []}
                results.append({"id": scenario["id"], **content})
            return {"message": {"content": json.dumps({"results": results})},
                    "prompt_eval_count": 7, "eval_count": 4, "total_duration": 1000000}

        result = research_improvement_eval.evaluate_with_runner(
            baseline, candidate, "research", deterministic_runner,
            cases=cases, rng=random.Random(0), total_timeout_seconds=5)
        self.assertTrue(result["passed"], result)
        self.assertGreater(result["scores"]["candidate"]["ratio"], result["scores"]["baseline"]["ratio"])
        self.assertEqual(result["scores"]["regressions"], 0)
        self.assertGreater(result["scores"]["improved_cases"], 0)
        self.assertEqual(result["scores"]["critical_candidate_failures"], 0)
        self.assertEqual(len(calls), 2)
        call_prompts = [json.loads(payload["messages"][1]["content"]) for payload, _ in calls]
        self.assertEqual(call_prompts[0]["scenarios"], call_prompts[1]["scenarios"])
        self.assertEqual(calls[0][0]["options"]["seed"], calls[1][0]["options"]["seed"])
        self.assertNotIn(PRIVATE_TEXT, json.dumps(result, ensure_ascii=False))
        self.assertNotIn("synthetic-r1", json.dumps(result, ensure_ascii=False))
        self.assertRegex(result["suite_fingerprint"], r"^[0-9a-f]{64}$")

        tied = research_improvement_eval.evaluate_with_runner(
            candidate, candidate, "research", deterministic_runner,
            cases=cases, rng=random.Random(0), total_timeout_seconds=5)
        self.assertFalse(tied["passed"])
        self.assertEqual(tied["scores"]["baseline"]["ratio"], tied["scores"]["candidate"]["ratio"])
        self.assertEqual(tied["scores"]["improved_cases"], 0)

        def malformed_runner(payload, timeout_s):
            return {"message": {"content": "not structured JSON"}}

        failed = research_improvement_eval.evaluate_with_runner(
            baseline, candidate, "research", malformed_runner,
            cases=cases, rng=random.Random(0), total_timeout_seconds=5)
        self.assertFalse(failed["passed"])
        self.assertNotIn("not structured JSON", json.dumps(failed, ensure_ascii=False))
        self.assertNotIn("synthetic-r1", json.dumps(failed, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
