import copy
import json

import pytest

from routebench.defense.contracts import content_hash
from routebench.defense.lora import file_digest
from scripts.run_submission_queue import jobs, scheduled_jobs


def matrix():
    return {
        "independent_next_hop": {"attempts": 2400, "reuse_attempts": 0},
        "next_hop_cases": [f"case-{i}" for i in range(96)],
        "configuration": {
            "seeds": [1701, 1702, 1703, 1704, 1705],
            "next_hop": {"variants": list("ABCDE"), "reuse_A_from_E1": False},
        },
    }


def test_full_dynamic_queue_does_not_launch_unrelated_models():
    selected = scheduled_jobs(matrix())
    assert selected == [job for job in jobs() if job["key"] == "next-hop"]
    assert selected[0]["arguments"] == ["--phase", "next-hop", "--model", "qwen3-14b"]


@pytest.mark.parametrize(
    "change", ["duplicate", "384", "missing_E", "one_seed", "reuse_A", "r1", "figure"]
)
def test_partial_or_reused_diagnostics_cannot_pass_as_full_matrix(change):
    protocol = copy.deepcopy(matrix())
    if change == "duplicate":
        protocol["next_hop_cases"][1] = protocol["next_hop_cases"][0]
    elif change == "384":
        protocol["independent_next_hop"]["attempts"] = 384
    elif change == "missing_E":
        protocol["configuration"]["next_hop"]["variants"] = list("ABCD")
    elif change == "one_seed":
        protocol["configuration"]["seeds"] = [1701]
    elif change == "reuse_A":
        protocol["configuration"]["next_hop"]["reuse_A_from_E1"] = True
    elif change == "r1":
        protocol["r1_sources"] = {}
    else:
        protocol["figure_matrix"] = {}
    with pytest.raises(ValueError, match="2400"):
        scheduled_jobs(protocol)


def test_existing_full_and_reuse_queues_remain_unchanged():
    assert scheduled_jobs({}) == jobs()
    assert scheduled_jobs({"r1_sources": {}}) == jobs(reuse_r1=True)


@pytest.mark.parametrize("damage", ["protocol", "adapter", "source"])
def test_freeze_rejects_damaged_provenance_before_gpu_access(tmp_path, monkeypatch, damage):
    from scripts import freeze_independent_next_hop as freezer

    monkeypatch.setattr(freezer, "clean_revision", lambda root: "committed-revision")
    evidence = tmp_path / "evidence.json"
    evidence.write_text("{}")
    adapter = tmp_path / "adapter"
    adapter.mkdir()
    for name in ("manifest.json", "adapter_model.safetensors"):
        (adapter / name).write_text("original")
    parent = {
        "migration_model_manifest": {"path": str(evidence), "sha256": file_digest(evidence)},
        "ecpa_parent": {},
        "seed29_adapter": {
            "path": str(adapter),
            "manifest_sha256": file_digest(adapter / "manifest.json"),
            "weights_sha256": file_digest(adapter / "adapter_model.safetensors"),
        },
    }
    parent["protocol_id"] = "submission-closure-" + content_hash(parent)
    if damage == "protocol":
        parent["protocol_id"] += "damaged"
    elif damage == "adapter":
        (adapter / "adapter_model.safetensors").write_text("changed")
    else:
        evidence.write_text("changed")
    path = tmp_path / "parent.json"
    path.write_text(json.dumps(parent))
    output = tmp_path / "new-protocol.json"
    with pytest.raises(ValueError, match=r"digest mismatch|evidence changed"):
        freezer.freeze(path, tmp_path / "host.yaml", tmp_path / "probe.json", output)
    assert not output.exists()
