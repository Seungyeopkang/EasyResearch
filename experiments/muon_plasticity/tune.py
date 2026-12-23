"""Equal-budget tuning: 5 learning rates x 4 per-step decay rates x 2 seeds for every optimizer.

Tuning seeds (900, 901) are never used in the main runs. The per-step shrink factor (lr * wd) is the
grid axis, so weight decay has the same meaning for all three optimizers.
Selection score: mean over all tasks of online accuracy (random_label) or test accuracy (permuted).
"""
import argparse
import itertools
import json
from pathlib import Path

import numpy as np

import train

LRS = {"adamw": (1e-4, 3e-4, 1e-3, 3e-3, 1e-2), "muon": (1e-3, 3e-3, 1e-2, 3e-2, 1e-1),
       "normsgd": (1e-3, 3e-3, 1e-2, 3e-2, 1e-1)}
SHRINK = (0.0, 1e-5, 1e-4, 1e-3)
SEEDS = (900, 901)
SETUPS = {"random_label": {"tasks": 30, "examples": 1280, "epochs": 40},
          "permuted": {"tasks": 100, "examples": 12800, "epochs": 1}}
SCORE = {"random_label": "online", "permuted": "final"}
BASE = {"width": 256, "depth": 3, "aux_lr": 1e-3, "batch": 128}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", required=True)
    parser.add_argument("--out", default=str(Path(__file__).parent / "results" / "tune"))
    args = parser.parse_args()
    data = train.load_cifar(args.data)
    for task, opt in itertools.product(SETUPS, LRS):
        path = Path(args.out) / f"{task}-{opt}"
        if path.with_suffix(".json").exists():
            continue
        grid = list(itertools.product(LRS[opt], SHRINK, SEEDS))
        cfg = {**BASE, **SETUPS[task], "task": task, "opt": opt,
               "replicas": [{"seed": s, "lr": lr, "wd": d / lr, "fresh": False} for lr, d, s in grid]}
        metrics, seconds = train.run(cfg, data, progress=False)
        train.save(path, cfg, metrics, seconds)
        score = np.nan_to_num(metrics[SCORE[task]]).mean(0).reshape(len(LRS[opt]), len(SHRINK), len(SEEDS)).mean(2)
        i, j = np.unravel_index(score.argmax(), score.shape)
        print(f"{task} {opt} {seconds:.0f}s best lr={LRS[opt][i]} shrink={SHRINK[j]} score={score[i, j]:.4f}")
        print(score.round(3), flush=True)
        best_path = Path(args.out) / "best.json"
        best = json.loads(best_path.read_text()) if best_path.exists() else {}
        best[f"{task}/{opt}"] = {"lr": LRS[opt][i], "shrink": SHRINK[j], "score": float(score[i, j]),
                                 "lr_no_decay": LRS[opt][int(score[:, 0].argmax())]}
        best_path.write_text(json.dumps(best, indent=1))


if __name__ == "__main__":
    main()
