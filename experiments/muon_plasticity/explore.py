"""Exploratory follow-up, written AFTER both verdicts were known. It cannot change them.

Question 1: did Muon collapse because of the strong shrink that 60-task tuning selected? Same lr, smaller shrink.
Question 2: was the no-orthogonalization ablation under-tuned? Its coarse runs kept more accuracy at shrink 1e-3.
Seeds 2000-2003 were not used by any earlier run.
"""
import argparse
import json
from pathlib import Path

import train
import tune

HERE = Path(__file__).parent
SETTINGS = {"adamw": [(4.2e-4, 3e-3)],
            "muon": [(0.03, 0.0), (0.03, 1e-4), (0.03, 1e-3), (0.03, 3e-3)],
            "normsgd": [(0.001, 1e-3), (0.003, 1e-3)]}

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", required=True)
    args = parser.parse_args()
    data = train.load_cifar(args.data)
    for opt, settings in SETTINGS.items():
        path = HERE / "results" / "explore" / opt
        if path.with_suffix(".json").exists():
            continue
        cfg = {**tune.BASE, **tune.SETUPS["random_label"], "task": "random_label", "opt": opt, "tasks": 200,
               "replicas": [{"seed": s, "lr": lr, "wd": shrink / lr, "shrink": shrink, "fresh": f}
                            for lr, shrink in settings for s in range(2000, 2004) for f in (False, True)]}
        train.save(path, cfg, *train.run(cfg, data))
