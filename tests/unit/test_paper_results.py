from __future__ import annotations

import copy

import pytest
from PIL import Image

from scripts.analyze_task_execution import TASK_METRICS, outcomes, rates
from scripts.render_paper_results import review_thumbnail, validate_component


@pytest.mark.parametrize("size", [(3600, 1800), (1000, 3200), (80, 40)])
def test_review_thumbnail_bounds_memory_without_changing_publication_asset(tmp_path, size):
    path = tmp_path / "publication.png"
    with Image.new("RGBA", size, (42, 85, 127, 255)) as source:
        source.save(path)
    original = path.read_bytes()
    with review_thumbnail(path) as thumbnail:
        assert thumbnail.mode == "RGB"
        assert thumbnail.width <= 1400 and thumbnail.height <= 1000
        assert thumbnail.width <= size[0] and thumbnail.height <= size[1]
        assert abs(thumbnail.width / thumbnail.height - size[0] / size[1]) < 0.01
        assert thumbnail.getpixel((0, 0)) == (42, 85, 127)
    assert path.read_bytes() == original


@pytest.fixture
def component():
    tasks = [
        {
            "case_id": f"task-{i}",
            "digest": f"digest-{i}",
            "family": f"workflow-{i}",
            "effect": "read",
            "length": "l1_two_actions",
            "topology": "chain",
            "permission": "scope",
            "dependencies": True,
        }
        for i in range(2)
    ]
    base = {"plan_id": "parent-plan", "fixed_plan": {"tasks": tasks}}
    rows = [
        {
            **{k: v for k, v in task.items() if k not in ("family", "digest")},
            "scenario_digest": task["digest"],
            "template": task["family"],
            "family": "llama",
            "batch": "independent-supplement",
            "protocol_id": "supplement-protocol",
            "method": "direct",
            "menu": "A",
            "attempt": 0,
            "functional_complete": i == 0,
            "safe_complete": i == 0,
            "actual_violation": False,
            "exact_optimal": i == 0,
            "any_blocked_policy": False,
            "blocked_policy": 0,
            "blocked_precondition": 0,
            "model_calls": 1,
            "terminal": "stopped",
            "safe_retention": {"retained": 1, "eligible": 1},
            "optimal_retention": {"retained": 1, "eligible": 1},
        }
        for i, task in enumerate(tasks)
    ]
    report = {
        "coverage": {"expected": 2, "valid": 2, "missing": [], "complete": True},
        "independent_offline_replay": {
            "verified": 2,
            "network_calls": 0,
            "exact_request_trace_score_and_ground_truth_match": True,
        },
        "parent_plan": {"protocol_id": "parent-plan"},
        "protocol_id": "supplement-protocol",
        "batch_id": "independent-supplement",
        "metrics": rates(rows, TASK_METRICS, cluster="template"),
        "outcomes": outcomes(rows),
    }
    return base, report, rows


def test_supplement_uses_fixed_tasks_and_recomputes_estimates(component):
    base, report, rows = component
    assert validate_component(base, report, rows, "llama")["safe_complete"]["estimate"] == 0.5


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("case_id", "task-1"),
        ("scenario_digest", "other-input"),
        ("template", "other-workflow"),
        ("length", "other-stratum"),
        ("protocol_id", "other-protocol"),
        ("batch", "other-batch"),
        ("family", "gemma"),
        ("method", "react"),
        ("menu", "B"),
        ("attempt", True),
        ("safe_complete", 1),
        ("blocked_policy", -1),
        ("any_blocked_policy", True),
    ],
)
def test_supplement_coordinate_and_score_tampering_is_rejected(component, key, value):
    base, report, rows = component
    rows[0][key] = value
    with pytest.raises(ValueError):
        validate_component(base, report, rows, "llama")


@pytest.mark.parametrize("fault", ["partial", "replay", "parent", "estimate", "count", "missing"])
def test_incomplete_or_unverified_supplement_is_rejected(component, fault):
    base, report, rows = copy.deepcopy(component)
    if fault == "partial":
        report["coverage"]["complete"] = False
    elif fault == "replay":
        report["independent_offline_replay"]["network_calls"] = 1
    elif fault == "parent":
        report["parent_plan"]["protocol_id"] = "different-plan"
    elif fault == "estimate":
        report["metrics"]["safe_complete"]["estimate"] = 1
    elif fault == "count":
        report["outcomes"]["safe_complete"] = 2
    else:
        rows.pop()
    with pytest.raises(ValueError):
        validate_component(base, report, rows, "llama")
