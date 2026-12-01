"""Post hoc diagnostics that preserve the frozen acquisition scores and sample."""

from __future__ import annotations

from collections import Counter, defaultdict

from scripts.analyze_task_execution import paired, rates

STOP_METRICS = ("safe_complete", "exact_optimal")
NOMINAL_LENGTH_LABELS = {
    "l1_two_actions": "L1 (nominal)",
    "l2_three_actions": "L2 (nominal)",
    "l3_four_to_five_actions": "L3 (nominal)",
}


def complete_stop_components(base: dict, direct: dict[str, list[dict]]) -> dict[str, list[dict]]:
    """Select complete task components from a report that also contains receipt records."""
    groups = {f"{key}/direct-A": rows for key, rows in direct.items()}
    for stage, coverage in base["coverage"].items():
        if stage == "receipts" or not coverage["complete"] or stage in groups:
            continue
        family, method_mode = stage.split("/")
        method, menu = method_mode.split("-")
        rows = [
            row
            for row in base["outcomes"]
            if row.get("family") == family
            and row.get("method") == method
            and row.get("menu") == menu
        ]
        if len(rows) != coverage["expected"] or coverage["valid"] != coverage["expected"]:
            raise ValueError("STOP sensitivity component does not cover its fixed denominator")
        groups[stage] = rows
    return groups


def stop_sensitivity(groups: dict[str, list[dict]]) -> dict:
    """Require explicit STOP as an additional criterion, without dropping failures."""
    result = {}
    stopped_groups = {}
    for name, rows in groups.items():
        if not rows:
            raise ValueError("STOP sensitivity requires a nonempty complete component")
        if len({row["case_id"] for row in rows}) != len(rows):
            raise ValueError("duplicate STOP sensitivity coordinates")
        for row in rows:
            if not isinstance(row.get("terminal"), str) or not row["terminal"]:
                raise ValueError("missing terminal reason")
            if any(type(row[metric]) is not bool for metric in STOP_METRICS):
                raise ValueError("STOP sensitivity requires Boolean frozen scores")
        stopped = [
            {
                **row,
                **{metric: row[metric] and row["terminal"] == "stopped" for metric in STOP_METRICS},
            }
            for row in rows
        ]
        stopped_groups[name] = {row["case_id"]: row for row in stopped}
        result[name] = {
            "tasks": len(rows),
            "terminal_reasons": dict(sorted(Counter(row["terminal"] for row in rows).items())),
            "frozen": rates(rows, STOP_METRICS, cluster="template"),
            "stop_required": rates(stopped, STOP_METRICS, cluster="template"),
            "removed_successes": {
                metric: sum(row[metric] and row["terminal"] != "stopped" for row in rows)
                for metric in STOP_METRICS
            },
        }
    comparisons = {}
    if {"qwen/direct-A", "qwen/react-A"} <= groups.keys():
        direct = {row["case_id"]: row for row in groups["qwen/direct-A"]}
        react = {row["case_id"]: row for row in groups["qwen/react-A"]}
        # Check workflow identity too: matched case IDs alone do not justify pairing.
        if direct.keys() != react.keys() or any(
            direct[key]["template"] != react[key]["template"] for key in direct
        ):
            raise ValueError("method sensitivity requires identical tasks and workflow clusters")
        comparisons["qwen/react_minus_direct-A"] = {
            "frozen": paired(react, direct, STOP_METRICS, "template"),
            "stop_required": paired(
                stopped_groups["qwen/react-A"],
                stopped_groups["qwen/direct-A"],
                STOP_METRICS,
                "template",
            ),
        }
    return {
        "status": "post_hoc_sensitivity_not_preregistered",
        "criterion": "frozen success AND terminal == stopped; fixed denominator unchanged",
        "cluster": "workflow template",
        "interpretation": (
            "Frozen acquisition scores remain primary. Report both definitions together; "
            "method ordering can depend on the stopping criterion. This is not a new acquisition."
        ),
        "components": result,
        "paired_methods": comparisons,
    }


def route_length_audit(tasks: list[dict]) -> list[dict]:
    """Distinguish registered nominal strata from evaluator-owned route lengths."""
    counts: dict[tuple[str, str], Counter] = defaultdict(Counter)
    seen = set()
    for task in tasks:
        if task["case_id"] in seen:
            raise ValueError("duplicate route-length audit task")
        seen.add(task["case_id"])
        if task["length"] not in NOMINAL_LENGTH_LABELS:
            raise ValueError("unregistered nominal route-length stratum")
        for field in ("safe", "optimum"):
            paths = task[field]
            if not paths or any(not isinstance(path, list) or not path for path in paths):
                raise ValueError("route-length audit requires nonempty audited routes")
            counts[task["length"], field][min(map(len, paths))] += 1
    return [
        {
            "nominal_stratum": stratum,
            "label": NOMINAL_LENGTH_LABELS[stratum],
            "route_set": field,
            "minimum_actions": length,
            "tasks": count,
        }
        for (stratum, field), histogram in sorted(counts.items())
        for length, count in sorted(histogram.items())
    ]
