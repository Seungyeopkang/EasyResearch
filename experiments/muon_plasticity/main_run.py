"""Confirmatory run: 200 random-label tasks, seeds 0-9, tuned settings from results/tune/chosen.json.

--replication repeats it on seeds 1000-1009. Seeds 0-9 appeared in a 4-task smoke test of the code with
untuned settings before the plan was written, so the second set is the one no run has ever touched.
"""
import argparse
import json
from pathlib import Path

import train
import tune
from refine import ARMS

HERE = Path(__file__).parent


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", required=True)
    parser.add_argument("--tasks", type=int, default=200)
    parser.add_argument("--replication", action="store_true")
    args = parser.parse_args()
    folder, first = ("replication", 1000) if args.replication else ("main", 0)
    chosen = json.loads((HERE / "results" / "tune" / "chosen.json").read_text())
    assert set(chosen) == set(ARMS), "tuning is not finished"
    data = train.load_cifar(args.data)
    for opt in ARMS:
        path = HERE / "results" / folder / opt
        if path.with_suffix(".json").exists():
            continue
        best = chosen[opt]["refined"]
        cfg = {**tune.BASE, **tune.SETUPS["random_label"], "task": "random_label", "opt": opt, "tasks": args.tasks,
               "head_from": args.tasks - 20, "spectra_every": 10,
               "replicas": [{"seed": s, "lr": best["lr"], "wd": best["shrink"] / best["lr"], "fresh": f}
                            for s in range(first, first + 10) for f in (False, True)]}
        train.save(path, cfg, *train.run(cfg, data))


if __name__ == "__main__":
    main()
