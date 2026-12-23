"""Continual-learning runs that ask whether Muon's orthogonalized update slows loss of plasticity.

Many independent replicas (seed x learning rate x weight decay x continual/fresh) of one MLP are trained
side by side as batched matrix products, so a single 8 GB GPU covers a whole sweep.

Optimizer for the hidden weight matrices (biases and the output layer always use AdamW at --aux-lr, so
the arms differ only here):
  adamw    AdamW (betas 0.9, 0.999)
  adamw99  AdamW with beta1 = beta2 = 0.99, a stronger baseline for non-stationary training
  muon     momentum -> Newton-Schulz orthogonalization
  normsgd  the same momentum, rescaled to the Frobenius norm of Muon's update but NOT orthogonalized.
           This is the ablation: any advantage of muon over normsgd is due to orthogonalization.

Tasks, both on CIFAR-10 images average-pooled to 16x16x3:
  random_label  a fixed image subset gets new uniformly random labels each task (memorization)
  permuted      a new pixel permutation each task, true labels, scored on held-out test images

`fresh` replicas are re-initialized (weights and optimizer state) before every task. The gap
fresh - continual on the same task, seed and optimizer is the plasticity that was lost.
"""
import argparse
import json
import math
import pickle
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

DEV = "cuda"


def load_cifar(root):
    def read(name):
        with open(Path(root) / name, "rb") as handle:  # the standard local CIFAR-10 python files
            batch = pickle.load(handle, encoding="bytes")
        return batch[b"data"], np.array(batch[b"labels"])

    train = [read(f"data_batch_{i}") for i in range(1, 6)]
    test = read("test_batch")

    def prepare(images):
        x = torch.tensor(images, device=DEV).float().view(-1, 3, 32, 32) / 255
        return F.avg_pool2d(x, 2).flatten(1)

    xtr, xte = prepare(np.concatenate([t[0] for t in train])), prepare(test[0])
    mean, std = xtr.mean(0), xtr.std(0)
    ytr = torch.tensor(np.concatenate([t[1] for t in train]), device=DEV).long()
    return (xtr - mean) / std, ytr, (xte - mean) / std, torch.tensor(test[1], device=DEV).long()


def orthogonalize(g, steps=5):
    """Newton-Schulz iteration with the coefficients of the public Muon implementation."""
    a, b, c = 3.4445, -4.7750, 2.0315
    transpose = g.size(-2) > g.size(-1)
    x = g.mT if transpose else g
    x = x / (x.norm(dim=(-2, -1), keepdim=True) + 1e-7)
    for _ in range(steps):
        gram = x @ x.mT
        poly = b * gram + c * gram @ gram
        x = a * x + poly @ x
    return x.mT if transpose else x


class Replicas:
    def __init__(self, sizes, seeds, opt, lr, wd, aux_lr):
        self.sizes, self.seeds, self.opt, self.aux_lr = sizes, seeds, opt, aux_lr
        self.lr = torch.tensor(lr, device=DEV).view(-1, 1, 1)
        self.wd = torch.tensor(wd, device=DEV).view(-1, 1, 1)
        self.w, self.b = [], []
        for layer in range(len(sizes) - 1):
            w, b = self.initial(layer, 0)
            self.w.append(w.requires_grad_())
            self.b.append(b.requires_grad_())
        self.params = self.w + self.b
        self.m = [torch.zeros_like(p) for p in self.params]
        self.v = [torch.zeros_like(p) for p in self.params]
        self.t = torch.zeros(len(seeds), 1, 1, device=DEV)

    def initial(self, layer, task):
        """The same seed and task give the same weights in every arm."""
        fan_in, fan_out = self.sizes[layer], self.sizes[layer + 1]
        cache = {}
        for seed in set(self.seeds):
            gen = torch.Generator().manual_seed(seed * 1_000_003 + task * 101 + layer)
            gain = 1.0 if layer == len(self.sizes) - 2 else math.sqrt(2)
            cache[seed] = torch.randn(fan_in, fan_out, generator=gen) * gain / math.sqrt(fan_in)
        w = torch.stack([cache[s] for s in self.seeds]).to(DEV)
        return w, torch.zeros(len(self.seeds), 1, fan_out, device=DEV)

    @torch.no_grad()
    def reinitialize(self, mask, task):
        select = mask.view(-1, 1, 1)
        for layer in range(len(self.w)):
            w, b = self.initial(layer, task)
            self.w[layer].copy_(torch.where(select, w, self.w[layer]))
            self.b[layer].copy_(torch.where(select, b, self.b[layer]))
        for state in self.m + self.v:
            state.masked_fill_(select, 0.0)
        self.t.masked_fill_(select, 0.0)

    def forward(self, x, features=False):
        hidden = []
        for layer, (w, b) in enumerate(zip(self.w, self.b)):
            x = torch.baddbmm(b, x, w)
            if layer < len(self.w) - 1:
                x = F.relu(x)
                hidden.append(x)
        return (x, hidden) if features else x

    @torch.no_grad()
    def step(self, grads):
        self.t += 1
        hidden = len(self.w) - 1
        for i, (p, g, m, v) in enumerate(zip(self.params, grads, self.m, self.v)):
            if i < hidden and not self.opt.startswith("adamw"):
                m.mul_(0.95).add_(g)
                direction = g + 0.95 * m  # Nesterov, as in the public Muon
                ortho = orthogonalize(direction)
                if self.opt == "normsgd":
                    scale = ortho.norm(dim=(-2, -1), keepdim=True) / (direction.norm(dim=(-2, -1), keepdim=True) + 1e-12)
                    ortho = direction * scale
                p.mul_(1 - self.lr * self.wd).sub_(self.lr * ortho)
            else:
                lr = self.lr if i < hidden else self.aux_lr
                b1, b2 = (0.99, 0.99) if i < hidden and self.opt == "adamw99" else (0.9, 0.999)
                m.lerp_(g, 1 - b1)
                v.lerp_(g * g, 1 - b2)
                update = (m / (1 - b1 ** self.t)) / ((v / (1 - b2 ** self.t)).sqrt() + 1e-8)
                if i < hidden:
                    p.mul_(1 - lr * self.wd)
                p.sub_(lr * update)


@torch.no_grad()
def diagnostics(net, x):
    _, hidden = net.forward(x, features=True)
    last = torch.nan_to_num(hidden[-1], posinf=0.0, neginf=0.0)  # a diverged replica must not stop the others
    dead = torch.stack([(h.amax(1) <= 0).float().mean(1) for h in hidden]).mean(0)
    s = torch.linalg.svdvals(last - last.mean(1, keepdim=True))
    p = s / s.sum(1, keepdim=True).clamp_min(1e-12)
    erank = torch.exp(-(p * p.clamp_min(1e-12).log()).sum(1))
    norm = torch.stack([w.norm(dim=(-2, -1)) for w in net.w[:-1]]).mean(0)
    return dead, erank, norm


def head_only(net, pool, labels, where, batches, task, batch_size):
    """Control: relearn only a fresh output layer on the hidden features frozen at the start of the task."""
    with torch.no_grad():
        _, hidden = net.forward(pool[where], features=True)
    feats, y = hidden[-1], labels[where]
    w, b = net.initial(len(net.w) - 1, task)
    params = [w.requires_grad_(), b.requires_grad_()]
    m, v = [torch.zeros_like(p) for p in params], [torch.zeros_like(p) for p in params]
    rows = torch.arange(len(where), device=DEV).view(-1, 1)
    correct = torch.zeros(len(where), device=DEV)
    for t, idx in enumerate(batches, 1):
        x, target = feats[rows, idx[where]], y[rows, idx[where]]
        logits = torch.baddbmm(params[1], x, params[0])
        loss = F.cross_entropy(logits.flatten(0, 1), target.flatten(), reduction="sum") / batch_size
        grads = torch.autograd.grad(loss, params)
        with torch.no_grad():
            for p, g, mi, vi in zip(params, grads, m, v):
                mi.lerp_(g, 0.1)
                vi.lerp_(g * g, 0.001)
                p.sub_(net.aux_lr * (mi / (1 - 0.9 ** t)) / ((vi / (1 - 0.999 ** t)).sqrt() + 1e-8))
        correct += (logits.argmax(-1) == target).float().mean(1)
    return correct / len(batches)


@torch.no_grad()
def spectra(net):
    """Per hidden layer: Frobenius norm, spectral norm, condition number. Shape [layers, 3, replicas]."""
    rows = []
    for w in net.w[:-1]:
        s = torch.linalg.svdvals(torch.nan_to_num(w, posinf=0.0, neginf=0.0))
        rows.append(torch.stack([w.norm(dim=(-2, -1)), s[:, 0], s[:, 0] / s[:, -1].clamp_min(1e-12)]))
    return torch.stack(rows)


def run(cfg, data, progress=True):
    """cfg['replicas'] is a list of {seed, lr, wd, fresh}. Returns per-task metrics [tasks, replicas]."""
    xtr, ytr, xte, yte = data
    reps = cfg["replicas"]
    R, B = len(reps), cfg["batch"]
    seeds = [r["seed"] for r in reps]
    net = Replicas([xtr.size(1)] + [cfg["width"]] * cfg["depth"] + [10], seeds, cfg["opt"],
                   [r["lr"] for r in reps], [r["wd"] for r in reps], cfg["aux_lr"])
    fresh = torch.tensor([r["fresh"] for r in reps], device=DEV)
    unique = sorted(set(seeds))
    where = torch.tensor([unique.index(s) for s in seeds], device=DEV)
    rows = torch.arange(R, device=DEV).view(-1, 1)
    N = cfg["examples"]
    # to90: first epoch whose running accuracy reaches 90% (epochs + 1 if never); loss: end-of-task training loss.
    keys = ("final", "online", "to90", "loss", "dead", "erank", "norm")
    out = {k: [] for k in keys}
    head_from = cfg.get("head_from")  # first task (0-based) that also runs the head-only control
    if head_from is not None:
        out["head"] = []
    if cfg.get("spectra_every"):
        out["spectra"] = []
    # Data streams depend only on the seed, so every arm sees identical tasks and batches.
    gens = [torch.Generator().manual_seed(77_000 + s) for s in unique]
    subset = torch.stack([torch.randperm(len(xtr), generator=g)[:N] for g in gens]).to(DEV)
    probe = xte[torch.randperm(len(xte), generator=torch.Generator().manual_seed(5))[:2000].to(DEV)]
    started = time.time()
    for task in range(cfg["tasks"]):
        if task:
            net.reinitialize(fresh, task)
        if cfg["task"] == "random_label":
            labels = torch.stack([torch.randint(0, 10, (N,), generator=g) for g in gens]).to(DEV)
            perm = None
        else:
            subset = torch.stack([torch.randperm(len(xtr), generator=g)[:N] for g in gens]).to(DEV)
            labels = ytr[subset]
            perm = torch.stack([torch.randperm(xtr.size(1), generator=g) for g in gens]).to(DEV)
        pool = xtr[subset]
        if perm is not None:
            pool = pool.gather(2, perm[:, None, :].expand_as(pool))
        correct = torch.zeros(R, device=DEV)
        steps = 0
        frozen = ([w.detach().clone() for w in net.w], [b.detach().clone() for b in net.b]) if (
            head_from is not None and task >= head_from) else None
        batches = []
        to90 = torch.full((R,), cfg["epochs"] + 1.0, device=DEV)
        for epoch in range(cfg["epochs"]):
            before = correct.clone()
            order = torch.stack([torch.randperm(N, generator=g) for g in gens]).to(DEV)
            for start in range(0, N - B + 1, B):
                idx = order[:, start:start + B]
                if frozen:
                    batches.append(idx)
                line = torch.arange(len(unique), device=DEV).view(-1, 1)
                x, y = pool[line, idx][where], labels[line, idx][where]
                logits = net.forward(x)
                loss = F.cross_entropy(logits.flatten(0, 1), y.flatten(), reduction="sum") / B
                net.step(torch.autograd.grad(loss, net.params))
                correct += (logits.argmax(-1) == y).float().mean(1)
                steps += 1
            reached = (correct - before) / (N // B) >= 0.9
            to90 = torch.where(reached & (to90 > cfg["epochs"]), epoch + 1.0, to90)
        with torch.no_grad():
            train_logits = net.forward(pool[where])
            last_loss = F.cross_entropy(train_logits.flatten(0, 1), labels[where].flatten(),
                                        reduction="none").view(R, -1).mean(1)
            if cfg["task"] == "random_label":
                final = (train_logits.argmax(-1) == labels[where]).float().mean(1)
                sample = pool[:, :1000][where]
            else:
                hits = torch.zeros(R, device=DEV)
                for part, target in zip(xte.split(2000), yte.split(2000)):
                    x = part[None].expand(len(unique), -1, -1).gather(2, perm[:, None, :].expand(-1, len(part), -1))
                    hits += (net.forward(x[where]).argmax(-1) == target).float().sum(1)
                final = hits / len(xte)
                sample = probe[None, :1000].expand(len(unique), -1, -1).gather(
                    2, perm[:, None, :].expand(-1, 1000, -1))[where]
            dead, erank, norm = diagnostics(net, sample)
        if frozen:
            start_net = object.__new__(Replicas)
            start_net.__dict__.update(net.__dict__, w=frozen[0], b=frozen[1])
            out["head"].append(head_only(start_net, pool, labels, where, batches, task, B).cpu())
        if cfg.get("spectra_every") and (task + 1) % cfg["spectra_every"] == 0:
            out["spectra"].append(spectra(net).cpu())
        for key, value in zip(keys, (final, correct / steps, to90, last_loss, dead, erank, norm)):
            out[key].append(value.cpu())
        if progress and (task + 1) % max(1, cfg["tasks"] // 10) == 0:
            print(f"{cfg['opt']} task {task + 1}/{cfg['tasks']} {time.time() - started:.0f}s "
                  f"final {out['final'][-1].mean():.3f}", flush=True)
    return {k: torch.stack(v).numpy() for k, v in out.items()}, time.time() - started


def save(path, cfg, metrics, seconds):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(path.with_suffix(".npz"), **metrics)
    record = {**cfg, "seconds": round(seconds, 1), "torch": torch.__version__,
              "gpu": torch.cuda.get_device_name(0), "peak_mb": torch.cuda.max_memory_allocated() // 2**20}
    path.with_suffix(".json").write_text(json.dumps(record, indent=1), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Speed and sanity check")
    parser.add_argument("--data", required=True)
    parser.add_argument("--task", default="random_label")
    parser.add_argument("--tasks", type=int, default=3)
    parser.add_argument("--replicas", type=int, default=32)
    args = parser.parse_args()
    cifar = load_cifar(args.data)
    for opt, lr in (("adamw", 1e-3), ("muon", 1e-2), ("normsgd", 1e-2)):
        reps = [{"seed": i // 2, "lr": lr, "wd": 0.0, "fresh": bool(i % 2)} for i in range(args.replicas)]
        permuted = args.task == "permuted"
        config = {"task": args.task, "opt": opt, "replicas": reps, "width": 256, "depth": 3, "aux_lr": 1e-3,
                  "tasks": args.tasks, "batch": 128, "examples": 12800 if permuted else 1280,
                  "epochs": 1 if permuted else 40}
        result, seconds = run(config, cifar, progress=False)
        n_steps = args.tasks * config["epochs"] * (config["examples"] // 128)
        print(opt, f"{seconds:.1f}s {1000 * seconds / n_steps:.2f} ms/step", "peak",
              torch.cuda.max_memory_allocated() // 2**20, "MB")
        for name in ("final", "online", "dead", "erank", "norm"):
            print("  ", name, "continual", result[name][:, ::2].mean(1).round(3), "fresh",
                  result[name][:, 1::2].mean(1).round(3))
