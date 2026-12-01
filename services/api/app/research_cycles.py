"""Durable, local research-cycle state and append-only learning records."""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from datetime import date
from typing import Annotated, Any, Dict, Literal, Optional, Union

from fastapi import APIRouter, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator, model_validator

from . import storage

router = APIRouter()

MAX_PAGE_SIZE = 200
MAX_ARTIFACT_BYTES = 64 * 1024
MAX_EVIDENCE_BYTES = 64 * 1024
MAX_LESSON_EVIDENCE_BYTES = 32 * 1024
MAX_PLAN_BYTES = 32 * 1024

CycleStage = Literal[
    "planning", "literature_search", "close_reading", "hypothesis", "verification",
    "contribution", "experiment_plan", "report", "lessons",
]
EventStatus = Literal["recorded", "draft", "candidate", "pass", "revise", "reject", "approved", "completed", "paused"]
GateMode = Literal["careful", "normal", "mostly_automatic"]

STAGES = frozenset(("planning", "literature_search", "close_reading", "hypothesis", "verification",
                    "contribution", "experiment_plan", "report", "lessons"))
EVENT_STATUSES = frozenset(("recorded", "draft", "candidate", "pass", "revise", "reject", "approved", "completed", "paused"))
GATE_KEYS = frozenset(("research_plan", "hypothesis_list", "rollback_after_reject", "contribution_confirmation",
                       "experiment_plan_lock", "lesson_append", "skill_prompt_change"))
MANDATORY_GATES = frozenset(("experiment_plan_lock", "skill_prompt_change"))

_BASE_POLICIES = {
    "careful": {
        "research_plan": True, "hypothesis_list": True, "rollback_after_reject": True,
        "contribution_confirmation": True, "experiment_plan_lock": True,
        "lesson_append": True, "skill_prompt_change": True,
    },
    "normal": {
        "research_plan": False, "hypothesis_list": False, "rollback_after_reject": False,
        "contribution_confirmation": True, "experiment_plan_lock": True,
        "lesson_append": False, "skill_prompt_change": True,
    },
    "mostly_automatic": {
        "research_plan": False, "hypothesis_list": False, "rollback_after_reject": False,
        "contribution_confirmation": False, "experiment_plan_lock": True,
        "lesson_append": False, "skill_prompt_change": True,
    },
}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CycleCreate(StrictModel):
    topic: StrictStr = Field(min_length=1, max_length=2000)
    operation_id: StrictStr = Field(min_length=1, max_length=128)
    project_id: Optional[StrictStr] = Field(default=None, min_length=1, max_length=128)

    @field_validator("topic", "operation_id", "project_id")
    @classmethod
    def nonblank(cls, value):
        if value is not None and not value.strip():
            raise ValueError("값을 비워 둘 수 없습니다.")
        return value.strip() if value is not None else value


class CycleEventCreate(StrictModel):
    operation_id: StrictStr = Field(min_length=1, max_length=128)
    expected_revision: StrictInt = Field(ge=0)
    stage: CycleStage
    kind: StrictStr = Field(min_length=1, max_length=80)
    artifact: Dict[str, Any] = Field(default_factory=dict)
    status: Optional[EventStatus] = None

    @field_validator("operation_id")
    @classmethod
    def operation_id_nonblank(cls, value):
        if not value.strip():
            raise ValueError("operation_id를 비워 둘 수 없습니다.")
        return value.strip()

    @field_validator("kind")
    @classmethod
    def kind_is_identifier(cls, value):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", value):
            raise ValueError("kind는 영문 소문자로 시작하는 snake_case 식별자여야 합니다.")
        return value

    @field_validator("artifact")
    @classmethod
    def artifact_is_bounded_json(cls, value):
        _check_json_size(value, MAX_ARTIFACT_BYTES, "artifact")
        return value


class FailureCreate(StrictModel):
    operation_id: StrictStr = Field(min_length=1, max_length=128)
    action: Literal["record", "release"]
    reason_code: Optional[StrictStr] = Field(default=None, min_length=1, max_length=100)
    evidence: Optional[Dict[str, Any]] = None
    expires_at: Optional[date] = None
    failure_id: Optional[StrictStr] = Field(default=None, min_length=1, max_length=128)

    @field_validator("operation_id", "reason_code", "failure_id")
    @classmethod
    def optional_nonblank(cls, value):
        if value is not None and not value.strip():
            raise ValueError("값을 비워 둘 수 없습니다.")
        return value.strip() if value is not None else value

    @field_validator("evidence")
    @classmethod
    def evidence_is_bounded_json(cls, value):
        if value is not None:
            _check_json_size(value, MAX_EVIDENCE_BYTES, "evidence")
        return value

    @model_validator(mode="after")
    def action_fields(self):
        if self.action == "record":
            if self.reason_code is None:
                raise ValueError("record에는 reason_code가 필요합니다.")
            if self.failure_id is not None:
                raise ValueError("record에는 failure_id를 지정할 수 없습니다.")
        else:
            if self.failure_id is None:
                raise ValueError("release에는 failure_id가 필요합니다.")
            if self.reason_code is not None or self.evidence is not None or self.expires_at is not None:
                raise ValueError("release에는 실패 기록 필드를 지정할 수 없습니다.")
        return self


class LessonCreate(StrictModel):
    operation_id: StrictStr = Field(min_length=1, max_length=128)
    pattern: StrictStr = Field(min_length=1, max_length=500)
    lesson: StrictStr = Field(min_length=1, max_length=5000)
    evidence: Optional[Dict[str, Any]] = None

    @field_validator("operation_id", "pattern", "lesson")
    @classmethod
    def strip_nonblank(cls, value):
        if not value.strip():
            raise ValueError("값을 비워 둘 수 없습니다.")
        return value.strip()

    @field_validator("evidence")
    @classmethod
    def evidence_is_bounded_json(cls, value):
        if value is not None:
            _check_json_size(value, MAX_LESSON_EVIDENCE_BYTES, "evidence")
        return value


class GatePolicyUpdate(StrictModel):
    mode: GateMode
    overrides: Dict[StrictStr, StrictBool] = Field(default_factory=dict)
    expected_revision: StrictInt = Field(ge=0)

    @field_validator("overrides")
    @classmethod
    def validate_overrides(cls, value):
        if len(value) > len(GATE_KEYS) or any(key not in GATE_KEYS for key in value):
            raise ValueError("정책 재정의에 알 수 없는 항목이 있습니다.")
        if any(key in MANDATORY_GATES and not enabled for key, enabled in value.items()):
            raise ValueError("실험 계획 잠금과 스킬 변경 확인은 항상 필요합니다.")
        return value


class _PredictionExecutionFields(StrictModel):
    values: list[float] = Field(min_length=2, max_length=512)
    seeds: list[StrictInt] = Field(min_length=1, max_length=3)
    max_test_rmse: float

    @field_validator("values", mode="before")
    @classmethod
    def validate_values(cls, values):
        if not isinstance(values, list) or not 2 <= len(values) <= 512:
            raise ValueError("execution values must contain 2–512 finite numbers.")
        for value in values:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError("execution values must contain only finite numbers.")
            magnitude_limit = 10 ** 100 if isinstance(value, int) else 1e100
            if abs(value) > magnitude_limit:
                raise ValueError("execution values must be finite with magnitude at most 1e100.")
            try:
                number = float(value)
            except (OverflowError, ValueError):
                raise ValueError("execution values must contain only finite numbers.") from None
            if not math.isfinite(number):
                raise ValueError("execution values must be finite with magnitude at most 1e100.")
        return values

    @field_validator("seeds")
    @classmethod
    def validate_seeds(cls, seeds):
        if len(set(seeds)) != len(seeds):
            raise ValueError("execution seeds must be unique.")
        if any(seed < 0 or seed > 0xFFFFFFFF for seed in seeds):
            raise ValueError("execution seeds must be uint32 integers.")
        return seeds

    @field_validator("max_test_rmse", mode="before")
    @classmethod
    def validate_max_test_rmse(cls, value):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("max_test_rmse must be a finite number in [0, 1e100].")
        magnitude_limit = 10 ** 100 if isinstance(value, int) else 1e100
        if value < 0 or value > magnitude_limit:
            raise ValueError("max_test_rmse must be a finite number in [0, 1e100].")
        try:
            number = float(value)
        except (OverflowError, ValueError):
            raise ValueError("max_test_rmse must be a finite number in [0, 1e100].") from None
        if not math.isfinite(number):
            raise ValueError("max_test_rmse must be a finite number in [0, 1e100].")
        return value


class ExperimentExecution(_PredictionExecutionFields):
    kind: Literal["cpu_train_mean_v1"]


class DockerPredictionsExecution(_PredictionExecutionFields):
    kind: Literal["cpu_docker_predictions_v1"]
    code: StrictStr = Field(min_length=1)
    image_digest: StrictStr
    timeout_seconds: StrictInt = Field(default=15, ge=1, le=30)

    @field_validator("code")
    @classmethod
    def validate_code(cls, value):
        if "\x00" in value:
            raise ValueError("execution code must not contain NUL bytes.")
        try:
            size = len(value.encode("utf-8"))
        except UnicodeEncodeError:
            raise ValueError("execution code must be valid UTF-8.") from None
        if size > 8192:
            raise ValueError("execution code must be at most 8192 UTF-8 bytes.")
        return value

    @field_validator("image_digest")
    @classmethod
    def validate_image_digest(cls, value):
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
            raise ValueError("image_digest must be a local immutable sha256 image ID.")
        return value


class DockerMetricExecution(StrictModel):
    """Bounded generic training whose declared scalar metric comes from stdout."""

    kind: Literal["cpu_docker_metric_v1"]
    data: Dict[str, Any]
    seeds: list[StrictInt] = Field(min_length=1, max_length=3)
    metric_name: StrictStr = Field(min_length=1, max_length=64)
    metric_direction: Literal["lower_is_better", "higher_is_better"]
    metric_threshold: float
    code: StrictStr = Field(min_length=1)
    image_digest: StrictStr
    timeout_seconds: StrictInt = Field(default=30, ge=1, le=180)

    @field_validator("data")
    @classmethod
    def validate_data(cls, value):
        if not isinstance(value, dict):
            raise ValueError("execution data must be a JSON object.")
        try:
            _check_json_size(value, 16 * 1024, "execution data")
        except (TypeError, ValueError, RecursionError):
            raise ValueError("execution data must be bounded valid JSON.") from None
        return value

    @field_validator("seeds")
    @classmethod
    def validate_seeds(cls, seeds):
        if len(set(seeds)) != len(seeds):
            raise ValueError("execution seeds must be unique.")
        if any(seed < 0 or seed > 0xFFFFFFFF for seed in seeds):
            raise ValueError("execution seeds must be uint32 integers.")
        return seeds

    @field_validator("metric_name")
    @classmethod
    def validate_metric_name(cls, value):
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,63}", value):
            raise ValueError("metric_name must be a short identifier.")
        return value

    @field_validator("metric_threshold", mode="before")
    @classmethod
    def validate_metric_threshold(cls, value):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("metric_threshold must be a finite number.")
        try:
            number = float(value)
        except (OverflowError, ValueError):
            raise ValueError("metric_threshold must be a finite number.") from None
        if not math.isfinite(number) or abs(number) > 1e100:
            raise ValueError("metric_threshold must be finite with magnitude at most 1e100.")
        return number

    @field_validator("code")
    @classmethod
    def validate_code(cls, value):
        if "\x00" in value:
            raise ValueError("execution code must not contain NUL bytes.")
        try:
            size = len(value.encode("utf-8"))
        except UnicodeEncodeError:
            raise ValueError("execution code must be valid UTF-8.") from None
        if size > 8192:
            raise ValueError("execution code must be at most 8192 UTF-8 bytes.")
        return value

    @field_validator("image_digest")
    @classmethod
    def validate_image_digest(cls, value):
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
            raise ValueError("image_digest must be a local immutable sha256 image ID.")
        return value


ExperimentExecutionSpec = Annotated[
    Union[ExperimentExecution, DockerPredictionsExecution, DockerMetricExecution], Field(discriminator="kind")
]


class ExperimentPlan(StrictModel):
    hypothesis: StrictStr = Field(min_length=1, max_length=5000)
    baseline: StrictStr = Field(min_length=1, max_length=3000)
    metrics: list[StrictStr] = Field(min_length=1, max_length=20)
    data: StrictStr = Field(min_length=1, max_length=3000)
    expected_results: StrictStr = Field(min_length=1, max_length=3000)
    failure_criteria: StrictStr = Field(min_length=1, max_length=3000)
    execution: Optional[ExperimentExecutionSpec] = None

    @field_validator("hypothesis", "baseline", "data", "expected_results", "failure_criteria")
    @classmethod
    def strip_nonblank(cls, value):
        if not value.strip():
            raise ValueError("값을 비워 둘 수 없습니다.")
        return value.strip()

    @field_validator("metrics")
    @classmethod
    def validate_metrics(cls, values):
        result = []
        for value in values:
            text = value.strip()
            if not text or len(text) > 500:
                raise ValueError("각 지표는 1~500자여야 합니다.")
            result.append(text)
        return result

    @field_validator("failure_criteria")
    @classmethod
    def validate_plan_size(cls, value, info):
        # The full plan is checked on the request model after all fields parse.
        return value

    @model_validator(mode="after")
    def execution_requires_test_rmse(self):
        required_metric = (
            self.execution.metric_name
            if isinstance(self.execution, DockerMetricExecution)
            else "test_rmse"
        ) if self.execution is not None else None
        if required_metric is not None and required_metric not in self.metrics:
            if isinstance(self.execution, DockerMetricExecution):
                raise ValueError("An execution spec requires its declared metric in the plan metrics.")
            raise ValueError("An execution spec requires the explicit test_rmse metric.")
        return self


class ExperimentPlanUpdate(StrictModel):
    operation_id: StrictStr = Field(min_length=1, max_length=128)
    expected_revision: StrictInt = Field(ge=0)
    plan: ExperimentPlan
    lock: StrictBool = False

    @field_validator("operation_id")
    @classmethod
    def operation_id_nonblank(cls, value):
        if not value.strip():
            raise ValueError("operation_id를 비워 둘 수 없습니다.")
        return value.strip()

    @field_validator("plan")
    @classmethod
    def plan_is_bounded_json(cls, value):
        _check_json_size(value.model_dump(mode="json", exclude_none=True), MAX_PLAN_BYTES, "plan")
        return value


def _check_json_size(value: Any, limit: int, name: str) -> None:
    try:
        size = len(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name}에는 유효한 JSON만 넣을 수 있습니다.") from exc
    if size > limit:
        raise ValueError(f"{name}은 {limit}바이트 이하여야 합니다.")


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _request_hash(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _json_load(value: Optional[str], default=None):
    return json.loads(value) if value is not None else ({} if default is None else default)


def _cycle_view(row) -> dict:
    return {
        "id": row["id"], "project_id": row["project_id"], "topic": row["topic"],
        "status": row["status"], "current_stage": row["current_stage"],
        "revision": row["revision"], "created_at": row["created_at"], "updated_at": row["updated_at"],
    }


def _event_view(row) -> dict:
    return {
        "id": row["id"], "cycle_id": row["cycle_id"], "revision": row["revision"],
        "stage": row["stage"], "kind": row["kind"], "artifact": _json_load(row["artifact_json"]),
        "status": row["status"], "created_at": row["created_at"],
    }


def _failure_view(row, active: bool) -> dict:
    return {
        "id": row["id"], "cycle_id": row["cycle_id"], "operation_id": row["operation_id"],
        "action": row["action"], "failure_id": row["failure_id"], "reason_code": row["reason_code"],
        "evidence": _json_load(row["evidence_json"], default=None), "expires_at": row["expires_at"],
        "active": active, "created_at": row["created_at"],
    }


def _lesson_view(row) -> dict:
    return {
        "id": row["id"], "cycle_id": row["cycle_id"], "operation_id": row["operation_id"],
        "pattern": row["pattern"], "lesson": row["lesson"],
        "evidence": _json_load(row["evidence_json"]), "created_at": row["created_at"],
    }


def _experiment_plan_view(row) -> dict:
    if row is None:
        return None
    plan = _json_load(row["plan_json"])
    view = {
        "id": row["id"], "cycle_id": row["cycle_id"], "revision": row["revision"],
        "locked": bool(row["locked"]), "plan": plan,
        "plan_hash": row["plan_hash"], "created_at": row["created_at"], "updated_at": row["updated_at"],
    }
    if view["locked"] and isinstance(plan, dict) and isinstance(plan.get("execution"), dict):
        # Generated metadata is hash-derived from the immutable plan. It is not
        # written into plan_json, so legacy hashes and backups remain unchanged.
        from . import research_experiments
        protocol = research_experiments.execution_method_protocol(plan["execution"])
        if protocol is not None:
            view["method_protocol"] = protocol
    return view


def experiment_plan_row(con, cycle_id: str, plan_hash: Optional[str] = None):
    """Resolve the latest approved version or the immutable plan for a historical run."""
    clause = "request_hash=?" if plan_hash is not None else "request_hash GLOB 'iteration_v1:*'"
    args = (cycle_id, "iteration_v1:" + plan_hash) if plan_hash is not None else (cycle_id,)
    record = con.execute(
        f"SELECT response_json,created_at FROM experiment_plan_operations WHERE cycle_id=? AND {clause} "
        "ORDER BY rowid DESC LIMIT 1", args).fetchone()
    if record is not None:
        version = _json_load(record["response_json"])["plan"]
        return {"id": version["id"], "cycle_id": cycle_id, "revision": version["revision"], "locked": 1,
                "plan_hash": version["plan_hash"], "plan_json": _canonical_json(version["plan"]),
                "created_at": record["created_at"], "updated_at": record["created_at"]}
    row = con.execute("SELECT * FROM experiment_plans WHERE cycle_id=?", (cycle_id,)).fetchone()
    return row if plan_hash is None or (row and row["plan_hash"] == plan_hash) else None


def _cycle_row(con: sqlite3.Connection, cycle_id: str):
    row = con.execute("SELECT * FROM research_cycles WHERE id=?", (cycle_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "연구 주기를 찾을 수 없습니다.")
    return row


def _gate_policy_payload(row) -> dict:
    mode = row["mode"]
    overrides = _json_load(row["overrides_json"])
    effective = dict(_BASE_POLICIES[mode])
    effective.update(overrides)
    # These controls and export consent remain mandatory under every preset.
    for key in MANDATORY_GATES:
        effective[key] = True
    presets = {key: dict(value) for key, value in _BASE_POLICIES.items()}
    return {
        "mode": mode, "overrides": overrides, "effective": effective, "presets": presets,
        "mandatory": {"library_export_consent": True}, "revision": row["revision"],
        "updated_at": row["updated_at"],
    }


def _inserted_event(con, cycle_id: str, operation_id: str):
    return con.execute("SELECT * FROM cycle_events WHERE cycle_id=? AND operation_id=?", (cycle_id, operation_id)).fetchone()


def _workflow_managed(con: sqlite3.Connection, cycle_id: str) -> bool:
    return con.execute(
        "SELECT 1 FROM cycle_events WHERE cycle_id=? AND kind='workflow_v1' "
        "AND request_hash LIKE 'workflow_v1:%' LIMIT 1", (cycle_id,),
    ).fetchone() is not None


@router.post("/api/research-cycles", status_code=201)
def create_research_cycle(payload: CycleCreate):
    request = payload.model_dump(mode="json")
    digest = _request_hash(request)
    with storage.transaction() as con:
        con.execute("BEGIN IMMEDIATE")
        previous = con.execute("SELECT * FROM research_cycles WHERE operation_id=?", (payload.operation_id,)).fetchone()
        if previous is not None:
            if previous["request_hash"] != digest:
                raise HTTPException(409, "operation_id가 다른 연구 주기에서 이미 사용되었습니다.")
            return {"cycle": _cycle_view(previous), "replayed": True}
        if payload.project_id is not None and con.execute("SELECT 1 FROM projects WHERE id=?", (payload.project_id,)).fetchone() is None:
            raise HTTPException(404, "프로젝트를 찾을 수 없습니다.")
        cycle_id = storage.new_id()
        con.execute(
            "INSERT INTO research_cycles(id,operation_id,request_hash,project_id,topic) VALUES(?,?,?,?,?)",
            (cycle_id, payload.operation_id, digest, payload.project_id, payload.topic),
        )
        row = con.execute("SELECT * FROM research_cycles WHERE id=?", (cycle_id,)).fetchone()
        return {"cycle": _cycle_view(row), "replayed": False}


@router.get("/api/research-cycles")
def list_research_cycles(limit: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
                         offset: int = Query(default=0, ge=0),
                         include_next_action: bool = False,
                         next_filter: Optional[Literal["mine", "experiment", "agent"]] = None):
    from . import research_next_action, research_workflow

    def view(con, row):
        item = _cycle_view(row)
        if include_next_action or next_filter:
            try:
                state = research_workflow._latest_state(con, row["id"])
            except json.JSONDecodeError:
                state = {}
            item["next_action"] = research_next_action.describe(con, row, state)
        return item

    with storage.transaction() as con:
        con.execute("BEGIN")
        if next_filter:
            kinds = research_next_action.FILTERS[next_filter]
            rows = con.execute(
                "SELECT * FROM research_cycles WHERE status IN ('active','paused') ORDER BY updated_at DESC,id"
            )
            items = []
            total = 0
            for row in rows:
                item = view(con, row)
                if item["next_action"]["kind"] in kinds:
                    if total >= offset and len(items) < limit:
                        items.append(item)
                    total += 1
        else:
            total = con.execute("SELECT count(*) FROM research_cycles").fetchone()[0]
            rows = con.execute("SELECT * FROM research_cycles ORDER BY updated_at DESC,id LIMIT ? OFFSET ?", (limit, offset))
            items = [view(con, row) for row in rows]
    return {"items": items, "limit": limit, "offset": offset, "total": total}


@router.get("/api/research-cycles/{cycle_id}")
def get_research_cycle(cycle_id: str = Path(min_length=1, max_length=128),
                       limit: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
                       offset: int = Query(default=0, ge=0)):
    with storage.transaction() as con:
        cycle = _cycle_row(con, cycle_id)
        total = con.execute("SELECT count(*) FROM cycle_events WHERE cycle_id=?", (cycle_id,)).fetchone()[0]
        rows = con.execute("SELECT * FROM cycle_events WHERE cycle_id=? ORDER BY revision ASC LIMIT ? OFFSET ?",
                           (cycle_id, limit, offset)).fetchall()
    return {"cycle": _cycle_view(cycle), "events": [_event_view(row) for row in rows],
            "limit": limit, "offset": offset, "total": total}


@router.post("/api/research-cycles/{cycle_id}/events")
def append_research_cycle_event(payload: CycleEventCreate,
                                cycle_id: str = Path(min_length=1, max_length=128)):
    request = payload.model_dump(mode="json")
    digest = _request_hash(request)
    with storage.transaction() as con:
        con.execute("BEGIN IMMEDIATE")
        cycle = _cycle_row(con, cycle_id)
        previous = _inserted_event(con, cycle_id, payload.operation_id)
        if previous is not None:
            if previous["request_hash"] != digest:
                raise HTTPException(409, "operation_id가 다른 이벤트 내용에 이미 사용되었습니다.")
            cycle = _cycle_row(con, cycle_id)
            return {"event": _event_view(previous), "cycle": _cycle_view(cycle), "replayed": True}
        if payload.kind == "workflow_v1":
            raise HTTPException(409, "workflow_v1 is reserved for the workflow state machine.")
        if _workflow_managed(con, cycle_id):
            raise HTTPException(409, "Managed cycles accept events only through the workflow state machine.")
        if cycle["status"] in ("completed", "cancelled"):
            raise HTTPException(409, "완료되거나 취소된 연구 주기에는 이벤트를 추가할 수 없습니다.")
        if cycle["revision"] != payload.expected_revision:
            raise HTTPException(409, "연구 주기가 변경되었습니다. 최신 리비전을 확인해 주세요.")
        revision = cycle["revision"] + 1
        event_id = storage.new_id()
        artifact_json = _canonical_json(payload.artifact)
        status = payload.status
        con.execute(
            "INSERT INTO cycle_events(id,cycle_id,operation_id,request_hash,revision,stage,kind,artifact_json,status) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (event_id, cycle_id, payload.operation_id, digest, revision, payload.stage, payload.kind, artifact_json, status),
        )
        cycle_status = "active" if cycle["status"] == "paused" else cycle["status"]
        if status in ("completed", "paused"):
            cycle_status = status
        con.execute("UPDATE research_cycles SET current_stage=?,status=?,revision=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                    (payload.stage, cycle_status, revision, cycle_id))
        event = _inserted_event(con, cycle_id, payload.operation_id)
        cycle = _cycle_row(con, cycle_id)
        return {"event": _event_view(event), "cycle": _cycle_view(cycle), "replayed": False}


def _failure_active(con, failure_id: str, expires_at: Optional[str]) -> bool:
    released = con.execute(
        "SELECT 1 FROM failure_ledger WHERE failure_id=? AND action='release' LIMIT 1", (failure_id,)
    ).fetchone() is not None
    return not released and (expires_at is None or expires_at >= date.today().isoformat())


@router.get("/api/research-cycles/{cycle_id}/failures")
def list_research_cycle_failures(cycle_id: str = Path(min_length=1, max_length=128),
                                 limit: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
                                 offset: int = Query(default=0, ge=0)):
    with storage.transaction() as con:
        _cycle_row(con, cycle_id)
        total = con.execute("SELECT count(*) FROM failure_ledger WHERE cycle_id=?", (cycle_id,)).fetchone()[0]
        # SQLite's rowid preserves insertion order when several append-only
        # events share CURRENT_TIMESTAMP's one-second precision.
        rows = con.execute("SELECT * FROM failure_ledger WHERE cycle_id=? ORDER BY created_at ASC,rowid ASC LIMIT ? OFFSET ?",
                           (cycle_id, limit, offset)).fetchall()
        items = [_failure_view(row, _failure_active(con, row["failure_id"], row["expires_at"])) for row in rows]
    return {"items": items, "limit": limit, "offset": offset, "total": total}


@router.post("/api/research-cycles/{cycle_id}/failures")
def append_research_cycle_failure(payload: FailureCreate,
                                  cycle_id: str = Path(min_length=1, max_length=128)):
    request = payload.model_dump(mode="json")
    digest = _request_hash(request)
    with storage.transaction() as con:
        con.execute("BEGIN IMMEDIATE")
        _cycle_row(con, cycle_id)
        previous = con.execute("SELECT * FROM failure_ledger WHERE cycle_id=? AND operation_id=?",
                               (cycle_id, payload.operation_id)).fetchone()
        if previous is not None:
            if previous["request_hash"] != digest:
                raise HTTPException(409, "operation_id가 다른 실패 기록에 이미 사용되었습니다.")
            active = _failure_active(con, previous["failure_id"], previous["expires_at"])
            return {"entry": _failure_view(previous, active), "replayed": True}
        entry_id = storage.new_id()
        if payload.action == "record":
            failure_id = entry_id
            reason_code = payload.reason_code
            evidence_json = _canonical_json(payload.evidence) if payload.evidence is not None else None
            expires_at = payload.expires_at.isoformat() if payload.expires_at else None
        else:
            failure_id = payload.failure_id
            origin = con.execute("SELECT * FROM failure_ledger WHERE id=? AND cycle_id=? AND action='record'",
                                 (payload.failure_id, cycle_id)).fetchone()
            if origin is None:
                raise HTTPException(404, "해제할 실패 기록을 찾을 수 없습니다.")
            if con.execute("SELECT 1 FROM failure_ledger WHERE failure_id=? AND action='release' LIMIT 1",
                           (payload.failure_id,)).fetchone() is not None:
                raise HTTPException(409, "이미 해제된 실패 기록입니다.")
            reason_code = None
            evidence_json = None
            expires_at = None
        con.execute(
            "INSERT INTO failure_ledger(id,cycle_id,operation_id,request_hash,action,failure_id,reason_code,evidence_json,expires_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (entry_id, cycle_id, payload.operation_id, digest, payload.action, failure_id,
             reason_code, evidence_json, expires_at),
        )
        row = con.execute("SELECT * FROM failure_ledger WHERE id=?", (entry_id,)).fetchone()
        return {"entry": _failure_view(row, _failure_active(con, failure_id, expires_at)), "replayed": False}


@router.get("/api/research-cycles/{cycle_id}/lessons")
def list_research_cycle_lessons(cycle_id: str = Path(min_length=1, max_length=128),
                                limit: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
                                offset: int = Query(default=0, ge=0)):
    with storage.transaction() as con:
        _cycle_row(con, cycle_id)
        total = con.execute("SELECT count(*) FROM lessons WHERE cycle_id=?", (cycle_id,)).fetchone()[0]
        rows = con.execute("SELECT * FROM lessons WHERE cycle_id=? ORDER BY created_at ASC,rowid ASC LIMIT ? OFFSET ?",
                           (cycle_id, limit, offset)).fetchall()
    return {"items": [_lesson_view(row) for row in rows], "limit": limit, "offset": offset, "total": total}


@router.post("/api/research-cycles/{cycle_id}/lessons")
def append_research_cycle_lesson(payload: LessonCreate,
                                 cycle_id: str = Path(min_length=1, max_length=128)):
    request = payload.model_dump(mode="json")
    digest = _request_hash(request)
    with storage.transaction() as con:
        con.execute("BEGIN IMMEDIATE")
        _cycle_row(con, cycle_id)
        if _workflow_managed(con, cycle_id):
            raise HTTPException(409, "Managed cycles accept lessons only through the workflow state machine.")
        previous = con.execute("SELECT * FROM lessons WHERE cycle_id=? AND operation_id=?",
                               (cycle_id, payload.operation_id)).fetchone()
        if previous is not None:
            if previous["request_hash"] != digest:
                raise HTTPException(409, "operation_id가 다른 교훈에 이미 사용되었습니다.")
            return {"lesson": _lesson_view(previous), "replayed": True}
        lesson_id = storage.new_id()
        evidence_json = _canonical_json(payload.evidence) if payload.evidence is not None else "{}"
        con.execute(
            "INSERT INTO lessons(id,cycle_id,operation_id,request_hash,pattern,lesson,evidence_json) VALUES(?,?,?,?,?,?,?)",
            (lesson_id, cycle_id, payload.operation_id, digest, payload.pattern, payload.lesson, evidence_json),
        )
        row = con.execute("SELECT * FROM lessons WHERE id=?", (lesson_id,)).fetchone()
        return {"lesson": _lesson_view(row), "replayed": False}


@router.get("/api/research-gate-policy")
def get_research_gate_policy():
    with storage.transaction() as con:
        row = con.execute("SELECT * FROM gate_policy WHERE singleton=1").fetchone()
    if row is None:
        raise HTTPException(503, "승인 정책이 초기화되지 않았습니다.")
    return _gate_policy_payload(row)


@router.put("/api/research-gate-policy")
def update_research_gate_policy(payload: GatePolicyUpdate):
    with storage.transaction() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT * FROM gate_policy WHERE singleton=1").fetchone()
        if row is None:
            raise HTTPException(503, "승인 정책이 초기화되지 않았습니다.")
        if row["revision"] != payload.expected_revision:
            raise HTTPException(409, "승인 정책이 변경되었습니다. 최신 리비전을 확인해 주세요.")
        overrides_json = _canonical_json(payload.overrides)
        con.execute(
            "UPDATE gate_policy SET mode=?,overrides_json=?,revision=revision+1,updated_at=CURRENT_TIMESTAMP "
            "WHERE singleton=1 AND revision=?",
            (payload.mode, overrides_json, payload.expected_revision),
        )
        if con.execute("SELECT changes()").fetchone()[0] != 1:
            raise HTTPException(409, "승인 정책이 변경되었습니다. 최신 리비전을 확인해 주세요.")
        row = con.execute("SELECT * FROM gate_policy WHERE singleton=1").fetchone()
    return _gate_policy_payload(row)


@router.get("/api/research-cycles/{cycle_id}/experiment-plan")
def get_research_cycle_experiment_plan(cycle_id: str = Path(min_length=1, max_length=128)):
    with storage.transaction() as con:
        _cycle_row(con, cycle_id)
        row = experiment_plan_row(con, cycle_id)
    return {"plan": _experiment_plan_view(row)}


@router.post("/api/research-cycles/{cycle_id}/experiment-plan")
def save_research_cycle_experiment_plan(payload: ExperimentPlanUpdate,
                                        cycle_id: str = Path(min_length=1, max_length=128)):
    request = payload.model_dump(mode="json", exclude_none=True)
    digest = _request_hash(request)
    plan_data = payload.plan.model_dump(mode="json", exclude_none=True)
    plan_json = _canonical_json(plan_data)
    plan_hash = hashlib.sha256(plan_json.encode("utf-8")).hexdigest() if payload.lock else None
    with storage.transaction() as con:
        con.execute("BEGIN IMMEDIATE")
        _cycle_row(con, cycle_id)
        if _workflow_managed(con, cycle_id):
            raise HTTPException(409, "Managed cycles accept experiment plans only through the workflow state machine.")
        previous = con.execute(
            "SELECT request_hash,response_json FROM experiment_plan_operations WHERE cycle_id=? AND operation_id=?",
            (cycle_id, payload.operation_id),
        ).fetchone()
        if previous is not None:
            if previous["request_hash"] != digest:
                raise HTTPException(409, "operation_id가 다른 실험 계획 작업에 이미 사용되었습니다.")
            response = json.loads(previous["response_json"])
            response["replayed"] = True
            return response
        current = con.execute("SELECT * FROM experiment_plans WHERE cycle_id=?", (cycle_id,)).fetchone()
        current_revision = current["revision"] if current is not None else 0
        if current_revision != payload.expected_revision:
            raise HTTPException(409, "실험 계획이 변경되었습니다. 최신 리비전을 확인해 주세요.")
        if current is not None and current["locked"]:
            raise HTTPException(409, "잠긴 실험 계획은 변경할 수 없습니다.")
        revision = current_revision + 1
        if current is None:
            plan_id = storage.new_id()
            con.execute(
                "INSERT INTO experiment_plans(id,cycle_id,plan_json,revision,locked,plan_hash) VALUES(?,?,?,?,?,?)",
                (plan_id, cycle_id, plan_json, revision, int(payload.lock), plan_hash),
            )
        else:
            plan_id = current["id"]
            con.execute(
                "UPDATE experiment_plans SET plan_json=?,revision=?,locked=?,plan_hash=?,updated_at=CURRENT_TIMESTAMP WHERE cycle_id=?",
                (plan_json, revision, int(payload.lock), plan_hash, cycle_id),
            )
        saved = con.execute("SELECT * FROM experiment_plans WHERE cycle_id=?", (cycle_id,)).fetchone()
        response = {"plan": _experiment_plan_view(saved), "replayed": False}
        con.execute(
            "INSERT INTO experiment_plan_operations(cycle_id,operation_id,request_hash,response_json) VALUES(?,?,?,?)",
            (cycle_id, payload.operation_id, digest, _canonical_json(response)),
        )
        return response
