"""Build a local manuscript scaffold from a saved research checkpoint."""
from __future__ import annotations

import html
import json
import re
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from . import research_cycles, research_experiments, research_workflow, storage


router = APIRouter()

SETTING_PREFIX = "research_manuscript:draft:v1:"
MAX_DRAFT_BYTES = 1024 * 1024


class ManuscriptDraftUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    markdown: StrictStr
    expected_revision: StrictInt = Field(ge=0)
    source_revision: StrictInt = Field(ge=0)


def _draft_key(cycle_id: str) -> str:
    return SETTING_PREFIX + cycle_id


def _load_draft(con, cycle_id: str) -> dict | None:
    row = con.execute("SELECT value FROM settings WHERE key=?", (_draft_key(cycle_id),)).fetchone()
    if row is None:
        return None
    try:
        value = json.loads(row["value"])
    except (TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(503, "The manuscript draft is unreadable.") from exc
    if (not isinstance(value, dict) or value.get("version") != 1 or
            not isinstance(value.get("markdown"), str) or
            type(value.get("revision")) is not int or value["revision"] < 1 or
            type(value.get("source_revision")) is not int or value["source_revision"] < 0 or
            not isinstance(value.get("updated_at"), str)):
        raise HTTPException(503, "The manuscript draft is invalid.")
    return {key: value[key] for key in ("markdown", "revision", "source_revision", "updated_at")}


def _draft_response(draft: dict | None) -> dict:
    return {"draft": draft}


def _text(value: str) -> str:
    """Keep stored prose on one line and prevent it from becoming Markdown markup."""
    escaped = html.escape(" ".join(value.split()), quote=False)
    return re.sub(r"([\\`*_\[\]#!|~])", r"\\\1", escaped)


def _references(con, citations: list) -> list[str]:
    references = []
    for citation in citations:
        paper = con.execute(
            "SELECT papers.title, papers.authors, papers.year, papers.doi, files.sha256 "
            "FROM papers JOIN files ON papers.file_id=files.id WHERE papers.id=? AND papers.deleted_at IS NULL",
            (citation["paper_id"],),
        ).fetchone()
        evidence_id = _text(citation["id"])
        page = citation["matched_page"]
        if paper is None or paper["sha256"] != citation["source_sha256"]:
            references.append(f"- Evidence {evidence_id}, recorded page {page}. The recorded PDF needs to be checked again.")
            continue
        saved_authors = json.loads(paper["authors"])
        authors = ", ".join(_text(author) for author in saved_authors if isinstance(author, str)) if isinstance(saved_authors, list) else ""
        year = str(paper["year"]) if isinstance(paper["year"], int) else ""
        details = ". ".join(part for part in (authors, year, _text(paper["title"])) if part)
        doi = f" DOI {_text(paper['doi'])}." if paper["doi"] else ""
        references.append(f"- Evidence {evidence_id}. {details}. Physical PDF page {page}.{doi}")
    return references


@router.get("/api/research-cycles/{cycle_id}/manuscript")
def manuscript_preview(cycle_id: str = Path(min_length=1, max_length=128)):
    with storage.transaction() as con:
        con.execute("BEGIN")
        cycle = research_workflow._cycle(con, cycle_id)
        state = research_workflow._latest_state(con, cycle_id)
        artifacts = state["artifacts"] if state else {}
        report = artifacts.get("report")
        if not report:
            raise HTTPException(409, "연구 보고서를 저장한 뒤 원고 초안을 만들 수 있습니다.")
        plan_ref = artifacts.get("experiment_plan") or {}
        row = research_cycles.experiment_plan_row(con, cycle_id)
        if (not row or not row["locked"] or row["plan_hash"] != plan_ref.get("plan_hash") or
                research_experiments._sha256(row["plan_json"].encode("utf-8")) != row["plan_hash"]):
            raise HTTPException(409, "저장된 실험 계획을 확인할 수 없습니다.")
        plan = json.loads(row["plan_json"])
        report_run = report.get("run")
        run = (research_experiments.reportable_run(con, cycle_id, row["plan_hash"], report_run["run_id"])
               if report_run else None)
        if report_run and run is None:
            raise HTTPException(409, "보고서가 참조한 실험을 다시 확인해야 합니다.")
        comparison = report.get("comparison")
        if comparison:
            iterations = artifacts.get("experiment_iterations") or []
            prior = iterations[-1] if iterations else {}
            earlier = research_experiments.reportable_run(con, cycle_id, prior.get("plan_hash", ""), prior.get("run_id", ""))
            if not earlier or not run or research_workflow._compare_runs(earlier, run) != comparison:
                raise HTTPException(409, "이전 실험과의 비교를 다시 확인해야 합니다.")
        reproduction = state.get("track") == "reproduction"
        repeat = None
        if reproduction:
            repeat_ref = report.get("repeat_run")
            repeat_id = repeat_ref.get("run_id") if isinstance(repeat_ref, dict) else None
            repeat = (research_experiments.reportable_run(con, cycle_id, row["plan_hash"], repeat_id)
                      if isinstance(repeat_id, str) else None)
            if not research_workflow._reproduction_pair_matches(run, repeat):
                raise HTTPException(409, "보고서의 두 재현 실행을 다시 확인해야 합니다.")
        hypothesis = next((item for item in artifacts.get("hypotheses", [])
                           if item["hypothesis_id"] == state.get("verified_hypothesis_id")), None)
        cited = set(hypothesis["evidence_ids"]) if hypothesis else set()
        references = _references(con, [item for item in artifacts.get("citations", []) if item["id"] in cited])

    method = f"Planned comparison. {_text(plan['baseline'])}\n\nPlanned data. {_text(plan['data'])}"
    result = "No experimental run was recorded.\n\n[Complete after recording experimental results.]"
    if run:
        protocol = run.get("method_protocol")
        if isinstance(protocol, dict):
            split = protocol.get("split") if isinstance(protocol.get("split"), dict) else {}
            per_seed = split.get("per_seed") if isinstance(split.get("per_seed"), list) else []
            method_info = protocol.get("method") if isinstance(protocol.get("method"), dict) else {}
            if protocol.get("kind") == "cpu_train_mean_v1":
                method = "The locked CPU method predicts the mean of the training subset and evaluates test RMSE."
            else:
                method = "The locked CPU container method is identified by its code hash and image digest."
            method += ("\n\nFor each fixed seed, Python shuffled zero-based row indices with its seeded random generator. "
                       f"The first {per_seed[0]['train_count']} shuffled rows were used for training and the remaining "
                       f"{per_seed[0]['test_count']} for testing. The cutoff is max(1, min(n - 1, int(0.8 * n))).") if per_seed else ""
            method += f"\n\nExecution protocol SHA-256 {_text(protocol['execution_sha256'])}."
            if method_info.get("baseline") == "train_mean":
                method += f" Trusted baseline code SHA-256 {_text(method_info['code_sha256'])}."
            elif isinstance(method_info.get("code_sha256"), str):
                method += (f" Container code SHA-256 {_text(method_info['code_sha256'])}; "
                           f"image digest {_text(method_info['image_digest'])}.")
            if per_seed:
                method += ("\n\n| Seed | Training row indices | Test row indices | Seed input SHA-256 |\n"
                           "| --- | --- | --- | --- |\n")
                method += "\n".join(
                    f"| {item['seed']} | {', '.join(map(str, item['train_indices']))} | "
                    f"{', '.join(map(str, item['test_indices']))} | {_text(item['data_sha256'])} |"
                    for item in per_seed
                )
        if run["status"] == "completed":
            metric = run["evaluation"]["metric"]
            value = run["metrics"][metric]
            threshold = run["evaluation"]["threshold"]
            outcome = "met" if run["evaluation"]["outcome"] == "within_threshold" else "exceeded"
            seeds = len(run["seed_results"])
            seed_label = "seed" if seeds == 1 else "seeds"
            metric_label = "test RMSE" if metric == "test_rmse" else _text(metric)
            result = (f"The recorded mean {metric_label} was {value} across {seeds} {seed_label}. "
                      f"This {outcome} the prespecified threshold of {threshold}.")
            if run["evaluation"].get("direction"):
                result += (" The container reported the metric. Its evaluation implementation and data "
                           "separation require independent review.")
                result += "\n\n| Seed | Reported metric |\n| --- | --- |\n"
                result += "\n".join(f"| {item['seed']} | {item['metric_value']} |"
                                    for item in run["seed_results"])
        else:
            label = "test RMSE" if run["evaluation"]["metric"] == "test_rmse" else "numeric result"
            result = f"The recorded run was {run['status']}. A {label} is unavailable."
        result += f"\n\nExperiment run {_text(run['run_id'])}."
    if repeat:
        method += "\n\nTwo separate attempts used the same locked plan and execution protocol."
        result += f" Repeat run {_text(repeat['run_id'])}.\n\n"
        result += "| Seed | First test RMSE | Repeat test RMSE | Seed input SHA-256 |\n| --- | --- | --- | --- |\n"
        result += "\n".join(
            f"| {first['seed']} | {first['test_rmse']} | {second['test_rmse']} | {_text(first['data_sha256'])} |"
            for first, second in zip(run["seed_results"], repeat["seed_results"])
        )

    if comparison:
        result += f"\n\nPrior experiment {_text(comparison['previous_run_id'])}. "
        if comparison["status"] == "comparable":
            metric_label = "test RMSE" if comparison["metric"] == "test_rmse" else _text(comparison["metric"])
            result += f"The change in mean {metric_label} (current minus prior) was {comparison['delta']}."
        elif comparison["status"] == "conditions_changed":
            result += "The input data or seed conditions changed between these experiments."
        else:
            result += "At least one experiment has no completed measurement."

    sections = [
        f"# {_text(cycle['topic'])}",
        "Working draft. Complete the marked sections and verify each claim against its source.",
        "## Abstract\n\n[Summarize the question, method, and verified result after reviewing the draft.]",
        f"## Introduction\n\nThe research hypothesis was reviewed as follows. {_text(plan['hypothesis'])}",
        "## Related Work\n\n[Explain what each verified source supports and how the closest study differs.]",
        f"## Method\n\n{method}",
        f"## Results\n\n{result}",
        "## Limitations\n\n[Document study limitations, uncertainty, and any missing comparisons.]",
        "## Research Notes\n\nThe saved report recorded the following summary. Review it before using it as manuscript prose."
        f"\n\n{_text(report['summary'])}",
        "## References and Page Evidence\n\n" + ("\n".join(references) if references else "[Verify and insert source references.]"),
    ]
    return {"cycle_id": cycle_id, "revision": state["revision"], "markdown": "\n\n".join(sections) + "\n"}


@router.get("/api/research-cycles/{cycle_id}/manuscript/draft")
def get_manuscript_draft(cycle_id: str = Path(min_length=1, max_length=128)):
    with storage.transaction() as con:
        research_workflow._cycle(con, cycle_id)
        return _draft_response(_load_draft(con, cycle_id))


@router.put("/api/research-cycles/{cycle_id}/manuscript/draft")
def put_manuscript_draft(payload: ManuscriptDraftUpdate, cycle_id: str = Path(min_length=1, max_length=128)):
    if len(payload.markdown.encode("utf-8")) > MAX_DRAFT_BYTES:
        raise HTTPException(413, "The manuscript draft exceeds the 1 MiB storage limit.")

    with storage.transaction() as con:
        # Serialize the read/compare/write so simultaneous tabs cannot both
        # accept the same expected revision.
        con.execute("BEGIN IMMEDIATE")
        research_workflow._cycle(con, cycle_id)
        current = _load_draft(con, cycle_id)
        current_revision = current["revision"] if current else 0
        if payload.expected_revision != current_revision:
            raise HTTPException(409, detail={
                "message": "The manuscript draft changed in another tab. Review both copies before replacing the saved draft.",
                "current_draft": current,
            })
        saved = {
            "version": 1,
            "markdown": payload.markdown,
            "revision": current_revision + 1,
            "source_revision": payload.source_revision,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        encoded = json.dumps(saved, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        con.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (_draft_key(cycle_id), encoded),
        )
        return _draft_response({key: saved[key] for key in ("markdown", "revision", "source_revision", "updated_at")})
