from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace

import pytest

from routebench.submission.common import durable_json, read_json
from routebench.submission.task_execution_protocol import seal
from scripts import task_execution_recovery as recovery
from tests.unit.test_task_execution_publication import plan_fixture, save_task


@pytest.fixture
def parent(tmp_path, monkeypatch):
    plan = plan_fixture()
    # Use qwen as a synthetic hosted family, distinct from the reference family.
    plan["reference_model"] = "llama"
    plan["tasks"].append({**plan["tasks"][1], "case_id": "case-2"})
    for task in plan["tasks"]:
        task["path"] = f"scenarios/synthetic/{task['case_id']}"
    protocol = seal(
        {
            "revision": "parent-checkpoint",
            "plan": plan,
            "jobs": ["qwen"],
            "models": {"qwen": {"model": "synthetic-model", "stream": True}},
        }
    )
    path = tmp_path / "parent.json"
    durable_json(path, protocol)
    runs = tmp_path / "runs"
    for task in plan["tasks"][:2]:
        save_task(runs, protocol, task, "direct", "A")
    monkeypatch.setattr(recovery, "clean_revision", lambda root: "new-checkpoint")
    monkeypatch.setattr(recovery, "checked", lambda path, root: read_json(path))
    monkeypatch.setattr(recovery, "semantic_trees", lambda root: {"src": "same-tree"})
    monkeypatch.setattr(recovery, "load_scenario", lambda path: SimpleNamespace(digest="digest-1"))
    return path, tmp_path / "parent-source", runs, protocol


def freeze(parent, tmp_path):
    path, root, runs, _ = parent
    return recovery.freeze(path, root, runs, "qwen", "synthetic-supplement", tmp_path)


def test_only_missing_coordinates_are_frozen_and_negative_outcomes_are_retained(parent, tmp_path):
    protocol = freeze(parent, tmp_path)
    assert protocol["revision"] == "new-checkpoint"
    assert protocol["plan"] == parent[3]["plan"]
    assert protocol["models"] == parent[3]["models"]
    assert protocol["supplement"]["case_ids"] == ["case-2"]
    sources = protocol["supplement"]["coordinate_sources"]
    assert sources["case-0"]["source"] == sources["case-1"]["source"] == "parent"
    assert sources["case-2"] == {"source": "this_batch"}
    assert [r["case_id"] for r in recovery.selected_tasks(protocol, "qwen")] == ["case-2"]
    recovery.validate_supplement(protocol, tmp_path)


@pytest.mark.parametrize("change", ["repeat_valid", "duplicate", "outside", "binding", "jobs"])
def test_forged_selection_or_binding_is_rejected(parent, tmp_path, change):
    protocol = copy.deepcopy(freeze(parent, tmp_path))
    if change == "repeat_valid":
        protocol["supplement"]["case_ids"].append("case-0")
    elif change == "duplicate":
        protocol["supplement"]["case_ids"].append("case-2")
    elif change == "outside":
        protocol["supplement"]["case_ids"] = ["case-999"]
    elif change == "binding":
        protocol["models"]["qwen"]["stream"] = False
    else:
        protocol["jobs"].append("llama")
    with pytest.raises(ValueError):
        recovery.validate_supplement(protocol, tmp_path)


def test_mutated_parent_result_cannot_be_reused(parent, tmp_path):
    protocol = freeze(parent, tmp_path)
    result = parent[2] / "models/qwen/direct-A/case-0/result.json"
    row = read_json(result)
    row["terminal"] = "altered-after-freeze"
    durable_json(result, row, exclusive=False)
    with pytest.raises(ValueError, match="cross-batch"):
        recovery.validate_supplement(protocol, tmp_path)


def test_new_parent_result_invalidates_already_frozen_missing_queue(parent, tmp_path):
    protocol = freeze(parent, tmp_path)
    save_task(parent[2], parent[3], parent[3]["plan"]["tasks"][2], "direct", "A")
    with pytest.raises(ValueError, match="exactly"):
        recovery.validate_supplement(protocol, tmp_path)


def test_semantic_changes_between_checkpoints_are_rejected(parent, tmp_path, monkeypatch):
    protocol = freeze(parent, tmp_path)
    monkeypatch.setattr(
        recovery, "semantic_trees", lambda root: {"src": "changed" if root == tmp_path else "same"}
    )
    with pytest.raises(ValueError, match="executor"):
        recovery.validate_supplement(protocol, tmp_path)


def test_ordinary_protocol_keeps_full_task_matrix(parent):
    assert recovery.selected_tasks(parent[3], "qwen") == parent[3]["plan"]["tasks"]


def test_empty_missing_queue_cannot_be_frozen(parent, tmp_path):
    save_task(parent[2], parent[3], parent[3]["plan"]["tasks"][2], "direct", "A")
    with pytest.raises(ValueError, match="empty"):
        freeze(parent, tmp_path)


@pytest.fixture
def chained(parent, tmp_path):
    path, root, runs, protocol = parent
    protocol = copy.deepcopy(protocol)
    protocol.pop("protocol_id")
    protocol["plan"]["tasks"].append(
        {**protocol["plan"]["tasks"][2], "case_id": "case-3"}
    )
    protocol = seal(protocol)
    durable_json(path, protocol, exclusive=False)
    # Re-seal the synthetic parent results under the expanded inventory identity.
    for task in protocol["plan"]["tasks"][:2]:
        target = runs / "models/qwen/direct-A" / task["case_id"]
        for evidence in (target / "result.json", target / "attempt-0/identity.json"):
            row = read_json(evidence)
            row["protocol_id"] = protocol["protocol_id"]
            durable_json(evidence, row, exclusive=False)
    prior_root, prior_runs = tmp_path / "prior-source", tmp_path / "prior-runs"
    prior = recovery.freeze(path, root, runs, "qwen", "first-supplement", prior_root)
    prior_path = tmp_path / "prior.json"
    durable_json(prior_path, prior)
    save_task(prior_runs, prior, protocol["plan"]["tasks"][2], "direct", "A")
    descriptor = {
        "protocol_path": str(prior_path), "source_root": str(prior_root),
        "runs": str(prior_runs),
    }
    result = recovery.freeze(
        path, root, runs, "qwen", "second-supplement", tmp_path, priors=[descriptor]
    )
    return result, prior, descriptor, protocol


def test_chained_queue_preserves_parent_and_prior_valid_outcomes(chained, tmp_path):
    protocol, _, _, _ = chained
    supplement = protocol["supplement"]
    assert supplement["kind"] == recovery.CHAIN_KIND
    assert supplement["case_ids"] == ["case-3"]
    assert supplement["coordinate_sources"]["case-2"]["source"] == "prior-0"
    assert supplement["coordinate_sources"]["case-0"]["source"] == "parent"
    recovery.validate_supplement(protocol, tmp_path)


@pytest.mark.parametrize("change", ["result", "identity", "protocol", "new_result", "rerun_valid"])
def test_chained_source_tamper_or_new_result_invalidates_queue(chained, tmp_path, change):
    protocol, prior, descriptor, parent = chained
    runs = Path(descriptor["runs"])
    target = runs / "models/qwen/direct-A/case-2"
    if change == "result":
        path = target / "result.json"
        row = read_json(path)
        row["terminal"] = "altered"
        durable_json(path, row, exclusive=False)
    elif change == "identity":
        path = target / "attempt-0/identity.json"
        row = read_json(path)
        row["case_id"] = "case-999"
        durable_json(path, row, exclusive=False)
    elif change == "protocol":
        path = Path(descriptor["protocol_path"])
        row = read_json(path)
        row["batch_id"] = "altered"
        durable_json(path, row, exclusive=False)
    elif change == "new_result":
        save_task(runs, prior, parent["plan"]["tasks"][3], "direct", "A")
    else:
        protocol["supplement"]["case_ids"].append("case-2")
    with pytest.raises(ValueError):
        recovery.validate_supplement(protocol, tmp_path)


def test_duplicate_prior_sources_are_rejected(chained, tmp_path):
    protocol, _, _, _ = chained
    protocol["supplement"]["priors"] *= 2
    with pytest.raises(ValueError, match="identity"):
        recovery.validate_supplement(protocol, tmp_path)
