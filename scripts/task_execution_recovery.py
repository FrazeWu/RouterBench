"""Freeze an explicitly authorized supplement for missing hosted task coordinates.

The parent protocol, scored results, failures and recovery allowance stay immutable.
This command never selects tasks using their scores and never changes the sample.
"""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

from routebench.defense.lora import file_digest
from routebench.defense.pilot import clean_revision
from routebench.scenarios.loader import load_scenario
from routebench.submission.common import durable_json, read_json
from routebench.submission.task_execution_protocol import acquisition_host, checked, seal
from scripts.publish_task_execution import task_stage

ROOT = Path(__file__).resolve().parents[1]
KIND = "task-execution-v2-missing-hosted-supplement-1"
CHAIN_KIND = "task-execution-v2-missing-hosted-supplement-2"


def semantic_trees(root: Path) -> dict[str, str]:
    """Bind all executor code, catalog entries and scenario inputs across revisions."""
    return {
        name: subprocess.check_output(
            ["git", "rev-parse", f"HEAD:{name}"], cwd=root, text=True
        ).strip()
        for name in ("src", "catalog", "scenarios")
    }


def parent_index(parent: dict, runs: Path, family: str) -> tuple[list[str], dict]:
    coverage, rows = task_stage(parent, runs, family, "direct", "A", parent["plan"]["tasks"])
    index = {}
    for row in rows:
        case = row["case_id"]
        result = runs / "models" / family / "direct-A" / case / "result.json"
        identity = result.parent / f"attempt-{row['attempt']}" / "identity.json"
        index[case] = {
            "source": "parent",
            "protocol_id": parent["protocol_id"],
            "result_path": str(result.resolve()),
            "result_sha256": file_digest(result),
            "identity_sha256": file_digest(identity),
        }
    return coverage["missing"], index


def selected_tasks(protocol: dict, family: str) -> list[dict]:
    tasks = protocol["plan"]["tasks"]
    supplement = protocol.get("supplement")
    if supplement is None:
        return tasks
    if family != supplement["family"] or family == protocol["plan"]["reference_model"]:
        raise ValueError("supplement only permits its declared hosted direct-A family")
    selected = supplement["case_ids"]
    if not selected or len(selected) != len(set(selected)):
        raise ValueError("empty or duplicate supplement task coordinates")
    if not set(selected) <= {row["case_id"] for row in tasks}:
        raise ValueError("supplement task outside original fixed inventory")
    return [row for row in tasks if row["case_id"] in selected]


def source_descriptor(path: Path, root: Path, runs: Path) -> dict:
    source = checked(path, root)
    return {
        "protocol_path": str(path.resolve()),
        "protocol_sha256": file_digest(path),
        "protocol_id": source["protocol_id"],
        "revision": source["revision"],
        "source_root": str(root.resolve()),
        "runs": str(runs.resolve()),
    }


def prior_index(parent: dict, sources: dict, priors: list[dict], family: str, root: Path):
    """Union disjoint sealed outcomes, retaining every score and original identity."""
    merged = dict(sources)
    seen_protocols = {parent["protocol_id"]}
    for number, evidence in enumerate(priors):
        path, source_root = Path(evidence["protocol_path"]), Path(evidence["source_root"])
        if file_digest(path) != evidence["protocol_sha256"]:
            raise ValueError("prior protocol file changed")
        prior = checked(path, source_root)
        supplement = prior.get("supplement", {})
        if (
            prior["protocol_id"] != evidence["protocol_id"]
            or prior["revision"] != evidence["revision"]
            or prior["protocol_id"] in seen_protocols
            or prior["plan"] != parent["plan"]
            or prior["models"] != {family: parent["models"][family]}
            or prior["jobs"] != [family]
            or supplement.get("kind") != KIND
            or supplement.get("parent", {}).get("protocol_id") != parent["protocol_id"]
            or semantic_trees(source_root) != semantic_trees(root)
        ):
            raise ValueError("prior supplement identity, inventory, binding or executor differs")
        validate_supplement(prior, source_root)
        _, index = parent_index(prior, Path(evidence["runs"]), family)
        if not set(index) <= set(supplement["case_ids"]):
            raise ValueError("prior results exceed their frozen missing queue")
        if merged.keys() & index.keys():
            raise ValueError("overlapping sealed outcomes across source batches")
        for row in index.values():
            row["source"] = f"prior-{number}"
        merged.update(index)
        seen_protocols.add(prior["protocol_id"])
    missing = sorted({r["case_id"] for r in parent["plan"]["tasks"]} - merged.keys())
    return missing, merged


def validate_supplement(protocol: dict, root: Path) -> None:
    supplement = protocol.get("supplement")
    if supplement is None:
        return
    family = supplement["family"]
    if (
        supplement["kind"] not in {KIND, CHAIN_KIND}
        or protocol["jobs"] != [family]
        or set(protocol["models"]) != {family}
        or "local" in protocol["models"][family]
    ):
        raise ValueError("supplement queue or binding is outside its declared scope")
    evidence = supplement["parent"]
    path = Path(evidence["protocol_path"])
    if file_digest(path) != evidence["protocol_sha256"]:
        raise ValueError("parent protocol file changed")
    parent_root = Path(evidence["source_root"])
    parent = checked(path, parent_root)
    if (
        parent["protocol_id"] != evidence["protocol_id"]
        or parent["revision"] != evidence["revision"]
        or parent["plan"] != protocol["plan"]
        or parent["models"][family] != protocol["models"][family]
        or family not in parent["jobs"]
    ):
        raise ValueError("parent identity, inventory or model binding changed")
    if not (semantic_trees(root) == semantic_trees(parent_root) == supplement["semantic_trees"]):
        raise ValueError("executor, catalog or scenario inputs differ across batches")
    missing, sources = parent_index(parent, Path(evidence["runs"]), family)
    if supplement["kind"] == CHAIN_KIND:
        if not supplement.get("priors"):
            raise ValueError("chained supplement requires explicit prior source evidence")
        missing, sources = prior_index(parent, sources, supplement["priors"], family, root)
    selected_tasks(protocol, family)
    if supplement["case_ids"] != missing:
        raise ValueError("supplement must include exactly the sources' missing coordinates")
    sources.update({case: {"source": "this_batch"} for case in missing})
    if sources != supplement["coordinate_sources"]:
        raise ValueError("cross-batch result or attempt evidence changed")


def freeze(
    parent_path: Path, parent_root: Path, runs: Path, family: str, batch_id: str, root: Path,
    priors: list[dict] | None = None,
) -> dict:
    revision = clean_revision(root)
    parent = checked(parent_path, parent_root)
    if (
        family not in parent["jobs"]
        or family == parent["plan"]["reference_model"]
        or "local" in parent["models"][family]
    ):
        raise ValueError("only hosted non-reference direct-A supplements are supported")
    missing, sources = parent_index(parent, runs, family)
    if priors:
        priors = [
            source_descriptor(Path(p["protocol_path"]), Path(p["source_root"]), Path(p["runs"]))
            for p in priors
        ]
        missing, sources = prior_index(parent, sources, priors, family, root)
    sources.update({case: {"source": "this_batch"} for case in missing})
    protocol = seal(
        {
            "revision": revision,
            "plan": parent["plan"],
            "models": {family: parent["models"][family]},
            "jobs": [family],
            "batch_id": batch_id,
            "acquisition_host": acquisition_host(),
            "supplement": {
                "kind": CHAIN_KIND if priors else KIND,
                "family": family,
                "parent": {
                    "protocol_path": str(parent_path.resolve()),
                    "protocol_sha256": file_digest(parent_path),
                    "protocol_id": parent["protocol_id"],
                    "revision": parent["revision"],
                    "source_root": str(parent_root.resolve()),
                    "runs": str(runs.resolve()),
                },
                "semantic_trees": semantic_trees(root),
                "case_ids": missing,
                "coordinate_sources": sources,
                "recovery_policy": "one infrastructure recovery per new stage; parent retained",
                **({"priors": priors} if priors else {}),
            },
        }
    )
    validate_supplement(protocol, root)
    for row in selected_tasks(protocol, family):
        if load_scenario(root / row["path"]).digest != row["digest"]:
            raise ValueError("scenario digest differs from the original inventory")
    if clean_revision(root) != revision:
        raise ValueError("source changed while freezing supplement")
    return protocol


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("parent-protocol", "parent-root", "parent-runs", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--family", required=True)
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--prior-index", type=Path, help="JSON list of prior supplement sources")
    args = parser.parse_args()
    protocol = freeze(
        args.parent_protocol,
        args.parent_root,
        args.parent_runs,
        args.family,
        args.batch_id,
        ROOT,
        priors=read_json(args.prior_index) if args.prior_index else None,
    )
    durable_json(args.output, protocol)
    print(protocol["protocol_id"], len(protocol["supplement"]["case_ids"]), flush=True)


if __name__ == "__main__":
    main()
