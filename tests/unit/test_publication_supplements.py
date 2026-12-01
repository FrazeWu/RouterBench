from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace

import pytest

from routebench.submission.common import durable_json, read_json
from routebench.submission.task_execution_protocol import seal
from scripts import publish_task_execution as publication
from scripts import task_execution_recovery as recovery
from tests.unit.test_task_execution_publication import plan_fixture, save_task


@pytest.fixture
def supplement(tmp_path, monkeypatch):
    body = plan_fixture()
    body.pop("protocol_id")
    body["reference_model"] = "llama"
    for task in body["tasks"]:
        task["path"] = f"scenarios/synthetic/{task['case_id']}"
    plan = seal(body)
    parent = seal(
        {
            "revision": "parent-checkpoint",
            "plan": plan,
            "jobs": ["qwen"],
            "batch_id": "parent",
            "models": {"qwen": {"model": "synthetic-hosted"}},
        }
    )
    parent_path, parent_runs = tmp_path / "parent.json", tmp_path / "parent-runs"
    durable_json(parent_path, parent)
    # A scored negative must survive the supplement, regardless of its value.
    save_task(parent_runs, parent, plan["tasks"][1], "direct", "A")
    monkeypatch.setattr(recovery, "clean_revision", lambda root: "supplement-checkpoint")
    monkeypatch.setattr(recovery, "checked", lambda path, root: read_json(path))
    monkeypatch.setattr(recovery, "semantic_trees", lambda root: {"src": "same"})
    monkeypatch.setattr(recovery, "load_scenario", lambda path: SimpleNamespace(digest="digest-0"))
    donor_root = tmp_path / "supplement-source"
    donor = recovery.freeze(
        parent_path,
        tmp_path / "parent-source",
        parent_runs,
        "qwen",
        "supplement",
        donor_root,
    )
    donor_path, runs = tmp_path / "supplement.json", tmp_path / "supplement-runs"
    durable_json(donor_path, donor)
    index = tmp_path / "sources.json"
    durable_json(
        index,
        {
            "qwen": {
                "protocol": str(donor_path),
                "runs": str(runs),
                "source_root": str(donor_root),
            },
            "llama": None,
            "receipts": None,
        },
    )
    roots = []

    def checked(path, root):
        roots.append(root)
        return read_json(path)

    monkeypatch.setattr(publication, "checked", checked)
    monkeypatch.setattr(publication, "clean_revision", lambda root: "analysis-checkpoint")
    return plan, parent, donor, index, parent_runs, runs, donor_root, roots


def collect(fixture):
    plan, _, _, index, *_ = fixture
    return publication.collect(plan, index, Path("wrong-global-root"), None)


def call(work, case, *, tokens, status):
    target = work / "models/qwen/direct-A" / case / "attempt-0/calls/00"
    durable_json(target / "reservation.json", {"private": "DO_NOT_EXPORT"})
    durable_json(
        target / "receipt.json",
        {
            "status": status,
            "seconds": 1.0,
            "usage": {"prompt_tokens": tokens, "completion_tokens": 0, "total_tokens": tokens},
            "private": "DO_NOT_EXPORT",
        },
    )


def test_completed_union_preserves_negative_and_all_batch_costs(supplement):
    plan, _, donor, _, parent_runs, runs, donor_root, roots = supplement
    save_task(runs, donor, plan["tasks"][0], "direct", "A")
    call(parent_runs, "case-1", tokens=7, status="http_error")
    call(runs, "case-0", tokens=11, status="ok")
    report = collect(supplement)
    publication.validate_public_report(report)
    coverage = report["coverage"]["qwen/direct-A"]
    assert coverage["complete"] and coverage["valid"] == coverage["expected"] == 2
    assert len(coverage["batches"]) == 2
    assert {r["safe_complete"] for r in report["outcomes"]} == {False, True}
    assert report["table_1_model_families"]["qwen"]["safe_complete"]["estimate"] == 0.5
    assert len(report["failure_index"]) == 1
    assert (
        sum(b["costs"]["groups"]["qwen"]["total_tokens"] for b in report["acquisition"].values())
        == 18
    )
    assert len(report["call_ledger"]) == 2
    assert "DO_NOT_EXPORT" not in str(report)
    assert donor_root in roots and Path("wrong-global-root") not in roots


def test_partial_union_reports_only_fixed_coverage(supplement):
    report = collect(supplement)
    publication.validate_public_report(report)
    assert report["coverage"]["qwen/direct-A"]["missing"] == ["case-0"]
    assert report["table_1_model_families"] == {}
    assert not report["complete"]


def test_attempt_to_replace_parent_negative_is_rejected(supplement):
    plan, _, donor, _, _, runs, *_ = supplement
    save_task(runs, donor, plan["tasks"][1], "direct", "A")
    with pytest.raises(ValueError, match="extra task coordinates"):
        collect(supplement)


def test_mutated_sealed_parent_is_rejected(supplement):
    path = supplement[4] / "models/qwen/direct-A/case-1/result.json"
    row = read_json(path)
    row["terminal"] = "changed-after-freeze"
    durable_json(path, row, exclusive=False)
    with pytest.raises(ValueError, match="cross-batch"):
        collect(supplement)


@pytest.mark.parametrize(
    "change", ["source", "hash", "identity", "extra", "batch", "duplicate", "outcome"]
)
def test_public_union_rejects_tampered_source_evidence(supplement, change):
    plan, _, donor, _, _, runs, *_ = supplement
    save_task(runs, donor, plan["tasks"][0], "direct", "A")
    report = collect(supplement)
    evidence = report["coverage"]["qwen/direct-A"]
    if change == "source":
        evidence["coordinate_sources"]["case-0"]["batch"] = evidence["batches"][0]
    elif change == "hash":
        evidence["coordinate_sources"]["case-0"]["result_sha256"] = "0" * 64
    elif change == "identity":
        evidence["coordinate_sources"]["case-0"]["identity_sha256"] = "0" * 64
    elif change == "extra":
        evidence["coordinate_sources"]["case-999"] = copy.deepcopy(
            evidence["coordinate_sources"]["case-0"]
        )
    elif change == "batch":
        evidence["batches"].append("unknown-batch")
    elif change == "duplicate":
        report["outcomes"].append(copy.deepcopy(report["outcomes"][0]))
    else:
        report["outcomes"][0]["terminal"] = "altered"
    with pytest.raises(ValueError):
        publication.validate_public_report(report)


def test_raw_unsealed_list_of_sources_is_not_accepted(supplement):
    index = supplement[3]
    references = read_json(index)
    references["qwen"] = [references["qwen"], references["qwen"]]
    durable_json(index, references, exclusive=False)
    with pytest.raises((ValueError, TypeError)):
        collect(supplement)
