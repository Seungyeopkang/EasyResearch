"""Pre-specified decision rules for the confirmatory run. Written before the run was started.

gap = online accuracy of the per-task re-initialized replica - continual replica (percentage points,
same arm, seed and task), averaged over the last 20 tasks.
"""
import json
import sys
from pathlib import Path

import numpy as np

from refine import ARMS

HERE = Path(__file__).parent
LATE, THRESHOLD, MIN_AGREE, MIN_BASELINE_GAP = 20, 10.0, 8, 5.0


def interval(x, draws=10_000):
    rng = np.random.default_rng(0)
    means = x[rng.integers(0, len(x), (draws, len(x)))].mean(1)
    return [round(float(v), 2) for v in np.percentile(means, [2.5, 97.5])]


def compare(other, muon):
    diff = other - muon
    low, high = interval(diff)
    return {"mean_pp": round(float(diff.mean()), 2), "ci95": [low, high], "seeds_favoring_muon": int((diff > 0).sum()),
            "pass": bool(diff.mean() >= THRESHOLD and low > 0 and (diff > 0).sum() >= MIN_AGREE)}


def main(folder):
    arms = {}
    for opt in ARMS:
        saved = np.load(HERE / "results" / folder / f"{opt}.npz")
        online = 100 * saved["online"]
        # NaN weights still yield an argmax, so divergence is read from the weights and the loss.
        diverged = ~(np.isfinite(saved["norm"]) & np.isfinite(saved["loss"])).all(0)
        kept, fresh = online[:, ::2], online[:, 1::2]
        arms[opt] = {"gap": (fresh - kept)[-LATE:].mean(0), "late": kept[-LATE:].mean(0), "fresh": fresh[-LATE:].mean(0),
                     "first": kept[0],
                     "kept_over_fresh_pct": 100 * (kept[-LATE:].mean(0) / fresh[-LATE:].mean(0)),
                     "to90_fresh": saved["to90"][-LATE:, 1::2].mean(0), "to90_kept": saved["to90"][-LATE:, ::2].mean(0),
                     "loss_kept": saved["loss"][-LATE:, ::2].mean(0), "head_only": 100 * saved["head"][:, ::2].mean(0), "diverged": diverged.astype(float)}
    baseline = min(("adamw", "adamw99"), key=lambda o: arms[o]["gap"].mean())
    primary = compare(arms[baseline]["gap"], arms["muon"]["gap"])
    mechanism = compare(arms["normsgd"]["gap"], arms["muon"]["gap"])
    guard = bool(arms["muon"]["late"].mean() > max(arms["adamw"]["late"].mean(), arms["adamw99"]["late"].mean()))
    if arms[baseline]["gap"].mean() < MIN_BASELINE_GAP:
        verdict = "inconclusive"
    elif arms["muon"]["diverged"].any() or not (primary["pass"] and guard):
        verdict = "refuted" if not arms["muon"]["diverged"].any() else "not_supported_divergence"
    else:
        verdict = "supported_with_orthogonalization" if mechanism["pass"] else "supported_without_mechanism"
    # Interpretation rules of the locked plan; they qualify the report and never change the verdict.
    slowdown = {o: float((a["to90_kept"] - a["to90_fresh"]).mean()) for o, a in arms.items()}
    notes = {"epochs_to_90_slowdown": {o: round(v, 2) for o, v in slowdown.items()},
             "possible_ceiling_artifact": bool(slowdown["muon"] >= slowdown[baseline]),
             "head_relearnable": {o: bool(a["head_only"].mean() >= a["fresh"].mean() - 5) for o, a in arms.items()}}
    result = {"notes": notes, "verdict": verdict, "best_adamw_variant": baseline, "primary": primary, "mechanism": mechanism,
              "guard_late_accuracy": guard,
              "arms": {o: {k: {"mean": round(float(v.mean()), 2), "ci95": interval(v)} for k, v in a.items()}
                       for o, a in arms.items()}}
    (HERE / "results" / folder / "decision.json").write_text(json.dumps(result, indent=1))
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "main")
