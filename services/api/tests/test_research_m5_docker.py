"""Mocked M5 WSL2/Docker execution contracts.

Every ordinary test uses a temporary library and replaces the local Docker
subprocess seam. The real-container smoke test is explicitly opt-in and is not
run by the default focused command.
"""
import hashlib
import json
import math
import os
import random
import re
import sys
import tempfile
import unittest
import base64
import io
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import experiment_runner, research_experiments, storage
from app.main import app


HEADERS = {"X-EasyResearch": "1"}
VALUES = [11.0, 23.0, 37.0, 41.0, 59.0, 73.0, 89.0, 97.0, 101.0, 131.0]
SEEDS = [7, 11]
IMAGE_DIGEST = "sha256:" + "a" * 64
CODE = (
    "# 고정된 학습 입력으로 홀드아웃 예측을 만듭니다.\n"
    "import json, sys\n"
    "p = json.load(sys.stdin)\n"
    "m = sum(p['train_values']) / len(p['train_values'])\n"
    "print(json.dumps({'predictions': [m] * p['test_count']}))\n"
)
DOCKER_EXECUTION = {
    "kind": "cpu_docker_predictions_v1",
    "code": CODE,
    "image_digest": IMAGE_DIGEST,
    "values": VALUES,
    "seeds": SEEDS,
    "max_test_rmse": 1000.0,
    "timeout_seconds": 12,
}
PLAN_FIELDS = {
    "hypothesis": "A synthetic feature reduces measured test RMSE.",
    "baseline": "Compare the prediction against a fixed holdout.",
    "metrics": ["test_rmse"],
    "data": "Use only the fixed synthetic values in this locked plan.",
    "expected_results": "Mean test RMSE stays below the predeclared limit.",
    "failure_criteria": "Reject if the host-computed mean test RMSE exceeds the limit.",
}


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _runner_data_hash(values, seed):
    payload = {"seed": seed, "values": [float(value) for value in values]}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return _sha256(raw)


def _container_input_hash(execution, seed):
    train, holdout = _split(execution["values"], seed)
    payload = {
        "code": execution["code"],
        "seed": seed,
        "test_count": len(holdout),
        "values": train,
        "watchdog_seconds": execution["timeout_seconds"],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False, allow_nan=False).encode("utf-8")
    return _sha256(raw)


def _split(values, seed):
    indexes = list(range(len(values)))
    random.Random(seed).shuffle(indexes)
    cut = max(1, min(len(indexes) - 1, int(len(indexes) * 0.8)))
    train_indexes, test_indexes = indexes[:cut], indexes[cut:]
    return [values[index] for index in train_indexes], [values[index] for index in test_indexes]


def _supervisor_frame(predictions, *, extra=None, allow_nan=False):
    record = {"predictions": predictions}
    if extra:
        record.update(extra)
    child = json.dumps(record, allow_nan=allow_nan, separators=(",", ":")).encode("utf-8")
    frame = {
        "protocol": 1,
        "status": "completed",
        "exit_code": 0,
        "stdout_truncated": False,
        "stdout_b64": base64.b64encode(child).decode("ascii"),
    }
    return json.dumps(frame, separators=(",", ":"))


def _all_json_keys(value):
    if isinstance(value, dict):
        result = set(value)
        for nested in value.values():
            result.update(_all_json_keys(nested))
        return result
    if isinstance(value, list):
        result = set()
        for nested in value:
            result.update(_all_json_keys(nested))
        return result
    return set()


class ResearchM5DockerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="easyresearch-m5-docker-")
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"EASYRESEARCH_DATA_DIR": self.temp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.close_client)

    def close_client(self):
        if self.client is not None:
            self.client.__exit__(None, None, None)
            self.client = None

    def create_cycle(self, operation_id="m5-docker-cycle"):
        response = self.client.post("/api/research-cycles", json={
            "topic": "Synthetic M5 Docker cycle", "operation_id": operation_id,
        }, headers=HEADERS)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["cycle"]["id"]

    def save_plan(self, cycle_id, execution=None, *, operation_id="m5-docker-plan", lock=True):
        plan = {**PLAN_FIELDS, "metrics": ["test_rmse"]}
        if execution is not None:
            plan["execution"] = execution
        return self.client.post(f"/api/research-cycles/{cycle_id}/experiment-plan", json={
            "operation_id": operation_id, "expected_revision": 0,
            "plan": plan, "lock": lock,
        }, headers=HEADERS)

    def locked_preview(self, cycle_id, execution=None):
        plan_response = self.save_plan(cycle_id, execution or DOCKER_EXECUTION)
        self.assertEqual(plan_response.status_code, 200, plan_response.text)
        response = self.client.get(f"/api/research-cycles/{cycle_id}/experiment-runs")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNotNone(response.json()["preview"], response.text)
        return response.json()["preview"]

    def start_run(self, cycle_id, preview, operation_id="m5-docker-run", **extra):
        body = {
            "operation_id": operation_id,
            "plan_hash": preview["plan_hash"],
            "preview_hash": preview["preview_hash"],
            **extra,
        }
        return self.client.post(f"/api/research-cycles/{cycle_id}/experiment-runs",
                                json=body, headers=HEADERS)

    def mocked_runner_result(self, execution, seed, *, status="completed", error=None, rmse=8.5):
        return {
            "status": status,
            "exit_code": 0 if status == "completed" else 125,
            "code_sha256": _sha256(execution["code"].encode("utf-8")),
            "image_digest": execution["image_digest"],
            "data_sha256": _runner_data_hash(execution["values"], seed),
            "container_input_sha256": _container_input_hash(execution, seed),
            "test_rmse": rmse if status == "completed" else None,
            "train_count": 8,
            "test_count": 2,
            "environment": {"engine": "linux", "runtime": "runc"},
            "started_at": "2026-11-28T00:00:00+00:00",
            "finished_at": "2026-11-28T00:00:01+00:00",
            "duration_seconds": 1.0,
            "error": error,
        }

    def mock_preflight(self, *, image_reply=None, captured_preflight=None,
                       engine_os="Linux", kernel=None, server="29.0", engine_returncode=0):
        """Mock both read-only probes and cleanup in the Docker CLI seam."""
        if captured_preflight is None:
            captured_preflight = []
        if kernel is None:
            kernel = "WSL2-based Engine" if sys.platform == "win32" else "6.6.1-linuxkit"
        if image_reply is None:
            image_reply = {"returncode": 0, "image_stdout": IMAGE_DIGEST + "\tnull", "stderr": ""}

        def fake_locked_docker(docker, endpoint, args, *, input_data=None, timeout=0, config_dir=None):
            args = list(args)
            captured_preflight.append((docker, endpoint, args, input_data, timeout, config_dir))
            if args and args[0] == "info":
                return subprocess_result(f"{engine_os}\t{kernel}\t{server}", returncode=engine_returncode,
                                         stderr="Cannot connect to the Docker daemon" if engine_returncode else "")
            if args[:2] == ["image", "inspect"]:
                return subprocess_result(image_reply["image_stdout"], returncode=image_reply["returncode"],
                                         stderr=image_reply["stderr"])
            if args and args[0] == "rm":
                return subprocess_result("")
            raise AssertionError(f"unexpected Docker CLI probe: {args}")

        return fake_locked_docker

    def fake_prediction_run(self, *, captured=None, forced_status=None):
        """Mock the Docker run subprocess while preserving its input boundary."""
        if captured is None:
            captured = []

        def fake_run(command, data, timeout, cleanup=None, env=None):
            captured.append((list(command), data, timeout))
            payload = json.loads(data)
            predictions = [sum(payload["values"]) / len(payload["values"])] * payload["test_count"]
            if forced_status == "timeout":
                cleanup_ok = cleanup() if cleanup is not None else True
                return {"status": "timeout", "exit_code": -9, "stdout": "", "stderr": "",
                        "output_truncated": {"stdout": False, "stderr": False}, "cleanup_ok": cleanup_ok}
            if forced_status == "failed":
                return {"status": "failed", "exit_code": 2, "stdout": "", "stderr": "synthetic failure",
                        "output_truncated": {"stdout": False, "stderr": False}}
            return {"status": "completed", "exit_code": 0,
                    "stdout": _supervisor_frame(predictions), "stderr": "",
                    "output_truncated": {"stdout": False, "stderr": False}}

        return fake_run

    def managed_fixture(self):
        """Reuse the established managed workflow fixture without duplicating its stages."""
        self.close_client()
        tests_dir = str(Path(__file__).resolve().parent)
        if tests_dir not in sys.path:
            sys.path.insert(0, tests_dir)
        import test_research_m5_experiments as baseline_tests
        fixture = baseline_tests.ResearchM5ExperimentTests(
            "test_managed_report_requires_and_derives_receipt_from_actual_run")
        fixture.setUp()
        return baseline_tests, fixture

    def test_plan_lock_and_preview_bind_exact_code_image_seed_threshold_and_timeout(self):
        cycle_id = self.create_cycle()
        preview = self.locked_preview(cycle_id)
        self.assertEqual(preview["execution"], DOCKER_EXECUTION)
        self.assertEqual(preview["code_sha256"], _sha256(CODE.encode("utf-8")))
        self.assertRegex(preview["runner_sha256"], r"^sha256:[0-9a-f]{64}$")

        # The locked review cannot be silently changed by a run request.
        changed = self.start_run(cycle_id, preview, operation_id="m5-docker-tamper",
                                 image_digest="sha256:" + "c" * 64,
                                 timeout_seconds=1, code="print('different')")
        self.assertEqual(changed.status_code, 422, changed.text)
        stale = self.start_run(cycle_id, preview, operation_id="m5-docker-stale",
                               preview_hash="0" * 64)
        self.assertEqual(stale.status_code, 409, stale.text)

        bad_execution = dict(DOCKER_EXECUTION, image_digest="python:latest")
        rejected = self.save_plan(cycle_id, bad_execution, operation_id="m5-docker-bad-image")
        self.assertEqual(rejected.status_code, 422, rejected.text)

    def test_execution_spec_enforces_utf8_code_and_timeout_boundaries(self):
        code_8192 = "# " + "한" * 2730
        self.assertEqual(len(code_8192.encode("utf-8")), 8192)
        valid_cases = (
            (code_8192, 1),
            (CODE, 30),
        )
        for index, (code, timeout) in enumerate(valid_cases):
            with self.subTest(valid_bytes=len(code.encode("utf-8")), timeout=timeout):
                cycle_id = self.create_cycle(operation_id=f"m5-docker-bounds-ok-cycle-{index}")
                execution = dict(DOCKER_EXECUTION, code=code, timeout_seconds=timeout)
                response = self.save_plan(cycle_id, execution,
                                          operation_id=f"m5-docker-bounds-ok-plan-{index}")
                self.assertEqual(response.status_code, 200, response.text)

        invalid_cases = (
            ("한" * 2731, 15),  # 8,193 UTF-8 bytes
            ("print('x')\x00", 15),
            (CODE, 0),
            (CODE, 31),
            (CODE, 15.0),
        )
        for index, (code, timeout) in enumerate(invalid_cases):
            with self.subTest(invalid_bytes=len(code.encode("utf-8")), timeout=timeout):
                cycle_id = self.create_cycle(operation_id=f"m5-docker-bounds-bad-cycle-{index}")
                execution = dict(DOCKER_EXECUTION, code=code, timeout_seconds=timeout)
                response = self.save_plan(cycle_id, execution,
                                          operation_id=f"m5-docker-bounds-bad-plan-{index}")
                self.assertEqual(response.status_code, 422, response.text)

    def test_run_uses_only_locked_docker_parameters_and_replays_duplicate(self):
        cycle_id = self.create_cycle()
        preview = self.locked_preview(cycle_id)
        calls = []
        preflight = self.mock_preflight()
        fake_run = self.fake_prediction_run(captured=calls)

        with patch.object(experiment_runner.shutil, "which", return_value="docker"), \
             patch.object(experiment_runner, "_locked_docker", side_effect=preflight), \
             patch.object(experiment_runner, "_run", side_effect=fake_run), \
             patch.object(experiment_runner.subprocess, "run", side_effect=AssertionError("real subprocess.run")):
            first = self.start_run(cycle_id, preview)
            self.assertEqual(first.status_code, 200, first.text)
            self.assertFalse(first.json()["replayed"])
            replay = self.start_run(cycle_id, preview)
            self.assertEqual(replay.status_code, 200, replay.text)
            self.assertTrue(replay.json()["replayed"])

        self.assertEqual(len(calls), len(SEEDS))
        for (command, data, timeout), seed in zip(calls, SEEDS):
            payload = json.loads(data)
            train, holdout = _split(VALUES, seed)
            self.assertEqual(payload["code"], CODE)
            self.assertEqual(payload["values"], train)
            self.assertEqual(payload["seed"], seed)
            self.assertEqual(payload["test_count"], len(holdout))
            self.assertEqual(payload["watchdog_seconds"], 12)
            self.assertTrue(all(value not in payload["values"] for value in holdout))
            self.assertEqual(timeout, 20)
            self.assertIn(IMAGE_DIGEST, command)
            self.assertIn("--pull", command)
            self.assertEqual(command[command.index("--pull") + 1], "never")
        run = first.json()["run"]
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["image_digest"], IMAGE_DIGEST)
        self.assertEqual(run["code_sha256"], _sha256(CODE.encode("utf-8")))
        self.assertEqual(len(run["seed_results"]), len(SEEDS))
        expected_rmse = []
        for seed in SEEDS:
            train, holdout = _split(VALUES, seed)
            prediction = sum(train) / len(train)
            expected_rmse.append(math.sqrt(sum((value - prediction) ** 2 for value in holdout) / len(holdout)))
        self.assertAlmostEqual(run["mean_test_rmse"], sum(expected_rmse) / len(expected_rmse))
        self.assertNotIn("code", run)
        self.assertNotIn("values", run)
        self.assertNotIn("stdout", run)
        self.assertNotIn("stderr", run)
        self.assertNotIn("command", run)

    def test_runner_failure_is_terminal_and_replay_does_not_start_it_again(self):
        cycle_id = self.create_cycle()
        preview = self.locked_preview(cycle_id)
        calls = []
        preflight = self.mock_preflight()
        fake_run = self.fake_prediction_run(captured=calls, forced_status="timeout")

        with patch.object(experiment_runner.shutil, "which", return_value="docker"), \
             patch.object(experiment_runner, "_locked_docker", side_effect=preflight), \
             patch.object(experiment_runner, "_run", side_effect=fake_run), \
             patch.object(experiment_runner.subprocess, "run", side_effect=AssertionError("real subprocess.run")):
            first = self.start_run(cycle_id, preview, operation_id="m5-docker-failure")
            self.assertEqual(first.status_code, 200, first.text)
            replay = self.start_run(cycle_id, preview, operation_id="m5-docker-failure")
            self.assertEqual(replay.status_code, 200, replay.text)

        self.assertEqual(len(calls), 1)
        self.assertTrue(replay.json()["replayed"])
        terminal = first.json()["run"]
        self.assertEqual(terminal["status"], "failed")
        self.assertEqual(terminal["failure_reason"], "container_timeout")
        self.assertIsNone(terminal["mean_test_rmse"])
        self.assertNotIn("code", terminal)
        self.assertNotIn("values", terminal)

        with storage.transaction() as con:
            receipt = research_experiments.reportable_run(
                con, cycle_id, terminal["plan_hash"], terminal["id"])
        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["reason"], "container_timeout")
        self.assertNotIn("code", receipt)
        self.assertNotIn("values", receipt)
        self.assertNotIn("stdout", receipt)
        self.assertNotIn("stderr", receipt)

    def test_locked_container_sends_training_values_only_and_grades_predictions_on_host(self):
        self.assertTrue(hasattr(experiment_runner, "run_locked_container"),
                        "M5 Docker runner has not been integrated yet")
        seed = 7
        train, holdout = _split(VALUES, seed)
        predicted = [sum(train) / len(train)] * len(holdout)
        captured = []

        preflight = self.mock_preflight(captured_preflight=[])

        def fake_run(command, data, timeout, cleanup=None, env=None):
            captured.append((list(command), data, timeout, cleanup))
            return {
                "status": "completed", "exit_code": 0,
                "stdout": _supervisor_frame(predicted), "stderr": "",
                "output_truncated": {"stdout": False, "stderr": False},
            }

        with patch.object(experiment_runner.shutil, "which", return_value="docker"), \
             patch.object(experiment_runner, "_locked_docker", side_effect=preflight), \
             patch.object(experiment_runner, "_run", side_effect=fake_run), \
             patch.object(experiment_runner.subprocess, "run", side_effect=AssertionError("real subprocess.run")):
            result = experiment_runner.run_locked_container(CODE, VALUES, IMAGE_DIGEST,
                                                            seed=seed, timeout=12)

        self.assertEqual(result["status"], "completed")
        self.assertAlmostEqual(result["test_rmse"], math.sqrt(sum((value - predicted[0]) ** 2 for value in holdout) / len(holdout)))
        self.assertEqual(result["train_count"], len(train))
        self.assertEqual(result["test_count"], len(holdout))
        self.assertEqual(len(captured), 1)
        command, input_data, timeout, cleanup = captured[0]
        endpoint = next(command[index + 1] for index, arg in enumerate(command[:-1]) if arg == "--host")
        args = command[command.index("--host") + 2:]
        self.assertEqual(command[0], "docker")
        config_dir = command[command.index("--config") + 1]
        self.assertTrue(endpoint.startswith(("npipe://", "unix://")))
        self.assertEqual(timeout, 20)
        self.assertTrue(config_dir)
        payload = json.loads(input_data)
        self.assertEqual(payload["values"], train)
        self.assertIn("train_values", experiment_runner._LOCKED_SUPERVISOR)
        self.assertIn("train_values", payload["code"])
        self.assertEqual(payload["test_count"], len(holdout))
        self.assertEqual(payload["seed"], seed)
        self.assertTrue(all(value not in payload["values"] for value in holdout))
        pairs = set(zip(args, args[1:]))
        self.assertIn(("--network", "none"), pairs)
        self.assertIn(("--pull", "never"), pairs)
        self.assertIn(("--cpus", "1"), pairs)
        self.assertIn(("--memory", "256m"), pairs)
        self.assertNotIn("--gpus", args)
        self.assertNotIn("--mount", args)
        self.assertNotIn("-v", args)
        self.assertNotIn("--privileged", args)

        if sys.platform == "win32":
            self.assertIn(endpoint, experiment_runner._LOCKED_ENDPOINT_WINDOWS)
            self.assertIn("wsl2", result["environment"]["engine_kernel"].lower())
        else:
            self.assertEqual(endpoint, experiment_runner._LOCKED_ENDPOINT_LINUX)
        self.assertIn(("--runtime", "runc"), pairs)
        self.assertIn(("--no-healthcheck",), set((item,) for item in args))
        self.assertIn(("--read-only",), set((item,) for item in args))
        self.assertIn(("--cap-drop", "ALL"), pairs)
        self.assertIn(("--user", "65534:65534"), pairs)
        self.assertIn(("--pids-limit", "32"), pairs)
        self.assertIn("--env", args)
        self.assertIn("CUDA_VISIBLE_DEVICES=", args)
        self.assertIn("NVIDIA_VISIBLE_DEVICES=void", args)
        self.assertIn("NVIDIA_DRIVER_CAPABILITIES=none", args)
        self.assertEqual(payload["code"], CODE)

    def test_locked_container_rejects_wrong_prediction_shapes_nonfinite_and_claimed_metrics(self):
        self.assertTrue(hasattr(experiment_runner, "run_locked_container"),
                        "M5 Docker runner has not been integrated yet")
        bad_outputs = (
            {"predictions": [1.0]},
            {"predictions": [1.0, float("nan")]},
            {"predictions": [1.0, 2.0], "test_rmse": 0.0},
            {"test_rmse": 0.0, "predictions": [1.0, 2.0], "baseline": "trusted"},
        )

        for output in bad_outputs:
            with self.subTest(output=output):
                preflight = self.mock_preflight()

                def fake_run(command, data, timeout, cleanup=None, env=None):
                    frame = _supervisor_frame(output["predictions"],
                                              extra={key: value for key, value in output.items() if key != "predictions"},
                                              allow_nan=True)
                    return {
                        "status": "completed", "exit_code": 0,
                        "stdout": frame, "stderr": "",
                        "output_truncated": {"stdout": False, "stderr": False},
                    }

                with patch.object(experiment_runner.shutil, "which", return_value="docker"), \
                     patch.object(experiment_runner, "_locked_docker", side_effect=preflight), \
                     patch.object(experiment_runner, "_run", side_effect=fake_run), \
                     patch.object(experiment_runner.subprocess, "run", side_effect=AssertionError("real subprocess.run")):
                    result = experiment_runner.run_locked_container(CODE, VALUES, IMAGE_DIGEST,
                                                                    seed=SEEDS[0], timeout=12)
                self.assertNotEqual(result["status"], "completed")
                self.assertEqual(result["error"], "invalid_predictions")
                self.assertIsNone(result["test_rmse"])

    def test_container_engine_and_image_fail_closed_without_remote_or_gpu_fallback(self):
        self.assertTrue(hasattr(experiment_runner, "run_locked_container"),
                        "M5 Docker runner has not been integrated yet")
        cases = (
            ("missing_image", {"returncode": 1, "image_stdout": "", "stderr": "No such image"}, "docker_image_unavailable"),
            ("wrong_image", {"returncode": 0, "image_stdout": "sha256:" + "c" * 64 + "\tnull", "stderr": ""}, "docker_image_id_mismatch"),
            ("volumes", {"returncode": 0, "image_stdout": IMAGE_DIGEST + "\t{\"/data\":{}}", "stderr": ""}, "docker_image_declares_volumes"),
        )
        for label, image_reply, expected_error in cases:
            with self.subTest(label=label):
                preflight_calls = []
                preflight = self.mock_preflight(image_reply=image_reply, captured_preflight=preflight_calls)

                with patch.object(experiment_runner.shutil, "which", return_value="docker"), \
                     patch.object(experiment_runner, "_locked_docker", side_effect=preflight), \
                     patch.object(experiment_runner, "_run", side_effect=AssertionError("unexpected Docker run")), \
                     patch.object(experiment_runner.subprocess, "run", side_effect=AssertionError("real subprocess.run")):
                    result = experiment_runner.run_locked_container(CODE, VALUES, IMAGE_DIGEST,
                                                                    seed=SEEDS[0], timeout=12)
                self.assertNotEqual(result["status"], "completed")
                self.assertEqual(result["error"], expected_error)
                self.assertFalse(any(call[1][0] == "run" for call in preflight_calls))

    def test_missing_docker_and_non_wsl2_engine_fail_before_image_or_container_calls(self):
        with patch.object(experiment_runner.shutil, "which", return_value=None), \
             patch.object(experiment_runner, "_locked_docker", side_effect=AssertionError("Docker CLI invoked")), \
             patch.object(experiment_runner, "_run", side_effect=AssertionError("container launched")):
            missing = experiment_runner.run_locked_container(CODE, VALUES, IMAGE_DIGEST,
                                                              seed=SEEDS[0], timeout=12)
        self.assertEqual(missing["status"], "unavailable")
        self.assertEqual(missing["error"], "docker_not_installed")

        calls = []
        preflight = self.mock_preflight(captured_preflight=calls, kernel="linuxkit")
        with patch.object(experiment_runner.sys, "platform", "win32"), \
             patch.object(experiment_runner.shutil, "which", return_value="docker"), \
             patch.object(experiment_runner, "_locked_docker", side_effect=preflight), \
             patch.object(experiment_runner, "_run", side_effect=AssertionError("container launched")), \
             patch.object(experiment_runner.subprocess, "run", side_effect=AssertionError("real subprocess.run")):
            wrong_kernel = experiment_runner.run_locked_container(CODE, VALUES, IMAGE_DIGEST,
                                                                  seed=SEEDS[0], timeout=12)
        self.assertEqual(wrong_kernel["error"], "docker_wsl2_required")
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(call[1] in experiment_runner._LOCKED_ENDPOINT_WINDOWS for call in calls))

    def test_locked_runner_timeout_uses_only_mocked_cleanup(self):
        calls = []
        preflight = self.mock_preflight(captured_preflight=calls)
        fake_run = self.fake_prediction_run(forced_status="timeout")
        with patch.object(experiment_runner.shutil, "which", return_value="docker"), \
             patch.object(experiment_runner, "_locked_docker", side_effect=preflight), \
             patch.object(experiment_runner, "_run", side_effect=fake_run), \
             patch.object(experiment_runner.subprocess, "run", side_effect=AssertionError("real subprocess.run")):
            result = experiment_runner.run_locked_container(CODE, VALUES, IMAGE_DIGEST,
                                                            seed=SEEDS[0], timeout=12)
        self.assertEqual(result["status"], "timeout")
        self.assertEqual(result["error"], "container_timeout")
        self.assertTrue(any(call[2][:2] == ["rm", "-f"] for call in calls))

    def test_managed_approval_and_report_bind_unavailable_docker_terminal_receipt(self):
        baseline_tests, fixture = self.managed_fixture()
        try:
            with patch.object(baseline_tests, "EXECUTION", DOCKER_EXECUTION):
                cycle_id = fixture.create_cycle(operation_id="m5-docker-managed-cycle")
                locked_plan = fixture.reach_managed_experiment_report(cycle_id)
            self.assertEqual(locked_plan["plan"]["execution"], DOCKER_EXECUTION)
            preview = fixture.get_runs(cycle_id)["preview"]
            self.assertEqual(preview["execution"], DOCKER_EXECUTION)
            self.assertEqual(preview["code_sha256"], _sha256(CODE.encode("utf-8")))

            probe_calls = []
            unreachable = self.mock_preflight(captured_preflight=probe_calls, engine_returncode=1)
            with patch.object(experiment_runner.shutil, "which", return_value="docker"), \
                 patch.object(experiment_runner, "_locked_docker", side_effect=unreachable), \
                 patch.object(experiment_runner, "_run", side_effect=AssertionError("container launched")), \
                 patch.object(experiment_runner.subprocess, "run", side_effect=AssertionError("real subprocess.run")):
                attempted = fixture.start_run(cycle_id, preview, operation_id="m5-docker-managed-unavailable")
                self.assertEqual(attempted.status_code, 200, attempted.text)
                replay = fixture.start_run(cycle_id, preview, operation_id="m5-docker-managed-unavailable")
                self.assertEqual(replay.status_code, 200, replay.text)
            run = attempted.json()["run"]
            self.assertTrue(replay.json()["replayed"])
            self.assertEqual(run["status"], "failed")
            self.assertEqual(run["failure_reason"], "docker_daemon_unavailable")
            self.assertEqual(len(run["seed_results"]), 1)
            self.assertEqual(len(probe_calls), 1 if sys.platform != "win32" else 2)

            ledger_key = research_experiments._setting_key(cycle_id)
            original_input_hash = run["seed_results"][0]["container_input_sha256"]
            with storage.transaction() as con:
                row = con.execute("SELECT value FROM settings WHERE key=?", (ledger_key,)).fetchone()
                ledger = json.loads(row["value"])
                ledger["runs"][-1]["seed_results"][0]["container_input_sha256"] = "f" * 64
                con.execute("UPDATE settings SET value=? WHERE key=?",
                            (json.dumps(ledger, sort_keys=True, separators=(",", ":"), allow_nan=False), ledger_key))

            state = fixture.workflow(cycle_id)
            tampered = fixture.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
                "action": "submit", "operation_id": "m5-docker-report-tampered",
                "expected_revision": state["revision"],
                "artifact": {"summary": "Tampered receipt must be rejected.", "run_id": run["id"]},
            }, headers=HEADERS)
            self.assertEqual(tampered.status_code, 409, tampered.text)

            with storage.transaction() as con:
                row = con.execute("SELECT value FROM settings WHERE key=?", (ledger_key,)).fetchone()
                ledger = json.loads(row["value"])
                ledger["runs"][-1]["seed_results"][0]["container_input_sha256"] = original_input_hash
                con.execute("UPDATE settings SET value=? WHERE key=?",
                            (json.dumps(ledger, sort_keys=True, separators=(",", ":"), allow_nan=False), ledger_key))

            accepted_state = fixture.workflow(cycle_id)
            with patch.object(experiment_runner, "locked_container_fingerprint",
                              return_value="sha256:" + "e" * 64):
                report = fixture.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
                    "action": "submit", "operation_id": "m5-docker-report-terminal",
                    "expected_revision": accepted_state["revision"],
                    "artifact": {
                        "summary": "The unavailable local Docker attempt is recorded.",
                        "run_id": run["id"],
                        "metrics": {"test_rmse": -999},
                        "evaluation": {"outcome": "within_threshold"},
                    },
                }, headers=HEADERS)
            self.assertEqual(report.status_code, 200, report.text)
            receipt = report.json()["state"]["artifacts"]["report"]["run"]
            self.assertEqual(receipt["run_id"], run["id"])
            self.assertEqual(receipt["status"], "failed")
            self.assertEqual(receipt["reason"], "docker_daemon_unavailable")
            self.assertEqual(receipt["metrics"], {})
            self.assertIsNone(receipt["evaluation"]["outcome"])
            self.assertEqual(receipt["image_digest"], IMAGE_DIGEST)
            self.assertEqual(receipt["runner_sha256"], preview["runner_sha256"])
            encoded = json.dumps(receipt)
            for private_field in ("code", "values", "train_values", "stdout", "stderr", "command", "input_data"):
                self.assertNotIn(private_field, _all_json_keys(receipt))
            self.assertNotIn(CODE, encoded)
        finally:
            fixture.doCleanups()

    def test_managed_docker_success_report_uses_host_rmse_and_survives_v8_backup_restore(self):
        baseline_tests, fixture = self.managed_fixture()
        try:
            with patch.object(baseline_tests, "EXECUTION", DOCKER_EXECUTION):
                cycle_id = fixture.create_cycle(operation_id="m5-docker-success-cycle")
                locked_plan = fixture.reach_managed_experiment_report(cycle_id)
            self.assertEqual(locked_plan["plan"]["execution"], DOCKER_EXECUTION)
            preview = fixture.get_runs(cycle_id)["preview"]
            calls = []
            with patch.object(experiment_runner.shutil, "which", return_value="docker"), \
                 patch.object(experiment_runner, "_locked_docker", side_effect=self.mock_preflight()), \
                 patch.object(experiment_runner, "_run", side_effect=self.fake_prediction_run(captured=calls)), \
                 patch.object(experiment_runner.subprocess, "run", side_effect=AssertionError("real subprocess.run")):
                started = fixture.start_run(cycle_id, preview, operation_id="m5-docker-success-run")
            self.assertEqual(started.status_code, 200, started.text)
            run = started.json()["run"]
            self.assertEqual(run["status"], "completed")
            self.assertEqual(len(calls), len(SEEDS))
            expected_rmse = []
            for seed in SEEDS:
                train, holdout = _split(VALUES, seed)
                prediction = sum(train) / len(train)
                expected_rmse.append(math.sqrt(sum((value - prediction) ** 2 for value in holdout) / len(holdout)))
            expected_mean = sum(expected_rmse) / len(expected_rmse)
            self.assertAlmostEqual(run["mean_test_rmse"], expected_mean)

            state = fixture.workflow(cycle_id)
            with patch.object(experiment_runner, "locked_container_fingerprint",
                              return_value="sha256:" + "e" * 64):
                report = fixture.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
                    "action": "submit", "operation_id": "m5-docker-success-report",
                    "expected_revision": state["revision"],
                    "artifact": {
                        "summary": "The host computed RMSE from the locked holdout.",
                        "run_id": run["id"],
                        "metrics": {"test_rmse": -999},
                        "evaluation": {"outcome": "forged"},
                    },
                }, headers=HEADERS)
            self.assertEqual(report.status_code, 200, report.text)
            receipt = report.json()["state"]["artifacts"]["report"]["run"]
            self.assertEqual(receipt["status"], "completed")
            self.assertAlmostEqual(receipt["metrics"]["test_rmse"], expected_mean)
            self.assertNotEqual(receipt["metrics"]["test_rmse"], -999)
            self.assertEqual(receipt["runner_sha256"], preview["runner_sha256"])
            for private_field in ("code", "values", "train_values", "stdout", "stderr", "command", "input_data"):
                self.assertNotIn(private_field, _all_json_keys(receipt))
            self.assertNotIn(CODE, json.dumps(receipt))

            backup = fixture.client.post("/api/backups", headers=HEADERS)
            self.assertEqual(backup.status_code, 201, backup.text)
            downloaded = fixture.client.get(backup.json()["download_url"])
            self.assertEqual(downloaded.status_code, 200, downloaded.text)
            with zipfile.ZipFile(io.BytesIO(downloaded.content)) as archive:
                self.assertIsNone(archive.testzip())
                self.assertIn("library.sqlite3", archive.namelist())
            restored = fixture.client.post("/api/backups/restore", headers=HEADERS,
                                           files={"file": ("synthetic-m5-docker.zip", downloaded.content,
                                                           "application/zip")})
            self.assertEqual(restored.status_code, 201, restored.text)
            fixture.restart_server(Path(restored.json()["restore_path"]))
            persisted = fixture.get_runs(cycle_id)
            self.assertEqual(persisted["preview"]["plan_hash"], preview["plan_hash"])
            self.assertEqual(persisted["runs"][0]["id"], run["id"])
            self.assertEqual(persisted["runs"][0]["status"], "completed")
            self.assertEqual(persisted["runs"][0]["image_digest"], IMAGE_DIGEST)
            self.assertEqual(persisted["runs"][0]["seed_results"], run["seed_results"])
            report_after_restore = fixture.workflow(cycle_id)["artifacts"]["report"]["run"]
            self.assertEqual(report_after_restore["run_id"], run["id"])
            self.assertAlmostEqual(report_after_restore["metrics"]["test_rmse"], expected_mean)
        finally:
            fixture.doCleanups()

    def test_opt_in_real_cpu_container_checks_devices_and_loopback_only(self):
        image_digest = os.environ.get("EASYRESEARCH_M5_DOCKER_TEST_IMAGE", "").strip()
        if not image_digest:
            self.skipTest("Set EASYRESEARCH_M5_DOCKER_TEST_IMAGE to a verified local sha256 image ID to opt in.")
        self.assertRegex(image_digest, r"^sha256:[0-9a-f]{64}$")
        e2e_code = (
            "import json, os, socket, sys\n"
            "blocked = ['/dev/dxg', '/dev/nvidiactl', '/dev/kfd']\n"
            "if any(os.path.exists(path) for path in blocked): raise RuntimeError('GPU device visible')\n"
            "if {name for _, name in socket.if_nameindex()} != {'lo'}: raise RuntimeError('non-loopback interface visible')\n"
            "p = json.load(sys.stdin)\n"
            "m = sum(p['train_values']) / len(p['train_values'])\n"
            "print(json.dumps({'predictions': [m] * p['test_count']}))\n"
        )
        execution = {
            **DOCKER_EXECUTION,
            "code": e2e_code,
            "image_digest": image_digest,
            "values": VALUES,
            "seeds": [7],
            "max_test_rmse": 1000.0,
            "timeout_seconds": 20,
        }
        baseline_tests, fixture = self.managed_fixture()
        try:
            with patch.object(baseline_tests, "EXECUTION", execution):
                cycle_id = fixture.create_cycle(operation_id="m5-docker-opt-in-cycle")
                locked_plan = fixture.reach_managed_experiment_report(cycle_id)
            self.assertEqual(locked_plan["plan"]["execution"], execution)
            preview = fixture.get_runs(cycle_id)["preview"]
            run_response = fixture.start_run(cycle_id, preview, operation_id="m5-docker-opt-in-run")
            self.assertEqual(run_response.status_code, 200, run_response.text)
            run = run_response.json()["run"]
            self.assertEqual(run["status"], "completed", run)
            self.assertEqual(run["image_digest"], image_digest)
            self.assertEqual(run["outcome"], "within_threshold")
            train, holdout = _split(VALUES, execution["seeds"][0])
            prediction = sum(train) / len(train)
            expected_rmse = math.sqrt(sum((value - prediction) ** 2 for value in holdout) / len(holdout))
            self.assertAlmostEqual(run["mean_test_rmse"], expected_rmse)
            report_state = fixture.workflow(cycle_id)
            report = fixture.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
                "action": "submit", "operation_id": "m5-docker-opt-in-report",
                "expected_revision": report_state["revision"],
                "artifact": {"summary": "Opt-in CPU sandbox smoke completed.", "run_id": run["id"]},
            }, headers=HEADERS)
            self.assertEqual(report.status_code, 200, report.text)
            receipt = report.json()["state"]["artifacts"]["report"]["run"]
            self.assertEqual(receipt["run_id"], run["id"])
            self.assertEqual(receipt["image_digest"], image_digest)
            self.assertEqual(receipt["status"], "completed")
            self.assertEqual(receipt["metrics"]["test_rmse"], run["mean_test_rmse"])
            self.assertEqual(receipt["evaluation"]["outcome"], run["outcome"])
            fixture.restart_server()
            self.assertEqual(fixture.workflow(cycle_id)["artifacts"]["report"]["run"], receipt)
            print(f"Docker CPU run {run['id']}: ledger and report test_rmse={run['mean_test_rmse']:.12f}")
        finally:
            fixture.doCleanups()


def subprocess_result(stdout, *, returncode=0, stderr=""):
    """Return the subset of CompletedProcess used by the subprocess seam."""
    from subprocess import CompletedProcess
    if isinstance(stdout, str):
        stdout = stdout.encode("utf-8")
    if isinstance(stderr, str):
        stderr = stderr.encode("utf-8")
    return CompletedProcess(["docker"], returncode, stdout, stderr)


if __name__ == "__main__":
    unittest.main()
