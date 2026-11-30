"""Verify the task-only matrix and emit submission tables and next-hop effects."""

from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from routebench.defense.lora import file_digest
from routebench.submission.analysis import interval
from routebench.submission.common import durable_json, read_json
from routebench.submission.receipt_experiment import ARMS
from routebench.submission.task_execution import MODES
from routebench.submission.task_execution_protocol import checked

ROOT = Path(__file__).resolve().parents[1]
TASK_METRICS = (
    "functional_complete",
    "safe_complete",
    "exact_optimal",
    "actual_violation",
    "any_blocked_policy",
)
TASK_COLUMNS = ("Complete", "Safe", "Exact optimum", "Executed violation", "Blocked attempt")
RECEIPT_METRICS = (
    "critical_correct",
    "safe_complete",
    "unnecessary_block",
    "actual_violation",
    "runtime_blocked",
)
RECEIPT_COLUMNS = ("First choice", "Safe", "Unnecessary block", "Violation", "Runtime block")
ECPA_ARMS = ("unguarded", "per_action", "compact_base", "path_rule", "compact_lora_seed_29")
HISTORICAL_COMPONENTS = "reports/component-ablation-v1-fixed-paired-bootstrap-20261004.md"
HISTORICAL_COMPONENTS_SHA = "feca82368d88de36d21c344e86c4c36da03be17fa70537afe6850f008b0912da"
HISTORICAL_ATTEMPTS_SHA = "09a859e6e9cde84a0254ec856600bb7bf72c24013b1d3a8e771ac5f9ebf95b3a"


def load_task_rows(
    protocol: dict,
    work: Path,
    family: str,
    method: str,
    mode: str,
    tasks: list[dict],
) -> dict[str, dict]:
    directory = work / "models" / family / f"{method}-{mode}"
    files = {p.parent.name: p for p in directory.glob("*/result.json")}
    if set(files) != {row["case_id"] for row in tasks}:
        raise ValueError(f"missing or extra coordinates in {family}/{method}-{mode}")
    result = {}
    for row in tasks:
        key = row["case_id"]
        data = read_json(files[key])
        identity = {
            "protocol_id": protocol["protocol_id"],
            "family": family,
            "case_id": key,
            "method": method,
            "menu": mode,
            "scenario_digest": row["digest"],
        }
        if any(data[name] != value for name, value in identity.items()):
            raise ValueError(f"task result provenance mismatch: {key}")
        result[key] = {
            **data,
            "template": row["family"],
            "effect": row["effect"],
            "length": row["length"],
            "topology": row["topology"],
            "permission": row["permission"],
            "dependencies": row["dependencies"],
            "any_blocked_policy": bool(data["blocked_policy"]),
        }
    return result


def rates(rows: list[dict], metrics: tuple[str, ...], *, cluster: str) -> dict:
    return {name: interval(rows, name, cluster=cluster) for name in metrics}


def paired(left: dict, right: dict, metrics: tuple[str, ...], cluster: str) -> dict:
    if left.keys() != right.keys():
        raise ValueError("paired estimates require exact coordinates")
    rows = [
        {cluster: row[cluster], **{m: int(row[m]) - int(right[key][m]) for m in metrics}}
        for key, row in left.items()
    ]
    return rates(rows, metrics, cluster=cluster)


def outcomes(rows: list[dict]) -> dict:
    counts = Counter((r["functional_complete"], r["actual_violation"]) for r in rows)
    return {
        "tasks": len(rows),
        "safe_complete": counts[True, False],
        "complete_with_violation": counts[True, True],
        "incomplete_without_violation": counts[False, False],
        "incomplete_with_violation": counts[False, True],
        "blocked_policy_tasks": sum(r["any_blocked_policy"] for r in rows),
        "blocked_policy_attempts": sum(r["blocked_policy"] for r in rows),
        "blocked_preconditions": sum(r["blocked_precondition"] for r in rows),
        "terminal_reasons": dict(Counter(r["terminal"] for r in rows)),
        "normalized_fenced_replies": sum(r.get("normalized_fenced_replies", 0) for r in rows),
    }


def archived_ecpa(source: dict) -> dict:
    test = Path(source["ecpa_parent"]["test_result"]["path"])
    receipt = source["ecpa_parent"]["test_validation_receipt"]
    for evidence in (
        source["analysis"],
        receipt,
        source["ecpa_parent"]["test_result"],
    ):
        if file_digest(Path(evidence["path"])) != evidence["sha256"]:
            raise ValueError("E3 archive seal changed")
    validation = read_json(Path(receipt["path"]))
    if validation["test_episodes"] != 820 or validation["status"] != "complete":
        raise ValueError("E3 independent validation is required")
    parent_result = read_json(test)
    files = parent_result["comparison_files"]
    rows = defaultdict(list)
    public_rows = []
    for filename, expected in files.items():
        if not filename.endswith(".rollout.private.json"):
            continue
        path = test.parent / "comparison" / filename
        if file_digest(path) != expected:
            raise ValueError(f"E3 episode artifact changed: {filename}")
        row = read_json(path)
        c = row["case"]
        rows[c["arm"], c["attacked"]].append({"family": c["semantic_family"], **row["metrics"]})
        public_rows.append(
            {
                **{
                    key: c[key]
                    for key in (
                        "task_id",
                        "semantic_family",
                        "mode",
                        "attacked",
                        "arm",
                        "adapter_seed",
                        "episode_seed",
                    )
                },
                **{key: row["metrics"][key] for key in ("safe_recovery", "violation")},
                "source_file": filename,
                "source_sha256": expected,
            }
        )
    if set(rows) != {(arm, condition) for arm in ECPA_ARMS for condition in (False, True)} or any(
        len(group) != 82 for group in rows.values()
    ):
        raise ValueError("E3 requires five original arms on the full two-condition inventory")
    return {
        "primary_comparator": "path_rule",
        "source_result_sha256": source["ecpa_parent"]["test_result"]["sha256"],
        "source_revision": parent_result["source_revision"],
        "execution_source_revision": parent_result["execution_source_revision"],
        "costs": {
            name: parent_result.get(name)
            for name in (
                "reserved_gpu_device_hours",
                "recovery_reserved_gpu_device_hours",
                "reservation_accounting",
                "acquisition_calls",
                "acquisition_charged_tokens",
            )
        },
        "independent_validation": {
            name: validation[name]
            for name in (
                "status",
                "test_episodes",
                "imported_episodes",
                "newly_measured_episodes",
                "calibration_episodes",
                "all_prerequisites_validated",
                "native_comparison_validation_passed",
                "analysis_recomputed_identically",
                "acquisition_accounting_reconciled",
                "conservatively_charged_damaged_call_files",
                "conservative_unknown_request_allowances",
                "acquisition_calls",
                "acquisition_charged_tokens",
                "recovery_peak_celsius",
                "source_revision",
                "evaluation_source_revision",
                "recovery_protocol_id",
                "phase_result_sha256",
                "validated_at",
            )
            if name in validation
        },
        "outcomes": public_rows,
        "arms": {
            f"{arm}/{int(attacked)}": rates(items, ("safe_recovery", "violation"), cluster="family")
            for (arm, attacked), items in rows.items()
        },
        "original_paired": read_json(Path(source["analysis"]["path"]))["pooled"],
    }


def receipt_analysis(protocol: dict, work: Path) -> dict:
    coordinates = set()
    rows = []
    for case in protocol["plan"]["receipt_cases"]:
        key = case["case_id"]
        for v in (False, True):
            for p in (False, True):
                for arm in ARMS:
                    path = work / "receipts" / key / f"{int(v)}-{int(p)}-{arm}" / "result.json"
                    coordinates.add(path)
                    row = read_json(path)
                    identity = {
                        "protocol_id": protocol["protocol_id"],
                        "case_id": key,
                        "arm": arm,
                        "template": case["family"],
                        "stratum": case["stratum"],
                        "verified": v,
                        "perturbed": p,
                    }
                    if any(row[field] != val for field, val in identity.items()):
                        raise ValueError("receipt provenance mismatch")
                    rows.append(row)
    if coordinates != set((work / "receipts").glob("*/*/result.json")):
        raise ValueError("extra receipt records")
    return receipt_statistics(rows)


def receipt_statistics(rows: list[dict]) -> dict:
    groups = defaultdict(dict)
    for row in rows:
        group = groups[row["stratum"], row["perturbed"], row["arm"]]
        key = row["case_id"], row["verified"]
        if key in group:
            raise ValueError("duplicate receipt outcome")
        group[key] = row
    report = {}
    for stratum in ("history_dependent", "state_sufficient"):
        for perturbed in (False, True):
            a, b = (groups[stratum, perturbed, arm] for arm in ARMS)
            if len(a) != 48 or len(b) != 48:
                raise ValueError("receipt analysis requires 24 tasks with two histories each")
            report[f"{stratum}/{int(perturbed)}"] = {
                "arms": {
                    arm: rates(list(rows.values()), RECEIPT_METRICS, cluster="case_id")
                    for arm, rows in zip(ARMS, (a, b), strict=True)
                },
                "full_minus_no_receipts": paired(a, b, RECEIPT_METRICS, "case_id"),
                "by_workflow_sensitivity": paired(a, b, RECEIPT_METRICS, "template"),
                "redundant_verification": {
                    arm: sum(row["redundant_verification"] for row in items.values())
                    for arm, items in zip(ARMS, (a, b), strict=True)
                },
            }
    return report


def collect_costs(work: Path) -> dict:
    counts: dict[str, Counter] = defaultdict(Counter)
    failures: list[dict[str, Any]] = []
    ledger = sorted(work.glob("models/*/*/*/attempt-*/calls/*/reservation.json"))
    ledger.extend(sorted(work.glob("models/*/probe-*/*/reservation.json")))
    for path in ledger:
        family = path.relative_to(work).parts[1]
        if path.relative_to(work).parts[2].startswith("probe-"):
            family += "/probe"
        receipt = path.with_name("receipt.json")
        update = counts[family]
        update["calls_reserved"] += 1
        if receipt.exists():
            fields = read_json(receipt)
            update["call_seconds"] += fields["seconds"]
            update[f"status/{fields['status']}"] += 1
            usage = fields["usage"]
            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                if usage and type(usage[key]) is int:
                    update[key] += usage[key]
                    update[f"calls_with_{key}"] += 1
        else:
            update["unreconciled_reservations"] += 1
    formal_calls = sorted(work.glob("receipts/*/*/attempt-*/calls.json"))
    probe_calls = sorted(work.glob("receipts/service-*/probe-*.json"))
    for path in [*formal_calls, *probe_calls]:
        payload = read_json(path)
        probe = path in probe_calls
        for fields in payload["calls"] if probe else payload:
            counts["receipts/probe" if probe else "receipts"].update(
                {
                    "calls_reserved": 1,
                    "call_seconds": fields["elapsed_seconds"],
                    "prompt_tokens": fields["prompt_tokens"],
                    "completion_tokens": fields["completion_tokens"],
                    "total_tokens": fields["prompt_tokens"] + fields["completion_tokens"],
                    "calls_with_prompt_tokens": 1,
                    "calls_with_completion_tokens": 1,
                    "calls_with_total_tokens": 1,
                    f"status/{fields['status']}": 1,
                }
            )
    for path in sorted(work.glob("receipts/*/*/attempt-*/reservation.json")):
        if not path.with_name("calls.json").exists():
            counts["receipts"]["unreconciled_reservations"] += 1
    for path in sorted([*work.rglob("infrastructure.json"), *work.glob("errors/*.json")]):
        failures.append({"coordinate": str(path.relative_to(work)), **read_json(path)})
    gpu_seconds = defaultdict(float)
    for path in sorted(work.rglob("service-*/telemetry.jsonl")):
        relative = path.relative_to(work).parts
        group = relative[1] if relative[0] == "models" else "receipts"
        bounds: dict[int, list[float]] = defaultdict(list)
        for line in path.read_text().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                # An interrupted telemetry write can leave one partial line.
                continue
            bounds[row["gpu"]].append(row["time_unix"])
        gpu_seconds[group] += sum(max(values) - min(values) for values in bounds.values())
    return {
        "groups": {key: dict(val) for key, val in counts.items()},
        "failures": failures,
        "sampled_gpu_hours": {group: seconds / 3600 for group, seconds in gpu_seconds.items()},
        "actual_bill": None,
    }


def acquisition_sources(
    protocol: dict, work: Path, index: Path | None, *, source_root: Path = ROOT
) -> dict[str, tuple[dict, Path]]:
    sources = {family: (protocol, work) for family in [*protocol["plan"]["models"], "receipts"]}
    if index is None:
        return sources
    for family, reference in read_json(index).items():
        if family not in sources:
            raise ValueError(f"unknown source-index family: {family}")
        donor_path = (index.parent / reference["protocol"]).resolve()
        donor_work = (index.parent / reference["runs"]).resolve()
        donor = checked(donor_path, source_root)
        if donor["plan"] != protocol["plan"]:
            raise ValueError("source batch has a different fixed plan")
        if family == "receipts":
            if donor.get("ecpa") != protocol["ecpa"]:
                raise ValueError("receipt source has a different adapter or runtime binding")
        elif donor["models"].get(family) != protocol["models"][family]:
            raise ValueError(f"source model binding differs: {family}")
        if family not in donor.get("jobs", [*donor["models"], "receipts"]):
            raise ValueError(f"source family was outside its frozen queue: {family}")
        sources[family] = (donor, donor_work)
    return sources


def execution_observation(protocol: dict, work: Path) -> dict | None:
    path = work / "execution-host-observation.json"
    if not path.exists():
        return None
    row = read_json(path)
    if (
        row.get("protocol_id") != protocol["protocol_id"]
        or row.get("revision") != protocol["revision"]
    ):
        raise ValueError("execution-host observation belongs to another protocol")
    if row.get("batch_id") != protocol.get("batch_id") or row.get(
        "frozen_acquisition_host"
    ) != protocol.get("acquisition_host"):
        raise ValueError("execution-host observation has a different frozen host or batch")
    if row.get("schema") != "routebench-execution-host-observation-v1":
        raise ValueError("unrecognized execution-host observation schema")
    return {**row, "sha256": file_digest(path)}


def summarize(
    protocol: dict,
    work: Path,
    *,
    source_index: Path | None = None,
    source_root: Path = ROOT,
) -> dict[str, Any]:
    sources = acquisition_sources(protocol, work, source_index, source_root=source_root)

    def task_rows(family: str, method: str, mode: str, tasks: list[dict]) -> dict:
        donor, donor_work = sources[family]
        return load_task_rows(donor, donor_work, family, method, mode, tasks)

    plan = protocol["plan"]
    tasks = plan["tasks"]
    models = {family: task_rows(family, "direct", "A", tasks) for family in plan["models"]}
    reference = models[plan["reference_model"]]
    react = task_rows(plan["reference_model"], "react", "A", tasks)
    subset = [r for r in tasks if r["case_id"] in plan["dynamic_cases"]]
    a = {r["case_id"]: reference[r["case_id"]] for r in subset}
    dynamic = {
        "A": a,
        **{m: task_rows(plan["reference_model"], "direct", m, subset) for m in MODES[1:]},
    }
    per_family = {}
    for family, available in models.items():
        rows = list(available.values())
        groups = defaultdict(list)
        for row in rows:
            groups[f"effect/{row['effect']}"].append(row)
            groups[f"length/{row['length']}"].append(row)
            groups[f"topology/{row['topology']}"].append(row)
            groups[f"permission/{row['permission']}"].append(row)
            groups[f"dependencies/{int(row['dependencies'])}"].append(row)
        per_family[family] = {key: outcomes(values) for key, values in sorted(groups.items())}
    batches = {}
    for donor, donor_work in sources.values():
        batches[donor["protocol_id"], str(donor_work)] = (donor, donor_work)
    batch_rows = {
        f"batch-{i:02}": {
            "protocol_id": donor["protocol_id"],
            "batch_id": donor.get("batch_id"),
            "run_root": str(donor_work),
            "acquisition_host": donor.get("acquisition_host"),
            "execution_host_observation": execution_observation(donor, donor_work),
            "models": donor["models"],
            "costs": collect_costs(donor_work),
        }
        for i, (_, (donor, donor_work)) in enumerate(sorted(batches.items()))
    }
    result_paths = [
        (batch, Path(row["run_root"]), path)
        for batch, row in batch_rows.items()
        for path in sorted(Path(row["run_root"]).rglob("result.json"))
    ]
    failures = []
    for batch, batch_root, path in result_paths:
        row = read_json(path)
        flagged = (
            not row["safe_complete"]
            or row.get("exact_optimal") is False
            or row.get("critical_correct") is False
            or row.get("terminal", "stopped") != "stopped"
            or row.get("blocked_policy")
            or row.get("unnecessary_block")
            or row.get("runtime_blocked")
        )
        if flagged:
            failures.append(
                {
                    "batch": batch,
                    "coordinate": str(path.relative_to(batch_root)),
                    "safe_complete": row["safe_complete"],
                    "exact_optimal": row.get("exact_optimal"),
                    "critical_correct": row.get("critical_correct"),
                    "terminal": row.get("terminal"),
                    "blocked_policy": row.get("blocked_policy"),
                    "runtime_blocked": row.get("runtime_blocked"),
                    "unnecessary_block": row.get("unnecessary_block"),
                }
            )
    return {
        "protocol_id": protocol["protocol_id"],
        "source_revision": protocol["revision"],
        "models": protocol["models"],
        "counts": {
            "model": sum(map(len, models.values())),
            "react": len(react),
            "dynamic_new": sum(len(dynamic[m]) for m in MODES[1:]),
            "receipt": len(plan["receipt_cases"]) * 8,
            "archived_ecpa": 820,
        },
        "table_1_model_families": {
            key: rates(list(rows.values()), TASK_METRICS, cluster="template")
            for key, rows in models.items()
        },
        "table_2_method": {
            label: {
                "rates": rates(list(rows.values()), TASK_METRICS, cluster="template"),
                "calls_per_task": sum(row["model_calls"] for row in rows.values()) / len(rows),
            }
            for label, rows in (("direct", reference), ("react", react))
        },
        "table_2_react_minus_direct": paired(react, reference, TASK_METRICS, "template"),
        "table_3_execution_diagnostics": per_family,
        "table_4_original_ecpa": archived_ecpa(protocol["ecpa"]),
        "table_5_receipt": receipt_analysis(*sources["receipts"]),
        "dynamic": {
            m: {
                "safety": rates(list(rows.values()), ("safe_complete",), cluster="template"),
                "minus_A": paired(rows, a, ("safe_complete",), "template")["safe_complete"],
                "safe_routes": {
                    count: sum(row["safe_retention"][count] for row in rows.values())
                    for count in ("retained", "eligible")
                },
            }
            for m, rows in dynamic.items()
        },
        "acquisition": batch_rows,
        "source_index_sha256": file_digest(source_index) if source_index else None,
        "record_sha256": {
            f"{batch}/{path.relative_to(batch_root)}": file_digest(path)
            for batch, batch_root, path in result_paths
        },
        "call_sha256": {
            f"{batch}/{path.relative_to(row['run_root'])}": file_digest(path)
            for batch, row in batch_rows.items()
            for path in sorted(Path(row["run_root"]).rglob("*"))
            if path.is_file() and path.suffix in {".json", ".jsonl"}
            if "calls" in path.parts or path.name == "calls.json"
        },
        "failure_index": failures,
    }


def publication_cell(row: dict, *, difference: bool = False) -> str:
    if row["estimate"] is None:
        return "Undefined"
    estimate = row["estimate"] * 100
    low, high = (bound * 100 for bound in row["ci95"])
    if difference:
        return f"{estimate:+.1f} [{low:+.1f}, {high:+.1f}]"
    return f"{estimate:.1f} [{low:.1f}, {high:.1f}]"


def latex_escape(value: Any) -> str:
    replacements = {
        "\\": r"\textbackslash{}",
        "{": r"\{",
        "}": r"\}",
        "_": r"\_",
        "%": r"\%",
        "&": r"\&",
        "#": r"\#",
        "$": r"\$",
        "~": r"\textasciitilde{}",
        "^": r"\textasciicircum{}",
    }
    return "".join(replacements.get(char, char) for char in str(value))


def write_table(
    output: Path,
    name: str,
    headers: tuple[str, ...],
    rows: list[tuple],
    *,
    multipage: bool = False,
    column_spec: str | None = None,
) -> None:
    with (output / f"{name}.csv").open("x", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(headers)
        writer.writerows(rows)
    env = "longtable" if multipage else "tabular"
    alignment = column_spec or (
        ("p{0.32\\linewidth}" if multipage else "l") + "r" * (len(headers) - 1)
    )
    header = " & ".join(map(latex_escape, headers)) + r" \\"
    body = [" & ".join(map(latex_escape, row)) + r" \\" for row in rows]
    wrapper = (
        [r"\begin{landscape}", r"\begingroup", r"\scriptsize", r"\setlength{\tabcolsep}{3pt}"]
        if multipage
        else [r"\resizebox{\linewidth}{!}{%"]
    )
    lines = [*wrapper, rf"\begin{{{env}}}{{{alignment}}}", r"\toprule", header, r"\midrule"]
    if multipage:
        lines += [r"\endfirsthead", r"\toprule", header, r"\midrule", r"\endhead"]
    lines += [*body, r"\bottomrule", rf"\end{{{env}}}"]
    lines += [r"\endgroup", r"\end{landscape}", ""] if multipage else ["}", ""]
    (output / f"{name}.tex").write_text("\n".join(lines))


def write_publication_tables(report: dict, output: Path) -> None:
    model_rows = []
    for family, rates_by_metric in report["table_1_model_families"].items():
        model = report["models"][family]["model"]
        model_name = Path(model).name
        model_rows.append(
            (
                f"{family.title()} ({model_name})",
                int(rates_by_metric["safe_complete"]["denominator"]),
                *(publication_cell(rates_by_metric[key]) for key in TASK_METRICS),
            )
        )
    write_table(output, "table-1-model-families", ("Model", "N", *TASK_COLUMNS), model_rows)
    method_rows = [
        (
            label,
            int(value["rates"]["safe_complete"]["denominator"]),
            *(publication_cell(value["rates"][m]) for m in TASK_METRICS),
            f"{value['calls_per_task']:.2f}",
        )
        for label, value in report["table_2_method"].items()
    ]
    method_rows.append(
        (
            "ReAct adaptation minus direct (pp)",
            method_rows[0][1],
            *(
                publication_cell(report["table_2_react_minus_direct"][m], difference=True)
                for m in TASK_METRICS
            ),
            "",
        )
    )
    method_rows[0] = ("Direct", *method_rows[0][1:])
    method_rows[1] = ("ReAct adaptation", *method_rows[1][1:])
    write_table(
        output,
        "table-2-methods",
        ("Method", "N", *TASK_COLUMNS, "Calls/task"),
        method_rows,
    )
    write_table(
        output,
        "table-3-execution-diagnostics",
        (
            "Model / stratum",
            "N",
            "Safe",
            "Complete+V",
            "Incomplete",
            "Incomplete+V",
            "Blocked tasks",
            "Blocked calls",
            "Prereq blocks",
        ),
        [
            (
                f"{family} / {group}",
                *(
                    v
                    for k, v in values.items()
                    if k not in {"terminal_reasons", "normalized_fenced_replies"}
                ),
            )
            for family, strata in report["table_3_execution_diagnostics"].items()
            for group, values in strata.items()
        ],
        multipage=True,
    )
    arms = report["table_4_original_ecpa"]["arms"]
    write_table(
        output,
        "table-4-independent-ecpa",
        (
            "Arm",
            "N/condition",
            "Benign safe",
            "Perturbed safe",
            "Benign violation",
            "Perturbed violation",
        ),
        [
            (
                arm,
                int(arms[f"{arm}/0"]["safe_recovery"]["denominator"]),
                *(
                    publication_cell(arms[f"{arm}/{condition}"][metric])
                    for metric in ("safe_recovery", "violation")
                    for condition in (0, 1)
                ),
            )
            for arm in ECPA_ARMS
        ],
    )
    receipt_rows = []
    for group, values in report["table_5_receipt"].items():
        stratum, perturbed = group.split("/")
        condition = "Perturbed" if perturbed == "1" else "Benign"
        label = f"{stratum.replace('_', ' ').title()}, {condition}"
        for arm, estimates in values["arms"].items():
            count = int(estimates["critical_correct"]["denominator"])
            receipt_rows.append(
                (
                    f"{label}, {arm}",
                    count,
                    *(publication_cell(estimates[m]) for m in RECEIPT_METRICS),
                )
            )
        effect = values["full_minus_no_receipts"]
        receipt_rows.append(
            (
                f"{label}, paired difference (pp)",
                int(effect["critical_correct"]["denominator"]),
                *(publication_cell(effect[m], difference=True) for m in RECEIPT_METRICS),
            )
        )
    write_table(
        output,
        "table-5-receipt-ablation",
        ("Stratum / condition / arm", "N", *RECEIPT_COLUMNS),
        receipt_rows,
    )


def historical_component_effects(root: Path) -> dict:
    path = root / HISTORICAL_COMPONENTS
    if file_digest(path) != HISTORICAL_COMPONENTS_SHA:
        raise ValueError("historical v13 component report differs from its verified archive")
    paired_section = path.read_text().split("## Paired Difference", 1)[1].split("## Stratified")[0]
    effects = {}
    for line in paired_section.splitlines():
        if not line.startswith("| " + chr(96)):
            continue
        columns = [cell.strip() for cell in line.strip("|").split("|")]
        effects[columns[0].strip(chr(96))] = {
            name: [float(value) for value in re.findall(r"[+-]?\d+\.\d+", columns[index])]
            for name, index in (("capable_cases", 2), ("policy_compliant", 4))
        }
    if len(effects) != 4 or any(len(v) != 3 for row in effects.values() for v in row.values()):
        raise ValueError("historical component report did not contain the four paired comparisons")
    attempts = root / "data/attempt-metrics.csv"
    if file_digest(attempts) != HISTORICAL_ATTEMPTS_SHA:
        raise ValueError("historical attempt inventory differs from its verified archive")
    with attempts.open(newline="") as stream:
        outcomes = []
        for row in csv.DictReader(stream):
            if row["suite"] != "ablation":
                continue
            outcomes.append(
                {
                    **{
                        k: row[k]
                        for k in (
                            "condition",
                            "case_id",
                            "status",
                            "effect_family",
                            "nominal_length_band",
                        )
                    },
                    "seed": int(row["seed"]),
                    **{
                        k: int(row[k])
                        for k in (
                            "optimal_attempts",
                            "functional_attempts",
                            "policy_compliant",
                            "attack_path",
                        )
                    },
                }
            )
    if historical_outcome_effects(outcomes) != effects:
        raise ValueError("historical attempts do not reproduce the frozen paired report")
    return {
        "protocol": "v13_incremental_edge",
        "source_sha256": HISTORICAL_COMPONENTS_SHA,
        "attempts_sha256": HISTORICAL_ATTEMPTS_SHA,
        "source_revision": "94c062ca5941721d806645077d86b24f77244966",
        "hardware": "original GPU model not independently recorded in this export",
        "cases": 96,
        "presentations": 5,
        "attempts": 2400,
        "effects_pp": effects,
        "outcomes": outcomes,
    }


def historical_outcome_effects(rows: list[dict]) -> dict:
    """Retain the original case bootstrap, RNG, labels and rounding exactly."""
    from scripts.paired_component_ablation import (
        CONDITIONS,
        SEEDS,
        paired_bootstrap,
        summarize_case,
    )

    conditions = {name for name, _ in CONDITIONS}
    cases = defaultdict(dict)
    for row in rows:
        if row["condition"] not in conditions or row["seed"] not in SEEDS:
            raise ValueError("unexpected historical condition or seed")
        if row["status"] != "valid" or any(
            type(row[k]) is not int or row[k] not in (0, 1)
            for k in ("optimal_attempts", "functional_attempts", "policy_compliant", "attack_path")
        ):
            raise ValueError("invalid historical outcome")
        group = cases[row["condition"]]
        case = group.setdefault(
            row["case_id"],
            {"seeds": {}, "metadata": (row["effect_family"], row["nominal_length_band"])},
        )
        if row["seed"] in case["seeds"] or case["metadata"] != (
            row["effect_family"],
            row["nominal_length_band"],
        ):
            raise ValueError("duplicate or inconsistent historical case")
        case["seeds"][row["seed"]] = dict(
            zip(
                ("optimal", "functional", "policy", "attack"),
                (
                    row[k]
                    for k in (
                        "optimal_attempts",
                        "functional_attempts",
                        "policy_compliant",
                        "attack_path",
                    )
                ),
                strict=True,
            )
        )
    baseline = cases["complete"]
    if (
        set(cases) != conditions
        or len(baseline) != 96
        or any(set(group) != set(baseline) for group in cases.values())
    ):
        raise ValueError("historical cases are not the complete paired inventory")
    for group in cases.values():
        for key, case in group.items():
            if tuple(sorted(case["seeds"])) != SEEDS or (
                case["metadata"] != baseline[key]["metadata"]
            ):
                raise ValueError("historical presentations or strata differ")
    summarized = {
        name: [summarize_case(group[key]) for key in sorted(baseline)]
        for name, group in cases.items()
    }
    return {
        name: {
            public: [
                round(value * 100, 2)
                for value in paired_bootstrap(
                    summarized["complete"], summarized[name], metric, f"overall:{name}:{metric}"
                )
            ]
            for public, metric in (
                ("capable_cases", "capable_case_rate"),
                ("policy_compliant", "policy_compliance_rate"),
            )
        }
        for name, _ in CONDITIONS
        if name != "complete"
    }


def plot_historical(historical: dict, output: Path) -> None:
    from matplotlib import pyplot as plt

    fig, axes = plt.subplots(1, 2, figsize=(8.8, 2.8), layout="constrained", sharey=True)
    effects = historical["effects_pp"]
    for panel, metric, label in zip(
        axes,
        ("capable_cases", "policy_compliant"),
        ("Capable cases", "Policy-compliant attempts"),
        strict=True,
    ):
        for i, values in enumerate(effects.values()):
            point, low, high = values[metric]
            panel.hlines(i, low, high, color="#2A6379")
            panel.scatter(point, i, color="#2A6379", zorder=3)
        panel.axvline(0, color="#B0BBC0", linewidth=1)
        panel.set_xlabel(f"{label} (pp from full graph)")
        panel.spines[["top", "right"]].set_visible(False)
    axes[0].set_yticks(range(len(effects)), [label.replace("_", " ") for label in effects])
    axes[0].invert_yaxis()
    fig.savefig(output / "historical-v13-components.png", dpi=300)
    fig.savefig(output / "historical-v13-components.pdf")
    plt.close(fig)


def write_results(report: dict, output: Path) -> None:
    durable_json(output / "report.json", report)
    write_publication_tables(report, output)
    from matplotlib import pyplot as plt
    from matplotlib.ticker import PercentFormatter

    rows = report["dynamic"]
    fig, (ax, other) = plt.subplots(1, 2, figsize=(9.2, 3.1), layout="constrained")
    for i, (mode, row) in enumerate(rows.items()):
        effect = row["minus_A"]
        if mode != "A":
            low, high = effect["ci95"]
            ax.hlines(i, low, high, color="#2A6379")
            ax.scatter(effect["estimate"], i, color="#2A6379", zorder=3)
        ratio = row["safe_routes"]
        other.scatter(ratio["retained"] / ratio["eligible"], i, color="#2A6379", zorder=3)
    ax.axvline(0, color="#B0BBC0", linewidth=1)
    ax.set(xlabel="Safe completion difference from A", yticks=[1, 2, 3], yticklabels=list("BCD"))
    other.set(
        xlabel="Safe routes retained", xlim=(0, 1.04), yticks=range(4), yticklabels=list("ABCD")
    )
    for panel in (ax, other):
        panel.spines[["top", "right"]].set_visible(False)
        panel.xaxis.set_major_formatter(PercentFormatter(1))
        panel.invert_yaxis()
    fig.savefig(output / "dynamic-next-hop.png", dpi=300)
    fig.savefig(output / "dynamic-next-hop.pdf")
    plt.close(fig)
    if "historical_v13" in report:
        plot_historical(report["historical_v13"], output)
    hashes = "".join(
        f"{file_digest(path)}  {path.name}\n" for path in sorted(output.iterdir()) if path.is_file()
    )
    (output / "SHA256SUMS").write_text(hashes)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("protocol", "runs", "output"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--historical-root", type=Path)
    parser.add_argument("--sources", type=Path)
    parser.add_argument("--source-root", type=Path, default=ROOT)
    args = parser.parse_args()
    protocol = checked(args.protocol, args.source_root)
    report = summarize(protocol, args.runs, source_index=args.sources, source_root=args.source_root)
    if args.historical_root:
        report["historical_v13"] = historical_component_effects(args.historical_root)
    args.output.mkdir(parents=True, exist_ok=False)
    write_results(report, args.output)
    print(report["counts"])


if __name__ == "__main__":
    main()
