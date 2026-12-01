"""Policy-gated, resumable research-cycle workflow stored in v8 cycle events."""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import secrets
import time
import copy
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, ValidationError, field_validator

from . import research_approvals, research_cycles, research_literature, research_next_action, storage

router = APIRouter()
CHECKPOINT_KIND = "workflow_v1"
MAX_STATE_BYTES = 56 * 1024
MAX_CONTENT_STATE_BYTES = MAX_STATE_BYTES - 256
MAX_SEARCH_REQUESTS = 100
MAX_CITATIONS = 100
MAX_HYPOTHESES = 20
MAX_REJECTIONS = 40
MAX_EVALUATIONS = 20
REPRODUCTION_ABS_TOLERANCE = 1e-12
_SUMMARY_HASH_LABEL = re.compile(r"(?<![a-z0-9])(?:sha[\s_-]?256|hash)(?![a-z0-9])", re.IGNORECASE)
_SUMMARY_HASH_FRAGMENT = re.compile(r"(?<![0-9a-f])[0-9a-f]{6,64}(?![0-9a-f])", re.IGNORECASE)
STAGE_ORDER = (
    "planning", "literature_search", "close_reading", "hypothesis", "verification",
    "contribution", "experiment_plan", "report", "lessons",
)
STAGE_NEXT = {STAGE_ORDER[i]: STAGE_ORDER[i + 1] for i in range(len(STAGE_ORDER) - 1)}
STAGE_NEXT["lessons"] = "completed"
PHASES = {"ready", "awaiting_approval", "paused", "needs_review", "completed", "cancelled"}
GATES = {
    "planning": "research_plan", "hypothesis": "hypothesis_list",
    "contribution": "contribution_confirmation", "experiment_plan": "experiment_plan_lock",
    "lessons": "lesson_append",
}
NOVELTY_PATTERNS = (
    re.compile(r"\b(?:the\s+)?first(?:-ever)?\s+(?:study|work|paper|method|approach|system|evidence|contribution)\b", re.I),
    re.compile(r"\bwe\s+are\s+the\s+first\b", re.I),
    re.compile(r"\bno\s+(?:prior|previous|existing)\s+(?:work|study|research|paper)s?\b", re.I),
    re.compile(r"\bno one has\b|\bnever before\b", re.I),
    re.compile(r"최초|선행\s*연구.{0,20}없|기존\s*연구.{0,20}없|아무도.{0,20}(?:연구|제안)", re.I),
)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WorkflowAction(StrictModel):
    action: Literal["start", "submit", "pause", "resume", "cancel"]
    operation_id: StrictStr = Field(min_length=1, max_length=128)
    expected_revision: StrictInt = Field(ge=0)
    artifact: dict[str, Any] = Field(default_factory=dict)
    owner: Optional[StrictStr] = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @field_validator("operation_id")
    @classmethod
    def nonblank_operation_id(cls, value):
        if not value.strip():
            raise ValueError("operation_id cannot be blank")
        return value.strip()


class WorkflowDecision(StrictModel):
    operation_id: StrictStr = Field(min_length=1, max_length=128)
    expected_revision: StrictInt = Field(ge=0)
    hash: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    decision: Literal["approve", "reject"]

    @field_validator("operation_id")
    @classmethod
    def nonblank_operation_id(cls, value):
        if not value.strip():
            raise ValueError("operation_id cannot be blank")
        return value.strip()


class WorkflowReview(StrictModel):
    operation_id: StrictStr = Field(min_length=1, max_length=128)
    expected_revision: StrictInt = Field(ge=0)
    decision: Literal["replan", "cancel"]
    note: StrictStr = Field(min_length=1, max_length=500)

    @field_validator("operation_id")
    @classmethod
    def nonblank_operation_id(cls, value):
        if not value.strip():
            raise ValueError("operation_id cannot be blank")
        return value.strip()

    @field_validator("note")
    @classmethod
    def nonblank_note(cls, value):
        if not value.strip():
            raise ValueError("note cannot be blank")
        return value


class WorkflowSteering(StrictModel):
    operation_id: StrictStr = Field(min_length=1, max_length=128)
    expected_revision: StrictInt = Field(ge=0)
    instruction: StrictStr = Field(min_length=1, max_length=2000)
    mode: Literal["future", "restart"] = "future"

    @field_validator("operation_id")
    @classmethod
    def nonblank_operation_id(cls, value):
        if not value.strip():
            raise ValueError("operation_id cannot be blank")
        return value.strip()

    @field_validator("instruction")
    @classmethod
    def nonblank_instruction(cls, value):
        if not value.strip():
            raise ValueError("instruction cannot be blank")
        return value.strip()


class WorkflowVerificationPreview(StrictModel):
    expected_revision: StrictInt = Field(ge=0)
    artifact: dict[str, Any] = Field(default_factory=dict)
    owner: Optional[StrictStr] = Field(default=None, pattern=r"^[0-9a-f]{64}$")


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _load(text: str) -> dict:
    value = json.loads(text)
    return value if isinstance(value, dict) else {}


def _cycle(con, cycle_id: str):
    return research_cycles._cycle_row(con, cycle_id)


def _cycle_view(row) -> dict:
    return research_cycles._cycle_view(row)


def _latest_state(con, cycle_id: str) -> Optional[dict]:
    row = con.execute(
        "SELECT artifact_json FROM cycle_events WHERE cycle_id=? AND kind=? AND request_hash LIKE 'workflow_v1:%' ORDER BY revision DESC LIMIT 1",
        (cycle_id, CHECKPOINT_KIND),
    ).fetchone()
    if not row:
        return None
    state = _load(row["artifact_json"])
    # Older checkpoints marked incomplete proof submissions as substantive rejections.
    # Only remove that label when the event that created it records a submission diagnostic.
    if (state.get("phase") not in {"completed", "cancelled"} and not state.get("verification_receipts_version")
            and any(item.get("hypothesis_signature") for item in state.get("rejections", []))):
        repairable = set()
        for event in con.execute("SELECT artifact_json FROM cycle_events WHERE cycle_id=? AND kind=? "
                                 "AND request_hash LIKE 'workflow_v1:%' ORDER BY revision",
                                 (cycle_id, CHECKPOINT_KIND)):
            snapshot = _load(event["artifact_json"])
            result = snapshot.get("last_result") or {}
            if (result.get("verification_issues") and result.get("reason_codes", [None])[0] in {"A1", "A3"}
                    and snapshot.get("rejections")):
                repairable.add(snapshot["rejections"][-1]["signature"])
        for rejection in state["rejections"]:
            if rejection["signature"] in repairable:
                rejection.pop("hypothesis_signature", None)
        state["verification_receipts_version"] = 1
    return state


def _managed(con, cycle_id: str) -> bool:
    return con.execute(
        "SELECT 1 FROM cycle_events WHERE cycle_id=? AND kind=? AND request_hash LIKE 'workflow_v1:%' LIMIT 1",
        (cycle_id, CHECKPOINT_KIND)
    ).fetchone() is not None


def _reply(con, cycle, state: Optional[dict]) -> dict:
    state_view = copy.deepcopy(state) if isinstance(state, dict) else state
    artifacts = state_view.get("artifacts") if isinstance(state_view, dict) else None
    report = artifacts.get("report") if isinstance(artifacts, dict) else None
    if isinstance(report, dict):
        from . import research_experiments
        for key in ("run", "repeat_run"):
            reference = report.get(key)
            if not isinstance(reference, dict):
                continue
            reference.pop("method_protocol", None)
            run_id, plan_hash = reference.get("run_id"), reference.get("plan_hash")
            if not isinstance(run_id, str) or not isinstance(plan_hash, str):
                continue
            validated = research_experiments.reportable_run(con, cycle["id"], plan_hash, run_id)
            if validated is not None and isinstance(validated.get("method_protocol"), dict):
                # Enrich only the response copy. Durable checkpoints and their
                # hashes remain exactly as originally recorded.
                reference["method_protocol"] = validated["method_protocol"]
                reference["seed_results"] = validated["seed_results"]
    return {"cycle": _cycle_view(cycle), "state": state_view,
            "next_action": research_next_action.describe(con, cycle, state)}


_PLAN_FIELDS = frozenset(("hypothesis", "baseline", "metrics", "data", "expected_results",
                          "failure_criteria", "execution"))
_EXECUTION_FIELDS = frozenset(("kind", "values", "seeds", "max_test_rmse", "code",
                               "image_digest", "timeout_seconds"))
_EXECUTION_KINDS = frozenset(("cpu_train_mean_v1", "cpu_docker_predictions_v1"))
_PLAN_ISSUE_MESSAGES = {
    "missing": "This field is required.",
    "extra_forbidden": "This field is not allowed by the experiment plan contract.",
    "string_type": "Expected a string.",
    "string_too_short": "The value is shorter than the allowed minimum.",
    "string_too_long": "The value exceeds the allowed maximum length.",
    "list_type": "Expected a list.",
    "too_short": "The list has fewer items than the allowed minimum.",
    "too_long": "The list has more items than the allowed maximum.",
    "float_type": "Expected a number.",
    "int_type": "Expected an integer.",
    "literal_error": "Choose one of the allowed values.",
    "union_tag_invalid": "Choose a supported execution kind.",
    "union_tag_not_found": "Execution requires a kind.",
    "value_error": "The value does not satisfy the server's field constraints.",
    "experiment_plan_invalid": "The plan does not satisfy the server's experiment plan contract.",
    "verified_claim_mismatch": "Use the exact twice-verified claim for this field.",
    "execution_requires_metric": "Include the execution's metric in the plan metrics.",
    "execution_requires_verified_rmse": "Execution requires a verified test_rmse hypothesis and the same threshold.",
    "execution_requires_verified_metric": "Match the locked metric name and threshold to the verified hypothesis.",
    "verified_execution_mismatch": "Omit execution or use the exact verified reproduction execution.",
    "plan_too_large": "The complete plan exceeds the server's UTF-8 byte limit.",
}


def _plan_issue_path(location, code: str) -> list[str | int]:
    path: list[str | int] = ["plan"]
    parts = list(location)[:8] if isinstance(location, (tuple, list)) else []
    for part in parts:
        if part == "plan":
            continue
        if type(part) is int and 0 <= part <= 512:
            path.append(part)
        elif isinstance(part, str) and (
                part in _PLAN_FIELDS or part in _EXECUTION_FIELDS or part in _EXECUTION_KINDS):
            path.append(part)
        elif code == "extra_forbidden":
            if not path or path[-1] != "additional_property":
                path.append("additional_property")
        elif not path or path[-1] != "value":
            path.append("value")
    return path


def _experiment_plan_error(issues: list[dict]) -> HTTPException:
    safe_issues = []
    for issue in issues[:32]:
        code = issue.get("code") if isinstance(issue, dict) else None
        if not isinstance(code, str) or code not in _PLAN_ISSUE_MESSAGES:
            code = "experiment_plan_invalid"
        location = issue.get("path", []) if isinstance(issue, dict) else []
        safe_issues.append({
            "path": _plan_issue_path(location, code),
            "code": code,
            "message": _PLAN_ISSUE_MESSAGES[code],
        })
    if not safe_issues:
        safe_issues = [{"path": ["plan"], "code": "experiment_plan_invalid",
                        "message": _PLAN_ISSUE_MESSAGES["experiment_plan_invalid"]}]
    return HTTPException(422, detail={"code": "experiment_plan_invalid", "issues": safe_issues})


def _plan_field_error(field: str, code: str) -> HTTPException:
    return _experiment_plan_error([{"path": [field] if field else [], "code": code}])


def _experiment_plan_contract() -> dict:
    from . import research_automation

    plan_schema = research_cycles.ExperimentPlan.model_json_schema(mode="validation")
    required_plan_fields = [f"plan.{field}" for field in plan_schema.get("required", [])]
    return {
        "plan_schema": plan_schema,
        "plan_max_bytes": research_cycles.MAX_PLAN_BYTES,
        "local_training_runtime": research_automation.local_runtime(),
        "training_protocol": {
            "kind": "cpu_docker_metric_v1",
            "stdin": {"data": "The complete object from execution.data.", "seed": "One integer from execution.seeds."},
            "stdout": {"metrics": {"<metric_name>": "A finite JSON number under execution.metric_name."}},
            "stdout_example": {"metrics": {"accuracy": 0.75}},
            "stdout_rule": "Write exactly one JSON object to stdout. Its only top-level key must be metrics. The app records each seed's metric and computes their arithmetic mean.",
            "evaluation": "The Python program supplies the metric. Keep held-out examples out of training and document the evaluation.",
            "isolation": {"network": "none", "host_mounts": False, "cpus": 2, "memory_mib": 1024,
                          "max_seed_seconds": 180},
        },
        "workflow_action_schema": WorkflowAction.model_json_schema(mode="validation"),
        "submission": {
            "mcp_tool": "research_workflow_action",
            "required_arguments": ["cycle_id", "action", "operation_id", "expected_revision", "artifact"],
            "action": "submit",
            "artifact": {"plan": "An object that matches plan_schema."},
            "operation_id": "A unique nonblank string of at most 128 characters.",
            "expected_revision": "The current revision from the approved workflow checkpoint or latest action receipt.",
        },
        "plan_fields_by_track": {
            "academic": {"required": required_plan_fields, "optional": ["plan.execution"]},
            "reproduction": {
                "required": [field for field in required_plan_fields if field != "plan.hypothesis"],
                "server_supplied": ["plan.hypothesis", "plan.execution"],
            },
        },
        "track_rules": {
            "academic": [
                {"field": "plan.hypothesis", "rule": "Use the exact twice-verified claim verbatim; this contract does not disclose it."},
                {"field": "plan.execution", "rule": "Use the verified metric and numeric threshold. The plan metrics must include that metric."},
            ],
            "reproduction": [
                {"field": "plan.hypothesis", "rule": "Omit this field; the server copies the exact verified reproduction claim."},
                {"field": "plan.execution", "rule": "Omit this field; the server copies the exact verified CPU execution values and threshold."},
                {"field": "plan.metrics", "rule": "Include test_rmse. Predeclare two separate runs from this same saved plan in failure_criteria."},
            ],
        },
        "reproduction_method": {
            "source": "The typed plan.execution saved by the server.",
            "approval_artifact_field": "method_protocol",
            "locked_plan_response_field": "method_protocol",
            "experiment_runs_response_field": "runs[].method_protocol",
            "input_values_included": False,
            "kind": "cpu_train_mean_v1",
            "metric": "test_rmse",
            "split": {
                "generator": "Python random.Random(seed).shuffle",
                "input_order": "0-based",
                "train_indices": "indices[:cutoff]",
                "test_indices": "indices[cutoff:]",
                "cutoff": "max(1, min(n - 1, int(0.8 * n)))",
                "per_seed_fields": ["seed", "train_indices", "test_indices", "train_count", "test_count", "data_sha256"],
            },
            "aggregation": "arithmetic_mean_test_rmse",
            "threshold_comparison": "mean_test_rmse <= threshold",
            "required_completed_runs": 2,
            "narrative_rule": "Do not use plan.data prose to define the split; the server-generated method_protocol is authoritative.",
        },
        "lock": {"requires_local_approval": True},
        "academic_iteration": {
            "report_field": "next_experiment", "max_revisions": 2,
            "rule": "Include the failure analysis and proposed change for a failed, interrupted or over-threshold run. "
                    "Submit a changed execution for the verified claim and threshold. Each revision needs local approval.",
            "withdraw_before_lock": {"return_to_report": True},
        },
    }


def _verification_submission_schema(track: str) -> dict:
    required_criteria = [f"R{i}" for i in range(1, 4)] if track == "reproduction" else [f"C{i}" for i in range(1, 8)]
    schema = {
        "required_fields": ["hypothesis_id", "evaluation_id", "verdict", "threshold", "criteria"],
        "verdict_values": ["pass", "revise", "reject"],
        "criterion_item": {
            "required_fields": ["id", "verdict", "evidence_ids"],
            "id_values": required_criteria,
            "verdict_values": ["pass", "revise", "reject"],
            "evidence_ids_min_items": 1,
        },
        "pass_fields": ["verifier_run_id", "verifier_receipt"],
        "revision_fields": ["reason_code"],
    }
    if track == "reproduction":
        schema["pass_evidence_rules"] = {
            "R1": "Use a cited accepted full-text source ID.",
            "R2": "Use the reproduction protocol evidence_id.",
            "R3": "Use the reproduction protocol evidence_id.",
        }
    else:
        schema["academic_pass_fields"] = ["nearest_prior_works", "counter_search_queries"]
    return schema


def _set_phase(state: dict, phase: str) -> None:
    state["phase"] = phase
    state["status"] = phase


def _known_evidence(state: dict) -> set[str]:
    result: set[str] = set()
    for item in state["artifacts"].get("citations", []):
        result.add(item["id"])
    for item in state["artifacts"].get("searches", []):
        if item.get("stage") != "review_history":
            result.update(item.get("work_ids", []))
    return result


def _has_absolute_novelty(text: str) -> bool:
    return any(pattern.search(text) for pattern in NOVELTY_PATTERNS)


def _finite_number(value: Any) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, ValueError):
        return False


def _failure(state: dict, code: str, message: str, route: str, attempt: Any = None,
             hypothesis_id: Optional[str] = None, note: Optional[str] = None,
             *, reject_subject: bool = True) -> dict:
    if hypothesis_id is None:
        hypothesis_id = state.get("candidate_hypothesis_id")
    if isinstance(attempt, dict):
        attempt = {key: value for key, value in attempt.items()
                   if key not in {"evaluation_id", "operation_id", "owner", "verifier_run_id", "verifier_receipt"}}
    subject_signature = None
    if hypothesis_id and reject_subject:
        subject = next((item for item in state["artifacts"].get("hypotheses", [])
                        if item.get("hypothesis_id") == hypothesis_id), None)
        if subject is not None:
            subject_signature = _hypothesis_signature(state, subject)
    evidence_signature = _digest(attempt) if attempt is not None else _digest({"stage": state["stage"]})
    signature = _digest({"hypothesis_id": hypothesis_id, "reason_code": code,
                         "evidence_signature": evidence_signature})
    repeated = any(item["signature"] == signature for item in state["rejections"])
    state["rejections"].append({"signature": signature, "hypothesis_id": hypothesis_id or "cycle",
                                "reason_code": code, **({"hypothesis_signature": subject_signature}
                                                          if subject_signature else {})})
    if len(state["rejections"]) > MAX_REJECTIONS:
        del state["rejections"][:-MAX_REJECTIONS]
    rollback = route != state["stage"]
    retry_id = hypothesis_id or "cycle"
    retries = state["retries"]["by_hypothesis"].get(retry_id, 0)
    projected_hypothesis = retries + int(rollback)
    projected_total = state["retries"]["total"] + int(rollback)
    state["last_result"] = {"verdict": "reject", "reason_codes": [code] + (["A4"] if repeated else []),
                            "message": message, "route_to": route, "repeated_signature": repeated}
    if note:
        state["last_result"]["note"] = note[:1200]
    if repeated or (hypothesis_id is not None and projected_hypothesis > 2) or projected_total > 10:
        state["stage"] = route
        _set_phase(state, "needs_review")
        state["last_result"]["human_review_required"] = True
    elif rollback and _gate_enabled(state, "rollback_after_reject"):
        _pending(state, "rollback_after_reject",
                 {"reason_code": code, "evidence_signature": evidence_signature, "route_to": route,
                  **({"note": note[:1200]} if note else {}),
                  "hypothesis_id": retry_id},
                 {"stage": route, "rollback": rollback, "hypothesis_id": retry_id})
    else:
        if rollback:
            state["retries"]["total"] += 1
            state["retries"]["by_hypothesis"][retry_id] = projected_hypothesis
        state["stage"] = route
        _set_phase(state, "ready")
    return state


def _normalized_query(value: str) -> str:
    return " ".join(value.split()).casefold()


def _search_proofs(request_ids: Any, owner: Optional[str], *, created_after=None) -> list[dict]:
    if not isinstance(request_ids, list) or len(request_ids) > MAX_SEARCH_REQUESTS:
        return []
    ids = [item for item in request_ids if isinstance(item, str) and item.strip()]
    raw = research_approvals.completed_search_proofs(ids, owner, created_after=created_after)
    result = []
    seen = set()
    for item in raw:
        request_id = item.get("request_id")
        query = item.get("query")
        work_ids = item.get("work_ids")
        if (not isinstance(request_id, str) or request_id in seen or not isinstance(query, str)
                or not query.strip() or not isinstance(work_ids, list)):
            continue
        valid_work_ids = sorted({value.upper() for value in work_ids
                                 if isinstance(value, str) and re.fullmatch(r"W\d+", value, re.I)})
        result.append({"request_id": request_id, "query": " ".join(query.split())[:300],
                       "work_ids": valid_work_ids[:25]})
        seen.add(request_id)
    return result


def _snapshot_policy(con) -> dict:
    row = con.execute("SELECT * FROM gate_policy WHERE singleton=1").fetchone()
    if row is None:
        raise HTTPException(503, "Research gate policy is not initialized.")
    payload = research_cycles._gate_policy_payload(row)
    return {"mode": payload["mode"], "overrides": payload["overrides"],
            "effective": payload["effective"], "revision": payload["revision"]}


def _new_state(policy: dict, cycle_id: str, project_id: Optional[str], track: str = "academic") -> dict:
    return {
        "version": 1, "verification_receipts_version": 1, "cycle_id": cycle_id, "project_id": project_id, "track": track,
        "status": "ready", "phase": "ready", "revision": 0,
        "stage": "planning", "policy": policy, "pending": None,
        "operator_instructions": [],
        "artifacts": {"queries": [], "counter_search_queries": [], "searches": [], "citations": [], "hypotheses": [],
                      "evaluations": [], "contribution": None, "experiment_plan": None,
                      "report": None, "lesson": None},
        "retries": {"total": 0, "by_hypothesis": {}}, "rejections": [],
        "rejected_previews": [], "last_result": None,
    }


def _ensure_state_size(state: dict, lifecycle: bool = False) -> None:
    try:
        size = len(_canonical(state).encode("utf-8"))
    except (TypeError, ValueError, RecursionError) as exc:
        raise HTTPException(422, "Workflow checkpoint is not valid bounded JSON.") from exc
    if size > (MAX_STATE_BYTES if lifecycle else MAX_CONTENT_STATE_BYTES):
        raise HTTPException(413, "Workflow state is too large; reduce accumulated artifacts before continuing.")


def _pending(state: dict, kind: str, artifact: dict, transition: dict) -> None:
    target = transition.get("stage")
    pending_data = {"kind": kind, "artifact": artifact, "next_stage": target, "transition": transition}
    preview_revision = state["revision"] + 1
    digest = _digest({"cycle_id": state["cycle_id"], "cycle_revision": preview_revision,
                      "stage": state["stage"], **pending_data})
    state["pending"] = {"hash": digest, **pending_data}
    _set_phase(state, "awaiting_approval")
    state["last_result"] = {"verdict": "pending_approval", "gate": kind}


def _compact_hypothesis(item: dict) -> Optional[dict]:
    if not isinstance(item, dict):
        return None
    hid, claim, evidence, metric, threshold = (item.get("hypothesis_id"), item.get("claim"),
                                               item.get("evidence_ids"), item.get("metric"), item.get("threshold"))
    direction = item.get("metric_direction")
    if (direction not in (None, "lower_is_better", "higher_is_better")
            or not isinstance(hid, str) or not hid.strip() or len(hid) > 128
            or not isinstance(claim, str) or not claim.strip() or len(claim) > 2000
            or not isinstance(metric, str) or not metric.strip() or len(metric) > 500
            or not isinstance(evidence, list) or len(evidence) > 100
            or any(not isinstance(value, str) or not value.strip() for value in evidence)):
        return None
    evidence_ids = list(dict.fromkeys(value.strip() for value in evidence))
    result = {"hypothesis_id": hid.strip(), "claim": claim.strip(), "evidence_ids": evidence_ids,
              "metric": metric.strip(), "threshold": float(threshold) if _finite_number(threshold) else None}
    if direction is not None:
        result["metric_direction"] = direction
    return result


def _hypothesis_signature(state: dict, hypothesis: dict) -> str:
    citations = {item["id"]: {key: item.get(key) for key in
                              ("id", "paper_id", "page", "matched_page", "source_sha256", "quote_sha256")}
                for item in state["artifacts"]["citations"]}
    used_citations = [citations[evidence_id] for evidence_id in hypothesis["evidence_ids"]
                      if evidence_id in citations]
    payload = {"hypothesis": {key: hypothesis.get(key) for key in
                               ("hypothesis_id", "claim", "evidence_ids", "metric", "threshold")},
               "verified_citations": used_citations}
    if "metric_direction" in hypothesis:
        payload["hypothesis"]["metric_direction"] = hypothesis["metric_direction"]
    # Keep the historical academic signature byte-for-byte stable. Reproduction
    # signatures also bind the complete typed execution snapshot.
    if "execution" in hypothesis:
        payload["execution"] = hypothesis["execution"]
    return _digest(payload)


def _same_number(left: Any, right: Any) -> bool:
    return _finite_number(left) and _finite_number(right) and float(left) == float(right)


def _reproduction_protocol_id(execution: dict) -> str:
    return "reproduction_protocol:" + _digest(execution)


def _reproduction_protocol(execution: Any) -> Optional[dict]:
    """Describe the trusted CPU protocol without exposing saved input values."""
    if not isinstance(execution, dict):
        return None
    try:
        typed = research_cycles.ExperimentExecution.model_validate(execution)
        saved = typed.model_dump(mode="json")
    except Exception:
        return None
    if saved.get("kind") != "cpu_train_mean_v1":
        return None
    from . import research_experiments
    protocol = research_experiments.execution_method_protocol(saved)
    if protocol is None:
        return None
    return {
        **protocol,
        "evidence_id": _reproduction_protocol_id(saved),
        "repeatability_absolute_tolerance": REPRODUCTION_ABS_TOLERANCE,
        "required_completed_runs": 2,
    }


def _reproduction_pair_matches(first: Any, repeat: Any) -> bool:
    """Check two reportable completed receipts for the same CPU protocol."""
    if not isinstance(first, dict) or not isinstance(repeat, dict):
        return False
    if (not isinstance(first.get("run_id"), str) or not first["run_id"]
            or not isinstance(repeat.get("run_id"), str) or not repeat["run_id"]
            or first["run_id"] == repeat["run_id"]
            or first.get("status") != "completed" or repeat.get("status") != "completed"):
        return False
    for key in ("plan_id", "plan_hash", "code_sha256", "data_sha256"):
        if not isinstance(first.get(key), str) or first.get(key) != repeat.get(key):
            return False
    if not re.fullmatch(r"[0-9a-f]{64}", first["plan_hash"]):
        return False
    if not re.fullmatch(r"[0-9a-f]{64}", first["code_sha256"]):
        return False
    if not re.fullmatch(r"[0-9a-f]{64}", first["data_sha256"]):
        return False
    for key in ("image_digest", "runner_sha256"):
        if (first.get(key) != repeat.get(key)
                or (key in first and not isinstance(first.get(key), str))):
            return False
    if (not isinstance(first.get("method_protocol"), dict)
            or first.get("method_protocol") != repeat.get("method_protocol")):
        return False
    first_eval, repeat_eval = first.get("evaluation"), repeat.get("evaluation")
    if not isinstance(first_eval, dict) or not isinstance(repeat_eval, dict):
        return False
    threshold = first_eval.get("threshold")
    if (first_eval.get("metric") != "test_rmse" or repeat_eval.get("metric") != "test_rmse"
            or not _finite_number(threshold) or not _same_number(threshold, repeat_eval.get("threshold"))
            or first_eval.get("outcome") not in ("within_threshold", "exceeds_threshold")
            or first_eval.get("outcome") != repeat_eval.get("outcome")):
        return False
    first_metrics, repeat_metrics = first.get("metrics"), repeat.get("metrics")
    if not isinstance(first_metrics, dict) or not isinstance(repeat_metrics, dict):
        return False
    first_mean, repeat_mean = first_metrics.get("test_rmse"), repeat_metrics.get("test_rmse")
    if (not _finite_number(first_mean) or not _finite_number(repeat_mean)
            or abs(float(first_mean) - float(repeat_mean)) > REPRODUCTION_ABS_TOLERANCE):
        return False
    first_seeds, repeat_seeds = first.get("seed_results"), repeat.get("seed_results")
    if (not isinstance(first_seeds, list) or not first_seeds
            or not isinstance(repeat_seeds, list) or len(first_seeds) != len(repeat_seeds)):
        return False
    for left, right in zip(first_seeds, repeat_seeds):
        if (not isinstance(left, dict) or not isinstance(right, dict)
                or left.get("seed") != right.get("seed")
                or not isinstance(left.get("seed"), int) or isinstance(left.get("seed"), bool)
                or left.get("data_sha256") != right.get("data_sha256")
                or not isinstance(left.get("data_sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", left["data_sha256"])
                or left.get("train_count") != right.get("train_count")
                or left.get("test_count") != right.get("test_count")
                or not _finite_number(left.get("test_rmse"))
                or not _finite_number(right.get("test_rmse"))
                or abs(float(left["test_rmse"]) - float(right["test_rmse"])) > REPRODUCTION_ABS_TOLERANCE):
            return False
    return True


def _receipt_hash_values(*receipts: Any) -> set[str]:
    hashes: set[str] = set()

    def collect(value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                normalized_key = key.casefold()
                if isinstance(item, str) and (
                        "hash" in normalized_key or normalized_key.endswith(("_sha256", "_digest"))):
                    match = re.search(r"[0-9a-f]{64}", item, re.IGNORECASE)
                    if match:
                        hashes.add(match.group(0).casefold())
                else:
                    collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)

    for receipt in receipts:
        collect(receipt)
    return hashes


def _validate_report_summary_hashes(summary: str, *receipts: Any) -> None:
    known_hashes = _receipt_hash_values(*receipts)
    fragments: list[str] = []
    for label in _SUMMARY_HASH_LABEL.finditer(summary):
        tail = summary[label.end():]
        sentence_end = re.search(r"(?<!\.)[.!?](?!\.)(?:\s|$)|\n", tail)
        clause = tail[:sentence_end.start()] if sentence_end else tail
        uuid_spans = [(match.start(), match.end()) for match in re.finditer(
            r"(?i)(?<![0-9a-f])[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?![0-9a-f])", clause)]
        for match in _SUMMARY_HASH_FRAGMENT.finditer(clause):
            fragment = match.group(0)
            if any(start <= match.start() and match.end() <= end for start, end in uuid_spans):
                continue
            has_digit = any(char.isdigit() for char in fragment)
            has_letter = any(char in "abcdefABCDEF" for char in fragment)
            if len(fragment) == 64 or (has_digit and has_letter) or (len(fragment) >= 8 and has_letter):
                fragments.append(fragment)
    for claim in fragments:
        normalized = claim.casefold()
        if not any(value.startswith(normalized) or value.endswith(normalized) for value in known_hashes):
            raise HTTPException(
                422,
                detail={
                    "code": "report_hash_claim_mismatch",
                    "issues": [{
                        "path": ["summary"],
                        "code": "unverified_hash_fragment",
                        "message": "Remove this hash claim or copy the digest from a validated experiment run receipt.",
                    }],
                },
            )


def _gate_enabled(state: dict, gate: str) -> bool:
    return bool(state["policy"]["effective"].get(gate, False))


def _verification_rules(track: str) -> list[dict]:
    if track == "reproduction":
        return [
            {"criterion_id": "R1", "name": "source", "allowed_evidence": ["citation"],
             "rule": "Use an accepted full-text citation referenced by the candidate hypothesis."},
            {"criterion_id": "R2", "name": "protocol", "allowed_evidence": ["reproduction_protocol"],
             "rule": "Review the server protocol derived from the saved typed CPU execution."},
            {"criterion_id": "R3", "name": "repeat_plan", "allowed_evidence": ["reproduction_protocol"],
             "rule": "Review the fixed seeds, split, metric, threshold, and two-run repeat requirement."},
        ]
    return [
        {"criterion_id": f"C{i}", "name": "academic_review", "allowed_evidence": ["citation", "search_work"],
         "rule": "Adjudicate this C1–C7 criterion with accepted evidence."}
        for i in range(1, 8)
    ]


def _verification_issue(code: str, message: str, criterion_id: Optional[str] = None) -> dict:
    result = {"code": code, "message": message}
    if criterion_id is not None:
        result["criterion_id"] = criterion_id
    return result


def _verification_diagnostics(state: dict, artifact: Any, owner: Optional[str] = None,
                               con=None, track: Optional[str] = None) -> dict:
    """Pure pass preflight shared by verification preview and actual submissions."""
    artifact = artifact if isinstance(artifact, dict) else {}
    track = track or state.get("track", "academic")
    reproduction = track == "reproduction"
    required = [f"R{i}" for i in range(1, 4)] if reproduction else [f"C{i}" for i in range(1, 8)]
    issues: list[dict] = []
    hypotheses = state.get("artifacts", {}).get("hypotheses", [])
    hypothesis_id = artifact.get("hypothesis_id")
    if hypothesis_id is None:
        hypothesis_id = state.get("candidate_hypothesis_id")
    if hypothesis_id is None and len(hypotheses) == 1:
        hypothesis_id = hypotheses[0].get("hypothesis_id")
    hypothesis = next((item for item in hypotheses if item.get("hypothesis_id") == hypothesis_id), None)
    if hypothesis is None or hypothesis_id != state.get("candidate_hypothesis_id"):
        issues.append(_verification_issue("missing_hypothesis_id", "Select the current candidate hypothesis."))

    evaluation_id = artifact.get("evaluation_id")
    if not isinstance(evaluation_id, str) or not evaluation_id.strip() or len(evaluation_id) > 128:
        issues.append(_verification_issue("invalid_evaluation_id", "Provide a bounded, nonblank evaluation_id."))
    elif any(item.get("evaluation_id") == evaluation_id.strip()
             for item in state.get("artifacts", {}).get("evaluations", [])):
        issues.append(_verification_issue("duplicate_evaluation_id", "Use a new evaluation_id."))

    verdict = artifact.get("verdict")
    if not isinstance(verdict, str) or verdict not in {"pass", "revise", "reject"}:
        issues.append(_verification_issue("invalid_verdict", "Choose pass, revise, or reject."))
    threshold = artifact.get("threshold")
    if not _finite_number(threshold):
        issues.append(_verification_issue("missing_threshold", "Provide the candidate's finite numeric threshold."))
    elif hypothesis is not None and not _same_number(threshold, hypothesis.get("threshold")):
        issues.append(_verification_issue("threshold_mismatch", "Use the numeric threshold saved on the hypothesis."))

    if verdict in ("revise", "reject"):
        reason = artifact.get("reason_code")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 100:
            issues.append(_verification_issue("invalid_reason_code", "Provide a bounded reason_code for the objection."))
        note = artifact.get("note")
        if isinstance(note, str) and len(note) > 1200:
            issues.append(_verification_issue("note_too_long", "Keep the objection note to 1200 characters."))
        return {"track": track, "required_criteria": required, "allowed_evidence_ids": [],
                "rules": _verification_rules(track), "protocol": None, "issues": issues}

    if reproduction and hypothesis is not None:
        execution = hypothesis.get("execution")
        try:
            typed_execution = research_cycles.ExperimentExecution.model_validate(execution)
            saved_execution = typed_execution.model_dump(mode="json")
        except Exception:
            saved_execution = None
        if (hypothesis.get("metric") != "test_rmse" or saved_execution is None
                or not _same_number(hypothesis.get("threshold"), saved_execution.get("max_test_rmse"))):
            issues.append(_verification_issue("execution_mismatch", "The candidate has no matching validated CPU execution."))
        protocol = _reproduction_protocol(saved_execution) if saved_execution else None
    else:
        protocol = None

    criteria = artifact.get("criteria")
    if not isinstance(criteria, list):
        issues.append(_verification_issue("missing_criteria", "Provide a criteria list for every required review axis."))
        criteria = []
    by_criterion: dict[str, dict] = {}
    allowed = set(required)
    for item in criteria:
        if not isinstance(item, dict):
            issues.append(_verification_issue("unknown_criterion", "Each criteria entry must identify a supported axis."))
            continue
        criterion_id = item.get("id")
        if not isinstance(criterion_id, str) or criterion_id not in allowed:
            issues.append(_verification_issue("unknown_criterion", "Use the id field with a required criterion ID."))
            continue
        if criterion_id in by_criterion:
            issues.append(_verification_issue("duplicate_criterion", "Each review axis must appear exactly once.", criterion_id))
            continue
        by_criterion[criterion_id] = item
        criterion_verdict = item.get("verdict")
        if not isinstance(criterion_verdict, str) or criterion_verdict not in {"pass", "revise", "reject"}:
            issues.append(_verification_issue("invalid_criterion_verdict", "Choose pass, revise, or reject.", criterion_id))
        elif criterion_verdict != "pass":
            issues.append(_verification_issue("criterion_not_pass", "Every axis must pass before verification can pass.", criterion_id))
        evidence_ids = item.get("evidence_ids")
        if not isinstance(evidence_ids, list) or not evidence_ids:
            issues.append(_verification_issue("empty_evidence_ids", "Add at least one evidence ID for this axis.", criterion_id))
            continue
        for evidence_id in evidence_ids:
            if not isinstance(evidence_id, str) or not evidence_id.strip():
                issues.append(_verification_issue("unknown_evidence_id", "Evidence IDs must be nonblank accepted IDs.", criterion_id))
                continue

    for criterion_id in required:
        if criterion_id not in by_criterion:
            issues.append(_verification_issue("missing_criterion", "Add the missing required review axis.", criterion_id))

    known = _known_evidence(state)
    citation_ids = {item.get("id") for item in state.get("artifacts", {}).get("citations", [])
                    if isinstance(item.get("id"), str)}
    protocol_id = protocol.get("evidence_id") if protocol else None
    if protocol_id:
        known.add(protocol_id)
    accepted_counter: list[dict] = []
    fresh_counter: list[dict] = []
    prior: list[dict] = []
    if not reproduction:
        counter_queries = artifact.get("counter_search_queries")
        if counter_queries is None:
            prior = state.get("artifacts", {}).get("evaluations", [])
            if prior and prior[-1].get("verdict") == "pass":
                counter_queries = prior[-1].get("counter_search_queries", [])
            else:
                counter_queries = state.get("artifacts", {}).get("counter_search_queries", [])
        if (not isinstance(counter_queries, list) or not counter_queries or len(counter_queries) > 10
                or any(not isinstance(query, str) or not query.strip() or len(query) > 300 for query in counter_queries)):
            counter_queries = []
        planned_counter = {_normalized_query(query) for query in counter_queries}
        initial_queries = {_normalized_query(item["query"]) for item in state.get("artifacts", {}).get("searches", [])
                           if item.get("stage") == "literature_search"}
        saved_counter = [item for item in state.get("artifacts", {}).get("searches", [])
                         if item.get("stage") == "verification" and _normalized_query(item.get("query", "")) in planned_counter]
        if con is not None:
            proofs = _search_proofs(artifact.get("counter_search_request_ids"), owner,
                                    created_after=state.get("review_replan_time"))
            fresh_counter = [item for item in proofs
                             if _normalized_query(item["query"]) in planned_counter
                             and _normalized_query(item["query"]) not in initial_queries]
        accepted_counter = fresh_counter or saved_counter
        if not accepted_counter:
            issues.append(_verification_issue("counter_search_required", "Provide an executed planned counter-search."))
        known.update(work_id for proof in accepted_counter for work_id in proof["work_ids"])

    for criterion_id in required:
        item = by_criterion.get(criterion_id)
        if item is None:
            continue
        evidence_ids = item.get("evidence_ids")
        if not isinstance(evidence_ids, list):
            continue
        for evidence_id in evidence_ids:
            if isinstance(evidence_id, str) and evidence_id.strip() and evidence_id not in known:
                issues.append(_verification_issue("unknown_evidence_id", "An evidence ID is not accepted for this workflow.", criterion_id))
        if reproduction and criterion_id == "R1":
            referenced_citations = citation_ids.intersection(
                hypothesis.get("evidence_ids", []) if hypothesis else [])
            if not referenced_citations or not referenced_citations.intersection(
                    value for value in evidence_ids if isinstance(value, str)):
                issues.append(_verification_issue("r1_citation_required", "R1 must cite a verified full-text source used by the hypothesis.", "R1"))
        elif reproduction and criterion_id in {"R2", "R3"}:
            if protocol_id is None or protocol_id not in evidence_ids:
                code = "r2_protocol_required" if criterion_id == "R2" else "r3_protocol_required"
                issues.append(_verification_issue(code, "This axis must cite the saved reproduction protocol.", criterion_id))

    if not reproduction:
        if hypothesis is not None and _has_absolute_novelty(hypothesis.get("claim", "")):
            issues.append(_verification_issue("absolute_novelty", "Qualify absolute novelty language before passing."))
        nearest = artifact.get("nearest_prior_works")
        if isinstance(nearest, list) and len(nearest) == 3:
            for entry in nearest:
                if (not isinstance(entry, dict) or not isinstance(entry.get("work_id"), str)
                        or not re.fullmatch(r"W\d+", entry.get("work_id", ""), re.I)
                        or not isinstance(entry.get("difference"), str)
                        or not entry["difference"].strip() or len(entry["difference"]) > 1200):
                    prior = []
                    break
                prior.append({"work_id": entry["work_id"].upper(), "difference": entry["difference"].strip()})
        c4 = by_criterion.get("C4", {})
        c4_evidence = c4.get("evidence_ids")
        if not isinstance(c4_evidence, list):
            c4_evidence = []
        search_work_ids = {work_id for entry in state.get("artifacts", {}).get("searches", [])
                           for work_id in entry.get("work_ids", [])}
        search_work_ids.update(work_id for proof in accepted_counter for work_id in proof["work_ids"])
        if (len(prior) != 3 or len({entry["work_id"] for entry in prior}) != 3
                or any(entry["work_id"] not in search_work_ids for entry in prior)
                or any(entry["work_id"] not in c4_evidence for entry in prior)):
            issues.append(_verification_issue("nearest_prior_works_required", "Provide three distinct retrieved prior works cited by C4."))
    signature = _hypothesis_signature(state, hypothesis) if hypothesis is not None else None
    if signature and any(item.get("hypothesis_signature") == signature for item in state.get("rejections", [])):
        issues.append(_verification_issue("previously_rejected_hypothesis", "This hypothesis signature was rejected previously."))

    if verdict == "pass" and not issues:
        proof_issue = _verifier_receipt_issue(state, artifact, owner)
        if proof_issue:
            issues.append(proof_issue)
    # Keep one diagnostic per axis and problem even for oversized evidence lists.
    issues = list({(issue.get("criterion_id"), issue["code"]): issue for issue in issues}.values())
    return {"track": track, "required_criteria": required,
            "allowed_evidence_ids": sorted(known),
            "rules": _verification_rules(track), "protocol": protocol,
            "issues": issues, "criteria_by_id": by_criterion, "fresh_counter": fresh_counter,
            "accepted_counter": accepted_counter, "nearest": prior}


def _verifier_receipt_issue(state, artifact, owner):
    run_id = artifact.get("verifier_run_id")
    receipt = artifact.get("verifier_receipt")
    if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", run_id):
        return _verification_issue("verifier_run_required", "Use the receipt from a completed verifier invocation.")
    if any(e.get("verifier_run_id") == run_id for e in state["artifacts"]["evaluations"]):
        return _verification_issue("verifier_run_reused", "Request a fresh independent verifier invocation.")
    content = _canonical(["easyresearch-verifier-v1", state["cycle_id"], state["revision"], run_id])
    if (not owner or not isinstance(receipt, str) or not re.fullmatch(r"[0-9a-f]{64}", receipt)
            or not hmac.compare_digest(receipt, hmac.new(owner.encode("ascii"), content.encode("utf-8"),
                                                        hashlib.sha256).hexdigest())):
        return _verification_issue("verifier_receipt_invalid", "Use the verifier receipt for this cycle and revision.")
    return None


def _commit_searches(state: dict, proofs: list[dict], stage: str) -> None:
    current = state["artifacts"]["searches"]
    known = {item["request_id"] for item in current}
    for proof in proofs:
        if proof["request_id"] not in known:
            current.append({**proof, "stage": stage})
            known.add(proof["request_id"])
    if len(current) > 100:
        del current[:-100]


def _apply_plan(state: dict, compact: dict) -> None:
    planned = {_normalized_query(query) for query in compact["queries"]}
    state["artifacts"]["queries"] = compact["queries"]
    state["artifacts"]["counter_search_queries"] = compact.get("counter_search_queries", [])
    state["artifacts"]["searches"] = [
        item for item in state["artifacts"]["searches"]
        if item["stage"] != "literature_search" or _normalized_query(item["query"]) in planned
    ]
    state["artifacts"]["citations"] = []
    state["artifacts"]["hypotheses"] = []
    state["artifacts"]["evaluations"] = []
    state["candidate_hypothesis_id"] = None
    state["verified_hypothesis_id"] = None


def _submit(state: dict, artifact: dict, owner: Optional[str], con) -> dict:
    stage = state["stage"]
    if stage == "planning":
        queries = artifact.get("queries")
        if (not isinstance(queries, list) or len(queries) < 3 or len(queries) > 20
                or any(not isinstance(q, str) or not q.strip() or len(q) > 300 for q in queries)):
            raise HTTPException(422, "planning requires 3–20 nonblank queries of at most 300 characters.")
        compact = {"queries": list(dict.fromkeys(" ".join(q.split()) for q in queries))}
        if len({_normalized_query(q) for q in compact["queries"]}) < 3:
            raise HTTPException(422, "planning requires three distinct search queries.")
        counter_queries = artifact.get("counter_search_queries", [])
        if (not isinstance(counter_queries, list) or len(counter_queries) > 10
                or any(not isinstance(q, str) or not q.strip() or len(q) > 300 for q in counter_queries)):
            raise HTTPException(422, "planning counter_search_queries must contain at most 10 bounded queries.")
        compact["counter_search_queries"] = list(dict.fromkeys(" ".join(q.split()) for q in counter_queries))
        if _gate_enabled(state, "research_plan"):
            _pending(state, "research_plan", compact, {"stage": "literature_search"})
        else:
            _apply_plan(state, compact)
            state["stage"] = "literature_search"
            _set_phase(state, "ready")

    elif stage == "literature_search":
        planned = {_normalized_query(item) for item in state["artifacts"]["queries"]}
        proofs = [proof for proof in _search_proofs(artifact.get("request_ids"), owner,
                                                   created_after=state.get("review_replan_time"))
                  if _normalized_query(proof["query"]) in planned]
        _commit_searches(state, proofs, stage)
        searches = [item for item in state["artifacts"]["searches"] if item["stage"] == "literature_search"]
        query_count = len({_normalized_query(item["query"]) for item in searches})
        work_count = len({work for item in searches for work in item["work_ids"]})
        if query_count < 3 or work_count < 3:
            used = {_normalized_query(item["query"]) for item in searches}
            missing_planned = any(_normalized_query(query) not in used for query in state["artifacts"]["queries"])
            route = "literature_search" if missing_planned else "planning"
            _failure(state, "A3", "At least three distinct successful planned searches and three distinct OpenAlex works are required.", route, artifact)
            state["last_result"].update({"distinct_queries": query_count, "distinct_work_ids": work_count})
        else:
            state["last_result"] = {"verdict": "pass", "search_count": query_count, "work_count": work_count}
            state["stage"] = "close_reading"
            _set_phase(state, "ready")

    elif stage == "close_reading":
        citations = artifact.get("citations")
        if not isinstance(citations, list) or len(citations) > MAX_CITATIONS:
            raise HTTPException(422, "close_reading requires a bounded citations list.")
        if not citations:
            _failure(state, "A1", "No citation evidence was provided.", "close_reading", artifact)
            return state
        accepted = []
        seen_ids = set()
        invalid = False
        for citation in citations:
            if not isinstance(citation, dict):
                invalid = True
                break
            citation_id, paper_id, page, quote = (citation.get("id"), citation.get("paper_id"),
                                                   citation.get("page"), citation.get("quote"))
            if (not isinstance(citation_id, str) or not citation_id.strip() or len(citation_id) > 128
                    or citation_id in seen_ids or not isinstance(paper_id, str) or not paper_id.strip()
                    or not isinstance(page, int) or isinstance(page, bool) or page < 1
                    or not isinstance(quote, str) or not quote.strip() or len(quote) > 10000):
                invalid = True
                break
            seen_ids.add(citation_id)
            project_id = state.get("project_id")
            if project_id:
                with storage.transaction() as project_con:
                    in_project = project_con.execute(
                        "SELECT 1 FROM project_papers WHERE project_id=? AND paper_id=?",
                        (project_id, paper_id),
                    ).fetchone()
                if not in_project:
                    invalid = True
                    break
            try:
                result = research_literature.verify_quote(
                    research_literature.VerifyQuoteRequest(paper_id=paper_id, page=page, quote=quote)
                )
            except HTTPException:
                invalid = True
                break
            if (result.get("status") not in {"exact", "normalized"} or not result.get("matches")
                    or not re.fullmatch(r"[a-f0-9]{64}", result.get("source_sha256", ""))):
                invalid = True
                break
            match = result["matches"][0]
            accepted.append({"id": citation_id, "paper_id": paper_id, "page": page,
                             "matched_page": match["page"], "match_kind": result["status"],
                             "source_sha256": result["source_sha256"], "quote_sha256": _digest(quote)})
        if invalid:
            _failure(state, "A2", "A citation did not match verified source text.", "close_reading", artifact)
        else:
            state["artifacts"]["citations"] = accepted
            state["candidate_hypothesis_id"] = None
            state["verified_hypothesis_id"] = None
            state["artifacts"]["evaluations"] = []
            state["last_result"] = {"verdict": "pass", "citation_count": len(accepted)}
            state["stage"] = "hypothesis"
            _set_phase(state, "ready")

    elif stage == "hypothesis":
        raw = artifact.get("hypotheses")
        if raw is None:
            raw = artifact.get("hypothesis")
        if raw is None:
            raw = artifact
        candidates = raw if isinstance(raw, list) else [raw]
        if not candidates or len(candidates) > MAX_HYPOTHESES:
            raise HTTPException(422, "hypothesis requires 1–20 hypothesis cards.")
        compact = [_compact_hypothesis(item) for item in candidates]
        if any(item is None for item in compact):
            raise HTTPException(422, "Each hypothesis requires hypothesis_id, claim, evidence_ids, metric, and threshold.")
        reproduction_execution = None
        if state.get("track", "academic") == "reproduction":
            try:
                execution = research_cycles.ExperimentExecution.model_validate(artifact.get("execution"))
                reproduction_execution = execution.model_dump(mode="json")
            except Exception as exc:
                raise HTTPException(422, "A reproduction hypothesis requires a typed cpu_train_mean_v1 execution.") from exc
            for hyp in compact:
                hyp["execution"] = reproduction_execution
        for hyp in compact:
            if hyp["threshold"] is None:
                _failure(state, "A5", "A finite numeric hypothesis threshold is required.", "hypothesis", artifact, hyp["hypothesis_id"])
                return state
            if reproduction_execution is not None and (
                    hyp["metric"] != "test_rmse"
                    or not _same_number(hyp["threshold"], reproduction_execution["max_test_rmse"])):
                _failure(state, "R2", "The reproduction hypothesis must use test_rmse and the execution threshold.",
                         "hypothesis", artifact, hyp["hypothesis_id"])
                return state
            if not hyp["evidence_ids"] or not set(hyp["evidence_ids"]).issubset(_known_evidence(state)):
                _failure(state, "A1", "Hypothesis evidence must reference accepted search or citation evidence.", "close_reading", artifact, hyp["hypothesis_id"])
                return state
            citation_ids = {item["id"] for item in state["artifacts"]["citations"]}
            if not set(hyp["evidence_ids"]).intersection(citation_ids):
                _failure(state, "A7", "The hypothesis must cite at least one verified full-text citation.", "close_reading", artifact, hyp["hypothesis_id"])
                return state
            if _has_absolute_novelty(hyp["claim"]):
                _failure(state, "A6", "Absolute novelty language must be replaced with a qualified, evidence-based claim.", "hypothesis", artifact, hyp["hypothesis_id"])
                return state
        existing = {item["hypothesis_id"]: item for item in state["artifacts"]["hypotheses"]}
        for hyp in compact:
            old = existing.get(hyp["hypothesis_id"])
            if old is not None and not _same_number(old.get("threshold"), hyp.get("threshold")):
                _failure(state, "A5", "A numeric threshold cannot be moved for an existing hypothesis.", "hypothesis", artifact, hyp["hypothesis_id"])
                return state
            existing[hyp["hypothesis_id"]] = hyp
        gate_artifact = {"hypotheses": compact}
        if _gate_enabled(state, "hypothesis_list"):
            _pending(state, "hypothesis_list", gate_artifact, {"stage": "verification"})
        else:
            state["artifacts"]["hypotheses"] = list(existing.values())[-MAX_HYPOTHESES:]
            state["candidate_hypothesis_id"] = compact[-1]["hypothesis_id"]
            state["verified_hypothesis_id"] = None
            state["artifacts"]["evaluations"] = []
            state["last_result"] = {"verdict": "pass", "hypothesis_ids": [item["hypothesis_id"] for item in compact]}
            state["stage"] = "verification"
            _set_phase(state, "ready")

    elif stage == "verification":
        return _verify(state, artifact, owner, con)

    elif stage == "contribution":
        summary = artifact.get("summary")
        if not isinstance(summary, str) or not summary.strip() or len(summary) > 5000:
            raise HTTPException(422, "contribution requires a nonblank summary.")
        if _has_absolute_novelty(summary):
            _failure(state, "A6", "Absolute novelty language must be replaced with a qualified, evidence-based claim.", "hypothesis", artifact, state.get("candidate_hypothesis_id"))
            return state
        if not state["artifacts"]["citations"]:
            _failure(state, "A7", "A contribution cannot rely on abstracts or metadata without verified full-text evidence.", "close_reading", artifact, state.get("candidate_hypothesis_id"))
            return state
        compact = {"summary": summary.strip()}
        if _gate_enabled(state, "contribution_confirmation"):
            _pending(state, "contribution_confirmation", compact, {"stage": "experiment_plan"})
        else:
            state["artifacts"]["contribution"] = compact
            state["stage"] = "experiment_plan"
            _set_phase(state, "ready")

    elif stage == "experiment_plan":
        if artifact == {"return_to_report": True}:
            attempts = state["artifacts"].get("experiment_iterations") or []
            current_ref = state["artifacts"].get("experiment_plan") or {}
            if not attempts or attempts[-1]["plan_hash"] != current_ref.get("plan_hash"):
                raise HTTPException(409, "There is no unfinished redesign to withdraw.")
            attempts.pop()
            state["stage"] = "report"
            state["last_result"] = {"verdict": "report_previous_run"}
            return state
        raw = artifact.get("plan", artifact)
        current = next((item for item in state["artifacts"]["hypotheses"]
                        if item["hypothesis_id"] == state.get("verified_hypothesis_id")), None)
        if current is None:
            raise HTTPException(409, "An experiment plan requires a twice-verified approved hypothesis.")
        reproduction = state.get("track", "academic") == "reproduction"
        if reproduction and isinstance(raw, dict):
            raw = {"hypothesis": current["claim"], "execution": current.get("execution"), **raw}
        if isinstance(raw, dict) and isinstance(raw.get("execution"), dict) and isinstance(raw.get("metrics"), list):
            candidate_execution = raw["execution"]
            candidate_metric = (candidate_execution.get("metric_name")
                                if candidate_execution.get("kind") == "cpu_docker_metric_v1" else "test_rmse")
            if isinstance(candidate_metric, str) and candidate_metric not in raw["metrics"]:
                raise _plan_field_error("metrics", "execution_requires_metric")
        try:
            plan = research_cycles.ExperimentPlan.model_validate(raw)
        except ValidationError as exc:
            raise _experiment_plan_error([
                {"path": error.get("loc", ()), "code": error.get("type", "experiment_plan_invalid")}
                for error in exc.errors(include_input=False, include_context=False, include_url=False)
            ]) from None
        except (TypeError, ValueError):
            raise _plan_field_error("", "experiment_plan_invalid") from None
        plan_data = plan.model_dump(mode="json", exclude_none=True)
        try:
            research_cycles._check_json_size(plan_data, research_cycles.MAX_PLAN_BYTES, "plan")
        except ValueError:
            raise _plan_field_error("", "plan_too_large") from None
        if plan_data["hypothesis"].strip() != current["claim"]:
            if reproduction or state["artifacts"].get("experiment_iterations"):
                raise _plan_field_error("hypothesis", "verified_claim_mismatch")
            _failure(state, "A5", "The experiment plan hypothesis must preserve the twice-verified hypothesis claim.", "hypothesis", artifact, current["hypothesis_id"])
            return state
        execution = plan_data.get("execution")
        if execution is not None:
            generic = execution.get("kind") == "cpu_docker_metric_v1"
            metric = execution.get("metric_name") if generic else "test_rmse"
            threshold = execution.get("metric_threshold" if generic else "max_test_rmse")
            if (current["metric"] != metric or not _same_number(threshold, current["threshold"])
                    or (generic and current.get("metric_direction") != execution.get("metric_direction"))
                    or (not generic and current.get("metric_direction") == "higher_is_better")):
                error = "execution_requires_verified_metric" if generic else "execution_requires_verified_rmse"
                raise _plan_field_error("execution", error)
        if reproduction:
            expected_execution = current.get("execution")
            if (not isinstance(expected_execution, dict) or not isinstance(execution, dict)
                    or execution.get("kind") != "cpu_train_mean_v1"
                    or _canonical(execution) != _canonical(expected_execution)):
                raise _plan_field_error("execution", "verified_execution_mismatch")
        gate_artifact = {"plan": plan_data, "plan_hash": _digest(plan_data)}
        if execution is not None:
            from . import research_experiments
            method_protocol = (
                _reproduction_protocol(execution) if state.get("track", "academic") == "reproduction"
                else research_experiments.execution_method_protocol(execution)
            )
            if method_protocol is None:
                raise _plan_field_error("execution", "experiment_plan_invalid")
            # Approval binds to this server-derived view, while plan_hash remains
            # the digest of the user-facing, typed plan alone.
            gate_artifact["method_protocol"] = method_protocol
        iterations = state["artifacts"].get("experiment_iterations", [])
        if iterations:
            prior = iterations[-1]
            previous = research_cycles.experiment_plan_row(con, state["cycle_id"])
            if not previous or previous["plan_hash"] != prior["plan_hash"]:
                raise HTTPException(409, "Reload the prior locked plan before revising it.")
            if not execution or execution == json.loads(previous["plan_json"]).get("execution"):
                raise HTTPException(422, "A revised plan requires a changed executable method or protocol.")
            if research_cycles.experiment_plan_row(con, state["cycle_id"], gate_artifact["plan_hash"]):
                raise HTTPException(409, "This plan has already been approved in this cycle.")
            gate_artifact["previous_run"] = prior
        # The experiment plan lock is mandatory regardless of the saved policy.
        _pending(state, "experiment_plan_lock", gate_artifact, {"stage": "report", "lock_experiment_plan": True})

    elif stage == "report":
        summary = artifact.get("summary")
        if not isinstance(summary, str) or not summary.strip() or len(summary) > 12000:
            raise HTTPException(422, "report requires a nonblank bounded summary.")
        report = {"summary": summary.strip()}
        plan_ref = state["artifacts"].get("experiment_plan")
        if isinstance(plan_ref, dict) and plan_ref.get("plan_hash"):
            plan_row = research_cycles.experiment_plan_row(con, state["cycle_id"])
            if (plan_row is None or not plan_row["locked"]
                    or plan_row["plan_hash"] != plan_ref["plan_hash"]):
                raise HTTPException(409, "The locked workflow experiment plan changed; reload the workflow.")
            try:
                locked_plan = json.loads(plan_row["plan_json"])
            except (TypeError, ValueError):
                raise HTTPException(409, "The locked workflow experiment plan is unavailable.") from None
            try:
                stored_plan_hash = _digest(locked_plan) if isinstance(locked_plan, dict) else None
            except (TypeError, ValueError, RecursionError):
                stored_plan_hash = None
            if stored_plan_hash != plan_ref["plan_hash"]:
                raise HTTPException(409, "The locked workflow experiment plan failed its hash check.")
            if locked_plan.get("execution") is not None:
                run_id = artifact.get("run_id")
                if not isinstance(run_id, str) or not run_id.strip() or len(run_id) > 128:
                    raise HTTPException(422, "An execution report requires a bounded run_id.")
                from . import research_experiments
                receipt_keys = ("run_id", "plan_id", "plan_hash", "status", "metrics", "evaluation",
                                "seed_results", "code_sha256", "data_sha256", "image_digest", "runner_sha256",
                                "method_protocol", "started_at", "finished_at", "reason")
                if state.get("track", "academic") == "reproduction":
                    repeat_run_id = artifact.get("repeat_run_id")
                    if (not isinstance(repeat_run_id, str) or not repeat_run_id.strip()
                            or len(repeat_run_id) > 128):
                        raise HTTPException(422, "A reproduction report requires a bounded repeat_run_id.")
                    if run_id.strip() == repeat_run_id.strip():
                        raise HTTPException(409, "A reproduction report requires two distinct run IDs.")
                    run = research_experiments.reportable_run(
                        con, state["cycle_id"], plan_ref["plan_hash"], run_id.strip())
                    repeat_run = research_experiments.reportable_run(
                        con, state["cycle_id"], plan_ref["plan_hash"], repeat_run_id.strip())
                    if (run is None or repeat_run is None
                            or run.get("status") != "completed" or repeat_run.get("status") != "completed"):
                        raise HTTPException(409, "Both reproduction runs must be completed reportable runs for the locked plan.")
                    if not _reproduction_pair_matches(run, repeat_run):
                        raise HTTPException(409, "The two completed runs do not reproduce the same protocol results.")
                    _validate_report_summary_hashes(summary, run, repeat_run)
                    report["run"] = {key: run[key] for key in receipt_keys if key in run}
                    report["repeat_run"] = {key: repeat_run[key] for key in receipt_keys if key in repeat_run}
                else:
                    run = research_experiments.reportable_run(
                        con, state["cycle_id"], plan_ref["plan_hash"], run_id.strip())
                    if run is None or run.get("status") not in {"completed", "failed", "interrupted"}:
                        raise HTTPException(409, "The referenced experiment run is not a reportable terminal run for this plan.")
                    _validate_report_summary_hashes(summary, run)
                    report["run"] = {key: run[key] for key in receipt_keys if key in run}
        if state.get("track", "academic") == "reproduction" and "repeat_run" not in report:
            raise HTTPException(409, "A reproduction report requires two completed runs from a locked CPU plan.")
        if "next_experiment" in artifact:
            from . import research_experiments
            run = report.get("run") or {}
            analysis = artifact["next_experiment"]
            history = state["artifacts"].setdefault("experiment_iterations", [])
            if (state.get("track", "academic") != "academic" or not run
                    or (run["status"] == "completed" and run["evaluation"]["outcome"] != "exceeds_threshold")):
                raise HTTPException(409, "Replanning requires a failed, interrupted or over-threshold academic run.")
            if len(history) >= research_experiments.MAX_PLAN_VERSIONS - 1:
                raise HTTPException(409, "Experiment iteration budget exhausted; report the recorded results.")
            if not isinstance(analysis, str) or not analysis.strip() or len(analysis) > 1200:
                raise HTTPException(422, "next_experiment must describe the failure and proposed change in 1–1200 characters.")
            ledger = research_experiments._load_ledger(con, state["cycle_id"])
            if any(item.get("status") == "running" for item in ledger["runs"]):
                raise HTTPException(409, "Refresh the experiment ledger and wait for active runs before replanning.")
            metric = run["evaluation"]["metric"]
            measurement = ({"test_rmse": run["metrics"].get(metric)} if metric == "test_rmse"
                           else {"metric": metric, "metric_value": run["metrics"].get(metric)})
            history.append({"plan_hash": run["plan_hash"], "run_id": run["run_id"], "status": run["status"],
                            "outcome": run["evaluation"]["outcome"], "reason": run.get("reason"),
                            **measurement, "analysis": analysis.strip()})
            state["stage"] = "experiment_plan"
            state["last_result"] = {"verdict": "replan", "previous_run_id": run["run_id"], "summary": report["summary"]}
            return state
        history = state["artifacts"].get("experiment_iterations")
        if history and report.get("run"):
            prior = history[-1]
            previous = research_experiments.reportable_run(con, state["cycle_id"], prior["plan_hash"], prior["run_id"])
            if previous is None:
                raise HTTPException(409, "The previous experiment receipt could not be validated.")
            report["comparison"] = _compare_runs(previous, report["run"])
        state["artifacts"]["report"] = report
        state["stage"] = "lessons"
        state["last_result"] = {"verdict": "pass"}
        _set_phase(state, "ready")

    elif stage == "lessons":
        lesson = artifact.get("lesson")
        pattern = artifact.get("pattern", "research-cycle")
        if not isinstance(lesson, str) or not lesson.strip() or len(lesson) > 5000:
            raise HTTPException(422, "lessons requires a nonblank bounded lesson.")
        if not isinstance(pattern, str) or not pattern.strip() or len(pattern) > 500:
            raise HTTPException(422, "lesson pattern must be nonblank and bounded.")
        compact = {"lesson": lesson.strip(), "pattern": pattern.strip()}
        if _gate_enabled(state, "lesson_append"):
            _pending(state, "lesson_append", compact, {"stage": "completed", "append_lesson": True})
        else:
            state["artifacts"]["lesson"] = compact
            state["last_result"] = {"verdict": "pass", "lesson_appended": True}
            _set_phase(state, "completed")

    else:
        raise HTTPException(409, "No submissions are accepted at this workflow stage.")

    return state


def _compare_runs(previous, current):
    comparison = {"previous_run_id": previous["run_id"], "current_run_id": current["run_id"]}
    metric = current["evaluation"]["metric"]
    if previous["status"] != "completed" or current["status"] != "completed":
        comparison["status"] = "measurement_missing"
    elif (previous["evaluation"]["metric"] != metric or
          previous["evaluation"].get("direction") != current["evaluation"].get("direction") or
          previous["data_sha256"] != current["data_sha256"] or
          {item["seed"] for item in previous["seed_results"]} != {item["seed"] for item in current["seed_results"]}):
        comparison["status"] = "conditions_changed"
    else:
        comparison.update(status="comparable", metric=metric,
                          delta=current["metrics"][metric] - previous["metrics"][metric])
    return comparison


def _verify(state: dict, artifact: dict, owner: Optional[str], con) -> dict:
    hypothesis_id = artifact.get("hypothesis_id")
    hypotheses = state["artifacts"]["hypotheses"]
    if hypothesis_id is None and len(hypotheses) == 1:
        hypothesis_id = hypotheses[0]["hypothesis_id"]
    hypothesis = next((item for item in hypotheses if item["hypothesis_id"] == hypothesis_id), None)
    if hypothesis is None or hypothesis_id != state.get("candidate_hypothesis_id"):
        raise HTTPException(422, "verification must identify an existing hypothesis_id.")
    evaluation_id = artifact.get("evaluation_id")
    if not isinstance(evaluation_id, str) or not evaluation_id.strip() or len(evaluation_id) > 128:
        raise HTTPException(422, "verification requires a distinct evaluation_id.")
    evaluation_id = evaluation_id.strip()
    verdict = artifact.get("verdict")
    if not isinstance(verdict, str) or verdict not in {"pass", "revise", "reject"}:
        raise HTTPException(422, "verification verdict must be pass, revise, or reject.")
    threshold = artifact.get("threshold")
    signature = _hypothesis_signature(state, hypothesis)
    if not _finite_number(threshold) or not _same_number(threshold, hypothesis["threshold"]):
        _failure(state, "A5", "Verification must use the same finite numeric threshold as the hypothesis.",
                 "hypothesis", artifact, hypothesis_id)
        return state
    verdict = artifact["verdict"]
    reason_code = artifact.get("reason_code")
    compact_eval = {"evaluation_id": evaluation_id.strip(), "hypothesis_id": hypothesis["hypothesis_id"],
                    "signature": signature, "verdict": verdict}
    prior_evaluations = [item for item in state["artifacts"]["evaluations"]
                         if item["hypothesis_id"] == hypothesis["hypothesis_id"] and item["signature"] == signature]
    if any(item["evaluation_id"] == evaluation_id for item in state["artifacts"]["evaluations"]):
        raise HTTPException(409, "evaluation_id was already used for this workflow.")

    if verdict != "pass":
        if not isinstance(reason_code, str) or not reason_code.strip() or len(reason_code) > 100:
            raise HTTPException(422, "revise and reject decisions require reason_code.")
        compact_eval["reason_code"] = reason_code.strip()
        if isinstance(artifact.get("note"), str) and artifact["note"].strip():
            if len(artifact["note"]) > 1200:
                raise HTTPException(422, "verification note must be at most 1200 characters.")
            compact_eval["note"] = artifact["note"].strip()
        state["artifacts"]["evaluations"].append(compact_eval)
        if len(state["artifacts"]["evaluations"]) > MAX_EVALUATIONS:
            del state["artifacts"]["evaluations"][:-MAX_EVALUATIONS]
        route = "close_reading" if reason_code in {"A1", "A2", "A7", "C3", "R1"} else (
            "planning" if reason_code in {"A3", "C4"} else "hypothesis")
        state["verified_hypothesis_id"] = None
        note = compact_eval.get("note")
        return _failure(state, reason_code.strip(), "The verifier requested revision or rejected the hypothesis.",
                        route, {"reason_code": reason_code.strip(), "hypothesis_signature": signature}, hypothesis_id, note)

    if any(item.get("hypothesis_signature") == signature for item in state["rejections"]):
        state["stage"] = "verification"
        _set_phase(state, "needs_review")
        state["last_result"] = {"verdict": "reject", "reason_codes": ["A4"],
                                "message": "This hypothesis signature was rejected previously.",
                                "human_review_required": True}
        state["rejections"].append({"signature": _digest({"hypothesis_signature": signature, "reason_code": "A4"}),
                                    "hypothesis_id": hypothesis_id, "hypothesis_signature": signature,
                                    "reason_code": "A4"})
        return state

    diagnostics = _verification_diagnostics(state, artifact, owner, con)
    issues = diagnostics["issues"]
    reproduction = diagnostics["track"] == "reproduction"
    codes = {issue["code"] for issue in issues}

    def fail_with_issues(code, message, route):
        _failure(state, code, message, route, artifact, hypothesis_id, reject_subject=False)
        state["last_result"]["verification_issues"] = issues
        return state

    if codes.intersection({"verifier_run_required", "verifier_run_reused", "verifier_receipt_invalid"}):
        raise HTTPException(422, issues[0]["message"])
    if "counter_search_required" in codes:
        return fail_with_issues("A3", "At least one executed counter-search query planned for this evaluation is required.",
                                "verification")
    if "execution_mismatch" in codes:
        return fail_with_issues("R2", "The candidate must have a validated reproduction execution.",
                                "hypothesis")
    if codes - {"criterion_not_pass", "absolute_novelty", "nearest_prior_works_required"}:
        message = ("Every R1–R3 criterion needs its required evidence IDs." if reproduction
                   else "Every C1–C7 criterion needs accepted evidence IDs.")
        return fail_with_issues("A1", message, "close_reading")

    by_criterion = {
        key: {"id": key, "verdict": item["verdict"],
              "evidence_ids": list(dict.fromkeys(item["evidence_ids"]))[:20]}
        for key, item in diagnostics["criteria_by_id"].items()
    }
    criteria = [by_criterion[key] for key in diagnostics["required_criteria"]]
    nonpass = next((item for item in by_criterion.values() if item["verdict"] != "pass"), None)
    if nonpass:
        route = "close_reading" if nonpass["id"] in {"C3", "R1"} else (
            "planning" if nonpass["id"] == "C4" else "hypothesis")
        compact_eval.update({"criteria": criteria, "reason_code": nonpass["id"],
                             "verdict": nonpass["verdict"]})
        state["artifacts"]["evaluations"].append(compact_eval)
        state["verified_hypothesis_id"] = None
        _failure(state, nonpass["id"], "The verifier marked a criterion for revision or rejection.",
                 route, {"reason_code": nonpass["id"], "hypothesis_signature": signature}, hypothesis_id,
                 artifact.get("note") if isinstance(artifact.get("note"), str) else None)
        state["last_result"]["verification_issues"] = issues
        return state
    if "absolute_novelty" in codes:
        return fail_with_issues("A6", "Absolute novelty language must be removed before a pass.",
                                "hypothesis")
    if "nearest_prior_works_required" in codes:
        return fail_with_issues("A3", "Verification requires three distinct retrieved prior works cited by C4.",
                                "planning")

    compact_eval["criteria"] = criteria
    if not reproduction:
        if diagnostics["fresh_counter"]:
            _commit_searches(state, diagnostics["fresh_counter"], "verification")
        accepted_counter = diagnostics["accepted_counter"]
        compact_eval.update({"nearest_prior_works": diagnostics["nearest"],
                             "counter_search_queries": [item["query"] for item in accepted_counter],
                             "counter_search_request_ids": [item["request_id"] for item in accepted_counter]})
    compact_eval["verifier_run_id"] = artifact["verifier_run_id"]
    state["artifacts"]["evaluations"].append(compact_eval)
    if len(state["artifacts"]["evaluations"]) > MAX_EVALUATIONS:
        del state["artifacts"]["evaluations"][:-MAX_EVALUATIONS]

    if verdict == "pass":
        if (prior_evaluations and prior_evaluations[-1]["verdict"] == "pass"
                and prior_evaluations[-1].get("verifier_run_id")):
            state["last_result"] = {"verdict": "pass", "consistent_checks": 2,
                                     "hypothesis_id": hypothesis["hypothesis_id"]}
            state["verified_hypothesis_id"] = hypothesis["hypothesis_id"]
            state["stage"] = "experiment_plan" if reproduction else "contribution"
            _set_phase(state, "ready")
        else:
            state["last_result"] = {"verdict": "pass", "consistent_checks": 1,
                                     "awaiting_second_check": True,
                                     "hypothesis_id": hypothesis["hypothesis_id"]}
            _set_phase(state, "ready")
        return state

    return state


def _replay_or_conflict(con, cycle_id: str, operation_id: str, digest: str):
    row = con.execute("SELECT * FROM cycle_events WHERE cycle_id=? AND operation_id=?",
                      (cycle_id, operation_id)).fetchone()
    if row is None:
        return None
    if row["kind"] != CHECKPOINT_KIND or row["request_hash"] != "workflow_v1:" + digest:
        raise HTTPException(409, "operation_id is already committed to different cycle work.")
    return row


def _append_checkpoint(con, cycle, state: dict, operation_id: str, digest: str,
                       lifecycle: bool = False) -> tuple[dict, dict]:
    state["revision"] = cycle["revision"] + 1
    _ensure_state_size(state, lifecycle=lifecycle)
    event_status = {"awaiting_approval": "candidate", "paused": "paused", "completed": "completed",
                    "needs_review": "reject"}.get(state["phase"], "recorded")
    con.execute(
        "INSERT INTO cycle_events(id,cycle_id,operation_id,request_hash,revision,stage,kind,artifact_json,status) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (storage.new_id(), cycle["id"], operation_id, "workflow_v1:" + digest, state["revision"], state["stage"],
         CHECKPOINT_KIND, _canonical(state), event_status),
    )
    cycle_status = {"paused": "paused", "cancelled": "cancelled", "completed": "completed"}.get(state["phase"], "active")
    con.execute("UPDATE research_cycles SET current_stage=?,status=?,revision=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (state["stage"], cycle_status, state["revision"], cycle["id"]))
    return research_cycles._cycle_row(con, cycle["id"]), state


def _prepare_request(payload: WorkflowAction, state: Optional[dict], con, cycle) -> dict:
    if payload.action == "start":
        if state is not None or payload.expected_revision != 0 or cycle["revision"] != 0:
            raise HTTPException(409, "A workflow can start only on a fresh cycle at revision 0.")
        if con.execute("SELECT 1 FROM cycle_events WHERE cycle_id=? LIMIT 1", (cycle["id"],)).fetchone():
            raise HTTPException(409, "A workflow can start only before any M2 event has been written.")
        if con.execute("SELECT 1 FROM experiment_plans WHERE cycle_id=? LIMIT 1", (cycle["id"],)).fetchone():
            raise HTTPException(409, "A cycle with a preexisting M2 experiment plan cannot be managed by workflow.")
        requested_track = payload.artifact.get("track", "academic")
        if not isinstance(requested_track, str) or requested_track not in {"academic", "reproduction"}:
            raise HTTPException(422, "track must be academic or reproduction.")
        return _new_state(_snapshot_policy(con), cycle["id"], cycle["project_id"], requested_track)
    if state is None:
        raise HTTPException(409, "Start the workflow before submitting actions.")
    current_track = state.get("track", "academic")
    requested_track = payload.artifact.get("track")
    if requested_track is not None and requested_track != current_track:
        raise HTTPException(409, "A workflow track is immutable after start.")
    if payload.expected_revision != state["revision"]:
        raise HTTPException(409, "Workflow changed; reload the current revision.")
    if payload.action == "submit":
        if state["phase"] != "ready":
            raise HTTPException(409, "Only a ready workflow accepts a stage submission.")
        return _submit(state, payload.artifact, payload.owner, con)
    if payload.action == "pause":
        if state["phase"] in {"completed", "cancelled", "paused"}:
            raise HTTPException(409, "A completed or cancelled workflow cannot be paused.")
        state["paused_from"] = state["phase"]
        _set_phase(state, "paused")
        return state
    if payload.action == "resume":
        if state["phase"] != "paused":
            raise HTTPException(409, "Only a paused workflow can be resumed.")
        old_phase = state.pop("paused_from", "ready")
        _set_phase(state, old_phase if old_phase in {"ready", "awaiting_approval", "needs_review"} else "ready")
        return state
    if payload.action == "cancel":
        if state["phase"] in {"completed", "cancelled"}:
            raise HTTPException(409, "A completed or cancelled workflow is terminal.")
        state["pending"] = None
        state.pop("paused_from", None)
        _set_phase(state, "cancelled")
        return state
    raise HTTPException(422, "Unsupported workflow action.")


def _insert_lesson(con, cycle_id: str, pattern: str, lesson: str) -> None:
    lesson_op = "workflow_v1-" + _digest({"cycle_id": cycle_id, "pattern": pattern, "lesson": lesson})[:48]
    request = {"operation_id": lesson_op, "pattern": pattern, "lesson": lesson, "evidence": None}
    row = con.execute("SELECT id FROM lessons WHERE cycle_id=? AND operation_id=?", (cycle_id, lesson_op)).fetchone()
    if row is None:
        con.execute("INSERT INTO lessons(id,cycle_id,operation_id,request_hash,pattern,lesson,evidence_json) "
                     "VALUES(?,?,?,?,?,?,?)",
                     (storage.new_id(), cycle_id, lesson_op, _digest(request), pattern, lesson, "{}"))


def _commit_pending_side_effect(con, cycle_id: str, state: dict, pending: Optional[dict]) -> None:
    if not pending:
        return
    kind = pending["kind"]
    artifact = pending["artifact"]
    if kind == "experiment_plan_lock":
        plan_data = artifact["plan"]
        plan_json = _canonical(plan_data)
        plan_hash = _digest(plan_data)
        current = research_cycles.experiment_plan_row(con, cycle_id)
        if current is not None:
            prior = artifact.get("previous_run") or {}
            if not prior or current["plan_hash"] != prior.get("plan_hash"):
                raise HTTPException(409, "The previous plan does not match the approved revision.")
            version = {"id": storage.new_id(), "cycle_id": cycle_id, "revision": current["revision"] + 1,
                       "locked": True, "plan": plan_data, "plan_hash": plan_hash}
            con.execute("INSERT INTO experiment_plan_operations(cycle_id,operation_id,request_hash,response_json) "
                        "VALUES(?,?,?,?)", (cycle_id, "workflow_iteration-" + plan_hash, "iteration_v1:" + plan_hash,
                                            _canonical({"plan": version, "replayed": False})))
            state["artifacts"]["experiment_plan"] = {"plan_id": version["id"], "plan_hash": plan_hash,
                                                     "revision": version["revision"]}
            return
        plan_id = storage.new_id()
        con.execute(
            "INSERT INTO experiment_plans(id,cycle_id,plan_json,revision,locked,plan_hash) VALUES(?,?,?,?,1,?)",
            (plan_id, cycle_id, plan_json, 1, plan_hash),
        )
        saved = con.execute("SELECT * FROM experiment_plans WHERE cycle_id=?", (cycle_id,)).fetchone()
        plan_view = research_cycles._experiment_plan_view(saved)
        workflow_plan_op = "workflow_v1-" + _digest({"cycle_id": cycle_id, "plan_hash": plan_hash})[:48]
        m2_request = {"operation_id": workflow_plan_op, "expected_revision": 0,
                      "plan": plan_data, "lock": True}
        response = {"plan": {**plan_view, "plan": plan_data}, "replayed": False}
        con.execute("INSERT INTO experiment_plan_operations(cycle_id,operation_id,request_hash,response_json) VALUES(?,?,?,?)",
                    (cycle_id, workflow_plan_op, _digest(m2_request), _canonical(response)))
        state["artifacts"]["experiment_plan"] = {"plan_id": plan_id, "plan_hash": plan_hash, "revision": 1}
    elif kind == "lesson_append":
        pattern, lesson = artifact["pattern"], artifact["lesson"]
        _insert_lesson(con, cycle_id, pattern, lesson)
        state["artifacts"]["lesson"] = {"pattern": pattern, "lesson_hash": _digest(lesson)}


@router.get("/api/research-cycles/{cycle_id}/workflow")
def get_research_cycle_workflow(cycle_id: str = Path(min_length=1, max_length=128)):
    with storage.transaction() as con:
        con.execute("BEGIN")
        cycle = _cycle(con, cycle_id)
        state = _latest_state(con, cycle_id)
        return _reply(con, cycle, state)


@router.get("/api/research-cycles/{cycle_id}/workflow/experiment-plan-contract")
def get_research_experiment_plan_contract(cycle_id: str = Path(min_length=1, max_length=128)):
    # The contract is static server metadata. It intentionally does not return the
    # current track, phase, revision, topic, or verified hypothesis from the checkpoint.
    with storage.transaction() as con:
        _cycle(con, cycle_id)
    return _experiment_plan_contract()


@router.post("/api/research-cycles/{cycle_id}/workflow/verification-preview")
def preview_research_verification(payload: WorkflowVerificationPreview,
                                  cycle_id: str = Path(min_length=1, max_length=128)):
    research_cycles._check_json_size(payload.artifact, MAX_CONTENT_STATE_BYTES, "verification preview")
    with storage.transaction() as con:
        con.execute("BEGIN")
        cycle = _cycle(con, cycle_id)
        state = _latest_state(con, cycle_id)
        if (state is None or state["revision"] != payload.expected_revision
                or cycle["revision"] != payload.expected_revision):
            raise HTTPException(409, "Workflow changed; reload the current revision.")
        if state["stage"] != "verification" or state["phase"] != "ready":
            raise HTTPException(409, "Verification preview requires the ready verification stage.")
        diagnostics = _verification_diagnostics(state, payload.artifact, payload.owner, con)
    public_fields = ("track", "required_criteria", "allowed_evidence_ids", "rules", "protocol", "issues")
    return {**{key: diagnostics[key] for key in public_fields},
            "submission_schema": _verification_submission_schema(state.get("track", "academic")),
            "revision": state["revision"], "ready": not diagnostics["issues"]}


@router.post("/api/research-cycles/{cycle_id}/workflow")
def research_cycle_workflow_action(payload: WorkflowAction, cycle_id: str = Path(min_length=1, max_length=128)):
    # The session owner authorizes a search proof but is deliberately excluded from durable state and replay hash.
    normalized = payload.model_dump(mode="json")
    normalized.pop("owner", None)
    try:
        digest = _digest(normalized)
    except (TypeError, ValueError, RecursionError) as exc:
        raise HTTPException(422, "Workflow action must contain bounded finite JSON.") from exc
    with storage.transaction() as con:
        con.execute("BEGIN IMMEDIATE")
        cycle = _cycle(con, cycle_id)
        previous = _replay_or_conflict(con, cycle_id, payload.operation_id, digest)
        if previous is not None:
            return {**_reply(con, cycle, _latest_state(con, cycle_id)), "replayed": True}
        state = _latest_state(con, cycle_id)
        if payload.action != "start" and not _managed(con, cycle_id):
            raise HTTPException(409, "This cycle is not managed by the workflow state machine.")
        if payload.action != "start" and cycle["status"] in {"completed", "cancelled"}:
            raise HTTPException(409, "A completed or cancelled cycle is terminal.")
        candidate = _prepare_request(payload, state, con, cycle)
        if payload.action == "submit" and candidate["phase"] == "completed" and candidate["artifacts"].get("lesson"):
            lesson = candidate["artifacts"]["lesson"]
            _insert_lesson(con, cycle_id, lesson["pattern"], lesson["lesson"])
            lesson["lesson_hash"] = _digest(lesson.pop("lesson"))
        cycle, candidate = _append_checkpoint(
            con, cycle, candidate, payload.operation_id, digest,
            lifecycle=payload.action in {"pause", "resume", "cancel"},
        )
        return {**_reply(con, cycle, candidate), "replayed": False}


def _decision_state(state: dict, payload: WorkflowDecision) -> dict:
    if state is None or state["phase"] != "awaiting_approval" or not state.get("pending"):
        raise HTTPException(409, "No local approval is pending.")
    if payload.expected_revision != state["revision"]:
        raise HTTPException(409, "Workflow changed; reload the current revision.")
    pending = state["pending"]
    if not secrets.compare_digest(payload.hash, pending["hash"]):
        raise HTTPException(409, "Approval preview changed; reload before deciding.")
    if payload.decision == "reject":
        state["rejected_previews"].append({"gate": pending["kind"], "hash": pending["hash"],
                                           "artifact_hash": _digest(pending["artifact"])})
        if len(state["rejected_previews"]) > 20:
            del state["rejected_previews"][:-20]
        state["pending"] = None
        if pending["kind"] == "rollback_after_reject":
            _set_phase(state, "needs_review")
            state["last_result"] = {"verdict": "reject", "gate": pending["kind"],
                                    "reason_code": pending["artifact"].get("reason_code"),
                                    "route_to": pending["artifact"].get("route_to"),
                                    "human_review_required": True}
            if pending["artifact"].get("note"):
                state["last_result"]["note"] = pending["artifact"]["note"]
        else:
            _set_phase(state, "ready")
            state["last_result"] = {"verdict": "reject", "gate": pending["kind"], "stage_unchanged": True}
        return state
    transition = pending["transition"]
    state["pending"] = None
    if pending["kind"] == "research_plan":
        _apply_plan(state, pending["artifact"])
    elif pending["kind"] == "hypothesis_list":
        for hyp in pending["artifact"]["hypotheses"]:
            state["artifacts"]["hypotheses"] = [item for item in state["artifacts"]["hypotheses"]
                                                   if item["hypothesis_id"] != hyp["hypothesis_id"]]
            state["artifacts"]["hypotheses"].append(hyp)
        state["candidate_hypothesis_id"] = pending["artifact"]["hypotheses"][-1]["hypothesis_id"]
        state["verified_hypothesis_id"] = None
        state["artifacts"]["evaluations"] = []
    elif pending["kind"] == "contribution_confirmation":
        state["artifacts"]["contribution"] = pending["artifact"]
    elif pending["kind"] == "lesson_append":
        state["artifacts"]["lesson"] = {"pattern": pending["artifact"]["pattern"],
                                         "lesson_hash": _digest(pending["artifact"]["lesson"])}
    if pending["kind"] == "rollback_after_reject" and transition.get("rollback"):
        retry_id = transition.get("hypothesis_id", "cycle")
        state["retries"]["total"] += 1
        counts = state["retries"]["by_hypothesis"]
        counts[retry_id] = counts.get(retry_id, 0) + 1
    state["stage"] = transition["stage"] if transition["stage"] != "completed" else "lessons"
    if pending["kind"] == "rollback_after_reject":
        state["last_result"] = {"verdict": "rollback_approved", "approved_gate": pending["kind"],
                                "reason_code": pending["artifact"].get("reason_code"),
                                "route_to": pending["artifact"].get("route_to")}
        if pending["artifact"].get("note"):
            state["last_result"]["note"] = pending["artifact"]["note"]
    else:
        state["last_result"] = {"verdict": "pass", "approved_gate": pending["kind"]}
    _set_phase(state, "completed" if transition["stage"] == "completed" else "ready")
    return state


@router.post("/api/research-cycles/{cycle_id}/workflow/decision")
def decide_research_cycle_workflow(payload: WorkflowDecision, cycle_id: str = Path(min_length=1, max_length=128)):
    digest = _digest(payload.model_dump(mode="json"))
    with storage.transaction() as con:
        con.execute("BEGIN IMMEDIATE")
        cycle = _cycle(con, cycle_id)
        previous = _replay_or_conflict(con, cycle_id, payload.operation_id, digest)
        if previous is not None:
            return {**_reply(con, cycle, _latest_state(con, cycle_id)), "replayed": True}
        state = _latest_state(con, cycle_id)
        if not _managed(con, cycle_id):
            raise HTTPException(409, "This cycle is not managed by the workflow state machine.")
        if cycle["status"] in {"completed", "cancelled"}:
            raise HTTPException(409, "A completed or cancelled cycle is terminal.")
        pending = dict(state["pending"]) if state.get("pending") else None
        candidate = _decision_state(state, payload)
        _commit_pending_side_effect(con, cycle_id, candidate, pending if payload.decision == "approve" else None)
        cycle, candidate = _append_checkpoint(con, cycle, candidate, payload.operation_id, digest)
        return {**_reply(con, cycle, candidate), "replayed": False}


def _restart_for_operator_steering(state: dict) -> None:
    """Reset active research work while leaving prior workflow snapshots intact."""
    for search in state["artifacts"].get("searches", []):
        if search.get("stage") != "review_history":
            search["review_history_stage"] = search.get("stage")
            search["stage"] = "review_history"
    artifacts = state["artifacts"]
    artifacts["queries"] = []
    artifacts["counter_search_queries"] = []
    artifacts["citations"] = []
    artifacts["hypotheses"] = []
    artifacts["evaluations"] = []
    artifacts["contribution"] = None
    artifacts["report"] = None
    state["candidate_hypothesis_id"] = None
    state["verified_hypothesis_id"] = None
    state["review_replan_time"] = time.time()
    state["stage"] = "planning"


@router.post("/api/research-cycles/{cycle_id}/workflow/steering")
def steer_research_cycle_workflow(payload: WorkflowSteering,
                                  cycle_id: str = Path(min_length=1, max_length=128)):
    digest = _digest(payload.model_dump(mode="json"))
    with storage.transaction() as con:
        con.execute("BEGIN IMMEDIATE")
        cycle = _cycle(con, cycle_id)
        previous = _replay_or_conflict(con, cycle_id, payload.operation_id, digest)
        if previous is not None:
            return {**_reply(con, cycle, _latest_state(con, cycle_id)), "replayed": True}
        state = _latest_state(con, cycle_id)
        if not _managed(con, cycle_id) or state is None:
            raise HTTPException(409, "This cycle is not managed by the workflow state machine.")
        if cycle["status"] in {"completed", "cancelled"} or state["phase"] in {"completed", "cancelled"}:
            raise HTTPException(409, "A completed or cancelled cycle is terminal.")
        if payload.expected_revision != state["revision"] or payload.expected_revision != cycle["revision"]:
            raise HTTPException(409, "Workflow changed; reload the current revision.")

        candidate = state
        if payload.mode == "restart":
            paused_for_review = candidate["phase"] == "paused" and candidate.get("paused_from") == "needs_review"
            if candidate["phase"] == "needs_review" or paused_for_review:
                raise HTTPException(409, "A human review decision is required before restarting this cycle.")
            if research_cycles.experiment_plan_row(con, cycle_id) is not None:
                raise HTTPException(409, "A locked experiment plan cannot be changed by steering or restart.")
            _restart_for_operator_steering(candidate)
            applies_from_stage = "planning"
        else:
            applies_from_stage = STAGE_NEXT.get(candidate["stage"], "completed")

        # A steering checkpoint is a new compare-and-swap revision. It invalidates
        # any pending stage proposal without changing that proposal's historical event.
        candidate["pending"] = None
        if candidate["phase"] == "awaiting_approval":
            _set_phase(candidate, "ready")
        elif candidate["phase"] == "paused" and candidate.get("paused_from") == "awaiting_approval":
            candidate["paused_from"] = "ready"
        if payload.mode == "restart":
            if candidate["phase"] == "paused":
                candidate["paused_from"] = "ready"
            else:
                _set_phase(candidate, "ready")

        instruction = {
            "instruction_id": payload.operation_id,
            "instruction": payload.instruction,
            "mode": payload.mode,
            "recorded_revision": state["revision"] + 1,
            "applies_from_stage": applies_from_stage,
        }
        candidate.setdefault("operator_instructions", []).append(instruction)
        if len(candidate["operator_instructions"]) > 20:
            del candidate["operator_instructions"][:-20]
        previous_result = candidate.get("last_result") or {}
        if (candidate["phase"] != "needs_review"
                and (payload.mode == "restart" or previous_result.get("verdict") == "pending_approval")):
            candidate["last_result"] = {
                "verdict": "operator_instruction", "instruction_id": payload.operation_id,
                "mode": payload.mode, "applies_from_stage": applies_from_stage,
            }
        cycle, candidate = _append_checkpoint(con, cycle, candidate, payload.operation_id, digest,
                                              lifecycle=True)
        return {**_reply(con, cycle, candidate), "replayed": False}


@router.post("/api/research-cycles/{cycle_id}/workflow/review")
def review_research_cycle_workflow(payload: WorkflowReview, cycle_id: str = Path(min_length=1, max_length=128)):
    digest = _digest(payload.model_dump(mode="json"))
    with storage.transaction() as con:
        con.execute("BEGIN IMMEDIATE")
        cycle = _cycle(con, cycle_id)
        previous = _replay_or_conflict(con, cycle_id, payload.operation_id, digest)
        if previous is not None:
            return {**_reply(con, cycle, _latest_state(con, cycle_id)), "replayed": True}
        state = _latest_state(con, cycle_id)
        if not _managed(con, cycle_id) or state is None:
            raise HTTPException(409, "This cycle is not managed by the workflow state machine.")
        if cycle["status"] in {"completed", "cancelled"}:
            raise HTTPException(409, "A completed or cancelled cycle is terminal.")
        if payload.expected_revision != state["revision"] or payload.expected_revision != cycle["revision"]:
            raise HTTPException(409, "Workflow changed; reload the current revision.")
        if state["phase"] != "needs_review":
            raise HTTPException(409, "A human review decision is only available when the workflow needs review.")

        candidate = state
        candidate["pending"] = None
        candidate.pop("paused_from", None)
        if payload.decision == "replan":
            for search in candidate["artifacts"].get("searches", []):
                if search.get("stage") != "review_history":
                    search["review_history_stage"] = search.get("stage")
                    search["stage"] = "review_history"
            artifacts = candidate["artifacts"]
            artifacts["queries"] = []
            artifacts["counter_search_queries"] = []
            artifacts["citations"] = []
            artifacts["hypotheses"] = []
            artifacts["evaluations"] = []
            artifacts["contribution"] = None
            artifacts["report"] = None
            candidate["candidate_hypothesis_id"] = None
            candidate["verified_hypothesis_id"] = None
            candidate["review_replan_time"] = time.time()
            candidate["stage"] = "planning"
            _set_phase(candidate, "ready")
        else:
            _set_phase(candidate, "cancelled")
        candidate["last_result"] = {"verdict": "human_review", "decision": payload.decision,
                                     "note": payload.note}
        cycle, candidate = _append_checkpoint(con, cycle, candidate, payload.operation_id, digest,
                                              lifecycle=payload.decision == "cancel")
        return {**_reply(con, cycle, candidate), "replayed": False}
