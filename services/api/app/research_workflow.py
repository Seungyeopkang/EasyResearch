"""Policy-gated, resumable research-cycle workflow stored in v8 cycle events."""
from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
import time
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator

from . import research_approvals, research_cycles, research_literature, storage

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
    return _load(row["artifact_json"]) if row else None


def _managed(con, cycle_id: str) -> bool:
    return con.execute(
        "SELECT 1 FROM cycle_events WHERE cycle_id=? AND kind=? AND request_hash LIKE 'workflow_v1:%' LIMIT 1",
        (cycle_id, CHECKPOINT_KIND)
    ).fetchone() is not None


def _reply(cycle, state: Optional[dict]) -> dict:
    return {"cycle": _cycle_view(cycle), "state": state}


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
             hypothesis_id: Optional[str] = None, note: Optional[str] = None) -> dict:
    if hypothesis_id is None:
        hypothesis_id = state.get("candidate_hypothesis_id")
    if isinstance(attempt, dict):
        attempt = {key: value for key, value in attempt.items() if key not in {"evaluation_id", "operation_id", "owner"}}
    subject_signature = None
    if hypothesis_id:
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
        "version": 1, "cycle_id": cycle_id, "project_id": project_id, "track": track,
        "status": "ready", "phase": "ready", "revision": 0,
        "stage": "planning", "policy": policy, "pending": None,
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
    if (not isinstance(hid, str) or not hid.strip() or len(hid) > 128
            or not isinstance(claim, str) or not claim.strip() or len(claim) > 2000
            or not isinstance(metric, str) or not metric.strip() or len(metric) > 500
            or not isinstance(evidence, list) or len(evidence) > 100
            or any(not isinstance(value, str) or not value.strip() for value in evidence)):
        return None
    evidence_ids = list(dict.fromkeys(value.strip() for value in evidence))
    if not _finite_number(threshold):
        return {"hypothesis_id": hid.strip(), "claim": claim.strip(), "evidence_ids": evidence_ids,
                "metric": metric.strip(), "threshold": None}
    return {"hypothesis_id": hid.strip(), "claim": claim.strip(), "evidence_ids": evidence_ids,
            "metric": metric.strip(), "threshold": float(threshold)}


def _hypothesis_signature(state: dict, hypothesis: dict) -> str:
    citations = {item["id"]: {key: item.get(key) for key in
                              ("id", "paper_id", "page", "matched_page", "source_sha256", "quote_sha256")}
                for item in state["artifacts"]["citations"]}
    used_citations = [citations[evidence_id] for evidence_id in hypothesis["evidence_ids"]
                      if evidence_id in citations]
    payload = {"hypothesis": {key: hypothesis.get(key) for key in
                               ("hypothesis_id", "claim", "evidence_ids", "metric", "threshold")},
               "verified_citations": used_citations}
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

    split = []
    for seed in saved["seeds"]:
        train_count, test_count = research_experiments._split_counts(saved["values"], seed)
        split.append({"seed": seed, "train_count": train_count, "test_count": test_count})
    return {
        "evidence_id": _reproduction_protocol_id(saved),
        "execution_sha256": _digest(saved),
        "kind": saved["kind"],
        "metric": "test_rmse",
        "threshold": saved["max_test_rmse"],
        "value_count": len(saved["values"]),
        "seeds": saved["seeds"],
        "baseline_code_sha256": research_experiments._TRUSTED_CODE_SHA256,
        "split": {
            "generator": "Python random.Random(seed).shuffle",
            "input_order": "0-based",
            "train_indices": "indices[:cutoff]",
            "test_indices": "indices[cutoff:]",
            "cutoff": "max(1, min(n - 1, int(0.8 * n)))",
            "per_seed": split,
        },
        "aggregation": "arithmetic_mean_test_rmse",
        "threshold_comparison": "mean_test_rmse <= threshold",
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
                or not _finite_number(left.get("test_rmse"))
                or not _finite_number(right.get("test_rmse"))
                or abs(float(left["test_rmse"]) - float(right["test_rmse"])) > REPRODUCTION_ABS_TOLERANCE):
            return False
    return True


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

    # Keep one diagnostic per axis and problem even for oversized evidence lists.
    issues = list({(issue.get("criterion_id"), issue["code"]): issue for issue in issues}.values())
    return {"track": track, "required_criteria": required,
            "allowed_evidence_ids": sorted(known),
            "rules": _verification_rules(track), "protocol": protocol,
            "issues": issues, "criteria_by_id": by_criterion, "fresh_counter": fresh_counter,
            "accepted_counter": accepted_counter, "nearest": prior}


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
        raw = artifact.get("plan", artifact)
        current = next((item for item in state["artifacts"]["hypotheses"]
                        if item["hypothesis_id"] == state.get("verified_hypothesis_id")), None)
        if current is None:
            raise HTTPException(409, "An experiment plan requires a twice-verified approved hypothesis.")
        reproduction = state.get("track", "academic") == "reproduction"
        if reproduction and isinstance(raw, dict):
            raw = {"hypothesis": current["claim"], "execution": current.get("execution"), **raw}
        try:
            plan = research_cycles.ExperimentPlan.model_validate(raw)
        except Exception as exc:
            raise HTTPException(422, "experiment_plan must match the typed M2 ExperimentPlan shape.") from exc
        plan_data = plan.model_dump(mode="json", exclude_none=True)
        research_cycles._check_json_size(plan_data, research_cycles.MAX_PLAN_BYTES, "plan")
        if plan_data["hypothesis"].strip() != current["claim"]:
            if reproduction:
                raise HTTPException(422, "Omit hypothesis or use the exact verified reproduction claim.")
            _failure(state, "A5", "The experiment plan hypothesis must preserve the twice-verified hypothesis claim.", "hypothesis", artifact, current["hypothesis_id"])
            return state
        execution = plan_data.get("execution")
        if (execution is not None
                and (current["metric"] != "test_rmse"
                     or not _same_number(execution.get("max_test_rmse"), current["threshold"]))):
            raise HTTPException(422, "Execution requires a verified test_rmse hypothesis with the same numeric threshold.")
        if reproduction:
            expected_execution = current.get("execution")
            if (not isinstance(expected_execution, dict) or not isinstance(execution, dict)
                    or execution.get("kind") != "cpu_train_mean_v1"
                    or _canonical(execution) != _canonical(expected_execution)):
                raise HTTPException(422, "Omit execution or use the exact verified reproduction execution.")
        gate_artifact = {"plan": plan_data, "plan_hash": _digest(plan_data)}
        # The experiment plan lock is mandatory regardless of the saved policy.
        _pending(state, "experiment_plan_lock", gate_artifact, {"stage": "report", "lock_experiment_plan": True})

    elif stage == "report":
        summary = artifact.get("summary")
        if not isinstance(summary, str) or not summary.strip() or len(summary) > 12000:
            raise HTTPException(422, "report requires a nonblank bounded summary.")
        report = {"summary": summary.strip()}
        plan_ref = state["artifacts"].get("experiment_plan")
        if isinstance(plan_ref, dict) and plan_ref.get("plan_hash"):
            plan_row = con.execute("SELECT plan_json,plan_hash,locked FROM experiment_plans WHERE cycle_id=?",
                                   (state["cycle_id"],)).fetchone()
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
                                "started_at", "finished_at", "reason")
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
                    report["run"] = {key: run[key] for key in receipt_keys if key in run}
                    report["repeat_run"] = {key: repeat_run[key] for key in receipt_keys if key in repeat_run}
                else:
                    run = research_experiments.reportable_run(
                        con, state["cycle_id"], plan_ref["plan_hash"], run_id.strip())
                    if run is None or run.get("status") not in {"completed", "failed", "interrupted"}:
                        raise HTTPException(409, "The referenced experiment run is not a reportable terminal run for this plan.")
                    report["run"] = {key: run[key] for key in receipt_keys if key in run}
        if state.get("track", "academic") == "reproduction" and "repeat_run" not in report:
            raise HTTPException(409, "A reproduction report requires two completed runs from a locked CPU plan.")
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
        _failure(state, code, message, route, artifact, hypothesis_id)
        state["last_result"]["verification_issues"] = issues
        return state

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
    state["artifacts"]["evaluations"].append(compact_eval)
    if len(state["artifacts"]["evaluations"]) > MAX_EVALUATIONS:
        del state["artifacts"]["evaluations"][:-MAX_EVALUATIONS]

    if verdict == "pass":
        if prior_evaluations and prior_evaluations[-1]["verdict"] == "pass":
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
        current = con.execute("SELECT * FROM experiment_plans WHERE cycle_id=?", (cycle_id,)).fetchone()
        if current is not None:
            raise HTTPException(409, "An M2 experiment plan appeared after workflow start.")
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
    return _reply(cycle, state)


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
            return {**_reply(cycle, _latest_state(con, cycle_id)), "replayed": True}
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
        return {**_reply(cycle, candidate), "replayed": False}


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
            return {**_reply(cycle, _latest_state(con, cycle_id)), "replayed": True}
        state = _latest_state(con, cycle_id)
        if not _managed(con, cycle_id):
            raise HTTPException(409, "This cycle is not managed by the workflow state machine.")
        if cycle["status"] in {"completed", "cancelled"}:
            raise HTTPException(409, "A completed or cancelled cycle is terminal.")
        pending = dict(state["pending"]) if state.get("pending") else None
        candidate = _decision_state(state, payload)
        _commit_pending_side_effect(con, cycle_id, candidate, pending if payload.decision == "approve" else None)
        cycle, candidate = _append_checkpoint(con, cycle, candidate, payload.operation_id, digest)
        return {**_reply(cycle, candidate), "replayed": False}


@router.post("/api/research-cycles/{cycle_id}/workflow/review")
def review_research_cycle_workflow(payload: WorkflowReview, cycle_id: str = Path(min_length=1, max_length=128)):
    digest = _digest(payload.model_dump(mode="json"))
    with storage.transaction() as con:
        con.execute("BEGIN IMMEDIATE")
        cycle = _cycle(con, cycle_id)
        previous = _replay_or_conflict(con, cycle_id, payload.operation_id, digest)
        if previous is not None:
            return {**_reply(cycle, _latest_state(con, cycle_id)), "replayed": True}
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
        return {**_reply(cycle, candidate), "replayed": False}
