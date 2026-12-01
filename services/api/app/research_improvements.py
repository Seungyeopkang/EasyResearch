"""Bounded, locally evaluated research-guidance proposals.

Proposals are derived only from source identifiers and reason codes. Lesson
bodies, evidence quotations, and model output are never used to compose rules.
All durable state lives in namespaced SQLite settings and approved guidance is
returned as data; this module never edits the source Markdown files.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Path as ApiPath, Query
from pydantic import BaseModel, ConfigDict, Field, StrictStr, field_validator

from . import storage

router = APIRouter()

TARGETS = {
    "research": ".claude/skills/research/SKILL.md",
    "hypothesis-builder": ".claude/agents/hypothesis-builder.md",
    "verifier": ".claude/agents/verifier.md",
}
SETTING_PREFIX = "research_improvements:v1:"
MAX_SOURCE_REFS = 300
MAX_PROPOSALS = 500
MAX_CANDIDATE_RULES = 8
MAX_RULE_CHARS = 800
MAX_CANDIDATE_CHARS = 2_000
MAX_ACTIVE_RULES = 64
MAX_ACTIVE_RULE_CHARS = 2_400
MAX_EVALUATION_TEXT_CHARS = 12_000
MAX_PROPOSAL_BYTES = 128 * 1024
REASON_CODES = frozenset({f"A{i}" for i in range(1, 8)} | {f"C{i}" for i in range(1, 8)})
_sha_re = re.compile(r"^[0-9a-f]{64}$")
_eval_lock = threading.Lock()


# These instructions are intentionally fixed, short, and keyed only by the
# machine-checked reason code. They never interpolate lesson or evidence text.
_RULE_TEXT: dict[str, dict[str, str]] = {
    "research": {
        "A1": "Tie each material claim to accepted evidence IDs; route unsupported claims back for evidence before advancing.",
        "A2": "For claims that depend on a passage, check the source text and preserve its physical page reference.",
        "A3": "Before accepting a hypothesis, record at least three distinct executed literature searches and their request IDs.",
        "A4": "If a hypothesis signature has already been rejected, stop automatic retries and request human review.",
        "A5": "Declare the numeric outcome threshold before verification and keep it unchanged across both checks.",
        "A6": "Avoid absolute novelty claims; describe only the comparison supported by reviewed evidence.",
        "A7": "Do not claim a contribution from abstract or metadata evidence alone; require relevant full-text evidence.",
        "C1": "Before advancing a candidate, confirm that supplied evidence shows the problem remains open.",
        "C2": "Describe a concrete, testable change and compare it with the closest supplied empirical baseline.",
        "C3": "Check each decision-critical citation against its accepted source passage before passing the candidate.",
        "C4": "Compare three distinct, actually reviewed closest prior works and state the material difference for each.",
        "C5": "Require a falsifiable prediction and a predeclared result that would count as failure.",
        "C6": "Record missing data, metrics, and feasibility constraints; leave unsupported feasibility unresolved.",
        "C7": "Check consistency against contrary searches and supplied counterevidence before passing the candidate.",
    },
    "hypothesis-builder": {
        "A1": "Attach accepted evidence IDs to each material claim and keep unsupported interpretation separate from evidence.",
        "A2": "Use page-grounded passages for decision-critical claims and preserve the physical page reference.",
        "A3": "State which distinct literature searches support the direction; do not infer novelty from absent results.",
        "A5": "Set a measurable numeric threshold with the hypothesis and preserve it during verification.",
        "A6": "Avoid absolute novelty claims; state the narrow comparison that the supplied evidence supports.",
        "A7": "Do not present an abstract or metadata-only source as full-text support for a contribution.",
        "C1": "Explain what supplied evidence indicates that the problem remains open.",
        "C2": "State the proposed change and closest empirical baseline as separate, testable elements.",
        "C3": "Use only citations whose accepted passages support the specific claim they accompany.",
        "C5": "Give a falsifiable prediction and a specific outcome that would count as failure.",
        "C6": "State feasibility assumptions and identify missing data or metrics explicitly.",
        "C7": "Include the strongest supplied counterevidence and explain how it changes the direction.",
    },
    "verifier": {
        "A1": "Require accepted evidence IDs for material claims; unsupported claims cannot support a passing criterion.",
        "A2": "Check decision-critical passages against the source and preserve the physical page reference.",
        "A3": "Confirm at least three distinct executed literature searches before recommending a pass.",
        "A4": "A repeated rejected hypothesis signature requires human review; do not recommend another automatic retry.",
        "A5": "Verify the predeclared numeric threshold is finite and unchanged across both checks.",
        "A6": "Reject absolute novelty claims that exceed the reviewed comparison evidence.",
        "A7": "Do not accept abstract or metadata-only evidence as support for a contribution claim.",
        "C1": "Check that the cited evidence establishes an open problem rather than assuming one.",
        "C2": "Check that the proposed contribution is concrete and compared with an empirical baseline.",
        "C3": "Check decision-critical citations against accepted source passages.",
        "C4": "Require three distinct, actually reviewed closest prior works with a material difference for each.",
        "C5": "Require a falsifiable prediction and a predeclared failure condition.",
        "C6": "Treat unsupported data, metric, or feasibility assumptions as unresolved.",
        "C7": "Check internal consistency against the executed contrary search and supplied counterevidence.",
    },
}
_LESSON_RULE = {
    "research": "Use committed lesson records as process checks only; do not copy private lesson wording into a new brief.",
    "hypothesis-builder": "Use prior lesson records to choose relevant checks, without copying their private wording into a hypothesis.",
    "verifier": "Use prior lesson records to select checks, without repeating private lesson wording in the verdict.",
}
_LESSON_CATEGORY_RULES = {
    "citation": {
        "research": "For decision-critical citations, verify the passage in the stored source and retain its physical page reference.",
        "hypothesis-builder": "Ground each decision-critical claim in a checked passage and retain its physical page reference.",
        "verifier": "Independently check decision-critical passages against the source and retain the physical page reference.",
    },
    "novelty": {
        "research": "Describe novelty only as a bounded comparison against works actually reviewed; avoid absolute novelty claims.",
        "hypothesis-builder": "State a narrow evidence-supported difference from reviewed work; avoid absolute novelty claims.",
        "verifier": "Reject novelty claims broader than the reviewed comparisons can support.",
    },
    "threshold": {
        "research": "Declare the numeric outcome threshold before verification and keep it unchanged across both checks.",
        "hypothesis-builder": "Set a measurable numeric threshold with the hypothesis and preserve it during verification.",
        "verifier": "Verify the predeclared numeric threshold is finite and unchanged across both checks.",
    },
    "evidence": {
        "research": "Tie each material claim to accepted evidence IDs and route unsupported claims back for evidence.",
        "hypothesis-builder": "Attach accepted evidence IDs to each material claim and separate evidence from interpretation.",
        "verifier": "Require accepted evidence IDs for material claims; unsupported claims cannot support a passing criterion.",
    },
    "search": {
        "research": "Before accepting a hypothesis, record at least three distinct executed literature searches and their request IDs.",
        "hypothesis-builder": "State which distinct literature searches support the direction; do not infer novelty from absent results.",
        "verifier": "Confirm at least three distinct executed literature searches before recommending a pass.",
    },
    "counterevidence": {
        "research": "Check consistency against contrary searches and supplied counterevidence before passing the candidate.",
        "hypothesis-builder": "Include the strongest supplied counterevidence and explain how it changes the direction.",
        "verifier": "Check internal consistency against the executed contrary search and supplied counterevidence.",
    },
    "feasibility": {
        "research": "Record missing data, metrics, and feasibility constraints; leave unsupported feasibility unresolved.",
        "hypothesis-builder": "State feasibility assumptions and identify missing data or metrics explicitly.",
        "verifier": "Treat unsupported data, metric, or feasibility assumptions as unresolved.",
    },
    "other": _LESSON_RULE,
}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProposalCreate(StrictModel):
    cycle_id: StrictStr = Field(min_length=1, max_length=128)
    target: Literal["research", "hypothesis-builder", "verifier"] = "research"

    @field_validator("cycle_id")
    @classmethod
    def cycle_nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("cycle_id cannot be blank")
        return value.strip()


class EvaluationRequest(StrictModel):
    profile: Literal["auto", "cpu"] = "auto"


class DecisionRequest(StrictModel):
    hash: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    decision: Literal["approve", "reject"]


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _setting_key(kind: str, identity: str) -> str:
    return f"{SETTING_PREFIX}{kind}:{identity}"


def _get_setting(con, key: str) -> Optional[str]:
    row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row is not None else None


def _put_setting(con, key: str, value: dict) -> None:
    encoded = _canonical(value)
    if len(encoded.encode("utf-8")) > MAX_PROPOSAL_BYTES:
        raise HTTPException(413, "Research improvement record exceeds its storage bound.")
    con.execute(
        "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, encoded),
    )


def _read_json(value: Optional[str]) -> Optional[dict]:
    if value is None:
        return None
    try:
        result = json.loads(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(503, "Research improvement settings are unreadable.") from exc
    if not isinstance(result, dict):
        raise HTTPException(503, "Research improvement settings are unreadable.")
    return result


def _proposal(con, proposal_id: str) -> dict:
    value = _read_json(_get_setting(con, _setting_key("proposal", proposal_id)))
    if value is None:
        raise HTTPException(404, "Research improvement proposal not found.")
    return value


def _save_proposal(con, proposal: dict) -> None:
    _put_setting(con, _setting_key("proposal", proposal["id"]), proposal)


def _target_file(target: str) -> Path:
    relative = TARGETS.get(target)
    if relative is None:
        raise HTTPException(422, "Unsupported research improvement target.")
    path = (storage.ROOT / relative).resolve()
    if storage.ROOT.resolve() not in path.parents:
        raise HTTPException(503, "Research improvement target path is invalid.")
    return path


def _active_payload(con, target: str) -> dict:
    value = _read_json(_get_setting(con, _setting_key("active", target)))
    if value is None:
        return {"target": target, "rules": [], "revision": 0, "promotion_id": None}
    if (set(value) - {"target", "rules", "revision", "promotion_id", "file_sha256", "rule_hash"}
            or value.get("target") != target or not isinstance(value.get("rules"), list)
            or not isinstance(value.get("revision"), int) or isinstance(value.get("revision"), bool)
            or value["revision"] < 0):
        raise HTTPException(503, "Active research improvement settings are unreadable.")
    catalog = _rule_catalog(target)
    seen = set()
    total_chars = 0
    if len(value["rules"]) > MAX_ACTIVE_RULES:
        raise HTTPException(503, "Active research improvement settings are unreadable.")
    for item in value["rules"]:
        if (not isinstance(item, dict) or set(item) != {"id", "text"}
                or not isinstance(item.get("id"), str) or not isinstance(item.get("text"), str)
                or catalog.get(item["id"]) != item["text"] or item["id"] in seen):
            raise HTTPException(503, "Active research improvement settings are unreadable.")
        seen.add(item["id"])
        total_chars += len(item["text"])
    if total_chars > MAX_ACTIVE_RULE_CHARS:
        raise HTTPException(503, "Active research improvement settings are unreadable.")
    if value["rules"] and (not isinstance(value.get("promotion_id"), str)
                            or not isinstance(value.get("file_sha256"), str)
                            or not _sha_re.fullmatch(value["file_sha256"])
                            or not isinstance(value.get("rule_hash"), str)
                            or not _sha_re.fullmatch(value["rule_hash"])
                            or value["rule_hash"] != _digest(value["rules"])):
        raise HTTPException(503, "Active research improvement settings are unreadable.")
    return value


def _effective_active_payload(con, target: str, file_sha256: str) -> dict:
    value = _active_payload(con, target)
    if value["rules"]:
        promotion = _read_json(_get_setting(con, _setting_key("proposal", value["promotion_id"])))
        if (promotion is None or promotion.get("id") != value["promotion_id"]
                or promotion.get("target") != target or promotion.get("status") != "approved"
                or promotion.get("active_rule_hash") != value.get("rule_hash")
                or promotion.get("active_file_sha256") != value.get("file_sha256")
                or promotion.get("active_revision") != value.get("revision")):
            raise HTTPException(503, "Active guidance has no matching approved proposal.")
    if value["rules"] and value.get("file_sha256") != file_sha256:
        return {"target": target, "rules": [], "revision": 0, "promotion_id": None}
    return value


def _file_contents(target: str) -> tuple[str, str]:
    path = _target_file(target)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise HTTPException(503, "Research improvement baseline file is unavailable.") from exc
    if len(raw) > 2 * 1024 * 1024:
        raise HTTPException(503, "Research improvement baseline file exceeds its size bound.")
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(503, "Research improvement baseline file is not UTF-8.") from exc
    return content, hashlib.sha256(raw).hexdigest()


def _baseline_record(con, target: str) -> tuple[dict, str]:
    content, file_hash = _file_contents(target)
    active = _effective_active_payload(con, target, file_hash)
    active_digest = _digest(active)
    baseline = {"file_sha256": file_hash, "active_digest": active_digest}
    content += "\n\n## EasyResearch guidance\n"
    if active["rules"]:
        content += "\n".join(f"- {item['text']}" for item in active["rules"])
    return baseline, content


def _candidate_instruction(baseline_text: str, rules: list[dict]) -> str:
    additions = "\n".join(f"- {item['text']}" for item in rules)
    return baseline_text + ("\n" if baseline_text.endswith("\n") else "\n") + additions


def _authenticated_checkpoint(con, cycle_id: str):
    rows = con.execute(
        "SELECT id,cycle_id,request_hash,revision,artifact_json FROM cycle_events "
        "WHERE cycle_id=? AND kind='workflow_v1' AND request_hash LIKE 'workflow_v1:%' "
        "ORDER BY revision DESC LIMIT 1", (cycle_id,),
    ).fetchone()
    if rows is None:
        return None
    try:
        state = json.loads(rows["artifact_json"])
    except (TypeError, ValueError):
        raise HTTPException(409, "Stored M3 checkpoint authentication failed.")
    cycle = con.execute("SELECT revision FROM research_cycles WHERE id=?", (cycle_id,)).fetchone()
    marker = rows["request_hash"]
    digest = marker.partition(":")[2]
    if (not isinstance(state, dict) or not _sha_re.fullmatch(digest) or state.get("version") != 1
            or state.get("cycle_id") != cycle_id or state.get("revision") != rows["revision"]
            or not isinstance(state.get("stage"), str) or not state["stage"]
            or cycle is None or cycle["revision"] != rows["revision"]):
        raise HTTPException(409, "Stored M3 checkpoint authentication failed.")
    return rows, state


def _collect_source_refs(con, cycle_id: str) -> list[dict]:
    if con.execute("SELECT 1 FROM research_cycles WHERE id=?", (cycle_id,)).fetchone() is None:
        raise HTTPException(404, "Research cycle not found.")
    refs: list[dict] = []
    checkpoint = _authenticated_checkpoint(con, cycle_id)
    if checkpoint is not None:
        event, state = checkpoint
        rejections = state.get("rejections", [])
        if not isinstance(rejections, list):
            raise HTTPException(409, "Stored M3 checkpoint authentication failed.")
        counts: dict[str, int] = {}
        for item in rejections:
            if not isinstance(item, dict):
                continue
            code = item.get("reason_code")
            if isinstance(code, str) and code in REASON_CODES:
                counts[code] = counts.get(code, 0) + 1
        latest_result = state.get("last_result")
        if isinstance(latest_result, dict) and latest_result.get("verdict") == "reject":
            latest_codes = latest_result.get("reason_codes", [])
            if isinstance(latest_codes, list):
                for code in latest_codes:
                    if isinstance(code, str) and code in REASON_CODES and code not in counts:
                        counts[code] = 1
        for code, count in sorted(counts.items()):
            refs.append({"id": event["id"], "kind": "m3_checkpoint_rejection",
                         "reason_code": code, "count": count})

    failure_rows = con.execute(
        "SELECT f.id,f.reason_code FROM failure_ledger f WHERE f.cycle_id=? AND f.action='record' "
        "AND (f.expires_at IS NULL OR f.expires_at>=date('now','localtime')) "
        "AND NOT EXISTS (SELECT 1 FROM failure_ledger r WHERE r.failure_id=f.failure_id AND r.action='release') "
        "ORDER BY f.created_at,f.rowid LIMIT ?", (cycle_id, MAX_SOURCE_REFS // 3),
    ).fetchall()
    for row in failure_rows:
        code = row["reason_code"] if row["reason_code"] in REASON_CODES else None
        refs.append({"id": row["id"], "kind": "m2_failure", **({"reason_code": code} if code else {}), "count": 1})

    lesson_rows = con.execute(
        "SELECT id,operation_id,pattern,lesson FROM lessons WHERE cycle_id=? ORDER BY created_at,rowid LIMIT ?",
        (cycle_id, MAX_SOURCE_REFS // 3),
    ).fetchall()
    for row in lesson_rows:
        kind = "m3_committed_lesson" if row["operation_id"].startswith("workflow_v1-") else "m2_lesson"
        category = _lesson_category(row["pattern"], row["lesson"])
        refs.append({"id": row["id"], "kind": kind, "category": category, "count": 1})

    if len(refs) > MAX_SOURCE_REFS:
        refs = refs[:MAX_SOURCE_REFS]
    return refs


def _lesson_category(pattern: str, lesson: str) -> str:
    # Text is read only for finite keyword classification. It never leaves this
    # function, and the emitted category comes from the fixed set below.
    text = f"{pattern} {lesson}".casefold()
    if any(token in text for token in ("physical page", "page number", "citation", "quote", "원문", "페이지", "인용", "인용문")):
        return "citation"
    if any(token in text for token in ("novelty", "novel", "prior work", "first", "선행", "최초", "참신")):
        return "novelty"
    if any(token in text for token in ("threshold", "metric", "measurement", "수치", "임계", "지표", "측정")):
        return "threshold"
    if any(token in text for token in ("evidence", "support", "ground", "근거", "증거")):
        return "evidence"
    if any(token in text for token in ("search", "query", "검색", "질의")):
        return "search"
    if any(token in text for token in ("counter", "contrary", "counterevidence", "반례", "반증", "반대")):
        return "counterevidence"
    if any(token in text for token in ("feasible", "feasibility", "data", "dataset", "실현", "데이터", "실행 가능")):
        return "feasibility"
    return "other"


def _rule_id(target: str, key: str) -> str:
    return "rule-" + _digest({"target": target, "key": key})[:12]


def _rule_catalog(target: str) -> dict[str, str]:
    catalog = {_rule_id(target, code): text for code, text in _RULE_TEXT[target].items()}
    for category, mapping in _LESSON_CATEGORY_RULES.items():
        catalog[_rule_id(target, "lesson:" + category)] = mapping[target]
    return catalog


def _validate_candidate(target: str, candidate: Any, candidate_hash: str) -> bool:
    if not isinstance(candidate, list) or not 1 <= len(candidate) <= MAX_CANDIDATE_RULES:
        return False
    catalog = _rule_catalog(target)
    total_chars = 0
    seen = set()
    for item in candidate:
        if not isinstance(item, dict) or set(item) != {"id", "text"}:
            return False
        if (not isinstance(item.get("id"), str) or item["id"] in seen
                or catalog.get(item["id"]) != item["text"]):
            return False
        if not isinstance(item["text"], str) or len(item["text"]) > MAX_RULE_CHARS:
            return False
        seen.add(item["id"])
        total_chars += len(item["text"])
    return total_chars <= MAX_CANDIDATE_CHARS and _digest(candidate) == candidate_hash


def _make_rules(target: str, source_refs: list[dict]) -> list[dict]:
    counts: dict[str, int] = {}
    categories: dict[str, int] = {}
    for ref in source_refs:
        code = ref.get("reason_code")
        if isinstance(code, str) and code in REASON_CODES:
            counts[code] = counts.get(code, 0) + int(ref.get("count", 1))
        category = ref.get("category")
        if ref["kind"] in {"m2_lesson", "m3_committed_lesson"} and category in _LESSON_CATEGORY_RULES:
            categories[category] = categories.get(category, 0) + int(ref.get("count", 1))
    candidates = []
    for category in sorted(categories, key=lambda item: (-categories[item], item)):
        candidates.append({"id": _rule_id(target, "lesson:" + category),
                           "text": _LESSON_CATEGORY_RULES[category][target]})
    ordered_codes = sorted(counts, key=lambda code: (-counts[code], code))
    for code in ordered_codes:
        text = _RULE_TEXT[target].get(code)
        if text:
            candidates.append({"id": _rule_id(target, code), "text": text})
    result = candidates[:MAX_CANDIDATE_RULES]
    if any(not item["text"].strip() or len(item["text"]) > MAX_RULE_CHARS for item in result):
        raise HTTPException(500, "Generated research improvement rule exceeded its bound.")
    if sum(len(item["text"]) for item in result) > MAX_CANDIDATE_CHARS:
        raise HTTPException(500, "Generated research improvement candidate exceeded its bound.")
    return result


def _proposal_view(proposal: dict) -> dict:
    return {
        "id": proposal["id"], "cycle_id": proposal["cycle_id"], "target": proposal["target"],
        "status": proposal["status"], "source_refs": proposal["source_refs"],
        "baseline": proposal["baseline"], "candidate": proposal["candidate"],
        "candidate_hash": proposal["candidate_hash"], "evaluation": proposal.get("evaluation"),
        "preview_hash": proposal.get("preview_hash"), "decision": proposal.get("decision"),
        "created_at": proposal.get("created_at"), "evaluated_at": proposal.get("evaluated_at"),
        "decided_at": proposal.get("decided_at"),
    }


def _proposal_response(proposal: dict, *, replayed: bool = False) -> dict:
    result = {"proposal": _proposal_view(proposal)}
    if replayed:
        result["replayed"] = True
    return result


def _hash_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _approval_hash(proposal: dict) -> str:
    evaluation = proposal.get("evaluation") or {}
    return _digest({
        "proposal_id": proposal["id"], "candidate_hash": proposal["candidate_hash"],
        "baseline": proposal["baseline"], "evaluation_hash": _digest(evaluation),
        "suite_fingerprint": evaluation.get("suite_fingerprint"),
    })


def _evaluate_candidate(baseline: str, candidate: str, target: str, *, profile: str = "auto") -> dict:
    # Lazy import lets storage/API-only operations work while an evaluator is
    # absent during development. The evaluator itself owns hidden-set handling.
    from . import research_improvement_eval
    return research_improvement_eval.evaluate(baseline=baseline, candidate=candidate, target=target, profile=profile)


def _suite_fingerprint() -> str:
    from . import research_improvement_eval
    return research_improvement_eval.suite_fingerprint()


def _evaluator_fingerprint() -> str:
    from . import research_improvement_eval
    return research_improvement_eval._evaluator_fingerprint()


def _safe_int(value: Any, *, minimum: int = 0) -> Optional[int]:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        return None
    return value


def _safe_ratio(value: Any) -> Optional[float]:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    number = float(value)
    if not math.isfinite(number) or not 0.0 <= number <= 1.0:
        return None
    return number


def _safe_reason_counts(value: Any) -> Optional[dict[str, int]]:
    if not isinstance(value, dict) or len(value) > 100:
        return None
    result = {}
    for key, count in value.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", key):
            return None
        valid = _safe_int(count)
        if valid is None:
            return None
        result[key] = valid
    return result


_RUNTIME_FIELDS = ("runtime_profile", "runtime_fingerprint", "runtime_options", "coverage")
_RUNTIME_TIMING_FIELDS = ("setup", "payload_build", "baseline_load", "baseline_prompt_eval",
                          "baseline_generation", "baseline_model_total", "candidate_load", "candidate_prompt_eval",
                          "candidate_generation", "candidate_model_total")


def _safe_runtime(value: dict, scores: dict) -> Optional[dict]:
    if not any(key in value for key in _RUNTIME_FIELDS):
        return {}  # Older evaluations did not record runtime metadata.
    profile = value.get("runtime_profile")
    fingerprint = value.get("runtime_fingerprint")
    options = value.get("runtime_options")
    coverage = value.get("coverage")
    if (profile not in ("auto", "cpu") or not isinstance(fingerprint, str)
            or not _sha_re.fullmatch(fingerprint) or not isinstance(options, dict)
            or not {"temperature", "num_predict", "num_ctx"} <= options.keys()
            or not options.keys() <= {"temperature", "num_predict", "num_ctx", "num_gpu", "num_thread", "num_batch"}
            or any(_safe_int(option) is None for option in options.values())
            or (profile == "cpu" and options.get("num_gpu") != 0)
            or not isinstance(coverage, dict) or set(coverage) != {"baseline", "candidate"}):
        return None
    clean_coverage = {}
    for arm in ("baseline", "candidate"):
        stats = coverage[arm]
        if not isinstance(stats, dict) or set(stats) != {"submitted", "scored", "total", "complete"}:
            return None
        submitted, scored, total = (_safe_int(stats[key]) for key in ("submitted", "scored", "total"))
        if (None in (submitted, scored, total) or not scores[arm]["correct"] <= scored <= submitted <= total
                or total != scores[arm]["total"] or type(stats["complete"]) is not bool
                or stats["complete"] != (total > 0 and scored == total)
                or (value["passed"] and not stats["complete"])):
            return None
        clean_coverage[arm] = dict(stats)
    return {"runtime_profile": profile, "runtime_fingerprint": fingerprint,
            "runtime_options": dict(options), "coverage": clean_coverage}


def _safe_evaluation(value: Any, target: str) -> Optional[dict]:
    if not isinstance(value, dict) or type(value.get("passed")) is not bool:
        return None
    if value.get("target") != target:
        return None
    model = value.get("model")
    if not isinstance(model, str) or not model or len(model) > 128:
        return None
    fingerprints = {}
    for key in ("model_fingerprint", "suite_fingerprint", "evaluator_fingerprint",
                "baseline_fingerprint", "candidate_fingerprint"):
        candidate = value.get(key)
        if not isinstance(candidate, str) or not _sha_re.fullmatch(candidate):
            return None
        fingerprints[key] = candidate
    scores = value.get("scores")
    if not isinstance(scores, dict):
        return None
    clean_scores = {}
    for arm in ("baseline", "candidate"):
        score = scores.get(arm)
        if not isinstance(score, dict):
            return None
        correct, total, ratio = (_safe_int(score.get("correct")), _safe_int(score.get("total")),
                                 _safe_ratio(score.get("ratio")))
        if correct is None or total is None or ratio is None or correct > total or (total == 0 and correct != 0):
            return None
        exact_ratio = correct / total if total else 0.0
        if not math.isclose(ratio, exact_ratio, rel_tol=0.0, abs_tol=5.001e-7):
            return None
        clean_scores[arm] = {"correct": correct, "total": total, "ratio": ratio}
    for key in ("improved_cases", "regressions", "critical_candidate_failures"):
        number = _safe_int(scores.get(key))
        if number is None:
            return None
        clean_scores[key] = number
    baseline_score, candidate_score = clean_scores["baseline"], clean_scores["candidate"]
    if baseline_score["total"] != candidate_score["total"]:
        return None
    if any(clean_scores[key] > baseline_score["total"]
           for key in ("improved_cases", "regressions", "critical_candidate_failures")):
        return None
    if value["passed"] and not (
            candidate_score["correct"] > baseline_score["correct"]
            and candidate_score["ratio"] > baseline_score["ratio"]
            and clean_scores["improved_cases"] > 0
            and clean_scores["regressions"] == 0
            and clean_scores["critical_candidate_failures"] == 0):
        return None
    failures = value.get("failures_by_reason")
    if not isinstance(failures, dict):
        return None
    clean_failures = {}
    for arm in ("baseline", "candidate"):
        counts = _safe_reason_counts(failures.get(arm))
        if counts is None:
            return None
        if value["passed"] and any(counts.get(reason, 0) for reason in (
                "execution_error", "request_timeout", "time_budget", "malformed_json", "response_schema", "case_coverage")):
            return None
        clean_failures[arm] = counts
    timing = value.get("timing_ms")
    if not isinstance(timing, dict):
        return None
    clean_timing = {}
    for key in ("baseline", "candidate", "total"):
        number = _safe_int(timing.get(key))
        if number is None:
            return None
        clean_timing[key] = number
    for key in _RUNTIME_TIMING_FIELDS:
        if key in timing:
            number = _safe_int(timing[key])
            if number is None:
                return None
            clean_timing[key] = number
    tokens = value.get("tokens")
    if not isinstance(tokens, dict):
        return None
    clean_tokens = {}
    for key in ("baseline_prompt", "baseline_completion", "candidate_prompt", "candidate_completion"):
        number = _safe_int(tokens.get(key))
        if number is None:
            return None
        clean_tokens[key] = number
    runtime = _safe_runtime(value, clean_scores)
    if runtime is None:
        return None
    return {
        "passed": value["passed"], "target": target, "model": model, **fingerprints,
        "scores": clean_scores, "failures_by_reason": clean_failures,
        "timing_ms": clean_timing, "tokens": clean_tokens, **runtime,
    }


def _failed_evaluation(code: str) -> dict:
    return {"passed": False, "error_code": code}


@router.get("/api/research-improvements")
def list_research_improvements(limit: int = Query(default=100, ge=1, le=200),
                               offset: int = Query(default=0, ge=0)):
    with storage.transaction() as con:
        total = con.execute("SELECT count(*) FROM settings WHERE key LIKE ?", (SETTING_PREFIX + "proposal:%",)).fetchone()[0]
        rows = con.execute("SELECT value FROM settings WHERE key LIKE ? ORDER BY rowid DESC LIMIT ? OFFSET ?",
                           (SETTING_PREFIX + "proposal:%", limit, offset)).fetchall()
    proposals = [_read_json(row["value"]) for row in rows]
    return {"items": [_proposal_view(item) for item in proposals if item is not None],
            "limit": limit, "offset": offset, "total": total}


@router.post("/api/research-improvements", status_code=201)
def create_research_improvement(payload: ProposalCreate):
    with storage.transaction() as con:
        con.execute("BEGIN IMMEDIATE")
        source_refs = _collect_source_refs(con, payload.cycle_id)
        if not source_refs:
            raise HTTPException(422, "The selected cycle has no stored rejection or committed lesson sources.")
        baseline, _ = _baseline_record(con, payload.target)
        candidate = _make_rules(payload.target, source_refs)
        active = _effective_active_payload(con, payload.target, baseline["file_sha256"])
        active_by_id = {item["id"]: item for item in active["rules"]}
        distinct_candidate = []
        for item in candidate:
            prior = active_by_id.get(item["id"])
            if prior is not None and prior["text"] != item["text"]:
                raise HTTPException(409, "An active guidance rule id has conflicting text.")
            if prior is None:
                distinct_candidate.append(item)
        candidate = distinct_candidate
        if not candidate:
            raise HTTPException(409, "All safe rules from these sources are already active.")
        candidate_hash = _digest(candidate)
        request_fingerprint = _digest({"cycle_id": payload.cycle_id, "target": payload.target,
                                       "source_refs": source_refs, "baseline": baseline,
                                       "candidate_hash": candidate_hash})
        rows = con.execute("SELECT value FROM settings WHERE key LIKE ?",
                           (SETTING_PREFIX + "proposal:%",)).fetchall()
        for row in rows:
            existing = _read_json(row["value"])
            if (existing is not None and existing.get("request_fingerprint") == request_fingerprint):
                return _proposal_response(existing, replayed=True)
        proposal_count = con.execute("SELECT count(*) FROM settings WHERE key LIKE ?",
                                     (SETTING_PREFIX + "proposal:%",)).fetchone()[0]
        if proposal_count >= MAX_PROPOSALS:
            raise HTTPException(409, "The bounded research improvement proposal history is full.")
        proposal_id = storage.new_id()
        now = con.execute("SELECT CURRENT_TIMESTAMP").fetchone()[0]
        proposal = {
            "id": proposal_id, "cycle_id": payload.cycle_id, "target": payload.target,
            "status": "draft", "source_refs": source_refs, "baseline": baseline,
            "candidate": candidate, "candidate_hash": candidate_hash,
            "evaluation": None, "preview_hash": None, "decision": None,
            "created_at": now, "evaluated_at": None, "decided_at": None,
            "request_fingerprint": request_fingerprint,
        }
        _save_proposal(con, proposal)
    return _proposal_response(proposal)


@router.post("/api/research-improvements/{proposal_id}/evaluate")
def evaluate_research_improvement(payload: EvaluationRequest,
                                 proposal_id: str = ApiPath(min_length=1, max_length=128)):
    if not _eval_lock.acquire(blocking=False):
        raise HTTPException(409, "A research improvement evaluation is already in progress.")
    try:
        with storage.transaction() as con:
            con.execute("BEGIN IMMEDIATE")
            proposal = _proposal(con, proposal_id)
            if proposal["status"] == "ready_for_approval":
                baseline, baseline_text = _baseline_record(con, proposal["target"])
                if baseline != proposal["baseline"]:
                    raise HTTPException(409, "The research improvement baseline changed; create a new proposal.")
                if not _validate_candidate(proposal["target"], proposal["candidate"], proposal["candidate_hash"]):
                    raise HTTPException(409, "The stored research improvement candidate is invalid.")
                try:
                    suite_now = _suite_fingerprint()
                    evaluator_now = _evaluator_fingerprint()
                except Exception as exc:
                    raise HTTPException(503, "The local evaluation fingerprint is unavailable.") from exc
                safe_ready = _safe_evaluation(proposal.get("evaluation"), proposal["target"])
                ready_candidate = _candidate_instruction(baseline_text, proposal["candidate"])
                if (safe_ready is None or safe_ready != proposal["evaluation"]
                        or safe_ready["baseline_fingerprint"] != _hash_text(baseline_text)
                        or safe_ready["candidate_fingerprint"] != _hash_text(ready_candidate)):
                    raise HTTPException(409, "The stored evaluation does not match the exact candidate and baseline.")
                if (suite_now == proposal["evaluation"].get("suite_fingerprint")
                        and evaluator_now == proposal["evaluation"].get("evaluator_fingerprint")):
                    if safe_ready.get("runtime_profile", "auto") != payload.profile:
                        raise HTTPException(409, "The pending approval belongs to a different evaluation profile.")
                    return _proposal_response(proposal, replayed=True)
                proposal["status"] = "evaluation_failed"
                failure_code = ("evaluation_suite_changed" if suite_now != proposal["evaluation"].get("suite_fingerprint")
                                else "evaluator_code_changed")
                proposal["evaluation"] = _failed_evaluation(failure_code)
                proposal["preview_hash"] = None
                _save_proposal(con, proposal)
            if proposal["status"] in {"approved", "rejected"}:
                raise HTTPException(409, "A decided research improvement cannot be evaluated again.")
            if proposal["status"] not in {"draft", "evaluation_failed"}:
                raise HTTPException(409, "Research improvement is not eligible for evaluation.")
            baseline, baseline_text = _baseline_record(con, proposal["target"])
            if baseline != proposal["baseline"]:
                raise HTTPException(409, "The research improvement baseline changed; create a new proposal.")
            if not _validate_candidate(proposal["target"], proposal["candidate"], proposal["candidate_hash"]):
                raise HTTPException(409, "The research improvement candidate hash is invalid.")
            candidate_text = _candidate_instruction(baseline_text, proposal["candidate"])
            if max(len(baseline_text), len(candidate_text)) > MAX_EVALUATION_TEXT_CHARS:
                raise HTTPException(413, "The research improvement instructions exceed the evaluator size bound.")
            prior_status = proposal["status"]

        safe_evaluation: Optional[dict]
        failure_code = "evaluation_unavailable"
        try:
            args = (baseline_text, candidate_text, proposal["target"])
            raw_evaluation = _evaluate_candidate(*args, profile=payload.profile) if payload.profile == "cpu" else _evaluate_candidate(*args)
            safe_evaluation = _safe_evaluation(raw_evaluation, proposal["target"])
            if safe_evaluation is None or safe_evaluation.get("runtime_profile", "auto") != payload.profile:
                safe_evaluation = None
                failure_code = "invalid_evaluation_result"
            elif (safe_evaluation["baseline_fingerprint"] != _hash_text(baseline_text)
                  or safe_evaluation["candidate_fingerprint"] != _hash_text(candidate_text)):
                safe_evaluation = None
                failure_code = "evaluation_fingerprint_mismatch"
            else:
                try:
                    current_suite = _suite_fingerprint()
                    current_evaluator = _evaluator_fingerprint()
                except Exception:
                    current_suite = None
                    current_evaluator = None
                if current_suite != safe_evaluation["suite_fingerprint"]:
                    safe_evaluation = None
                    failure_code = "evaluation_suite_changed"
                elif current_evaluator != safe_evaluation["evaluator_fingerprint"]:
                    safe_evaluation = None
                    failure_code = "evaluator_code_changed"
        except Exception:
            safe_evaluation = None

        with storage.transaction() as con:
            con.execute("BEGIN IMMEDIATE")
            latest = _proposal(con, proposal_id)
            if latest["status"] != prior_status or latest["candidate_hash"] != proposal["candidate_hash"]:
                raise HTTPException(409, "Research improvement changed during evaluation.")
            current_baseline, _ = _baseline_record(con, latest["target"])
            if current_baseline != latest["baseline"]:
                safe_evaluation = None
                failure_code = "baseline_changed_during_evaluation"
            if safe_evaluation is not None:
                try:
                    latest_suite = _suite_fingerprint()
                    latest_evaluator = _evaluator_fingerprint()
                except Exception:
                    latest_suite = None
                    latest_evaluator = None
                if latest_suite != safe_evaluation["suite_fingerprint"]:
                    safe_evaluation = None
                    failure_code = "evaluation_suite_changed"
                elif latest_evaluator != safe_evaluation["evaluator_fingerprint"]:
                    safe_evaluation = None
                    failure_code = "evaluator_code_changed"
            latest["evaluated_at"] = con.execute("SELECT CURRENT_TIMESTAMP").fetchone()[0]
            latest["evaluation"] = safe_evaluation if safe_evaluation is not None else _failed_evaluation(failure_code)
            if safe_evaluation is not None and safe_evaluation["passed"]:
                latest["status"] = "ready_for_approval"
                latest["preview_hash"] = _approval_hash(latest)
            else:
                latest["status"] = "evaluation_failed"
                latest["preview_hash"] = None
            _save_proposal(con, latest)
        return _proposal_response(latest)
    finally:
        _eval_lock.release()


@router.post("/api/research-improvements/{proposal_id}/decision")
def decide_research_improvement(payload: DecisionRequest,
                                proposal_id: str = ApiPath(min_length=1, max_length=128)):
    request_fingerprint = _digest({"hash": payload.hash, "decision": payload.decision})
    with storage.transaction() as con:
        con.execute("BEGIN IMMEDIATE")
        proposal = _proposal(con, proposal_id)
        if proposal["status"] in {"approved", "rejected"}:
            if (proposal.get("decision_request_fingerprint") == request_fingerprint
                    and proposal.get("decision") == payload.decision and proposal.get("preview_hash") == payload.hash):
                return _proposal_response(proposal, replayed=True)
            raise HTTPException(409, "Research improvement already has a different decision.")
        if proposal["status"] != "ready_for_approval" or not proposal.get("preview_hash"):
            raise HTTPException(409, "Only a successfully evaluated proposal can be decided.")
        if payload.hash != proposal["preview_hash"] or _approval_hash(proposal) != proposal["preview_hash"]:
            raise HTTPException(409, "The decision hash does not match this proposal and evaluation.")
        if payload.decision == "approve":
            if not _validate_candidate(proposal["target"], proposal.get("candidate"), proposal.get("candidate_hash", "")):
                raise HTTPException(409, "The stored candidate is not an allowed generated rule set.")
            verified_evaluation = _safe_evaluation(proposal.get("evaluation"), proposal["target"])
            if verified_evaluation is None or verified_evaluation != proposal["evaluation"] or not verified_evaluation["passed"]:
                raise HTTPException(409, "The stored evaluation is not a valid passing aggregate.")
            current_baseline, current_baseline_text = _baseline_record(con, proposal["target"])
            try:
                suite_fingerprint = _suite_fingerprint()
                evaluator_fingerprint = _evaluator_fingerprint()
            except Exception as exc:
                raise HTTPException(503, "The local evaluation fingerprint is unavailable for approval.") from exc
            if current_baseline != proposal["baseline"]:
                raise HTTPException(409, "The research improvement baseline changed; approval is stale.")
            if suite_fingerprint != proposal["evaluation"].get("suite_fingerprint"):
                raise HTTPException(409, "The protected evaluation suite changed; approval is stale.")
            if evaluator_fingerprint != proposal["evaluation"].get("evaluator_fingerprint"):
                raise HTTPException(409, "The evaluator code changed; approval is stale.")
            candidate_text = _candidate_instruction(current_baseline_text, proposal["candidate"])
            if (proposal["evaluation"]["baseline_fingerprint"] != _hash_text(current_baseline_text)
                    or proposal["evaluation"]["candidate_fingerprint"] != _hash_text(candidate_text)):
                raise HTTPException(409, "The evaluated candidate or baseline text has changed.")
            active = _effective_active_payload(con, proposal["target"], current_baseline["file_sha256"])
            by_id = {item.get("id"): item for item in active["rules"] if isinstance(item, dict)}
            added = []
            for item in proposal["candidate"]:
                prior = by_id.get(item["id"])
                if prior is not None:
                    if prior.get("text") != item["text"]:
                        raise HTTPException(409, "An append-only guidance rule id has conflicting text.")
                    continue
                added.append(item)
            total_chars = sum(len(item.get("text", "")) for item in active["rules"] if isinstance(item, dict))
            total_chars += sum(len(item["text"]) for item in added)
            if len(active["rules"]) + len(added) > MAX_ACTIVE_RULES or total_chars > MAX_ACTIVE_RULE_CHARS:
                raise HTTPException(409, "The active guidance bound has been reached.")
            active["rules"] = active["rules"] + added
            active["revision"] += 1
            active["promotion_id"] = proposal["id"]
            active["file_sha256"] = current_baseline["file_sha256"]
            active["rule_hash"] = _digest(active["rules"])
            proposal["active_rule_hash"] = active["rule_hash"]
            proposal["active_file_sha256"] = active["file_sha256"]
            proposal["active_revision"] = active["revision"]
            _put_setting(con, _setting_key("active", proposal["target"]), active)
            proposal["status"] = "approved"
        else:
            proposal["status"] = "rejected"
        proposal["decision"] = payload.decision
        proposal["decision_request_fingerprint"] = request_fingerprint
        proposal["decided_at"] = con.execute("SELECT CURRENT_TIMESTAMP").fetchone()[0]
        _save_proposal(con, proposal)
    return _proposal_response(proposal)


@router.get("/api/research-improvements/active")
def get_active_research_improvements():
    with storage.transaction() as con:
        items = []
        for target in TARGETS:
            _, file_hash = _file_contents(target)
            active = _effective_active_payload(con, target, file_hash)
            if active["rules"]:
                items.append({"target": target, "rules": active["rules"],
                              "revision": active["revision"], "promotion_id": active["promotion_id"]})
    return {"items": items}
