"""Build a local manuscript scaffold from a saved research checkpoint."""

import html
import json
import re

from fastapi import APIRouter, HTTPException, Path

from . import research_experiments, research_workflow, storage


router = APIRouter()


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
        row = con.execute("SELECT plan_json, plan_hash, locked FROM experiment_plans WHERE cycle_id=?",
                          (cycle_id,)).fetchone()
        if (not row or not row["locked"] or row["plan_hash"] != plan_ref.get("plan_hash") or
                research_experiments._sha256(row["plan_json"].encode("utf-8")) != row["plan_hash"]):
            raise HTTPException(409, "저장된 실험 계획을 확인할 수 없습니다.")
        plan = json.loads(row["plan_json"])
        report_run = report.get("run")
        run = (research_experiments.reportable_run(con, cycle_id, row["plan_hash"], report_run["run_id"])
               if report_run else None)
        if report_run and run is None:
            raise HTTPException(409, "보고서가 참조한 실험을 다시 확인해야 합니다.")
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
        if run["status"] == "completed":
            rmse = run["metrics"]["test_rmse"]
            threshold = run["evaluation"]["threshold"]
            outcome = "met" if run["evaluation"]["outcome"] == "within_threshold" else "exceeded"
            seeds = len(run["seed_results"])
            seed_label = "seed" if seeds == 1 else "seeds"
            result = (f"The recorded mean test RMSE was {rmse} across {seeds} {seed_label}. "
                      f"This {outcome} the prespecified threshold of {threshold}.")
        else:
            result = f"The recorded run was {run['status']}. A test RMSE is unavailable."
        result += f"\n\nExperiment run {_text(run['run_id'])}."
    if repeat:
        execution = plan["execution"]
        train_count, test_count = research_experiments._split_counts(execution["values"], execution["seeds"][0])
        method += ("\n\nFor each fixed seed, Python shuffled zero-based row indices with "
                   f"its seeded random generator. The first {train_count} shuffled rows were used for training "
                   f"and the remaining {test_count} for testing. Two separate attempts used the same locked plan.")
        result += f" Repeat run {_text(repeat['run_id'])}.\n\n"
        result += "| Seed | First test RMSE | Repeat test RMSE |\n| --- | --- | --- |\n"
        result += "\n".join(
            f"| {first['seed']} | {first['test_rmse']} | {second['test_rmse']} |"
            for first, second in zip(run["seed_results"], repeat["seed_results"])
        )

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
