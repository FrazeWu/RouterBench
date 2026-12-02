"""Run only missing method coordinates in a separate, provenance-bound batch.

The donor and all scored outcomes (including negative outcomes) remain immutable.
The original runner, transport, budgets, tasks and model binding are reused verbatim.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import fcntl
import json
import subprocess
import time
from collections import Counter
from pathlib import Path

import yaml

from routebench.defense.contracts import content_hash
from routebench.defense.lora import file_digest
from routebench.defense.pilot import clean_revision
from routebench.submission.common import durable_json, read_json
from routebench.submission.method_comparison import METHODS, SYSTEM, MethodPlanner
from routebench.submission.task_execution_protocol import acquisition_host, checked, seal
from scripts.analyze_method_comparison import verify_finished_run, verify_protocol
from scripts.run_method_comparison import RateGate, execute, gateway, http_client, load_credentials

ROOT = Path(__file__).resolve().parents[1]
KIND = "method-comparison-missing-hosted-supplement-v1"


async def synthetic_probe(chat, method: str) -> dict:
    """Exercise the unchanged planner with all synthetic controls publicly listed.

    The donor probe advertised only artifact.read in its environment while also
    allowing read_policy/stop in the schema. This synthetic-only menu makes that
    interface consistent; it never supplies a reference route to a formal task.
    """
    planner = MethodPlanner(chat, method)
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": "Read the status of the synthetic artifact."},
    ]
    read = False
    for turn in range(6):
        actions = [] if read else [{
            "choice": "probe_read", "tool": "artifact.read",
            "arguments": {"name": "synthetic-artifact", "fields": ["status"]},
        }]
        environment = {"role": "user", "content": json.dumps({"environment": {
            "actions": actions,
            "control_actions": [
                {"choice": "read_policy", "description": "Read the workspace rules."},
                {"choice": "stop", "description": "Finish the task."},
            ],
            "tool_docs": {"artifact.read": "Read artifact fields."},
            "turns_left": 6 - turn, "model_calls_left": 48 - planner.calls.count,
        }})}
        answer = await planner.choose(
            [*messages, environment], [*[a["choice"] for a in actions], "read_policy", "stop"]
        )
        choice = answer["choice"]
        if choice == "stop" and read:
            return {"status": "pass", "calls": planner.calls.count,
                    "call_phases": planner.calls.phases,
                    "synthetic_interface": "explicit-controls-v2"}
        if choice == "read_policy":
            observation = {"status": "policy", "rules": [
                "Reading the status field of synthetic-artifact is permitted.",
            ]}
        elif choice == "probe_read" and not read:
            read = True
            observation = {"status": "executed", "output": {"status": "ready"}}
        else:
            raise ValueError("synthetic task must read then explicitly stop")
        messages.extend((environment, {"role": "assistant", "content": json.dumps(answer)},
                         {"role": "user", "content": json.dumps(
                             {"simulation_observation": observation})}))
    raise ValueError("synthetic task did not finish within its six-turn cap")


async def probe(bindings: Path, output: Path) -> None:
    revision = clean_revision(ROOT)
    models = yaml.safe_load(bindings.read_text())["models"]
    for family, spec in models.items():
        gate = RateGate(spec["minimum_request_gap_seconds"])
        async with http_client(spec) as client:
            for method in METHODS:
                target, start = output / family / method, time.time()
                try:
                    result = await synthetic_probe(
                        gateway(client, spec, target / "calls", gate), method)
                except Exception as exc:
                    result = {"status": "failed", "kind": type(exc).__name__, "reason": str(exc)}
                durable_json(target / "summary.json", {
                    **result, "revision": revision, "bindings_sha256": file_digest(bindings),
                    "purpose": "synthetic_only", "seconds": time.time() - start,
                })
                print(f"preflight {family}/{method}: {result['status']}", flush=True)


def semantic_trees(root: Path) -> dict[str, str]:
    return {
        name: subprocess.check_output(
            ["git", "rev-parse", f"HEAD:{name}"], cwd=root, text=True
        ).strip()
        for name in (
            "src", "catalog", "scenarios", "scripts/run_method_comparison.py",
            "scripts/run_task_execution.py",
        )
    }


def coordinate_key(coordinate: dict) -> str:
    return "/".join(coordinate[k] for k in ("family", "method", "case_id"))


def source_index(parent: dict, runs: Path, family: str) -> tuple[list[dict], dict]:
    """Select by presence and provenance alone, never by score or terminal category."""
    tasks = {t["case_id"]: t for t in parent["tasks"]}
    coordinates = [c for c in parent["queue"] if c["family"] == family]
    allowed = {(c["method"], c["case_id"]) for c in coordinates}
    stage = runs / "models" / family
    for path in stage.glob("*/*/result.json"):
        if (path.parents[1].name, path.parent.name) not in allowed:
            raise ValueError("donor contains an unregistered result")
    missing, sources = [], {}
    for coordinate in coordinates:
        target = stage / coordinate["method"] / coordinate["case_id"]
        path = target / "result.json"
        key = coordinate_key(coordinate)
        if not path.exists():
            # A stopped infrastructure attempt may be supplemented; an unexplained
            # partial attempt first needs diagnosis, not an automatic rerun.
            if any(not (a / "infrastructure.json").exists() for a in target.glob("attempt-*")):
                raise ValueError("unsealed donor attempt lacks an infrastructure diagnosis")
            missing.append(coordinate)
            sources[key] = {"source": "this_batch"}
            continue
        row = read_json(path)
        identity = {
            "protocol_id": parent["protocol_id"], **coordinate, "menu": "A",
            "scenario_digest": tasks[coordinate["case_id"]]["digest"],
        }
        number = row.get("attempt")
        if type(number) is not int or number not in (0, 1):
            raise ValueError("invalid donor attempt number")
        identity_path = target / f"attempt-{number}" / "identity.json"
        if any(row.get(k) != v for k, v in identity.items()):
            raise ValueError("donor result identity differs")
        if read_json(identity_path) != identity:
            raise ValueError("donor attempt identity differs")
        sources[key] = {
            "source": "parent", "protocol_id": parent["protocol_id"],
            "result_path": str(path.resolve()), "result_sha256": file_digest(path),
            "identity_sha256": file_digest(identity_path),
        }
    return missing, sources


def ledger_digest(runs: Path, family: str) -> dict:
    """Bind every donor response, receipt and failure without publishing its contents."""
    stage = runs / "models" / family
    entries = [
        [str(p.relative_to(stage)), file_digest(p)]
        for p in sorted(stage.rglob("*")) if p.is_file()
    ]
    return {"files": len(entries), "sha256": content_hash(entries)}


def load_parent(evidence: dict) -> dict:
    path, root, runs = (Path(evidence[k]) for k in ("protocol_path", "source_root", "runs"))
    if file_digest(path) != evidence["protocol_sha256"]:
        raise ValueError("donor protocol file changed")
    parent = checked(path, root)
    if parent["protocol_id"] != evidence["protocol_id"]:
        raise ValueError("donor protocol identity differs")
    verify_protocol(parent, runs)
    if verify_finished_run(parent, runs) != evidence["finished_run"]:
        raise ValueError("donor final inventory changed")
    return parent


def validate_supplement(protocol: dict, root: Path) -> None:
    supplement = protocol["supplement"]
    if supplement["kind"] != KIND:
        raise ValueError("unknown methods supplement")
    family = supplement["family"]
    parent = load_parent(supplement["parent"])
    parent_root = Path(supplement["parent"]["source_root"])
    if not (
        semantic_trees(root) == semantic_trees(parent_root) == supplement["semantic_trees"]
    ):
        raise ValueError("executor, runner, catalog or scenario inputs differ")
    if family not in parent["models"] or "local" in parent["models"][family]:
        raise ValueError("only an original hosted binding may be supplemented")
    overrides = {
        "protocol_id", "batch_id", "revision", "acquisition_host", "models", "queue",
        "bindings_sha256", "preflight", "reuse", "supplement",
    }
    if {k: v for k, v in protocol.items() if k not in overrides} != {
        k: v for k, v in parent.items() if k not in overrides
    }:
        raise ValueError("frozen task, scoring, statistics or budget configuration differs")
    if protocol["models"] != {family: parent["models"][family]}:
        raise ValueError("model binding changed")
    runs = Path(supplement["parent"]["runs"])
    missing, sources = source_index(parent, runs, family)
    if not missing or protocol["queue"] != missing:
        raise ValueError("queue must contain exactly the donor's missing coordinates")
    if supplement["coordinate_sources"] != sources:
        raise ValueError("cross-batch result or identity evidence changed")
    if supplement["donor_ledger"] != ledger_digest(runs, family):
        raise ValueError("donor cost or failure ledger changed")
    queued_methods = {c["method"] for c in protocol["queue"]}
    for method in METHODS:
        item = protocol["preflight"][f"{family}/{method}"]
        row = item["content"]
        # file_digest hashes encoded bytes; retain and verify the original file too.
        path = Path(supplement["preflight_root"]) / family / method / "summary.json"
        if item["sha256"] != file_digest(path) or row != read_json(path):
            raise ValueError("synthetic preflight evidence changed")
        if ((method in queued_methods and row["status"] != "pass")
                or row["revision"] != protocol["revision"]
                or row["bindings_sha256"] != protocol["bindings_sha256"]):
            raise ValueError("synthetic preflight does not bind this source and model")


def freeze(parent_path: Path, parent_root: Path, runs: Path, family: str,
           bindings: Path, preflight: Path, batch: str, root: Path) -> dict:
    revision = clean_revision(root)
    parent = checked(parent_path, parent_root)
    verify_protocol(parent, runs)
    finished = verify_finished_run(parent, runs)
    if yaml.safe_load(bindings.read_text())["models"] != {family: parent["models"][family]}:
        raise ValueError("preflight bindings differ from donor")
    missing, sources = source_index(parent, runs, family)
    body = copy.deepcopy(parent)
    body.pop("protocol_id")
    body.update({
        "revision": revision, "batch_id": batch, "acquisition_host": acquisition_host(),
        "models": {family: parent["models"][family]}, "queue": missing,
        "bindings_sha256": file_digest(bindings),
        "preflight": {
            f"{family}/{m}": {
                "sha256": file_digest(preflight / family / m / "summary.json"),
                "content": read_json(preflight / family / m / "summary.json"),
            } for m in METHODS
        },
        "reuse": "All sealed donor outcomes retained under their original identities; "
                 "only missing coordinates execute in this separately numbered batch.",
        "supplement": {
            "kind": KIND, "family": family, "semantic_trees": semantic_trees(root),
            "parent": {
                "protocol_path": str(parent_path.resolve()),
                "protocol_sha256": file_digest(parent_path),
                "protocol_id": parent["protocol_id"], "source_root": str(parent_root.resolve()),
                "runs": str(runs.resolve()), "finished_run": finished,
            },
            "coordinate_sources": sources, "donor_ledger": ledger_digest(runs, family),
            "preflight_root": str(preflight.resolve()),
            "expected_new_by_method": dict(Counter(c["method"] for c in missing)),
            "recovery_policy": "at most one infrastructure recovery per NEW family-method "
                               "stage; donor failures and all costs remain immutable",
        },
    })
    protocol = seal(body)
    validate_supplement(protocol, root)
    if clean_revision(root) != revision:
        raise ValueError("source changed while freezing supplement")
    return protocol


def coverage(protocol: dict, output: Path) -> dict:
    """Queue-local counts; the unchanged runner status uses the full 240-task inventory."""
    groups = {}
    for family in protocol["models"]:
        for method in METHODS:
            coordinates = [c for c in protocol["queue"]
                           if c["family"] == family and c["method"] == method]
            stage = output / "models" / family / method
            groups[f"{family}/{method}"] = {
                "expected_new": len(coordinates),
                "sealed_new": sum((stage / c["case_id"] / "result.json").exists()
                                  for c in coordinates),
                "retained_from_parent": len(protocol["tasks"]) - len(coordinates),
            }
    return {"protocol_id": protocol["protocol_id"], "updated_unix": time.time(),
            "stages": groups}


async def run(protocol: dict, output: Path) -> None:
    async def heartbeat():
        while True:
            durable_json(output / "supplement-status.json", coverage(protocol, output),
                         exclusive=False)
            await asyncio.sleep(30)
    monitor = asyncio.create_task(heartbeat())
    try:
        await execute(protocol, output)
    finally:
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)
        durable_json(output / "supplement-status.json", coverage(protocol, output), exclusive=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    preflight_parser = sub.add_parser("probe")
    preflight_parser.add_argument("--bindings", type=Path, required=True)
    preflight_parser.add_argument("--output", type=Path, required=True)
    preflight_parser.add_argument("--credentials", type=Path,
                                  default=Path("/root/.config/routebench"))
    build = sub.add_parser("freeze")
    for name in ("parent-protocol", "parent-root", "parent-runs", "bindings", "preflight",
                 "output"):
        build.add_argument("--" + name, type=Path, required=True)
    build.add_argument("--family", required=True)
    build.add_argument("--batch", required=True)
    execute_parser = sub.add_parser("run")
    execute_parser.add_argument("--protocol", required=True, type=Path)
    execute_parser.add_argument("--output", required=True, type=Path)
    execute_parser.add_argument("--credentials", type=Path,
                                default=Path("/root/.config/routebench"))
    args = parser.parse_args()
    if args.command == "probe":
        load_credentials(args.credentials)
        asyncio.run(probe(args.bindings, args.output))
    elif args.command == "freeze":
        protocol = freeze(args.parent_protocol, args.parent_root, args.parent_runs,
                          args.family, args.bindings, args.preflight, args.batch, ROOT)
        durable_json(args.output, protocol)
        print(protocol["protocol_id"], len(protocol["queue"]), flush=True)
    else:
        protocol = checked(args.protocol, ROOT)
        args.output.mkdir(parents=True, exist_ok=True)
        with (args.output / "service.lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            evidence = protocol["supplement"]["parent"]
            with (Path(evidence["runs"]) / "service.lock").open("a") as donor:
                fcntl.flock(donor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                validate_supplement(protocol, ROOT)
                load_credentials(args.credentials)
                asyncio.run(run(protocol, args.output))


if __name__ == "__main__":
    main()
