import argparse, json, math, sys, time, platform, statistics
import torch
import torch.nn as nn
import torch.nn.functional as F


def emit(o):
    print(json.dumps(o), flush=True)


# ---------------- frozen constants ----------------
TRAIN_LO, TRAIN_HI = 2, 16
V, SEP = 17, 16
L = 512                       # position-id range
GATE_LENS = [8, 16]
GATE_THR = 0.95
EXPLORE_SEEDS = [0, 1, 2]
EXPLORE_LENS = [4, 20, 24, 32, 48]
PRIMARY_EXPLORE = [20, 24]
CAND, BASES = "cpl_rand", ["abs_sin", "rand_sin"]
MARGIN, FLOOR, EFFECT = 0.15, 0.50, 0.10
CONDS = {  # name: (coupled, randomized)
    "abs_sin": (False, False),
    "rand_sin": (False, True),
    "cpl_abs": (True, False),
    "cpl_rand": (True, True),
}
D, H, NL, LR = 128, 4, 2, 1e-3


def make_batch(n, B, g, dev):
    x = torch.randint(0, 16, (B, n), generator=g, device=dev)
    sep = torch.full((B, 1), SEP, device=dev, dtype=torch.long)
    seq = torch.cat([x, sep, x.flip(1)], 1)
    return seq[:, :-1], seq[:, 1:]          # both length 2n; supervised: [:, n:]


def make_ids(n, B, coupled, randomized, pg, dev):
    T = 2 * n
    if coupled:
        if randomized:
            s = torch.rand(B, L, generator=pg, device=dev).argsort(1)[:, :n].sort(1).values
        else:
            s = torch.arange(n, device=dev)[None].expand(B, n)
        t = torch.arange(T, device=dev)
        j = torch.where(t >= n, t - n, n - 1 - t)   # input x[i] -> n-1-i ; query at n+j -> j
        return s[:, j]
    if randomized:
        return torch.rand(B, L, generator=pg, device=dev).argsort(1)[:, :T].sort(1).values
    return torch.arange(T, device=dev)[None].expand(B, T)


class Block(nn.Module):
    def __init__(s, d, h):
        super().__init__()
        s.h = h
        s.ln1 = nn.LayerNorm(d); s.ln2 = nn.LayerNorm(d)
        s.qkv = nn.Linear(d, 3 * d); s.proj = nn.Linear(d, d)
        s.mlp = nn.Sequential(nn.Linear(d, 4 * d), nn.GELU(), nn.Linear(4 * d, d))

    def forward(s, x):
        B, T, d = x.shape
        q, k, v = s.qkv(s.ln1(x)).view(B, T, 3, s.h, d // s.h).permute(2, 0, 3, 1, 4)
        o = F.scaled_dot_product_attention(q, k, v, is_causal=True)
        x = x + s.proj(o.transpose(1, 2).reshape(B, T, d))
        return x + s.mlp(s.ln2(x))


class LM(nn.Module):
    def __init__(s):
        super().__init__()
        s.tok = nn.Embedding(V, D)
        s.seg = nn.Embedding(2, D)
        p = torch.arange(L).float()[:, None]
        f = torch.exp(-math.log(10000.0) * torch.arange(0, D, 2).float() / D)[None]
        t = torch.zeros(L, D)
        t[:, 0::2] = torch.sin(p * f); t[:, 1::2] = torch.cos(p * f)
        s.register_buffer("tab", t)
        s.blocks = nn.ModuleList([Block(D, H) for _ in range(NL)])
        s.lnf = nn.LayerNorm(D); s.head = nn.Linear(D, V)

    def forward(s, inp, ids, seg):
        x = s.tok(inp) + s.seg(seg)[None] + s.tab[ids]
        for b in s.blocks:
            x = b(x)
        return s.head(s.lnf(x))


def train_step(model, opt, n, bs, coupled, rnd, dg, pg, dev, lr):
    for pgp in opt.param_groups:
        pgp["lr"] = lr
    inp, tgt = make_batch(n, bs, dg, dev)
    ids = make_ids(n, bs, coupled, rnd, pg, dev)
    seg = (torch.arange(2 * n, device=dev) >= n).long()
    logits = model(inp, ids, seg)
    loss = F.cross_entropy(logits[:, n:].reshape(-1, V), tgt[:, n:].reshape(-1))
    opt.zero_grad(set_to_none=True)
    loss.backward()
    nn.utils.clip_grad_norm_(model.parameters(), 1.0)
    opt.step()
    return loss.detach()


def lr_at(step, steps):
    warm = max(1, min(200, steps // 10))
    return LR * min(1.0, (step + 1) / warm) * (0.1 + 0.9 * 0.5 * (1 + math.cos(math.pi * step / steps)))


@torch.no_grad()
def evaluate(model, n, cond, seed, dev, nsamp=1024, bs=256):
    coupled, rnd = CONDS[cond]
    model.eval()
    dg = torch.Generator(device=dev); dg.manual_seed(7_000_000 + seed * 101 + n)
    pg = torch.Generator(device=dev); pg.manual_seed(8_000_000 + seed * 101 + n)
    seg = (torch.arange(2 * n, device=dev) >= n).long()
    tok = seq = lo = hi = 0.0
    cnt = 0
    for _ in range(nsamp // bs):
        inp, tgt = make_batch(n, bs, dg, dev)
        ids = make_ids(n, bs, coupled, rnd, pg, dev)
        c = (model(inp, ids, seg)[:, n:].argmax(-1) == tgt[:, n:]).float()   # B,n
        tok += c.mean().item() * bs
        seq += c.min(1).values.mean().item() * bs
        lo += c[:, :TRAIN_HI].mean().item() * bs
        if n > TRAIN_HI:
            hi += c[:, TRAIN_HI:].mean().item() * bs
        cnt += bs
    model.train()
    out = dict(tok_acc=tok / cnt, seq_acc=seq / cnt)
    if n > TRAIN_HI:
        out["tok_acc_steps_lt16"] = lo / cnt
        out["tok_acc_steps_ge16"] = hi / cnt
    return out


def run_one(cond, seed, steps, bs, lens, dev):
    coupled, rnd = CONDS[cond]
    torch.manual_seed(seed)
    model = LM().to(dev)
    opt = torch.optim.AdamW(model.parameters(), lr=LR, weight_decay=0.01)
    dg = torch.Generator(device=dev); dg.manual_seed(1000003 * seed + 17)   # data only
    pg = torch.Generator(device=dev); pg.manual_seed(3000003 * seed + 11)   # positions only
    ng = torch.Generator(); ng.manual_seed(2000003 * seed + 5)              # lengths only
    if dev.type == "cuda":
        torch.cuda.reset_peak_memory_stats(); torch.cuda.synchronize()
    t0 = time.time(); tail = []
    for step in range(steps):
        n = int(torch.randint(TRAIN_LO, TRAIN_HI + 1, (1,), generator=ng).item())
        loss = train_step(model, opt, n, bs, coupled, rnd, dg, pg, dev, lr_at(step, steps))
        if step >= steps - 50:
            tail.append(loss)
    final = torch.stack(tail).mean().item()
    if dev.type == "cuda":
        torch.cuda.synchronize()
    tr = time.time() - t0
    t1 = time.time()
    ev = {str(n): evaluate(model, n, cond, seed, dev) for n in lens}
    if dev.type == "cuda":
        torch.cuda.synchronize()
    peak = torch.cuda.max_memory_allocated() / 2 ** 20 if dev.type == "cuda" else None
    return dict(final_train_loss=final, train_seconds=tr, eval_seconds=time.time() - t1,
                peak_gpu_mem_mb=peak, params=sum(p.numel() for p in model.parameters()), eval=ev)


def calibrate(dev, lens):
    torch.manual_seed(0)
    model = LM().to(dev)
    opt = torch.optim.AdamW(model.parameters(), lr=LR)
    dg = torch.Generator(device=dev); dg.manual_seed(1)
    pg = torch.Generator(device=dev); pg.manual_seed(2)
    for _ in range(5):
        train_step(model, opt, TRAIN_HI, 128, True, True, dg, pg, dev, LR)
    if dev.type == "cuda":
        torch.cuda.synchronize()
    t = time.time()
    for _ in range(30):
        train_step(model, opt, TRAIN_HI, 128, True, True, dg, pg, dev, LR)
    if dev.type == "cuda":
        torch.cuda.synchronize()
    t_step = (time.time() - t) / 30
    t = time.time()
    for n in lens:
        evaluate(model, n, "cpl_rand", 0, dev)
    if dev.type == "cuda":
        torch.cuda.synchronize()
    return t_step, time.time() - t


def verdict(res, seeds, conds, prim):
    need = set([CAND] + BASES)
    if not need.issubset(conds) or any(s not in res.get(c, {}) for c in need for s in seeds):
        return dict(verdict="incomplete", reason="missing conditions or seeds")

    def pm(c, s):
        return statistics.mean(res[c][s][str(n)]["seq_acc"] for n in prim)

    def mean_c(c):
        return statistics.mean(pm(c, s) for s in seeds)

    def gate(c):
        return statistics.mean(res[c][s][str(n)]["seq_acc"] for s in seeds for n in GATE_LENS)

    gates = {c: gate(c) for c in conds if all(s in res.get(c, {}) for s in seeds)}
    prims = {c: mean_c(c) for c in gates}
    out = dict(gate_by_cond=gates, primary_by_cond=prims, primary_lengths=prim)
    base = max(BASES, key=lambda c: prims[c])
    out["best_baseline"] = base
    out["margin"] = prims[CAND] - prims[base]
    out["per_seed_diff"] = {str(s): pm(CAND, s) - pm(base, s) for s in seeds}
    if any(gates[b] < GATE_THR for b in BASES):
        out["verdict"] = "inconclusive_baseline_undertrained"
    elif gates[CAND] < GATE_THR:
        out["verdict"] = "candidate_not_learned"
    elif (out["margin"] >= MARGIN and prims[CAND] >= FLOOR
          and all(d > 0 for d in out["per_seed_diff"].values())):
        out["verdict"] = "success"
    else:
        out["verdict"] = "fail"
    if all(c in prims for c in CONDS):
        d = dict(coupling_abs=prims["cpl_abs"] - prims["abs_sin"],
                 coupling_rand=prims["cpl_rand"] - prims["rand_sin"],
                 rand_uncoupled=prims["rand_sin"] - prims["abs_sin"],
                 rand_coupled=prims["cpl_rand"] - prims["cpl_abs"])
        out["ablation_deltas"] = d
        out["coupling_effect"] = bool(max(d["coupling_abs"], d["coupling_rand"]) >= EFFECT)
        out["randomization_effect"] = bool(max(d["rand_uncoupled"], d["rand_coupled"]) >= EFFECT)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", required=True, choices=["explore", "confirm"])
    ap.add_argument("--seeds", default=None, help="comma list; required in confirm")
    ap.add_argument("--eval_lengths", default=None, help="comma list of OOD lengths; required in confirm")
    ap.add_argument("--steps", type=int, default=None, help="required in confirm; explore calibrates")
    ap.add_argument("--steps_cap", type=int, default=6000)
    ap.add_argument("--bs", type=int, default=128)
    ap.add_argument("--budget", type=float, default=180.0)
    ap.add_argument("--conds", default=",".join(CONDS))
    ap.add_argument("--device", default="auto")
    ap.add_argument("--allow_overlap", action="store_true")
    a = ap.parse_args()

    dev = torch.device(("cuda" if torch.cuda.is_available() else "cpu") if a.device == "auto" else a.device)
    if dev.type == "cpu":
        torch.set_num_threads(4)
    conds = a.conds.split(",")
    for c in conds:
        if c not in CONDS:
            raise SystemExit("unknown cond " + c)

    if a.mode == "explore":
        seeds = [int(x) for x in a.seeds.split(",")] if a.seeds else list(EXPLORE_SEEDS)
        lens = sorted(set(GATE_LENS + EXPLORE_LENS))
        prim = PRIMARY_EXPLORE
    else:
        if not (a.seeds and a.eval_lengths and a.steps):
            raise SystemExit("confirm mode requires --seeds, --eval_lengths and --steps")
        seeds = [int(x) for x in a.seeds.split(",")]
        ood = [int(x) for x in a.eval_lengths.split(",")]
        if not a.allow_overlap:
            if set(seeds) & set(EXPLORE_SEEDS):
                raise SystemExit("confirm seeds overlap exploration seeds")
            if set(ood) & set(EXPLORE_LENS + GATE_LENS):
                raise SystemExit("confirm lengths overlap exploration lengths")
        if any(n <= TRAIN_HI or 2 * n > L for n in ood):
            raise SystemExit("confirm lengths must satisfy %d < n <= %d" % (TRAIN_HI, L // 2))
        lens = sorted(set(GATE_LENS + ood))
        prim = sorted(ood)

    T0 = time.time()
    cal = None
    if a.mode == "explore" and a.steps is None:
        t_step, t_eval = calibrate(dev, lens)
        nruns = len(conds) * len(seeds)
        per_run = (a.budget - (time.time() - T0) - 6.0) / nruns
        steps = int(0.85 * (per_run - t_eval) / t_step) // 100 * 100
        steps = max(200, min(a.steps_cap, steps))
        cal = dict(t_step_s=t_step, t_eval_s=t_eval, per_run_budget_s=per_run)
    else:
        steps = a.steps or 2000

    emit(dict(type="meta", mode=a.mode, torch=torch.__version__, python=platform.python_version(),
              device=str(dev), steps=steps, batch_size=a.bs, seeds=seeds, conds=conds,
              cond_defs={c: dict(coupled=CONDS[c][0], randomized=CONDS[c][1]) for c in conds},
              train_lengths=[TRAIN_LO, TRAIN_HI], eval_lengths=lens, primary_lengths=prim,
              model=dict(d=D, heads=H, layers=NL, pos_range=L, lr=LR, segment_embedding=True),
              frozen=dict(candidate=CAND, baselines=BASES, gate_lens=GATE_LENS, gate_thr=GATE_THR,
                          margin=MARGIN, floor=FLOOR, effect=EFFECT),
              calibration=cal, budget_s=a.budget))

    res, truncated = {}, False
    for seed in seeds:
        for cond in conds:
            if time.time() - T0 > a.budget:
                truncated = True
                emit(dict(type="skipped", reason="time budget", cond=cond, seed=seed))
                continue
            r = run_one(cond, seed, steps, a.bs, lens, dev)
            res.setdefault(cond, {})[seed] = r["eval"]
            emit(dict(type="run", cond=cond, coupled=CONDS[cond][0], randomized=CONDS[cond][1],
                      seed=seed, steps=steps, batch_size=a.bs, elapsed_s=time.time() - T0, **r))

    emit(dict(type="decision", mode=a.mode, truncated_by_budget=truncated,
              **verdict(res, seeds, conds, prim)))
    emit(dict(type="done", total_seconds=time.time() - T0))


if __name__ == "__main__":
    main()