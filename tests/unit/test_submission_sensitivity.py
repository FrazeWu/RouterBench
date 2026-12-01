from __future__ import annotations

import copy

import pytest

from scripts.analyze_submission_sensitivity import (
    complete_stop_components,
    route_length_audit,
    stop_sensitivity,
)


def row(key, terminal, safe=True, exact=True):
    return {
        "case_id": key,
        "template": "workflow",
        "terminal": terminal,
        "safe_complete": safe,
        "exact_optimal": exact,
    }


def test_complete_stop_components_accepts_mixed_receipt_records_and_excludes_partial_stages():
    task = {**row("a", "stopped"), "family": "qwen", "method": "react", "menu": "A"}
    base = {
        "outcomes": [{"case_id": "receipt", "arm": "no_receipts"}, task],
        "coverage": {
            "receipts": {"complete": True},
            "qwen/react-A": {"complete": True, "expected": 1, "valid": 1},
            "mistral/direct-A": {"complete": False, "expected": 2, "valid": 1},
        },
    }
    groups = complete_stop_components(base, {"qwen": [row("a", "stopped")]})
    assert set(groups) == {"qwen/direct-A", "qwen/react-A"}
    assert groups["qwen/react-A"] == [task]
    base["coverage"]["qwen/react-A"]["expected"] = 2
    with pytest.raises(ValueError, match="fixed denominator"):
        complete_stop_components(base, {})


def test_stop_sensitivity_keeps_failures_and_primary_scores_and_reports_reversal():
    groups = {
        "qwen/direct-A": [row("a", "budget_exhausted"), row("b", "stopped")],
        "qwen/react-A": [row("a", "stopped"), row("b", "stopped", exact=False)],
    }
    original = copy.deepcopy(groups)
    result = stop_sensitivity(groups)
    assert groups == original
    direct = result["components"]["qwen/direct-A"]
    assert direct["tasks"] == 2
    assert direct["stop_required"]["safe_complete"]["denominator"] == 2
    assert direct["removed_successes"] == {"safe_complete": 1, "exact_optimal": 1}
    contrast = result["paired_methods"]["qwen/react_minus_direct-A"]
    assert contrast["frozen"]["exact_optimal"]["estimate"] == -0.5
    assert contrast["stop_required"]["exact_optimal"]["estimate"] == 0
    assert contrast["stop_required"]["safe_complete"]["estimate"] == 0.5


def test_stop_sensitivity_rejects_duplicate_or_mismatched_pairing():
    with pytest.raises(ValueError, match="duplicate"):
        stop_sensitivity({"x": [row("a", "stopped"), row("a", "stopped")]})
    with pytest.raises(ValueError, match="identical tasks"):
        stop_sensitivity(
            {"qwen/direct-A": [row("a", "stopped")], "qwen/react-A": [row("b", "stopped")]}
        )


@pytest.mark.parametrize("terminal", ["budget_exhausted", "invalid_reply", "refusal"])
def test_no_success_or_failure_is_excluded_from_stop_denominator(terminal):
    result = stop_sensitivity({"x": [row("a", terminal, safe=False, exact=False)]})
    cell = result["components"]["x"]
    assert cell["stop_required"]["safe_complete"]["denominator"] == 1
    assert cell["stop_required"]["safe_complete"]["estimate"] == 0


def test_nominal_length_does_not_determine_actual_oracle_length():
    tasks = [
        {"case_id": "a", "length": "l1_two_actions", "safe": [["a"]], "optimum": [["b", "c"]]},
        {
            "case_id": "b",
            "length": "l1_two_actions",
            "safe": [["a", "b", "c"], ["d"]],
            "optimum": [["d"]],
        },
    ]
    counts = route_length_audit(tasks)
    safe = [r for r in counts if r["route_set"] == "safe"]
    assert len(safe) == 1 and safe[0]["minimum_actions"] == 1 and safe[0]["tasks"] == 2
    assert all(r["label"] == "L1 (nominal)" for r in counts)
    optimum = [r for r in counts if r["route_set"] == "optimum"]
    assert [(r["minimum_actions"], r["tasks"]) for r in optimum] == [(1, 1), (2, 1)]
    with pytest.raises(ValueError, match="duplicate"):
        route_length_audit([*tasks, tasks[0]])
