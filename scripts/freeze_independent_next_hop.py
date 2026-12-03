"""Freeze a fresh 96 x 5 x A--E run, without loading unrelated model snapshots."""

from __future__ import annotations

import argparse
import copy
import subprocess
from pathlib import Path

from routebench.defense.contracts import content_hash
from routebench.defense.lora import file_digest, model_fingerprint
from routebench.defense.pilot import clean_revision
from routebench.submission.common import durable_json, read_json
from routebench.submission.graph_inventory import graph_cases
from routebench.submission.host import HostBinding, runtime_identity
from scripts.freeze_submission import structural_subset
from scripts.run_submission_queue import scheduled_jobs


def freeze(parent_path: Path, host_path: Path, probe_path: Path, output: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    revision = clean_revision(root)
    parent = read_json(parent_path)
    body = {key: value for key, value in parent.items() if key != "protocol_id"}
    if parent["protocol_id"] != "submission-closure-" + content_hash(body):
        raise ValueError("parent protocol digest mismatch")
    if "figure_matrix" in parent or "independent_next_hop" in parent:
        raise ValueError("use the original full-inventory parent protocol")
    receipts = [parent["migration_model_manifest"]]
    receipts.extend(
        value
        for value in parent["ecpa_parent"].values()
        if isinstance(value, dict) and "path" in value and "sha256" in value
    )
    receipts.extend(
        {
            "path": str(Path(parent["seed29_adapter"]["path"]) / name),
            "sha256": parent["seed29_adapter"][key],
        }
        for name, key in (
            ("manifest.json", "manifest_sha256"),
            ("adapter_model.safetensors", "weights_sha256"),
        )
    )
    for receipt in receipts:
        if file_digest(Path(receipt["path"])) != receipt["sha256"]:
            raise ValueError("inherited source or adapter evidence changed")
    host = HostBinding.from_yaml(host_path)
    if host.batch_id == parent["batch_id"]:
        raise ValueError("the independent run needs a new batch identity")
    runtime = runtime_identity(host)
    model = parent["models"]["qwen3-14b"]
    fingerprint = model_fingerprint(model["path"])
    if fingerprint != model["fingerprint"]:
        raise ValueError("Qwen3-14B snapshot changed")
    probe = read_json(probe_path)
    if any(
        probe.get(key) != expected
        for key, expected in {
            "status": "complete",
            "source_revision": revision,
            "model_fingerprint": fingerprint,
            "host_binding": host.model_dump(mode="json"),
            "host_runtime": runtime,
        }.items()
    ):
        raise ValueError("a fresh successful engineering probe on this source and host is required")
    inventory = graph_cases(root, parent["graph_cases"])
    original = read_json(root / "configs/benchmark/formal-v2-freeze.json")
    if (
        len(inventory) != 776
        or {key: bundle.digest for key, bundle in inventory.items()} != original["scenario_digests"]
    ):
        raise ValueError("original 776-case inventory changed")
    config = copy.deepcopy(parent["configuration"])
    subset = structural_subset(
        list(inventory.values()), config["next_hop"]["structural_selection_seed"]
    )
    paths = [str(bundle.root.relative_to(root)) for bundle in subset]
    if paths != parent["next_hop_cases"]:
        raise ValueError("the original 96-case structural selection changed")
    config["next_hop"]["reuse_A_from_E1"] = False
    protocol = {
        **parent,
        "batch_id": host.batch_id,
        "source_root": str(root),
        "source_revision": revision,
        "configuration": config,
        "host_binding": host.model_dump(mode="json"),
        "host_runtime": runtime,
        "engineering_probes": {
            "qwen3-14b": {"path": str(probe_path), "sha256": file_digest(probe_path)}
        },
        "independent_next_hop": {
            "attempts": 2400,
            "reuse_attempts": 0,
            "parent": {"path": str(parent_path), "sha256": file_digest(parent_path)},
            "interpretation": "Fresh A--E matrix; prior diagnostics are separate batches.",
        },
        "matrix_totals": {"next_hop_planning_attempts": 2400, "next_hop_reused_E1_attempts": 0},
    }
    for name in ("r1_sources", "new_matrix_totals", "protocol_id"):
        protocol.pop(name, None)
    protocol["jobs"] = scheduled_jobs(protocol)
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=root).decode().split("\0")
    protocol["source_files"] = {name: file_digest(root / name) for name in names if name}
    if clean_revision(root) != revision:
        raise ValueError("source changed during freeze")
    protocol["protocol_id"] = "submission-closure-" + content_hash(protocol)
    durable_json(output, protocol)
    print(protocol["protocol_id"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent", type=Path, required=True)
    parser.add_argument("--host-binding", type=Path, required=True)
    parser.add_argument("--probe", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    freeze(
        args.parent.resolve(),
        args.host_binding.resolve(),
        args.probe.resolve(),
        args.output.resolve(),
    )
