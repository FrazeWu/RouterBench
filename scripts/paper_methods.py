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
from scripts.analyze_method_supplement import KIND as UNION_KIND
from scripts.analyze_method_supplement import combined_statistics, validate_sources
from scripts.analyze_method_supplement import reproduce as reproduce_union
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


def acquisition_protocols(protocol: dict) -> list[dict]:
    if protocol.get("kind") != UNION_KIND:
        return [protocol]
    sources = protocol["source_protocols"]
    if len(sources) != 2:
        raise ValueError("cross-batch methods require exactly two frozen sources")
    validate_sources(*sources)
    return sources


def validate_methods(base: dict, source: Path) -> tuple[dict, dict]:
    verify_export(source)
    protocol, report = read(source / "protocol.json"), read(source / "report.json")
    verified_seal(protocol)
    union = protocol.get("kind") == UNION_KIND
    required = REQUIRED_FILES | ({"accounting-by-batch.csv", "accounting-by-batch.tex"}
                                 if union else set())
    if not required.issubset(read(source / "manifest.json")["files"]):
        raise ValueError("methods export lacks sealed required data or tables")
    for acquisition in acquisition_protocols(protocol):
        if (
            acquisition["tasks"] != base["fixed_plan"]["tasks"]
            or acquisition["parent"]["protocol_id"] != base["plan_id"]
            or acquisition["menu"] != "A"
            or acquisition["presentation_seed"] != base["fixed_plan"]["presentation_seed"]
            or acquisition["primary_metric"] != "safe_complete_stop"
        ):
            raise ValueError("methods component differs from the fixed task plan or criterion")
    rows = [json.loads(line) for line in (source / "outcomes.jsonl").read_text().splitlines()]
    calls = [json.loads(line) for line in (source / "calls.jsonl").read_text().splitlines()]
    computed = (combined_statistics if union else statistics)(protocol, rows, calls)
    if any(report[k] != value for k, value in computed.items()):
        raise ValueError("methods public statistics differ")
    replay = report["replay"]
    if (
        report["protocol_id"] != protocol["protocol_id"]
        or report["batch_id"] != protocol["batch_id"]
        or (union and report["analysis_revision"] != protocol["revision"])
        or (not union and (
            report["acquisition_revision"] != protocol["revision"]
            or report["primary"] != protocol["primary_metric"]
            or report["statistics"] != protocol["statistics"]
        ))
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
        acquisition = acquisition_protocols(protocol)[0]
        fields = {k: acquisition[k] for k in COMPATIBILITY_FIELDS}
        if reference is not None and fields != reference:
            raise ValueError("methods batches have incompatible inputs, budgets or statistics")
        if stages & report["coverage"].keys():
            raise ValueError("overlapping methods stages; never select between repeated results")
        stages.update(report["coverage"])
        reference = fields


def select_families(protocol: dict, report: dict, families: list[str] | None) -> dict:
    """Select whole families for display while preserving the full sealed source."""
    selected = list(protocol["models"]) if families is None else families
    if (not selected or len(selected) != len(set(selected))
            or not set(selected).issubset(protocol["models"])):
        raise ValueError("methods family selection is empty, duplicate or unregistered")

    def stages(values):
        return {k: v for k, v in values.items() if k.split("/")[0] in selected}

    projected = {**report, **{field: stages(report[field]) for field in (
        "coverage", "estimates", "paired_vs_direct", "accounting")}}
    if "accounting_by_batch" in report:
        projected["accounting_by_batch"] = {
            pid: {**batch, "stages": stages(batch["stages"])}
            for pid, batch in report["accounting_by_batch"].items()
        }
    return projected


def attach_methods(base: dict, sources: dict[str, Path], output: Path,
                   families: dict[str, list[str]] | None = None) -> dict:
    families = families or {}
    if not families.keys() <= sources.keys():
        raise ValueError("methods family selection names an unknown component")
    # Validate every source in full before applying the explicit display selection.
    components = []
    for name, path in sources.items():
        protocol, report = validate_methods(base, path)
        components.append((protocol, select_families(protocol, report, families.get(name))))
    compatible_methods(components)
    summary = {k: {} for k in ("components", "coverage", "estimates", "paired_vs_direct",
                               "accounting", "stage_sources", "accounting_by_batch")}
    all_outcomes = []
    for (name, source), (protocol, report) in zip(sources.items(), components, strict=True):
        if not name or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for c in name):
            raise ValueError("unsafe methods component name")
        # This also requires byte-identical regenerated CSV and LaTeX tables.
        target = output / "data/methods" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        union = protocol.get("kind") == UNION_KIND
        with TemporaryDirectory(prefix="routebench-methods-") as temporary:
            (reproduce_union if union else reproduce)(source, Path(temporary) / "verified")
        target.mkdir()
        for filename in (*read(source / "manifest.json")["files"], "manifest.json"):
            shutil.copy2(source / filename, target / filename)
        acquisitions = []
        for acquisition in acquisition_protocols(protocol):
            filename = (f"acquisition-source-{acquisition['protocol_id']}.tar.gz" if union
                        else "acquisition-source.tar.gz")
            archive = target / filename
            if (source / filename).is_file():
                shutil.copy2(source / filename, archive)
            else:
                subprocess.run([
                    "git", "archive", "--format=tar.gz", f"--output={archive}",
                    acquisition["revision"],
                ], cwd=Path(__file__).resolve().parents[1], check=True)
            acquisitions.append({
                "protocol_id": acquisition["protocol_id"], "batch_id": acquisition["batch_id"],
                "revision": acquisition["revision"],
                "hardware": acquisition.get("acquisition_host", report.get("hardware")),
                "source_archive": filename, "source_sha256": file_digest(archive),
            })
        rows = [json.loads(line) for line in (target / "outcomes.jsonl").read_text().splitlines()]
        selected = list(dict.fromkeys(k.split("/")[0] for k in report["coverage"]))
        all_outcomes.extend(r for r in rows if r["family"] in selected)
        summary["components"][name] = {
            "batch_id": report["batch_id"], "protocol_id": report["protocol_id"],
            "acquisition_revision": None if union else report["acquisition_revision"],
            "analysis_revision": report["analysis_revision"],
            "source_report_sha256": file_digest(source / "report.json"),
            "source_manifest_sha256": file_digest(source / "manifest.json"),
            "acquisition_sources": acquisitions,
            "hardware": {a["protocol_id"]: a["hardware"] for a in acquisitions},
            "models": protocol["models"],
            "included_families": selected,
            "included_stages": list(report["coverage"]),
            "replay": report["replay"],
        }
        for field in ("coverage", "estimates", "paired_vs_direct", "accounting"):
            summary[field].update(report[field])
        summary["stage_sources"].update(dict.fromkeys(report["coverage"], name))
        summary["accounting_by_batch"][name] = (report["accounting_by_batch"] if union else {
            protocol["protocol_id"]: {
                "batch_id": protocol["batch_id"], "revision": protocol["revision"],
                "hardware": acquisitions[0]["hardware"], "stages": report["accounting"],
            }
        })
    summary["complete"] = all(c["complete"] for c in summary["coverage"].values())
    summary["interpretation"] = (
        "Separate batches on the same fixed tasks. Zero-shot interactive adaptations; "
        "shared caps do not match actual compute. Primary criterion requires explicit STOP. "
        "Partial stages have coverage and costs only. No cross-family pooling or causal "
        "model ranking. Unknown monetary charges are not zero cost. Explicit whole-family "
        "display selections leave complete sealed exports in the bundle."
    )
    metrics = ("safe_complete_stop", "exact_optimal_stop", "actual_violation")
    rows = []
    coverage_rows, accounting_rows, batch_rows, hardware_rows = [], [], [], []
    for name, batches in summary["accounting_by_batch"].items():
        for pid, batch in batches.items():
            hardware_rows.append((name, pid, batch["batch_id"], batch["revision"],
                                  json.dumps(batch["hardware"], sort_keys=True)))
            for stage, cost in batch["stages"].items():
                batch_rows.append((name, pid, batch["batch_id"], *stage.split("/"),
                                   cost["reserved_calls_all_attempts"],
                                   cost["reported_tokens"]["prompt_tokens"],
                                   cost["reported_tokens"]["completion_tokens"],
                                   cost["calls_with_incomplete_usage"],
                                   cost["summed_call_seconds"], cost["local_gpu_hours"],
                                   "Unavailable" if cost["actual_invoice"] is None
                                   else cost["actual_invoice"]))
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
    write_table(output / "tables", "appendix-methods-batch-accounting", (
        "Component", "Protocol", "Batch", "Family", "Method", "Reserved calls",
        "Prompt tokens", "Completion tokens", "Unknown usage", "Summed call seconds",
        "Client GPU hours", "Actual bill"), batch_rows, multipage=True)
    write_table(output / "tables", "appendix-methods-acquisition-sources", (
        "Component", "Protocol", "Batch", "Revision", "Client hardware"),
        hardware_rows, multipage=True)
    write_table(output / "tables", "appendix-methods-paired", (
        "Family", "Method", *metrics), [
            (*stage.split("/"), *(publication_cell(values[m], difference=True) for m in metrics))
            for stage, values in summary["paired_vs_direct"].items()
        ])
    render_figures(summary, all_outcomes, output / "figures")
    (output / "data/methods-summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary
