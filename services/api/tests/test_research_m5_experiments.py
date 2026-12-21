"""M5 locked experiment execution, provenance, restart, and report contracts.

All library state is isolated in a temporary directory. Literature calls are
mocked, and the only real execution uses the existing small CPU mean baseline.
"""
import hashlib
import hmac
import io
import json
import math
import os
import sys
import tempfile
import threading
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import experiment_runner, research_experiments, scholarly, storage
from app.main import app


HEADERS = {"X-EasyResearch": "1"}
OWNER = "d" * 64
INITIAL_SEARCHES = (
    ("synthetic CPU mean query alpha", "W901"),
    ("synthetic CPU mean query beta", "W902"),
    ("synthetic CPU mean query gamma", "W903"),
)
PLAN_FIELDS = {
    "hypothesis": "A synthetic feature reduces measured test RMSE.",
    "baseline": "Compare against the unchanged training mean predictor.",
    "metrics": ["test_rmse"],
    "data": "Use the fixed synthetic values stored in this locked plan.",
    "expected_results": "Mean test RMSE stays below the predeclared limit.",
    "failure_criteria": "Reject if mean test RMSE exceeds the predeclared limit.",
}
SMALL_VALUES = [1.0, 2.0, 3.0, 4.0, 5.0, 8.0]
EXECUTION = {
    "kind": "cpu_train_mean_v1",
    "values": SMALL_VALUES,
    "seeds": [7, 11],
    "max_test_rmse": 100.0,
}


def canonical_hash(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class ResearchM5ExperimentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="easyresearch-m5-")
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"EASYRESEARCH_DATA_DIR": self.temp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.close_client)
        self.provider_responses = []
        self.provider_calls = []
        scholarly.clear_openalex_cache()
        scholarly._budget = None
        self.openalex_patch = patch.object(scholarly, "_get", side_effect=self.fake_get)
        self.openalex_patch.start()
        self.addCleanup(self.openalex_patch.stop)

    def close_client(self):
        if self.client is not None:
            self.client.__exit__(None, None, None)
            self.client = None

    def restart_server(self, data_dir=None):
        self.close_client()
        if data_dir is not None:
            os.environ["EASYRESEARCH_DATA_DIR"] = str(data_dir)
        self.client = TestClient(app)
        self.client.__enter__()

    def fake_get(self, source, url, headers=None, *, allow_redirects=True):
        self.provider_calls.append((source, url, allow_redirects))
        body = self.provider_responses.pop(0) if self.provider_responses else self.openalex_result("W990")
        if isinstance(body, BaseException):
            raise body
        return body

    @staticmethod
    def openalex_result(work_id):
        return json.dumps({"results": [{
            "id": f"https://openalex.org/{work_id}",
            "display_name": f"Synthetic M5 result {work_id}",
            "publication_year": 2025,
            "doi": None,
            "authorships": [],
            "abstract_inverted_index": {"Synthetic": [0], "M5": [1], "result": [2]},
            "best_oa_location": None,
        }]}).encode("utf-8")

    def queue_search_result(self, work_id):
        self.provider_responses.append(self.openalex_result(work_id))

    def create_cycle(self, operation_id="m5-cycle-create", topic="Synthetic M5 cycle"):
        response = self.client.post("/api/research-cycles", json={
            "topic": topic, "operation_id": operation_id,
        }, headers=HEADERS)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["cycle"]["id"]

    def plan(self, execution=None, *, metrics=None):
        result = {**PLAN_FIELDS, "metrics": list(metrics if metrics is not None else PLAN_FIELDS["metrics"])}
        if execution is not None:
            result["execution"] = execution
        return result

    def save_plan(self, cycle_id, plan, *, operation_id="m5-plan-lock", revision=0, lock=True):
        return self.client.post(f"/api/research-cycles/{cycle_id}/experiment-plan", json={
            "operation_id": operation_id, "expected_revision": revision,
            "plan": plan, "lock": lock,
        }, headers=HEADERS)

    def lock_execution_plan(self, cycle_id, *, execution=None, operation_id="m5-plan-lock"):
        response = self.save_plan(cycle_id, self.plan(execution or EXECUTION), operation_id=operation_id)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["plan"]

    def get_runs(self, cycle_id):
        response = self.client.get(f"/api/research-cycles/{cycle_id}/experiment-runs")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def start_run(self, cycle_id, preview, *, operation_id="m5-run-op", **extra):
        body = {
            "operation_id": operation_id,
            "plan_hash": preview["plan_hash"],
            "preview_hash": preview["preview_hash"],
            **extra,
        }
        return self.client.post(f"/api/research-cycles/{cycle_id}/experiment-runs",
                                json=body, headers=HEADERS)

    def set_policy(self, mode="mostly_automatic"):
        current = self.client.get("/api/research-gate-policy")
        self.assertEqual(current.status_code, 200, current.text)
        updated = self.client.put("/api/research-gate-policy", json={
            "mode": mode, "overrides": {}, "expected_revision": current.json()["revision"],
        }, headers=HEADERS)
        self.assertEqual(updated.status_code, 200, updated.text)

    def workflow(self, cycle_id):
        response = self.client.get(f"/api/research-cycles/{cycle_id}/workflow")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["state"]

    def submit(self, cycle_id, operation_id, artifact):
        state = self.workflow(cycle_id)
        if (artifact.get("verdict") == "pass" and artifact.get("verifier_run_id")
                and "verifier_receipt" not in artifact):
            artifact = self.with_verifier_receipt(cycle_id, state["revision"], artifact)
        response = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
            "action": "submit", "operation_id": operation_id,
            "expected_revision": state["revision"], "artifact": artifact,
            "owner": OWNER,
        }, headers=HEADERS)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["state"]

    @staticmethod
    def with_verifier_receipt(cycle_id, revision, artifact):
        run_id = artifact["verifier_run_id"]
        content = json.dumps(["easyresearch-verifier-v1", cycle_id, revision, run_id],
                             ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        receipt = hmac.new(OWNER.encode("ascii"), content, hashlib.sha256).hexdigest()
        return {**artifact, "verifier_receipt": receipt}

    def decide(self, cycle_id, state, operation_id):
        response = self.client.post(f"/api/research-cycles/{cycle_id}/workflow/decision", json={
            "operation_id": operation_id,
            "expected_revision": state["revision"],
            "hash": state["pending"]["hash"], "decision": "approve",
        }, headers=HEADERS)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["state"]

    def commit_stage(self, cycle_id, operation_id, artifact):
        state = self.submit(cycle_id, operation_id, artifact)
        if state["phase"] == "awaiting_approval":
            state = self.decide(cycle_id, state, operation_id + "-approve")
        return state

    def make_synthetic_paper(self, suffix="m5"):
        pdf_data = f"%PDF-1.4\nsynthetic M5 source {suffix}; immutable fixture\n%%EOF\n".encode("utf-8")
        digest, size, key = storage.store_stream(io.BytesIO(pdf_data))
        paper_id = "synthetic-paper-m5-" + suffix
        file_id = "synthetic-file-m5-" + suffix
        with storage.transaction() as con:
            con.execute("INSERT INTO files(id,sha256,size,storage_key) VALUES(?,?,?,?)",
                        (file_id, digest, size, key))
            con.execute("INSERT INTO papers(id,file_id,title,page_count) VALUES(?,?,?,?)",
                        (paper_id, file_id, "Synthetic M5 citation fixture", 1))
            con.execute("INSERT INTO pages(paper_id,page_index,label,text,status) VALUES(?,?,?,?,?)",
                        (paper_id, 0, "1", "The synthetic feature reduces measured test RMSE.", "done"))
        return paper_id

    def approved_search(self, query, work_id):
        scholarly.clear_openalex_cache()
        self.queue_search_result(work_id)
        requested = self.client.post("/api/research-approvals", json={
            "action": "search_literature", "payload": {"q": query, "limit": 1}, "owner": OWNER,
        }, headers=HEADERS)
        self.assertEqual(requested.status_code, 201, requested.text)
        request_id = requested.json()["request_id"]
        preview = self.client.get(f"/api/research-approvals/{request_id}")
        self.assertEqual(preview.status_code, 200, preview.text)
        approved = self.client.post(f"/api/research-approvals/{request_id}/decision", json={
            "hash": preview.json()["hash"], "decision": "approve",
        }, headers=HEADERS)
        self.assertEqual(approved.status_code, 200, approved.text)
        redeemed = self.client.post(f"/api/research-approvals/{request_id}/redeem", json={
            "owner": OWNER,
        }, headers=HEADERS)
        self.assertEqual(redeemed.status_code, 200, redeemed.text)
        self.assertEqual(redeemed.json()["data"]["status"], "ok")
        return request_id

    def verification_artifact(self, hypothesis, evaluation_id, counter_work):
        counter_query = "synthetic M5 counter search " + evaluation_id
        counter_request = self.approved_search(counter_query, counter_work)
        criteria = [
            {"id": criterion_id, "verdict": "pass", "evidence_ids": ["synthetic-citation-m5"]}
            for criterion_id in ("C1", "C2", "C3", "C5", "C6")
        ]
        criteria.append({"id": "C4", "verdict": "pass",
                         "evidence_ids": [work_id for _, work_id in INITIAL_SEARCHES]})
        criteria.append({"id": "C7", "verdict": "pass", "evidence_ids": [counter_work]})
        return {
            "evaluation_id": evaluation_id,
            "verifier_run_id": f"synthetic-m5-verifier-{evaluation_id}",
            "hypothesis_id": hypothesis["hypothesis_id"],
            "verdict": "pass", "threshold": hypothesis["threshold"],
            "criteria": criteria,
            "nearest_prior_works": [
                {"work_id": work_id, "difference": f"Synthetic distinction for {work_id}."}
                for _, work_id in INITIAL_SEARCHES
            ],
            "counter_search_queries": [counter_query],
            "counter_search_request_ids": [counter_request],
        }

    def reach_managed_experiment_report(self, cycle_id):
        self.set_policy()
        started = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
            "action": "start", "operation_id": "m5-managed-start", "expected_revision": 0,
        }, headers=HEADERS)
        self.assertEqual(started.status_code, 200, started.text)
        self.commit_stage(cycle_id, "m5-managed-plan-search", {
            "queries": [query for query, _ in INITIAL_SEARCHES],
        })
        request_ids = [self.approved_search(query, work_id) for query, work_id in INITIAL_SEARCHES]
        searched = self.commit_stage(cycle_id, "m5-managed-search-results", {
            "request_ids": request_ids, "owner": OWNER,
        })
        self.assertEqual(searched["stage"], "close_reading")
        paper_id = self.make_synthetic_paper(cycle_id)
        read = self.commit_stage(cycle_id, "m5-managed-close-reading", {"citations": [{
            "id": "synthetic-citation-m5", "paper_id": paper_id, "page": 1,
            "quote": "The synthetic feature reduces measured test RMSE",
        }]})
        self.assertEqual(read["stage"], "hypothesis")
        hypothesis = {
            "hypothesis_id": "synthetic-hypothesis-m5",
            "claim": PLAN_FIELDS["hypothesis"],
            "evidence_ids": ["synthetic-citation-m5"],
            "metric": "test_rmse", "threshold": EXECUTION["max_test_rmse"],
        }
        verified_stage = self.commit_stage(cycle_id, "m5-managed-hypothesis", hypothesis)
        self.assertEqual(verified_stage["stage"], "verification")
        first = self.commit_stage(cycle_id, "m5-managed-verification-1",
                                  self.verification_artifact(hypothesis, "m5-evaluation-1", "W904"))
        self.assertEqual(first["stage"], "verification")
        verified = self.commit_stage(cycle_id, "m5-managed-verification-2",
                                     self.verification_artifact(hypothesis, "m5-evaluation-2", "W905"))
        self.assertEqual(verified["stage"], "contribution")
        self.commit_stage(cycle_id, "m5-managed-contribution", {
            "summary": "Verified evidence supports the synthetic RMSE hypothesis.",
        })
        managed_plan = self.plan(EXECUTION)
        plan_pending = self.submit(cycle_id, "m5-managed-experiment-plan", managed_plan)
        self.assertEqual(plan_pending["phase"], "awaiting_approval")
        locked = self.decide(cycle_id, plan_pending, "m5-managed-plan-lock")
        self.assertEqual(locked["stage"], "report")
        self.assertEqual(locked["phase"], "ready")
        saved_plan = self.client.get(f"/api/research-cycles/{cycle_id}/experiment-plan")
        self.assertEqual(saved_plan.status_code, 200, saved_plan.text)
        return saved_plan.json()["plan"]

    def test_locked_plan_preview_binds_exact_plan_and_preview_hashes(self):
        cycle_id = self.create_cycle()
        unlocked = self.save_plan(cycle_id, self.plan(EXECUTION),
                                  operation_id="m5-unlocked-plan", lock=False)
        self.assertEqual(unlocked.status_code, 200, unlocked.text)
        before_lock = self.get_runs(cycle_id)
        self.assertIsNone(before_lock["preview"])
        self.assertEqual(before_lock["runs"], [])
        denied = self.client.post(f"/api/research-cycles/{cycle_id}/experiment-runs", json={
            "operation_id": "m5-unlocked-run", "plan_hash": "0" * 64,
            "preview_hash": "0" * 64,
        }, headers=HEADERS)
        self.assertIn(denied.status_code, (409, 422), denied.text)

        locked = self.save_plan(cycle_id, self.plan(EXECUTION), operation_id="m5-lock-plan",
                                revision=1, lock=True)
        self.assertEqual(locked.status_code, 200, locked.text)
        saved = locked.json()["plan"]
        self.assertTrue(saved["locked"])
        self.assertEqual(saved["plan_hash"], canonical_hash(self.plan(EXECUTION)))

        first_preview = self.get_runs(cycle_id)["preview"]
        second_preview = self.get_runs(cycle_id)["preview"]
        self.assertEqual(first_preview, second_preview)
        self.assertEqual(first_preview["plan_id"], saved["id"])
        self.assertEqual(first_preview["plan_hash"], saved["plan_hash"])
        self.assertEqual(first_preview["execution"], EXECUTION)
        self.assertRegex(first_preview["preview_hash"], r"^[0-9a-f]{64}$")
        expected_code_hash = hashlib.sha256(experiment_runner.BASELINE_CODE.encode("utf-8")).hexdigest()
        self.assertEqual(first_preview["code_sha256"], expected_code_hash)
        self.assertEqual(first_preview["preview_hash"], canonical_hash({
            "plan_id": saved["id"], "plan_hash": saved["plan_hash"],
            "execution": EXECUTION, "code_sha256": expected_code_hash,
        }))

        for field, wrong in (("plan_hash", "0" * 64), ("preview_hash", "f" * 64)):
            body = {"operation_id": "m5-stale-" + field,
                    "plan_hash": first_preview["plan_hash"],
                    "preview_hash": first_preview["preview_hash"]}
            body[field] = wrong
            stale = self.client.post(f"/api/research-cycles/{cycle_id}/experiment-runs",
                                     json=body, headers=HEADERS)
            self.assertEqual(stale.status_code, 409, stale.text)
        extra_input = self.start_run(cycle_id, first_preview, operation_id="m5-injected-input",
                                     values=[9, 9], seeds=[99], code="print('unsafe')")
        self.assertEqual(extra_input.status_code, 422, extra_input.text)
        self.assertEqual(self.get_runs(cycle_id)["runs"], [])

    def test_execution_spec_rejects_nonfinite_invalid_bounds_and_wrong_metric(self):
        invalid_specs = [
            {**EXECUTION, "values": [1.0]},
            {**EXECUTION, "values": [float(index) for index in range(513)]},
            {**EXECUTION, "values": [True, 2.0]},
            {**EXECUTION, "values": [1.0, 1e101]},
            {**EXECUTION, "seeds": []},
            {**EXECUTION, "seeds": [1, 1]},
            {**EXECUTION, "seeds": [1, 2, 3, 4]},
            {**EXECUTION, "seeds": [1.5]},
            {**EXECUTION, "seeds": [2**32]},
            {**EXECUTION, "max_test_rmse": -0.01},
            {**EXECUTION, "max_test_rmse": 1e101},
            {**EXECUTION, "unrecognized": "must fail"},
        ]
        for index, execution in enumerate(invalid_specs):
            with self.subTest(execution=execution):
                cycle_id = self.create_cycle(operation_id=f"m5-invalid-cycle-{index}")
                body = {
                    "operation_id": f"m5-invalid-plan-{index}", "expected_revision": 0,
                    "plan": self.plan(execution), "lock": True,
                }
                response = self.client.post(
                    f"/api/research-cycles/{cycle_id}/experiment-plan",
                    json=body, headers=HEADERS,
                )
                self.assertEqual(response.status_code, 422, response.text)

        wrong_metric_cycle = self.create_cycle(operation_id="m5-wrong-metric-cycle")
        wrong_metric = self.save_plan(wrong_metric_cycle, self.plan(EXECUTION, metrics=["accuracy"]),
                                      operation_id="m5-wrong-metric-plan")
        self.assertEqual(wrong_metric.status_code, 422, wrong_metric.text)

        for index, field in enumerate(("values", "max_test_rmse")):
            with self.subTest(nonfinite_field=field):
                cycle_id = self.create_cycle(operation_id=f"m5-nonfinite-cycle-{index}")
                body = {
                    "operation_id": f"m5-nonfinite-plan-{index}", "expected_revision": 0,
                    "plan": self.plan(EXECUTION), "lock": True,
                }
                raw = json.dumps(body)
                if field == "values":
                    raw = raw.replace('"values": [1.0, 2.0, 3.0, 4.0, 5.0, 8.0]',
                                      '"values": [1.0, 1e309]')
                else:
                    raw = raw.replace('"max_test_rmse": 100.0', '"max_test_rmse": 1e309')
                response = self.client.post(
                    f"/api/research-cycles/{cycle_id}/experiment-plan",
                    content=raw, headers={**HEADERS, "Content-Type": "application/json"},
                )
                self.assertEqual(response.status_code, 422, response.text)

    def test_legacy_literalless_plan_hash_retry_and_read_contract_is_preserved(self):
        cycle_id = self.create_cycle()
        legacy_plan = self.plan(metrics=["accuracy", "latency"])
        saved = self.save_plan(cycle_id, legacy_plan, operation_id="m5-legacy-lock")
        self.assertEqual(saved.status_code, 200, saved.text)
        plan_view = saved.json()["plan"]
        self.assertEqual(plan_view["plan"], legacy_plan)
        self.assertTrue(plan_view["locked"])
        self.assertEqual(plan_view["plan_hash"], canonical_hash(legacy_plan))

        replay = self.save_plan(cycle_id, legacy_plan, operation_id="m5-legacy-lock")
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertTrue(replay.json()["replayed"])
        self.assertEqual(replay.json()["plan"]["plan_hash"], plan_view["plan_hash"])
        read = self.client.get(f"/api/research-cycles/{cycle_id}/experiment-plan")
        self.assertEqual(read.status_code, 200, read.text)
        self.assertEqual(read.json()["plan"]["plan"], legacy_plan)
        run_state = self.get_runs(cycle_id)
        self.assertIsNone(run_state["preview"])
        self.assertEqual(run_state["runs"], [])
        refused = self.client.post(f"/api/research-cycles/{cycle_id}/experiment-runs", json={
            "operation_id": "m5-legacy-run", "plan_hash": plan_view["plan_hash"],
            "preview_hash": "0" * 64,
        }, headers=HEADERS)
        self.assertIn(refused.status_code, (409, 422), refused.text)

    def test_actual_small_cpu_baseline_run_persists_seed_metrics_and_provenance(self):
        cycle_id = self.create_cycle()
        plan = self.lock_execution_plan(cycle_id)
        preview = self.get_runs(cycle_id)["preview"]
        self.assertEqual(preview["plan_hash"], plan["plan_hash"])
        created = self.start_run(cycle_id, preview, operation_id="m5-real-cpu-run")
        self.assertEqual(created.status_code, 200, created.text)
        response = created.json()
        self.assertFalse(response["replayed"])
        run = response["run"]
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["plan_id"], plan["id"])
        self.assertEqual(run["plan_hash"], plan["plan_hash"])
        self.assertEqual(run["preview_hash"], preview["preview_hash"])
        self.assertEqual(run["code_sha256"], preview["code_sha256"])
        self.assertRegex(run["data_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(run["metric"], "test_rmse")
        self.assertEqual(run["threshold"], EXECUTION["max_test_rmse"])
        self.assertEqual(run["outcome"], "within_threshold")
        self.assertTrue(math.isfinite(run["mean_test_rmse"]))
        self.assertLessEqual(run["mean_test_rmse"], EXECUTION["max_test_rmse"])
        self.assertEqual({item["seed"] for item in run["seed_results"]}, set(EXECUTION["seeds"]))
        self.assertTrue(all(item["status"] == "completed" and math.isfinite(item["test_rmse"])
                            for item in run["seed_results"]))
        self.assertNotIn("values", run)
        self.assertNotIn("stdout", run)
        self.assertNotIn("stderr", run)

        replay = self.start_run(cycle_id, preview, operation_id="m5-real-cpu-run")
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertTrue(replay.json()["replayed"])
        self.assertEqual(replay.json()["run"]["id"], run["id"])
        self.assertEqual(len(self.get_runs(cycle_id)["runs"]), 1)

    def test_concurrent_retry_and_server_restart_reuse_one_durable_attempt(self):
        cycle_id = self.create_cycle()
        self.lock_execution_plan(cycle_id)
        preview = self.get_runs(cycle_id)["preview"]
        entered_runner, finish_runner = threading.Event(), threading.Event()
        real_runner = experiment_runner.run_baseline
        calls = []

        def held_runner(values, seed, timeout=10):
            calls.append(seed)
            result = real_runner(values, seed, timeout)
            entered_runner.set()
            if not finish_runner.wait(10):
                raise TimeoutError("test did not release the held CPU run")
            return result

        request_body = {
            "operation_id": "m5-concurrent-operation",
            "plan_hash": preview["plan_hash"], "preview_hash": preview["preview_hash"],
        }
        held_mock = Mock(side_effect=held_runner)
        with (
            patch.object(experiment_runner, "run_baseline", new=held_mock),
            patch.object(research_experiments, "_TRUSTED_RUN_BASELINE", new=held_mock),
        ):
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(self.client.post,
                                    f"/api/research-cycles/{cycle_id}/experiment-runs",
                                    json=request_body, headers=HEADERS)
                self.assertTrue(entered_runner.wait(5), "first request never entered CPU runner")
                duplicate = self.client.post(f"/api/research-cycles/{cycle_id}/experiment-runs",
                                             json=request_body, headers=HEADERS)
                self.assertIn(duplicate.status_code, (200, 201), duplicate.text)
                in_flight = self.get_runs(cycle_id)["runs"]
                self.assertEqual(len(in_flight), 1)
                self.assertEqual(in_flight[0]["status"], "running")
                finish_runner.set()
                original = first.result(timeout=15)
        self.assertEqual(original.status_code, 200, original.text)
        self.assertEqual(len(calls), len(EXECUTION["seeds"]))
        self.assertEqual(len(self.get_runs(cycle_id)["runs"]), 1)
        run_id = original.json()["run"]["id"]

        self.restart_server()
        after_restart = self.get_runs(cycle_id)["runs"]
        self.assertEqual(len(after_restart), 1)
        self.assertEqual(after_restart[0]["id"], run_id)
        self.assertEqual(after_restart[0]["status"], "completed")
        replay = self.start_run(cycle_id, preview, operation_id="m5-concurrent-operation")
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertTrue(replay.json()["replayed"])
        self.assertEqual(replay.json()["run"]["id"], run_id)

    def test_crash_left_running_attempt_is_recovered_as_interrupted(self):
        cycle_id = self.create_cycle()
        self.lock_execution_plan(cycle_id)
        preview = self.get_runs(cycle_id)["preview"]
        request = research_experiments.ExperimentRunRequest(
            operation_id="m5-crash-run", plan_hash=preview["plan_hash"],
            preview_hash=preview["preview_hash"],
        )
        digest = research_experiments._request_digest(request)
        replay, reservation = research_experiments._reserve_run(cycle_id, request, digest)
        self.assertIsNone(replay)
        self.assertIsNotNone(reservation)
        run, _execution = reservation
        with research_experiments._state_lock:
            research_experiments._active_run_ids.discard(run["id"])

        recovered = self.get_runs(cycle_id)["runs"]
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0]["status"], "interrupted")
        self.assertEqual(recovered[0]["failure_reason"], "process_restarted")
        self.assertEqual(recovered[0]["plan_hash"], preview["plan_hash"])
        self.assertEqual(recovered[0]["preview_hash"], preview["preview_hash"])
        replay = self.start_run(cycle_id, preview, operation_id="m5-crash-run")
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertTrue(replay.json()["replayed"])
        self.assertEqual(replay.json()["run"]["status"], "interrupted")
        self.assertEqual(len(self.get_runs(cycle_id)["runs"]), 1)

    def test_v8_backup_restore_keeps_completed_execution_readable(self):
        cycle_id = self.create_cycle()
        plan = self.lock_execution_plan(cycle_id)
        preview = self.get_runs(cycle_id)["preview"]
        created = self.start_run(cycle_id, preview, operation_id="m5-backup-run")
        self.assertEqual(created.status_code, 200, created.text)
        run_id = created.json()["run"]["id"]
        backup = self.client.post("/api/backups", headers=HEADERS)
        self.assertEqual(backup.status_code, 201, backup.text)
        downloaded = self.client.get(backup.json()["download_url"])
        self.assertEqual(downloaded.status_code, 200, downloaded.text)
        with zipfile.ZipFile(io.BytesIO(downloaded.content)) as archive:
            self.assertIsNone(archive.testzip())
            database = Path(self.temp.name) / "m5-backup.sqlite3"
            database.write_bytes(archive.read("library.sqlite3"))
        import sqlite3
        from contextlib import closing
        # closing() is needed: sqlite3's own context manager only commits, and an
        # open handle keeps Windows from deleting the temporary folder.
        with closing(sqlite3.connect(Path(self.temp.name) / "library.sqlite3")) as live:
            self.assertEqual(live.execute("PRAGMA user_version").fetchone()[0], 8)
        restored = self.client.post("/api/backups/restore", headers=HEADERS,
                                    files={"file": ("synthetic-m5-backup.zip", downloaded.content,
                                                    "application/zip")})
        self.assertEqual(restored.status_code, 201, restored.text)
        restored_root = Path(restored.json()["restore_path"])
        with closing(sqlite3.connect(str(restored_root / "library.sqlite3"))) as restored_db:
            self.assertEqual(restored_db.execute("PRAGMA user_version").fetchone()[0], 8)
        self.restart_server(restored_root)
        persisted = self.get_runs(cycle_id)
        self.assertEqual(persisted["preview"]["plan_hash"], plan["plan_hash"])
        restored_runs = persisted["runs"]
        self.assertEqual(len(restored_runs), 1)
        self.assertEqual(restored_runs[0]["id"], run_id)
        self.assertEqual(restored_runs[0]["status"], "completed")
        self.assertRegex(restored_runs[0]["data_sha256"], r"^[0-9a-f]{64}$")

    def test_managed_report_requires_and_derives_receipt_from_actual_run(self):
        cycle_id = self.create_cycle(operation_id="m5-managed-report-cycle")
        plan = self.reach_managed_experiment_report(cycle_id)
        run_preview = self.get_runs(cycle_id)["preview"]
        self.assertEqual(run_preview["plan_id"], plan["id"])
        run_response = self.start_run(cycle_id, run_preview, operation_id="m5-managed-report-run")
        self.assertEqual(run_response.status_code, 200, run_response.text)
        run = run_response.json()["run"]
        self.assertEqual(run["status"], "completed")

        report_state = self.workflow(cycle_id)
        self.assertEqual(report_state["stage"], "report")
        self.assertEqual(report_state["phase"], "ready")
        missing_run = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
            "action": "submit", "operation_id": "m5-managed-report-wrong-run",
            "expected_revision": report_state["revision"],
            "artifact": {"summary": "Synthetic report.", "run_id": "unknown-run"},
        }, headers=HEADERS)
        self.assertEqual(missing_run.status_code, 409, missing_run.text)

        report = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
            "action": "submit", "operation_id": "m5-managed-report-submit",
            "expected_revision": report_state["revision"],
            "artifact": {
                "summary": "The recorded CPU run was compared with the locked threshold.",
                "run_id": run["id"],
                "metrics": {"test_rmse": -999},
                "evaluation": {"outcome": "within_threshold"},
            },
        }, headers=HEADERS)
        self.assertEqual(report.status_code, 200, report.text)
        saved = report.json()["state"]["artifacts"]["report"]
        self.assertEqual(saved["summary"], "The recorded CPU run was compared with the locked threshold.")
        self.assertEqual(saved["run"]["run_id"], run["id"])
        self.assertEqual(saved["run"]["plan_id"], plan["id"])
        self.assertEqual(saved["run"]["plan_hash"], plan["plan_hash"])
        self.assertEqual(saved["run"]["status"], "completed")
        self.assertEqual(saved["run"]["metrics"]["test_rmse"], run["mean_test_rmse"])
        self.assertNotEqual(saved["run"]["metrics"]["test_rmse"], -999)
        self.assertEqual(saved["run"]["evaluation"]["threshold"], EXECUTION["max_test_rmse"])
        self.assertEqual(saved["run"]["evaluation"]["outcome"], "within_threshold")
        self.assertEqual([item["seed"] for item in saved["run"]["seed_results"]], EXECUTION["seeds"])
        self.assertNotIn("values", saved["run"])
        self.assertNotIn("stdout", saved["run"])

    def test_managed_report_accepts_failed_and_interrupted_terminal_attempts(self):
        for terminal_status in ("failed", "interrupted"):
            with self.subTest(terminal_status=terminal_status):
                cycle_id = self.create_cycle(operation_id=f"m5-managed-{terminal_status}-cycle")
                self.reach_managed_experiment_report(cycle_id)
                preview = self.get_runs(cycle_id)["preview"]

                if terminal_status == "failed":
                    failed_result = {
                        "status": "failed", "exit_code": 1, "started_at": "2026-11-28T00:00:00+00:00",
                        "finished_at": "2026-11-28T00:00:01+00:00", "duration_seconds": 1.0,
                        "stdout": "", "stderr": "synthetic failure detail",
                        "output_truncated": {"stdout": False, "stderr": False},
                    }
                    with patch.object(experiment_runner, "_run", return_value=failed_result):
                        response = self.start_run(cycle_id, preview,
                                                  operation_id=f"m5-managed-{terminal_status}-run")
                    self.assertEqual(response.status_code, 200, response.text)
                    terminal_run = response.json()["run"]
                else:
                    request = research_experiments.ExperimentRunRequest(
                        operation_id=f"m5-managed-{terminal_status}-run",
                        plan_hash=preview["plan_hash"], preview_hash=preview["preview_hash"],
                    )
                    digest = research_experiments._request_digest(request)
                    replay, reservation = research_experiments._reserve_run(cycle_id, request, digest)
                    self.assertIsNone(replay)
                    self.assertIsNotNone(reservation)
                    pending_run, _execution = reservation
                    with research_experiments._state_lock:
                        research_experiments._active_run_ids.discard(pending_run["id"])
                    terminal_run = next(
                        item for item in self.get_runs(cycle_id)["runs"]
                        if item["id"] == pending_run["id"]
                    )

                self.assertEqual(terminal_run["status"], terminal_status)
                self.assertIsNone(terminal_run["mean_test_rmse"])
                self.assertIsNone(terminal_run["outcome"])
                report_state = self.workflow(cycle_id)
                report = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
                    "action": "submit", "operation_id": f"m5-managed-{terminal_status}-report",
                    "expected_revision": report_state["revision"],
                    "artifact": {"summary": "The terminal CPU attempt is recorded.",
                                 "run_id": terminal_run["id"]},
                }, headers=HEADERS)
                self.assertEqual(report.status_code, 200, report.text)
                receipt = report.json()["state"]["artifacts"]["report"]["run"]
                self.assertEqual(receipt["run_id"], terminal_run["id"])
                self.assertEqual(receipt["plan_hash"], preview["plan_hash"])
                self.assertEqual(receipt["status"], terminal_status)
                self.assertEqual(receipt["metrics"], {})
                self.assertEqual(receipt["evaluation"]["metric"], "test_rmse")
                self.assertEqual(receipt["evaluation"]["threshold"], EXECUTION["max_test_rmse"])
                self.assertIsNone(receipt["evaluation"]["outcome"])
                self.assertNotIn("stdout", receipt)
                self.assertNotIn("stderr", receipt)


    def test_failed_threshold_replans_runs_and_restores_both_versions(self):
        cycle = self.create_cycle()
        path = f"/api/research-cycles/{cycle}"
        with patch.dict(EXECUTION, max_test_rmse=0.0):
            original = self.reach_managed_experiment_report(cycle)
        preview = self.get_runs(cycle)["preview"]
        first = self.start_run(cycle, preview).json()["run"]
        self.assertEqual(first["outcome"], "exceeds_threshold")
        redesign = {"run_id": first["id"], "summary": "The baseline exceeded its bound.",
                    "next_experiment": "Check the high residual with a revised protocol."}
        self.submit(cycle, "initial-redesign", redesign)
        withdrawn = self.submit(cycle, "withdraw-redesign", {"return_to_report": True})
        self.assertEqual(withdrawn["stage"], "report")
        self.assertEqual(self.get_runs(cycle)["preview"]["plan_hash"], original["plan_hash"])
        state = self.submit(cycle, "replan", redesign)
        self.assertEqual(state["stage"], "experiment_plan")
        self.assertIsNone(self.get_runs(cycle)["preview"])
        self.assertEqual(self.start_run(cycle, preview, operation_id="stale").status_code, 409)
        unchanged = self.client.post(path + "/workflow", headers=HEADERS, json={
            "action": "submit", "artifact": {"plan": original["plan"]}, "operation_id": "same-plan",
            "expected_revision": state["revision"]})
        self.assertEqual(unchanged.status_code, 422)
        execution = dict(original["plan"]["execution"])
        image = os.environ.get("EASYRESEARCH_M5_DOCKER_TEST_IMAGE")
        if image:
            execution.update(kind="cpu_docker_predictions_v1", image_digest=image,
                             code="import json, statistics, sys\nd = json.load(sys.stdin)\n"
                                  "print(json.dumps({'predictions': [statistics.median(d['train_values'])] * d['test_count']}))")
        else:
            execution.update(seeds=[19, 31])
        pending = self.submit(cycle, "revised", {"plan": {**original["plan"], "execution": execution}})
        self.assertEqual(pending["phase"], "awaiting_approval")
        self.assertIsNone(self.get_runs(cycle)["preview"])
        self.decide(cycle, pending, "approve-new")
        second_plan = self.client.get(path + "/experiment-plan").json()["plan"]
        self.assertEqual(second_plan["revision"], 2)
        self.assertNotEqual(original["id"], second_plan["id"])
        self.assertEqual(self.start_run(cycle, preview, operation_id="old-hash").status_code, 409)
        second = self.start_run(cycle, self.get_runs(cycle)["preview"], operation_id="new-run").json()["run"]
        self.assertEqual(second["status"], "completed", second)
        report = self.submit(cycle, "final-report", {"run_id": second["id"], "summary": "Revised result."})
        comparison = report["artifacts"]["report"]["comparison"]
        self.assertEqual(comparison["previous_run_id"], first["id"])
        if image:
            self.assertEqual(comparison["status"], "comparable")
            self.assertEqual(comparison["delta"], second["mean_test_rmse"] - first["mean_test_rmse"])
            print("Synthetic same-condition mean test RMSE:",
                  first["mean_test_rmse"], "->", second["mean_test_rmse"], "delta", comparison["delta"])
        else:
            self.assertEqual(comparison["status"], "conditions_changed")
            self.assertNotIn("delta", comparison)
        backup = self.client.post("/api/backups", headers=HEADERS).json()
        downloaded = self.client.get(backup["download_url"])
        restored = self.client.post("/api/backups/restore", headers=HEADERS,
                                    files={"file": ("iteration.zip", downloaded.content, "application/zip")})
        self.assertEqual(restored.status_code, 201, restored.text)
        self.restart_server(Path(restored.json()["restore_path"]))
        self.assertEqual(self.client.get(path + "/experiment-plan").json()["plan"], second_plan)
        self.assertEqual({r["id"] for r in self.get_runs(cycle)["runs"]}, {first["id"], second["id"]})
        manuscript = self.client.get(path + "/manuscript")
        self.assertEqual(manuscript.status_code, 200, manuscript.text)
        self.assertIn(first["id"], manuscript.json()["markdown"])
        self.assertIn(second["id"], manuscript.json()["markdown"])


if __name__ == "__main__":
    unittest.main()
