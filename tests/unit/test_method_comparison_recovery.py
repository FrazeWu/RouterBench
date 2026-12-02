"""Missing-only selection must retain negatives and reject provenance drift."""

from __future__ import annotations

import asyncio
import copy
import json

import pytest
import yaml

from routebench.defense.lora import file_digest
from routebench.submission.common import durable_json, read_json
from routebench.submission.method_comparison import METHODS
from routebench.submission.task_execution_protocol import seal
from scripts import method_comparison_recovery as recovery


@pytest.fixture
def donor(tmp_path, monkeypatch):
    tasks = [{"case_id": f"case-{i}", "digest": f"digest-{i}"} for i in range(3)]
    model = {"model": "synthetic-original", "stream": True}
    parent = seal({
        "revision": "donor-checkpoint", "batch_id": "donor", "models": {"gpt": model},
        "tasks": tasks, "methods": list(METHODS), "menu": "A", "model_call_limit": 48,
        "queue": [{"family": "gpt", "method": m, "case_id": t["case_id"]}
                  for m in METHODS for t in tasks],
    })
    path, root, runs = tmp_path / "parent.json", tmp_path / "source", tmp_path / "runs"
    durable_json(path, parent)
    for c in parent["queue"]:
        if c["case_id"] == "case-2" and c["method"] in ("react", "tot_bfs"):
            continue
        identity = {"protocol_id": parent["protocol_id"], **c, "menu": "A",
                    "scenario_digest": tasks[int(c["case_id"][-1])]["digest"]}
        target = runs / "models/gpt" / c["method"] / c["case_id"]
        durable_json(target / "attempt-0/identity.json", identity)
        # Deliberately negative: scored failures must never be selected for rerun.
        durable_json(target / "result.json", {**identity, "attempt": 0,
                     "terminal": "refusal", "safe_complete_stop": False})
    monkeypatch.setattr(recovery, "clean_revision", lambda root: "new-checkpoint")
    monkeypatch.setattr(recovery, "checked", lambda path, root: read_json(path))
    monkeypatch.setattr(recovery, "verify_protocol", lambda protocol, runs: None)
    monkeypatch.setattr(recovery, "verify_finished_run", lambda protocol, runs: {"seal": "same"})
    monkeypatch.setattr(recovery, "semantic_trees", lambda root: {"src": "same"})
    bindings = tmp_path / "bindings.yaml"
    bindings.write_text(yaml.safe_dump({"models": {"gpt": model}}))
    preflight = tmp_path / "preflight"
    for method in METHODS:
        durable_json(preflight / "gpt" / method / "summary.json", {
            "status": "pass", "revision": "new-checkpoint",
            "bindings_sha256": file_digest(bindings),
        })
    return path, root, runs, bindings, preflight, parent


def freeze(donor, tmp_path):
    path, root, runs, bindings, preflight, _ = donor
    return recovery.freeze(path, root, runs, "gpt", bindings, preflight, "new-batch", tmp_path)


def test_only_missing_coordinates_selected_and_all_negatives_retained(donor, tmp_path):
    protocol = freeze(donor, tmp_path)
    assert [(c["method"], c["case_id"]) for c in protocol["queue"]] == [
        ("react", "case-2"), ("tot_bfs", "case-2")]
    sources = protocol["supplement"]["coordinate_sources"]
    assert sum(s["source"] == "parent" for s in sources.values()) == 10
    assert sum(s["source"] == "this_batch" for s in sources.values()) == 2
    assert protocol["model_call_limit"] == donor[-1]["model_call_limit"]
    assert protocol["tasks"] == donor[-1]["tasks"]
    assert protocol["protocol_id"] != donor[-1]["protocol_id"]
    recovery.validate_supplement(protocol, tmp_path)


@pytest.mark.parametrize("change", ["repeat_negative", "omit", "duplicate", "model", "task",
                                   "budget", "family", "sources"])
def test_forged_queue_or_configuration_rejected(donor, tmp_path, change):
    protocol = copy.deepcopy(freeze(donor, tmp_path))
    if change == "repeat_negative":
        protocol["queue"].append(donor[-1]["queue"][0])
    elif change == "omit":
        protocol["queue"].pop()
    elif change == "duplicate":
        protocol["queue"].append(protocol["queue"][0])
    elif change == "model":
        protocol["models"]["gpt"]["stream"] = False
    elif change == "task":
        protocol["tasks"][0]["digest"] = "changed"
    elif change == "budget":
        protocol["model_call_limit"] += 1
    elif change == "family":
        protocol["models"]["other"] = protocol["models"]["gpt"]
    else:
        protocol["supplement"]["coordinate_sources"].clear()
    with pytest.raises(ValueError):
        recovery.validate_supplement(protocol, tmp_path)


@pytest.mark.parametrize("part", ["result", "identity", "ledger", "protocol", "preflight"])
def test_changed_donor_or_preflight_evidence_rejected(donor, tmp_path, part):
    protocol = freeze(donor, tmp_path)
    target = donor[2] / "models/gpt/direct/case-0"
    if part == "result":
        path = target / "result.json"
    elif part == "identity":
        path = target / "attempt-0/identity.json"
    elif part == "protocol":
        path = donor[0]
    elif part == "preflight":
        path = donor[4] / "gpt/direct/summary.json"
    else:
        path = target / "attempt-0/calls/00/receipt.json"
        durable_json(path, {"usage": {"total_tokens": 123}})
    if part != "ledger":
        row = read_json(path)
        row["tampered"] = True
        durable_json(path, row, exclusive=False)
    with pytest.raises(ValueError):
        recovery.validate_supplement(protocol, tmp_path)


def test_semantic_drift_rejected(donor, tmp_path, monkeypatch):
    protocol = freeze(donor, tmp_path)
    monkeypatch.setattr(recovery, "semantic_trees", lambda root: {"src": str(root)})
    with pytest.raises(ValueError, match="executor"):
        recovery.validate_supplement(protocol, tmp_path)


def test_unexplained_partial_attempt_rejected_but_infra_failure_preserved(donor, tmp_path):
    target = donor[2] / "models/gpt/react/case-2/attempt-0"
    durable_json(target / "identity.json", {"unsealed": True})
    with pytest.raises(ValueError, match="infrastructure diagnosis"):
        freeze(donor, tmp_path)
    durable_json(target / "infrastructure.json", {"kind": "timeout", "seconds": 180})
    protocol = freeze(donor, tmp_path)
    assert len(protocol["queue"]) == 2
    assert (target / "infrastructure.json").exists()
    assert protocol["supplement"]["donor_ledger"]["files"] == 22


def test_queue_local_denominator_and_retained_denominator_are_separate(donor, tmp_path):
    protocol = freeze(donor, tmp_path)
    output = tmp_path / "new-run"
    c = protocol["queue"][0]
    durable_json(output / "models/gpt" / c["method"] / c["case_id"] / "result.json", {})
    status = recovery.coverage(protocol, output)["stages"]
    assert status["gpt/react"] == {
        "expected_new": 1, "sealed_new": 1, "retained_from_parent": 2}
    assert status["gpt/tot_bfs"] == {
        "expected_new": 1, "sealed_new": 0, "retained_from_parent": 2}
    assert status["gpt/direct"]["expected_new"] == 0


def test_preflight_model_configuration_must_equal_donor(donor, tmp_path):
    row = yaml.safe_load(donor[3].read_text())
    row["models"]["gpt"]["model"] = "different-model"
    donor[3].write_text(yaml.safe_dump(row))
    with pytest.raises(ValueError, match="bindings"):
        freeze(donor, tmp_path)


@pytest.mark.parametrize("method", METHODS)
def test_only_queued_methods_require_success_and_all_evidence_is_retained(donor, tmp_path, method):
    path = donor[4] / "gpt" / method / "summary.json"
    row = read_json(path)
    row.update(status="failed", reason="synthetic premature stop")
    durable_json(path, row, exclusive=False)
    if method in ("react", "tot_bfs"):
        with pytest.raises(ValueError, match="synthetic preflight"):
            freeze(donor, tmp_path)
    else:
        protocol = freeze(donor, tmp_path)
        assert protocol["preflight"][f"gpt/{method}"]["content"] == row
        assert all(c["method"] != method for c in protocol["queue"])


def test_synthetic_public_controls_and_observed_policy_are_consistent():
    class Client:
        def __init__(self):
            self.seen = []

        async def choose(self, messages, turn, *, schema=None):
            values = [json.loads(m["content"]) for m in messages if m["role"] == "user"
                      and m["content"].startswith("{")]
            env = next(v["environment"] for v in reversed(values) if "environment" in v)
            controls = {a["choice"] for a in env["control_actions"]}
            assert controls == {"read_policy", "stop"}
            assert controls.issubset(schema["properties"]["choice"]["enum"])
            observations = [v["simulation_observation"] for v in values
                            if "simulation_observation" in v]
            if turn == 0:
                choice = "read_policy"
            elif turn == 1:
                assert observations[-1]["status"] == "policy"
                assert "permitted" in observations[-1]["rules"][0]
                choice = "probe_read"
            else:
                assert observations[-1]["output"]["status"] == "ready"
                assert not env["actions"]
                choice = "stop"
            self.seen.append(choice)
            return json.dumps({"choice": choice})

    client = Client()
    row = asyncio.run(recovery.synthetic_probe(client, "direct"))
    assert row["status"] == "pass"
    assert row["calls"] == 3
    assert client.seen == ["read_policy", "probe_read", "stop"]
