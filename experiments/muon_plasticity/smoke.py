"""Exercise the full record path on seeds that are used nowhere else (800, 801)."""
import sys
import numpy as np
import train, tune
data = train.load_cifar(sys.argv[1])
for opt in ("adamw", "muon"):
    cfg = {**tune.BASE, "task": "random_label", "opt": opt, "tasks": 3, "examples": 1280, "epochs": 10, "head_from": 1,
           "spectra_every": 1, "replicas": [{"seed": s, "lr": 3e-4 if opt == "adamw" else 0.03, "wd": 0.0, "fresh": f}
                                              for s in (800, 801) for f in (False, True)]}
    m, sec = train.run(cfg, data, progress=False)
    print(opt, round(sec), {k: v.shape for k, v in m.items()})
    for k in ("online", "head", "to90", "loss"): print(k, m[k].round(3).tolist())
