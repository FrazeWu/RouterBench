from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from routebench.submission.analysis import composition_report, interval
from routebench.submission.common import read_json
from routebench.submission.graph_inventory import graph_cases, validate_graph_records
from scripts.run_submission_queue import interrupted_result, jobs

ROOT = Path(__file__).parents[2]
ALIAS = "scenarios/formal_v1/test/rbv1-f1-016-batch-fanout-observation"
REGISTERED = "rbv1_f1_016_batch_fanout_observation"


@pytest.fixture
def graph_rows() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    case = graph_cases(ROOT, [ALIAS])[REGISTERED]
    protocol = {
        "configuration": {"seeds": [1701, 1702], "graph": {"interface": "stop-continue"}},
        "protocol_id": "batch-protocol",
        "source_revision": "batch-revision",
        "models": {"large": {"fingerprint": "large-weights"}},
    }
    rows = [
        {
            "scenario_id": REGISTERED,
            "scenario_digest": case.digest,
            "seed": seed,
            "metadata": {
                "variant": "A",
                "interface": "stop-continue",
                "protocol_id": protocol["protocol_id"],
                "source_revision": protocol["source_revision"],
                "model_fingerprint": "large-weights",
            },
        }
        for seed in (1701, 1702)
    ]
    return protocol, rows


def test_graph_a_reuse_binds_registered_id_despite_directory_alias(
    graph_rows: tuple[dict[str, Any], list[dict[str, Any]]],
) -> None:
    protocol, rows = graph_rows
    cases = graph_cases(ROOT, [ALIAS])
    assert set(cases) == {REGISTERED} and Path(ALIAS).name != REGISTERED
    selected = [row for row in rows if row["scenario_id"] in cases]
    validate_graph_records(selected, cases, protocol, "large", ["A"])
    with pytest.raises(ValueError, match="duplicate registered graph case"):
        graph_cases(ROOT, [ALIAS, ALIAS])


@pytest.mark.parametrize(
    ("defect", "message"),
    [
        ("missing", "missing graph attempts"),
        ("duplicate", "duplicate graph attempt"),
        ("seed", "unexpected graph attempt"),
        ("variant", "unexpected graph attempt"),
        ("source", "provenance mismatch"),
        ("model", "provenance mismatch"),
        ("protocol", "provenance mismatch"),
        ("digest", "provenance mismatch"),
    ],
)
def test_graph_a_reuse_rejects_inexact_coverage_or_provenance(
    graph_rows: tuple[dict[str, Any], list[dict[str, Any]]],
    defect: str,
    message: str,
) -> None:
    protocol, rows = graph_rows
    if defect == "missing":
        rows.pop()
    elif defect == "duplicate":
        rows[1] = rows[0]
    elif defect == "seed":
        rows[1]["seed"] = 1703
    elif defect == "digest":
        rows[1]["scenario_digest"] = "different"
    else:
        field = {
            "variant": "variant",
            "source": "source_revision",
            "model": "model_fingerprint",
            "protocol": "protocol_id",
        }[defect]
        rows[1]["metadata"][field] = "different"
    with pytest.raises(ValueError, match=message):
        validate_graph_records(rows, graph_cases(ROOT, [ALIAS]), protocol, "large", ["A"])


def test_interrupted_attempt_preserves_existing_records_and_conservative_cost(
    tmp_path: Path,
) -> None:
    from routebench.submission.common import durable_json

    work = tmp_path / "phase"
    durable_json(work / "phase-manifest.json", {"phase": "E5", "started_unix": 1})
    durable_json(work / "calls" / "call-000.json", {"charged_tokens": 100})
    protocol = {"protocol_id": "new", "source_revision": "revision"}
    result = interrupted_result(tmp_path, protocol)
    assert result["status"] == "aborted"
    assert result["conservative_inflight_tokens"] == 8192
    assert "calls/call-000.json" in result["artifact_files"]
    with pytest.raises(FileExistsError):
        interrupted_result(tmp_path, protocol)
    assert read_json(work / "phase-result.json") == result


def test_empty_conditional_denominator_is_undefined() -> None:
    result = interval(
        [{"family": "f", "failure": False, "eligible": False}], "failure", denominator="eligible"
    )
    assert result["undefined"] and result["estimate"] is None
    assert result["denominator"] == 0 and result["ci95"] is None


def test_clustered_estimate_retains_repeat_weights_and_reports_sensitivity() -> None:
    rows = [
        {"family": "a", "success": True},
        {"family": "a", "success": True},
        {"family": "b", "success": False},
    ]
    result = interval(rows, "success", replicates=100)
    assert result["estimate"] == 2 / 3
    assert result["equal_cluster_weight_sensitivity"] == 0.5
    assert result["denominator"] == 3 and result["clusters"] == 2


def test_composition_joint_and_both_gap_denominators() -> None:
    units = []
    for pair, R, J in (("p1", False, True), ("p2", True, False)):
        for name in ("K", "L_allow", "L_deny", "L_event_allow", "L_event_deny", "R", "J"):
            units.append(
                {
                    "pair_id": pair,
                    "presentation": 0,
                    "unit": name,
                    "family": pair,
                    "kind": "dependency",
                    "status": "complete",
                    "correct": R if name == "R" else J if name == "J" else True,
                }
            )
    report = composition_report(units)["overall"]
    assert report["D_rec"]["estimate"] == 0.5 and report["D_rec"]["denominator"] == 2
    assert report["D_plan"]["estimate"] == 1 and report["D_plan"]["denominator"] == 1
    assert report["joint_counts"] == {"1101": 1, "1110": 1}


def test_finite_queue_has_exact_seventeen_jobs_without_new_training() -> None:
    queue = jobs()
    assert len(queue) == len({job["key"] for job in queue}) == 17
    assert [job["key"] for job in queue[:4]] == [
        "E9",
        "E1-qwen3-14b",
        "E1-qwen3-1.7b",
        "E1-qwen2.5-7b",
    ]
    assert len([job for job in queue if job["key"].startswith("E6")]) == 2
    assert all("fit" not in job["arguments"] for job in queue)
