"""A2/A3 regression contracts for cycle automation and generic metrics.

All cycle state lives in a temporary library. The workflow checkpoint is
synthetic and contains no private research material or external literature.
"""
import hashlib
import json
import os
import base64
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

API_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(API_ROOT))
sys.path.insert(0, str(TEST_ROOT))

from app import experiment_runner, research_experiments, storage  # noqa: E402
from app.main import app  # noqa: E402
import test_research_m5_experiments as m5  # noqa: E402


HEADERS = {"X-EasyResearch": "1"}
IMAGE_DIGEST = "sha256:" + "a" * 64
METRIC_DATA = {"examples": [{"x": 0, "label": 0}, {"x": 1, "label": 1}]}
METRIC_CODE = (
    "import json,sys\n"
    "request=json.load(sys.stdin)\n"
    "score=0.82 + (request['seed'] % 3) / 100\n"
    "print(json.dumps({'metrics':{'accuracy':score}}))\n"
)


class ManagedResearchAutomationTests(unittest.TestCase):
    def setUp(self):
        # Reuse the established isolated API fixture and its workflow helpers.
        self.helper = m5.ResearchM5ExperimentTests(
            "test_managed_report_requires_and_derives_receipt_from_actual_run"
        )
        self.helper.setUp()
        self.addCleanup(self.helper.doCleanups)
        self.client = self.helper.client

    def create_cycle(self, operation_id):
        return self.helper.create_cycle(operation_id=operation_id)

    def seed_plan_checkpoint(self, cycle_id, *, metric="test_rmse", threshold=100.0,
                             direction=None):
        """Seed a synthetic twice-verified claim at the managed plan stage."""
        self.helper.set_policy("mostly_automatic")
        started = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
            "action": "start", "operation_id": f"{cycle_id}-workflow-start",
            "expected_revision": 0,
        }, headers=HEADERS)
        self.assertEqual(started.status_code, 200, started.text)
        with storage.transaction() as con:
            cycle = con.execute("SELECT * FROM research_cycles WHERE id=?", (cycle_id,)).fetchone()
            state_row = con.execute(
                "SELECT artifact_json FROM cycle_events WHERE cycle_id=? AND kind='workflow_v1' "
                "ORDER BY revision DESC LIMIT 1", (cycle_id,),
            ).fetchone()
            self.assertIsNotNone(cycle)
            self.assertIsNotNone(state_row)
            state = json.loads(state_row["artifact_json"])
            claim = f"Synthetic verified {metric} claim for local contract testing."
            hypothesis = {
                "hypothesis_id": f"{cycle_id}-verified-hypothesis",
                "claim": claim,
                "evidence_ids": ["synthetic-evidence"],
                "metric": metric,
                "threshold": threshold,
            }
            if direction is not None:
                hypothesis["metric_direction"] = direction
            state.update({"stage": "experiment_plan", "phase": "ready", "status": "ready",
                          "verified_hypothesis_id": hypothesis["hypothesis_id"]})
            state.setdefault("artifacts", {})["hypotheses"] = [hypothesis]
            revision = int(cycle["revision"]) + 1
            state["revision"] = revision
            operation_id = f"{cycle_id}-synthetic-plan-checkpoint"
            op_digest = hashlib.sha256(operation_id.encode("utf-8")).hexdigest()
            state_json = json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            con.execute(
                "INSERT INTO cycle_events(id,cycle_id,operation_id,request_hash,revision,stage,kind,artifact_json,status) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (storage.new_id(), cycle_id, operation_id, "workflow_v1:" + op_digest, revision,
                 "experiment_plan", "workflow_v1", state_json, "recorded"),
            )
            con.execute(
                "UPDATE research_cycles SET current_stage=?,status='active',revision=?,updated_at=CURRENT_TIMESTAMP "
                "WHERE id=?", ("experiment_plan", revision, cycle_id),
            )
        return claim, revision

    def plan(self, claim, execution, *, metrics):
        return {
            "hypothesis": claim,
            "baseline": "Compare with the unchanged synthetic baseline.",
            "metrics": list(metrics),
            "data": "Use only the fixed synthetic data in the locked plan.",
            "expected_results": "The seeded metric satisfies the declared threshold.",
            "failure_criteria": "Reject the result if the locked metric misses its threshold.",
            "execution": execution,
        }

    def lock_managed_plan(self, cycle_id, claim, plan):
        submitted = self.helper.submit(cycle_id, f"{cycle_id}-plan-submit", {"plan": plan})
        self.assertEqual(submitted["phase"], "awaiting_approval")
        approved = self.helper.decide(cycle_id, submitted, f"{cycle_id}-plan-approve")
        self.assertEqual(approved["stage"], "report")
        self.assertEqual(approved["phase"], "ready")
        saved = self.client.get(f"/api/research-cycles/{cycle_id}/experiment-plan")
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertTrue(saved.json()["plan"]["locked"])
        return saved.json()["plan"]

    def managed_cpu_plan(self, cycle_id):
        claim, _ = self.seed_plan_checkpoint(cycle_id)
        plan = self.plan(claim, m5.EXECUTION, metrics=["test_rmse"])
        return self.lock_managed_plan(cycle_id, claim, plan)

    def generic_metric_execution(self):
        return {
            "kind": "cpu_docker_metric_v1",
            "data": METRIC_DATA,
            "seeds": [7, 11],
            "metric_name": "accuracy",
            "metric_direction": "higher_is_better",
            "metric_threshold": 0.8,
            "code": METRIC_CODE,
            "image_digest": IMAGE_DIGEST,
            "timeout_seconds": 10,
        }

    def managed_generic_metric_plan(self, cycle_id):
        execution = self.generic_metric_execution()
        claim, revision = self.seed_plan_checkpoint(
            cycle_id, metric="accuracy", threshold=execution["metric_threshold"],
            direction=execution["metric_direction"],
        )
        valid_plan = self.plan(claim, execution, metrics=["accuracy"])
        invalid_plan = {**valid_plan, "metrics": ["precision"]}
        rejected = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
            "action": "submit", "operation_id": f"{cycle_id}-wrong-metric-plan",
            "expected_revision": revision, "artifact": {"plan": invalid_plan},
        }, headers=HEADERS)
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertEqual(self.helper.workflow(cycle_id)["revision"], revision,
                         "a plan omitting its execution metric must not change the checkpoint")
        self.lock_managed_plan(cycle_id, claim, valid_plan)
        return execution

    def enable_automation(self, cycle_id, *, share_receipts=False):
        response = self.client.put(
            f"/api/research-cycles/{cycle_id}/experiment-automation",
            json={"enabled": True, "share_receipts": share_receipts}, headers=HEADERS,
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def automation_status(self, cycle_id):
        response = self.client.get(f"/api/research-cycles/{cycle_id}/experiment-automation/status")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def run_ledger(self, cycle_id):
        response = self.client.get(f"/api/research-cycles/{cycle_id}/experiment-runs")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def assert_preview_is_current(self, cycle_id):
        with storage.transaction() as con:
            cycle = research_experiments._cycle_row(con, cycle_id)
            plan = research_experiments.research_cycles.experiment_plan_row(con, cycle_id)
            preview, reason = research_experiments._current_preview(cycle, plan)
        self.assertIsNotNone(preview, f"locked plan has no current preview: {reason}")
        return preview

    @staticmethod
    def metric_supervisor_frame(value):
        child = json.dumps({"metrics": {"accuracy": value}}, separators=(",", ":"),
                           allow_nan=True).encode("utf-8")
        return json.dumps({
            "protocol": 1, "status": "completed", "exit_code": 0,
            "stdout_truncated": False,
            "stdout_b64": base64.b64encode(child).decode("ascii"),
        }, separators=(",", ":"))

    def mock_metric_docker(self, *, malformed=False, captured=None):
        if captured is None:
            captured = []

        def fake_locked_docker(docker, endpoint, args, *, input_data=None, timeout=0, config_dir=None):
            args = list(args)
            if args and args[0] == "info":
                output = "Linux\tWSL2-based Engine\t29.0" if sys.platform == "win32" else "Linux\t6.6.1-linuxkit\t29.0"
                return subprocess.CompletedProcess(args, 0, output.encode("utf-8"), b"")
            if args[:2] == ["image", "inspect"]:
                return subprocess.CompletedProcess(args, 0, (IMAGE_DIGEST + "\tnull").encode("utf-8"), b"")
            if args and args[0] == "rm":
                return subprocess.CompletedProcess(args, 0, b"", b"")
            raise AssertionError(f"unexpected mocked Docker probe: {args}")

        def fake_run(command, data, timeout, cleanup=None, env=None):
            request = json.loads(data)
            captured.append(request)
            if malformed:
                output = self.metric_supervisor_frame(float("nan"))
            else:
                score = 0.82 + (request["seed"] % 3) / 100
                output = self.metric_supervisor_frame(score)
            return {
                "status": "completed", "exit_code": 0, "stdout": output, "stderr": "",
                "output_truncated": {"stdout": False, "stderr": False},
            }

        return captured, fake_locked_docker, fake_run

    def start_auto(self, cycle_id, *, operation_id, cycle_revision, plan_hash, preview_hash):
        return self.client.post(f"/api/research-cycles/{cycle_id}/experiment-automation/start", json={
            "operation_id": operation_id,
            "expected_revision": cycle_revision,
            "plan_hash": plan_hash,
            "preview_hash": preview_hash,
        }, headers=HEADERS)

    def test_cycle_scoped_opt_in_starts_once_and_exact_retry_reuses_the_run(self):
        cycle_id = self.create_cycle("automation-opt-in-cycle")
        other_cycle = self.create_cycle("automation-other-cycle")
        self.managed_cpu_plan(cycle_id)

        default = self.client.get(f"/api/research-cycles/{cycle_id}/experiment-automation")
        self.assertEqual(default.status_code, 200, default.text)
        self.assertEqual(default.json(), {"enabled": False, "share_receipts": False})
        self.enable_automation(cycle_id)
        self.assertFalse(self.client.get(
            f"/api/research-cycles/{other_cycle}/experiment-automation"
        ).json()["enabled"], "opting in one cycle must not enable another cycle")

        ready = self.automation_status(cycle_id)
        self.assertEqual(ready["state"], "can_start")
        self.assertFalse(ready["share_receipts"])
        self.assertNotIn("runs", ready, "receipts are not shared without separate opt-in")
        self.assertTrue(ready["plan_hash"])
        self.assertTrue(ready["preview_hash"])
        cycle = self.client.get(f"/api/research-cycles/{cycle_id}").json()["cycle"]
        request = {
            "operation_id": "automation-opt-in-start",
            "cycle_revision": cycle["revision"],
            "plan_hash": ready["plan_hash"],
            "preview_hash": ready["preview_hash"],
        }
        started = self.start_auto(cycle_id, **request)
        self.assertEqual(started.status_code, 200, started.text)
        self.assertFalse(started.json()["replayed"])
        run_id = started.json()["run"]["id"]

        replay = self.start_auto(cycle_id, **request)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertTrue(replay.json()["replayed"])
        self.assertEqual(replay.json()["run"]["id"], run_id)

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            runs = self.run_ledger(cycle_id)["runs"]
            if runs and runs[0]["status"] != "running":
                break
            time.sleep(0.025)
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["id"], run_id)
        self.assertEqual(runs[0]["status"], "completed")
        report_status = self.automation_status(cycle_id)
        self.assertEqual(report_status["state"], "ready_for_report")
        self.assertEqual(set(report_status["report_submission"]["artifact"]), {"summary", "run_id"})

    def test_revoked_opt_in_blocks_automation_but_keeps_manual_start(self):
        cycle_id = self.create_cycle("automation-revoked-cycle")
        self.managed_cpu_plan(cycle_id)
        self.enable_automation(cycle_id)
        ready = self.automation_status(cycle_id)
        cycle = self.client.get(f"/api/research-cycles/{cycle_id}").json()["cycle"]
        revoked = self.client.put(
            f"/api/research-cycles/{cycle_id}/experiment-automation",
            json={"enabled": False}, headers=HEADERS,
        )
        self.assertEqual(revoked.status_code, 200, revoked.text)
        self.assertFalse(revoked.json()["enabled"])
        self.assertEqual(self.automation_status(cycle_id)["state"], "waiting_for_user")

        denied = self.start_auto(cycle_id, operation_id="automation-revoked-start",
                                 cycle_revision=cycle["revision"], plan_hash=ready["plan_hash"],
                                 preview_hash=ready["preview_hash"])
        self.assertEqual(denied.status_code, 409, denied.text)
        self.assertEqual(self.run_ledger(cycle_id)["runs"], [])

        manual = self.helper.start_run(cycle_id, self.run_ledger(cycle_id)["preview"],
                                       operation_id="manual-start-after-revocation")
        self.assertEqual(manual.status_code, 200, manual.text)
        self.assertEqual(manual.json()["run"]["status"], "completed")

    def test_stale_plan_hash_is_rejected_without_reserving_a_run(self):
        cycle_id = self.create_cycle("automation-stale-plan-cycle")
        self.managed_cpu_plan(cycle_id)
        self.enable_automation(cycle_id)
        ready = self.automation_status(cycle_id)
        cycle = self.client.get(f"/api/research-cycles/{cycle_id}").json()["cycle"]

        stale = self.start_auto(cycle_id, operation_id="automation-stale-plan-start",
                                cycle_revision=cycle["revision"], plan_hash="0" * 64,
                                preview_hash=ready["preview_hash"])
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertEqual(self.run_ledger(cycle_id)["runs"], [])
        self.assertEqual(self.automation_status(cycle_id)["state"], "can_start")

    def test_default_is_manual_and_manual_execution_still_records_results(self):
        cycle_id = self.create_cycle("automation-default-manual-cycle")
        self.managed_cpu_plan(cycle_id)
        policy = self.client.get(f"/api/research-cycles/{cycle_id}/experiment-automation")
        self.assertEqual(policy.status_code, 200, policy.text)
        self.assertFalse(policy.json()["enabled"])
        status = self.automation_status(cycle_id)
        self.assertEqual(status["state"], "waiting_for_user")
        self.assertNotIn("plan_hash", status)
        self.assertNotIn("preview_hash", status)
        self.assertEqual(self.run_ledger(cycle_id)["runs"], [])

        manual = self.helper.start_run(cycle_id, self.run_ledger(cycle_id)["preview"],
                                       operation_id="manual-default-start")
        self.assertEqual(manual.status_code, 200, manual.text)
        self.assertEqual(manual.json()["run"]["status"], "completed")
        self.assertEqual(self.run_ledger(cycle_id)["runs"][0]["id"], manual.json()["run"]["id"])

    def test_generic_metric_seeds_survive_ledger_restart_and_workflow_report(self):
        cycle_id = self.create_cycle("automation-generic-metric-cycle")
        execution = self.managed_generic_metric_plan(cycle_id)
        self.assert_preview_is_current(cycle_id)
        ledger_preview = self.run_ledger(cycle_id)["preview"]
        captured = []
        _captured, fake_locked_docker, fake_run = self.mock_metric_docker(captured=captured)

        with patch.object(experiment_runner.shutil, "which", return_value="docker"), \
             patch.object(experiment_runner, "_locked_docker", side_effect=fake_locked_docker), \
             patch.object(experiment_runner, "_run", side_effect=fake_run), \
             patch.object(experiment_runner.subprocess, "run",
                          side_effect=AssertionError("unexpected real subprocess")):
            started = self.helper.start_run(cycle_id, ledger_preview,
                                            operation_id="generic-metric-success-run")

        self.assertEqual(started.status_code, 200, started.text)
        run = started.json()["run"]
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["metric"], "accuracy")
        self.assertEqual(run["direction"], "higher_is_better")
        self.assertEqual(run["threshold"], 0.8)
        expected_values = [0.82 + (seed % 3) / 100 for seed in execution["seeds"]]
        expected_mean = sum(expected_values) / len(expected_values)
        self.assertAlmostEqual(run["mean_metric_value"], expected_mean)
        self.assertEqual(run["outcome"], "within_threshold")
        self.assertEqual([item["seed"] for item in run["seed_results"]], execution["seeds"])
        self.assertEqual([item["metric_value"] for item in run["seed_results"]], expected_values)
        self.assertEqual(len(captured), len(execution["seeds"]))
        for request, seed in zip(captured, execution["seeds"]):
            self.assertEqual(request["task"], "metric")
            self.assertEqual(request["data"], METRIC_DATA)
            self.assertEqual(request["seed"], seed)
            self.assertEqual(request["metric_name"], "accuracy")

        workflow = self.helper.workflow(cycle_id)
        report = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
            "action": "submit", "operation_id": "generic-metric-report",
            "expected_revision": workflow["revision"],
            "artifact": {"summary": "The locked synthetic accuracy metric met its declared threshold.",
                         "run_id": run["id"]},
        }, headers=HEADERS)
        self.assertEqual(report.status_code, 200, report.text)
        report_run = report.json()["state"]["artifacts"]["report"]["run"]
        self.assertEqual(report_run["metrics"], {"accuracy": expected_mean})
        self.assertEqual(report_run["evaluation"], {
            "metric": "accuracy", "direction": "higher_is_better", "threshold": 0.8,
            "outcome": "within_threshold",
        })
        self.assertEqual([item["metric_value"] for item in report_run["seed_results"]], expected_values)
        self.assertEqual(report_run["method_protocol"]["evaluation_integrity"],
                         "self_reported_stdout_metric_not_independently_recomputed")

        self.helper.restart_server()
        self.client = self.helper.client
        persisted = self.run_ledger(cycle_id)["runs"]
        self.assertEqual(len(persisted), 1)
        self.assertEqual(persisted[0]["id"], run["id"])
        self.assertEqual(persisted[0]["mean_metric_value"], expected_mean)
        self.assertEqual([item["metric_value"] for item in persisted[0]["seed_results"]], expected_values)
        persisted_workflow = self.helper.workflow(cycle_id)
        self.assertEqual(persisted_workflow["artifacts"]["report"]["run"]["metrics"],
                         {"accuracy": expected_mean})
        self.enable_automation(cycle_id, share_receipts=True)
        backup = self.client.post("/api/backups", headers=HEADERS)
        backup.raise_for_status()
        content = self.client.get(backup.json()["download_url"])
        content.raise_for_status()
        restored = self.client.post("/api/backups/restore", headers=HEADERS, files={
            "file": ("synthetic-generic.zip", content.content, "application/zip"),
        })
        self.assertEqual(restored.status_code, 201, restored.text)
        self.helper.restart_server(Path(restored.json()["restore_path"]))
        self.client = self.helper.client
        self.assertEqual(self.run_ledger(cycle_id)["runs"][0]["mean_metric_value"], expected_mean)
        self.assertEqual(self.client.get(f"/api/research-cycles/{cycle_id}/experiment-automation").json(),
                         {"enabled": False, "share_receipts": False})

    def test_nonfinite_generic_metric_is_rejected_and_report_has_no_metric(self):
        cycle_id = self.create_cycle("automation-invalid-generic-metric-cycle")
        self.managed_generic_metric_plan(cycle_id)
        self.assert_preview_is_current(cycle_id)
        preview = self.run_ledger(cycle_id)["preview"]
        _captured, fake_locked_docker, fake_run = self.mock_metric_docker(malformed=True)

        with patch.object(experiment_runner.shutil, "which", return_value="docker"), \
             patch.object(experiment_runner, "_locked_docker", side_effect=fake_locked_docker), \
             patch.object(experiment_runner, "_run", side_effect=fake_run), \
             patch.object(experiment_runner.subprocess, "run",
                          side_effect=AssertionError("unexpected real subprocess")):
            attempted = self.helper.start_run(cycle_id, preview,
                                              operation_id="generic-metric-invalid-run")

        self.assertEqual(attempted.status_code, 200, attempted.text)
        run = attempted.json()["run"]
        self.assertEqual(run["status"], "failed")
        self.assertIsNone(run["mean_metric_value"])
        self.assertEqual(run["failure_reason"], "invalid_metric_output")
        self.assertEqual(run["seed_results"][0]["status"], "failed")
        self.assertIsNone(run["seed_results"][0]["metric_value"])

        workflow = self.helper.workflow(cycle_id)
        report = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
            "action": "submit", "operation_id": "generic-metric-invalid-report",
            "expected_revision": workflow["revision"],
            "artifact": {"summary": "The run output was rejected as a nonfinite metric.",
                         "run_id": run["id"]},
        }, headers=HEADERS)
        self.assertEqual(report.status_code, 200, report.text)
        receipt = report.json()["state"]["artifacts"]["report"]["run"]
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["metrics"], {})
        self.assertIsNone(receipt["evaluation"]["outcome"])


if __name__ == "__main__":
    unittest.main()
