"""Derive the next step from saved workflow and experiment state."""
from itertools import combinations

from fastapi import HTTPException


FILTERS = {
    "mine": {"approval", "review", "resume", "workflow_unavailable"},
    "experiment": {"experiment", "experiment_auto", "experiment_unavailable"},
    "agent": {"agent", "experiment_auto"},
}


def _experiment_step(con, cycle, state):
    from . import research_cycles, research_experiments, research_workflow

    plan_ref = state["artifacts"].get("experiment_plan")
    if plan_ref is not None and not isinstance(plan_ref, dict):
        return "experiment_unavailable", "user"
    plan_hash = plan_ref.get("plan_hash") if plan_ref else None
    if not plan_hash:
        return "agent", "agent"
    plan = research_cycles.experiment_plan_row(con, cycle["id"])
    if plan is None or plan["plan_hash"] != plan_hash:
        return "experiment_unavailable", "user"
    preview, reason = research_experiments._current_preview(cycle, plan)
    if reason == "execution_spec_missing":
        return "agent", "agent"
    try:
        ledger = research_experiments._load_ledger(con, cycle["id"])
        runs = [run for run in ledger["runs"]
                if run.get("plan_id") == plan["id"] and run.get("plan_hash") == plan_hash]
        active_ids = research_experiments._active_run_ids.copy()
        if any(run.get("status") == "running" and run.get("id") in active_ids for run in runs):
            return "experiment_running", "system"
        receipts = [research_experiments.reportable_run(con, cycle["id"], plan_hash, run["id"])
                    for run in reversed(runs) if isinstance(run.get("id"), str)]
    except HTTPException:
        return "experiment_unavailable", "user"
    if state.get("track") == "reproduction":
        completed = [run for run in receipts if run and run.get("status") == "completed"]
        can_report = any(research_workflow._reproduction_pair_matches(first, repeat)
                         for first, repeat in combinations(completed, 2))
    else:
        can_report = any(receipts)
    if can_report:
        return "agent", "agent"
    if preview is None or len(runs) >= research_experiments.MAX_RUNS_PER_PLAN:
        return "experiment_unavailable", "user"
    from . import research_automation
    return ("experiment_auto", "agent") if research_automation._enabled(con, cycle["id"]) else ("experiment", "user")


def describe(con, cycle, state):
    """Return only status metadata. Local decisions and evidence stay at their original endpoints."""
    if state is None:
        kind = "done" if cycle["status"] in {"completed", "cancelled"} else "manual"
        return {"kind": kind, "actor": "none"}
    phase, stage = state.get("phase"), state.get("stage")
    if not isinstance(phase, str) or not isinstance(stage, str):
        return {"kind": "workflow_unavailable", "actor": "user"}
    actions = {
        "awaiting_approval": ("approval", "user"),
        "needs_review": ("review", "user"),
        "paused": ("resume", "user"),
        "completed": ("done", "none"),
        "cancelled": ("done", "none"),
    }
    if phase == "ready" and stage == "report":
        if not isinstance(state.get("artifacts"), dict):
            return {"kind": "workflow_unavailable", "actor": "user"}
        kind, actor = _experiment_step(con, cycle, state)
    else:
        kind, actor = actions.get(phase, ("agent", "agent"))
    return {"kind": kind, "actor": actor, "stage": stage}
