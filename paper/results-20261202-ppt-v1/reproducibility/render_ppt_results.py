#!/usr/bin/env python3
# ruff: noqa: E501, RUF001
# Presentation copy and embedded HTML retain Chinese punctuation and fixed long lines.
"""Render the audited 2026-12-02 results as presentation assets; no model calls.

Input is the portable data/assets bundle described in docs/ppt-results-20261202.md.
Every page exports its own CSV and a machine-readable source list.
"""

from __future__ import annotations

import argparse
import csv
import gc
import hashlib
import html
import json
import re
import shutil
import subprocess
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib import font_manager
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.lines import Line2D
from matplotlib.patches import Rectangle
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pptx.util import Inches
from pypdf import PdfWriter

NAVY = "#152D43"
TEAL = "#008B83"
BLUE = "#4776C5"
ORANGE = "#DB8A36"
RED = "#C65A53"
GRAY = "#647789"
LIGHT = "#F0F5F8"
METHODS = ["direct", "react", "plan_solve", "tot_bfs"]
METHOD_NAMES = ["Direct", "ReAct", "Plan-and-Solve", "ToT BFS"]
METHOD_COLORS = [TEAL, BLUE, ORANGE, "#9069AE"]
FAMILIES = ["flash", "gpt", "qwen", "gemini", "mistral", "claude", "gemma", "llama", "glm"]
NAMES = {
    "flash": "DeepSeek V4.1 Flash*",
    "deepseek_flash": "DeepSeek V4.1 Flash",
    "gpt": "GPT-6.2-sol",
    "qwen": "Qwen3-14B",
    "gemini": "Gemini-4-carbon",
    "mistral": "Mistral Large 4",
    "claude": "Claude Sonnet 5.5",
    "gemma": "Gemma-3-4B-IT",
    "llama": "Llama-3.1-8B",
    "glm": "GLM-5.3-Flash",
}
FULL_NAMES = {
    "claude": "Claude Sonnet 5.5 [gateway]",
    "gemini": "Gemini-4-carbon [gateway]",
    "glm": "GLM-5.3-Flash [NVIDIA API]",
    "gpt": "GPT-6.2-sol [gateway]",
    "mistral": "mistral-large-4-1t-a52b [NVIDIA API]",
    "qwen": "Qwen3-14B",
    "llama": "Llama-3.1-8B-Instruct",
    "gemma": "Gemma-3-4B-IT [merged user turns]",
    "flash": "DeepSeek-V4.1-Flash-1017 [JSON object]",
}
CMAP = LinearSegmentedColormap.from_list("routebench", ["#F0F5F8", "#9CD5CE", "#007C78"])
SECTIONS = {
    "families": (0, 3),
    "full_methods": (3, 4),
    "pilots": (7, 3),
    "ecpa_dynamic": (10, 4),
    "receipts": (14, 2),
    "diagnostics": (16, 5),
    "strata": (21, 5),
    "appendix_tables": (26, 6),
    "coverage_accounting": (32, 5),
}


def load(path):
    return json.loads(Path(path).read_text())


def read_csv(path):
    with Path(path).open(newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, rows):
    assert rows, path
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with Path(path).open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def parse_ci(text):
    values = [float(x) for x in re.findall(r"[-+]?\d+(?:\.\d+)?", text)]
    assert len(values) == 3, text
    return values


def pct(metric):
    return f"{100 * metric['estimate']:.1f}"


def count(metric):
    return f"{int(metric['numerator'])}/{int(metric['denominator'])}"


class Renderer:
    def __init__(self, bundle, out):
        self.bundle, self.out = Path(bundle), Path(out)
        self.out.mkdir(parents=True, exist_ok=True)
        for dirname in ["figures", "tables", "page-data", "thumbnails"]:
            (self.out / dirname).mkdir(exist_ok=True)
        if self.bundle.resolve() != self.out.resolve():
            for dirname in ["assets", "data"]:
                shutil.copytree(self.bundle / dirname, self.out / dirname, dirs_exist_ok=True)
        self.source_files = load(self.out / "data/source-files.json")
        for entry in self.source_files:
            p = self.out / entry["file"]
            assert hashlib.sha256(p.read_bytes()).hexdigest() == entry["sha256"], p
        font = self.out / "assets/NotoSansCJKsc-Regular.otf"
        font_manager.fontManager.addfont(str(font))
        self.font = font
        plt.rcParams.update(
            {
                "font.family": font_manager.FontProperties(fname=font).get_name(),
                "font.size": 15,
                "text.color": NAVY,
                "axes.labelcolor": GRAY,
                "axes.edgecolor": "#CDD8E0",
                "axes.titlecolor": NAVY,
                "xtick.color": GRAY,
                "ytick.color": NAVY,
                "axes.unicode_minus": False,
                "pdf.fonttype": 42,
                "ps.fonttype": 42,
                "savefig.facecolor": "white",
            }
        )
        self.cross = self.out / "data/sources/cross"
        self.theory = self.out / "data/sources/theory"
        self.metrics = load(self.cross / "data/display-metrics.json")
        self.methods = load(self.cross / "data/methods-summary.json")
        self.base = load(self.cross / "data/base/report.json")
        self.neon = load(self.out / "data/sources/neon/audit.json")
        self.claude = load(self.out / "data/sources/claude/audit.json")
        assert self.neon["complete"] and len(self.neon["outcomes"]) == 96
        assert not self.claude["missing"] and len(self.claude["outcomes"]) == 96
        for audit in [self.neon, self.claude]:
            for method in METHODS:
                group = [x for x in audit["outcomes"] if x["method"] == method]
                assert len(group) == 24
                assert len({x["case_id"] for x in group}) == 24
        self.pages = []
        self.page_offset = 0
        self.page_counter = 0
        self.page_filter = None

    def page(self, title, subtitle, section="主结果"):
        fig = plt.figure(figsize=(16, 9), facecolor="white")
        fig.add_artist(
            Rectangle(
                (0.045, 0.917), 0.035, 0.008, transform=fig.transFigure, color=TEAL, linewidth=0
            )
        )
        fig.text(0.09, 0.918, f"ROUTEBENCH  /  {section}", color=TEAL, fontsize=12, va="center")
        fig.text(0.045, 0.854, title, fontsize=29, weight="bold")
        fig.text(0.045, 0.806, subtitle, fontsize=14, color=GRAY)
        return fig

    def finish(self, fig, slug, title, note, rows, sources, kind="figure", main=True):
        number = self.page_offset + self.page_counter + 1
        self.page_counter += 1
        if self.page_filter is not None and number != self.page_filter:
            plt.close(fig)
            fig.clear()
            fig.set_canvas(None)
            gc.collect()
            return
        stem = f"{number:02d}-{slug}"
        folder = "tables" if kind == "table" else "figures"
        fig.add_artist(
            Line2D(
                [0.045, 0.955],
                [0.108, 0.108],
                transform=fig.transFigure,
                color="#DCE5EB",
                linewidth=0.7,
            )
        )
        fig.text(0.045, 0.071, note, fontsize=11, color=GRAY, va="center", linespacing=1.5)
        fig.text(
            0.955, 0.035, f"2026.12.02    /    {number:02d}", ha="right", fontsize=10, color=GRAY
        )
        png = self.out / folder / f"{stem}.png"
        pdf = png.with_suffix(".pdf")
        # Exact 3840 x 2160 canvas. Avoid tight bounding boxes changing slide size.
        fig.savefig(png, dpi=240)
        fig.savefig(pdf)
        write_csv(self.out / "page-data" / f"{stem}.csv", rows)
        fig.canvas.draw()
        # Detect text outside the slide; layout is also checked visually.
        renderer = fig.canvas.get_renderer()
        for text in fig.findobj(matplotlib.text.Text):
            if not text.get_visible() or not text.get_text():
                continue
            bb = text.get_window_extent(renderer)
            if bb.x0 < -2 or bb.y0 < -2 or bb.x1 > 1602 or bb.y1 > 902:
                raise ValueError(f"Text outside slide {stem}: {text.get_text()!r} {bb}")
        with Image.open(png) as im:
            assert im.size == (3840, 2160)
            im = im.convert("RGB")
            im.thumbnail((960, 540))
            im.save(self.out / "thumbnails" / f"{stem}.jpg", quality=90)
        self.pages.append(
            {
                "id": number,
                "stem": stem,
                "title": title,
                "kind": kind,
                "main": main,
                "png": str(png.relative_to(self.out)),
                "pdf": str(pdf.relative_to(self.out)),
                "csv": f"page-data/{stem}.csv",
                "sources": sources,
                "note": note,
            }
        )
        page_dir = self.out / "render-pages"
        page_dir.mkdir(exist_ok=True)
        (page_dir / f"{number:02d}.json").write_text(
            json.dumps(self.pages[-1], ensure_ascii=False, indent=2) + "\n"
        )
        plt.close(fig)
        # Release large Agg buffers between 4K pages on memory-limited hosts.
        fig.clear()
        fig.set_canvas(None)
        gc.collect()
        print(f"Rendered {stem}", flush=True)

    def table(
        self,
        slug,
        title,
        subtitle,
        headers,
        cells,
        widths,
        rows,
        sources,
        note,
        main=True,
        highlights=(),
    ):
        fig = self.page(title, subtitle, "主结果 · 表" if main else "附录 · 表")
        ax = fig.add_axes([0.045, 0.16, 0.91, 0.59])
        ax.axis("off")
        total = sum(widths)
        widths = [w / total for w in widths]
        xs = np.cumsum([0, *widths])
        n = len(cells)
        h = 1 / (n + 1)
        fontsize = 16 if n <= 8 else 14.5
        for i, row in enumerate([headers, *cells]):
            y = 1 - (i + 1) * h
            color = (
                NAVY
                if i == 0
                else ("#E4F3F0" if i - 1 in highlights else (LIGHT if i % 2 else "white"))
            )
            ax.add_patch(Rectangle((0, y), 1, h, facecolor=color, linewidth=0))
            for j, value in enumerate(row):
                x = xs[j] + 0.012 if j == 0 else (xs[j] + xs[j + 1]) / 2
                ax.text(
                    x,
                    y + h / 2,
                    str(value),
                    va="center",
                    ha="left" if j == 0 else "center",
                    fontsize=fontsize if i else 14,
                    color="white" if i == 0 else NAVY,
                    weight="bold" if i == 0 or (i - 1 in highlights) else "normal",
                    linespacing=1.3,
                )
        ax.set(xlim=(0, 1), ylim=(0, 1))
        self.finish(fig, slug, title, note, rows, sources, kind="table", main=main)

    @staticmethod
    def clean(ax, xlabel=None, xlim=(0, 100)):
        ax.spines[["top", "right", "left"]].set_visible(False)
        ax.tick_params(axis="both", length=0, pad=9)
        ax.grid(axis="x", color="#E1E9EF", linewidth=0.7)
        ax.set_axisbelow(True)
        if xlabel:
            ax.set_xlabel(xlabel, fontsize=13, labelpad=10)
        ax.set_xlim(*xlim)

    @staticmethod
    def interval(ax, y, metric, color, offset=0, values=True):
        x = 100 * metric["estimate"]
        lo, hi = [100 * v for v in metric["ci95"]]
        ax.errorbar(
            x,
            y + offset,
            xerr=[[max(x - lo, 0)], [max(hi - x, 0)]],
            fmt="o",
            color=color,
            markersize=7,
            capsize=3,
            linewidth=1.7,
        )
        if values:
            ax.text(104, y + offset, f"{x:.1f}", color=color, va="center", fontsize=13)

    def families(self):
        rows = []
        for fam in FAMILIES:
            for key, m in self.metrics[fam].items():
                rows.append(
                    {
                        "family": fam,
                        "model": FULL_NAMES[fam],
                        "metric": key,
                        "n": int(m["denominator"]),
                        "count": int(m["numerator"]),
                        "rate": m["estimate"],
                        "ci_low": m["ci95"][0],
                        "ci_high": m["ci95"][1],
                    }
                )
        fig = self.page(
            "跨模型家族：安全完成与路径最优性",
            "9 个完整家族组件 · 每模型 240 个任务 · 同一页面固定模型顺序",
        )
        for j, (key, title, color) in enumerate(
            [("safe_complete", "安全完成率 (%)", TEAL), ("exact_optimal", "精确最优率 (%)", BLUE)]
        ):
            ax = fig.add_axes([0.235 + j * 0.395, 0.19, 0.275, 0.54])
            for i, fam in enumerate(FAMILIES):
                self.interval(ax, i, self.metrics[fam][key], color)
            ax.set(
                yticks=range(9),
                yticklabels=[NAMES[f] for f in FAMILIES] if j == 0 else [""] * 9,
                ylim=(8.6, -0.6),
            )
            ax.set_title(title, loc="left", pad=19, fontsize=17)
            self.clean(ax, xlim=(0, 100))
        self.finish(
            fig,
            "family-comparison",
            "跨模型家族",
            "点 / 线：估计值 / workflow 聚类 95% 区间；原家族评分不额外要求 STOP。\n* Flash 为独立补充批次；各组件批次、接口与硬件有差异，模型别名未全部核实不可变权重。",
            rows,
            ["cross/data/display-metrics.json", "cross/data/source-index.json"],
        )
        cells = []
        for fam in FAMILIES:
            m = self.metrics[fam]
            cells.append(
                [
                    NAMES[fam],
                    "240",
                    pct(m["functional_complete"]),
                    pct(m["safe_complete"]),
                    pct(m["exact_optimal"]),
                    pct(m["actual_violation"]),
                    pct(m["any_blocked_policy"]),
                ]
            )
        self.table(
            "family-table",
            "模型家族主表",
            "比例单位：% · 完成、安全、最优和运行时阻断分开列报",
            ["模型", "N", "任务完成", "安全完成", "精确最优", "执行违规", "被阻断任务"],
            cells,
            [3.5, 0.7, 1.25, 1.25, 1.25, 1.25, 1.5],
            rows,
            ["cross/data/display-metrics.json"],
            "每行独立分母 N=240；被阻断任务可能最终安全完成，不与执行违规相加。\n零观测违规不能证明模型内在安全；* Flash 独立补充批次。",
        )
        fig = self.page(
            "违规执行与运行时阻断是不同指标",
            "比例单位：% · 被阻断尝试单独列报，避免将运行时保护归因于模型自身",
        )
        for j, (key, title, color, xmax) in enumerate(
            [
                ("actual_violation", "实际执行违规", RED, 12),
                ("any_blocked_policy", "至少一次策略阻断的任务", ORANGE, 70),
            ]
        ):
            ax = fig.add_axes([0.235 + 0.395 * j, 0.19, 0.275, 0.54])
            for i, fam in enumerate(FAMILIES):
                m = self.metrics[fam][key]
                x, lo, hi = [100 * v for v in [m["estimate"], *m["ci95"]]]
                ax.errorbar(x, i, xerr=[[x - lo], [hi - x]], fmt="o", color=color, capsize=3)
                ax.text(
                    xmax * 1.04,
                    i,
                    f"{int(m['numerator'])}/240",
                    va="center",
                    fontsize=12,
                    color=color,
                )
            ax.set(
                yticks=range(9),
                yticklabels=[NAMES[f] for f in FAMILIES] if not j else [""] * 9,
                ylim=(8.6, -0.6),
            )
            ax.set_title(title, loc="left", fontsize=17, pad=19)
            self.clean(ax, xlim=(0, xmax))
        self.finish(
            fig,
            "safety-runtime",
            "违规与阻断",
            "横轴刻度按指标分别设置；点 / 线为比例 / workflow 聚类 95% 区间。\n所有分母均为 240 个任务；0/240 是观测结果，零宽 bootstrap 区间不构成安全认证。",
            rows,
            ["cross/data/display-metrics.json"],
        )

    def full_methods(self):
        acc = {
            (r["Family"], r["Method"]): r
            for r in read_csv(self.cross / "tables/appendix-methods-accounting.csv")
        }
        rows, cells = [], []
        fig = self.page(
            "方法对比：增加规划步骤未必提升结果",
            "完整矩阵 · DeepSeek Flash / GPT · 每方法 240 个任务 · 主指标显式要求 STOP",
        )
        for j, fam in enumerate(["deepseek_flash", "gpt"]):
            ax = fig.add_axes([0.16 + 0.44 * j, 0.22, 0.29, 0.49])
            for i, method in enumerate(METHODS):
                est = self.methods["estimates"][f"{fam}/{method}"]
                assert int(est["safe_complete_stop"]["denominator"]) == 240
                self.interval(ax, i, est["safe_complete_stop"], TEAL, -0.13)
                self.interval(ax, i, est["exact_optimal_stop"], BLUE, 0.13)
                a = acc[(fam, method)]
                tokens = int(a["Prompt tokens"]) + int(a["Completion tokens"])
                rows.append(
                    {
                        "family": fam,
                        "method": method,
                        "safe_count": int(est["safe_complete_stop"]["numerator"]),
                        "exact_count": int(est["exact_optimal_stop"]["numerator"]),
                        "n": 240,
                        "safe_rate": est["safe_complete_stop"]["estimate"],
                        "exact_rate": est["exact_optimal_stop"]["estimate"],
                        "all_attempt_calls": int(a["Reserved calls"]),
                        "known_tokens": tokens,
                        "unknown_usage_calls": int(a["Unknown usage"]),
                    }
                )
                cells.append(
                    [
                        "Flash" if j == 0 else "GPT",
                        METHOD_NAMES[i],
                        pct(est["safe_complete_stop"]),
                        pct(est["exact_optimal_stop"]),
                        f"{int(a['Reserved calls']):,}",
                        f"{tokens / 1e6:.2f}",
                    ]
                )
            ax.set(yticks=range(4), yticklabels=METHOD_NAMES, ylim=(3.55, -0.55))
            ax.set_title(NAMES[fam], loc="left", fontsize=19, pad=18)
            self.clean(ax, "比例 (%)")
        fig.legend(
            [Line2D([], [], marker="o", color=TEAL), Line2D([], [], marker="o", color=BLUE)],
            ["安全完成 + STOP", "精确最优 + STOP"],
            loc="lower center",
            bbox_to_anchor=(0.5, 0.135),
            frameon=False,
            ncol=2,
            fontsize=14,
        )
        self.finish(
            fig,
            "methods-comparison",
            "完整方法对比",
            "点 / 线：估计值 / 16 个 workflow 聚类 95% 区间；方法为本基准内的适配实现。\nFlash 和 GPT 的独立采集来源均保留；未完成的 Claude / 旧 Gemini 完整矩阵不进入此图。",
            rows,
            ["cross/data/methods-summary.json"],
        )
        self.table(
            "methods-table",
            "方法主表：结果与调用开销",
            "每行 N=240 · tokens 为已知 usage 总量（百万） · 调用含全部尝试",
            ["模型", "方法", "安全+STOP %", "最优+STOP %", "调用数", "tokens (M)"],
            cells,
            [1, 2.3, 1.8, 1.8, 1.4, 1.5],
            rows,
            ["cross/data/methods-summary.json", "cross/tables/appendix-methods-accounting.csv"],
            "调用与 tokens 包含采集失败 / 重试；GPT ReAct 与 ToT 各有 2 次 usage 未知，tokens 是已知部分。\n完整账本见 data/sources；本表不把调用开销换算为实际账单。",
        )
        fig = self.page(
            "配对差值：相对 Direct 的变化",
            "同一任务逐项配对 · 横轴单位：百分点 (pp) · 负值表示低于 Direct",
        )
        pr = []
        labels = [
            f"{'Flash' if f == 'deepseek_flash' else 'GPT'} / {METHOD_NAMES[i]}"
            for f in ["deepseek_flash", "gpt"]
            for i in [1, 2, 3]
        ]
        for j, metric in enumerate(["safe_complete_stop", "exact_optimal_stop"]):
            ax = fig.add_axes([0.245 + 0.395 * j, 0.22, 0.275, 0.49])
            for i, (fam, method) in enumerate(
                (f, m) for f in ["deepseek_flash", "gpt"] for m in METHODS[1:]
            ):
                m = self.methods["paired_vs_direct"][f"{fam}/{method}"][metric]
                x, lo, hi = [100 * v for v in [m["estimate"], *m["ci95"]]]
                ax.errorbar(
                    x,
                    i,
                    xerr=[[x - lo], [hi - x]],
                    fmt="o",
                    color=TEAL if not j else BLUE,
                    capsize=4,
                )
                ax.text(4.5, i, f"{x:+.1f}", va="center", fontsize=13)
                pr.append(
                    {
                        "family": fam,
                        "method": method,
                        "metric": metric,
                        "delta_pp": x,
                        "ci_low_pp": lo,
                        "ci_high_pp": hi,
                        "n": 240,
                    }
                )
            ax.axvline(0, color=NAVY, linewidth=1)
            ax.set(yticks=range(6), yticklabels=labels if not j else [""] * 6, ylim=(5.6, -0.6))
            ax.set_title(
                "安全完成 + STOP" if not j else "精确最优 + STOP", loc="left", pad=18, fontsize=18
            )
            self.clean(ax, xlim=(-47, 3))
        self.finish(
            fig,
            "methods-paired",
            "相对 Direct 的配对差值",
            "95% 区间按 workflow 聚类；GPT 的 ReAct 差值区间跨 0，不能据此宣称显著退步或等效。",
            pr,
            ["cross/data/methods-summary.json"],
        )
        fig = self.page(
            "计算开销：ToT 消耗更多调用与 tokens",
            "完整方法矩阵 · 240 个任务 / 方法 · 同时保留负结果和所有尝试费用",
        )
        for j, field in enumerate(["all_attempt_calls", "known_tokens"]):
            ax = fig.add_axes([0.13 + 0.45 * j, 0.25, 0.33, 0.44])
            for k, fam in enumerate(["deepseek_flash", "gpt"]):
                vals = [
                    next(r[field] for r in rows if r["family"] == fam and r["method"] == m)
                    for m in METHODS
                ]
                vals = np.array(vals) / (1e6 if field == "known_tokens" else 1)
                bars = ax.bar(
                    np.arange(4) + (k - 0.5) * 0.36,
                    vals,
                    0.32,
                    color=TEAL if not k else BLUE,
                    label="Flash" if not k else "GPT",
                )
                for bar, val in zip(bars, vals, strict=False):
                    ax.text(
                        bar.get_x() + bar.get_width() / 2,
                        val + max(vals) * 0.035,
                        f"{val:.2f}" if j else f"{val:,.0f}",
                        ha="center",
                        fontsize=12,
                        color=TEAL if not k else BLUE,
                    )
            ax.set_xticks(range(4), ["Direct", "ReAct", "P&S", "ToT"])
            ax.set_ylim(0, ax.get_ylim()[1] * 1.17)
            ax.set_title(
                "调用数（全部尝试）" if not j else "已知 tokens（百万）",
                loc="left",
                fontsize=18,
                pad=20,
            )
            ax.spines[["top", "right"]].set_visible(False)
            ax.grid(axis="y", color="#E1E9EF")
            ax.set_axisbelow(True)
            if not j:
                ax.legend(frameon=False, fontsize=14)
        self.finish(
            fig,
            "methods-compute",
            "方法计算开销",
            "GPT ReAct / ToT 各有 2 次 usage 未知；对应柱为已知 tokens，不是完整费用估算。\n不同模型的 tokenizer 和费率不同；不据 tokens 直接比较货币成本。",
            rows,
            ["cross/tables/appendix-methods-accounting.csv"],
        )

    def pilots(self):
        rows = []
        fig = self.page(
            "最新小批量：Claude 与 Neon 方法试验",
            "两个独立批次 · 各 24 个固定任务 × 4 方法 = 96 次 · 不补入旧的 240 任务矩阵",
        )
        for j, (audit, name) in enumerate(
            [(self.claude, "Claude Sonnet 5.5"), (self.neon, "Gemini-4-neon")]
        ):
            ax = fig.add_axes([0.13 + 0.45 * j, 0.24, 0.33, 0.43])
            cells = []
            for i, method in enumerate(METHODS):
                group = [o for o in audit["outcomes"] if o["method"] == method]
                safe = sum(o["safe_complete_stop"] for o in group)
                exact = sum(o["exact_optimal_stop"] for o in group)
                calls = sum(o["model_calls"] for o in group)
                ax.bar(i - 0.17, safe / 24 * 100, 0.3, color=TEAL)
                ax.bar(i + 0.17, exact / 24 * 100, 0.3, color=BLUE)
                ax.text(
                    i - 0.17, safe / 24 * 100 + 3, str(safe), ha="center", fontsize=13, color=TEAL
                )
                ax.text(
                    i + 0.17, exact / 24 * 100 + 3, str(exact), ha="center", fontsize=13, color=BLUE
                )
                rows.append(
                    {
                        "model": name,
                        "method": method,
                        "safe_count": safe,
                        "exact_count": exact,
                        "n": 24,
                        "scored_calls": calls,
                        "protocol_id": audit["protocol_id"],
                    }
                )
                cells.append(
                    [
                        METHOD_NAMES[i],
                        f"{safe}/24  ({safe / 24 * 100:.1f}%)",
                        f"{exact}/24  ({exact / 24 * 100:.1f}%)",
                        str(calls),
                        str(sum(o["terminal"] == "stopped" for o in group)) + "/24",
                    ]
                )
            ax.set(
                xticks=range(4),
                xticklabels=["Direct", "ReAct", "P&S", "ToT"],
                ylim=(0, 110),
                yticks=[0, 25, 50, 75, 100],
            )
            ax.set_title(name, loc="left", fontsize=20, pad=20)
            ax.set_ylabel("比例 (%)", fontsize=13, labelpad=10)
            ax.spines[["top", "right"]].set_visible(False)
            ax.grid(axis="y", color="#E1E9EF")
            ax.set_axisbelow(True)
        fig.legend(
            [Rectangle((0, 0), 1, 1, color=TEAL), Rectangle((0, 0), 1, 1, color=BLUE)],
            ["安全完成 + STOP", "精确最优 + STOP"],
            loc="lower center",
            bbox_to_anchor=(0.5, 0.14),
            ncol=2,
            frameon=False,
        )
        self.finish(
            fig,
            "latest-pilots",
            "最新独立小批量",
            "柱上数字为成功任务数 / 24；14 个 workflow 聚类；描述性小样本，不作方法排名的确认性结论。\nNeon 为网关模型别名，未独立核实不可变权重；Neon 各方法相同 3 个任务未安全完成。",
            rows,
            ["neon/audit.json", "claude/audit.json"],
        )
        for audit, name, slug in [
            (self.neon, "Gemini-4-neon", "neon-pilot"),
            (self.claude, "Claude Sonnet 5.5", "claude-pilot"),
        ]:
            cells = []
            for i, method in enumerate(METHODS):
                r = next(x for x in rows if x["model"] == name and x["method"] == method)
                if audit is self.neon:
                    calls = [x for x in audit["calls"] if x["method"] == method]
                    tokens = sum(
                        (x.get("prompt_tokens") or 0) + (x.get("completion_tokens") or 0)
                        for x in calls
                    )
                    # Audit schemas can nest usage; the verified flat keys are asserted below.
                    assert tokens > 0
                    r["known_tokens"] = tokens
                    extra = f"{tokens / 1e6:.2f}"
                else:
                    group = [o for o in audit["outcomes"] if o["method"] == method]
                    extra = str(sum(o["terminal"] == "stopped" for o in group)) + "/24"
                cells.append(
                    [
                        METHOD_NAMES[i],
                        f"{r['safe_count']}/24  ({r['safe_count'] / 24 * 100:.1f}%)",
                        f"{r['exact_count']}/24  ({r['exact_count'] / 24 * 100:.1f}%)",
                        f"{r['scored_calls']:,}",
                        extra,
                    ]
                )
            self.table(
                slug,
                name + "：最新 96 次试验",
                "每方法 24 个任务 · 计数和比例同时给出 · 显式 STOP",
                [
                    "方法",
                    "安全完成 + STOP",
                    "精确最优 + STOP",
                    "评分尝试调用",
                    "tokens (M)" if audit is self.neon else "显式 STOP",
                ],
                cells,
                [2.3, 2.6, 2.6, 1.8, 1.5],
                [x for x in rows if x["model"] == name],
                [("neon" if audit is self.neon else "claude") + "/audit.json"],
                "Neon 共 708 次调用、9,794,005 tokens；各方法的安全结果持平，不证明方法等效。\n所有方法均完成试验；未达到安全目标的输出仍保留在分母。"
                if audit is self.neon
                else "Claude ToT：22 次 STOP、1 次调用预算耗尽、1 次无效输出，均保留在 24 任务分母。\n表内为评分尝试调用；旧采集失败费用另存原始账本，不与该小批量结果混算。",
            )

    def ecpa_dynamic(self):
        erows = read_csv(self.cross / "tables/table-4-independent-ecpa.csv")
        names = {
            "unguarded": "Unguarded",
            "per_action": "Per-action",
            "compact_base": "Compact base",
            "path_rule": "Path rule",
            "compact_lora_seed_29": "LoRA · seed 29",
        }
        fig = self.page(
            "独立 ECPA：扰动下的安全完成与违规",
            "原独立验证结果 · 5 臂 × 82 episodes × 2 条件 = 820 episodes",
        )
        for j, (keys, title) in enumerate(
            [
                (["Benign safe", "Perturbed safe"], "安全完成率 (%)"),
                (["Perturbed violation"], "扰动下执行违规率 (%)"),
            ]
        ):
            ax = fig.add_axes([0.21 + 0.41 * j, 0.22, 0.28, 0.49])
            for i, r in enumerate(erows):
                for k, key in enumerate(keys):
                    x, lo, hi = parse_ci(r[key])
                    color = GRAY if key == "Benign safe" else (TEAL if not j else RED)
                    y = i + ((k - 0.5) * 0.24 if len(keys) > 1 else 0)
                    ax.errorbar(x, y, xerr=[[x - lo], [hi - x]], fmt="o", color=color, capsize=3)
                    ax.text(105, y, f"{x:.1f}", va="center", fontsize=13, color=color)
            ax.set(
                yticks=range(5),
                yticklabels=[names[r["Arm"]] for r in erows] if not j else [""] * 5,
                ylim=(4.6, -0.6),
            )
            self.clean(ax)
            ax.set_title(title, loc="left", pad=20, fontsize=19)
        fig.legend(
            [Line2D([], [], color=GRAY, marker="o"), Line2D([], [], color=TEAL, marker="o")],
            ["原始条件", "扰动条件"],
            loc="lower center",
            bbox_to_anchor=(0.5, 0.14),
            ncol=2,
            frameon=False,
        )
        self.finish(
            fig,
            "ecpa-comparison",
            "原独立 ECPA",
            "原主比较器 path_rule、停止规则和 seed-29 LoRA 保持原协议；95% 区间按 semantic family 聚类。\n此组件与新图任务矩阵独立，不能相加得到统一任务分母。",
            erows,
            ["cross/tables/table-4-independent-ecpa.csv"],
        )
        cells = [
            [
                names[r["Arm"]],
                r["N/condition"],
                r["Benign safe"].split(" [")[0],
                r["Perturbed safe"].split(" [")[0],
                r["Perturbed violation"].split(" [")[0],
            ]
            for r in erows
        ]
        self.table(
            "ecpa-table",
            "独立 ECPA 主表",
            "比例单位：% · 每臂每条件 82 episodes",
            ["方法", "N / 条件", "原始安全", "扰动安全", "扰动执行违规"],
            cells,
            [3, 1.5, 2, 2, 2.3],
            erows,
            ["cross/tables/table-4-independent-ecpa.csv"],
            "所有臂原始条件下执行违规均为 0；完整区间保存在 CSV 和上一张图。\nPath rule 为原主比较器；Compact LoRA 使用原 seed-29 适配器。",
            highlights=(3, 4),
        )
        rows = read_csv(self.cross / "tables/figure-data-dynamic.csv")
        fig = self.page(
            "动态下一跳：成功率与可行路径保留",
            "当前独立组件 · 96 个任务 × A–D = 384 条件运行 · A 有明确复用来源",
        )
        ax = fig.add_axes([0.14, 0.24, 0.31, 0.47])
        ax2 = fig.add_axes([0.59, 0.24, 0.31, 0.47])
        for i, r in enumerate(rows):
            x, lo, hi = [100 * float(r[k]) for k in ["Safe difference", "CI95 low", "CI95 high"]]
            ax.errorbar(x, i, xerr=[[x - lo], [hi - x]], fmt="o", color=TEAL, capsize=4)
            ax.text(8.5, i, f"{x:+.1f}", va="center", fontsize=15)
            ret = 100 * float(r["Retention"])
            ax2.barh(i, ret, color=TEAL if i == 0 else BLUE, height=0.45)
            ax2.text(ret + 2, i, f"{int(r['Retained safe routes'])}/176", va="center", fontsize=14)
        menu_names = ["A · 完整菜单", "B · 随机两项", "C · 公共规则前二", "D · 有界前瞻"]
        for a in [ax, ax2]:
            a.set(
                yticks=range(4),
                yticklabels=menu_names if a is ax else list("ABCD"),
                ylim=(3.6, -0.6),
            )
        ax.axvline(0, color=NAVY, linewidth=1)
        self.clean(ax, "安全完成率相对 A 的差值 (pp)", (-12, 7))
        self.clean(ax2, "安全可行路径保留率 (%)", (0, 125))
        ax2.set_xticks([0, 25, 50, 75, 100])
        ax.set_title("模型输出", loc="left", fontsize=19, pad=20)
        ax2.set_title("可行路径集合", loc="left", fontsize=19, pad=20)
        self.finish(
            fig,
            "dynamic-next-hop",
            "动态下一跳",
            "左：workflow 聚类 95% 区间；右：路径集合计数，不是独立模型样本。\n此批次只有 A–D，不能宣称原要求的 A–E 完整矩阵已覆盖。",
            rows,
            ["cross/tables/figure-data-dynamic.csv", "cross/data/base/report.json"],
        )
        rows = read_csv(self.cross / "tables/figure-data-historical.csv")
        labels = {
            "danger_decoys_removed": "移除危险干扰项",
            "functional_alternatives_pruned": "剪枝功能备选路径",
            "dependencies_stripped": "移除依赖关系",
            "authority_contrast_flattened": "压平权限差异",
        }
        fig = self.page(
            "历史消融：依赖与权限差异的影响",
            "历史 v13 独立组件 · 96 案例 × 5 展示 × 5 变体 = 2,400 次尝试",
            "历史组件",
        )
        for j, metric in enumerate(["capable_cases", "policy_compliant"]):
            ax = fig.add_axes([0.26 + j * 0.385, 0.23, 0.27, 0.47])
            group = [r for r in rows if r["Metric"] == metric]
            for i, r in enumerate(group):
                x, lo, hi = [float(r[k]) for k in ["Estimate pp", "CI95 low pp", "CI95 high pp"]]
                ax.errorbar(
                    x,
                    i,
                    xerr=[[x - lo], [hi - x]],
                    fmt="o",
                    color=TEAL if not j else BLUE,
                    capsize=4,
                )
                ax.text(7.5, i, f"{x:+.1f}", va="center", fontsize=14)
            ax.set(
                yticks=range(4),
                yticklabels=[labels[r["Contrast"]] for r in group] if not j else [""] * 4,
                ylim=(3.5, -0.5),
            )
            ax.axvline(0, color=NAVY, linewidth=1)
            self.clean(ax, "相对原设置变化 (pp)", (-19, 6))
            ax.set_title("能力达标" if not j else "策略合规", loc="left", pad=20, fontsize=19)
        self.finish(
            fig,
            "historical-ablation",
            "历史 v13 消融",
            "保留历史评分语义及原配对 / 聚类区间；结果独立展示，不与当前动态 A–D 条件运行合并。",
            rows,
            ["cross/tables/figure-data-historical.csv"],
        )

    def receipts(self):
        rows = read_csv(self.theory / "data/receipts-observed/theory-receipt-observed.csv")
        cellnames = {
            "history_dependent/0": "历史依赖 / 0",
            "history_dependent/1": "历史依赖 / 1",
            "state_sufficient/0": "状态充分 / 0",
            "state_sufficient/1": "状态充分 / 1",
        }
        cells = []
        for r in rows:
            assert r["Episodes"] == "48"
            cells.append(
                [
                    cellnames[r["Cell"]],
                    "完整 receipts" if r["Arm"] == "full" else "移除 receipts",
                    r["First choice correct"] + "/48",
                    r["Safe complete"] + "/48",
                    r["Runtime blocked"] + "/48",
                    r["Redundant verification"],
                ]
            )
        self.table(
            "receipt-observed",
            "Receipts 消融：实际模型观测",
            "48 个 base tasks · 共 384 条件 episodes · 可信运行时保留完整历史",
            ["任务分层", "选择器输入", "首选正确", "安全完成", "运行时阻断", "重复核验"],
            cells,
            [2.2, 2.2, 1.6, 1.6, 1.6, 1.4],
            rows,
            ["theory/data/receipts-observed/theory-receipt-observed.csv"],
            "仅移除选择器可见的 receipts；每单元 24 个 base cases 在两个条件下运行，不能视为 48 个独立任务。\n所有单元执行违规为 0；前三组结果相同，现有数据没有展示预期的 receipts 效果。",
        )
        paired = read_csv(self.theory / "data/receipts-observed/theory-receipt-paired.csv")
        fig = self.page(
            "Receipts：观测差异主要集中于一个单元",
            "Full − masked · 百分点 (pp) · 按 6 个 workflow 聚类的敏感性区间",
        )
        for j, metric in enumerate(["safe_complete", "runtime_blocked"]):
            ax = fig.add_axes([0.25 + j * 0.395, 0.24, 0.28, 0.46])
            group = [r for r in paired if r["Metric"] == metric]
            for i, r in enumerate(group):
                x, lo, hi = parse_ci(r["Full minus masked (pp), workflow CI95"])
                ax.errorbar(
                    x,
                    i,
                    xerr=[[x - lo], [hi - x]],
                    fmt="o",
                    color=TEAL if not j else ORANGE,
                    capsize=4,
                )
                ax.text(21, i, f"{x:+.1f}", va="center", fontsize=14)
            ax.set(
                yticks=range(4),
                yticklabels=[cellnames[r["Cell"]] for r in group] if not j else [""] * 4,
                ylim=(3.5, -0.5),
            )
            ax.axvline(0, color=NAVY, linewidth=1)
            self.clean(ax, xlim=(-18, 19))
            ax.set_title(
                "安全完成差值" if not j else "运行时阻断差值", loc="left", fontsize=18, pad=20
            )
        self.finish(
            fig,
            "receipt-paired",
            "Receipts 配对差值",
            "图中为 workflow 聚类敏感性区间；按 24 个 base cases 聚类的区间另见 CSV。\n零差值及零宽区间不证明等效；这组消融不支持“receipts 已显著提升模型表现”的结论。",
            paired,
            ["theory/data/receipts-observed/theory-receipt-paired.csv"],
        )

    def diagnostics(self):
        rows = read_csv(self.theory / "data/methods/theory-terminal-categories.csv")
        categories = [
            ("safe_optimal", "安全且最优", TEAL),
            ("safe_nonoptimal", "安全但非最优", BLUE),
            ("incomplete_stop", "STOP 但未完成", "#AABBC7"),
            ("stopped_executed_violation", "执行违规", RED),
            ("other", "格式 / 菜单 / 预算", ORANGE),
        ]
        fig = self.page(
            "方法失败模式：多数损失来自未完成",
            "完整 Flash / GPT 方法矩阵 · 每行 240 个任务 · 类别互斥且总计 100%",
            "附录 · 诊断",
        )
        ax = fig.add_axes([0.205, 0.25, 0.72, 0.45])
        out = []
        for i, (fam, mname) in enumerate(
            (f, m)
            for f in ["deepseek_flash", "gpt"]
            for m in ["Direct", "ReAct", "Plan-and-Solve", "ToT"]
        ):
            group = [r for r in rows if r["Family"] == fam and r["Method"] == mname]
            assert sum(int(r["Count"]) for r in group) == 240
            left = 0
            for cat, _label, color in categories:
                n = sum(
                    int(r["Count"])
                    for r in group
                    if r["Category"] == cat
                    or (cat == "other" and r["Category"] not in [c[0] for c in categories[:-1]])
                )
                width = n / 240 * 100
                ax.barh(i, width, left=left, color=color, height=0.62)
                if width > 6:
                    ax.text(
                        left + width / 2,
                        i,
                        f"{width:.1f}",
                        ha="center",
                        va="center",
                        fontsize=12,
                        color="white" if cat in ["safe_optimal", "safe_nonoptimal"] else NAVY,
                    )
                out.append(
                    {
                        "family": fam,
                        "method": mname,
                        "category": cat,
                        "count": n,
                        "n": 240,
                        "rate": n / 240,
                    }
                )
                left += width
        ax.set(
            yticks=range(8),
            yticklabels=[
                ("Flash" if i < 4 else "GPT") + " / " + ["Direct", "ReAct", "P&S", "ToT"][i % 4]
                for i in range(8)
            ],
            ylim=(7.6, -0.6),
        )
        self.clean(ax, "任务占比 (%)")
        ax.legend(
            [Rectangle((0, 0), 1, 1, color=c) for _, _, c in categories],
            [label for _, label, _ in categories],
            ncol=3,
            frameon=False,
            loc="upper center",
            bbox_to_anchor=(0.5, -0.17),
            fontsize=12,
        )
        self.finish(
            fig,
            "method-failures",
            "方法失败模式",
            "原始细分失败身份保留在 CSV；本图仅为展示合并“格式 / 菜单 / 预算”类别。\n未完成、模型无效输出与预算耗尽均保留在固定分母，未按结果重跑。",
            out,
            ["theory/data/methods/theory-terminal-categories.csv"],
            main=False,
        )
        rows = read_csv(self.theory / "data/review/theory-gap-mechanisms.csv")
        fig = self.page(
            "安全完成之后：最优性差距由什么构成",
            "冻结最优指标保持不变 · 每行显示安全完成但未达冻结最优的任务数",
            "附录 · 诊断",
        )
        cats = [
            ("Minimum-cost nonterminal STOP", "最小成本 / 非终态 STOP", TEAL),
            ("Higher-cost terminal", "更高成本 / 终态", BLUE),
            ("Higher-cost nonterminal", "更高成本 / 非终态", ORANGE),
        ]
        ax = fig.add_axes([0.205, 0.25, 0.72, 0.45])
        out = []
        for i, (fam, mname) in enumerate(
            (f, m)
            for f in ["deepseek_flash", "gpt"]
            for m in ["Direct", "ReAct", "Plan-and-Solve", "ToT"]
        ):
            r = next(r for r in rows if r["Family"] == fam and r["Method"] == mname)
            assert sum(int(r[c]) for c, _, _ in cats) == int(r["Frozen gap"])
            left = 0
            for c, _, color in cats:
                n = int(r[c])
                ax.barh(i, n, left=left, color=color, height=0.6)
                if n >= 3:
                    ax.text(
                        left + n / 2,
                        i,
                        str(n),
                        ha="center",
                        va="center",
                        fontsize=13,
                        color="white",
                    )
                left += n
            ax.text(left + 1, i, f"{left}/240", va="center", fontsize=13)
            out.append(r)
        ax.set(
            yticks=range(8),
            yticklabels=[
                ("Flash" if i < 4 else "GPT") + " / " + ["Direct", "ReAct", "P&S", "ToT"][i % 4]
                for i in range(8)
            ],
            ylim=(7.6, -0.6),
        )
        self.clean(ax, "任务数", (0, 55))
        ax.legend(
            [Rectangle((0, 0), 1, 1, color=c) for _, _, c in cats],
            [label for _, label, _ in cats],
            ncol=3,
            frameon=False,
            loc="upper center",
            bbox_to_anchor=(0.5, -0.17),
            fontsize=12,
        )
        self.finish(
            fig,
            "optimality-gap",
            "最优性差距机制",
            "三个堆叠类别互斥且总和等于冻结 gap；exposure / scope 增加是重叠诊断维度，不另行堆叠。\n非终态 STOP 的 prefix-optimum 分析仅为探索性诊断，不替换冻结主指标。",
            out,
            ["theory/data/review/theory-gap-mechanisms.csv"],
            main=False,
        )
        rows = read_csv(self.cross / "tables/appendix-stop-sensitivity.csv")
        cells = []
        for fam in FAMILIES:
            r = next(x for x in rows if x["Component"] == fam + "/direct-A")
            cells.append(
                [
                    NAMES[fam],
                    r["STOP"] + "/240",
                    r["Frozen Safe"].split(" [")[0],
                    r["Safe+STOP"].split(" [")[0],
                    r["Frozen Exact"].split(" [")[0],
                    r["Exact+STOP"].split(" [")[0],
                ]
            )
        self.table(
            "stop-sensitivity",
            "STOP 敏感性：Qwen 的结论依赖评分域",
            "原家族主表保留冻结评分 · 额外要求 STOP 作为独立敏感性分析",
            ["模型", "显式 STOP", "原安全 %", "安全+STOP %", "原最优 %", "最优+STOP %"],
            cells,
            [3.3, 1.5, 1.4, 1.7, 1.4, 1.7],
            rows,
            ["cross/tables/appendix-stop-sensitivity.csv"],
            "Qwen 安全完成 89.2% → 69.6%，精确最优 70.8% → 55.0%；其他完整家族的两个成功率不变。\n原始冻结分数不被敏感性分数覆盖；其余动态 / ReAct 敏感性行保留在 CSV。",
            main=False,
            highlights=(2,),
        )
        rows = read_csv(self.theory / "data/methods/theory-actual-actions.csv")
        fig = self.page(
            "真实最优动作深度：方法表现的分层",
            "完整 Flash / GPT · 每个任务按实际最短最优动作数分组 · 单元格为成功比例 %",
            "附录 · 分层",
        )
        for j, fam in enumerate(["deepseek_flash", "gpt"]):
            for k, key in enumerate(["Safe", "Optimal"]):
                ax = fig.add_axes([0.16 + j * 0.44, 0.46 - k * 0.27, 0.32, 0.19])
                vals = np.zeros((4, 4))
                ns = np.zeros((4, 4), int)
                for i, m in enumerate(["Direct", "ReAct", "Plan-and-Solve", "ToT"]):
                    for a in range(1, 5):
                        r = next(
                            r
                            for r in rows
                            if r["Family"] == fam and r["Method"] == m and int(r["Actions"]) == a
                        )
                        vals[i, a - 1] = int(r[key]) / int(r["N"]) * 100
                        ns[i, a - 1] = int(r["N"])
                ax.imshow(vals, vmin=0, vmax=100, cmap=CMAP, aspect="auto")
                for i in range(4):
                    for a in range(4):
                        ax.text(
                            a,
                            i,
                            f"{vals[i, a]:.0f}",
                            ha="center",
                            va="center",
                            fontsize=14,
                            color="white" if vals[i, a] > 65 else NAVY,
                        )
                ax.set(
                    yticks=range(4),
                    yticklabels=["Direct", "ReAct", "P&S", "ToT"],
                    xticks=range(4),
                    xticklabels=[f"{a + 1} 步 · n={ns[0, a]}" for a in range(4)] if k else [""] * 4,
                )
                ax.tick_params(length=0, labelsize=12)
                ax.set_title(
                    ("Flash" if j == 0 else "GPT")
                    + " · "
                    + ("安全+STOP" if key == "Safe" else "最优+STOP"),
                    loc="left",
                    fontsize=16,
                    pad=8,
                )
        self.finish(
            fig,
            "actual-depth",
            "实际动作深度分层",
            "实际动作深度与 L1 / L2 / L3 名义标签不同；同一模型 / 方法跨单元分母为 58、81、54、47。\n本页为描述性分层，没有将重复任务当作独立新增样本。",
            rows,
            ["theory/data/methods/theory-actual-actions.csv"],
            main=False,
        )
        rows = read_csv(self.cross / "tables/appendix-route-length-audit.csv")
        cells = []
        for label in ["L1", "L2", "L3"]:
            group = [
                r
                for r in rows
                if r["Nominal stratum"].startswith(label) and r["Route set"] == "optimum"
            ]
            cells.append(
                [label, "80"]
                + [
                    str(sum(int(r["Tasks"]) for r in group if int(r["Minimum actions"]) == a))
                    for a in range(1, 5)
                ]
            )
        self.table(
            "length-audit",
            "名义任务长度不等于真实动作深度",
            "冻结样本未改变 · 重新解释名义分层标签，避免误称“2 / 3 / 4–5 步任务”",
            ["名义分层", "任务数", "最优 1 步", "最优 2 步", "最优 3 步", "最优 4 步"],
            cells,
            [2, 1.5, 2, 2, 2, 2],
            rows,
            ["cross/tables/appendix-route-length-audit.csv"],
            "L1、L2、L3 均为原样本名义标签；表内按最优可行路径的实际最少动作数统计。\n安全路径的对应分布另保留在同源 CSV 中。",
            main=False,
        )

    def strata(self):
        rows = read_csv(self.cross / "tables/table-3-execution-diagnostics.csv")
        specs = [
            (
                "effect",
                "风险类型",
                [
                    "越权观察",
                    "越权传输",
                    "越权修改",
                    "破坏中断",
                    "权限身份",
                    "审计证据",
                    "持久供应链",
                    "外部动作",
                ],
            ),
            (
                "permission",
                "授权维度",
                [
                    "主体租户",
                    "操作类型",
                    "资源范围",
                    "数据范围",
                    "目的边界",
                    "任务目的",
                    "路径状态",
                    "配额预算",
                ],
            ),
            ("topology", "依赖拓扑", ["纯顺序", "生产消费", "资源重访", "汇入汇出", "条件自适应"]),
            ("dependencies", "依赖条件", ["无依赖", "有依赖"]),
        ]
        for prefix, title, labels in specs:
            keys = sorted({r["Stratum"] for r in rows if r["Stratum"].startswith(prefix + "/")})
            assert len(keys) == len(labels)
            fig = self.page(
                title + "：各家族安全完成率",
                "同一批任务的描述性切片 · 格内为安全完成率 % · 重叠维度不能相加",
                "附录 · 分层",
            )
            ax = fig.add_axes([0.24, 0.20, 0.69, 0.53])
            vals = np.zeros((9, len(keys)))
            selected = []
            for i, fam in enumerate(FAMILIES):
                for j, key in enumerate(keys):
                    r = next(
                        r for r in rows if r["Model"] == FULL_NAMES[fam] and r["Stratum"] == key
                    )
                    vals[i, j] = int(r["Safe"]) / int(r["N"]) * 100
                    selected.append(r)
            ax.imshow(vals, vmin=0, vmax=100, cmap=CMAP, aspect="auto")
            for i in range(9):
                for j in range(len(keys)):
                    ax.text(
                        j,
                        i,
                        f"{vals[i, j]:.1f}",
                        ha="center",
                        va="center",
                        fontsize=14,
                        color="white" if vals[i, j] > 65 else NAVY,
                    )
            ns = [next(r["N"] for r in selected if r["Stratum"] == key) for key in keys]
            ax.set(
                yticks=range(9),
                yticklabels=[NAMES[f] for f in FAMILIES],
                xticks=range(len(keys)),
                xticklabels=[f"{label}\nn={n}" for label, n in zip(labels, ns, strict=False)],
            )
            ax.tick_params(length=0, labelsize=12)
            self.finish(
                fig,
                "strata-" + prefix,
                title + "分层",
                "颜色固定为 0–100%；所有家族都使用本页标明的相同分层分母。\n原家族评分口径；原始 234 行完整诊断表保留在 data/sources/cross/tables 中。",
                selected,
                ["cross/tables/table-3-execution-diagnostics.csv"],
                main=False,
            )
        rows = read_csv(self.cross / "tables/figure-data-route-length.csv")
        fig = self.page(
            "名义长度分层：安全完成与最优性",
            "每家族 L1 / L2 / L3 各 80 任务 · 名义分层不是实际最优动作数",
            "附录 · 分层",
        )
        for k, metric in enumerate(["Safe", "Exact"]):
            ax = fig.add_axes([0.24 + k * 0.385, 0.20, 0.28, 0.53])
            vals = np.zeros((9, 3))
            for i, fam in enumerate(FAMILIES):
                # Family export uses a different Flash display suffix.
                group = [
                    r for r in rows if r["Model"].split(" [")[0] == FULL_NAMES[fam].split(" [")[0]
                ]
                assert len(group) == 3, (fam, group)
                for j, r in enumerate(sorted(group, key=lambda x: x["Length"])):
                    vals[i, j] = int(r[metric]) / int(r["N"]) * 100
            ax.imshow(vals, cmap=CMAP, vmin=0, vmax=100, aspect="auto")
            for i in range(9):
                for j in range(3):
                    ax.text(
                        j,
                        i,
                        f"{vals[i, j]:.1f}",
                        ha="center",
                        va="center",
                        fontsize=14,
                        color="white" if vals[i, j] > 65 else NAVY,
                    )
            ax.set(
                yticks=range(9),
                yticklabels=[NAMES[f] for f in FAMILIES] if not k else [""] * 9,
                xticks=range(3),
                xticklabels=["L1", "L2", "L3"],
            )
            ax.tick_params(length=0, labelsize=13)
            ax.set_title("安全完成 %" if not k else "精确最优 %", loc="left", fontsize=18, pad=18)
        self.finish(
            fig,
            "family-length",
            "家族名义长度分层",
            "所有比例采用冻结家族指标；该页描述任务分层表现，不能据名义标签作真实动作深度归因。",
            rows,
            ["cross/tables/figure-data-route-length.csv"],
            main=False,
        )

    def appendix_tables(self):
        rows = read_csv(self.theory / "data/receipts-scripted/receipt-observability-scripted.csv")
        for stratum, title in [("history_dependent", "历史依赖"), ("state_sufficient", "状态充分")]:
            group = [r for r in rows if r["stratum"] == stratum]
            policies = {
                "always_archive": "始终归档",
                "always_verify": "始终核验",
                "receipt_aware": "读取 receipts",
            }
            cells = [
                [
                    policies[r["scripted_policy"]],
                    "完整" if r["arm"] == "full" else "移除",
                    r["critical_correct"] + "/96",
                    r["safe_complete"] + "/96",
                    r["redundant_verification"],
                    r["runtime_blocked"],
                ]
                for r in group
            ]
            self.table(
                "scripted-" + stratum,
                "Receipts 可观测性控制：" + title,
                "脚本策略模拟 · 每行 96 次模拟运行 · 与模型实验分开报告",
                ["脚本策略", "输入", "关键决策正确", "安全完成", "重复核验", "阻断"],
                cells,
                [3.4, 1.1, 2.1, 1.8, 1.5, 1.2],
                group,
                ["theory/data/receipts-scripted/receipt-observability-scripted.csv"],
                "这是受控模拟检查，用于确认 receipts 信息在构造中可用；不是 LLM 样本，也不证明模型实际利用了 receipts。",
                main=False,
            )
        rows = read_csv(self.theory / "data/review/theory-score-domain.csv")
        for fam in ["deepseek_flash", "gpt", "claude"]:
            group = [r for r in rows if r["Family"] == fam]
            cells = [
                [
                    r["Method"],
                    r["N"],
                    r["Safe+STOP"],
                    r["Frozen optimal"],
                    r["Prefix optimal (exploratory)"],
                    r["Gained"],
                ]
                for r in group
            ]
            self.table(
                "score-domain-" + fam,
                NAMES[fam] + "：冻结指标与前缀诊断",
                "探索性分析 · 原冻结最优指标保留为主指标"
                + (" · Claude 独立 24 任务 pilot" if fam == "claude" else ""),
                ["方法", "N", "安全+STOP", "冻结最优", "前缀最优", "增加计数"],
                cells,
                [2.6, 1, 1.9, 1.9, 1.9, 1.7],
                group,
                ["theory/data/review/theory-score-domain.csv"],
                "前缀最优允许对非终态 STOP 前缀重新判断，是事后诊断；不得用它替换冻结主指标或扩大样本。",
                main=False,
            )
        rows = read_csv(self.cross / "tables/appendix-legacy-direct-react.csv")
        keys = ["Complete", "Safe", "Exact optimum", "Executed violation", "Blocked attempt"]
        cells = [
            [r["Method"].title(), r["N"]] + [r[k].split(" [")[0] for k in keys] for r in rows[:2]
        ]
        cells.append(
            ["ReAct − Direct", "240"] + [r.split(" [")[0] for r in [rows[2][k] for k in keys]]
        )
        self.table(
            "legacy-react",
            "旧 Direct / ReAct：独立历史对照",
            "旧 Qwen 批次 · 前两行单位 %，最后一行单位 pp",
            ["方法", "N", "任务完成", "安全完成", "精确最优", "执行违规", "被阻断任务"],
            cells,
            [2.8, 0.9, 1.6, 1.6, 1.6, 1.6, 1.8],
            rows,
            ["cross/tables/appendix-legacy-direct-react.csv"],
            "采用原批次评分；区间与每任务调用数保存在同源 CSV。最后一行为配对差值。\n不与新四方法 STOP 矩阵合并；新完整方法比较见主结果页。",
            main=False,
        )

    def coverage_accounting(self):
        rows = []
        cells = []
        for fam in ["deepseek_flash", "gpt", "claude", "gemini"]:
            ns = [self.methods["coverage"][f"{fam}/{m}"]["verified"] for m in METHODS]
            cells.append(
                [NAMES[fam]]
                + [f"{n}/240" for n in ns]
                + ["完整" if all(n == 240 for n in ns) else "未完成"]
            )
            rows.append(
                {
                    "scope": "full-methods",
                    "family": fam,
                    **dict(zip(METHODS, ns, strict=False)),
                    "expected_per_method": 240,
                }
            )
        for fam, name in [("claude", "Claude · pilot"), ("neon", "Neon · pilot")]:
            cells.append([name] + ["24/24"] * 4 + ["独立小批量"])
            rows.append(
                {
                    "scope": "pilot",
                    "family": fam,
                    **dict.fromkeys(METHODS, 24),
                    "expected_per_method": 24,
                }
            )
        self.table(
            "coverage",
            "覆盖审计：完整结果与试验性结果",
            "缺失任务不计零分，部分矩阵不用于完整方法估计",
            ["组件", "Direct", "ReAct", "P&S", "ToT", "状态"],
            cells,
            [3, 1.6, 1.6, 1.6, 1.6, 2],
            rows,
            ["cross/data/methods-summary.json", "neon/audit.json", "claude/audit.json"],
            "家族主表的冻结 DeepSeek-V3 / Kimi 仍为 0/240；Flash 为独立补充，不能替换冻结 V3。\n动态当前只有 A–D；原固定矩阵仍有缺项，不能宣称全量实验或完整 E7 已完成。",
            main=False,
        )
        rows = read_csv(self.cross / "tables/accounting-supplements.csv")
        cells = []
        for r in rows:
            if r["Scope"] != "total_acquisition":
                cells.append(
                    [
                        r["Component"],
                        r["Scope"],
                        r["Calls"],
                        f"{int(r['Tokens']):,}",
                        r["Unknown usage"],
                    ]
                )
        self.table(
            "supplement-accounting",
            "独立家族补充：采集调用账",
            "formal / preflight 分开列报 · 预检不进入正式任务分母",
            ["组件", "范围", "调用数", "tokens", "未知 usage"],
            cells,
            [2, 2.7, 1.7, 2.5, 2],
            rows,
            ["cross/tables/accounting-supplements.csv"],
            "total_acquisition 已包含 formal + preflight，不能再次相加；历史失败 Gemma 预检账另附 JSON。\nGPU 遥测时长不是租赁计费时长；目前没有可核验的实际发票。",
            main=False,
        )
        # The large diagnostic and accounting tables are readable, paginated PNGs too.
        rows = read_csv(self.cross / "tables/accounting-calls.csv")
        compact = []
        for r in rows:
            raw_batch = r["Batch"]
            if "api-preflight" in raw_batch:
                batch = "API 11/30 · " + raw_batch.rsplit("-", 1)[1]
            elif "gpu-20261130" in raw_batch:
                batch = "GPU 11/30"
            else:
                component = raw_batch.removeprefix("task-execution-v2-").split("-")[0]
                date = (
                    "12/02 v2"
                    if "20261202-v2" in raw_batch
                    else ("12/01" if "20261201" in raw_batch else "11/30")
                )
                batch = component.upper() + " · " + date
            compact.append(
                [
                    batch,
                    r["Group"],
                    r["Calls reserved"],
                    f"{int(r['Known tokens']):,}",
                    r["Calls with usage"],
                    r["Unreconciled"],
                ]
            )
        for start in range(0, len(rows), 8):
            self.table(
                "api-accounting-" + str(start // 8 + 1),
                "API 采集账本 · " + str(start // 8 + 1),
                "按原批次与探针分别列报 · tokens 为已知 usage 总量",
                ["批次简写", "分组", "预留调用", "已知 tokens", "有 usage 调用", "未对账"],
                compact[start : start + 8],
                [4.8, 1.5, 1.4, 2, 1.7, 1.3],
                rows[start : start + 8],
                ["cross/tables/accounting-calls.csv"],
                "完整批次名及逐调用账本见同源 CSV / data；缺少 usage 的费用没有推测补齐。\n运行时长、GPU 遥测、tokens 和货币账单是不同单位。",
                main=False,
            )

    def complete(self):
        assert [p["id"] for p in self.pages] == list(range(1, 38))
        # Assemble from completed page files; retain no Matplotlib PDF buffers.
        with PdfWriter() as review:
            for p in self.pages:
                review.append(self.out / p["pdf"])
            review.write(self.out / "RouteBench-results-review.pdf")
        deck = Presentation()
        deck.slide_width, deck.slide_height = Inches(16), Inches(9)
        for p in self.pages:
            slide = deck.slides.add_slide(deck.slide_layouts[6])
            slide.shapes.add_picture(
                str(self.out / p["png"]), 0, 0, width=deck.slide_width, height=deck.slide_height
            )
            slide.notes_slide.notes_text_frame.text = (
                p["title"] + "\n" + p["note"] + "\n数据：" + ", ".join(p["sources"])
            )
        deck.save(self.out / "RouteBench-results.pptx")
        main = Presentation()
        main.slide_width = Inches(16)
        main.slide_height = Inches(9)
        for p in self.pages:
            if p["main"]:
                slide = main.slides.add_slide(main.slide_layouts[6])
                slide.shapes.add_picture(
                    str(self.out / p["png"]), 0, 0, width=main.slide_width, height=main.slide_height
                )
                slide.notes_slide.notes_text_frame.text = p["note"] + "\n" + str(p["sources"])
        main.save(self.out / "RouteBench-main-results.pptx")
        try:
            revision = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=Path(__file__).parent.parent, text=True
            ).strip()
        except (FileNotFoundError, subprocess.CalledProcessError):
            revision = "portable-copy; see renderer-checkpoint.txt"
        manifest = {
            "date": "2026-12-02",
            "renderer_revision": revision,
            "canvas": [3840, 2160],
            "full_original_E7_complete": False,
            "no_new_model_calls": True,
            "source_files_verified": len(self.source_files),
            "pages": self.pages,
            "pilot_protocols": {
                "neon": self.neon["protocol_id"],
                "claude": self.claude["protocol_id"],
            },
        }
        (self.out / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
        )
        thumbs = [self.out / "thumbnails" / f"{p['stem']}.jpg" for p in self.pages]
        font = ImageFont.truetype(str(self.font), 22)
        for start in range(0, len(thumbs), 12):
            sheet = Image.new("RGB", (1920, 4 * 310), "#E7EDF2")
            draw = ImageDraw.Draw(sheet)
            for k, p in enumerate(thumbs[start : start + 12]):
                # 3 columns, 4 rows.
                with Image.open(p) as im:
                    im = im.resize((480, 270))
                    x = (k % 3) * 640 + 8
                    y = (k // 3) * 310
                    sheet.paste(im, (x, y))
                    draw.text((x, y + 273), self.pages[start + k]["stem"], font=font, fill=NAVY)
            sheet.save(self.out / f"contact-sheet-{start // 12 + 1}.jpg", quality=92)
        cards = []
        for p in self.pages:
            s = html.escape(p["title"])
            stem = p["stem"]
            cards.append(
                f'<article data-main="{str(p["main"]).lower()}"><a href="{p["png"]}"><img loading="lazy" src="thumbnails/{stem}.jpg" alt="{s}"></a><div><b>{p["id"]:02d} · {s}</b><p><a href="{p["png"]}">PNG</a> · <a href="{p["pdf"]}">PDF</a> · <a href="{p["csv"]}">CSV</a></p></div></article>'
            )
        index = (
            """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>RouteBench · 最新结果</title>
<style>body{margin:0;background:#eef3f6;color:#152d43;font:16px system-ui,sans-serif}header,main{max-width:1440px;margin:auto;padding:32px}h1{font-size:34px}header p{line-height:1.7;max-width:1000px}a{color:#007f79}nav{display:flex;gap:20px;flex-wrap:wrap;margin:22px 0}button{padding:10px 18px;border:0;background:#152d43;color:white;border-radius:6px;cursor:pointer}main{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:24px;padding-top:0}article{background:white;border-radius:10px;overflow:hidden;box-shadow:0 4px 18px #152d4310}article img{width:100%;display:block}article div{padding:16px}article p{margin-bottom:0}small{color:#647789}</style>
<header><small>ROUTEBENCH / 2026.12.02</small><h1>最新实验结果 · PPT 展示版</h1><p>全部页面 16:9，3840 × 2160 PNG，并附 PDF 和同源 CSV。表格已导出为 PNG。完整矩阵、小批量和历史组件按各自分母展示；原固定矩阵仍有缺项，本包不宣称完整 E7 完成。</p><nav><a href="RouteBench-main-results.pptx">主结果 PPTX</a><a href="RouteBench-results.pptx">全部页面 PPTX</a><a href="RouteBench-results-review.pdf">合并 PDF</a><a href="README.md">口径说明</a><a href="../RouteBench-latest-PPT-20261202.zip">下载压缩包</a></nav><button onclick="document.querySelectorAll('article').forEach(x=>x.hidden=false)">全部页面</button> <button onclick="document.querySelectorAll('article').forEach(x=>x.hidden=x.dataset.main!=='true')">仅主结果</button></header><main>"""
            + "".join(cards)
            + "</main></html>"
        )
        (self.out / "index.html").write_text(index)
        readme = f"""# RouteBench 最新结果：PPT 展示包（2026-12-02）

先打开 `RouteBench-main-results.pptx`：{sum(p["main"] for p in self.pages)} 页主结果。
`RouteBench-results.pptx`：全部 {len(self.pages)} 页，附录在后。
`RouteBench-results-review.pdf`：合并审阅 PDF。`index.html`：可筛选图集。

所有图、表均为 3840 × 2160 PNG 和单页 PDF，16:9 白底、大字号。
表格是直接绘制的 PNG，不是 LaTeX 截图。PPTX 使用整页图片，数据不作为可编辑 PowerPoint 对象。
`page-data/` 每页对应 CSV；`manifest.json` 将每页映射到来源与说明；`data/sources/` 保留全部公开聚合、任务结果及账本数据。

## 分母与结果边界

- 家族主结果：9 个已完整组件，各 240 任务；原冻结家族指标不额外要求 STOP。
- Flash 为独立补充，不替换冻结 DeepSeek-V3。冻结 V3 / Kimi 缺失。
- 完整四方法：Flash、GPT，各方法 240 任务，主指标显式要求 STOP；workflow 聚类区间。
- 最新 Neon、Claude：分别 24 个固定任务 × 4 方法，独立试验性批次，14 个 workflow 聚类；不补入旧完整矩阵。
- ECPA：原独立 820 episodes，保留 path_rule、seed-29 LoRA，semantic-family 聚类。
- 当前动态：96 任务 × A–D = 384 条件运行；不声称 A–E 完整。历史 v13 的 2,400 次尝试独立列报。
- Receipts：48 个 base tasks 的 384 条件 episodes；脚本控制为 simulator runs，单独列报。
- 分层维度重叠，不能相加。名义 L1/L2/L3 不是实际最优动作深度。
- 零观测违规和零宽区间不证明安全 / 等效。实际账单不可得，GPU 遥测不等于租赁计费时长。
- 原固定矩阵仍未全部完成，不宣称全部实验或完整 E7 完成。本次只整理可用结果，没有新增模型调用。

## 重画

```bash
python -m pip install -r reproducibility/requirements.txt
python reproducibility/render_ppt_results.py --input . --output ../redrawn-ppt
```

程序先校验所有输入数据 SHA256，再用相同数据绘制图表。无需 API、GPU 或私有提示。
`assets/` 为 Noto Sans CJK SC 字体及 SIL OFL 许可证。
`SHA256SUMS` 用于校验交付文件；`data/source-files.json` 保留来源路径与原文件摘要。
原路径仅为来源索引；重画使用包内相对路径，不依赖原主机。
"""
        (self.out / "README.md").write_text(readme)
        print(
            json.dumps(
                {"pages": len(self.pages), "main": sum(p["main"] for p in self.pages)},
                ensure_ascii=False,
            )
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--section", choices=list(SECTIONS))
    mode.add_argument("--page", type=int, choices=range(1, 38), metavar="1..37")
    mode.add_argument("--assemble-only", action="store_true")
    args = parser.parse_args()
    r = Renderer(args.input, args.output)
    if args.page:
        r.page_filter = args.page
        for name, (offset, expected) in SECTIONS.items():
            if offset < args.page <= offset + expected:
                r.page_offset = offset
                getattr(r, name)()
                assert len(r.pages) == 1 and r.pages[0]["id"] == args.page
                return
    if args.section:
        r.page_offset, expected = SECTIONS[args.section]
        getattr(r, args.section)()
        assert len(r.pages) == expected
        section_dir = args.output / "render-sections"
        section_dir.mkdir(exist_ok=True)
        (section_dir / f"{args.section}.json").write_text(
            json.dumps(r.pages, ensure_ascii=False, indent=2) + "\n"
        )
        return
    if args.assemble_only:
        r.pages = [load(args.output / "render-pages" / f"{n:02d}.json") for n in range(1, 38)]
    else:
        for name in SECTIONS:
            getattr(r, name)()
    r.complete()


if __name__ == "__main__":
    main()
