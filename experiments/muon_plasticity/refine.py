"""Later tuning stages, and the coarse stage for the late-added adamw99 arm (random_label only).

Every arm gets the same budget: the coarse 5x4x2 grid, a 5x4x2 grid around its coarse best, and a third
5x4x2 grid around the best of the second, because several optima sat on the edge of the second grid.
The last two use 60 tasks; the winner is the best setting in either of them by mean online accuracy
over all 60 tasks. Seeds 900/901 are never used again.
"""
import argparse
import itertools
import json
from pathlib import Path

import numpy as np

import train
import tune

ARMS = ("adamw", "adamw99", "muon", "normsgd")
LR_FACTORS = (0.5, 0.7, 1.0, 1.4, 2.0)
SHRINK_FACTORS = (0.3, 1.0, 3.0, 10.0)


def sweep(path, cfg, grid, data):
    if not path.with_suffix(".json").exists():
        cfg = {**cfg, "replicas": [{"seed": s, "lr": lr, "wd": d / lr, "fresh": False} for lr, d, s in grid]}
        train.save(path, cfg, *train.run(cfg, data, progress=False))
    score = np.nan_to_num(np.load(path.with_suffix(".npz"))["online"]).mean(0).reshape(-1, len(tune.SEEDS)).mean(1)
    best = int(score.argmax())
    lr, shrink, _ = grid[best * len(tune.SEEDS)]
    return {"lr": lr, "shrink": shrink, "score": float(score[best])}, score


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", required=True)
    args = parser.parse_args()
    data = train.load_cifar(args.data)
    out = Path(__file__).parent / "results" / "tune"
    chosen = {}
    for opt in ARMS:
        base = {**tune.BASE, **tune.SETUPS["random_label"], "task": "random_label", "opt": opt}
        lrs = tune.LRS["adamw" if opt == "adamw99" else opt]
        coarse, _ = sweep(out / f"random_label-{opt}", base, list(itertools.product(lrs, tune.SHRINK, tune.SEEDS)), data)
        center = max(coarse["shrink"], 1e-5)
        grid = list(itertools.product([coarse["lr"] * f for f in LR_FACTORS], [center * f for f in SHRINK_FACTORS],
                                      tune.SEEDS))
        fine, score = sweep(out / f"refine-{opt}", {**base, "tasks": 60}, grid, data)
        print(opt, coarse, fine)
        print(score.reshape(5, 4).round(3), flush=True)
        grid = list(itertools.product([fine["lr"] * f for f in LR_FACTORS], [fine["shrink"] * f for f in SHRINK_FACTORS],
                                      tune.SEEDS))
        third, score = sweep(out / f"third-{opt}", {**base, "tasks": 60}, grid, data)
        chosen[opt] = {"coarse": coarse, "second": fine, "third": third,
                       "refined": max(fine, third, key=lambda r: r["score"])}
        print(opt, "third", third)
        print(score.reshape(5, 4).round(3), flush=True)
        (out / "chosen.json").write_text(json.dumps(chosen, indent=1))


if __name__ == "__main__":
    main()
