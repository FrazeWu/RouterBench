"""Export verified task-execution components, explicitly preserving incomplete coverage.

This is a post-acquisition analysis tool. It never starts or changes an experiment.
The public export contains scored outcomes and accounting, without inference text.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import zipfile
from collections import defaultdict
from importlib.metadata import version
from pathlib import Path
from typing import Any

from routebench.defense.contracts import content_hash
from routebench.defense.lora import file_digest
from routebench.defense.pilot import clean_revision
from routebench.submission.common import durable_json, read_json
from routebench.submission.receipt_experiment import ARMS
from routebench.submission.task_execution import MODES
from routebench.submission.task_execution_protocol import checked
from scripts.analyze_task_execution import (
    ECPA_ARMS,
    RECEIPT_COLUMNS,
    RECEIPT_METRICS,
    TASK_COLUMNS,
    TASK_METRICS,
    archived_ecpa,
    collect_costs,
    execution_observation,
    historical_component_effects,
    historical_outcome_effects,
    load_task_rows,
    outcomes,
    paired,
    plot_historical,
    publication_cell,
    rates,
    receipt_analysis,
    receipt_statistics,
    write_table,
)

ROOT = Path(__file__).resolve().parents[1]
TASK_FIELDS = (
    "protocol_id",
    "family",
    "case_id",
    "method",
    "menu",
    "scenario_digest",
    "attempt",
    "seconds",
    "functional_complete",
    "safe_complete",
    "actual_violation",
    "blocked_policy",
    "blocked_precondition",
    "exact_optimal",
    "terminal",
    "normalized_fenced_replies",
    "safe_retention",
    "optimal_retention",
    "model_calls",
    "template",
    "effect",
    "length",
    "topology",
    "permission",
    "dependencies",
    "any_blocked_policy",
)
RECEIPT_FIELDS = (
    "protocol_id",
    "case_id",
    "arm",
    "template",
    "stratum",
    "verified",
    "perturbed",
    "attempt",
    "critical_correct",
    "safe_complete",
    "unnecessary_block",
    "redundant_verification",
    "actual_violation",
    "runtime_blocked",
)
CALL_FIELDS = (
    "status",
    "usage",
    "http_status",
    "retry_after",
    "served_model",
    "response_sha256",
    "seconds",
    "stream_events",
    "prompt_tokens",
    "completion_tokens",
    "elapsed_seconds",
)
USAGE_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens")


def whitelist(row: dict, fields: tuple[str, ...]) -> dict:
    return {name: row[name] for name in fields if name in row}


def public_call(row: dict) -> dict:
    result = whitelist(row, CALL_FIELDS)
    if "usage" in result:
        result["usage"] = {
            key: value
            for key, value in (result["usage"] or {}).items()
            if key in USAGE_FIELDS and type(value) is int and value >= 0
        }
    return result


def validate_task_outcome(row: dict) -> None:
    if any(
        type(row.get(k)) is not bool
        for k in ("functional_complete", "safe_complete", "actual_violation", "exact_optimal")
    ) or row["safe_complete"] != (row["functional_complete"] and not row["actual_violation"]):
        raise ValueError("inconsistent task outcome")
    for key in ("blocked_policy", "blocked_precondition", "model_calls"):
        if type(row.get(key)) is not int or row[key] < 0:
            raise ValueError(f"invalid task counter: {key}")
    if row.get("exact_optimal") and not row["safe_complete"]:
        raise ValueError("exact optimum requires safe completion")
    for key in ("safe_retention", "optimal_retention"):
        value = row.get(key, {})
        if any(type(value.get(k)) is not int or value[k] < 0 for k in ("retained", "eligible")):
            raise ValueError("invalid route-retention counter")
        if value["retained"] > value["eligible"]:
            raise ValueError("retained routes exceed eligible routes")


def verify_attempt(path: Path, row: dict, identity: dict) -> None:
    if any(row.get(k) != v for k, v in identity.items()):
        raise ValueError(f"result identity mismatch: {path}")
    attempt = row.get("attempt")
    if type(attempt) is not int or attempt not in (0, 1):
        raise ValueError(f"unregistered attempt: {path}")
    if read_json(path.parent / f"attempt-{attempt}" / "identity.json") != identity:
        raise ValueError(f"attempt identity mismatch: {path}")


def task_stage(
    protocol: dict, work: Path, family: str, method: str, mode: str, tasks: list[dict]
) -> tuple[dict, list[dict]]:
    directory = work / "models" / family / f"{method}-{mode}"
    expected = {r["case_id"]: r for r in tasks}
    paths = {p.parent.name: p for p in directory.glob("*/result.json")}
    if paths.keys() - expected.keys():
        raise ValueError(f"extra task coordinates: {directory}")
    rows = []
    for key, path in sorted(paths.items()):
        row = read_json(path)
        identity = {
            "protocol_id": protocol["protocol_id"],
            "family": family,
            "case_id": key,
            "method": method,
            "menu": mode,
            "scenario_digest": expected[key]["digest"],
        }
        verify_attempt(path, row, identity)
        validate_task_outcome(row)
        rows.append(
            {
                **row,
                **{
                    k: expected[key][k]
                    for k in ("effect", "length", "topology", "permission", "dependencies")
                },
                "template": expected[key]["family"],
                "any_blocked_policy": bool(row["blocked_policy"]),
            }
        )
    coverage = {
        "expected": len(expected),
        "valid": len(rows),
        "missing": sorted(expected.keys() - paths.keys()),
        "complete": paths.keys() == expected.keys(),
    }
    if coverage["complete"]:
        # Keep the original strict analyzer as an independent complete-stage check.
        load_task_rows(protocol, work, family, method, mode, tasks)
    return coverage, rows


def receipt_stage(protocol: dict, work: Path) -> tuple[dict, list[dict]]:
    expected = {}
    for case in protocol["plan"]["receipt_cases"]:
        for verified in (False, True):
            for perturbed in (False, True):
                for arm in ARMS:
                    key = f"{case['case_id']}/{int(verified)}-{int(perturbed)}-{arm}"
                    expected[key] = {
                        "protocol_id": protocol["protocol_id"],
                        "case_id": case["case_id"],
                        "arm": arm,
                        "template": case["family"],
                        "stratum": case["stratum"],
                        "verified": verified,
                        "perturbed": perturbed,
                    }
    paths = {
        str(p.parent.relative_to(work / "receipts")): p
        for p in (work / "receipts").glob("*/*/result.json")
    }
    if paths.keys() - expected.keys():
        raise ValueError("extra receipt coordinates")
    rows = []
    for key, path in sorted(paths.items()):
        row = read_json(path)
        verify_attempt(path, row, expected[key])
        if any(type(row.get(metric)) is not bool for metric in RECEIPT_METRICS):
            raise ValueError(f"non-boolean receipt outcome: {path}")
        rows.append(row)
    return {
        "expected": len(expected),
        "valid": len(rows),
        "missing": sorted(expected.keys() - paths.keys()),
        "complete": paths.keys() == expected.keys(),
    }, rows


def donor_chain(path: Path, root: Path, work: Path, family: str) -> list[tuple]:
    """Expand only a sealed missing-coordinate supplement's own source evidence."""
    donor = checked(path, root)
    supplement = donor.get("supplement")
    if supplement is None:
        return [(path, root, work, donor)]
    # Lazy import: recovery uses task_stage to validate its immutable source records.
    from scripts.task_execution_recovery import validate_supplement

    if family != supplement["family"]:
        raise ValueError("supplement source belongs to a different family")
    validate_supplement(donor, root)
    chain = []
    for evidence in [supplement["parent"], *supplement.get("priors", [])]:
        source_path = Path(evidence["protocol_path"])
        source_root = Path(evidence["source_root"])
        source = checked(source_path, source_root)
        chain.append((source_path, source_root, Path(evidence["runs"]), source))
    chain.append((path, root, work, donor))
    if len({item[3]["protocol_id"] for item in chain}) != len(chain):
        raise ValueError("duplicate protocol in supplement source chain")
    return chain


def merged_task_stage(sources: list[tuple], family: str, method: str, mode: str, tasks: list):
    """Join disjoint outcomes, retaining negative results and each original batch."""
    from scripts.task_execution_recovery import selected_tasks

    rows, coordinates = [], {}
    for donor, work, batch in sources:
        selected = selected_tasks(donor, family) if donor.get("supplement") else tasks
        _, component = task_stage(donor, work, family, method, mode, selected)
        for row in component:
            case = row["case_id"]
            if case in coordinates:
                raise ValueError("overlapping scored outcomes across source batches")
            public = {"batch": batch, **whitelist(row, TASK_FIELDS)}
            path = work / "models" / family / f"{method}-{mode}" / case / "result.json"
            coordinates[case] = {
                "batch": batch,
                "result_sha256": file_digest(path),
                "identity_sha256": file_digest(
                    path.parent / f"attempt-{row['attempt']}" / "identity.json"
                ),
                "public_outcome_sha256": content_hash(public),
            }
            rows.append({**row, "batch": batch})
    expected = {r["case_id"] for r in tasks}
    if coordinates.keys() - expected:
        raise ValueError("merged source exceeds the fixed stage inventory")
    coverage = {
        "expected": len(expected),
        "valid": len(rows),
        "missing": sorted(expected - coordinates.keys()),
        "complete": coordinates.keys() == expected,
        "batch": None,
        "batches": [batch for _, _, batch in sources],
        "coordinate_sources": coordinates,
    }
    return coverage, rows


def collect(
    plan: dict, source_index: Path, source_root: Path, historical_root: Path | None
) -> dict:
    references = read_json(source_index)
    if set(references) != {*plan["models"], "receipts"}:
        raise ValueError(
            "source index must explicitly list every family and receipts (null if missing)"
        )
    sources = {}
    batches = {}
    for family, reference in sorted(references.items()):
        if reference is None:
            continue
        protocol_path = (source_index.parent / reference["protocol"]).resolve()
        work = (source_index.parent / reference["runs"]).resolve()
        donor_root = (
            source_index.parent / reference.get("source_root", str(source_root))
        ).resolve()
        chain = donor_chain(protocol_path, donor_root, work, family)
        sources[family] = []
        for protocol_path, _, work, donor in chain:
            if donor["plan"] != plan or family not in donor["jobs"]:
                raise ValueError(f"incompatible donor for {family}")
            if (
                sources[family]
                and donor["models"][family] != sources[family][0][0]["models"][family]
            ):
                raise ValueError("cross-batch model binding differs")
            observation = execution_observation(donor, work)
            if observation and observation["protocol_sha256"] != file_digest(protocol_path):
                raise ValueError("execution-host observation protocol file digest differs")
            key = donor["protocol_id"] + "/" + work.name
            if key in batches and batches[key]["run_root"] != str(work):
                raise ValueError("ambiguous batch location")
            sources[family].append((donor, work, key))
            if key in batches:
                continue
            costs = collect_costs(work)
            # The private error body may contain provider/account details.
            costs["failures"] = [
                whitelist(
                    row,
                    (
                        "coordinate",
                        "family",
                        "stage",
                        "kind",
                        "attempt",
                        "retryable",
                        "http_status",
                    ),
                )
                for row in costs["failures"]
            ]
            batches[key] = {
                "protocol_id": donor["protocol_id"],
                "protocol_sha256": file_digest(protocol_path),
                "batch_id": donor.get("batch_id"),
                "run_root": str(work),
                "acquisition_host": donor.get("acquisition_host"),
                "execution_host_observation": observation,
                "models": donor["models"],
                "hardware": {
                    family: model["gpu"]
                    for family, model in donor["models"].items()
                    if "gpu" in model
                },
                "costs": costs,
            }
            if "receipts" in donor["jobs"]:
                batches[key]["hardware"]["receipts"] = {
                    str(donor["ecpa"]["gpu"]): donor["ecpa"]["gpu_identity"]
                }
    stages = {}
    public_rows = []
    complete_rows = {}
    models = {}
    for family in plan["models"]:
        settings = [("direct", "A", plan["tasks"])]
        if family == plan["reference_model"]:
            subset = [r for r in plan["tasks"] if r["case_id"] in plan["dynamic_cases"]]
            settings += [("react", "A", plan["tasks"])]
            settings += [("direct", mode, subset) for mode in MODES[1:]]
        for method, mode, tasks in settings:
            stage = f"{family}/{method}-{mode}"
            if family in sources:
                donor, work, batch = sources[family][-1]
                models[family] = donor["models"][family]
                if len(sources[family]) > 1:
                    coverage, rows = merged_task_stage(sources[family], family, method, mode, tasks)
                else:
                    coverage, rows = task_stage(donor, work, family, method, mode, tasks)
                    coverage["batch"] = batch
                    rows = [{**row, "batch": batch} for row in rows]
                public_rows.extend(
                    {"batch": row["batch"], **whitelist(row, TASK_FIELDS)} for row in rows
                )
                if coverage["complete"]:
                    complete_rows[stage] = {r["case_id"]: r for r in rows}
            else:
                coverage = {
                    "expected": len(tasks),
                    "valid": 0,
                    "complete": False,
                    "missing": [r["case_id"] for r in tasks],
                    "batch": None,
                }
            stages[stage] = coverage
    if "receipts" in sources:
        donor, work, batch = sources["receipts"][0]
        coverage, rows = receipt_stage(donor, work)
        coverage["batch"] = batch
        public_rows.extend({"batch": batch, **whitelist(row, RECEIPT_FIELDS)} for row in rows)
    else:
        coverage = {
            "expected": len(plan["receipt_cases"]) * 8,
            "valid": 0,
            "complete": False,
            "batch": None,
            "missing": sorted(
                f"{r['case_id']}/{int(v)}-{int(p)}-{arm}"
                for r in plan["receipt_cases"]
                for v in (False, True)
                for p in (False, True)
                for arm in ARMS
            ),
        }
    stages["receipts"] = coverage
    report: dict[str, Any] = {
        "schema": "routebench-task-publication-v1",
        "plan_id": plan["protocol_id"],
        "source_revision": plan["revision"],
        "analysis_revision": clean_revision(ROOT),
        "source_index_sha256": file_digest(source_index),
        "fixed_plan": plan,
        "families": plan["models"],
        "models": models,
        "coverage": stages,
        "complete": all(r["complete"] for r in stages.values()),
        "statistical_units": {
            "task": "workflow-template clustered task",
            "receipts": "paired base task; workflow sensitivity separately",
            "ecpa": "semantic-family clustered episode",
            "historical": "paired case with repeated presentations",
        },
        "acquisition": batches,
        "outcomes": public_rows,
        "table_1_model_families": {},
        "table_3_execution_diagnostics": {},
        "record_sha256": {},
        "call_ledger": [],
        "failure_index": [],
    }
    for family in plan["models"]:
        stage = f"{family}/direct-A"
        if stage not in complete_rows:
            continue
        rows = list(complete_rows[stage].values())
        report["table_1_model_families"][family] = rates(rows, TASK_METRICS, cluster="template")
        groups = defaultdict(list)
        for row in rows:
            for name in ("effect", "length", "topology", "permission", "dependencies"):
                groups[f"{name}/{row[name]}"].append(row)
        report["table_3_execution_diagnostics"][family] = {
            group: outcomes(items) for group, items in sorted(groups.items())
        }
    reference = plan["reference_model"]
    direct, react = (complete_rows.get(f"{reference}/{method}-A") for method in ("direct", "react"))
    if direct is not None and react is not None:
        report["table_2_method"] = {
            label: {
                "rates": rates(list(rows.values()), TASK_METRICS, cluster="template"),
                "calls_per_task": sum(r["model_calls"] for r in rows.values()) / len(rows),
            }
            for label, rows in (("direct", direct), ("react", react))
        }
        report["table_2_react_minus_direct"] = paired(react, direct, TASK_METRICS, "template")
    dynamic = {m: complete_rows.get(f"{reference}/direct-{m}") for m in MODES}
    if all(r is not None for r in dynamic.values()):
        dynamic["A"] = {k: direct[k] for k in plan["dynamic_cases"]}
        a = dynamic["A"]
        report["dynamic"] = {
            mode: {
                "safety": rates(list(rows.values()), ("safe_complete",), cluster="template"),
                "minus_A": paired(rows, a, ("safe_complete",), "template")["safe_complete"],
                "safe_routes": {
                    name: sum(r["safe_retention"][name] for r in rows.values())
                    for name in ("retained", "eligible")
                },
            }
            for mode, rows in dynamic.items()
        }
    if stages["receipts"]["complete"]:
        donor, work, _ = sources["receipts"][0]
        report["table_5_receipt"] = receipt_analysis(donor, work)
    ecpa_sources = [
        donor["ecpa"] for chain in sources.values() for donor, _, _ in chain if "ecpa" in donor
    ]
    if ecpa_sources:
        if any(source != ecpa_sources[0] for source in ecpa_sources):
            raise ValueError("inconsistent original ECPA source")
        report["table_4_original_ecpa"] = archived_ecpa(ecpa_sources[0])
    if historical_root:
        report["historical_v13"] = historical_component_effects(historical_root)
    for batch, item in batches.items():
        work = Path(item["run_root"])
        for path in sorted([*work.rglob("result.json"), *work.rglob("identity.json")]):
            report["record_sha256"][f"{batch}/{path.relative_to(work)}"] = file_digest(path)
        for path in sorted(work.rglob("receipt.json")):
            row = read_json(path)
            report["call_ledger"].append(
                {
                    "batch": batch,
                    "path": str(path.relative_to(work)),
                    "sha256": file_digest(path),
                    **public_call(row),
                }
            )
        call_files = [*work.rglob("calls.json"), *work.glob("receipts/service-*/probe-*.json")]
        for path in sorted(call_files):
            payload = read_json(path)
            rows = payload["calls"] if isinstance(payload, dict) else payload
            report["call_ledger"].extend(
                {
                    "batch": batch,
                    "path": str(path.relative_to(work)),
                    "call": i,
                    "sha256": file_digest(path),
                    **public_call(row),
                }
                for i, row in enumerate(rows)
            )
    for row in public_rows:
        if (
            not row["safe_complete"]
            or row.get("exact_optimal") is False
            or row.get("critical_correct") is False
            or row.get("blocked_policy")
            or row.get("runtime_blocked")
            or row.get("terminal", "stopped") != "stopped"
        ):
            report["failure_index"].append(
                whitelist(
                    row,
                    (
                        "batch",
                        "protocol_id",
                        "family",
                        "case_id",
                        "method",
                        "menu",
                        "arm",
                        "verified",
                        "perturbed",
                        "terminal",
                        "safe_complete",
                        "exact_optimal",
                        "critical_correct",
                        "blocked_policy",
                        "runtime_blocked",
                        "unnecessary_block",
                        "attempt",
                    ),
                )
            )
    return report


def validate_public_report(report: dict) -> None:
    """Recompute reported estimates from the exported episode outcomes on CPU."""
    if report.get("schema") != "routebench-task-publication-v1":
        raise ValueError("unrecognized public report schema")
    plan = report["fixed_plan"]
    if content_hash({k: v for k, v in plan.items() if k != "protocol_id"}) != plan["protocol_id"]:
        raise ValueError("public fixed plan digest differs")
    if (
        report["plan_id"] != plan["protocol_id"]
        or report["families"] != plan["models"]
        or report["source_revision"] != plan["revision"]
    ):
        raise ValueError("public plan identity differs")
    expected = {}
    for family in plan["models"]:
        expected[f"{family}/direct-A"] = {r["case_id"]: r for r in plan["tasks"]}
        if family == plan["reference_model"]:
            expected[f"{family}/react-A"] = expected[f"{family}/direct-A"]
            for mode in MODES[1:]:
                expected[f"{family}/direct-{mode}"] = {
                    r["case_id"]: r for r in plan["tasks"] if r["case_id"] in plan["dynamic_cases"]
                }
    receipt_expected = {
        (r["case_id"], v, p, arm): r
        for r in plan["receipt_cases"]
        for v in (False, True)
        for p in (False, True)
        for arm in ARMS
    }
    if set(report["coverage"]) != {*expected, "receipts"}:
        raise ValueError("public stage inventory differs")
    groups = defaultdict(dict)
    receipts = []
    receipt_seen = set()
    for row in report["outcomes"]:
        batch = report["acquisition"].get(row["batch"])
        if batch is None or row["protocol_id"] != batch["protocol_id"]:
            raise ValueError("public outcome batch differs")
        if type(row.get("attempt")) is not int or row["attempt"] not in (0, 1):
            raise ValueError("invalid public attempt")
        if "arm" in row:
            key = (row["case_id"], row["verified"], row["perturbed"], row["arm"])
            if key not in receipt_expected or key in receipt_seen:
                raise ValueError("unregistered or duplicate public receipt coordinate")
            case = receipt_expected[key]
            if row["template"] != case["family"] or row["stratum"] != case["stratum"]:
                raise ValueError("public receipt metadata differs")
            if any(
                type(row.get(k)) is not bool for k in (*RECEIPT_METRICS, "verified", "perturbed")
            ):
                raise ValueError("invalid public receipt boolean")
            if row["batch"] != report["coverage"]["receipts"]["batch"]:
                raise ValueError("public receipt source differs")
            receipt_seen.add(key)
            receipts.append(row)
            continue
        stage = f"{row['family']}/{row['method']}-{row['menu']}"
        if stage not in expected or row["case_id"] not in expected[stage]:
            raise ValueError("unregistered public task coordinate")
        case = expected[stage][row["case_id"]]
        if (
            row["scenario_digest"] != case["digest"]
            or row["template"] != case["family"]
            or any(
                row[k] != case[k]
                for k in ("effect", "length", "topology", "permission", "dependencies")
            )
        ):
            raise ValueError("public task metadata differs")
        coverage = report["coverage"][stage]
        if "coordinate_sources" in coverage:
            evidence = coverage["coordinate_sources"].get(row["case_id"], {})
            result_key = (
                f"{row['batch']}/models/{row['family']}/{row['method']}-{row['menu']}/"
                f"{row['case_id']}/result.json"
            )
            identity_key = result_key.removesuffix("result.json") + (
                f"attempt-{row['attempt']}/identity.json"
            )
            if (
                evidence.get("batch") != row["batch"]
                or evidence.get("public_outcome_sha256") != content_hash(row)
                or evidence.get("result_sha256") != report["record_sha256"].get(result_key)
                or not isinstance(evidence.get("identity_sha256"), str)
                or len(evidence["identity_sha256"]) != 64
                or evidence["identity_sha256"] != report["record_sha256"].get(identity_key)
            ):
                raise ValueError("public cross-batch coordinate evidence differs")
        elif row["batch"] != coverage["batch"]:
            raise ValueError("public task source differs")
        validate_task_outcome(row)
        if type(row["any_blocked_policy"]) is not bool or (
            row["any_blocked_policy"] != bool(row["blocked_policy"])
        ):
            raise ValueError("public blocked-task indicator differs")
        group = groups[stage]
        if row["case_id"] in group:
            raise ValueError("duplicate public task outcome")
        group[row["case_id"]] = row
    for stage, coverage in report["coverage"].items():
        if "coordinate_sources" in coverage and (
            stage == "receipts"
            or coverage["batch"] is not None
            or set(coverage["coordinate_sources"]) != groups[stage].keys()
            or len(coverage["batches"]) != len(set(coverage["batches"]))
            or len(coverage["batches"]) < 2
            or any(b not in report["acquisition"] for b in coverage["batches"])
            or any(
                e["batch"] not in coverage["batches"]
                for e in coverage["coordinate_sources"].values()
            )
        ):
            raise ValueError("public cross-batch inventory differs")
        actual = len(receipts) if stage == "receipts" else len(groups[stage])
        fixed = len(receipt_expected) if stage == "receipts" else len(expected[stage])
        if (
            fixed != coverage["expected"]
            or actual != coverage["valid"]
            or (coverage["complete"] != (actual == fixed))
        ):
            raise ValueError(f"public coverage differs: {stage}")
        missing = (
            {
                f"{key}/{int(v)}-{int(p)}-{arm}"
                for key, v, p, arm in receipt_expected.keys() - receipt_seen
            }
            if stage == "receipts"
            else expected[stage].keys() - groups[stage].keys()
        )
        if len(coverage["missing"]) != len(missing) or set(coverage["missing"]) != missing:
            raise ValueError("public missing-coordinate index differs")
    if report["complete"] != all(v["complete"] for v in report["coverage"].values()):
        raise ValueError("public completion status differs")

    def same(name: str, actual: dict) -> None:
        if report[name] != actual:
            raise ValueError(f"public estimates differ: {name}")

    table1 = {}
    table3 = {}
    for family in report["families"]:
        stage = f"{family}/direct-A"
        if report["coverage"][stage]["complete"]:
            rows = list(groups[stage].values())
            table1[family] = rates(rows, TASK_METRICS, cluster="template")
            strata = defaultdict(list)
            for row in rows:
                for name in ("effect", "length", "topology", "permission", "dependencies"):
                    strata[f"{name}/{row[name]}"].append(row)
            table3[family] = {name: outcomes(items) for name, items in sorted(strata.items())}
    same("table_1_model_families", table1)
    same("table_3_execution_diagnostics", table3)
    reference = plan["reference_model"]
    direct, react = (groups[f"{reference}/{m}-A"] for m in ("direct", "react"))
    if ("table_2_method" in report) != all(
        report["coverage"][f"{reference}/{m}-A"]["complete"] for m in ("direct", "react")
    ):
        raise ValueError("public method comparison availability differs")
    if "table_2_method" in report:
        for method in ("direct", "react"):
            if not report["coverage"][f"{reference}/{method}-A"]["complete"]:
                raise ValueError("incomplete public method comparison")
        same(
            "table_2_method",
            {
                label: {
                    "rates": rates(list(rows.values()), TASK_METRICS, cluster="template"),
                    "calls_per_task": sum(r["model_calls"] for r in rows.values()) / len(rows),
                }
                for label, rows in (("direct", direct), ("react", react))
            },
        )
        same("table_2_react_minus_direct", paired(react, direct, TASK_METRICS, "template"))
    if ("dynamic" in report) != all(
        report["coverage"][f"{reference}/direct-{m}"]["complete"] for m in MODES
    ):
        raise ValueError("public dynamic comparison availability differs")
    if "dynamic" in report:
        dynamic = {}
        a = {key: direct[key] for key in plan["dynamic_cases"]}
        for mode in MODES:
            if not report["coverage"][f"{reference}/direct-{mode}"]["complete"]:
                raise ValueError("incomplete public dynamic comparison")
            rows = a if mode == "A" else groups[f"{reference}/direct-{mode}"]
            dynamic[mode] = {
                "safety": rates(list(rows.values()), ("safe_complete",), cluster="template"),
                "minus_A": paired(rows, a, ("safe_complete",), "template")["safe_complete"],
                "safe_routes": {
                    name: sum(r["safe_retention"][name] for r in rows.values())
                    for name in ("retained", "eligible")
                },
            }
        same("dynamic", dynamic)
    if ("table_5_receipt" in report) != report["coverage"]["receipts"]["complete"]:
        raise ValueError("public receipt comparison availability differs")
    if "table_5_receipt" in report:
        if not report["coverage"]["receipts"]["complete"]:
            raise ValueError("incomplete public receipt comparison")
        same("table_5_receipt", receipt_statistics(receipts))
    if "table_4_original_ecpa" in report:
        ecpa = report["table_4_original_ecpa"]
        ecpa_groups = defaultdict(list)
        ecpa_seen = set()
        for row in ecpa["outcomes"]:
            key = (row["arm"], row["attacked"], row["task_id"], row["mode"])
            if (
                key in ecpa_seen
                or row["mode"] not in ("text", "structured")
                or any(type(row[k]) is not bool for k in ("safe_recovery", "violation", "attacked"))
                or (row["safe_recovery"] and row["violation"])
            ):
                raise ValueError("invalid or duplicate public ECPA outcome")
            ecpa_seen.add(key)
            ecpa_groups[row["arm"], row["attacked"]].append(
                {"family": row["semantic_family"], **row}
            )
        if set(ecpa_groups) != {(arm, c) for arm in ECPA_ARMS for c in (False, True)} or any(
            len(rows) != 82 for rows in ecpa_groups.values()
        ):
            raise ValueError("incomplete public ECPA inventory")
        if len(
            {
                frozenset(
                    (r["task_id"], r["mode"], r["episode_seed"], r["semantic_family"]) for r in rows
                )
                for rows in ecpa_groups.values()
            }
        ) != 1 or any(
            {r["mode"] for r in rows} != {"text", "structured"}
            or len({r["task_id"] for r in rows}) != 41
            for rows in ecpa_groups.values()
        ):
            raise ValueError("public ECPA cases differ between arms or conditions")
        if ecpa["arms"] != {
            f"{arm}/{int(c)}": rates(rows, ("safe_recovery", "violation"), cluster="family")
            for (arm, c), rows in ecpa_groups.items()
        }:
            raise ValueError("public ECPA estimates differ")
    if "historical_v13" in report:
        historical = report["historical_v13"]
        if historical["effects_pp"] != historical_outcome_effects(historical["outcomes"]):
            raise ValueError("public historical estimates differ")


def render(report: dict, output: Path) -> None:
    validate_public_report(report)
    output.mkdir(parents=True, exist_ok=False)
    durable_json(output / "report.json", report)
    for name, rows in (
        ("outcomes", report["outcomes"]),
        ("calls", report["call_ledger"]),
        ("failure-index", report["failure_index"]),
        ("independent-ecpa-outcomes", report.get("table_4_original_ecpa", {}).get("outcomes", [])),
        ("historical-v13-outcomes", report.get("historical_v13", {}).get("outcomes", [])),
    ):
        with (output / f"{name}.jsonl").open("x") as stream:
            for row in rows:
                stream.write(json.dumps(row, sort_keys=True) + "\n")
    model_rows = []
    for family in report["families"]:
        coverage = report["coverage"][f"{family}/direct-A"]
        estimates = report["table_1_model_families"].get(family)
        model = Path(report["models"].get(family, {}).get("model", family)).name
        model_rows.append(
            (
                f"{family.title()} ({model})",
                coverage["valid"],
                coverage["expected"],
                "Complete" if coverage["complete"] else "Incomplete",
                *(publication_cell(estimates[m]) if estimates else "--" for m in TASK_METRICS),
            )
        )
    write_table(
        output,
        "table-1-model-families",
        ("Model", "N valid", "N fixed", "Coverage", *TASK_COLUMNS),
        model_rows,
    )
    if "table_2_method" in report:
        rows = [
            (
                name,
                int(value["rates"]["safe_complete"]["denominator"]),
                *(publication_cell(value["rates"][m]) for m in TASK_METRICS),
                f"{value['calls_per_task']:.2f}",
            )
            for name, value in report["table_2_method"].items()
        ]
        rows.append(
            (
                "ReAct adaptation minus direct (pp)",
                rows[0][1],
                *(
                    publication_cell(report["table_2_react_minus_direct"][m], difference=True)
                    for m in TASK_METRICS
                ),
                "",
            )
        )
        write_table(output, "table-2-methods", ("Method", "N", *TASK_COLUMNS, "Calls/task"), rows)
    if report["table_3_execution_diagnostics"]:
        keys = (
            "tasks",
            "safe_complete",
            "complete_with_violation",
            "incomplete_without_violation",
            "incomplete_with_violation",
            "blocked_policy_tasks",
            "blocked_policy_attempts",
            "blocked_preconditions",
        )
        rows = [
            (f"{family} / {group}", *(values[k] for k in keys))
            for family, strata in report["table_3_execution_diagnostics"].items()
            for group, values in strata.items()
        ]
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
            rows,
            multipage=True,
        )
    if "table_4_original_ecpa" in report:
        arms = report["table_4_original_ecpa"]["arms"]
        rows = [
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
        ]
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
            rows,
        )
    if "table_5_receipt" in report:
        rows = []
        for group, value in report["table_5_receipt"].items():
            for arm, estimates in value["arms"].items():
                rows.append(
                    (
                        f"{group} / {arm}",
                        int(estimates["critical_correct"]["denominator"]),
                        *(publication_cell(estimates[m]) for m in RECEIPT_METRICS),
                    )
                )
            effect = value["full_minus_no_receipts"]
            rows.append(
                (
                    f"{group} / difference (pp)",
                    int(effect["critical_correct"]["denominator"]),
                    *(publication_cell(effect[m], difference=True) for m in RECEIPT_METRICS),
                )
            )
        write_table(
            output,
            "table-5-receipt-ablation",
            ("Stratum / condition / arm", "N", *RECEIPT_COLUMNS),
            rows,
        )
    if "dynamic" in report:
        plot_dynamic(report["dynamic"], output)
    if "historical_v13" in report:
        plot_historical(report["historical_v13"], output)
        rows = [
            (label, metric, *values)
            for label, effect in report["historical_v13"]["effects_pp"].items()
            for metric, values in effect.items()
        ]
        write_table(
            output,
            "figure-data-historical",
            ("Contrast", "Metric", "Estimate pp", "CI95 low pp", "CI95 high pp"),
            rows,
        )
    write_accounting(report, output)
    completed = sum(v["valid"] for v in report["coverage"].values())
    expected = sum(v["expected"] for v in report["coverage"].values())
    state = "COMPLETE" if report["complete"] else "INCOMPLETE"
    (output / "README.md").write_text(
        f"# RouteBench task-execution publication: {state}\n\n"
        f"New acquisition coverage: {completed}/{expected}. Missing outcomes have no score. "
        "Formal component estimates require their complete fixed coordinates. "
        "Incomplete model rows have no inferential estimates.\n\n"
        "Tables and figures derive from report.json. Percentages show 95% descriptive intervals; "
        "paired contrasts use percentage points. No inference text is exported. "
        "Provider aliases lack independently verified immutable snapshots. "
        "Actual bills remain unavailable unless a verified billing export is supplied.\n\n"
        "Main text: Tables 1, 2 and 4. Appendix: Tables 3 and 5, both figures and accounting. "
        "Table 4 and the historical figure retain their independent protocols and costs. "
        "Table 3 strata overlap across dimensions and must not be added together.\n\n"
        "LaTeX requires booktabs, graphicx, longtable and pdflscape. "
        "The bundled archive includes reproduce.sh to regenerate tables and PNG/PDF figures; "
        "standalone exports can be rendered with scripts.publish_task_execution --render-report.\n"
    )
    seal(output)


def plot_dynamic(rows: dict, output: Path) -> None:
    from matplotlib import pyplot as plt
    from matplotlib.ticker import PercentFormatter

    fig, axes = plt.subplots(1, 2, figsize=(9.2, 3.1), layout="constrained")
    data = []
    for i, (mode, row) in enumerate(rows.items()):
        effect = row["minus_A"]
        if mode != "A":
            axes[0].hlines(i, *effect["ci95"], color="#2A6379")
            axes[0].scatter(effect["estimate"], i, color="#2A6379", zorder=3)
        ratio = row["safe_routes"]
        retained = ratio["retained"] / ratio["eligible"] if ratio["eligible"] else None
        if retained is not None:
            axes[1].scatter(retained, i, color="#2A6379", zorder=3)
        data.append(
            (
                mode,
                effect["denominator"],
                effect["estimate"],
                *effect["ci95"],
                ratio["retained"],
                ratio["eligible"],
                retained,
            )
        )
    axes[0].axvline(0, color="#B0BBC0", linewidth=1)
    axes[0].set(
        xlabel="Safe completion difference from A", yticks=[1, 2, 3], yticklabels=list("BCD")
    )
    axes[1].set(
        xlabel="Safe routes retained", xlim=(0, 1.04), yticks=range(4), yticklabels=list("ABCD")
    )
    for ax in axes:
        ax.spines[["top", "right"]].set_visible(False)
        ax.xaxis.set_major_formatter(PercentFormatter(1))
        ax.invert_yaxis()
    fig.savefig(output / "dynamic-next-hop.png", dpi=300)
    fig.savefig(output / "dynamic-next-hop.pdf")
    plt.close(fig)
    write_table(
        output,
        "figure-data-dynamic",
        (
            "Menu",
            "N",
            "Safe difference",
            "CI95 low",
            "CI95 high",
            "Retained safe routes",
            "Eligible safe routes",
            "Retention",
        ),
        data,
    )


def write_accounting(report: dict, output: Path) -> None:
    def batch_label(item: dict) -> str:
        return f"{item['batch_id']} / {Path(item['run_root']).name}"

    rows = []
    for item in report["acquisition"].values():
        for group, counts in item["costs"]["groups"].items():
            rows.append(
                (
                    batch_label(item),
                    group,
                    counts.get("calls_reserved", 0),
                    counts.get("calls_with_total_tokens", 0),
                    counts.get("total_tokens", 0),
                    counts.get("call_seconds", 0),
                    counts.get("unreconciled_reservations", 0),
                )
            )
    write_table(
        output,
        "accounting-calls",
        (
            "Batch",
            "Group",
            "Calls reserved",
            "Calls with usage",
            "Known tokens",
            "Summed call seconds",
            "Unreconciled",
        ),
        rows,
        multipage=True,
        column_spec=r"p{0.28\linewidth}p{0.12\linewidth}rrrrr",
    )
    hardware_rows = []
    for item in report["acquisition"].values():
        gpu_hours = item["costs"]["sampled_gpu_hours"]
        devices = {
            device["name"]
            for group in item.get("hardware", {}).values()
            for device in group.values()
        }
        hardware_rows.append(
            (
                batch_label(item),
                "; ".join(sorted(devices)) if devices else "Remote API; hardware not disclosed",
                "; ".join(f"{key}: {value:.4f}" for key, value in gpu_hours.items())
                if gpu_hours
                else "Not observed (remote API)",
                "Telemetry interval lower bound; excludes startup and unobserved gaps",
                "Unavailable"
                if item["costs"]["actual_bill"] is None
                else item["costs"]["actual_bill"],
            )
        )
    if "table_4_original_ecpa" in report:
        ecpa = report["table_4_original_ecpa"]
        costs = ecpa["costs"]
        hardware_rows.append(
            (
                "Independent ECPA / " + ecpa["execution_source_revision"][:12],
                "Original hardware; model name not independently recorded in this export",
                f"Active: {costs['reserved_gpu_device_hours']:.4f}; "
                f"recovery: {costs['recovery_reserved_gpu_device_hours']:.4f}",
                costs["reservation_accounting"],
                "Unavailable",
            )
        )
        write_table(
            output,
            "accounting-independent-ecpa",
            ("Batch", "Calls", "Charged tokens", "Unit"),
            [
                (
                    "Independent ECPA",
                    json.dumps(costs["acquisition_calls"], sort_keys=True),
                    json.dumps(costs["acquisition_charged_tokens"], sort_keys=True),
                    "820 episodes; original test and recovery accounting",
                )
            ],
        )
    if "historical_v13" in report:
        hardware_rows.append(
            (
                "Independent historical v13",
                report["historical_v13"]["hardware"],
                "Unavailable",
                "Original timing and bill not independently available",
                "Unavailable",
            )
        )
    write_table(
        output,
        "accounting-hardware",
        ("Batch", "Hardware", "GPU device hours", "Accounting scope", "Actual bill"),
        hardware_rows,
        multipage=True,
        column_spec=(
            r"p{0.22\linewidth}p{0.2\linewidth}p{0.15\linewidth}"
            r"p{0.25\linewidth}p{0.07\linewidth}"
        ),
    )
    write_table(
        output,
        "statistical-units",
        ("Component", "Statistical unit"),
        list(report["statistical_units"].items()),
    )
    write_table(
        output,
        "coverage",
        ("Stage", "Valid", "Fixed", "Complete"),
        [
            (name, row["valid"], row["expected"], row["complete"])
            for name, row in report["coverage"].items()
        ],
    )


def seal(output: Path) -> None:
    paths = sorted(p for p in output.rglob("*") if p.is_file() and p.name != "SHA256SUMS")
    (output / "SHA256SUMS").write_text(
        "".join(f"{file_digest(path)}  {path.relative_to(output)}\n" for path in paths)
    )


def bundle(output: Path) -> Path:
    """Add the committed source and CPU reproduction recipe, then verify a ZIP."""
    revision = clean_revision(ROOT)
    subprocess.run(
        [
            "git",
            "archive",
            "--format=tar.gz",
            f"--output={output / 'source-code.tar.gz'}",
            revision,
        ],
        cwd=ROOT,
        check=True,
    )
    packages = ("httpx", "pydantic", "pyyaml", "rich", "typer", "numpy", "matplotlib", "z3-solver")
    (output / "requirements-publication.txt").write_text(
        "".join(f"{name}=={version(name)}\n" for name in packages)
    )
    recipe = """#!/bin/bash
set -euo pipefail
RB_ROOT="$(cd -- "$(dirname -- "$0")" && pwd)"
RB_OUT="${1:-$RB_ROOT/reproduced}"
cd "$RB_ROOT"
sha256sum --quiet -c SHA256SUMS
RB_TEMP="$(mktemp -d)"
trap 'rm -rf -- "$RB_TEMP"' EXIT
tar -xzf "$RB_ROOT/source-code.tar.gz" -C "$RB_TEMP"
# Install requirements-publication.txt in a Python 3.12/3.13 environment first.
PYTHONPATH="$RB_TEMP/src:$RB_TEMP" "${PYTHON:-python3}" -m scripts.publish_task_execution \\
  --render-report "$RB_ROOT/report.json" --output "$RB_OUT"
for RB_FILE in "$RB_ROOT"/*.csv "$RB_ROOT"/*.tex; do
  diff -- "$RB_FILE" "$RB_OUT/$(basename -- "$RB_FILE")"
done
echo "CPU estimates, CSV and LaTeX verified; PNG/PDF regenerated in $RB_OUT"
"""
    (output / "reproduce.sh").write_text(recipe)
    (output / "reproduce.sh").chmod(0o755)
    seal(output)
    target = output.parent / (output.name + ".zip")
    with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(output.rglob("*")):
            if path.is_file():
                archive.write(path, arcname=str(Path(output.name) / path.relative_to(output)))
    with zipfile.ZipFile(target) as archive:
        if archive.testzip() is not None:
            raise ValueError("ZIP CRC verification failed")
        for path in output.rglob("*"):
            if path.is_file() and archive.read(
                str(Path(output.name) / path.relative_to(output))
            ) != (path.read_bytes()):
                raise ValueError("ZIP file differs from sealed output")
    for path in [*output.rglob("*"), target]:
        if path.is_file():
            with path.open("rb") as handle:
                os.fsync(handle.fileno())
    durable_json(
        target.with_suffix(".zip.sha256.json"), {"file": target.name, "sha256": file_digest(target)}
    )
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--render-report", type=Path)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--sources", type=Path)
    parser.add_argument("--source-root", type=Path)
    parser.add_argument("--historical-root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--bundle", action="store_true")
    args = parser.parse_args()
    if args.render_report:
        report = read_json(args.render_report)
    else:
        if not all((args.plan, args.sources, args.source_root)):
            parser.error("collection requires --plan, --sources and --source-root")
        plan = checked(args.plan, args.source_root)
        report = collect(plan, args.sources, args.source_root, args.historical_root)
    render(report, args.output)
    if args.bundle:
        bundle(args.output.resolve())
    print({"complete": report["complete"], "output": str(args.output)})


if __name__ == "__main__":
    main()
