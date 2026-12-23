"""Render the README benchmark charts from the B1-B4 result files.

Usage: python docs/images/make_charts.py
"""
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager

OUT = Path(__file__).resolve().parent
BENCH = OUT.parents[1] / "evals" / "research_bench"
DPI = 160

TEAL, GRAY, CORAL = "#0f766e", "#9ca3af", "#fbe3de"
TEAL_LIGHT = "#99d1c9"
TEAL_MID = "#5eada4"
INK, MUTED, GRID = "#111827", "#6b7280", "#e5e7eb"

installed = {f.name for f in font_manager.fontManager.ttflist}
FONT = next((f for f in ("Malgun Gothic", "NanumGothic", "Noto Sans CJK KR", "AppleGothic")
             if f in installed), None)
if FONT is None:
    raise SystemExit("A Korean-capable font is required (e.g. Malgun Gothic).")

plt.rcParams.update({
    "font.family": FONT, "font.size": 11, "axes.unicode_minus": False,
    "figure.facecolor": "white", "axes.facecolor": "white",
    "axes.edgecolor": "#d1d5db", "axes.labelcolor": MUTED,
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.axisbelow": True, "grid.color": GRID, "grid.linewidth": 0.8,
    "text.color": INK, "xtick.color": INK, "ytick.color": INK,
    "xtick.major.size": 0, "ytick.major.size": 0, "legend.frameon": False,
})

DEFECT_B1 = [("wrong_page", "잘못된\n페이지"), ("altered_claim_number", "주장 수치\n변조"),
             ("fabricated_quote", "가짜\n인용문"), ("overclaim", "과장된\n주장")]
DEFECT_B2 = {"extrapolation": "과도한 외삽 (C3)", "missing_baseline": "기준선 누락 (C4)",
             "unfalsifiable": "반증 불가 (C5)", "infeasible": "실행 불가 (C6)",
             "ignored_counterevidence": "반대 증거 무시 (C7)"}
SURVEYS = {
    "Efficient Transformers: A Survey": "효율적\n트랜스포머",
    "Retrieval-Augmented Generation for Large Language Models: A Survey": "검색 증강\n생성(RAG)",
    "Knowledge Distillation: A Survey": "지식 증류",
    "A Survey on Vision Transformer": "비전\n트랜스포머",
    "Parameter-Efficient Fine-Tuning for Large Models: A Comprehensive Survey": "파라미터\n효율 튜닝",
    "A Survey on Evaluation of Large Language Models": "LLM 평가",
}
WORKERS = [("paper-analyst", "논문 분석"), ("literature-scout", "문헌 탐색"),
           ("citation-checker", "인용 검사"), ("hypothesis-builder", "가설 작성"),
           ("verifier", "검증자")]
STAGES = [("planning", "계획"), ("literature_search", "문헌 검색"), ("close_reading", "정독"),
          ("hypothesis", "가설"), ("verification", "검증")]


# Re-measured on 2026-12-23: B2 after the verifier's C7 severity rule was added,
# B3 after backward citation chaining was added to literature search.
DATES = {"verifier": "2026-12-23", "literature": "2026-12-23"}

# B3 arms: (result key, prefix in "mean", color, legend label).
LIT_ARMS = [("baseline_topic_search", "baseline", GRAY, "주제어 검색"),
            ("agent", "agent", TEAL_MID, "에이전트 (키워드)"),
            ("agent_chained", "agent_chained", TEAL, "에이전트 + 인용 연쇄")]
LIT_METRICS = [("precision_at_20", "precision@20"), ("core_recall_at_20", "핵심 회수율")]


def load(name):
    path = BENCH / name / "results" / f"result-{DATES.get(name, '2026-12-21')}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def figure(width_px, height_px, title, subtitle, head_in=0.85, **kw):
    w, h = width_px / DPI, height_px / DPI
    fig = plt.figure(figsize=(w, h), dpi=DPI, layout="constrained", **kw)
    fig.get_layout_engine().set(rect=(0.01, 0.01, 0.98, 0.98 - head_in / h),
                                w_pad=0.08, h_pad=0.08, wspace=0.06, hspace=0.06)
    fig.text(0.02, 1 - 0.14 / h, title, fontsize=17, fontweight="bold", va="top")
    fig.text(0.02, 1 - 0.50 / h, subtitle, fontsize=11, color=MUTED, va="top")
    return fig


def panel_title(ax, title, subtitle, lines=1):
    ax.set_title(title, loc="left", fontsize=13, fontweight="bold",
                 pad=12 + 15 * lines)
    ax.annotate(subtitle, (0, 1), xycoords="axes fraction", xytext=(0, 7),
                textcoords="offset points", fontsize=10, color=MUTED, va="bottom")


def pct_axis(ax, top=130):
    ax.set_ylim(0, top)
    ax.set_yticks(range(0, 101, 25), [f"{v}%" for v in range(0, 101, 25)])
    ax.grid(axis="y")
    ax.spines["left"].set_visible(False)


def grouped(ax, labels, base, agent, base_text, agent_text, names, size=10.5):
    xs = range(len(labels))
    for offset, values, texts, color, name in (
            (-0.2, base, base_text, GRAY, names[0]), (0.2, agent, agent_text, TEAL, names[1])):
        ax.bar([x + offset for x in xs], values, 0.37, color=color, label=name)
        for x, v, t in zip(xs, values, texts):
            ax.text(x + offset, v + 2, t, ha="center", va="bottom", fontsize=size)
    ax.set_xticks(list(xs), labels)
    pct_axis(ax)


def legend(ax, **kw):
    ax.legend(loc="upper right", ncols=2, fontsize=10, handlelength=1.0,
              borderaxespad=0.0, columnspacing=1.0, **kw)


def citation_scores(ax, data):
    base, agent = data["baseline_string_match"], data["agent_score"]
    get = [lambda s: s["accuracy"], lambda s: s["invalid_detection"]["f1"],
           lambda s: s["invalid_detection"]["recall"]]
    b = [100 * g(base) for g in get]
    a = [100 * g(agent) for g in get]
    grouped(ax, ["정확도", "F1", "재현율"], b, a, [f"{v:.0f}%" for v in b],
            [f"{v:.0f}%" for v in a], ("문자열 일치", "에이전트"))
    legend(ax)


def citation_types(ax, data):
    base = data["baseline_string_match"]["by_type"]
    agent = data["agent_score"]["by_type"]
    rate = lambda t, k: 100 * t[k]["correct"] / t[k]["total"]
    frac = lambda t, k: f"{t[k]['correct']}/{t[k]['total']}"
    keys = [k for k, _ in DEFECT_B1]
    grouped(ax, [n for _, n in DEFECT_B1], [rate(base, k) for k in keys],
            [rate(agent, k) for k in keys], [frac(base, k) for k in keys],
            [frac(agent, k) for k in keys], ("문자열 일치", "에이전트"), size=9)
    legend(ax)


def verifier_bars(ax, data):
    rows = sorted(data["summary"]["by_defect"].items(),
                  key=lambda kv: -kv[1]["target_worse_than_base"] / kv[1]["total"])
    for y, (key, d) in enumerate(rows):
        n, total = d["target_worse_than_base"], d["total"]
        share = 100 * n / total
        ax.barh(y, share, 0.6, color=TEAL)
        ax.barh(y, 100 - share, 0.6, left=share, color=CORAL)
        ax.text(102, y, f"{n}/{total}", va="center", fontsize=11,
                color=INK, fontweight="bold")
        if n == 0:
            ax.text(50, y, "하나도 탐지하지 못함", va="center", ha="center",
                    fontsize=10.5, color="#9f2d16")
    ax.set_yticks(range(len(rows)), [DEFECT_B2[k] for k, _ in rows])
    ax.invert_yaxis()
    ax.set_xlim(0, 112)
    ax.set_xticks(range(0, 101, 25), [f"{v}%" for v in range(0, 101, 25)])
    ax.grid(axis="x")
    ax.spines["left"].set_visible(False)


def three_arms(ax, labels, series, size):
    """series: one list of percentages per LIT_ARMS entry, aligned with labels."""
    xs = range(len(labels))
    for offset, values, (_, _, color, name) in zip((-0.28, 0, 0.28), series, LIT_ARMS):
        ax.bar([x + offset for x in xs], values, 0.27, color=color, label=name)
        for x, v in zip(xs, values):
            ax.text(x + offset, v + 1.5, f"{v:.0f}", ha="center", va="bottom", fontsize=size)
    ax.set_xticks(list(xs), labels)


def literature_means(data, metric):
    return [100 * data["mean"][f"{prefix}_{metric}"] for _, prefix, _, _ in LIT_ARMS]


def literature_summary(data):
    return " · ".join(
        f"{name} " + " → ".join(f"{v:.0f}%" for v in literature_means(data, metric))
        for metric, name in LIT_METRICS)


def literature_overview(ax, data):
    means = [literature_means(data, metric) for metric, _ in LIT_METRICS]
    three_arms(ax, [name for _, name in LIT_METRICS], list(zip(*means)), 10.5)
    pct_axis(ax)
    ax.legend(loc="upper right", ncols=3, fontsize=9, handlelength=1.0,
              borderaxespad=0.0, columnspacing=0.8, handletextpad=0.5)


def literature_surveys(ax, data, metric):
    rows = data["surveys"]
    labels = [SURVEYS[r["survey"]] for r in rows] + ["평균"]
    series = [[100 * r[key][metric] for r in rows] + [mean]
              for (key, _, _, _), mean in zip(LIT_ARMS, literature_means(data, metric))]
    three_arms(ax, labels, series, 8.5)
    pct_axis(ax, top=108)
    ax.axvline(len(rows) - 0.5, color="#d1d5db", linewidth=1, linestyle=(0, (4, 3)))
    ax.set_xlim(-0.55, len(rows) + 0.55)
    ax.tick_params(axis="x", labelsize=9)


def worker_bars(ax, data):
    calls = data["summary"]["worker_calls"]
    values = [calls.get(k, 0) for k, _ in WORKERS]
    ax.barh(range(len(WORKERS)), values, 0.6, color=TEAL)
    for y, v in enumerate(values):
        ax.text(v + 0.3, y, f"{v}회", va="center", fontsize=11)
    ax.set_yticks(range(len(WORKERS)), [n for _, n in WORKERS])
    ax.invert_yaxis()
    ax.set_xlim(0, max(values) * 1.16)
    ax.grid(axis="x")
    ax.spines["left"].set_visible(False)


def stage_matrix(ax, data):
    runs = data["runs"]
    order = [k for k, _ in STAGES]
    for y, run in enumerate(runs):
        last = order.index(run["furthest_stage"])
        ax.plot([0, last], [y, y], color=TEAL_LIGHT, linewidth=5, solid_capstyle="round")
        ax.scatter(range(last + 1), [y] * (last + 1), s=110, color=TEAL,
                   edgecolors="white", linewidths=1.5, zorder=3)
    ax.set_xticks(range(len(STAGES)), [n for _, n in STAGES])
    ax.set_yticks(range(len(runs)), [r["id"] for r in runs])
    ax.set_xlim(-0.35, len(STAGES) - 0.65)
    ax.set_ylim(len(runs) - 0.5, -0.5)
    for side in ("left", "bottom"):
        ax.spines[side].set_visible(False)


def save(fig, name):
    fig.savefig(OUT / name, dpi=DPI)
    plt.close(fig)
    print(OUT / name)


def main():
    b1, b2, b3, b4 = (load(n) for n in ("citation", "verifier", "literature", "e2e"))
    s1, s2, s4 = b1["agent_score"], b2["summary"], b4["summary"]
    base1 = b1["baseline_string_match"]
    reached = s4["furthest_stage_counts"].get("verification", 0)
    resumes = s4["mean_human_resumes"]
    openalex = sum(r["openalex_requests"] for r in b4["runs"])
    verifier_calls = s4["worker_calls"].get("verifier", 0)

    fig = figure(1600, 1240, "연구 에이전트 벤치마크 B1–B4",
                 f"{b1['date']} 실행 (B2·B3는 {b2['date']} 재측정) · 청록 = 에이전트, 회색 = 비교 기준선, 산호색 = 놓친 결함",
                 head_in=0.95)
    axes = fig.subplots(2, 2)
    citation_scores(axes[0, 0], b1)
    panel_title(axes[0, 0], "B1 · 인용 감사",
                f"{b1['items']}개 항목 · 오경보율 에이전트 {100 * s1['false_alarm_rate_on_valid']:.0f}%, "
                f"기준선 {100 * base1['false_alarm_rate_on_valid']:.0f}%")
    verifier_bars(axes[0, 1], b2)
    panel_title(axes[0, 1], "B2 · 검증자 결함 탐지",
                f"쌍 비교에서 대상 기준이 나빠진 비율 · 전체 {100 * s2['paired_target_detection_rate']:.0f}%")
    literature_overview(axes[1, 0], b3)
    panel_title(axes[1, 0], f"B3 · 문헌 검색 (서베이 {len(b3['surveys'])}편 평균)",
                literature_summary(b3))
    worker_bars(axes[1, 1], b4)
    panel_title(axes[1, 1], "B4 · 종단 실행의 작업자 호출",
                f"{s4['topics']}개 주제 중 {reached}개가 검증 단계 도달 · 주제당 사람 재개 {resumes:.0f}회")
    save(fig, "bench-overview.png")

    fig = figure(1200, 780, "B1 · 인용 감사: 에이전트 vs 문자열 일치",
                 f"논문 {b1['papers']}편, {b1['items']}개 항목에서 잘못된 인용을 가려내는 성능")
    left, right = fig.subplots(1, 2, width_ratios=[1, 1.75])
    citation_scores(left, b1)
    panel_title(left, "전체 지표", "F1·재현율은 '잘못된 인용' 탐지 기준")
    citation_types(right, b1)
    valid = s1["by_type"]["valid"]
    panel_title(right, "결함 유형별 탐지",
                f"정상 인용 통과: 에이전트 {valid['correct']}/{valid['total']}, 기준선 "
                f"{base1['by_type']['valid']['correct']}/{base1['by_type']['valid']['total']}")
    save(fig, "bench-citation.png")

    fig = figure(1200, 720, "B2 · 검증자가 심어 둔 결함을 잡는가",
                 f"카드 {s2['n_cards']}장 · 원본보다 대상 기준 판정이 나빠지면 탐지 · "
                 f"전체 {100 * s2['paired_target_detection_rate']:.0f}%")
    ax = fig.subplots()
    verifier_bars(ax, b2)
    ax.set_xlabel(f"최종 권고가 fail인 비율: 결함 카드 {100 * s2['flawed_recommendation_fail_rate']:.0f}% · "
                  f"원본 카드 {100 * s2['base_recommendation_fail_rate']:.0f}%   "
                  f"(원본 카드 통과율 {100 * s2['base_pass_rate']:.0f}%)", labelpad=10)
    save(fig, "bench-verifier.png")

    fig = figure(1800, 860, "B3 · 문헌 검색: 인용 연쇄 탐색 추가", literature_summary(b3),
                 head_in=1.15)
    left, right = fig.subplots(1, 2)
    literature_surveys(left, b3, "precision_at_20")
    panel_title(left, "(a) precision@20 (%)", "상위 20편 중 해당 서베이가 인용한 논문의 비율")
    literature_surveys(right, b3, "core_recall_at_20")
    panel_title(right, "(b) 핵심 논문 회수율 (%)",
                "서베이 참고문헌 중 피인용 상위 20편을 상위 20편 안에 찾은 비율")
    handles, names = left.get_legend_handles_labels()
    fig.legend(handles, names, loc="upper left", bbox_to_anchor=(0.012, 1 - 0.74 / (860 / DPI)),
               ncols=3, fontsize=10.5, handlelength=1.0, columnspacing=1.4)
    save(fig, "bench-literature.png")

    fig = figure(1200, 720, "B4 · 여러 주제 종단 실행",
                 f"{s4['topics']}개 주제 · 주제당 사람 재개 {resumes:.0f}회 · "
                 f"OpenAlex 요청 총 {openalex}회")
    left, right = fig.subplots(1, 2, width_ratios=[1, 1.2])
    worker_bars(left, b4)
    panel_title(left, "작업자 호출 수", f"총 {sum(s4['worker_calls'].values())}회")
    stage_matrix(right, b4)
    panel_title(right, "주제별 도달 단계",
                f"{reached}/{s4['topics']} 검증 단계 도달 · 검증자 호출은 {verifier_calls}회")
    save(fig, "bench-e2e.png")


if __name__ == "__main__":
    main()
