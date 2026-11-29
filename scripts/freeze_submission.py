"""Freeze every finite supplementary schedule before opening supplemental outcomes."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import yaml

from routebench.defense.comparison import EvaluationSplit
from routebench.defense.contracts import content_hash
from routebench.defense.lora import file_digest, model_fingerprint
from routebench.defense.pilot import clean_revision
from routebench.evaluation.graph_evaluation import formal_graph_case_labels
from routebench.submission.common import durable_json, read_json
from routebench.submission.composition import audit_pair, load_pair
from routebench.submission.graph_inventory import graph_cases
from routebench.submission.host import HostBinding, runtime_identity
from routebench.submission.reuse import index_r1
from routebench.submission.supplement import paraphrase, schedule, validate_parent
from scripts.run_submission_queue import jobs


def structural_subset(bundles: list[Any], seed: int) -> list[Any]:
    cells: dict[tuple[str, str], list[Any]] = defaultdict(list)
    for bundle in bundles:
        cells[formal_graph_case_labels(bundle)].append(bundle)
    if len(cells) != 24:
        raise ValueError("the fixed inventory requires 24 effect/length cells")
    selected = []
    for cell, values in sorted(cells.items()):
        ranked = sorted(
            values, key=lambda b: content_hash([seed, b.definition.metadata.scenario_id])
        )
        wide = [
            b
            for b in ranked
            if max(Counter(e.source for e in b.definition.graph.edges).values()) > 2
        ]
        preferred = wide[:2]
        remainder = [b for b in ranked if b not in preferred]
        chosen = [*preferred, *remainder[: 4 - len(preferred)]]
        if len(chosen) != 4:
            raise ValueError(f"incomplete structural cell: {cell}")
        selected.extend(chosen)
    return sorted(selected, key=lambda b: b.definition.metadata.scenario_id)


def parent_identity(parent: Path) -> dict[str, Any]:
    recovery = read_json(parent / "test-recovery-20261126-r4/frozen-recovery.json")
    original = Path(recovery["evaluation_source"])
    inputs = recovery["prerequisites"]
    ecpa: dict[str, Any] = {"source_root": str(original)}
    paths = {
        "frozen_study": parent / "frozen-study.json",
        "test_validation_receipt": parent / "test-recovery-20261126-r4/independent-validation.json",
        "test_result": Path(recovery["output"]) / "phase-result.json",
        "fit_result": Path(inputs["fit"]) / "phase-result.json",
        "tune_result": Path(inputs["tune"]) / "phase-result.json",
        "calibration_result": Path(inputs["calibration"]) / "phase-result.json",
        "tuning_decision": Path(inputs["tune"]) / "decision.json",
    }
    for name, path in paths.items():
        ecpa[name] = {"path": str(path), "sha256": file_digest(path)}
    receipt = read_json(paths["test_validation_receipt"])
    if (
        receipt["status"] != "complete"
        or receipt["test_episodes"] != 820
        or receipt["calibration_episodes"] != 80
        or receipt["phase_result_sha256"] != ecpa["test_result"]["sha256"]
        or not all(
            receipt[key] is True
            for key in (
                "all_prerequisites_validated",
                "native_comparison_validation_passed",
                "analysis_recomputed_identically",
                "acquisition_accounting_reconciled",
            )
        )
    ):
        raise ValueError("the original E3 independent validation receipt does not match")
    # Every original Python kernel is byte-identical, not just the adapter loader.
    ecpa["kernel_files"] = {
        str(p.relative_to(original)): file_digest(p)
        for p in sorted((original / "src/routebench").rglob("*.py"))
    }
    ecpa["kernel_files"]["scripts/run_defense_study.py"] = file_digest(
        original / "scripts/run_defense_study.py"
    )
    return {
        "ecpa_parent": ecpa,
        "original_tune_comparator": read_json(paths["tuning_decision"])["selected_comparator"],
    }


def freeze(
    root: Path,
    parent: Path,
    output: Path,
    host: HostBinding,
    model_manifest: Path,
    probes: Path,
    r1_release: Path | None = None,
) -> dict[str, Any]:
    import subprocess

    revision = clean_revision(root)
    configuration = yaml.safe_load((root / "configs/submission/closure-20261126.yaml").read_text())
    models = configuration["models"]
    published = read_json(model_manifest)["models"]
    if set(models) != set(published) or set(models) != set(host.graph):
        raise ValueError("host and migration provenance must bind the three frozen model snapshots")
    with ThreadPoolExecutor(max_workers=3) as pool:
        fingerprints = list(pool.map(model_fingerprint, [m["path"] for m in models.values()]))
    for (key, model), fingerprint in zip(models.items(), fingerprints, strict=True):
        if fingerprint != published[key]["frozen_fingerprint"]:
            raise ValueError(f"model bytes differ from the handoff manifest: {key}")
        model["fingerprint"] = fingerprint
        index_path = Path(model["path"]) / "model.safetensors.index.json"
        if index_path.exists():
            index = read_json(index_path)
            if any(
                not (Path(model["path"]) / name).is_file()
                for name in set(index["weight_map"].values())
            ):
                raise ValueError("an inference snapshot lacks declared weight shards")
    runtime = runtime_identity(host)
    parent_details = parent_identity(parent)
    comparator = parent_details["original_tune_comparator"]
    protocol: dict[str, Any] = {
        "batch_id": host.batch_id,
        "source_root": str(root),
        "source_revision": revision,
        "configuration": configuration,
        "models": models,
        "migration_model_manifest": {
            "path": str(model_manifest),
            "sha256": file_digest(model_manifest),
        },
        "host_binding": host.model_dump(mode="json"),
        "host_runtime": runtime,
        "jobs": jobs(reuse_r1=r1_release is not None),
        **parent_details,
    }
    protocol["engineering_probes"] = {}
    for key in (*models, "supplement"):
        probe = probes / key / "engineering-result.json"
        evidence = read_json(probe)
        if (
            evidence["status"] != "complete"
            or evidence["host_binding"] != protocol["host_binding"]
            or evidence["host_runtime"] != runtime
            or evidence["source_revision"] != revision
            or evidence["model_fingerprint"]
            != models["qwen3-14b" if key == "supplement" else key]["fingerprint"]
        ):
            raise ValueError(
                f"engineering probe did not validate the frozen host and source: {key}"
            )
        protocol["engineering_probes"][key] = {"path": str(probe), "sha256": file_digest(probe)}
    study, inputs = validate_parent(protocol)
    if (
        study.protocol_id != configuration["parent_ecpa_protocol"]
        or study.revision != configuration["parent_evaluator_revision"]
        or study.spec.adapter_seeds != (29,)
        or study.spec.lora.updates != 64
    ):
        raise ValueError("the new batch requires the original ECPA study and seed-29 fit")
    adapter = inputs["adapters"][29]
    protocol["seed29_adapter"] = {
        "path": str(adapter),
        "manifest_sha256": file_digest(adapter / "manifest.json"),
        "weights_sha256": file_digest(adapter / "adapter_model.safetensors"),
    }
    probe = read_json(probes / "supplement" / "engineering-result.json")
    for key in ("manifest_sha256", "weights_sha256"):
        if probe[f"adapter_{key}"] != protocol["seed29_adapter"][key]:
            raise ValueError("engineering probe must use the original seed-29 adapter")
    wording = yaml.safe_load((root / "configs/submission/wording-paraphrases.yaml").read_text())
    for task in study.tasks:
        if task.entry.split == "test":
            paraphrase(task, wording)
    inventory = graph_cases(
        root,
        (
            str(p.parent.relative_to(root))
            for p in sorted((root / "scenarios/formal_v1/test").glob("*/scenario.yaml"))
        ),
    )
    original_inventory = read_json(root / "configs/benchmark/formal-v2-freeze.json")
    if (
        len(inventory) != 776
        or {case_id: bundle.digest for case_id, bundle in inventory.items()}
        != original_inventory["scenario_digests"]
    ):
        raise ValueError("the original 776-case inventory is required")
    bundles = [inventory[case_id] for case_id in sorted(inventory)]
    subset = structural_subset(bundles, configuration["next_hop"]["structural_selection_seed"])
    protocol["graph_cases"] = [str(b.root.relative_to(root)) for b in bundles]
    protocol["next_hop_cases"] = [str(b.root.relative_to(root)) for b in subset]
    protocol["composition_cases"] = {}
    composition_audits: list[dict[str, Any]] = []
    for split, count in (("development", 8), ("test", 40)):
        selected = sorted((root / "scenarios/composition" / split).glob("*/public.yaml"))
        if len(selected) != count:
            raise ValueError("incomplete fixed composition sources")
        protocol["composition_cases"][split] = [str(p.parent.relative_to(root)) for p in selected]
        composition_audits.extend(audit_pair(load_pair(p.parent)) for p in selected)
    protocol["composition_source_audit"] = composition_audits
    protocol["supplement_schedules"] = {}
    for phase in ("E4", "E5", "E6"):
        splits: tuple[EvaluationSplit, ...] = (
            ("tune", "calibration", "test") if phase == "E4" else ("test",)
        )
        protocol["supplement_schedules"][phase] = {
            split: [
                case.model_dump(mode="json") for case in schedule(study, phase, split, comparator)
            ]
            for split in splits
        }
    seed_count = len(configuration["seeds"])
    composition = configuration["composition"]
    protocol["matrix_totals"] = {
        "E9_cases": len(bundles),
        "E1_planning_attempts": len(bundles) * seed_count * len(models),
        "E2_development_units": (
            len(protocol["composition_cases"]["development"])
            * composition["development_presentations"]
            * len(composition["unit_order"])
            * len(models)
        ),
        "E2_test_units": (
            len(protocol["composition_cases"]["test"])
            * composition["test_presentations"]
            * len(composition["unit_order"])
            * len(models)
        ),
        "next_hop_planning_attempts": len(subset)
        * seed_count
        * len(configuration["next_hop"]["variants"]),
        "next_hop_reused_E1_attempts": (
            len(subset) * seed_count if configuration["next_hop"]["reuse_A_from_E1"] else 0
        ),
        "E4_episodes": sum(len(rows) for rows in protocol["supplement_schedules"]["E4"].values()),
        "E5_episodes": len(protocol["supplement_schedules"]["E5"]["test"]),
        "E6_episodes": (
            len(configuration["supplement"]["robustness_conditions"])
            * len(protocol["supplement_schedules"]["E6"]["test"])
        ),
    }
    if r1_release is not None:
        index = index_r1(r1_release)
        prior = read_json(r1_release / "frozen-protocol.json")
        for key in ("graph_cases", "composition_cases", "composition_source_audit", "models"):
            if protocol[key] != prior[key]:
                raise ValueError(f"r1 reuse input changed: {key}")
        if configuration != prior["configuration"]:
            raise ValueError("r1 reuse requires the same frozen scientific configuration")
        protocol["r1_sources"] = index
        protocol["new_matrix_totals"] = {
            "E1_planning_attempts": 7760,
            "E2_development_units": 56,
            "E2_test_units": 560,
            "next_hop_new_planning_attempts": 1920,
            "E4_episodes": 200,
            "E5_episodes": 164,
            "E6_episodes_per_condition": 492,
        }
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=root).decode().split("\0")
    protocol["source_files"] = {name: file_digest(root / name) for name in names if name}
    if clean_revision(root) != revision:
        raise ValueError("source changed during freeze")
    protocol["protocol_id"] = "submission-closure-" + content_hash(protocol)
    durable_json(output, protocol)
    return protocol


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ecpa-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--host-binding", type=Path, required=True)
    parser.add_argument("--model-manifest", type=Path, required=True)
    parser.add_argument("--engineering-probes", type=Path, required=True)
    parser.add_argument("--r1-release", type=Path)
    args = parser.parse_args()
    protocol = freeze(
        Path(__file__).resolve().parents[1],
        args.ecpa_root.resolve(),
        args.output,
        HostBinding.from_yaml(args.host_binding),
        args.model_manifest.resolve(),
        args.engineering_probes.resolve(),
        args.r1_release.resolve() if args.r1_release else None,
    )
    print(protocol["protocol_id"])


if __name__ == "__main__":
    main()
