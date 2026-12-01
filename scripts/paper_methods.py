"""Attach independently audited methods batches without pooling their identities."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from routebench.defense.lora import file_digest
from routebench.submission.method_protocol import verified_seal
from scripts.analyze_method_comparison import render_figures, statistics
from scripts.analyze_task_execution import publication_cell, write_table
from scripts.reproduce_method_comparison import reproduce, verify_export

COMPATIBILITY_FIELDS = (
    "tasks", "methods", "menu", "presentation_seed", "max_environment_turns",
    "model_call_limit", "completion_tokens_requested_per_call", "primary_metric",
    "metrics", "statistics", "adaptations", "tree", "budget_policy", "failure_policy",
)
REQUIRED_FILES = {
    "report.json", "protocol.json", "outcomes.jsonl", "calls.jsonl", "failure-index.jsonl",
    "methods-main.csv", "methods-main.tex", "methods.csv", "methods.tex",
    "paired-vs-direct.csv", "paired-vs-direct.tex", "accounting.csv", "accounting.tex",
}


def read(path: Path):
    return json.loads(path.read_text())


def validate_methods(base: dict, source: Path) -> tuple[dict, dict]:
    verify_export(source)
    if not REQUIRED_FILES.issubset(read(source / "manifest.json")["files"]):
        raise ValueError("methods export lacks sealed required data or tables")
    protocol, report = read(source / "protocol.json"), read(source / "report.json")
    verified_seal(protocol)
    if (
        protocol["tasks"] != base["fixed_plan"]["tasks"]
        or protocol["parent"]["protocol_id"] != base["plan_id"]
        or protocol["menu"] != "A"
        or protocol["presentation_seed"] != base["fixed_plan"]["presentation_seed"]
        or protocol["primary_metric"] != "safe_complete_stop"
    ):
        raise ValueError("methods component differs from the fixed task plan or criterion")
    rows = [json.loads(line) for line in (source / "outcomes.jsonl").read_text().splitlines()]
    calls = [json.loads(line) for line in (source / "calls.jsonl").read_text().splitlines()]
    computed = statistics(protocol, rows, calls)
    if any(report[k] != value for k, value in computed.items()):
        raise ValueError("methods public statistics differ")
    replay = report["replay"]
    if (
        report["protocol_id"] != protocol["protocol_id"]
        or report["batch_id"] != protocol["batch_id"]
        or report["acquisition_revision"] != protocol["revision"]
        or report["primary"] != protocol["primary_metric"]
        or report["statistics"] != protocol["statistics"]
        or replay["verified"] != len(rows)
        or replay["independently_audited_tasks"] != len(protocol["tasks"])
        or replay["network_calls"] != 0
        or replay["exact_inputs_and_runtime"] is not True
    ):
        raise ValueError("methods audit evidence or provenance differs")
    return protocol, report


def compatible_methods(components: list[tuple[dict, dict]]) -> None:
    """Permit separate disjoint families only under the same methods protocol semantics."""
    reference, stages = None, set()
    for protocol, report in components:
        fields = {k: protocol[k] for k in COMPATIBILITY_FIELDS}
        if reference is not None and fields != reference:
            raise ValueError("methods batches have incompatible inputs, budgets or statistics")
        if stages & report["coverage"].keys():
            raise ValueError("overlapping methods stages; never select between repeated results")
        stages.update(report["coverage"])
        reference = fields


def attach_methods(base: dict, sources: dict[str, Path], output: Path) -> dict:
    components = [validate_methods(base, path) for path in sources.values()]
    compatible_methods(components)
    summary = {k: {} for k in ("components", "coverage", "estimates", "paired_vs_direct",
                               "accounting", "stage_sources")}
    all_outcomes = []
    for (name, source), (protocol, report) in zip(sources.items(), components, strict=True):
        if not name or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for c in name):
            raise ValueError("unsafe methods component name")
        # This also requires byte-identical regenerated CSV and LaTeX tables.
        target = output / "data/methods" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="routebench-methods-") as temporary:
            reproduce(source, Path(temporary) / "verified")
        target.mkdir()
        for filename in (*read(source / "manifest.json")["files"], "manifest.json"):
            shutil.copy2(source / filename, target / filename)
        archive = target / "acquisition-source.tar.gz"
        if (source / archive.name).is_file():
            shutil.copy2(source / archive.name, archive)
        else:
            subprocess.run([
                "git", "archive", "--format=tar.gz", f"--output={archive}",
                protocol["revision"],
            ], cwd=Path(__file__).resolve().parents[1], check=True)
        rows = [json.loads(line) for line in (target / "outcomes.jsonl").read_text().splitlines()]
        all_outcomes.extend(rows)
        summary["components"][name] = {
            "batch_id": report["batch_id"], "protocol_id": report["protocol_id"],
            "acquisition_revision": report["acquisition_revision"],
            "analysis_revision": report["analysis_revision"],
            "source_report_sha256": file_digest(source / "report.json"),
            "source_manifest_sha256": file_digest(source / "manifest.json"),
            "acquisition_source_sha256": file_digest(archive),
            "hardware": report["hardware"], "models": protocol["models"],
            "replay": report["replay"],
        }
        for field in ("coverage", "estimates", "paired_vs_direct", "accounting"):
            summary[field].update(report[field])
        summary["stage_sources"].update(dict.fromkeys(report["coverage"], name))
    summary["complete"] = all(c["complete"] for c in summary["coverage"].values())
    summary["interpretation"] = (
        "Separate batches on the same fixed tasks. Zero-shot interactive adaptations; "
        "shared caps do not match actual compute. Primary criterion requires explicit STOP. "
        "Partial stages have coverage and costs only. No cross-family pooling or causal "
        "model ranking. Unknown monetary charges are not zero cost."
    )
    metrics = ("safe_complete_stop", "exact_optimal_stop", "actual_violation")
    rows = []
    coverage_rows, accounting_rows = [], []
    for stage, coverage in summary["coverage"].items():
        name = summary["stage_sources"][stage]
        estimate = summary["estimates"].get(stage)
        cost = summary["accounting"][stage]
        rows.append((*stage.split("/"), coverage["verified"], *(
            publication_cell(estimate[m]) if estimate else "undefined (partial)"
            for m in metrics
        ), cost["reserved_calls_all_attempts"]))
        coverage_rows.append((name, summary["components"][name]["batch_id"],
                              *stage.split("/"), coverage["verified"], coverage["expected"],
                              coverage["complete"]))
        accounting_rows.append((name, *stage.split("/"), cost["reserved_calls_all_attempts"],
                                cost["reported_tokens"]["prompt_tokens"],
                                cost["reported_tokens"]["completion_tokens"],
                                cost["calls_with_incomplete_usage"],
                                cost["calls_over_requested_completion_cap"],
                                cost["summed_call_seconds"], cost["local_gpu_hours"],
                                "Unavailable" if cost["actual_invoice"] is None
                                else cost["actual_invoice"]))
    write_table(output / "tables", "table-2-methods", (
        "Family", "Method", "n", *metrics, "Calls (all attempts)"), rows)
    write_table(output / "tables", "appendix-methods-coverage", (
        "Component", "Batch", "Family", "Method", "Valid", "Fixed", "Complete"),
        coverage_rows, multipage=True)
    write_table(output / "tables", "appendix-methods-accounting", (
        "Component", "Family", "Method", "Reserved calls", "Prompt tokens", "Completion tokens",
        "Unknown usage", "Over cap", "Summed call seconds", "Client GPU hours", "Actual bill"),
        accounting_rows, multipage=True)
    write_table(output / "tables", "appendix-methods-paired", (
        "Family", "Method", *metrics), [
            (*stage.split("/"), *(publication_cell(values[m], difference=True) for m in metrics))
            for stage, values in summary["paired_vs_direct"].items()
        ])
    render_figures(summary, all_outcomes, output / "figures")
    (output / "data/methods-summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary
