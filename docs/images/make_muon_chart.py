"""Render docs/images/muon-plasticity.png from experiments/muon_plasticity/results.

Usage: python docs/images/make_muon_chart.py
"""
import json

import numpy as np

from make_charts import DPI, INK, MUTED, OUT, plt

RESULTS = OUT.parents[1] / "experiments" / "muon_plasticity" / "results"
tasks = np.arange(1, 201)


def smooth(y, k=5):
    pad = np.pad(y, k // 2, mode="edge")
    return np.convolve(pad, np.ones(k) / k, "valid")


def line(ax, online, color, label, y, width=2.0):
    """online: [tasks, seeds] in %. Mean over seeds with the seed min-max range behind it."""
    ax.fill_between(tasks, smooth(online.min(1)), smooth(online.max(1)), color=color, alpha=0.15, lw=0)
    ax.plot(tasks, smooth(online.mean(1)), color=color, lw=width)
    ax.plot([203, 208], [y, y], color=color, lw=3, clip_on=False, solid_capstyle="round")
    ax.text(211, y, label, va="center", fontsize=10, color=INK)


fig, axes = plt.subplots(1, 2, figsize=(1800 / DPI, 860 / DPI), dpi=DPI, sharey=True)
fig.subplots_adjust(left=0.055, right=0.865, top=0.74, bottom=0.11, wspace=0.42)
fig.text(0.02, 0.945, "과제 60개로 고른 Muon은 앞서다가 150번째 과제 전후로 무너졌다", fontsize=15, weight="bold")
fig.text(0.02, 0.885, "무작위 라벨 1,280장을 외우는 과제 200개를 이어서 학습. 선은 시드 평균(5개 과제 이동평균), 띠는 시드 최소~최대",
         fontsize=10.5, color=MUTED)

left, right = axes
runs = {o: 100 * np.load(RESULTS / "main" / f"{o}.npz")["online"][:, ::2] for o in ("adamw", "adamw99", "muon", "normsgd")}
line(left, runs["adamw"], "#257de0", "AdamW", 72)
line(left, runs["normsgd"], "#f2a600", "직교화만\n뺀 Muon", 54)
line(left, runs["adamw99"], "#00b894", "AdamW\n(β=0.99)", 41)
line(left, runs["muon"], "#f47230", "Muon", 11, 2.6)
left.set_title("사전 등록한 본 실험 (시드 10개)", loc="left", fontsize=11.5, pad=10)

saved, cfg = np.load(RESULTS / "explore" / "muon.npz"), json.loads((RESULTS / "explore" / "muon.json").read_text())
pick = lambda s: 100 * saved["online"][:, [i for i, r in enumerate(cfg["replicas"]) if r["shrink"] == s and not r["fresh"]]]
line(right, pick(0.0), "#9ca3af", "0", 20)
line(right, pick(1e-4), "#6b7280", "0.0001", 13)
line(right, pick(1e-3), "#7a3208", "0.001", 94, 2.6)
line(right, pick(3e-3), "#b9541c", "0.003", 86)
line(right, runs["muon"], "#f47230", "0.01\n(본 실험)", 4)
right.set_title("Muon의 감쇠 세기만 바꾼 탐색 실험 (시드 4개)", loc="left", fontsize=11.5, pad=10)

for ax in axes:
    ax.axvline(60, color="#9ca3af", lw=1, ls=(0, (4, 3)))
    ax.text(62, 101, "설정을 고른 범위: 과제 60개까지", fontsize=9, color=MUTED, va="center")
    ax.set(xlim=(1, 200), ylim=(0, 104), xlabel="과제 번호", xticks=[1, 50, 100, 150, 200])
    ax.grid(axis="y")
left.set_ylabel("학습 중 정확도 (%)")
fig.savefig(OUT / "muon-plasticity.png")
