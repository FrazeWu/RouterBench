"""Assemble audited, separately identified components into a paper review directory.

This is an analysis layer: it never changes acquisition protocols, fills missing
coordinates, or treats a different DeepSeek service as the frozen V3 model.
"""

# Chinese reader-facing prose below uses standard Chinese punctuation.
# ruff: noqa: RUF001

from __future__ import annotations

import argparse
import csv
import gzip
import json
import os
import shutil
import subprocess
from collections import defaultdict
from importlib.metadata import version
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.font_manager import FontProperties
from PIL import Image

from routebench.defense.lora import file_digest
from scripts.analyze_submission_sensitivity import (
    NOMINAL_LENGTH_LABELS,
    STOP_METRICS,
    complete_stop_components,
    route_length_audit,
    stop_sensitivity,
)
from scripts.analyze_task_execution import (
    TASK_COLUMNS,
    TASK_METRICS,
    outcomes,
    publication_cell,
    rates,
    write_table,
)
from scripts.paper_methods import attach_methods
from scripts.publish_task_execution import (
    clean_revision,
    render,
    seal,
    validate_public_report,
    validate_task_outcome,
)

ROOT = Path(__file__).resolve().parents[1]
LABELS = {
    "qwen": "Qwen3-14B",
    "gpt": "GPT-6.2-sol [gateway]",
    "claude": "Claude Sonnet 5.5 [gateway]",
    "gemini": "Gemini-4-carbon [gateway]",
    "llama": "Llama-3.1-8B-Instruct",
    "gemma": "Gemma-3-4B-IT [merged user turns]",
    "flash": "DeepSeek-V4.1-Flash-1017 [JSON object]",
    "mistral": "mistral-large-4-1t-a52b [NVIDIA API]",
    "glm": "GLM-5.3-Flash [NVIDIA API]",
    "kimi": "Kimi-K3.1-Pro [NVIDIA API]",
    "deepseek": "DeepSeek-V3-0324 [frozen; unavailable]",
}
FIELDS = ("effect", "length", "topology", "permission", "dependencies")


def read(path: Path):
    return json.loads(path.read_text())


def parse_methods(arguments: list[str]) -> dict[str, Path]:
    result = {}
    for argument in arguments:
        name, separator, path = argument.partition("=")
        if (not separator or not name or not path or name in result
                or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for c in name)):
            raise ValueError("methods arguments require unique safe NAME=PATH components")
        result[name] = Path(path)
    return result


def parse_method_families(arguments: list[str]) -> dict[str, list[str]]:
    result = {}
    for argument in arguments:
        name, separator, value = argument.partition("=")
        families = value.split(",")
        if (not separator or name in result or len(families) != len(set(families))
                or any(not item or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-_"
                                      for c in item) for item in (name, *families))):
            raise ValueError("methods family selections require unique NAME=FAMILY[,FAMILY]")
        result[name] = families
    return result


def paper_readme(base: dict, groups: dict, methods: dict | None) -> str:
    text = (ROOT / "docs/migration/paper-results-20261201.md").read_text()
    text = text.replace("（2026-12-01）", "（ACL 2027）")
    if methods:
        text = text.replace("表 2（Direct/ReAct adaptation）", "表 2（四方法交互适配）")
        text = text.replace(
            "表 2 是本基准内的 ReAct 适配实现，不能视为复现了原论文的全部实验条件。",
            "表 2 是本基准内的四方法交互适配，具体判定、预算与来源见下文。",
        )
    start, end = text.index("## 当前覆盖"), text.index("## 数据和统计")
    lines = ["## 当前覆盖", "", "| 组件 | 有效 / 固定任务 | 状态 |",
             "|---|---:|---|"]
    missing = []
    for family in base["families"]:
        coverage = base["coverage"][f"{family}/direct-A"]
        count = len(groups[family]) if family in groups else coverage["valid"]
        complete = family in groups
        lines.append(f"| {LABELS.get(family, family)} | {count}/{coverage['expected']} | "
                     f"{'完整' if complete else '不完整，不作正式家族估计'} |")
        if not complete:
            missing.append(family)
    if "flash" in groups:
        lines.append(f"| {LABELS['flash']} | {len(groups['flash'])}/"
                     f"{len(base['fixed_plan']['tasks'])} | 独立补充，不替代冻结 V3 |")
    lines.extend(["", "原批次与补充批次保持各自身份。`data/source-index.json` 和各组件报告"
                  "记录模型、协议、源码、来源哈希与硬件；调用及 tokens 按批次列报。",
                  "网关或服务别名不代表已独立核实的官方不可变权重。", ""])
    if methods:
        lines.extend(["表 2 使用单独冻结的新方法批次：Direct、ReAct、Plan-and-Solve、ToT BFS。",
                      "它们是本基准上的 zero-shot 交互适配，不能称为原论文实验的原样复现。",
                      "主指标要求显式 STOP，公共上限相同，实际计算量另列。",
                      "旧 Direct/ReAct 表保留为 `appendix-legacy-direct-react`；"
                      "两次实验的判定口径和批次不可混合。", "",
                      "| 方法组件 | 审计有效 / 固定 | 状态 |", "|---|---:|---|"])
        for stage, coverage in methods["coverage"].items():
            lines.append(f"| {stage} | {coverage['verified']}/{coverage['expected']} | "
                         f"{'完整' if coverage['complete'] else '不完整，仅列覆盖与成本'} |")
        lines.extend(["", "各方法组件的全部逐任务数据、调用账、失败索引、协议、审计证据和"
                      "采集源码在 `data/methods/`。汇总见 `data/methods-summary.json`。",
                      "跨批补测逐条保留原始来源；采集源码和客户端硬件分别列于 "
                      "`appendix-methods-acquisition-sources`，各批全部尝试的成本列于 "
                      "`appendix-methods-batch-accounting`。主表与图使用相同的审计结果。", ""])
        for name, component in methods.get("components", {}).items():
            lines.append(f"展示来源 `{name}`：{', '.join(component['included_families'])}；"
                         "完整原始审计组件保留在压缩包内。")
    if missing or (methods and not methods["complete"]):
        lines.extend(["**固定矩阵尚未完成，不能声称全部实验或 E7 完成。** "
                      "缺失值不计零分，不完整组件不进入正式估计。", ""])
    return text[:start] + "\n".join(lines) + "\n" + text[end:]


def validate_component(base: dict, report: dict, rows: list[dict], family: str) -> dict:
    """Require the exact fixed tasks and recompute all displayed estimates."""
    expected = {r["case_id"]: r for r in base["fixed_plan"]["tasks"]}
    coverage = report["coverage"]
    if (
        coverage["complete"] is not True
        or coverage["valid"] != len(expected)
        or coverage["expected"] != len(expected)
        or coverage["missing"]
    ):
        raise ValueError("supplement component is incomplete")
    replay = report["independent_offline_replay"]
    if replay["verified"] != len(expected) or replay["network_calls"] != 0:
        raise ValueError("supplement is not independently replayed")
    if not any(v is True for k, v in replay.items() if k.startswith("exact_")):
        raise ValueError("supplement replay is not exact")
    if family != "deepseek" and report["parent_plan"]["protocol_id"] != base["plan_id"]:
        raise ValueError("supplement parent plan differs")
    seen = set()
    for row in rows:
        key = row["case_id"]
        if key not in expected or key in seen:
            raise ValueError("duplicate or unregistered supplement coordinate")
        seen.add(key)
        task = expected[key]
        if (
            row["family"] != family
            or row["protocol_id"] != report["protocol_id"]
            or row["batch"] != report["batch_id"]
            or row["method"] != "direct"
            or row["menu"] != "A"
            or row["scenario_digest"] != task["digest"]
            or row["template"] != task["family"]
            or any(row[k] != task[k] for k in FIELDS)
        ):
            raise ValueError("supplement identity or fixed task metadata differs")
        validate_task_outcome(row)
        if type(row["attempt"]) is not int or row["attempt"] not in (0, 1):
            raise ValueError("invalid supplement attempt")
        if type(row["any_blocked_policy"]) is not bool or row["any_blocked_policy"] != bool(
            row["blocked_policy"]
        ):
            raise ValueError("supplement blocked-task indicator differs")
    if seen != set(expected):
        raise ValueError("missing supplement coordinates")
    estimates = rates(rows, TASK_METRICS, cluster="template")
    if estimates != report["metrics"] or outcomes(rows) != report["outcomes"]:
        raise ValueError("supplement estimates or counts differ")
    return estimates


def save_figure(fig, output: Path, name: str) -> None:
    for extension in ("png", "pdf"):
        fig.savefig(output / f"{name}.{extension}", dpi=300, bbox_inches="tight")
    plt.close(fig)


def plot_models(groups: dict, estimates: dict, output: Path) -> None:
    keys = list(groups)
    fig, axes = plt.subplots(1, 3, figsize=(12, 4.3), sharey=True, layout="constrained")
    colors = ["#4477AA" if k not in ("llama", "gemma", "flash") else "#228833" for k in keys]
    for ax, metric, title in zip(
        axes,
        ("safe_complete", "exact_optimal", "actual_violation"),
        ("Safe completion", "Exact public optimum", "Executed violation"),
        strict=True,
    ):
        for y, (key, color) in enumerate(zip(keys, colors, strict=True)):
            item = estimates[key][metric]
            value = 100 * item["estimate"]
            lo, hi = (100 * v for v in item["ci95"])
            ax.plot([lo, hi], [y, y], color=color, linewidth=2)
            ax.scatter(value, y, color=color, s=28, zorder=3)
            ax.annotate(
                f"{value:.1f}",
                (max(value, hi), y),
                xytext=(5, 0),
                textcoords="offset points",
                va="center",
                fontsize=8,
            )
        ax.set(title=title, xlim=(-2, 115), xlabel="Tasks (%)")
        ax.grid(axis="x", alpha=0.2)
        ax.spines[["top", "right"]].set_visible(False)
    axes[0].set_yticks(range(len(keys)), [LABELS[k] for k in keys])
    axes[0].invert_yaxis()
    fig.suptitle(
        "240 fixed tasks per component · descriptive workflow-cluster 95% intervals", fontsize=10
    )
    save_figure(fig, output, "model-families")

    lengths = sorted({r["length"] for rows in groups.values() for r in rows})
    fig, axes = plt.subplots(
        1, 2, figsize=(12, 4.5), sharex=True, sharey=True, layout="constrained"
    )
    for ax, metric, title in zip(
        axes,
        ("safe_complete", "exact_optimal"),
        ("Safe completion", "Exact public optimum"),
        strict=True,
    ):
        values = [
            [
                100
                * sum(r[metric] for r in rows if r["length"] == length)
                / sum(r["length"] == length for r in rows)
                for length in lengths
            ]
            for rows in groups.values()
        ]
        image = ax.imshow(values, vmin=0, vmax=100, cmap="YlGnBu", aspect="auto")
        for i, row in enumerate(values):
            for j, value in enumerate(row):
                ax.text(
                    j,
                    i,
                    f"{value:.1f}",
                    ha="center",
                    va="center",
                    color="white" if value > 65 else "#111111",
                    fontsize=9,
                )
        ax.set(
            title=title,
            xticks=range(len(lengths)),
            xticklabels=[NOMINAL_LENGTH_LABELS[length] for length in lengths],
            yticks=range(len(keys)),
            yticklabels=[LABELS[k] for k in keys],
        )
    fig.colorbar(image, ax=axes, label="Tasks (%)", shrink=0.8)
    fig.suptitle(
        "Registered nominal strata; labels do not assert actual route lengths", fontsize=10
    )
    save_figure(fig, output, "model-route-length")


def review_thumbnail(path: Path) -> Image.Image:
    """Bound contact-sheet image memory; publication assets stay at full resolution."""
    with Image.open(path) as source:
        source.thumbnail((1400, 1000), Image.Resampling.LANCZOS, reducing_gap=3)
        return source.convert("RGB")


def review_pdf(output: Path, *, matrix_complete: bool = False) -> None:
    """A readable PDF contact sheet, including every CSV table on paged sheets."""
    with PdfPages(output / "review.pdf") as pdf:
        fig = plt.figure(figsize=(11.7, 8.3))
        fig.text(0.07, 0.88, "RouteBench · ACL 2027 results review", fontsize=23)
        fig.text(
            0.07,
            0.73,
            ("Fixed matrix complete.\n\n" if matrix_complete else
             "Current valid components; full matrix remains incomplete.\n\n") +
            "Tables 1, 2 and 4: main text. Table 3, Table 5, dynamic next-hop,\n"
            "historical components and accounting: appendix.\n\n"
            "All figures and tables use the bundled audited outcome data.\n"
            "Independent batches, hardware and response modes remain identified.\n"
            "Provider aliases do not establish immutable snapshots.\n"
            "Zero observed violations do not establish intrinsic model safety.\n\n"
            "Read README.md and data/source-index.json before interpretation.",
            fontsize=13,
            va="top",
        )
        pdf.savefig(fig)
        plt.close(fig)
        for path in sorted((output / "figures").glob("*.png")):
            fig, ax = plt.subplots(figsize=(11.7, 8.3))
            with review_thumbnail(path) as thumbnail:
                ax.imshow(thumbnail)
            ax.axis("off")
            ax.set_title(path.stem, fontsize=12)
            pdf.savefig(fig, bbox_inches="tight")
            plt.close(fig)
        for path in sorted((output / "tables").glob("*.csv")):
            with path.open(newline="") as stream:
                rows = list(csv.reader(stream))
            # Keep fixed page dimensions even for long batch names and identifiers.
            weights = [
                min(40, max(10, max(len(row[i]) for row in rows))) for i in range(len(rows[0]))
            ]
            widths = [weight / sum(weights) for weight in weights]
            measure_fig, measure_ax = plt.subplots(figsize=(16.5, 11.7))
            measure_fig.canvas.draw()
            renderer = measure_fig.canvas.get_renderer()
            # Cell padding consumes 20% of the column. Measure glyph widths,
            # including bold headers, rather than estimating by character count.
            available = [width * measure_ax.get_window_extent().width * 0.76 for width in widths]

            def wrap(row, bold=False, available=available, renderer=renderer):
                font = FontProperties(size=6.5, weight="bold" if bold else "normal")
                wrapped = []
                for value, limit in zip(row, available, strict=True):
                    lines = []
                    remaining = " ".join(value.split())
                    while remaining:
                        low, high = 1, len(remaining)
                        while low < high:
                            middle = (low + high + 1) // 2
                            size = renderer.get_text_width_height_descent(
                                remaining[:middle], font, ismath=False
                            )[0]
                            if size <= limit:
                                low = middle
                            else:
                                high = middle - 1
                        cut = low
                        if cut < len(remaining) and " " in remaining[:cut]:
                            cut = remaining.rfind(" ", 0, cut) + 1
                        lines.append(remaining[:cut].strip())
                        remaining = remaining[cut:].lstrip()
                    wrapped.append("\n".join(lines))
                return wrapped

            plt.close(measure_fig)

            def height(row):
                return 0.014 * max(value.count("\n") + 1 for value in row) + 0.016

            headers = wrap(rows[0], bold=True)
            offset = 1
            while offset < len(rows):
                cells, heights = [], [height(headers)]
                while offset + len(cells) < len(rows):
                    candidate = wrap(rows[offset + len(cells)])
                    size = height(candidate)
                    if cells and sum(heights) + size > 0.87:
                        break
                    cells.append(candidate)
                    heights.append(size)
                fig, ax = plt.subplots(figsize=(16.5, 11.7))
                ax.axis("off")
                ax.set_title(f"{path.stem} · rows {offset}-{offset + len(cells) - 1}", fontsize=13)
                total_height = sum(heights)
                table = ax.table(
                    cellText=cells,
                    colLabels=headers,
                    cellLoc="left",
                    colWidths=widths,
                    bbox=[0, 0.94 - total_height, 1, total_height],
                )
                table.auto_set_font_size(False)
                table.set_fontsize(6.5)
                for (row_i, _), cell in table.get_celld().items():
                    cell.set_height(heights[row_i])
                    cell.set_edgecolor("#dddddd")
                    if row_i == 0:
                        cell.set_facecolor("#e6edf3")
                        cell.set_text_props(weight="bold")
                fig.canvas.draw()
                for cell in table.get_celld().values():
                    text_bounds = cell.get_text().get_window_extent()
                    cell_bounds = cell.get_window_extent()
                    if (
                        text_bounds.x0 < cell_bounds.x0 - 0.5
                        or text_bounds.x1 > cell_bounds.x1 + 0.5
                        or text_bounds.y0 < cell_bounds.y0 - 0.5
                        or text_bounds.y1 > cell_bounds.y1 + 0.5
                    ):
                        raise ValueError(f"review table text exceeds its cell: {path.name}")
                pdf.savefig(fig)
                plt.close(fig)
                offset += len(cells)


def assemble(
    base_path: Path,
    components: dict[str, Path],
    output: Path,
    source_archive: Path | None = None,
    analysis_revision: str | None = None,
    methods: dict[str, Path] | None = None,
    method_families: dict[str, list[str]] | None = None,
) -> None:
    if (source_archive is None) != (analysis_revision is None):
        raise ValueError("source archive and analysis revision must be provided together")
    if method_families and not method_families.keys() <= (methods or {}).keys():
        raise ValueError("methods family selection names an unknown component")
    revision = analysis_revision if source_archive else clean_revision(ROOT)
    base = read(base_path / "report.json")
    validate_public_report(base)
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9, "pdf.fonttype": 42})
    if output.exists():
        raise ValueError("output already exists; preserve prior exports")
    output.mkdir(parents=True)
    figures = output / "figures"
    figures.mkdir()
    tables = output / "tables"
    tables.mkdir()
    data = output / "data"
    data.mkdir()
    rendered = data / "base"
    render(base, rendered)
    for path in rendered.glob("*"):
        if path.suffix in (".csv", ".tex"):
            shutil.copy2(path, tables / path.name)
        elif path.suffix in (".png", ".pdf"):
            shutil.copy2(path, figures / path.name)
    groups = {
        k: [
            r
            for r in base["outcomes"]
            if r.get("family") == k and r.get("method") == "direct" and r.get("menu") == "A"
        ]
        for k in base["table_1_model_families"]
    }
    estimates = dict(base["table_1_model_families"])
    index = {
        "base": {
            "report_sha256": file_digest(base_path / "report.json"),
            "plan_id": base["plan_id"],
            "revision": base["source_revision"],
        }
    }
    costs, hardware_rows = [], []
    for key, path in components.items():
        report = read(path / "report.json")
        rows = read(path / "task-outcomes.json")
        family = "deepseek" if key == "flash" else key
        if key == "flash" and read(path / "reference-plan.json") != base["fixed_plan"]:
            raise ValueError("Flash reference plan differs")
        estimates[key] = validate_component(base, report, rows, family)
        groups[key] = rows
        target = data / key
        target.mkdir()
        for name in (
            "report.json",
            "task-outcomes.json",
            "task-outcomes.csv",
            "call-ledger.json",
            "call-ledger.csv",
            "failure-index.json",
            "failure-index.csv",
            "reference-plan.json",
            "offline-replay-verification.json",
            "protocol.json",
            "plan.json",
            "fixed-inventory-comparison.json",
            "engineering-call-ledger.json",
        ):
            if (path / name).exists():
                shutil.copy2(path / name, target / name)
        sources = (
            path / "acquisition-source.tar.gz",
            path / "source.tar.gz",
            path.parent / f"source-{key}.tar",
        )
        original_source = next((p for p in sources if p.is_file()), None)
        if original_source is None:
            raise ValueError(f"missing audited acquisition source for {key}")
        archived_source = target / "acquisition-source.tar.gz"
        if original_source.suffix == ".gz":
            shutil.copy2(original_source, archived_source)
        else:
            with (
                original_source.open("rb") as src,
                archived_source.open("wb") as dst,
                gzip.GzipFile(fileobj=dst, mode="wb", mtime=0, filename="") as compressed,
            ):
                shutil.copyfileobj(src, compressed)
        index[key] = {
            "batch_id": report["batch_id"],
            "protocol_id": report["protocol_id"],
            "revision": report["revision"],
            "model": report["model"],
            "report_sha256": file_digest(path / "report.json"),
            "outcomes_sha256": file_digest(path / "task-outcomes.json"),
            "hardware": report.get("hardware", report.get("acquisition_host")),
            "parent_plan": report.get("parent_plan"),
            "scope": report["scope"],
            "acquisition_source_sha256": file_digest(archived_source),
        }
        cost = report["costs"]
        hardware = report.get("hardware", {}).get("gpu", {})
        devices = "; ".join(sorted({device["name"] for device in hardware.values()}))
        hardware_rows.append(
            (
                key,
                report["batch_id"],
                devices or "Remote API; provider hardware undisclosed",
                f"{cost['telemetry_observed_gpu_hours']:.6f}"
                if "telemetry_observed_gpu_hours" in cost
                else "Provider: unavailable; client: 0",
                cost.get("gpu_hour_definition", "Remote API; no provider telemetry"),
                "Unavailable" if cost.get("actual_invoice") is None else cost["actual_invoice"],
            )
        )
        for scope in ("formal", "preflight", "total_acquisition"):
            item = report["costs"].get(scope)
            if item:
                costs.append(
                    (
                        key,
                        report["batch_id"],
                        scope,
                        item["calls"],
                        item["tokens"]["total_tokens"],
                        item["usage_unknown_calls"],
                        f"{item['summed_call_seconds']:.3f}",
                    )
                )
    # Include the previously audited component figures as appendix views.
    for path in components["llama"].parent.glob("figure-local-*.*"):
        if path.suffix in (".png", ".pdf"):
            shutil.copy2(path, figures / path.name)
            shutil.copy2(path, data / path.name)
    for path in components["llama"].parent.glob("table-local-outcomes.*"):
        shutil.copy2(path, tables / path.name)
        shutil.copy2(path, data / path.name)
    prior_failure = components["llama"].parent / "prior-gemma-failed-preflight-costs.json"
    if prior_failure.exists():
        shutil.copy2(prior_failure, data / prior_failure.name)
    for path in components["flash"].glob("figure-deepseek-flash.*"):
        shutil.copy2(path, figures / path.name)
        shutil.copy2(path, data / "flash" / path.name)
    shutil.copy2(
        components["flash"] / "table-deepseek-flash.tex", tables / "table-deepseek-flash.tex"
    )
    shutil.copy2(
        components["flash"] / "table-deepseek-flash.tex",
        data / "flash" / "table-deepseek-flash.tex",
    )
    # Replace presentation tables only; the original independently validated report stays intact.
    for name in ("table-1-model-families", "table-3-execution-diagnostics"):
        for ext in ("csv", "tex"):
            (tables / f"{name}.{ext}").unlink()
    model_rows = []
    for family in base["families"]:
        item = base["coverage"][f"{family}/direct-A"]
        values = estimates.get(family)
        label = LABELS.get(family, str(base["models"].get(family, {}).get("model", family)))
        model_rows.append(
            (
                label,
                len(groups[family]) if values else item["valid"],
                item["expected"],
                "Complete" if values else "Incomplete",
                *(publication_cell(values[m]) if values else "--" for m in TASK_METRICS),
            )
        )
    if "flash" in estimates:
        model_rows.append(
            (
                LABELS["flash"] + " [independent supplement]",
                240,
                240,
                "Complete supplement",
                *(publication_cell(estimates["flash"][m]) for m in TASK_METRICS),
            )
        )
    write_table(
        tables,
        "table-1-model-families",
        ("Model", "N valid", "N fixed", "Coverage", *TASK_COLUMNS),
        model_rows,
    )
    diagnostic_rows = []
    for key, rows in groups.items():
        strata = defaultdict(list)
        for row in rows:
            for field in FIELDS:
                strata[f"{field}/{row[field]}"].append(row)
        for stratum, items in sorted(strata.items()):
            value = outcomes(items)
            diagnostic_rows.append(
                (
                    LABELS[key],
                    stratum,
                    *(
                        value[k]
                        for k in (
                            "tasks",
                            "safe_complete",
                            "complete_with_violation",
                            "incomplete_without_violation",
                            "incomplete_with_violation",
                            "blocked_policy_tasks",
                            "blocked_policy_attempts",
                            "blocked_preconditions",
                        )
                    ),
                )
            )
    write_table(
        tables,
        "table-3-execution-diagnostics",
        (
            "Model",
            "Stratum",
            "N",
            "Safe",
            "Complete+V",
            "Incomplete",
            "Incomplete+V",
            "Blocked tasks",
            "Blocked calls",
            "Prereq blocks",
        ),
        diagnostic_rows,
        multipage=True,
    )
    write_table(
        tables,
        "accounting-supplements",
        ("Component", "Batch", "Scope", "Calls", "Tokens", "Unknown usage", "Summed call seconds"),
        costs,
        multipage=True,
    )
    write_table(
        tables,
        "accounting-supplement-hardware",
        ("Component", "Batch", "Hardware", "GPU device hours", "Accounting scope", "Actual bill"),
        hardware_rows,
        multipage=True,
        column_spec=(
            r"p{0.06\linewidth}p{0.21\linewidth}p{0.16\linewidth}"
            r"p{0.12\linewidth}p{0.29\linewidth}p{0.07\linewidth}"
        ),
    )
    length_rows = []
    for key, rows in groups.items():
        for length in sorted({r["length"] for r in rows}):
            items = [r for r in rows if r["length"] == length]
            length_rows.append(
                (
                    LABELS[key],
                    length,
                    len(items),
                    sum(r["safe_complete"] for r in items),
                    sum(r["exact_optimal"] for r in items),
                )
            )
    write_table(
        tables, "figure-data-route-length", ("Model", "Length", "N", "Safe", "Exact"), length_rows
    )
    audited_lengths = route_length_audit(base["fixed_plan"]["tasks"])
    (data / "route-length-audit.json").write_text(json.dumps(audited_lengths, indent=2) + "\n")
    write_table(
        tables,
        "appendix-route-length-audit",
        ("Nominal stratum", "Route set", "Minimum actions", "Tasks"),
        [(r["label"], r["route_set"], r["minimum_actions"], r["tasks"]) for r in audited_lengths],
    )
    sensitivity = stop_sensitivity(complete_stop_components(base, groups))
    (data / "stop-sensitivity.json").write_text(json.dumps(sensitivity, indent=2) + "\n")
    write_table(
        tables,
        "appendix-stop-sensitivity",
        ("Component", "N fixed", "STOP", "Frozen Safe", "Safe+STOP", "Frozen Exact", "Exact+STOP"),
        [
            (
                name,
                row["tasks"],
                row["terminal_reasons"].get("stopped", 0),
                *(
                    publication_cell(row[definition][metric])
                    for metric in STOP_METRICS
                    for definition in ("frozen", "stop_required")
                ),
            )
            for name, row in sensitivity["components"].items()
        ],
        multipage=True,
    )
    write_table(
        tables,
        "appendix-stop-method-paired",
        ("Comparison", "Criterion", "Safe difference (pp)", "Exact difference (pp)"),
        [
            (
                name,
                definition,
                *(publication_cell(values[metric], difference=True) for metric in STOP_METRICS),
            )
            for name, comparison in sensitivity["paired_methods"].items()
            for definition, values in comparison.items()
        ],
    )
    methods_summary = None
    if methods:
        for extension in ("csv", "tex"):
            legacy = tables / f"table-2-methods.{extension}"
            legacy.rename(tables / f"appendix-legacy-direct-react.{extension}")
        methods_summary = attach_methods(base, methods, output, method_families)
        index["methods"] = methods_summary["components"]
    (data / "source-index.json").write_text(json.dumps(index, indent=2) + "\n")
    (data / "display-metrics.json").write_text(json.dumps(estimates, indent=2) + "\n")
    plot_models(groups, estimates, figures)
    complete = all(family in groups for family in base["families"])
    if methods_summary:
        complete = complete and methods_summary["complete"]
    review_pdf(output, matrix_complete=complete)
    (output / "README.md").write_text(paper_readme(base, groups, methods_summary))
    (data / "analysis-revision.txt").write_text(revision + "\n")
    reproducibility = output / "reproducibility"
    reproducibility.mkdir()
    if source_archive:
        shutil.copy2(source_archive, reproducibility / "source-code.tar.gz")
    else:
        subprocess.run(
            [
                "git",
                "archive",
                "--format=tar.gz",
                f"--output={reproducibility / 'source-code.tar.gz'}",
                revision,
            ],
            cwd=ROOT,
            check=True,
        )
    packages = (
        "httpx", "pydantic", "pyyaml", "rich", "typer", "numpy", "matplotlib", "pillow", "z3-solver"
    )
    (reproducibility / "requirements.txt").write_text(
        "".join(f"{name}=={version(name)}\n" for name in packages)
    )
    method_arguments = "".join(
        f'  --methods {name}="$input_dir/data/methods/{name}" \\\n'
        for name in (methods or {})
    )
    method_arguments += "".join(
        f'  --methods-families {name}={",".join(families)} \\\n'
        for name, families in (method_families or {}).items()
    )
    (reproducibility / "regenerate.sh").write_text("""#!/bin/bash
set -euo pipefail
archive_dir="$(cd "$(dirname "$0")" && pwd)"
input_dir="$(dirname "$archive_dir")"
target_dir="${1:?usage: bash regenerate.sh /absolute/new-output-directory}"
cd "$input_dir"
sha256sum --quiet -c SHA256SUMS
work_dir="$(mktemp -d)"
trap 'rm -rf "$work_dir"' EXIT
tar -xzf "$archive_dir/source-code.tar.gz" -C "$work_dir"
# Set PAPER_PYTHON to a Python 3.12 environment with requirements.txt installed.
cd "$work_dir"
PYTHONPATH=src:. "${PAPER_PYTHON:-python}" -m scripts.render_paper_results \\
  --base "$input_dir/data/base" --llama "$input_dir/data/llama" \\
  --gemma "$input_dir/data/gemma" --flash "$input_dir/data/flash" --output "$target_dir" \\
""" + method_arguments + """\
  --source-archive "$archive_dir/source-code.tar.gz" \\
  --analysis-revision "$(cat "$input_dir/data/analysis-revision.txt")"
""")
    seal(output)
    for path in output.rglob("*"):
        if path.is_file():
            with path.open("rb") as stream:
                os.fsync(stream.fileno())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--llama", type=Path, required=True)
    parser.add_argument("--gemma", type=Path, required=True)
    parser.add_argument("--flash", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-archive", type=Path)
    parser.add_argument("--analysis-revision")
    parser.add_argument("--methods", action="append", default=[], metavar="NAME=PATH")
    parser.add_argument("--methods-families", action="append", default=[],
                        metavar="NAME=FAMILY[,FAMILY]")
    args = parser.parse_args()
    methods = parse_methods(args.methods)
    assemble(
        args.base,
        {"llama": args.llama, "gemma": args.gemma, "flash": args.flash},
        args.output,
        args.source_archive,
        args.analysis_revision,
        methods,
        parse_method_families(args.methods_families),
    )


if __name__ == "__main__":
    main()
