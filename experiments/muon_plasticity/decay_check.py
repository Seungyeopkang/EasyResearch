"""Non-deciding check suggested by the second verifier: would AdamW, tuned over 60 tasks, have needed
stronger decay for 200? Reruns both AdamW arms at 3x and 10x their tuned per-step shrink, seeds 0-9."""
import argparse
import json
from pathlib import Path

import train
import tune

HERE = Path(__file__).parent

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", required=True)
    args = parser.parse_args()
    chosen = json.loads((HERE / "results" / "tune" / "chosen.json").read_text())
    data = train.load_cifar(args.data)
    for opt in ("adamw", "adamw99"):
        best, path = chosen[opt]["refined"], HERE / "results" / "main" / f"decay-{opt}"
        if path.with_suffix(".json").exists():
            continue
        cfg = {**tune.BASE, **tune.SETUPS["random_label"], "task": "random_label", "opt": opt, "tasks": 200,
               "replicas": [{"seed": s, "lr": best["lr"], "wd": k * best["shrink"] / best["lr"], "fresh": f, "factor": k}
                            for k in (3, 10) for s in range(10) for f in (False, True)]}
        train.save(path, cfg, *train.run(cfg, data))
