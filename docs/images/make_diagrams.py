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


WORKERS = [("literature-scout", "문헌 탐색"), ("paper-analyst", "논문 정독"), ("citation-checker", "인용 대조"),
           ("hypothesis-builder", "가설 작성"), ("verifier", "독립 검증"), ("lesson-curator", "교훈 정리")]


def architecture():
    fig, ax = plt.subplots(figsize=(13.2, 6.9))
    ax.set_xlim(0, 26.4)
    ax.set_ylim(0, 13.8)
    ax.axis("off")
    ax.text(0.4, 13.3, "시스템 구조", fontsize=18, fontweight="bold", va="center")
    ax.text(0.4, 12.5, "에이전트와 웹 앱은 같은 로컬 API를 거칩니다. 자료는 이 PC에 저장하고, 문헌 검색은 로컬 API가 보냅니다.",
            fontsize=11, color=MUTED, va="center")

    def node(x, y, w, h, title, detail, edge, face, size=13):
        box(ax, x, y, w, h, edge, face)
        ax.text(x + w / 2, y + h / 2 + 0.19 * h, title, fontsize=size, fontweight="bold", ha="center", va="center")
        ax.text(x + w / 2, y + h / 2 - 0.22 * h, detail, fontsize=9.5, color=MUTED, ha="center", va="center")

    # Claude Code group: the lead delegates to six workers.
    box(ax, 0.4, 4.9, 12.6, 6.7, TEAL_LIGHT, "#f6fbfa")
    ax.text(0.8, 11.05, "Claude Code", fontsize=11, fontweight="bold", color=TEAL, va="center")
    node(0.8, 6.85, 3.3, 2.2, "research-lead", "연구 총괄", TEAL, TEAL_BG)
    ax.text(8.9, 11.05, "읽기 전용 워커 6", fontsize=10, color=MUTED, ha="center", va="center")
    for i, (name, role) in enumerate(WORKERS):
        node(5.3 + (i % 2) * 3.75, 8.95 - (i // 2) * 1.85, 3.5, 1.6, name, role, TEAL, "white", size=10)
    arrow(ax, (4.1, 7.95), (5.2, 7.95), color=TEAL)
    ax.text(4.62, 8.35, "위임", fontsize=9.5, color=TEAL, ha="center", va="center")

    # Person and web app.
    node(0.8, 0.9, 3.3, 2.2, "사용자", "연구자", AMBER, AMBER_BG)
    node(8.3, 0.9, 4.3, 2.2, "웹 앱", "apps/web", GRAY, GRAY_BG)
    arrow(ax, (4.1, 2.0), (8.3, 2.0), color=AMBER)
    ax.text(6.2, 2.4, "승인 · 지침", fontsize=10, color=AMBER, ha="center", va="center")
    arrow(ax, (2.45, 3.1), (2.45, 6.85), color=AMBER)
    ax.text(2.7, 4.0, "/research 주제", fontsize=10, color=AMBER, va="center")

    # MCP, API, storage, outside.
    node(14.9, 7.05, 3.7, 2.2, "프로젝트 MCP", "services/mcp", TEAL, TEAL_BG)
    node(14.9, 0.9, 3.7, 2.2, "로컬 API", "FastAPI · SQLite", GRAY, GRAY_BG)
    arrow(ax, (13.0, 8.15), (14.9, 8.15), color=TEAL, style="<|-|>")
    ax.text(13.95, 8.55, "stdio", fontsize=9.5, color=TEAL, ha="center", va="center")
    arrow(ax, (16.75, 7.05), (16.75, 3.1), color=MUTED, style="<|-|>")
    arrow(ax, (12.6, 2.0), (14.9, 2.0), color=MUTED, style="<|-|>")
    node(21.6, 0.9, 4.4, 2.2, "data/", "PDF · DB · 비밀키", GRAY, GRAY_BG)
    arrow(ax, (18.6, 2.0), (21.6, 2.0), color=MUTED, style="<|-|>")
    ax.text(20.1, 2.4, "이 PC에만 저장", fontsize=9.5, color=MUTED, ha="center", va="center")
    node(21.6, 7.05, 4.4, 2.2, "OpenAlex · arXiv", "외부 공개 문헌", BLUE, BLUE_BG)
    ax.plot([18.0, 18.0, 20.0], [3.1, 5.1, 5.1], color=BLUE, lw=1.6)
    ax.plot([20.0, 23.8], [5.1, 5.1], color=BLUE, lw=1.6)
    arrow(ax, (23.8, 5.1), (23.8, 7.05), color=BLUE)
    ax.text(20.9, 5.5, "미리보기와 같은 요청만", fontsize=10, color=BLUE, ha="center", va="center")

    fig.savefig(OUT / "architecture.png", dpi=DPI, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def research_loop():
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
    architecture()
    research_loop()
