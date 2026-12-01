"""Execution ledger for locked CPU baselines and isolated Docker predictions.

Only a locked execution specification can reach this module. Run inputs come
from the persisted plan, and every attempt is reserved in SQLite before an
executor is started. The settings namespace is included in normal v8 library
backups without introducing a schema migration.
"""
from __future__ import annotations

import hashlib
import json
import math
import random
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field, StrictStr, field_validator

from . import experiment_runner, research_cycles, storage

router = APIRouter()

SETTING_PREFIX = "research_experiment_runs:v1:"
MAX_RUNS_PER_PLAN = 3
MAX_PLAN_VERSIONS = 3
MAX_CYCLE_RUNS = MAX_RUNS_PER_PLAN * MAX_PLAN_VERSIONS
MAX_LEDGER_BYTES = 64 * 1024
_HEX_256 = re.compile(r"^[0-9a-f]{64}$")
_IMAGE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")

# Capture the trusted implementation and its source digest once. Calls through
# a replaced method or changed baseline source fail closed.
_TRUSTED_RUN_BASELINE = experiment_runner.run_baseline
_TRUSTED_CODE_SHA256 = hashlib.sha256(experiment_runner.BASELINE_CODE.encode("utf-8")).hexdigest()
_TRUSTED_RUN_LOCKED_CONTAINER = getattr(experiment_runner, "run_locked_container", None)
_TRUSTED_RUN_LOCKED_METRIC_CONTAINER = getattr(experiment_runner, "run_locked_metric_container", None)
_TRUSTED_LOCKED_CONTAINER_FINGERPRINT = getattr(experiment_runner, "locked_container_fingerprint", None)
try:
    _TRUSTED_RUNNER_SHA256 = (
        _TRUSTED_LOCKED_CONTAINER_FINGERPRINT()
        if callable(_TRUSTED_LOCKED_CONTAINER_FINGERPRINT) else None
    )
except Exception:
    _TRUSTED_RUNNER_SHA256 = None

# App startup holds storage.lock_server() for the active library. The ledger's
# thread locks only have to coordinate requests within that server process.
_execution_lock = threading.Lock()
_state_lock = threading.RLock()
_active_run_ids: set[str] = set()


class ExperimentRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: StrictStr = Field(min_length=1, max_length=128)
    plan_hash: StrictStr = Field(min_length=64, max_length=64)
    preview_hash: StrictStr = Field(min_length=64, max_length=64)

    @field_validator("operation_id")
    @classmethod
    def valid_operation_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("operation_id must not be blank")
        return value

    @field_validator("plan_hash", "preview_hash")
    @classmethod
    def valid_digest(cls, value: str) -> str:
        if not _HEX_256.fullmatch(value):
            raise ValueError("hashes must be lowercase SHA-256 digests")
        return value


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _setting_key(cycle_id: str) -> str:
    return SETTING_PREFIX + cycle_id


def _empty_ledger() -> dict:
    return {"version": 1, "runs": []}


def _load_ledger(con: sqlite3.Connection, cycle_id: str) -> dict:
    row = con.execute("SELECT value FROM settings WHERE key=?", (_setting_key(cycle_id),)).fetchone()
    if row is None:
        return _empty_ledger()
    try:
        ledger = json.loads(row["value"])
    except (TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(503, "The experiment run ledger is unreadable.") from exc
    if (not isinstance(ledger, dict) or ledger.get("version") != 1 or
            not isinstance(ledger.get("runs"), list) or len(ledger["runs"]) > MAX_CYCLE_RUNS):
        raise HTTPException(503, "The experiment run ledger is invalid.")
    if any(not isinstance(run, dict) for run in ledger["runs"]):
        raise HTTPException(503, "The experiment run ledger is invalid.")
    return ledger


def _save_ledger(con: sqlite3.Connection, cycle_id: str, ledger: dict) -> None:
    encoded = _canonical_json(ledger)
    if len(encoded.encode("utf-8")) > MAX_LEDGER_BYTES:
        raise HTTPException(503, "The experiment run ledger reached its storage limit.")
    con.execute(
        "INSERT INTO settings(key,value) VALUES(?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (_setting_key(cycle_id), encoded),
    )


def _recover_orphans(con: sqlite3.Connection, cycle_id: str, ledger: dict) -> bool:
    """Mark durable runs from an earlier process as terminal interruptions."""
    changed = False
    active = _active_run_ids.copy()
    for run in ledger["runs"]:
        if run.get("status") == "running" and run.get("id") not in active:
            run["status"] = "interrupted"
            run["failure_reason"] = "process_restarted"
            run["finished_at"] = _now()
            run["duration_seconds"] = None
            changed = True
    if changed:
        _save_ledger(con, cycle_id, ledger)
    return changed


def _cycle_row(con: sqlite3.Connection, cycle_id: str):
    row = con.execute("SELECT * FROM research_cycles WHERE id=?", (cycle_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Research cycle not found.")
    return row


def _validated_execution(plan: dict) -> tuple[Optional[dict], Optional[str]]:
    if not isinstance(plan, dict):
        return None, "plan_invalid"
    if plan.get("execution") is None:
        return None, "execution_spec_missing"
    # The plan model is the authoritative typed validator. Reuse it here so
    # huge/corrupt JSON numbers and type drift are handled exactly like writes.
    try:
        from .research_cycles import ExperimentPlan
        typed_plan = ExperimentPlan.model_validate(plan)
    except Exception:
        return None, "execution_spec_invalid"
    if typed_plan.execution is None:
        return None, "execution_spec_missing"
    return typed_plan.execution.model_dump(mode="json"), None


def _current_preview(cycle, plan_row) -> tuple[Optional[dict], Optional[str]]:
    if plan_row is None:
        return None, "plan_missing"
    if not bool(plan_row["locked"]):
        return None, "plan_unlocked"
    try:
        plan_json = plan_row["plan_json"]
        plan = json.loads(plan_json)
    except (TypeError, json.JSONDecodeError):
        return None, "plan_unreadable"
    stored_hash = plan_row["plan_hash"]
    if (not isinstance(stored_hash, str) or not _HEX_256.fullmatch(stored_hash) or
            _sha256(plan_json.encode("utf-8")) != stored_hash):
        return None, "plan_hash_invalid"
    execution, reason = _validated_execution(plan)
    if reason:
        return None, reason
    metrics = plan.get("metrics") if isinstance(plan, dict) else None
    generic_metric = execution.get("kind") == "cpu_docker_metric_v1"
    required_metric = execution.get("metric_name") if generic_metric else "test_rmse"
    if not isinstance(metrics, list) or required_metric not in metrics:
        return None, "execution_metric_required" if generic_metric else "metric_test_rmse_required"
    if cycle["status"] != "active":
        return None, "cycle_not_active"
    if execution["kind"] == "cpu_train_mean_v1":
        code_sha256 = hashlib.sha256(experiment_runner.BASELINE_CODE.encode("utf-8")).hexdigest()
        if experiment_runner.run_baseline is not _TRUSTED_RUN_BASELINE or code_sha256 != _TRUSTED_CODE_SHA256:
            return None, "baseline_integrity_changed"
        # Preserve the exact historical CPU preview binding and hash.
        binding = {
            "plan_id": plan_row["id"],
            "plan_hash": stored_hash,
            "execution": execution,
            "code_sha256": _TRUSTED_CODE_SHA256,
        }
        return {**binding, "preview_hash": _sha256(_canonical_json(binding).encode("utf-8"))}, None

    if execution["kind"] not in {"cpu_docker_predictions_v1", "cpu_docker_metric_v1"}:
        return None, "execution_spec_invalid"
    fingerprint = getattr(experiment_runner, "locked_container_fingerprint", None)
    expected_runner = (_TRUSTED_RUN_LOCKED_METRIC_CONTAINER
                       if execution["kind"] == "cpu_docker_metric_v1"
                       else _TRUSTED_RUN_LOCKED_CONTAINER)
    runner = getattr(experiment_runner,
                     "run_locked_metric_container" if execution["kind"] == "cpu_docker_metric_v1"
                     else "run_locked_container", None)
    if (not callable(runner) or runner is not expected_runner or
            not callable(fingerprint) or fingerprint is not _TRUSTED_LOCKED_CONTAINER_FINGERPRINT):
        return None, "container_runner_integrity_changed"
    try:
        runner_sha256 = fingerprint()
    except Exception:
        return None, "container_runner_integrity_changed"
    if (not isinstance(runner_sha256, str) or not _IMAGE_ID.fullmatch(runner_sha256) or
            runner_sha256 != _TRUSTED_RUNNER_SHA256):
        return None, "container_runner_integrity_changed"
    code_sha256 = _sha256(execution["code"].encode("utf-8"))
    binding = {
        "plan_id": plan_row["id"],
        "plan_hash": stored_hash,
        "execution": execution,
        "code_sha256": code_sha256,
        "runner_sha256": runner_sha256,
    }
    preview_hash = _sha256(_canonical_json(binding).encode("utf-8"))
    return {**binding, "preview_hash": preview_hash}, None


def _request_digest(payload: ExperimentRunRequest) -> str:
    return _sha256(_canonical_json(payload.model_dump(mode="json")).encode("utf-8"))


def _run_view(run: dict) -> dict:
    # Keep the API response deliberately narrow: no raw plan values, argv,
    # subprocess output, temporary paths, or executable paths are persisted.
    allowed = {
        "id", "cycle_id", "operation_id", "status", "plan_id", "plan_hash", "preview_hash",
        "code_sha256", "data_sha256", "metric", "direction", "threshold", "mean_test_rmse",
        "mean_metric_value", "outcome",
        "seed_results", "environment", "started_at", "finished_at", "duration_seconds", "failure_reason",
        "image_digest", "runner_sha256",
    }
    view = {key: run[key] for key in allowed if key in run and key != "seed_results"}
    seed_fields = {
        "seed", "status", "test_rmse", "metric_value", "started_at", "finished_at", "duration_seconds",
        "exit_code", "data_sha256", "container_input_sha256", "train_count", "test_count", "failure_reason",
    }
    seeds = run.get("seed_results")
    if isinstance(seeds, list):
        view["seed_results"] = [
            {key: item[key] for key in seed_fields if key in item}
            for item in seeds if isinstance(item, dict)
        ]
    return view


def _active_cycle_and_ledger(cycle_id: str) -> tuple[dict, list]:
    with _state_lock:
        with storage.transaction() as con:
            cycle = _cycle_row(con, cycle_id)
            ledger = _load_ledger(con, cycle_id)
            _recover_orphans(con, cycle_id, ledger)
            # Return fresh API-safe values from the committed ledger view.
            runs = [_run_view(run) for run in reversed(ledger["runs"])]
            for run_view in runs:
                run_plan_hash = run_view.get("plan_hash")
                plan_row = (research_cycles.experiment_plan_row(con, cycle_id, run_plan_hash)
                            if isinstance(run_plan_hash, str) else None)
                if (plan_row is None or not bool(plan_row["locked"])
                        or plan_row["plan_hash"] != run_plan_hash
                        or not isinstance(plan_row["plan_json"], str)
                        or _sha256(plan_row["plan_json"].encode("utf-8")) != run_plan_hash):
                    continue
                try:
                    locked_plan = json.loads(plan_row["plan_json"])
                except (TypeError, json.JSONDecodeError):
                    continue
                protocol = execution_method_protocol(locked_plan.get("execution") if isinstance(locked_plan, dict) else None)
                if protocol is not None:
                    run_view["method_protocol"] = protocol
            current_plan = research_cycles.experiment_plan_row(con, cycle_id)
            preview, reason = _current_preview(cycle, current_plan)
            if current_plan and cycle["current_stage"] == "experiment_plan" and research_cycles._workflow_managed(con, cycle_id):
                preview, reason = None, "awaiting_revised_plan"
    result = {"preview": preview, "runs": runs, "cycle_revision": cycle["revision"]}
    if reason:
        result["reason"] = reason
    return result, ledger["runs"]


@router.get("/api/research-cycles/{cycle_id}/experiment-runs")
def get_experiment_runs(cycle_id: str = Path(min_length=1, max_length=128)):
    result, _ = _active_cycle_and_ledger(cycle_id)
    return result


def _data_digest(values: list) -> str:
    return _sha256(_canonical_json([float(value) for value in values]).encode("utf-8"))


def _runner_input_digest(values: list, seed: int) -> str:
    payload = {"seed": seed, "values": [float(value) for value in values]}
    return _sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8"))


def _split_counts(values: list, seed: int) -> tuple[int, int]:
    indices = list(range(len(values)))
    random.Random(seed).shuffle(indices)
    train_count = max(1, min(len(indices) - 1, int(len(indices) * 0.8)))
    return train_count, len(indices) - train_count


def execution_method_protocol(execution: Any) -> Optional[dict]:
    """Return the non-data-bearing method contract derived from a typed execution."""
    if not isinstance(execution, dict):
        return None
    try:
        kind = execution.get("kind")
        if kind == "cpu_train_mean_v1":
            typed = research_cycles.ExperimentExecution.model_validate(execution)
        elif kind == "cpu_docker_predictions_v1":
            typed = research_cycles.DockerPredictionsExecution.model_validate(execution)
        elif kind == "cpu_docker_metric_v1":
            typed = research_cycles.DockerMetricExecution.model_validate(execution)
        else:
            return None
        saved = typed.model_dump(mode="json")
    except Exception:
        return None

    if kind == "cpu_docker_metric_v1":
        metric = saved["metric_name"]
        direction = saved["metric_direction"]
        threshold = saved["metric_threshold"]
        protocol = {
            "version": 1,
            "execution_sha256": _sha256(_canonical_json(saved).encode("utf-8")),
            "kind": kind,
            "metric": metric,
            "direction": direction,
            "threshold": threshold,
            "data_sha256": _metric_data_digest(saved["data"]),
            "seeds": list(saved["seeds"]),
            "aggregation": "arithmetic_mean_metric_value",
            "threshold_comparison": (
                "mean_metric_value <= threshold" if direction == "lower_is_better"
                else "mean_metric_value >= threshold"
            ),
            "evaluation_integrity": "self_reported_stdout_metric_not_independently_recomputed",
            "method": {
                "code_sha256": _sha256(saved["code"].encode("utf-8")),
                "image_digest": saved["image_digest"],
                "timeout_seconds": saved["timeout_seconds"],
                "stdin_contract": "json_object_with_data_and_seed",
                "stdout_contract": "single_named_finite_metric_json_object",
                "cpu_limit": 2,
                "memory_limit_mb": 1024,
                "pids_limit": 64,
            },
        }
        return protocol

    values = saved["values"]
    per_seed = []
    for seed in saved["seeds"]:
        indices = list(range(len(values)))
        random.Random(seed).shuffle(indices)
        train_count = max(1, min(len(indices) - 1, int(len(indices) * 0.8)))
        per_seed.append({
            "seed": seed,
            "train_indices": indices[:train_count],
            "test_indices": indices[train_count:],
            "train_count": train_count,
            "test_count": len(indices) - train_count,
            "data_sha256": _runner_input_digest(values, seed),
            **({"container_input_sha256": _container_input_digest(saved, seed)}
               if kind == "cpu_docker_predictions_v1" else {}),
        })
    protocol = {
        "version": 1,
        "execution_sha256": _sha256(_canonical_json(saved).encode("utf-8")),
        "kind": kind,
        "metric": "test_rmse",
        "threshold": saved["max_test_rmse"],
        "value_count": len(values),
        "data_sha256": _data_digest(values),
        "seeds": list(saved["seeds"]),
        "split": {
            "generator": "Python random.Random(seed).shuffle",
            "input_order": "0-based",
            "train_indices": "indices[:cutoff]",
            "test_indices": "indices[cutoff:]",
            "cutoff": "max(1, min(n - 1, int(0.8 * n)))",
            "per_seed": per_seed,
        },
        "aggregation": "arithmetic_mean_test_rmse",
        "threshold_comparison": "mean_test_rmse <= threshold",
    }
    if kind == "cpu_train_mean_v1":
        protocol["method"] = {"baseline": "train_mean", "code_sha256": _TRUSTED_CODE_SHA256}
        protocol["baseline_code_sha256"] = _TRUSTED_CODE_SHA256
        protocol["evidence_id"] = "reproduction_protocol:" + protocol["execution_sha256"]
    else:
        protocol["method"] = {
            "code_sha256": _sha256(saved["code"].encode("utf-8")),
            "image_digest": saved["image_digest"],
            "timeout_seconds": saved["timeout_seconds"],
        }
    return protocol


def _container_input_digest(execution: dict, seed: int) -> str:
    values = execution["values"]
    indices = list(range(len(values)))
    random.Random(seed).shuffle(indices)
    train_count = max(1, min(len(indices) - 1, int(len(indices) * 0.8)))
    normalized = [float(value) for value in values]
    payload = {
        "code": execution["code"],
        "seed": seed,
        "test_count": len(indices) - train_count,
        "values": [normalized[index] for index in indices[:train_count]],
        "watchdog_seconds": execution["timeout_seconds"],
    }
    return _sha256(_canonical_json(payload).encode("utf-8"))


def _metric_data_digest(data: dict) -> str:
    return _sha256(_canonical_json(data).encode("utf-8"))


def _metric_container_input_digest(execution: dict, seed: int) -> str:
    payload = {
        "task": "metric",
        "code": execution["code"],
        "data": execution["data"],
        "seed": seed,
        "metric_name": execution["metric_name"],
        "watchdog_seconds": execution["timeout_seconds"],
    }
    return _sha256(_canonical_json(payload).encode("utf-8"))


def _safe_environment(result: dict) -> dict:
    environment = result.get("environment")
    if not isinstance(environment, dict):
        return {}
    safe = {}
    for key in ("python", "platform", "processor", "kernel", "runtime", "image_id", "wsl2",
                "host_os", "host_arch", "engine_os", "engine_kernel", "engine_version", "endpoint_kind"):
        value = environment.get(key)
        if isinstance(value, str):
            safe[key] = value[:256]
        elif isinstance(value, bool) and key == "wsl2":
            safe[key] = value
    return safe


def _safe_timestamp(value: Any) -> Optional[str]:
    return value[:128] if isinstance(value, str) else None


def _validate_runner_result(result: Any, execution: dict, seed: int) -> tuple[Optional[dict], Optional[str]]:
    if not isinstance(result, dict):
        return None, "baseline_result_invalid"
    code_sha256 = result.get("code_sha256")
    if code_sha256 != _TRUSTED_CODE_SHA256:
        return None, "baseline_provenance_mismatch"
    if result.get("data_sha256") != _runner_input_digest(execution["values"], seed):
        return None, "baseline_provenance_mismatch"
    if result.get("status") != "completed" or result.get("exit_code") != 0:
        seed_status = result.get("status")
        if not isinstance(seed_status, str) or seed_status not in {"timeout", "failed", "unavailable"}:
            seed_status = "failed"
        return {
            "seed": seed,
            "status": seed_status,
            "test_rmse": None,
            "started_at": _safe_timestamp(result.get("started_at")),
            "finished_at": _safe_timestamp(result.get("finished_at")),
            "duration_seconds": _finite_duration(result.get("duration_seconds")),
            "exit_code": result.get("exit_code") if isinstance(result.get("exit_code"), int) and not isinstance(result.get("exit_code"), bool) else None,
            "data_sha256": result["data_sha256"],
        }, "baseline_process_failed"
    truncation = result.get("output_truncated")
    if (not isinstance(result.get("stdout"), str) or not isinstance(truncation, dict) or
            truncation.get("stdout") is not False):
        return None, "baseline_output_invalid"
    try:
        output = json.loads(result["stdout"])
    except (TypeError, json.JSONDecodeError):
        return None, "baseline_output_invalid"
    if not isinstance(output, dict) or set(output) != {"baseline", "prediction", "test_rmse", "train_count", "test_count"}:
        return None, "baseline_output_invalid"
    if output.get("baseline") != "train_mean":
        return None, "baseline_output_invalid"
    prediction, rmse = output.get("prediction"), output.get("test_rmse")
    train_count, test_count = output.get("train_count"), output.get("test_count")
    expected_train_count, expected_test_count = _split_counts(execution["values"], seed)
    if (isinstance(prediction, bool) or not isinstance(prediction, (int, float)) or not math.isfinite(prediction) or
            isinstance(rmse, bool) or not isinstance(rmse, (int, float)) or not math.isfinite(rmse) or rmse < 0 or
            isinstance(train_count, bool) or not isinstance(train_count, int) or train_count < 1 or
            isinstance(test_count, bool) or not isinstance(test_count, int) or test_count < 1 or
            train_count != expected_train_count or test_count != expected_test_count):
        return None, "baseline_output_invalid"
    seed_result = {
        "seed": seed,
        "status": "completed",
        "test_rmse": float(rmse),
        "started_at": _safe_timestamp(result.get("started_at")),
        "finished_at": _safe_timestamp(result.get("finished_at")),
        "duration_seconds": _finite_duration(result.get("duration_seconds")),
        "exit_code": 0,
        "data_sha256": result["data_sha256"],
        "train_count": train_count,
        "test_count": test_count,
    }
    return (seed_result, None)


def _finite_duration(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _finite_nonnegative_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return False
    return math.isfinite(number) and number >= 0


def _finite_metric_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return False
    return math.isfinite(number) and abs(number) <= 1e100


_DOCKER_FAILURE_REASONS = frozenset({
    "docker_not_installed", "docker_daemon_unavailable", "docker_linux_engine_required",
    "docker_wsl2_required", "docker_image_unavailable", "docker_image_id_mismatch",
    "docker_image_declares_volumes", "container_failed",
    "container_timeout", "container_cleanup_failed", "invalid_predictions",
    "container_runner_integrity_changed", "container_provenance_mismatch",
    "invalid_container_result", "container_runner_call_failed", "aggregate_metric_invalid",
    "invalid_metric_output",
})


def _safe_docker_reason(value: Any, default: str = "container_failed") -> str:
    return value if isinstance(value, str) and value in _DOCKER_FAILURE_REASONS else default


def _validate_locked_container_result(result: Any, execution: dict, seed: int) -> tuple[Optional[dict], Optional[str]]:
    """Validate runner provenance and retain only typed metrics and safe receipts."""
    if not isinstance(result, dict):
        return None, "invalid_container_result"
    expected_data = _runner_input_digest(execution["values"], seed)
    expected_code = _sha256(execution["code"].encode("utf-8"))
    container_input = result.get("container_input_sha256")
    expected_container_input = _container_input_digest(execution, seed)
    if (result.get("code_sha256") != expected_code or
            result.get("image_digest") != execution["image_digest"] or
            result.get("data_sha256") != expected_data or
            container_input != expected_container_input):
        return None, "container_provenance_mismatch"

    status = result.get("status")
    error = _safe_docker_reason(result.get("error")) if result.get("error") is not None else None
    train_count, test_count = _split_counts(execution["values"], seed)
    exit_code = result.get("exit_code")
    common = {
        "seed": seed,
        "container_input_sha256": container_input,
        "data_sha256": expected_data,
        "train_count": train_count,
        "test_count": test_count,
        "started_at": _safe_timestamp(result.get("started_at")),
        "finished_at": _safe_timestamp(result.get("finished_at")),
        "duration_seconds": _finite_duration(result.get("duration_seconds")),
        "exit_code": exit_code if type(exit_code) is int else None,
    }
    if status != "completed" or common["exit_code"] != 0 or error is not None:
        if not isinstance(status, str) or status not in {"timeout", "failed", "unavailable"}:
            return None, "invalid_container_result"
        failure_reason = error or ("container_timeout" if status == "timeout" else "container_failed")
        return ({**common, "status": status, "test_rmse": None,
                 "failure_reason": failure_reason}, failure_reason)

    rmse = result.get("test_rmse")
    actual_train = result.get("train_count")
    actual_test = result.get("test_count")
    if (not _finite_nonnegative_number(rmse) or
            isinstance(actual_train, bool) or not isinstance(actual_train, int) or
            isinstance(actual_test, bool) or not isinstance(actual_test, int) or
            actual_train != train_count or actual_test != test_count):
        return ({**common, "status": "failed", "test_rmse": None,
                 "failure_reason": "invalid_container_result"}, "invalid_container_result")
    return ({**common, "status": "completed", "test_rmse": float(rmse)}, None)


def _locked_container_failure_seed(execution: dict, seed: int, reason: str) -> dict:
    train_count, test_count = _split_counts(execution["values"], seed)
    return {
        "seed": seed,
        "status": "failed",
        "test_rmse": None,
        "data_sha256": _runner_input_digest(execution["values"], seed),
        "container_input_sha256": _container_input_digest(execution, seed),
        "train_count": train_count,
        "test_count": test_count,
        "failure_reason": _safe_docker_reason(reason),
    }


def _validate_locked_metric_result(result: Any, execution: dict, seed: int) -> tuple[Optional[dict], Optional[str]]:
    """Validate provenance and the one predeclared generic stdout metric."""
    if not isinstance(result, dict):
        return None, "invalid_container_result"
    expected_data = _metric_data_digest(execution["data"])
    expected_code = _sha256(execution["code"].encode("utf-8"))
    container_input = result.get("container_input_sha256")
    expected_container_input = _metric_container_input_digest(execution, seed)
    if (result.get("code_sha256") != expected_code or
            result.get("image_digest") != execution["image_digest"] or
            result.get("data_sha256") != expected_data or
            container_input != expected_container_input):
        return None, "container_provenance_mismatch"

    status = result.get("status")
    error = _safe_docker_reason(result.get("error")) if result.get("error") is not None else None
    exit_code = result.get("exit_code")
    common = {
        "seed": seed,
        "container_input_sha256": container_input,
        "data_sha256": expected_data,
        "started_at": _safe_timestamp(result.get("started_at")),
        "finished_at": _safe_timestamp(result.get("finished_at")),
        "duration_seconds": _finite_duration(result.get("duration_seconds")),
        "exit_code": exit_code if type(exit_code) is int else None,
    }
    if status != "completed" or common["exit_code"] != 0 or error is not None:
        if not isinstance(status, str) or status not in {"timeout", "failed", "unavailable"}:
            return None, "invalid_container_result"
        failure_reason = error or ("container_timeout" if status == "timeout" else "container_failed")
        return ({**common, "status": status, "metric_value": None,
                 "failure_reason": failure_reason}, failure_reason)

    value = result.get("metric_value")
    metric_name = result.get("metric_name", execution["metric_name"])
    if (metric_name != execution["metric_name"] or
            not _finite_metric_number(value)):
        return ({**common, "status": "failed", "metric_value": None,
                 "failure_reason": "invalid_metric_output"}, "invalid_metric_output")
    return ({**common, "status": "completed", "metric_value": float(value)}, None)


def _metric_failure_seed(execution: dict, seed: int, reason: str) -> dict:
    return {
        "seed": seed,
        "status": "failed",
        "metric_value": None,
        "data_sha256": _metric_data_digest(execution["data"]),
        "container_input_sha256": _metric_container_input_digest(execution, seed),
        "failure_reason": _safe_docker_reason(reason),
    }


def _write_run(cycle_id: str, run_id: str, update: dict) -> dict:
    with _state_lock:
        with storage.transaction() as con:
            ledger = _load_ledger(con, cycle_id)
            for index, run in enumerate(ledger["runs"]):
                if run.get("id") == run_id:
                    run.update(update)
                    ledger["runs"][index] = run
                    _save_ledger(con, cycle_id, ledger)
                    return _run_view(run)
    raise HTTPException(503, "The reserved experiment run disappeared from its ledger.")


def _reserve_run(cycle_id: str, payload: ExperimentRunRequest, digest: str, *,
                 automation_revision: Optional[int] = None) -> tuple[Optional[dict], Optional[tuple[dict, dict]]]:
    """Reserve a new run or return the exact prior operation under a DB lock."""
    with _state_lock:
        with storage.transaction() as con:
            con.execute("BEGIN IMMEDIATE")
            cycle = _cycle_row(con, cycle_id)
            if automation_revision is not None:
                if (isinstance(automation_revision, bool) or
                        not isinstance(automation_revision, int) or
                        cycle["revision"] != automation_revision):
                    raise HTTPException(409, "The research cycle revision changed; reload before starting automation.")
                from . import research_automation
                if not research_automation._enabled(con, cycle_id):
                    raise HTTPException(409, "Experiment automation is not enabled for this cycle.")
            ledger = _load_ledger(con, cycle_id)
            _recover_orphans(con, cycle_id, ledger)
            for previous in ledger["runs"]:
                if previous.get("operation_id") == payload.operation_id:
                    if previous.get("request_hash") != digest:
                        raise HTTPException(409, "operation_id is already used by a different experiment run.")
                    return _run_view(previous), None
            if automation_revision is not None:
                from . import research_workflow
                workflow = research_workflow._latest_state(con, cycle_id)
                if (not isinstance(workflow, dict) or workflow.get("phase") != "ready" or
                        workflow.get("stage") != "report" or
                        workflow.get("revision") != automation_revision):
                    raise HTTPException(409, "The managed workflow is no longer ready to start an experiment.")
                plan_ref = (workflow.get("artifacts", {}).get("experiment_plan")
                            if isinstance(workflow.get("artifacts"), dict) else None)
                if not isinstance(plan_ref, dict) or plan_ref.get("plan_hash") != payload.plan_hash:
                    raise HTTPException(409, "The approved workflow plan changed; refresh before starting.")
            if cycle["current_stage"] == "experiment_plan" and research_cycles._workflow_managed(con, cycle_id):
                raise HTTPException(409, "The revised experiment requires a new local approval.")
            plan_row = research_cycles.experiment_plan_row(con, cycle_id)
            preview, reason = _current_preview(cycle, plan_row)
            if preview is None:
                raise HTTPException(409, f"Experiment is not runnable ({reason}).")
            if payload.plan_hash != preview["plan_hash"] or payload.preview_hash != preview["preview_hash"]:
                raise HTTPException(409, "The locked experiment preview changed; reload before running.")
            per_plan = [run for run in ledger["runs"] if run.get("plan_hash") == preview["plan_hash"]]
            if len(per_plan) >= MAX_RUNS_PER_PLAN:
                raise HTTPException(409, "This immutable plan already has three run attempts.")
            if len(ledger["runs"]) >= MAX_CYCLE_RUNS:
                raise HTTPException(409, "This cycle has reached its bounded run ledger limit.")
            now = _now()
            execution = preview["execution"]
            is_generic_metric = execution["kind"] == "cpu_docker_metric_v1"
            run = {
                "id": storage.new_id(),
                "cycle_id": cycle_id,
                "operation_id": payload.operation_id,
                "request_hash": digest,
                "status": "running",
                "plan_id": preview["plan_id"],
                "plan_hash": preview["plan_hash"],
                "preview_hash": preview["preview_hash"],
                "code_sha256": preview["code_sha256"],
                "data_sha256": (_metric_data_digest(execution["data"]) if is_generic_metric
                                else _data_digest(execution["values"])),
                "metric": execution["metric_name"] if is_generic_metric else "test_rmse",
                "threshold": execution["metric_threshold"] if is_generic_metric else execution["max_test_rmse"],
                "outcome": None,
                "seed_results": [],
                "environment": {},
                "started_at": now,
                "finished_at": None,
                "duration_seconds": None,
                "failure_reason": None,
            }
            if execution["kind"] == "cpu_docker_predictions_v1":
                run["image_digest"] = execution["image_digest"]
                run["runner_sha256"] = preview["runner_sha256"]
            if is_generic_metric:
                run["direction"] = execution["metric_direction"]
                run["mean_metric_value"] = None
                run["image_digest"] = execution["image_digest"]
                run["runner_sha256"] = preview["runner_sha256"]
            else:
                run["mean_test_rmse"] = None
            ledger["runs"].append(run)
            _save_ledger(con, cycle_id, ledger)
        # The state lock is still held, so a concurrent GET cannot mistake the
        # just-committed reservation for an orphan before registration.
        _active_run_ids.add(run["id"])
        return None, (run, execution)


def _terminalize(cycle_id: str, run_id: str, status: str, reason: Optional[str], started_tick: float,
                 *, environment: Optional[dict] = None, mean_rmse: Optional[float] = None,
                 mean_metric_value: Optional[float] = None,
                 outcome: Optional[str] = None) -> dict:
    update = {
        "status": status,
        "failure_reason": reason,
        "finished_at": _now(),
        "duration_seconds": max(0.0, time.monotonic() - started_tick),
    }
    if environment is not None:
        update["environment"] = environment
    if mean_rmse is not None:
        update["mean_test_rmse"] = mean_rmse
    if mean_metric_value is not None:
        update["mean_metric_value"] = mean_metric_value
    if outcome is not None:
        update["outcome"] = outcome
    return _write_run(cycle_id, run_id, update)


def _execute_reserved(cycle_id: str, run: dict, execution: dict) -> dict:
    if execution["kind"] == "cpu_docker_predictions_v1":
        return _execute_locked_container_reserved(cycle_id, run, execution)
    if execution["kind"] == "cpu_docker_metric_v1":
        return _execute_locked_metric_reserved(cycle_id, run, execution)
    started_tick = time.monotonic()
    all_rmse = []
    seed_results = []
    environment: dict = {}
    try:
        if (experiment_runner.run_baseline is not _TRUSTED_RUN_BASELINE or
                hashlib.sha256(experiment_runner.BASELINE_CODE.encode("utf-8")).hexdigest() != _TRUSTED_CODE_SHA256):
            return _terminalize(cycle_id, run["id"], "failed", "baseline_integrity_changed", started_tick)
        for seed in execution["seeds"]:
            try:
                result = _TRUSTED_RUN_BASELINE(execution["values"], seed=seed, timeout=5)
            except Exception:
                return _terminalize(cycle_id, run["id"], "failed", "baseline_call_failed", started_tick,
                                    environment=environment)
            seed_result, reason = _validate_runner_result(result, execution, seed)
            if reason:
                # Preserve only outputs with verified provenance. A failed
                # subprocess result may be recorded if its input hash passed;
                # invalid JSON/provenance contributes no seed result.
                if seed_result is not None:
                    seed_results.append(seed_result)
                    _write_run(cycle_id, run["id"], {
                        "seed_results": seed_results,
                        "environment": _safe_environment(result),
                    })
                return _terminalize(cycle_id, run["id"], "failed", reason, started_tick,
                                    environment=_safe_environment(result) if isinstance(result, dict) else environment)
            assert seed_result is not None
            all_rmse.append(seed_result["test_rmse"])
            seed_results.append(seed_result)
            environment = _safe_environment(result)
            _write_run(cycle_id, run["id"], {
                "seed_results": seed_results,
                "environment": environment,
            })
        mean_rmse = sum(all_rmse) / len(all_rmse)
        if not math.isfinite(mean_rmse):
            return _terminalize(cycle_id, run["id"], "failed", "aggregate_metric_invalid", started_tick,
                                environment=environment)
        outcome = "within_threshold" if mean_rmse <= execution["max_test_rmse"] else "exceeds_threshold"
        return _terminalize(cycle_id, run["id"], "completed", None, started_tick,
                            environment=environment, mean_rmse=mean_rmse, outcome=outcome)
    except BaseException:
        # Keep the durable reservation recoverable as an interruption if the
        # request thread is cancelled or the process is winding down.
        raise


def _execute_locked_container_reserved(cycle_id: str, run: dict, execution: dict) -> dict:
    started_tick = time.monotonic()
    runner = getattr(experiment_runner, "run_locked_container", None)
    fingerprint = getattr(experiment_runner, "locked_container_fingerprint", None)
    try:
        current_fingerprint = fingerprint() if callable(fingerprint) else None
    except Exception:
        current_fingerprint = None
    if (not callable(runner) or runner is not _TRUSTED_RUN_LOCKED_CONTAINER or
            not callable(fingerprint) or fingerprint is not _TRUSTED_LOCKED_CONTAINER_FINGERPRINT or
            current_fingerprint != run.get("runner_sha256")):
        return _terminalize(cycle_id, run["id"], "failed", "container_runner_integrity_changed", started_tick)

    seed_results = []
    all_rmse = []
    environment: dict = {}
    for seed in execution["seeds"]:
        try:
            result = runner(
                execution["code"], execution["values"], execution["image_digest"],
                seed=seed, timeout=execution["timeout_seconds"],
            )
        except Exception:
            seed_results.append(_locked_container_failure_seed(execution, seed, "container_runner_call_failed"))
            _write_run(cycle_id, run["id"], {"seed_results": seed_results})
            return _terminalize(cycle_id, run["id"], "failed", "container_runner_call_failed", started_tick,
                                environment=environment)
        seed_result, reason = _validate_locked_container_result(result, execution, seed)
        if reason:
            if seed_result is None:
                seed_result = _locked_container_failure_seed(execution, seed, reason)
            seed_results.append(seed_result)
            if isinstance(result, dict):
                environment = _safe_environment(result)
            _write_run(cycle_id, run["id"], {"seed_results": seed_results, "environment": environment})
            return _terminalize(cycle_id, run["id"], "failed", reason, started_tick, environment=environment)
        assert seed_result is not None
        seed_results.append(seed_result)
        all_rmse.append(seed_result["test_rmse"])
        environment = _safe_environment(result)
        _write_run(cycle_id, run["id"], {"seed_results": seed_results, "environment": environment})

    mean_rmse = sum(all_rmse) / len(all_rmse)
    if not math.isfinite(mean_rmse):
        return _terminalize(cycle_id, run["id"], "failed", "aggregate_metric_invalid", started_tick,
                            environment=environment)
    outcome = "within_threshold" if mean_rmse <= execution["max_test_rmse"] else "exceeds_threshold"
    return _terminalize(cycle_id, run["id"], "completed", None, started_tick,
                        environment=environment, mean_rmse=mean_rmse, outcome=outcome)


def _execute_locked_metric_reserved(cycle_id: str, run: dict, execution: dict) -> dict:
    started_tick = time.monotonic()
    runner = getattr(experiment_runner, "run_locked_metric_container", None)
    fingerprint = getattr(experiment_runner, "locked_container_fingerprint", None)
    try:
        current_fingerprint = fingerprint() if callable(fingerprint) else None
    except Exception:
        current_fingerprint = None
    if (not callable(runner) or runner is not _TRUSTED_RUN_LOCKED_METRIC_CONTAINER or
            not callable(fingerprint) or fingerprint is not _TRUSTED_LOCKED_CONTAINER_FINGERPRINT or
            current_fingerprint != run.get("runner_sha256")):
        return _terminalize(cycle_id, run["id"], "failed", "container_runner_integrity_changed", started_tick)

    seed_results = []
    metric_values = []
    environment: dict = {}
    for seed in execution["seeds"]:
        try:
            result = runner(
                execution["code"], execution["data"], execution["image_digest"],
                execution["metric_name"], seed=seed, timeout=execution["timeout_seconds"],
            )
        except Exception:
            seed_results.append(_metric_failure_seed(execution, seed, "container_runner_call_failed"))
            _write_run(cycle_id, run["id"], {"seed_results": seed_results})
            return _terminalize(cycle_id, run["id"], "failed", "container_runner_call_failed", started_tick,
                                environment=environment)
        seed_result, reason = _validate_locked_metric_result(result, execution, seed)
        if reason:
            if seed_result is None:
                seed_result = _metric_failure_seed(execution, seed, reason)
            seed_results.append(seed_result)
            if isinstance(result, dict):
                environment = _safe_environment(result)
            _write_run(cycle_id, run["id"], {"seed_results": seed_results, "environment": environment})
            return _terminalize(cycle_id, run["id"], "failed", reason, started_tick, environment=environment)
        assert seed_result is not None
        seed_results.append(seed_result)
        metric_values.append(seed_result["metric_value"])
        environment = _safe_environment(result)
        _write_run(cycle_id, run["id"], {"seed_results": seed_results, "environment": environment})

    mean_value = sum(metric_values) / len(metric_values)
    if not math.isfinite(mean_value):
        return _terminalize(cycle_id, run["id"], "failed", "aggregate_metric_invalid", started_tick,
                            environment=environment)
    if execution["metric_direction"] == "lower_is_better":
        within_threshold = mean_value <= execution["metric_threshold"]
    else:
        within_threshold = mean_value >= execution["metric_threshold"]
    outcome = "within_threshold" if within_threshold else "exceeds_threshold"
    return _terminalize(cycle_id, run["id"], "completed", None, started_tick,
                        environment=environment, mean_metric_value=mean_value, outcome=outcome)


@router.post("/api/research-cycles/{cycle_id}/experiment-runs")
def create_experiment_run(payload: ExperimentRunRequest, cycle_id: str = Path(min_length=1, max_length=128)):
    digest = _request_digest(payload)
    # Exact retries, including retries after restart, return their existing
    # attempt before the UI has to obtain a fresh preview.
    read_result, runs = _active_cycle_and_ledger(cycle_id)
    for previous in runs:
        if previous.get("operation_id") == payload.operation_id:
            if previous.get("request_hash") != digest:
                raise HTTPException(409, "operation_id is already used by a different experiment run.")
            return {"run": _run_view(previous), "replayed": True}

    if not _execution_lock.acquire(blocking=False):
        # A concurrent identical request may have reserved after the first
        # lookup. Re-read once and replay it; never queue a second process.
        _, fresh_runs = _active_cycle_and_ledger(cycle_id)
        for previous in fresh_runs:
            if previous.get("operation_id") == payload.operation_id:
                if previous.get("request_hash") != digest:
                    raise HTTPException(409, "operation_id is already used by a different experiment run.")
                return {"run": _run_view(previous), "replayed": True}
        raise HTTPException(409, "A CPU experiment run is already in progress.")

    try:
        replay, reservation = _reserve_run(cycle_id, payload, digest)
        if replay is not None:
            return {"run": replay, "replayed": True}
        assert reservation is not None
        reserved, execution = reservation
        result = _execute_reserved(cycle_id, reserved, execution)
        return {"run": result, "replayed": False}
    except BaseException:
        # For exceptions outside ordinary runner failures, orphan recovery on
        # the next GET/POST will terminalize this reservation as interrupted.
        raise
    finally:
        with _state_lock:
            if "reserved" in locals() and reserved is not None:
                _active_run_ids.discard(reserved["id"])
        _execution_lock.release()


def _reportable_metric_run(con: sqlite3.Connection, cycle_id: str, plan_hash: str,
                          plan_row, execution: dict, run: dict) -> Optional[dict]:
    if (run.get("metric") != execution["metric_name"] or
            run.get("direction") != execution["metric_direction"] or
            run.get("threshold") != execution["metric_threshold"] or
            not _finite_metric_number(run.get("threshold")) or
            run.get("data_sha256") != _metric_data_digest(execution["data"]) or
            run.get("code_sha256") != _sha256(execution["code"].encode("utf-8")) or
            run.get("image_digest") != execution["image_digest"] or
            not isinstance(run.get("runner_sha256"), str) or
            not _IMAGE_ID.fullmatch(run["runner_sha256"])):
        return None
    binding = {
        "plan_id": plan_row["id"],
        "plan_hash": plan_hash,
        "execution": execution,
        "code_sha256": run["code_sha256"],
        "runner_sha256": run["runner_sha256"],
    }
    if run.get("preview_hash") != _sha256(_canonical_json(binding).encode("utf-8")):
        return None

    raw_seed_results = run.get("seed_results")
    if not isinstance(raw_seed_results, list) or len(raw_seed_results) > len(execution["seeds"]):
        return None
    successes = []
    validated_seed_results = []
    encountered_failure = False
    for index, item in enumerate(raw_seed_results):
        if not isinstance(item, dict) or item.get("seed") != execution["seeds"][index]:
            return None
        seed = execution["seeds"][index]
        if (item.get("data_sha256") != _metric_data_digest(execution["data"]) or
                item.get("container_input_sha256") != _metric_container_input_digest(execution, seed)):
            return None
        metric_value = item.get("metric_value")
        seed_receipt = {
            "seed": seed,
            "status": item.get("status"),
            "metric_value": float(metric_value) if _finite_metric_number(metric_value) else None,
            "data_sha256": item["data_sha256"],
            "container_input_sha256": item["container_input_sha256"],
            "duration_seconds": _finite_duration(item.get("duration_seconds")),
        }
        if item.get("status") == "completed":
            if (encountered_failure or not _finite_metric_number(metric_value) or
                    item.get("exit_code") != 0 or isinstance(item.get("exit_code"), bool) or
                    item.get("failure_reason") is not None):
                return None
            successes.append(float(metric_value))
        else:
            if (index != len(raw_seed_results) - 1 or metric_value is not None or
                    item.get("status") not in {"timeout", "failed", "unavailable"}):
                return None
            reason = item.get("failure_reason")
            if not isinstance(reason, str) or reason not in _DOCKER_FAILURE_REASONS:
                return None
            encountered_failure = True
            seed_receipt["failure_reason"] = reason
        validated_seed_results.append(seed_receipt)

    status = run["status"]
    if status == "completed":
        if (len(raw_seed_results) != len(execution["seeds"]) or encountered_failure or
                run.get("failure_reason") is not None or not successes):
            return None
        mean_value = sum(successes) / len(successes)
        if not _finite_metric_number(run.get("mean_metric_value")):
            return None
        if not math.isclose(float(run["mean_metric_value"]), mean_value, rel_tol=1e-12, abs_tol=1e-12):
            return None
        within = (mean_value <= execution["metric_threshold"]
                  if execution["metric_direction"] == "lower_is_better"
                  else mean_value >= execution["metric_threshold"])
        expected_outcome = "within_threshold" if within else "exceeds_threshold"
        if run.get("outcome") != expected_outcome:
            return None
    else:
        if run.get("mean_metric_value") is not None or run.get("outcome") is not None:
            return None
        if status == "failed":
            if not isinstance(run.get("failure_reason"), str) or run["failure_reason"] not in _DOCKER_FAILURE_REASONS:
                return None
        elif run.get("failure_reason") != "process_restarted":
            return None

    protocol = execution_method_protocol(execution)
    if protocol is None:
        return None
    receipt = {
        "run_id": run["id"],
        "plan_id": plan_row["id"],
        "plan_hash": plan_hash,
        "status": status,
        "metrics": ({execution["metric_name"]: float(run["mean_metric_value"])}
                    if status == "completed" else {}),
        "evaluation": {
            "metric": execution["metric_name"],
            "direction": execution["metric_direction"],
            "threshold": execution["metric_threshold"],
            "outcome": run.get("outcome") if status == "completed" else None,
        },
        "seed_results": validated_seed_results,
        "method_protocol": protocol,
        "code_sha256": run["code_sha256"],
        "data_sha256": run["data_sha256"],
        "image_digest": run["image_digest"],
        "runner_sha256": run["runner_sha256"],
        "started_at": run.get("started_at"),
        "finished_at": run.get("finished_at"),
    }
    if status != "completed" and run.get("failure_reason"):
        receipt["reason"] = run["failure_reason"]
    return receipt


def reportable_run(con: sqlite3.Connection, cycle_id: str, plan_hash: str, run_id: str) -> Optional[dict]:
    """Return a compact terminal receipt tied to the current immutable plan."""
    if con.execute("SELECT 1 FROM research_cycles WHERE id=?", (cycle_id,)).fetchone() is None:
        return None
    plan_row = research_cycles.experiment_plan_row(con, cycle_id, plan_hash)
    if plan_row is None or not bool(plan_row["locked"]) or plan_row["plan_hash"] != plan_hash:
        return None
    if (not isinstance(plan_row["plan_json"], str) or
            _sha256(plan_row["plan_json"].encode("utf-8")) != plan_hash):
        return None
    try:
        typed_plan = json.loads(plan_row["plan_json"])
    except (TypeError, json.JSONDecodeError):
        return None
    execution, invalid_reason = _validated_execution(typed_plan)
    if execution is None or invalid_reason is not None:
        return None
    ledger = _load_ledger(con, cycle_id)
    run = next((item for item in ledger["runs"] if item.get("id") == run_id), None)
    if (run is None or run.get("cycle_id") != cycle_id or run.get("plan_id") != plan_row["id"] or
            run.get("plan_hash") != plan_hash or not isinstance(run.get("status"), str) or
            run.get("status") not in {"completed", "failed", "interrupted"}):
        return None
    if execution["kind"] == "cpu_docker_metric_v1":
        return _reportable_metric_run(con, cycle_id, plan_hash, plan_row, execution, run)
    if (run.get("metric") != "test_rmse" or run.get("threshold") != execution["max_test_rmse"] or
            not _finite_nonnegative_number(run.get("threshold")) or
            run.get("data_sha256") != _data_digest(execution["values"]) or
            not isinstance(run.get("code_sha256"), str) or not _HEX_256.fullmatch(run["code_sha256"])):
        return None
    docker_execution = execution["kind"] == "cpu_docker_predictions_v1"
    if docker_execution:
        if (run.get("image_digest") != execution["image_digest"] or
                not isinstance(run.get("runner_sha256"), str) or
                not _IMAGE_ID.fullmatch(run["runner_sha256"]) or
                run.get("code_sha256") != _sha256(execution["code"].encode("utf-8"))):
            return None
        binding = {
            "plan_id": plan_row["id"],
            "plan_hash": plan_hash,
            "execution": execution,
            "code_sha256": run["code_sha256"],
            "runner_sha256": run["runner_sha256"],
        }
    else:
        binding = {
            "plan_id": plan_row["id"],
            "plan_hash": plan_hash,
            "execution": execution,
            "code_sha256": run["code_sha256"],
        }
    if run.get("preview_hash") != _sha256(_canonical_json(binding).encode("utf-8")):
        return None

    raw_seed_results = run.get("seed_results")
    if not isinstance(raw_seed_results, list) or len(raw_seed_results) > len(execution["seeds"]):
        return None
    validated_successes = []
    validated_seed_results = []
    encountered_failure = False
    for index, item in enumerate(raw_seed_results):
        if not isinstance(item, dict) or item.get("seed") != execution["seeds"][index]:
            return None
        seed = execution["seeds"][index]
        if item.get("data_sha256") != _runner_input_digest(execution["values"], seed):
            return None
        train_count, test_count = _split_counts(execution["values"], seed)
        value = item.get("test_rmse")
        if item.get("status") == "completed":
            if encountered_failure or not _finite_nonnegative_number(value):
                return None
            validated_successes.append({"seed": seed, "test_rmse": float(value)})
            seed_receipt = {
                "seed": seed, "status": "completed", "test_rmse": float(value),
                "data_sha256": item["data_sha256"],
                "train_count": train_count, "test_count": test_count,
            }
            if docker_execution:
                if (item.get("container_input_sha256") != _container_input_digest(execution, seed) or
                        item.get("train_count") != train_count or item.get("test_count") != test_count or
                        isinstance(item.get("train_count"), bool) or isinstance(item.get("test_count"), bool)):
                    return None
                seed_receipt["container_input_sha256"] = item["container_input_sha256"]
            validated_seed_results.append(seed_receipt)
        else:
            if (index != len(raw_seed_results) - 1 or value is not None or
                    item.get("status") not in {"timeout", "failed", "unavailable"}):
                return None
            encountered_failure = True
            seed_receipt = {
                "seed": seed, "status": item["status"], "test_rmse": None,
                "data_sha256": item["data_sha256"],
                "train_count": train_count, "test_count": test_count,
            }
            if docker_execution:
                failure_reason = item.get("failure_reason")
                if (item.get("container_input_sha256") != _container_input_digest(execution, seed) or
                        item.get("train_count") != train_count or item.get("test_count") != test_count or
                        isinstance(item.get("train_count"), bool) or isinstance(item.get("test_count"), bool) or
                        not isinstance(failure_reason, str) or failure_reason not in _DOCKER_FAILURE_REASONS):
                    return None
                seed_receipt["container_input_sha256"] = item["container_input_sha256"]
                seed_receipt["failure_reason"] = failure_reason
            validated_seed_results.append(seed_receipt)

    status = run["status"]
    if status == "completed":
        if (len(raw_seed_results) != len(execution["seeds"]) or encountered_failure or
                run.get("failure_reason") is not None or not validated_successes):
            return None
        mean_rmse = sum(item["test_rmse"] for item in validated_successes) / len(validated_successes)
        expected_outcome = "within_threshold" if mean_rmse <= execution["max_test_rmse"] else "exceeds_threshold"
        stored_mean = run.get("mean_test_rmse")
        if (not _finite_nonnegative_number(stored_mean) or
                not math.isclose(float(stored_mean), mean_rmse, rel_tol=1e-12, abs_tol=1e-12) or
                run.get("outcome") != expected_outcome):
            return None
    else:
        if run.get("mean_test_rmse") is not None or run.get("outcome") is not None:
            return None
        if status == "failed":
            failure_reason = run.get("failure_reason")
            allowed_failure_reasons = {
                "baseline_integrity_changed", "baseline_call_failed", "baseline_process_failed",
                "baseline_output_invalid", "baseline_provenance_mismatch", "aggregate_metric_invalid",
            } | _DOCKER_FAILURE_REASONS
            if not isinstance(failure_reason, str) or failure_reason not in allowed_failure_reasons:
                return None
        if status == "interrupted" and run.get("failure_reason") != "process_restarted":
            return None

    method_protocol = execution_method_protocol(execution)
    if method_protocol is None:
        return None
    receipt = {
        "run_id": run["id"],
        "plan_id": plan_row["id"],
        "plan_hash": plan_hash,
        "status": status,
        "metrics": {"test_rmse": float(run["mean_test_rmse"])} if status == "completed" else {},
        "evaluation": {
            "metric": "test_rmse",
            "threshold": execution["max_test_rmse"],
            "outcome": run.get("outcome") if status == "completed" else None,
        },
        "seed_results": validated_seed_results,
        "method_protocol": method_protocol,
        "code_sha256": run.get("code_sha256"),
        "data_sha256": run.get("data_sha256"),
        "started_at": run.get("started_at"),
        "finished_at": run.get("finished_at"),
    }
    if docker_execution:
        receipt["image_digest"] = run["image_digest"]
        receipt["runner_sha256"] = run["runner_sha256"]
    if status != "completed" and run.get("failure_reason"):
        receipt["reason"] = run["failure_reason"]
    return receipt
