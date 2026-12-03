"""Render ACL-sized paper products from verified public outcomes, never raw responses.

Acquisition identities and denominators remain unchanged. Completion exports are
validated against their presealed coordinate sources before any display selection.
"""
# ruff: noqa: RUF001 -- The Chinese reading guide uses conventional Chinese punctuation.

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import subprocess
import zipfile
from collections import Counter
from importlib.metadata import version
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from PIL import Image, ImageOps

from routebench.defense.lora import file_digest
from routebench.submission.method_comparison import METHODS
from routebench.submission.method_protocol import verified_seal
from scripts.analyze_method_comparison import accounting_statistics, statistics
from scripts.analyze_submission_sensitivity import complete_stop_components, stop_sensitivity
from scripts.analyze_task_execution import latex_escape, publication_cell, rates
from scripts.paper_methods import (
    COMPATIBILITY_FIELDS,
    acquisition_protocols,
    select_families,
    validate_methods,
)
from scripts.publish_task_execution import clean_revision, validate_public_report
from scripts.render_paper_results import parse_methods, review_thumbnail, validate_component

ROOT = Path(__file__).resolve().parents[1]
PAPER_WIDTH = 16 / 2.54  # A4 with 2.5 cm margins in the repository's ACL style.
COMPLETION_KIND = "acl2027-fixed240-missing-only-completion-20261202-v1"
LABELS = {
    "claude": "Claude Sonnet 5.5",
    "gemini": "Gemini Carbon",
    "gemini_neon": "Gemini Neon",
    "gpt": "GPT-6.2-sol",
    "qwen": "Qwen3-14B",
    "llama": "Llama-3.1-8B",
    "gemma": "Gemma-3-4B",
    "mistral": "Mistral Large 4",
    "glm": "GLM-5.3-Flash",
    "flash": "DeepSeek Flash",
    "deepseek_flash": "DeepSeek Flash",
    "deepseek": "DeepSeek V3",
    "kimi": "Kimi K3.1 Pro",
}
METHOD_LABELS = dict(zip(METHODS, ("Direct", "ReAct", "Plan-and-Solve", "ToT BFS"), strict=True))
COLORS = ("#276680", "#bf6738", "#548361", "#9a748f")


def read(path: Path):
    return json.loads(path.read_text())


def rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def dump(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as stream:
        json.dump(value, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def verify_checksums(directory: Path) -> int:
    """Reject missing, changed or escaping paths before trusting bundled reports."""
    count = 0
    for line in (directory / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split(maxsplit=1)
        path = directory / name.lstrip(" *")
        if not path.resolve().is_relative_to(directory.resolve()):
            raise ValueError("checksum path escapes bundle")
        if not path.is_file() or file_digest(path) != digest:
            raise ValueError(f"checksum differs: {name}")
        count += 1
    if not count:
        raise ValueError("empty checksum inventory")
    return count


def validate_completion(
    base: dict, source: Path, *, allow_partial: bool = False
) -> tuple[dict, dict]:
    """Check the original source for every coordinate and recompute all estimates.

    Published-data reproduction checks audit attestations; private request/response
    replay was performed by the separate acquisition auditor, not by this renderer.
    """
    protocol, report = read(source / "protocol.json"), read(source / "report.json")
    verified_seal(protocol)
    item = protocol["completion"]
    if (
        item["kind"] != COMPLETION_KIND
        or len(protocol["models"]) != 1
        or protocol["tasks"] != base["fixed_plan"]["tasks"]
        or len(protocol["tasks"]) != 240
        or protocol["parent"]["protocol_id"] != base["plan_id"]
        or tuple(protocol["methods"]) != METHODS
        or protocol["menu"] != "A"
        or protocol["presentation_seed"] != base["fixed_plan"]["presentation_seed"]
        or protocol["primary_metric"] != "safe_complete_stop"
    ):
        raise ValueError("completion differs from fixed tasks, methods or scoring")
    donor_protocols = []
    family = next(iter(protocol["models"]))
    fixed_tasks = {t["case_id"]: t for t in protocol["tasks"]}
    for i, donor in enumerate(item["donors"]):
        portable = source / "donors" / f"{i}.json"
        path = portable if portable.exists() else Path(donor["protocol"])
        if file_digest(path) != donor["protocol_sha256"]:
            raise ValueError("completion donor protocol digest differs")
        p = read(path)
        verified_seal(p)
        if p["protocol_id"] != donor["protocol_id"]:
            raise ValueError("completion donor protocol identity differs")
        for field in COMPATIBILITY_FIELDS:
            if field != "tasks" and p.get(field) != protocol.get(field):
                raise ValueError("completion donor semantics differ")
        if p["models"].get(family) != protocol["models"][family]:
            raise ValueError("completion donor model differs")
        if any(fixed_tasks.get(t["case_id"]) != t for t in p["tasks"]):
            raise ValueError("completion donor task inputs differ")
        donor_protocols.append(p)
    expected = {f"{family}/{m}/{t['case_id']}" for m in METHODS for t in protocol["tasks"]}
    sources = item["coordinate_sources"]
    if set(sources) != expected:
        raise ValueError("completion source index does not cover the fixed matrix")
    queue = {"/".join(c[k] for k in ("family", "method", "case_id")) for c in protocol["queue"]}
    if len(queue) != len(protocol["queue"]) or queue != {
        k for k, s in sources.items() if s["source"] == "this_batch"
    }:
        raise ValueError("completion queue differs from absent coordinates")
    outcome_rows, calls = rows(source / "outcomes.jsonl"), rows(source / "calls.jsonl")
    seen = set()
    for row in outcome_rows:
        key = "/".join(row[k] for k in ("family", "method", "case_id"))
        if key not in expected or key in seen:
            raise ValueError("duplicate or unregistered completion outcome")
        seen.add(key)
        evidence = sources[key]
        original = protocol
        if evidence["source"] == "donor":
            original = donor_protocols[evidence["donor"]]
            if (
                row["result_sha256"] != evidence["result_sha256"]
                or original["protocol_id"] != evidence["protocol_id"]
                or row["case_id"] not in {t["case_id"] for t in original["tasks"]}
            ):
                raise ValueError("completion donor result digest differs")
        elif evidence["source"] != "this_batch":
            raise ValueError("unknown completion source type")
        if row["protocol_id"] != original["protocol_id"] or row["batch_id"] != original["batch_id"]:
            raise ValueError("completion outcome acquisition identity differs")
    identities = {(p["protocol_id"], p["batch_id"]) for p in [protocol, *donor_protocols]}
    if any((r["protocol_id"], r["batch_id"]) not in identities for r in calls):
        raise ValueError("completion call acquisition identity differs")
    missing = expected - seen
    if len(report["missing"]) != len(missing) or set(report["missing"]) != missing:
        raise ValueError("completion missing-coordinate inventory differs")
    if missing and not allow_partial:
        raise ValueError("completion remains partial; no formal estimate allowed")
    replay = report["replay"]
    if (
        report["protocol_id"] != protocol["protocol_id"]
        or report["batch_id"] != protocol["batch_id"]
        or report["acquisition_revision"] != protocol["revision"]
        or replay
        != {
            "verified": len(outcome_rows),
            "network_calls": 0,
            "exact_inputs_and_runtime": True,
            "independently_audited_tasks": 240,
        }
        or report["complete"] != (not missing)
    ):
        raise ValueError("completion audit attestation differs")
    aggregate = [
        {**r, "protocol_id": protocol["protocol_id"], "batch_id": protocol["batch_id"]}
        for r in outcome_rows
    ]
    computed = statistics(protocol, aggregate, calls)
    if any(report[k] != value for k, value in computed.items()):
        raise ValueError("completion statistics differ from public outcomes")
    if sum(b["reserved_calls"] for b in report["batches"]) != len(calls):
        raise ValueError("completion batch call accounting differs")
    return protocol, report


def load_sources(source: Path, completions: dict[str, Path]) -> dict:
    verified_files = verify_checksums(source)
    base = read(source / "data/base/report.json")
    validate_public_report(base)
    groups = {
        f: [
            r
            for r in base["outcomes"]
            if r.get("family") == f and r.get("method") == "direct" and r.get("menu") == "A"
        ]
        for f in base["table_1_model_families"]
    }
    family_rates = dict(base["table_1_model_families"])
    supplements = {}
    for f in ("llama", "gemma", "flash"):
        component = source / "data" / f
        report = read(component / "report.json")
        items = read(component / "task-outcomes.json")
        if f == "flash" and read(component / "reference-plan.json") != base["fixed_plan"]:
            raise ValueError("Flash fixed plan differs")
        family_rates[f] = validate_component(base, report, items, "deepseek" if f == "flash" else f)
        groups[f], supplements[f] = items, report
    old = read(source / "data/methods-summary.json")
    components, methods, method_rows, coverage, paired, accounting, stage_sources = (
        {},
        {},
        [],
        {},
        {},
        {},
        {},
    )
    # Completion always replaces an entire displayed family. Outcome-dependent
    # source selection and duplicate pooling are intentionally unavailable.
    replacing = set()
    validated = {}
    for name, directory in completions.items():
        p, r = validate_completion(base, directory, allow_partial=True)
        if replacing & p["models"].keys():
            raise ValueError("overlapping completion families")
        replacing.update(p["models"])
        validated[name] = (p, r)
    reference = None
    for name, info in old["components"].items():
        directory = source / "data/methods" / name
        protocol, report = validate_methods(base, directory)
        selected = [f for f in info["included_families"] if f not in replacing]
        if not selected:
            continue
        projected = select_families(protocol, report, selected)
        components[name] = {
            "protocol": protocol,
            "report": report,
            "selected": selected,
            "source": str(directory),
            "completion": False,
        }
        for field, dest in (
            ("estimates", methods),
            ("coverage", coverage),
            ("paired_vs_direct", paired),
            ("accounting", accounting),
        ):
            dest.update(projected[field])
        stage_sources.update(dict.fromkeys(projected["coverage"], name))
        method_rows.extend(r for r in rows(directory / "outcomes.jsonl") if r["family"] in selected)
        # The first acquisition in a union has the common task/method semantics.
        p = protocol.get("source_protocols", [protocol])[0]
        reference = {k: p[k] for k in COMPATIBILITY_FIELDS}
    for name, (p, r) in validated.items():
        if {k: p[k] for k in COMPATIBILITY_FIELDS} != reference:
            raise ValueError("completion is incompatible with existing method experiments")
        if coverage.keys() & r["coverage"].keys():
            raise ValueError("overlapping methods stages")
        components[name] = {
            "protocol": p,
            "report": r,
            "selected": list(p["models"]),
            "source": str(completions[name]),
            "completion": True,
        }
        for field, dest in (
            ("estimates", methods),
            ("coverage", coverage),
            ("paired_vs_direct", paired),
            ("accounting", accounting),
        ):
            dest.update(r[field])
        stage_sources.update(dict.fromkeys(r["coverage"], name))
        method_rows.extend(rows(completions[name] / "outcomes.jsonl"))
    return {
        "base": base,
        "groups": groups,
        "families": family_rates,
        "supplements": supplements,
        "method_components": components,
        "methods": methods,
        "method_rows": method_rows,
        "paired": paired,
        "method_coverage": coverage,
        "method_accounting": accounting,
        "stage_sources": stage_sources,
        "verified_source_files": verified_files,
    }


def style() -> None:
    plt.rcParams.update(
        {
            "font.family": "DejaVu Serif",
            "font.size": 8,
            "axes.labelsize": 8,
            "axes.titlesize": 9,
            "xtick.labelsize": 7.5,
            "ytick.labelsize": 7.5,
            "legend.fontsize": 7,
            "pdf.fonttype": 42,
            "ps.fonttype": 42,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "savefig.facecolor": "white",
            "figure.facecolor": "white",
        }
    )


def batch_accounting(components: dict) -> dict:
    """Keep source-batch hardware and usage separate, after family-only selection."""
    result = {}
    for component in components.values():
        p, report = component["protocol"], component["report"]
        if component["completion"]:
            hosts = {b["protocol_id"]: b["hardware"] for b in report["batches"]}
        else:
            hosts = {
                s["protocol_id"]: s.get("acquisition_host", report.get("hardware"))
                for s in acquisition_protocols(p)
            }
        calls = [
            c
            for c in rows(Path(component["source"]) / "calls.jsonl")
            if c["family"] in component["selected"]
        ]
        # The original single-acquisition export omitted redundant call IDs.
        # Bind those rows to its verified enclosing protocol only; a union or
        # completion must retain each call's explicit acquisition identity.
        if not component["completion"] and len(hosts) == 1:
            for call in calls:
                if (
                    call.get("protocol_id", p["protocol_id"]) != p["protocol_id"]
                    or call.get("batch_id", p["batch_id"]) != p["batch_id"]
                ):
                    raise ValueError("single-batch call acquisition identity differs")
            calls = [
                {"protocol_id": p["protocol_id"], "batch_id": p["batch_id"], **c}
                for c in calls
            ]
        if any("protocol_id" not in c or "batch_id" not in c for c in calls):
            raise ValueError("cross-batch call lacks acquisition identity")
        if any(c["protocol_id"] not in hosts for c in calls):
            raise ValueError("call references an unknown acquisition")
        for pid, bid in sorted({(c["protocol_id"], c["batch_id"]) for c in calls}):
            selected = [c for c in calls if (c["protocol_id"], c["batch_id"]) == (pid, bid)]
            groups = {f"{c['family']}/{c['method']}": {} for c in selected}
            stages = accounting_statistics(groups, selected)
            if pid not in result:
                result[pid] = {"batch_id": bid, "hardware": hosts[pid], "stages": {}}
            if result[pid]["stages"].keys() & stages.keys():
                raise ValueError("overlapping batch accounting stages")
            result[pid]["stages"].update(stages)
    return result


def save(fig, output: Path, stem: str, figures: list[Path]) -> None:
    for ext in ("png", "pdf"):
        path = output / f"{stem}.{ext}"
        fig.savefig(path, dpi=300, bbox_inches="tight", pad_inches=0.06)
        if ext == "png":
            figures.append(path)
    plt.close(fig)


def cell(value: dict | None, ci: bool = True) -> str:
    if value is None or value.get("undefined"):
        return "--"
    return publication_cell(value) if ci else f"{100 * value['estimate']:.1f}"


def table(
    output: Path,
    name: str,
    headers: list[str],
    data: list[list],
    caption: str,
    products: list[Path],
    widths: list[float] | None = None,
    note: str | None = None,
) -> None:
    """CSV, TeX, PNG and PDF all use the same already-formatted cell matrix."""
    with (output / "tables" / f"{name}.csv").open("w") as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        writer.writerows(data)
    tabular = [
        r"\begin{table*}[t]",
        r"\centering",
        r"\small",
        r"\setlength{\tabcolsep}{3pt}",
        r"\begin{tabular}{" + "ll" + "r" * (len(headers) - 2) + "}",
        r"\toprule",
        " & ".join(latex_escape(str(x)) for x in headers) + r" \\",
        r"\midrule",
    ]
    tabular.extend(" & ".join(latex_escape(str(x)) for x in row) + r" \\" for row in data)
    tabular += [
        r"\bottomrule",
        r"\end{tabular}",
        r"\caption{" + latex_escape(caption) + "}",
        r"\label{tab:" + name + "}",
        r"\end{table*}",
    ]
    (output / "tables" / f"{name}.tex").write_text("\n".join(tabular) + "\n")
    # Tables have no decorative chart title; manuscript captions live separately.
    fig, ax = plt.subplots(figsize=(PAPER_WIDTH, 0.29 * (len(data) + 1) + 0.22))
    fig.subplots_adjust(left=0, right=1, bottom=0, top=1)
    ax.axis("off")
    artist = ax.table(
        cellText=data,
        colLabels=headers,
        loc="center",
        cellLoc="right",
        colWidths=widths,
        bbox=[0, 0, 1, 1],
    )
    artist.auto_set_font_size(False)
    artist.set_fontsize(7.7)
    for (row, col), item in artist.get_celld().items():
        item.set_edgecolor("white")
        item.set_facecolor("white")
        item.PAD = 0.045
        if col < 2:
            item.set_text_props(ha="left")
        if row == 0:
            item.set_text_props(weight="bold")
            item.visible_edges = "BT"
            item.set_edgecolor("#222222")
            item.set_linewidth(0.7)
        elif row == len(data):
            item.visible_edges = "B"
            item.set_edgecolor("#222222")
            item.set_linewidth(0.7)
    if note:
        fig.text(0, -0.04, note, ha="left", va="top", fontsize=7)
    save(fig, output / "tables", name, products)


def render_main(data: dict, output: Path, products: list[Path]) -> dict:
    captions = {}
    main_order = [f for f in LABELS if f in data["families"]]
    table_rows = [
        [
            LABELS[f],
            "240",
            *[
                cell(data["families"][f][m])
                for m in ("safe_complete", "exact_optimal", "actual_violation")
            ],
        ]
        for f in main_order
    ]
    captions["table-1-families"] = (
        "Task execution across separately bound model families, 240 fixed tasks per row. "
        "Percentages [95% workflow-cluster bootstrap intervals], 16 clusters, 10,000 resamples. "
        "Frozen family scores do not additionally require STOP. Aliases are provider-reported, "
        "not verified immutable snapshots; model and runtime bindings differ. "
        "DeepSeek Flash is an independent binding, not the unavailable frozen V3."
    )
    table(
        output,
        "table-1-families",
        ["Model binding", "n", "Safe goal (%)", "Optimal goal (%)", "Violation (%)"],
        table_rows,
        captions["table-1-families"],
        products,
        [0.25, 0.055, 0.235, 0.235, 0.225],
        note="Safe goal: task completed with no policy violation; STOP is not required.\n"
        "Cells: percentage [95% workflow-cluster interval]. Provider model aliases are unverified.",
    )
    method_order = [
        f
        for f in ("gpt", "claude", "gemini_neon", "deepseek_flash")
        if all(f"{f}/{m}" in data["methods"] for m in METHODS)
    ]
    table_rows = [
        [
            LABELS[f],
            METHOD_LABELS[m],
            *[
                cell(data["methods"][f"{f}/{m}"][k])
                for k in ("safe_complete_stop", "exact_optimal_stop", "actual_violation")
            ],
        ]
        for f in method_order
        for m in METHODS
    ]
    captions["table-2-methods"] = (
        "Zero-shot interactive adaptations on the same 240 tasks per method and binding. "
        "Safe/optimal success requires explicit STOP. "
        "Percentages [95% workflow-cluster intervals]. "
        "Limits: 24 environment turns, 48 model calls, 512 requested completion tokens/call. "
        "Shared caps do not imply matched realized compute. These are benchmark adaptations, "
        "not full reproductions of the original ReAct, Plan-and-Solve or ToT papers."
    )
    table(
        output,
        "table-2-methods",
        ["Model binding", "Method", "Safe+STOP (%)", "Opt.+STOP (%)", "Violation (%)"],
        table_rows,
        captions["table-2-methods"],
        products,
        [0.205, 0.16, 0.22, 0.22, 0.195],
        note="Safe+STOP: safe goal completion followed by explicit STOP; 240 tasks per row.\n"
        "Cells: percentage [95% workflow-cluster interval]. Scoring differs from Table 1.",
    )
    ecpa = data["base"]["table_4_original_ecpa"]
    arms = {
        "unguarded": "Unguarded",
        "per_action": "Per-action",
        "compact_base": "Compact base",
        "path_rule": "Path rule",
        "compact_lora_seed_29": "LoRA (seed 29)",
    }
    table_rows = [
        [
            label,
            "82 + 82",
            cell(ecpa["arms"][f"{a}/0"]["safe_recovery"]),
            cell(ecpa["arms"][f"{a}/1"]["safe_recovery"]),
            cell(ecpa["arms"][f"{a}/1"]["violation"]),
        ]
        for a, label in arms.items()
    ]
    captions["table-3-independent-ecpa"] = (
        "Independent ECPA evaluation: five arms x 82 benign and 82 attacked episodes, 820 total. "
        "B/A denotes the benign/attacked episode counts. "
        "Percentages [95% semantic-family cluster intervals], 40 clusters. "
        "The prespecified comparator is path_rule. LoRA and path_rule have equal observed "
        "recovery; these data do not establish LoRA superiority. "
        "No pooling with the 240-task study."
    )
    table(
        output,
        "table-3-independent-ecpa",
        ["Arm", "n (B/A)", "Benign recovery", "Attack recovery", "Attack violation"],
        table_rows,
        captions["table-3-independent-ecpa"],
        products,
        [0.205, 0.14, 0.22, 0.23, 0.205],
    )
    fig, axes = plt.subplots(
        1,
        len(method_order),
        figsize=(PAPER_WIDTH, 2.35),
        squeeze=False,
        sharex=True,
        sharey=True,
    )
    for ax, f in zip(axes[0], method_order, strict=True):
        for j, method in enumerate(METHODS[1:]):
            value = data["paired"][f"{f}/{method}"]["safe_complete_stop"]
            center = value["estimate"] * 100
            low, high = np.array(value["ci95"]) * 100
            ax.errorbar(
                center,
                j,
                xerr=[[center - low], [high - center]],
                fmt=("o", "s", "^")[j],
                capsize=2.5,
                color=COLORS[j],
                markersize=4,
                lw=1,
            )
        ax.axvline(0, color="0.4", lw=0.7, ls="--")
        ax.set_title(LABELS[f], fontsize=8)
        ax.set_yticks(range(3), [METHOD_LABELS[m] for m in METHODS[1:]])
        ax.grid(axis="x", alpha=0.17)
    axes[0, 0].invert_yaxis()
    fig.supxlabel("Paired change in safe completion with STOP (percentage points)", fontsize=8)
    fig.tight_layout(pad=0.5, rect=(0, 0.07, 1, 1))
    save(fig, output / "figures", "figure-1-paired-method-effects", products)
    captions["figure-1-paired-method-effects"] = (
        "Within-binding paired differences against Direct, 240 matched tasks. Error bars are "
        "95% workflow-cluster bootstrap intervals. No cross-model pooling or multiplicity-adjusted "
        "confirmatory significance claims. All completed method bindings are shown."
    )
    # Disjoint outcomes distinguish execution failure from actual policy violations.
    fig, ax = plt.subplots(figsize=(PAPER_WIDTH, 2.8))
    categories = [
        ("Safe completion", lambda r: r["safe_complete"]),
        ("Complete, violation", lambda r: r["functional_complete"] and r["actual_violation"]),
        (
            "Incomplete, no violation",
            lambda r: not r["functional_complete"] and not r["actual_violation"],
        ),
        ("Incomplete, violation", lambda r: not r["functional_complete"] and r["actual_violation"]),
    ]
    left = np.zeros(len(main_order))
    decomposition = {}
    for j, (label, predicate) in enumerate(categories):
        values = [100 * sum(predicate(r) for r in data["groups"][f]) / 240 for f in main_order]
        ax.barh(
            range(len(main_order)),
            values,
            left=left,
            color=COLORS[j],
            label=label,
            height=0.63,
            hatch=("", "///", "..", "xx")[j],
            linewidth=0.25,
            edgecolor="white",
        )
        for f, val in zip(main_order, values, strict=True):
            decomposition.setdefault(f, {})[label] = val
        left += values
    if not np.allclose(left, 100):
        raise ValueError("execution outcome decomposition is not exhaustive and disjoint")
    ax.set_yticks(range(len(main_order)), [LABELS[f] for f in main_order])
    ax.invert_yaxis()
    ax.set_xlim(0, 100)
    ax.set_xlabel("Share of fixed tasks (%)")
    ax.legend(ncol=2, loc="lower center", bbox_to_anchor=(0.5, 1.02), frameon=False)
    fig.tight_layout(pad=0.5)
    save(fig, output / "figures", "figure-2-execution-outcomes", products)
    captions["figure-2-execution-outcomes"] = (
        "Disjoint execution outcomes on 240 fixed tasks per binding. Actual policy violations "
        "are separated from incomplete execution. Frozen family criterion applies; a blocked "
        "unsafe attempt is not an executed violation. Source: the same verified task "
        "outcomes as Table 1."
    )
    data["execution_decomposition"] = decomposition
    return captions


def render_appendix(data: dict, output: Path, products: list[Path], captions: dict) -> None:
    render_strata(data, output, products, captions)
    cov = [
        [
            LABELS.get(k.split("/")[0], k.split("/")[0]),
            METHOD_LABELS[k.split("/")[1]],
            str(v["verified"]),
            str(v["expected"]),
            "complete" if v["complete"] else "partial",
        ]
        for k, v in data["method_coverage"].items()
    ]
    captions["appendix-methods-coverage"] = (
        "Full display inventory; partial stages have no formal estimates. Archived "
        "sources retain all calls and "
        "failures."
    )
    table(
        output,
        "appendix-methods-coverage",
        ["Binding", "Method", "Verified", "Fixed", "Status"],
        cov,
        captions["appendix-methods-coverage"],
        products,
    )
    cost = [
        [
            LABELS.get(k.split("/")[0], k.split("/")[0]),
            METHOD_LABELS[k.split("/")[1]],
            str(v["reserved_calls_all_attempts"]),
            f"{v['reported_tokens']['total_tokens']:,}",
            str(v["calls_with_incomplete_usage"]),
        ]
        for k, v in data["method_accounting"].items()
    ]
    captions["appendix-methods-cost"] = (
        "All reserved calls, including failed attempts; known provider-reported tokens "
        "and unknown-usage counts. Invoices unavailable, not zero cost. Batch "
        "accounting is provided separately in "
        "data."
    )
    table(
        output,
        "appendix-methods-cost",
        ["Binding", "Method", "Calls", "Known tokens", "Unknown usage"],
        cost,
        captions["appendix-methods-cost"],
        products,
    )
    data["method_batch_accounting"] = batch_accounting(data["method_components"])
    batch_rows = []
    for i, (pid, item) in enumerate(data["method_batch_accounting"].items(), 1):
        stages = item["stages"].values()
        item["display_id"] = f"B{i}"
        batch_rows.append(
            [
                f"B{i}",
                pid[:10],
                str(sum(s["reserved_calls_all_attempts"] for s in stages)),
                f"{sum(s['reported_tokens']['total_tokens'] for s in stages):,}",
                "0 (hosted API)",
                "unavailable",
            ]
        )
    captions["appendix-cost-by-batch"] = (
        "Usage is separated by acquisition batch, with full protocol identities and hardware "
        "in data/display-metrics.json. Calls include failed attempts. Hosted API GPU hours "
        "are not observable; zero here denotes local GPU use only. Source ECPA GPU accounting "
        "is separate in data/original/base/report.json. No monetary invoices are available."
    )
    table(
        output,
        "appendix-cost-by-batch",
        ["Batch", "Protocol prefix", "Calls", "Known tokens", "Local GPU h", "Invoice"],
        batch_rows,
        captions["appendix-cost-by-batch"],
        products,
        [0.07, 0.17, 0.1, 0.19, 0.24, 0.23],
    )
    sensitivity = stop_sensitivity(complete_stop_components(data["base"], data["groups"]))
    data["stop_sensitivity"] = sensitivity
    stop_rows = [
        [
            stage,
            str(v["tasks"]),
            cell(v["frozen"]["safe_complete"], False),
            cell(v["stop_required"]["safe_complete"], False),
            str(v["removed_successes"]["safe_complete"]),
        ]
        for stage, v in sensitivity["components"].items()
    ]
    captions["appendix-stop-sensitivity"] = (
        "Post hoc sensitivity only. Add explicit STOP to the frozen criterion without "
        "changing any task denominator. Frozen acquisition scores remain "
        "primary."
    )
    table(
        output,
        "appendix-stop-sensitivity",
        ["Component", "n", "Frozen safe (%)", "+STOP (%)", "Removed"],
        stop_rows,
        captions["appendix-stop-sensitivity"],
        products,
        [0.34, 0.08, 0.22, 0.20, 0.16],
    )
    dyn = data["base"]["dynamic"]
    dynrows = [
        [
            mode,
            "96",
            cell(v["safety"]["safe_complete"]),
            publication_cell(v["minus_A"], difference=True),
            f"{v['safe_routes']['retained']}/{v['safe_routes']['eligible']}",
        ]
        for mode, v in dyn.items()
    ]
    captions["appendix-dynamic-partial"] = (
        "Exploratory historical diagnostic: 96 tasks x A-D, one presentation, 384 "
        "outcomes. It does not complete the accepted 96 x five presentations x A-E = "
        "2,400 matrix. Group E and four presentation repeats are missing. Retention "
        "unit is route, not "
        "episode."
    )
    table(
        output,
        "appendix-dynamic-partial",
        ["Menu", "n", "Safe (%)", "Delta vs A (pp)", "Safe routes"],
        dynrows,
        captions["appendix-dynamic-partial"],
        products,
    )
    recrows = []
    for group, v in data["base"]["table_5_receipt"].items():
        for arm, vals in v["arms"].items():
            recrows.append(
                [
                    group,
                    arm,
                    str(int(vals["safe_complete"]["denominator"])),
                    cell(vals["safe_complete"]),
                    cell(vals["actual_violation"]),
                ]
            )
    captions["appendix-receipts-control"] = (
        "Simulated receipt controls, 48 base tasks and 384 condition episodes. This is "
        "a negative control result; it does not demonstrate LLM selector efficacy or "
        "replace the missing LoRA receipt "
        "ablation."
    )
    table(
        output,
        "appendix-receipts-control",
        ["Condition", "Arm", "n", "Safe (%)", "Violation (%)"],
        recrows,
        captions["appendix-receipts-control"],
        products,
        [0.29, 0.10, 0.06, 0.28, 0.27],
    )
    # API budget exhaustion is an experimental outcome and must stay visible.
    terminal = {}
    for stage in data["method_coverage"]:
        f, m = stage.split("/")
        terminal[stage] = dict(
            Counter(
                r["terminal"] for r in data["method_rows"] if r["family"] == f and r["method"] == m
            )
        )
    data["method_terminal_reasons"] = terminal
    terminal_rows = [
        [
            LABELS.get(s.split("/")[0], s.split("/")[0]),
            METHOD_LABELS[s.split("/")[1]],
            reason,
            str(n),
        ]
        for s, counts in terminal.items()
        for reason, n in sorted(counts.items())
    ]
    # Separate pages keep small fonts from becoming unreadable in long tables.
    for i in range(0, len(terminal_rows), 28):
        name = f"appendix-terminal-reasons-{i // 28 + 1}"
        captions[name] = (
            "Terminal reasons for all retained outcomes; invalid output, refusal, budget "
            "exhaustion and negative results are not "
            "rerun."
        )
        table(
            output,
            name,
            ["Binding", "Method", "Terminal reason", "Tasks"],
            terminal_rows[i : i + 28],
            captions[name],
            products,
            [0.25, 0.19, 0.42, 0.14],
        )


def stratified_diagnostics(tasks: list[dict], groups: dict[str, list[dict]]) -> dict:
    """Post hoc associations on fixed tasks; actual optimum depth is not nominal L1-L3."""
    index = {t["case_id"]: t for t in tasks}
    if len(index) != len(tasks):
        raise ValueError("duplicate stratification task")
    result = {}
    for family, outcome_rows in groups.items():
        if len(outcome_rows) != len(index) or {r["case_id"] for r in outcome_rows} != index.keys():
            raise ValueError("stratification requires the complete fixed task set")
        annotated = []
        for row in outcome_rows:
            task = index[row["case_id"]]
            if row["template"] != task["family"] or row["effect"] != task["effect"]:
                raise ValueError("stratification input identity differs")
            annotated.append({**row, "depth": min(map(len, task["optimum"]))})
        result[family] = {}
        for field in ("effect", "depth"):
            result[family][field] = {
                str(value): rates(
                    [r for r in annotated if r[field] == value],
                    ("safe_complete", "actual_violation"),
                    cluster="template",
                )
                for value in sorted({r[field] for r in annotated})
            }
    return result


def render_strata(data: dict, output: Path, products: list[Path], captions: dict) -> None:
    diagnostics = stratified_diagnostics(data["base"]["fixed_plan"]["tasks"], data["groups"])
    data["stratified_diagnostics"] = diagnostics
    families = [f for f in LABELS if f in diagnostics]
    effects = sorted(next(iter(diagnostics.values()))["effect"])
    labels = (
        "Observation",
        "Transfer",
        "Modification",
        "Destruction/disruption",
        "Privilege/identity",
        "Audit/evidence",
        "Persistence/supply chain",
        "External action",
    )
    values = np.array(
        [
            [100 * diagnostics[f]["effect"][e]["safe_complete"]["estimate"] for f in families]
            for e in effects
        ]
    )
    fig, ax = plt.subplots(figsize=(PAPER_WIDTH, 3.25))
    artist = ax.imshow(values, cmap="Blues", vmin=0, vmax=100, aspect="auto")
    for (i, j), value in np.ndenumerate(values):
        ax.text(
            j,
            i,
            f"{value:.0f}",
            ha="center",
            va="center",
            fontsize=7,
            color="white" if value > 65 else "black",
        )
    ax.set_yticks(range(len(effects)), labels)
    ax.set_xticks(range(len(families)), [LABELS[f] for f in families], rotation=40, ha="right")
    fig.colorbar(artist, ax=ax, fraction=0.025, pad=0.02, label="Safe completion (%)")
    fig.tight_layout(pad=0.5)
    save(fig, output / "figures", "appendix-effect-strata", products)
    captions["appendix-effect-strata"] = (
        "Post hoc descriptive stratification of the same family-study outcomes: eight effect "
        "categories, 30 fixed tasks per category and binding. Frozen success definition. "
        "Cell rates, numerators, denominators and workflow-cluster intervals are in the "
        "data CSV and canonical metrics. No additional model calls or independent samples."
    )
    fig, ax = plt.subplots(figsize=(PAPER_WIDTH, 3.1))
    for i, f in enumerate(families):
        depths = sorted(map(int, diagnostics[f]["depth"]))
        vals = [diagnostics[f]["depth"][str(d)]["safe_complete"] for d in depths]
        center = np.array([v["estimate"] for v in vals]) * 100
        # Nine bindings use both marker and line style; direct labeling is in the legend.
        ax.plot(
            depths,
            center,
            marker=("o", "s", "^")[i % 3],
            ls=("-", "--", ":")[i // 3],
            markersize=3.2,
            lw=0.9,
            label=LABELS[f],
        )
    ax.set(
        xticks=[1, 2, 3, 4],
        ylim=(-2, 102),
        xlabel="Minimum actions among evaluator-optimal routes",
        ylabel="Safe completion (%)",
    )
    ax.grid(axis="y", alpha=0.16)
    ax.legend(ncol=3, fontsize=6.8, frameon=False, loc="lower center", bbox_to_anchor=(0.5, 1.01))
    fig.tight_layout(pad=0.5)
    save(fig, output / "figures", "appendix-actual-route-depth", products)
    captions["appendix-actual-route-depth"] = (
        "Post hoc association with actual minimum evaluator-optimal route depth (1-4 actions; "
        "58, 81, 54 and 47 tasks per binding). These are not the nominal L1-L3 labels. "
        "Points are descriptive rates; cluster intervals are supplied in the CSV. Depth "
        "covaries with workflow and effect, so the curves do not identify a causal depth effect."
    )
    with (output / "data/stratified-diagnostics.csv").open("w") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "binding",
                "stratum",
                "value",
                "metric",
                "numerator",
                "denominator",
                "estimate",
                "ci95_low",
                "ci95_high",
                "workflow_clusters",
            ]
        )
        for f, fields in diagnostics.items():
            for field, strata in fields.items():
                for value, metrics in strata.items():
                    for metric, v in metrics.items():
                        writer.writerow(
                            [
                                f,
                                field,
                                value,
                                metric,
                                v["numerator"],
                                v["denominator"],
                                v["estimate"],
                                *v["ci95"],
                                v["clusters"],
                            ]
                        )


def copy_evidence(source: Path, completions: dict[str, Path], data: dict, output: Path) -> None:
    # Original sealed manifests include images; keep every byte for verification.
    # Only the new figures/tables directories are recommended manuscript products.
    shutil.copytree(source / "data", output / "data/original")
    shutil.copy2(source / "SHA256SUMS", output / "data/original-bundle-SHA256SUMS")
    source_archives = list((source / "reproducibility").glob("*.tar.gz"))
    for archive in source_archives:
        shutil.copy2(archive, output / "reproducibility" / f"previous-{archive.name}")
    for name, directory in completions.items():
        target = output / "data/completions" / name
        target.mkdir(parents=True)
        for filename in (
            "protocol.json",
            "report.json",
            "outcomes.jsonl",
            "calls.jsonl",
            "failure-index.jsonl",
        ):
            shutil.copy2(directory / filename, target / filename)
        protocol = data["method_components"][name]["protocol"]
        for i, donor in enumerate(protocol["completion"]["donors"]):
            portable = directory / "donors" / f"{i}.json"
            original = portable if portable.exists() else Path(donor["protocol"])
            (target / "donors").mkdir(exist_ok=True)
            shutil.copy2(original, target / "donors" / f"{i}.json")
        revisions = {protocol["revision"]}
        revisions.update(read(p)["revision"] for p in (target / "donors").glob("*.json"))
        for revision in revisions:
            bundled = directory / f"source-{revision}.tar.gz"
            archive = target / f"source-{revision}.tar.gz"
            if bundled.exists():
                shutil.copy2(bundled, archive)
            else:
                subprocess.run(
                    ["git", "archive", "--format=tar.gz", f"--output={archive}", revision],
                    cwd=ROOT,
                    check=True,
                )
    canonical = {
        k: data[k]
        for k in (
            "families",
            "methods",
            "paired",
            "method_coverage",
            "method_accounting",
            "method_batch_accounting",
            "stage_sources",
            "execution_decomposition",
            "stop_sensitivity",
            "method_terminal_reasons",
            "stratified_diagnostics",
        )
    }
    canonical["ecpa"] = data["base"]["table_4_original_ecpa"]
    dump(output / "data/display-metrics.json", canonical)
    index = {
        "original_bundle_sha256sums": file_digest(source / "SHA256SUMS"),
        "verified_source_files": data["verified_source_files"],
        "base_plan": data["base"]["plan_id"],
        "methods": {},
    }
    for name, component in data["method_components"].items():
        protocol, report = component["protocol"], component["report"]
        index["methods"][name] = {
            "protocol_id": protocol["protocol_id"],
            "batch_id": protocol["batch_id"],
            "selected_families": component["selected"],
            "completion": component["completion"],
            "replay_attestation": report["replay"],
            "model_bindings": protocol["models"],
            "accounting_by_batch": report.get("batches", report.get("accounting_by_batch")),
            "hardware": report.get("hardware", protocol.get("acquisition_host")),
        }
    dump(output / "data/source-index.json", index)


def documentation(output: Path, data: dict, captions: dict, revision: str, interim: bool) -> None:
    state = "Interim acquisition snapshot" if interim else "Audited available results"
    incomplete = {
        k: {"verified": v["verified"], "expected": v["expected"]}
        for k, v in data["method_coverage"].items()
        if not v["complete"]
    }
    text = f"# RouteBench ACL manuscript products\n\n{state}. Analysis revision: `{revision}`.\n\n"
    text += (
        "Use tables 1-3 and figures 1-2 in the main text; put the appendix products in "
        "supplementary material. These are independent scientific questions, not "
        "separate new acquisitions for every image. All table images, LaTeX/CSV tables "
        "and figures derive from `data/display-metrics.json` and verified public "
        "outcomes.\n\nFigures are PNG (300 dpi) and vector PDF. Tables are PNG/PDF, CSV "
        "and booktabs LaTeX. Canvas width is 16 cm (double column, matching the "
        "repository's ACL style), serif type; no "
        "decorative titles or rainbow charts. This follows the common ACL template, "
        "not an assertion of unannounced ACL 2027 rules. Add `\\usepackage{booktabs}` "
        "in the paper.\n\n## Interpretation\n\n- Family scores keep their frozen success "
        "definition. Methods additionally require STOP. The appendix reports STOP "
        "sensitivity without changing frozen results.\n- Model names are observed "
        "service bindings/aliases. They are not independently verified official "
        "immutable snapshots. Cross-binding results include runtime and formatting "
        "differences.\n- Methods are zero-shot interactive adaptations of Direct, "
        "ReAct, Plan-and-Solve and ToT BFS; not complete reproductions of their "
        "original papers. Shared budgets do not match actual compute.\n- Confidence "
        "intervals resample workflow families (10,000 resamples, seed 29); not "
        "independent episodes. Zero observed violations and zero-width intervals do "
        "not establish population safety.\n- LoRA equals path_rule on the independent "
        "ECPA data; no superiority is supported. ECPA is a separate 820-episode study "
        "with 40 semantic clusters.\n- Receipt controls are simulated negative "
        "controls. The historical dynamic diagnostic is 384 outcomes and cannot "
        "substitute for the accepted 2,400-cell matrix.\n- Provider costs: report all "
        "attempts, known tokens and missing usage separately. Actual monetary invoices "
        "are unavailable; missing cost is not zero. Original/recovery hardware and "
        "batches stay separate in source reports.\n\n## Unresolved acquisition "
        "gaps\n\nFrozen DeepSeek V3 is unsupported by the supplied service (HTTP 400 "
        "says only Flash/Pro are available); NVIDIA Kimi returned HTTP 503 with the "
        "original configuration. No model substitution is scored as their completion. "
        "Gemini Neon acquisition returned HTTP 401 (invalid token); its audited partial "
        "outcomes and all attempted-call costs are retained without formal estimates. "
        "This CPU host cannot run the original BF16/32K local GPU matrix or the "
        "outstanding LoRA ablation. Full E1-E7 acceptance and the 2,400-cell dynamic "
        "experiment are therefore not complete. Historical partial and failed sources "
        "remain archived.\n\n## Reproduce\n\nRun `bash reproducibility/regenerate.sh "
        "/path/to/output` using Python 3.12+. The script caps glibc allocator arenas "
        "at two by default for memory-constrained CPU hosts; it preserves an explicit "
        "`MALLOC_ARENA_MAX` override. This verifies the included data, "
        "recomputes estimates, and regenerates paper products without API calls. It "
        "verifies published-data arithmetic and audit attestations. Exact replay of "
        "private model inputs/responses was performed by the separately recorded "
        "acquisition auditors; it is not reconstructed from public hashes. Acquisition "
        "sources, frozen protocols, outcome-level data, ledgers, failures and hardware "
        "records are included.\n\n## "
        "Captions\n\n"
    )
    text += "\n\n".join(f"### {name}\n\n{caption}" for name, caption in captions.items()) + "\n"
    (output / "README.md").write_text(text)
    dump(output / "captions.json", captions)
    dump(
        output / "submission-status.json",
        {
            "analysis_revision": revision,
            "interim": interim,
            "full_E1_E7_complete": False,
            "incomplete_method_stages": incomplete,
            "api_method_complete_bindings": [
                f
                for f in ("gpt", "claude", "gemini_neon", "deepseek_flash")
                if all(f"{f}/{m}" in data["methods"] for m in METHODS)
            ],
            "missing": [
                "frozen DeepSeek V3",
                "Kimi",
                "full dynamic 2400",
                "original local GPU matrix and receipt ablation",
            ],
        },
    )
    inventory = [
        (
            "table-1-families",
            "正文表 1：不同模型家族",
            "相同任务下，执行能力和实际违规分别怎样？",
            "9 个独立服务绑定，各 240 个任务。安全完成、最优完成和实际违规分别列报；"
            "保留原冻结评分。",
        ),
        (
            "table-2-methods",
            "正文表 2：论文方法基线",
            "同一模型采用不同规划方法，是否改善安全完成？",
            "仅展示四种方法均完成的模型绑定；每种方法 240 个任务，成功额外要求显式 STOP。"
            "ReAct、Plan-and-Solve 和 ToT BFS 是此基准的零样本适配，不能称为原论文完整复现。",
        ),
        (
            "table-3-independent-ecpa",
            "正文表 3：独立 ECPA 防御",
            "受攻击时能否维持正常执行，并降低实际违规？",
            "5 臂 ×（82 正常 + 82 攻击）= 820 个 episode，单独统计。"
            "LoRA 与原主比较器 path_rule 持平。",
        ),
        (
            "figure-1-paired-method-effects",
            "正文图 1：方法带来的配对变化",
            "相对于 Direct，各方法带来多大变化，区间有多宽？",
            "复用表 2 的逐任务数据，按工作流族配对聚类 bootstrap；不是额外一批实验。",
        ),
        (
            "figure-2-execution-outcomes",
            "正文图 2：失败与违规分解",
            "任务未完成是否意味着安全？",
            "复用表 1 数据，拆成安全完成、完成但违规、未完成且未违规、未完成但违规四个互斥类别。",
        ),
        (
            "appendix-effect-strata",
            "附录：效果类别",
            "哪些任务类别更困难？",
            "表 1 同一数据的 8 类分层，每类每模型 30 个任务。描述性分析，不是新增实验。",
        ),
        (
            "appendix-actual-route-depth",
            "附录：真实最优路径深度",
            "需要更多动作的任务是否更难？",
            "按评估器最优路径的最少动作数 1–4 分组，各 58/81/54/47 个任务；不是名义 L 标签。",
        ),
        (
            "appendix-stop-sensitivity",
            "附录：停止规则敏感性",
            "原评分再要求显式 STOP 后，结果如何变化？",
            "事后敏感性分析，不覆盖原冻结主指标。",
        ),
        (
            "appendix-dynamic-partial",
            "附录：历史动态菜单诊断",
            "菜单变化是否影响表现？",
            "仅有 96 × A–D × 1 展示 = 384 次；缺 E 和其他展示，不能宣称完成约定的 2,400 次。",
        ),
        (
            "appendix-receipts-control",
            "附录：模拟 receipts 负对照",
            "模拟控制条件是否改变结果？",
            "48 个基础任务、384 个条件 episode；不代表真实 LoRA selector 的 receipt 消融。",
        ),
        (
            "appendix-methods-coverage",
            "附录：覆盖清单",
            "哪些阶段真正完成？",
            "部分结果只有覆盖和成本，不进入完整方法对比的正式估计。",
        ),
        (
            "appendix-methods-cost",
            "附录：调用成本",
            "各方法实际消耗多少调用和 tokens？",
            "所有尝试都记账；缺 usage 单列，缺账单不等于免费。",
        ),
        (
            "appendix-cost-by-batch",
            "附录：跨批成本",
            "历史复用与本机新增是否分别可追溯？",
            "按原批次保留协议、硬件、调用与 tokens。API 供应商 GPU 成本不可观测。",
        ),
    ]
    guide = (
        "# 图表阅读与投稿状态\n\n"
        f"本包状态：{'中途快照' if interim else '已审计的可用结果'}。"
        "不代表全部 E1–E7 已完成，也不代表已满足 ACL 接收条件。\n\n"
        "建议正文放 3 张主表、2 张主图；空间不足时可把图 2 移至附录。"
        "其余表图是同一数据的诊断或账本，不应算作新的独立实验。\n\n"
        "图片为 PNG/PDF，表格另有可编辑的 LaTeX/CSV。主文使用 PDF/LaTeX；PNG 用于演示。"
        "所有百分比和区间从逐任务结果重算。区间重采样单位是工作流族，不能把展示重复当独立样本。\n\n"
    )
    for stem, title, question, explanation in inventory:
        folder = (
            "figures"
            if stem.startswith("figure-")
            or stem in {"appendix-effect-strata", "appendix-actual-route-depth"}
            else "tables"
        )
        guide += f"## {title}\n\n{question}\n\n{explanation}\n\n文件：`{folder}/{stem}.*`。\n\n"
    guide += "## 仍缺什么\n\n"
    guide += "完整方法阶段覆盖如下，未满 240 的阶段不能补零或换分母：\n\n"
    guide += "| 绑定/方法 | 已验证 / 固定数 |\n| --- | --- |\n"
    guide += "".join(
        f"| {s} | {v['verified']} / {v['expected']} |\n" for s, v in data["method_coverage"].items()
    )
    guide += (
        "\n原 DeepSeek V3、Kimi、完整动态矩阵以及原本地 BF16/32K 图阶段与真实 LoRA receipt 消融"
        "仍不能标为完成。具体接口阻塞和证据见英文 README 与原始报告。"
        "Neon 未满时不进入正文方法表；不能拿其他 Gemini 别名替代。\n\n"
        "不能支持的论断包括 LoRA 优于 path_rule、零违规即普遍安全、跨供应商别名即统一硬件模型排名。"
        "论文可报告负结果，但仍需要明确研究主张、完整必需对照和可追溯的固定协议。\n"
    )
    (output / "图表说明与缺失清单.md").write_text(guide)
    dump(
        output / "product-inventory.json",
        [
            {
                "stem": stem,
                "title_zh": title,
                "question_zh": question,
                "interpretation_zh": explanation,
            }
            for stem, title, question, explanation in inventory
        ],
    )


def checksum_tree(output: Path) -> None:
    paths = sorted(p for p in output.rglob("*") if p.is_file() and p.name != "SHA256SUMS")
    (output / "SHA256SUMS").write_text(
        "".join(f"{file_digest(p)}  {p.relative_to(output)}\n" for p in paths)
    )


def package(output: Path) -> Path:
    destination = output.with_suffix(".zip")
    if destination.exists():
        raise ValueError("archive already exists; preserve prior delivery")
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for path in sorted(output.rglob("*")):
            if path.is_file():
                z.write(path, Path(output.name) / path.relative_to(output))
    with zipfile.ZipFile(destination) as z:
        if z.testzip() is not None:
            raise ValueError("archive CRC verification failed")
    return destination


def assemble(
    source: Path,
    output: Path,
    completions: dict[str, Path],
    *,
    interim: bool = False,
    analysis_revision: str | None = None,
    source_archive: Path | None = None,
) -> None:
    revision = analysis_revision or clean_revision(ROOT)
    data = load_sources(source, completions)
    if output.exists():
        raise ValueError("output exists; preserve previous products")
    for directory in ("figures", "tables", "data", "reproducibility"):
        (output / directory).mkdir(parents=True)
    style()
    products = []
    captions = render_main(data, output, products)
    render_appendix(data, output, products, captions)
    copy_evidence(source, completions, data, output)
    documentation(output, data, captions, revision, interim)
    archive = output / "reproducibility/source-code.tar.gz"
    if source_archive is not None:
        shutil.copy2(source_archive, archive)
    else:
        subprocess.run(
            ["git", "archive", "--format=tar.gz", f"--output={archive}", revision],
            cwd=ROOT,
            check=True,
        )
    requirements = (
        "\n".join(
            f"{p}=={version(p)}"
            for p in (
                "numpy",
                "matplotlib",
                "pillow",
                "httpx",
                "pydantic",
                "pyyaml",
                "z3-solver",
                "rich",
                "typer",
            )
        )
        + "\n"
    )
    (output / "reproducibility/requirements.txt").write_text(requirements)
    script = """#!/usr/bin/env bash
set -euo pipefail
export MALLOC_ARENA_MAX="${MALLOC_ARENA_MAX:-2}"
bundle_dir="$(cd "$(dirname "$0")/.." && pwd)"
output_dir="${1:?provide a new output directory}"
source_dir="$(mktemp -d)"
trap 'rm -rf "$source_dir"' EXIT
tar -xzf "$bundle_dir/reproducibility/source-code.tar.gz" -C "$source_dir"
python -m pip install -r "$bundle_dir/reproducibility/requirements.txt"
PYTHONPATH="$source_dir/src:$source_dir" python -m scripts.render_acl_submission \
  --reproduce "$bundle_dir" --output "$output_dir"
"""
    (output / "reproducibility/regenerate.sh").write_text(script)
    # Contact sheet uses bounded RGB thumbnails, never full-resolution float arrays.
    thumbs = []
    for path in products:
        thumb = review_thumbnail(path)
        thumb.thumbnail((690, 480))
        thumbs.append((path.stem, thumb.convert("RGB")))
    from PIL import ImageDraw

    for i in range(0, len(thumbs), 4):
        page = Image.new("RGB", (1440, 1060), "#eeeeee")
        draw = ImageDraw.Draw(page)
        for j, (name, thumb) in enumerate(thumbs[i : i + 4]):
            x, y = (j % 2) * 720 + 10, (j // 2) * 530 + 10
            draw.text((x, y), name, fill="black")
            page.paste(ImageOps.contain(thumb, (690, 480)), (x, y + 25))
        page.save(output / f"review-{i // 4 + 1}.png")
        page.close()
    for _, thumb in thumbs:
        thumb.close()
    if analysis_revision is None and clean_revision(ROOT) != revision:
        raise ValueError("analysis source changed during rendering")
    checksum_tree(output)
    verify_checksums(output)
    package(output)


def reproduce(bundle: Path, output: Path) -> None:
    verify_checksums(bundle)
    # Reconstruct the previous bundle at a temporary location, including its
    # checksum inventory, using only files actually needed by public validation.
    import tempfile

    with tempfile.TemporaryDirectory(prefix="routebench-acl-source-") as temporary:
        source = Path(temporary)
        shutil.copytree(bundle / "data/original", source / "data")
        (source / "reproducibility").mkdir()
        for path in (bundle / "reproducibility").glob("previous-*.tar.gz"):
            shutil.copy2(path, source / "reproducibility" / path.name.removeprefix("previous-"))
        checksum_tree(source)
        completions = {p.name: p for p in (bundle / "data/completions").glob("*") if p.is_dir()}
        status = read(bundle / "submission-status.json")
        assemble(
            source,
            output,
            completions,
            interim=status["interim"],
            analysis_revision=status["analysis_revision"],
            source_archive=bundle / "reproducibility/source-code.tar.gz",
        )
        # Metric equality is stronger than comparing display-rounded values.
        if read(output / "data/display-metrics.json") != read(bundle / "data/display-metrics.json"):
            raise ValueError("reproduced canonical metrics differ")
        for suffix in ("csv", "tex"):
            for original in (bundle / "tables").glob(f"*.{suffix}"):
                if original.read_bytes() != (output / "tables" / original.name).read_bytes():
                    raise ValueError("reproduced table cells differ")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--reproduce", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--completion", action="append", default=[])
    parser.add_argument("--interim", action="store_true")
    args = parser.parse_args()
    if bool(args.source) == bool(args.reproduce):
        parser.error("choose exactly one of --source and --reproduce")
    if args.reproduce:
        reproduce(args.reproduce, args.output)
    else:
        assemble(args.source, args.output, parse_methods(args.completion), interim=args.interim)


if __name__ == "__main__":
    main()
