"""Render the README diagrams: architecture.png and research-loop.png.

The loop stages follow services/api/app/research_agent.py STAGES and LLM_STAGES.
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

# One accent (teal) for the agents; everything else stays neutral.
TEAL, TEAL_BG = "#0f766e", "#e8f5f2"
BLUE, BLUE_BG = "#1d4ed8", "#ebf1fe"
GRAY, GRAY_BG = "#64748b", "#f4f5f7"
AMBER, AMBER_BG = "#b45309", "#fdf3e1"
INK, MUTED, LINE = "#111827", "#64748b", "#94a3b8"

installed = {f.name for f in font_manager.fontManager.ttflist}
FONT = next((f for f in ("Malgun Gothic", "NanumGothic", "Noto Sans CJK KR", "AppleGothic")
             if f in installed), None)
if FONT is None:
    raise SystemExit("A Korean-capable font is required (e.g. Malgun Gothic).")
plt.rcParams.update({"font.family": FONT, "axes.unicode_minus": False, "text.color": INK,
                     "text.hinting": "none", "text.hinting_factor": 1})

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
    "net": (BLUE, BLUE_BG, "외부 문헌 검색"),
    "local": (GRAY, GRAY_BG, "로컬 처리"),
}


def box(ax, x, y, w, h, face, radius=0.3):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle=f"round,pad=0,rounding_size={radius}",
                                linewidth=0, facecolor=face))


def arrow(ax, start, end, color=LINE, style="-|>", ls="-"):
    ax.add_patch(FancyArrowPatch(start, end, arrowstyle=style, mutation_scale=12, color=color,
                                 linewidth=1.5, linestyle=ls, snap=False, shrinkA=0, shrinkB=0))


def canvas(width, height, title, subtitle):
    """Axes in units of half an inch, with the shared heading."""
    fig, ax = plt.subplots(figsize=(width / 2, height / 2))
    fig.subplots_adjust(0, 0, 1, 1)
    ax.set_xlim(0, width)
    ax.set_ylim(0, height)
    ax.axis("off")
    ax.text(0.6, height - 0.95, title, fontsize=19, fontweight="bold", va="center")
    ax.text(0.6, height - 1.85, subtitle, fontsize=11.5, color=MUTED, va="center")
    return fig, ax


def save(fig, name):
    fig.savefig(OUT / name, dpi=DPI, facecolor="white")
    plt.close(fig)


# literature-scout, paper-analyst, citation-checker, hypothesis-builder, verifier, lesson-curator
WORKERS = ["문헌 탐색", "논문 정독", "인용 대조", "가설 작성", "독립 검증", "교훈 정리"]


def architecture():
    """Four columns and two rows, so every connection is a straight horizontal arrow."""
    fig, ax = canvas(26.4, 12.0, "시스템 구조", "에이전트와 웹 앱이 같은 로컬 API를 거칩니다. 자료는 이 PC에 저장합니다.")
    bottom, low_h, top_y, top_h = 0.6, 2.6, 3.8, 5.2
    full_h = top_y + top_h - bottom
    low, high = bottom + low_h / 2, top_y + top_h / 2

    def node(x, y, w, h, title, detail, face=GRAY_BG):
        box(ax, x, y, w, h, face)
        ax.text(x + w / 2, y + h / 2 + 0.38, title, fontsize=14, fontweight="bold", ha="center", va="center")
        ax.text(x + w / 2, y + h / 2 - 0.5, detail, fontsize=10.5, color=MUTED, ha="center", va="center")

    def link(x1, x2, y, label, style="<|-|>"):
        arrow(ax, (x1 + 0.15, y), (x2 - 0.15, y), style=style)
        ax.text((x1 + x2) / 2, y + 0.42, label, fontsize=10.5, color=MUTED, ha="center", va="center")

    node(0.6, bottom, 3.0, full_h, "사용자", "주제 · 판단")

    x, w = 6.2, 7.2
    box(ax, x, top_y, w, top_h, TEAL_BG)
    ax.text(x + w / 2, top_y + 4.45, "Claude Code", fontsize=14, fontweight="bold", color=TEAL,
            ha="center", va="center")
    ax.text(x + w / 2, top_y + 3.65, "총괄 에이전트가 워커 6개에 위임", fontsize=10.5, color=MUTED,
            ha="center", va="center")
    cw, ch, gap = 2.0, 1.15, 0.2
    cx = x + (w - 3 * cw - 2 * gap) / 2
    for i, role in enumerate(WORKERS):
        wx, wy = cx + (i % 3) * (cw + gap), top_y + 1.85 - (i // 3) * (ch + gap)
        box(ax, wx, wy, cw, ch, "white", radius=0.2)
        ax.text(wx + cw / 2, wy + ch / 2, role, fontsize=10.5, ha="center", va="center")
    node(x, bottom, w, low_h, "웹 앱", "읽기 · 근거 · 승인")

    node(16.0, bottom, 3.6, full_h, "로컬 API", "FastAPI · SQLite")
    node(22.2, top_y, 3.6, top_h, "외부 문헌", "OpenAlex · arXiv")
    node(22.2, bottom, 3.6, low_h, "data/", "PDF · DB")

    link(3.6, x, high, "연구 주제", "-|>")
    link(3.6, x, low, "승인 · 지침", "-|>")
    link(x + w, 16.0, high, "MCP")
    link(x + w, 16.0, low, "HTTP")
    link(19.6, 22.2, high, "검색 · 수집")
    link(19.6, 22.2, low, "저장")
    save(fig, "architecture.png")


def research_loop():
    fig, ax = canvas(26.4, 10.4, "자동 연구 루프", "7단계를 차례로 돌고, 반복이 끝날 때마다 사람의 검토에서 멈춥니다.")
    w, h, gap, x0, y = 3.12, 2.9, 0.56, 0.6, 4.6
    for i, (_, title, detail, kind) in enumerate(STAGES):
        x = x0 + i * (w + gap)
        color, face, _ = STYLE[kind]
        box(ax, x, y, w, h, face)
        ax.text(x + w / 2, y + 2.4, str(i + 1), fontsize=10, fontweight="bold", color=color, ha="center", va="center")
        ax.text(x + w / 2, y + 1.75, title, fontsize=13, fontweight="bold", ha="center", va="center")
        ax.text(x + w / 2, y + 0.75, detail, fontsize=9, color=MUTED, ha="center", va="center", linespacing=1.45)
        if i:
            arrow(ax, (x - gap + 0.06, y + h / 2), (x - 0.06, y + h / 2))

    # Human review under the last stage, and the way back to stage 1.
    ry, rh, mid = 1.6, 2.0, x + w / 2
    box(ax, x, ry, w, rh, AMBER_BG)
    ax.text(mid, ry + 1.35, "사람 검토", fontsize=13, fontweight="bold", color=AMBER, ha="center", va="center")
    ax.text(mid, ry + 0.6, "다음 반복 또는 종료", fontsize=9, color=MUTED, ha="center", va="center")
    arrow(ax, (mid, y - 0.1), (mid, ry + rh + 0.1))
    back, first = ry + rh / 2, x0 + w / 2
    ax.plot([x - 0.1, first, first], [back, back, y - 0.3], color=LINE, lw=1.5, solid_joinstyle="round", snap=False)
    arrow(ax, (first, back), (first, y - 0.1))
    ax.text((first + x) / 2, back + 0.45, "자기 점검이 낸 검색어와 피드백으로 다시 설계", fontsize=10.5,
            color=MUTED, ha="center", va="center")

    for lx, kind in zip((0.6, 3.6, 7.4), ("llm", "net", "local")):
        color, _, label = STYLE[kind]
        ax.plot(lx + 0.15, 0.7, "o", color=color, ms=6)
        ax.text(lx + 0.5, 0.7, label, fontsize=10, color=MUTED, va="center")
    save(fig, "research-loop.png")


if __name__ == "__main__":
    architecture()
    research_loop()
