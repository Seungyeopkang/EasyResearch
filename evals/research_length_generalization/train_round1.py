import argparse, json, math, sys, time, platform, statistics
import torch
import torch.nn as nn

def emit(o):
    print(json.dumps(o), flush=True)

TASKS = {
    "reverse": dict(train=(2, 16), eval=[4, 8, 16, 20, 24, 32, 48], tref=32, chance=1 / 16),
    "recall":  dict(train=(2, 8),  eval=[4, 8, 10, 12, 16, 24, 32], tref=18, chance=1 / 10),
}
CONDS = {  # name: (pos_type, randomized, logn)
    "abs_learned": ("learned", False, False),
    "abs_sin":     ("sin", False, False),
    "nope":        ("none", False, False),
    "nope_logn":   ("none", False, True),
    "rand_sin":    ("sin", True, False),
    "rand_learned": ("learned", True, False),
}
V = 80; SEP = 16; QTOK = 74; NKEYS = 64; LPOS = 256
D, H, NL = 64, 4, 2


def make_batch(task, n, B, g, dev):
    if task == "reverse":
        x = torch.randint(0, 16, (B, n), generator=g, device=dev)
        sep = torch.full((B, 1), SEP, device=dev, dtype=torch.long)
        seq = torch.cat([x, sep, x.flip(1)], 1)
        return seq[:, :-1], seq[:, 1:], n
    r = torch.rand(B, NKEYS, generator=g, device=dev)
    keys = r.argsort(1)[:, :n]
    vals = torch.randint(64, 74, (B, n), generator=g, device=dev)
    kv = torch.stack([keys, vals], 2).reshape(B, 2 * n)
    qi = torch.randint(0, n, (B, 1), generator=g, device=dev)
    kq = keys.gather(1, qi); ans = vals.gather(1, qi)
    qt = torch.full((B, 1), QTOK, device=dev, dtype=torch.long)
    seq = torch.cat([kv, qt, kq, ans], 1)
    inp, tgt = seq[:, :-1], seq[:, 1:]
    return inp, tgt, inp.shape[1] - 1


class Block(nn.Module):
    def __init__(s, logn, tref):
        super().__init__()
        s.ln1 = nn.LayerNorm(D); s.ln2 = nn.LayerNorm(D)
        s.qkv = nn.Linear(D, 3 * D); s.proj = nn.Linear(D, D)
        s.mlp = nn.Sequential(nn.Linear(D, 4 * D), nn.GELU(), nn.Linear(4 * D, D))
        s.logn = logn; s.tref = tref

    def forward(s, x, rec):
        B, T, _ = x.shape
        q, k, v = s.qkv(s.ln1(x)).view(B, T, 3, H, D // H).permute(2, 0, 3, 1, 4)
        sc = q @ k.transpose(-1, -2) / math.sqrt(D // H)
        if s.logn:
            i = torch.arange(T, device=x.device, dtype=x.dtype)
            sc = sc * (torch.log(i + 2) / math.log(s.tref + 1))[None, None, :, None]
        mask = torch.ones(T, T, dtype=torch.bool, device=x.device).triu(1)
        a = sc.masked_fill(mask, float("-inf")).softmax(-1)
        if rec is not None:
            rec.append(a)
        o = (a @ v).transpose(1, 2).reshape(B, T, D)
        x = x + s.proj(o)
        return x + s.mlp(s.ln2(x))


class LM(nn.Module):
    def __init__(s, pos_type, logn, tref):
        super().__init__()
        s.tok = nn.Embedding(V, D)
        s.pos_type = pos_type
        if pos_type == "learned":
            s.pos = nn.Embedding(LPOS, D)
        elif pos_type == "sin":
            p = torch.arange(LPOS).float()[:, None]
            f = torch.exp(-math.log(10000.0) * torch.arange(0, D, 2).float() / D)[None]
            t = torch.zeros(LPOS, D)
            t[:, 0::2] = torch.sin(p * f); t[:, 1::2] = torch.cos(p * f)
            s.register_buffer("sin_tab", t)
        s.blocks = nn.ModuleList([Block(logn, tref) for _ in range(NL)])
        s.lnf = nn.LayerNorm(D); s.head = nn.Linear(D, V)

    def forward(s, inp, pos, rec=None):
        x = s.tok(inp)
        if s.pos_type == "learned":
            x = x + s.pos(pos)[None]
        elif s.pos_type == "sin":
            x = x + s.sin_tab[pos][None]
        for b in s.blocks:
            x = b(x, rec)
        return s.head(s.lnf(x))


def positions(T, randomized, dev, cpu_g):
    if randomized:
        return torch.randperm(LPOS, generator=cpu_g)[:T].sort().values.to(dev)
    return torch.arange(T, device=dev)


@torch.no_grad()
def evaluate(model, task, n, dev, seed, randomized, nsamp=512, bs=256):
    model.eval()
    g = torch.Generator(device=dev); g.manual_seed(7_000_000 + seed * 101 + n)
    cg = torch.Generator(); cg.manual_seed(8_000_000 + seed * 101 + n)
    tc = ts = 0.0; cnt = 0; ents = [0.0] * NL
    for _ in range(nsamp // bs):
        inp, tgt, st = make_batch(task, n, bs, g, dev)
        T = inp.shape[1]
        rec = []
        logits = model(inp, positions(T, randomized, dev, cg), rec)
        c = (logits[:, st:].argmax(-1) == tgt[:, st:])
        tc += c.float().mean().item() * bs
        ts += c.all(1).float().mean().item() * bs
        cnt += bs
        qpos = torch.arange(st, T, device=dev)
        nrm = torch.log(qpos.float() + 1)
        for li, a in enumerate(rec):
            aq = a[:, :, qpos, :]
            e = -(aq * (aq + 1e-9).log()).sum(-1)  # B,H,Q
            ents[li] += (e / nrm).mean().item() * bs
    model.train()
    return dict(tok_acc=tc / cnt, seq_acc=ts / cnt, norm_entropy=[e / cnt for e in ents])


def run_one(task, cond, seed, steps, bs, dev):
    pos_type, rnd, logn = CONDS[cond]
    cfg = TASKS[task]
    torch.manual_seed(seed)
    model = LM(pos_type, logn, cfg["tref"]).to(dev)
    nparams = sum(p.numel() for p in model.parameters())
    opt = torch.optim.AdamW(model.parameters(), lr=2e-3, weight_decay=0.01)
    g = torch.Generator(device=dev); g.manual_seed(1000003 * seed + 17)
    cg = torch.Generator(); cg.manual_seed(5000 + seed)
    lo, hi = cfg["train"]
    if dev.type == "cuda":
        torch.cuda.synchronize()
    t0 = time.time(); last = float("nan")
    for step in range(steps):
        lr = 2e-3 * min(1.0, (step + 1) / 100) * (0.1 + 0.9 * 0.5 * (1 + math.cos(math.pi * step / steps)))
        for pg in opt.param_groups:
            pg["lr"] = lr
        n = int(torch.randint(lo, hi + 1, (1,), generator=cg).item())
        inp, tgt, st = make_batch(task, n, bs, g, dev)
        logits = model(inp, positions(inp.shape[1], rnd, dev, cg))
        loss = nn.functional.cross_entropy(logits[:, st:].reshape(-1, V), tgt[:, st:].reshape(-1))
        opt.zero_grad(set_to_none=True)
        loss.backward()
        nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        if step % 50 == 0 or step == steps - 1:
            last = loss.item()
    if dev.type == "cuda":
        torch.cuda.synchronize()
    train_s = time.time() - t0
    res = {str(n): evaluate(model, task, n, dev, seed, rnd) for n in cfg["eval"]}
    return dict(params=nparams, final_train_loss=last, train_seconds=train_s, eval=res)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--tasks", default="reverse,recall")
    ap.add_argument("--conds", default=",".join(CONDS))
    ap.add_argument("--steps", type=int, default=None)
    ap.add_argument("--bs", type=int, default=128)
    ap.add_argument("--budget", type=float, default=110.0, help="seconds; no new run starts after this")
    ap.add_argument("--device", default="auto")
    ap.add_argument("--allow_heldout", action="store_true")
    a = ap.parse_args()
    seeds = [int(x) for x in a.seeds.split(",")]
    if any(s >= 1000 for s in seeds) and not a.allow_heldout:
        raise SystemExit("seeds >=1000 reserved for held-out; pass --allow_heldout deliberately")
    dev = torch.device("cuda" if (a.device == "auto" and torch.cuda.is_available()) else
                       ("cpu" if a.device == "auto" else a.device))
    steps = a.steps or (1000 if dev.type == "cuda" else 400)
    if dev.type == "cpu":
        torch.set_num_threads(4)
    tasks = a.tasks.split(","); conds = a.conds.split(",")
    T0 = time.time()
    emit(dict(type="meta", torch=torch.__version__, python=platform.python_version(), device=str(dev),
              steps=steps, batch_size=bs_ if (bs_ := a.bs) else a.bs, seeds=seeds, tasks=tasks, conds=conds,
              train_lengths={t: TASKS[t]["train"] for t in tasks},
              eval_lengths={t: TASKS[t]["eval"] for t in tasks},
              model=dict(d=D, heads=H, layers=NL, pos_table=LPOS), budget_s=a.budget,
              split="exploration"))
    agg = {}
    stop = False
    for seed in seeds:
        for task in tasks:
            for cond in conds:
                if time.time() - T0 > a.budget:
                    emit(dict(type="skipped", reason="time budget", task=task, cond=cond, seed=seed))
                    stop = True
                    continue
                r = run_one(task, cond, seed, steps, a.bs, dev)
                emit(dict(type="run", task=task, cond=cond, seed=seed, steps=steps,
                          train_lengths=TASKS[task]["train"], chance_tok=TASKS[task]["chance"],
                          elapsed_s=time.time() - T0, **r))
                for n, m in r["eval"].items():
                    agg.setdefault((task, cond, int(n)), []).append(m["seq_acc"])
    for task in tasks:
        hi = TASKS[task]["train"][1]
        for cond in conds:
            per = {}
            for n in TASKS[task]["eval"]:
                v = agg.get((task, cond, n))
                if v:
                    per[str(n)] = dict(mean=statistics.mean(v), std=statistics.pstdev(v), n_seeds=len(v))
            if per:
                ood = [per[k]["mean"] for k in per if int(k) > hi]
                idd = [per[k]["mean"] for k in per if int(k) <= hi]
                emit(dict(type="summary", task=task, cond=cond, seq_acc_by_len=per,
                          id_mean=statistics.mean(idd) if idd else None,
                          ood_mean=statistics.mean(ood) if ood else None,
                          undertrained_flag=bool(idd and statistics.mean(idd) < 0.9)))
    emit(dict(type="done", total_seconds=time.time() - T0, truncated_by_budget=stop))


if __name__ == "__main__":
    main()