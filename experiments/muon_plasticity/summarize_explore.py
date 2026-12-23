"""Table for the exploratory follow-up (explore.py) and the AdamW decay check. Decides nothing."""
import json
from pathlib import Path

import numpy as np

RESULTS = Path(__file__).parent / "results"


def rows(path, key):
    cfg, saved = json.loads(path.with_suffix(".json").read_text()), np.load(path.with_suffix(".npz"))
    online, groups = 100 * saved["online"], {}
    for i, rep in enumerate(cfg["replicas"]):
        groups.setdefault((rep["lr"], rep[key]), []).append(i)
    for (lr, value), index in groups.items():
        kept, fresh = online[:, index[::2]], online[:, index[1::2]]
        gap = (fresh - kept)[-20:].mean(0)
        yield {"arm": path.stem, "lr": lr, key: value, "first60": kept[:60].mean(), "late": kept[-20:].mean(),
               "fresh": fresh[-20:].mean(), "gap": gap.mean(), "gap_min": gap.min(), "gap_max": gap.max(),
               "dead": saved["dead"][-1, index[::2]].mean(), "erank": saved["erank"][-1, index[::2]].mean(),
               "norm": saved["norm"][-1, index[::2]].mean()}


if __name__ == "__main__":
    table = [r for name in ("adamw", "muon", "normsgd") if (RESULTS / "explore" / f"{name}.json").exists()
             for r in rows(RESULTS / "explore" / name, "shrink")]
    table += [r for name in ("decay-adamw", "decay-adamw99") for r in rows(RESULTS / "main" / name, "factor")]
    table = [{k: round(float(v), 5 if k in ("lr", "shrink") else 2) if not isinstance(v, str) else v for k, v in r.items()}
             for r in table]
    (RESULTS / "explore" / "summary.json").write_text(json.dumps(table, indent=1))
    for r in table:
        print(r)
