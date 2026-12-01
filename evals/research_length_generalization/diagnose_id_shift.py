"""Retrain the fixed candidate and intervene on query-position IDs at evaluation."""

import json

import torch

import train_round2 as experiment


@torch.no_grad()
def evaluate(model, n, cond, seed, device, nsamp=1024, bs=256):
    model.eval()
    data = torch.Generator(device=device).manual_seed(7_000_000 + seed * 101 + n)
    positions = torch.Generator(device=device).manual_seed(8_000_000 + seed * 101 + n)
    segments = (torch.arange(2 * n, device=device) >= n).long()
    eligible = follow = correct = control_correct = 0
    for _ in range(nsamp // bs):
        inputs, targets = experiment.make_batch(n, bs, data, device)
        ids = experiment.make_ids(n, bs, True, True, positions, device)
        shifted_ids = ids.clone()
        shifted_ids[:, n:-1] = ids[:, n + 1:]
        original_targets = targets[:, n:-1]
        shifted_targets = targets[:, n + 1:]
        distinct_targets = original_targets != shifted_targets
        control = model(inputs, ids, segments)[:, n:-1].argmax(-1)
        shifted = model(inputs, shifted_ids, segments)[:, n:-1].argmax(-1)
        eligible += int(distinct_targets.sum())
        control_correct += int(((control == original_targets) & distinct_targets).sum())
        correct += int(((shifted == original_targets) & distinct_targets).sum())
        follow += int(((shifted == shifted_targets) & distinct_targets).sum())
    return {
        "positions_with_distinct_targets": eligible,
        "control_target_accuracy": control_correct / eligible,
        "shifted_original_target_accuracy": correct / eligible,
        "shifted_neighbor_target_accuracy": follow / eligible,
    }


def main():
    device = torch.device("cuda")
    experiment.evaluate = evaluate
    for seed in (1011, 1037, 1051):
        result = experiment.run_one("cpl_rand", seed, 2400, 128, (27, 39, 53), device)
        print(json.dumps({"seed": seed, **result}), flush=True)


if __name__ == "__main__":
    main()
