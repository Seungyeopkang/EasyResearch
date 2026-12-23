"""Render the README auto-research loop diagram (research-loop.png).

The stages follow services/api/app/research_agent.py STAGES and LLM_STAGES.
Usage: python docs/images/make_diagrams.py
"""
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

OUT = Path(__file__).resolve().parent
DPI = 160

TEAL, TEAL_LIGHT, TEAL_BG = "#0f766e", "#99d1c9", "#e6f4f1"
BLUE, BLUE_BG = "#1d4ed8", "#e8eefc"
GRAY, GRAY_BG = "#6b7280", "#f3f4f6"
AMBER, AMBER_BG = "#b45309", "#fdf3e1"
INK, MUTED = "#111827", "#6b7280"

installed = {f.name for f in font_manager.fontManager.ttflist}
FONT = next((f for f in ("Malgun Gothic", "NanumGothic", "Noto Sans CJK KR", "AppleGothic")
             if f in installed), None)
if FONT is None:
    raise SystemExit("A Korean-capable font is required (e.g. Malgun Gothic).")
plt.rcParams.update({"font.family": FONT, "axes.unicode_minus": False, "text.color": INK})

# (stage, title, detail, kind)
STAGES = [
    ("plan_queries", "검색어 설계", "주제·이전 약점에서\n최대 5개", "llm"),
    ("search", "문헌 검색", "OpenAlex 제목·초록\n반복당 3~10편", "net"),
    ("screen", "근거 선별", "초록의 관련 문장을\n근거 [E#]로 저장", "local"),
    ("problems", "문제 초안", "근거 [E#]와\n연결", "llm"),
    ("methods", "방법 초안", "문제별로 작성", "llm"),
    ("contributions", "기여 초안", "가까운 선행 연구도\nOpenAlex에서 검색", "llm"),
    ("critique", "자기 점검", "근거를 대지 못한\n약점은 제외", "llm"),
]
STYLE = {
    "llm": (TEAL, TEAL_BG, "LLM 호출"),
    "net": (BLUE, BLUE_BG, "외부 검색 · OpenAlex 메타데이터"),
    "local": (GRAY, GRAY_BG, "로컬 처리 · 외부 전송 없음"),
}


def box(ax, x, y, w, h, edge, face, lw=1.6):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=0.18",
                                linewidth=lw, edgecolor=edge, facecolor=face))


def arrow(ax, start, end, color=MUTED, style="-|>", rad=0.0, lw=1.6, ls="-"):
    ax.add_patch(FancyArrowPatch(start, end, arrowstyle=style, mutation_scale=14, color=color,
                                 linewidth=lw, linestyle=ls,
                                 connectionstyle=f"arc3,rad={rad}", shrinkA=2, shrinkB=2))


def main():
    fig, ax = plt.subplots(figsize=(13.2, 5.0))
    ax.set_xlim(0, 26.4)
    ax.set_ylim(0, 10.0)
    ax.axis("off")

    ax.text(0.4, 9.55, "자동 연구 루프", fontsize=18, fontweight="bold")
    ax.text(0.4, 8.85, "주제를 주면 7단계를 한 번씩 돌고, 반복이 끝날 때마다 사람의 검토에서 멈춥니다.",
            fontsize=11, color=MUTED)

    w, h, gap, y = 3.3, 2.9, 0.37, 4.9
    x0 = 0.4
    centers = []
    for i, (_, title, detail, kind) in enumerate(STAGES):
        x = x0 + i * (w + gap)
        edge, face, _ = STYLE[kind]
        box(ax, x, y, w, h, edge, face)
        ax.text(x + w / 2, y + h + 0.32, f"{i + 1}단계", fontsize=9, color=edge, fontweight="bold",
                ha="center", va="center")
        ax.text(x + w / 2, y + h - 0.8, title, fontsize=13, fontweight="bold", ha="center", va="center")
        ax.text(x + w / 2, y + 0.9, detail, fontsize=9, color=MUTED, ha="center", va="center",
                linespacing=1.4)
        centers.append((x, x + w))
        if i:
            arrow(ax, (centers[i - 1][1], y + h / 2), (x, y + h / 2))

    # Human review gate below the last stage, and the loop back to stage 1.
    rx, ry, rw, rh = centers[-1][0] - 0.5, 1.25, w + 1.0, 2.35
    box(ax, rx, ry, rw, rh, AMBER, AMBER_BG, lw=2.0)
    ax.text(rx + rw / 2, ry + rh - 0.6, "사람 검토", fontsize=13, fontweight="bold", ha="center",
            va="center", color=AMBER)
    ax.text(rx + rw / 2, ry + 0.8, "다음 반복 또는 종료\n참신성은 판정하지 않음", fontsize=9.5,
            color=MUTED, ha="center", va="center", linespacing=1.35)
    arrow(ax, (centers[-1][0] + w / 2, y), (centers[-1][0] + w / 2, ry + rh), color=AMBER)

    loop_y = ry + rh / 2
    ax.plot([rx, x0 + w / 2], [loop_y, loop_y], color=TEAL, lw=1.6, ls=(0, (5, 3)))
    arrow(ax, (x0 + w / 2, loop_y), (x0 + w / 2, y), color=TEAL, ls=(0, (5, 3)))
    ax.text((x0 + w / 2 + rx) / 2, loop_y + 0.45,
            "다음 반복: 자기 점검이 낸 검색어와 피드백으로 다시 설계 · 이미 쓴 검색어는 제외",
            fontsize=10, color=TEAL, ha="center", va="center")

    # Legend.
    for lx, kind in zip((0.4, 3.4, 10.0), ("llm", "net", "local")):
        edge, face, label = STYLE[kind]
        box(ax, lx, 0.2, 0.6, 0.45, edge, face, lw=1.3)
        ax.text(lx + 0.85, 0.42, label, fontsize=9.5, color=MUTED, va="center")

    fig.savefig(OUT / "research-loop.png", dpi=DPI, bbox_inches="tight", facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    main()
