"""Operator consent and asynchronous starts for approved research experiments."""
from __future__ import annotations

import json
import os
import hashlib
import threading
import time

from fastapi import APIRouter, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from . import research_experiments as experiments
from . import research_cycles, research_next_action, research_workflow, storage

router = APIRouter(prefix="/api/research-cycles/{cycle_id}/experiment-automation")
_SETTING_PREFIX = "research_experiment_automation:v1:"


def local_runtime() -> dict | None:
    """Return the configured image ID without sharing paths or arbitrary settings."""
    path = storage.ROOT / ".env.research-runtime.json"
    try:
        with path.open(encoding="utf-8") as stream:
            saved = json.loads(stream.read(4096))
    except (OSError, ValueError):
        return None
    digest = saved.get("image_digest") if isinstance(saved, dict) else None
    if not isinstance(digest, str) or experiments._IMAGE_ID.fullmatch(digest) is None:
        return None
    return {"image_digest": digest, "runtime": "pytorch_cpu", "max_seed_seconds": 180}


class AutomationPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool
    share_receipts: StrictBool = False


class AutomationStart(experiments.ExperimentRunRequest):
    expected_revision: int = Field(ge=0, strict=True)


def _workspace() -> str:
    return hashlib.sha256(os.path.normcase(str(storage.data_dir())).encode("utf-8")).hexdigest()


def _policy(con, cycle_id: str) -> dict:
    row = con.execute("SELECT value FROM settings WHERE key=?", (_SETTING_PREFIX + cycle_id,)).fetchone()
    try:
        saved = json.loads(row["value"]) if row else {}
    except (TypeError, ValueError):
        saved = {}
    enabled = (isinstance(saved, dict) and saved.get("workspace") == _workspace()
               and saved.get("enabled") is True)
    return {"enabled": enabled, "share_receipts": enabled and saved.get("share_receipts") is True}


def _enabled(con, cycle_id: str) -> bool:
    return _policy(con, cycle_id)["enabled"]


@router.get("")
def get_automation(cycle_id: str = Path(min_length=1, max_length=128)):
    with storage.transaction() as con:
        experiments._cycle_row(con, cycle_id)
        return _policy(con, cycle_id)


@router.put("")
def set_automation(payload: AutomationPolicy, cycle_id: str = Path(min_length=1, max_length=128)):
    with storage.transaction() as con:
        con.execute("BEGIN IMMEDIATE")
        experiments._cycle_row(con, cycle_id)
        if not research_cycles._workflow_managed(con, cycle_id):
            raise HTTPException(409, "Start a managed research workflow before enabling automation.")
        if payload.enabled:
            saved = {**payload.model_dump(), "workspace": _workspace()}
            con.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",
                        (_SETTING_PREFIX + cycle_id, json.dumps(saved)))
        else:
            con.execute("DELETE FROM settings WHERE key=?", (_SETTING_PREFIX + cycle_id,))
        return _policy(con, cycle_id)


def _brief(run: dict) -> dict:
    return {key: run[key] for key in ("id", "status") if key in run}


def _status(cycle_id: str) -> dict:
    with experiments._state_lock:
        with storage.transaction() as con:
            cycle = experiments._cycle_row(con, cycle_id)
            workflow = research_workflow._latest_state(con, cycle_id)
            policy = _policy(con, cycle_id)
            result = {"state": "no_action", "cycle_revision": cycle["revision"], **policy}
            if not workflow or workflow.get("phase") != "ready" or workflow.get("stage") != "report":
                return result
            ledger = experiments._load_ledger(con, cycle_id)
            experiments._recover_orphans(con, cycle_id, ledger)
            next_kind = research_next_action.describe(con, cycle, workflow)["kind"]
            result["state"] = {
                "experiment_running": "running",
                "experiment_auto": "can_start",
                "experiment": "waiting_for_user",
                "experiment_unavailable": "waiting_for_user",
                "agent": "ready_for_report",
            }.get(next_kind, "no_action")
            plan_hash = (workflow["artifacts"].get("experiment_plan") or {}).get("plan_hash")
            if result["state"] == "ready_for_report":
                artifact = {"summary": "<scope, outcome and limitations>"}
                if plan_hash:
                    artifact["run_id"] = "<terminal run ID>"
                if workflow.get("track") == "reproduction":
                    artifact["repeat_run_id"] = "<second completed matching run ID>"
                result["report_submission"] = {
                    "tool": "research_workflow_action", "action": "submit",
                    "expected_revision": cycle["revision"], "artifact": artifact,
                    "rule": "Pass these fields directly inside artifact without a report wrapper.",
                }
            if result["state"] == "can_start":
                plan = research_cycles.experiment_plan_row(con, cycle_id)
                preview, _ = experiments._current_preview(cycle, plan)
                result.update(plan_hash=preview["plan_hash"], preview_hash=preview["preview_hash"])
            if policy["share_receipts"] and plan_hash:
                result["runs"] = []
                for run in ledger["runs"]:
                    if run.get("plan_hash") != plan_hash or run.get("status") == "running":
                        continue
                    receipt = experiments.reportable_run(con, cycle_id, plan_hash, run["id"])
                    if receipt:
                        result["runs"].append({key: receipt[key] for key in (
                            "run_id", "status", "plan_hash", "metrics", "evaluation",
                            "code_sha256", "data_sha256", "image_digest",
                        ) if key in receipt})
            return result


@router.get("/status")
def automation_status(cycle_id: str = Path(min_length=1, max_length=128),
                      wait_seconds: int = Query(0, ge=0, le=12)):
    deadline = time.monotonic() + wait_seconds
    while True:
        result = _status(cycle_id)
        if result["state"] != "running" or time.monotonic() >= deadline:
            return result
        time.sleep(min(0.5, max(0, deadline - time.monotonic())))


def _background_run(cycle_id: str, run: dict, execution: dict) -> None:
    try:
        experiments._execute_reserved(cycle_id, run, execution)
    finally:
        with experiments._state_lock:
            experiments._active_run_ids.discard(run["id"])
        experiments._execution_lock.release()


@router.post("/start")
def start_automation(payload: AutomationStart, cycle_id: str = Path(min_length=1, max_length=128)):
    request = experiments.ExperimentRunRequest(**payload.model_dump(exclude={"expected_revision"}))
    digest = experiments._request_digest(request)

    # Check exact retries before attempting to take the single-worker lock.
    with experiments._state_lock:
        with storage.transaction() as con:
            cycle = experiments._cycle_row(con, cycle_id)
            if not _enabled(con, cycle_id) or cycle["revision"] != payload.expected_revision:
                raise HTTPException(409, "Automation is disabled or the workflow changed. Refresh the cycle.")
            for run in experiments._load_ledger(con, cycle_id)["runs"]:
                if run.get("operation_id") == request.operation_id:
                    if run.get("request_hash") != digest:
                        raise HTTPException(409, "This operation ID is already used for a different run.")
                    return {"run": _brief(run), "replayed": True}

    if not experiments._execution_lock.acquire(blocking=False):
        raise HTTPException(409, "An experiment is already running. Check its status and retry if needed.")
    launched = False
    run = None
    try:
        # These checks are repeated inside the same transaction as reservation.
        replay, reservation = experiments._reserve_run(
            cycle_id, request, digest, automation_revision=payload.expected_revision)
        if replay is not None:
            return {"run": _brief(replay), "replayed": True}
        assert reservation is not None
        run, execution = reservation
        worker = threading.Thread(target=_background_run, args=(cycle_id, run, execution),
                                  name="easyresearch-experiment", daemon=True)
        worker.start()
        launched = True
        return {"run": _brief(run), "replayed": False}
    finally:
        if not launched:
            if run is not None:
                with experiments._state_lock:
                    experiments._active_run_ids.discard(run["id"])
            experiments._execution_lock.release()
