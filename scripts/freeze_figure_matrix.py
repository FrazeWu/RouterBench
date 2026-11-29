"""Freeze the existing E1 and E3 results and the shortened remaining schedules."""

import argparse
import subprocess
from pathlib import Path

from routebench.defense.contracts import content_hash
from routebench.defense.lora import file_digest, model_fingerprint
from routebench.defense.pilot import clean_revision
from routebench.submission.common import durable_json, read_json
from routebench.submission.figure_matrix import (
    SUPPLEMENT_TASKS,
    composition_subset,
    graph_subset,
    supplement_subset,
)
from routebench.submission.host import HostBinding, runtime_identity
from routebench.submission.reuse import phase_paths
from routebench.submission.supplement import validate_parent
from scripts.run_submission_queue import jobs


def freeze(parent_path: Path, e1_path: Path, output: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    revision = clean_revision(root)
    parent = read_json(parent_path)
    manifest_hash = file_digest(parent_path)
    prefix = "submission-closure-"
    if parent["protocol_id"] != prefix + content_hash(
        {key: value for key, value in parent.items() if key != "protocol_id"}
    ):
        raise ValueError("parent freeze digest changed")
    e1 = read_json(e1_path)
    if (
        e1["status"] != "reduced_e1_complete"
        or e1["scope"]["parent_manifest_sha256"] != manifest_hash
        or any(
            row["attempts"] != 640 or not row["formal_phase_valid"]
            for row in e1["matched"].values()
        )
        or len(e1["matched"]) != 3
    ):
        raise ValueError("the verified matched E1 report is required")
    host = HostBinding.model_validate(parent["host_binding"])
    if runtime_identity(host) != parent["host_runtime"]:
        raise ValueError("the verified GPU binding and runtime are required")
    for model in parent["models"].values():
        if model_fingerprint(model["path"]) != model["fingerprint"]:
            raise ValueError("a model snapshot changed")
    phase_paths(parent["r1_sources"])
    for evidence in parent["engineering_probes"].values():
        if file_digest(Path(evidence["path"])) != evidence["sha256"]:
            raise ValueError("the inherited engineering evidence changed")
    parent["source_root"] = str(root)
    validate_parent(parent)
    protocol = {
        **parent,
        "batch_id": "submission-20261129-figure-matrix",
        "source_revision": revision,
        "jobs": jobs(reuse_r1=True, figure_matrix=True),
        "figure_matrix": {
            "parent": {"path": str(parent_path), "sha256": manifest_hash},
            "E1": {"path": str(e1_path), "sha256": file_digest(e1_path)},
            "interpretation": "Fixed subset for figures with matched E1 reuse.",
        },
    }
    protocol["configuration"]["next_hop"]["reuse_A_from_E1"] = False
    protocol["next_hop_cases"] = graph_subset(root, parent["next_hop_cases"])
    protocol["figure_matrix"]["E2_test_cases"] = composition_subset(
        root, parent["composition_cases"]["test"]
    )
    protocol["supplement_schedules"] = {
        phase: {
            split: supplement_subset(rows, SUPPLEMENT_TASKS[split])
            for split, rows in splits.items()
        }
        for phase, splits in parent["supplement_schedules"].items()
    }
    sizes = {
        phase: {split: len(rows) for split, rows in splits.items()}
        for phase, splits in protocol["supplement_schedules"].items()
    }
    protocol["matrix_totals"] = {
        "E1_attempts_per_model": 640,
        "E2_new_development_units": 56,
        "E2_new_test_units": 14 * len(protocol["figure_matrix"]["E2_test_cases"]),
        "E3_original_test_episodes": 820,
        "next_hop_attempts": 25 * len(protocol["next_hop_cases"]),
        "E4_episodes": sizes["E4"],
        "E5_episodes": sizes["E5"]["test"],
        "E6_episodes_per_condition": sizes["E6"]["test"],
    }
    protocol.pop("new_matrix_totals", None)
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=root).decode().split("\0")
    protocol["source_files"] = {name: file_digest(root / name) for name in names if name}
    if clean_revision(root) != revision:
        raise ValueError("source changed during freeze")
    del protocol["protocol_id"]
    protocol["protocol_id"] = prefix + content_hash(protocol)
    durable_json(output, protocol)
    print(protocol["protocol_id"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original_protocol", type=Path)
    parser.add_argument("matched_e1", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    freeze(args.original_protocol.resolve(), args.matched_e1.resolve(), args.output.resolve())
