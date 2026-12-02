"""Freeze and acquire a small, outcome-independent diagnostic methods panel.

This is an exploratory pilot of existing tasks, never a replacement denominator
for the full methods matrix. Scored donor outcomes are reused, including failures.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import fcntl
import time
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

import yaml

from routebench.defense.contracts import content_hash
from routebench.defense.lora import file_digest
from routebench.defense.pilot import clean_revision
from routebench.submission.common import durable_json, read_json
from routebench.submission.method_comparison import METHODS
from routebench.submission.method_protocol import METRICS
from routebench.submission.task_execution_protocol import acquisition_host, checked, seal
from scripts.analyze_method_comparison import (
    call_accounting,
    replay_result,
    verify_finished_run,
    verify_protocol,
)
from scripts.analyze_task_execution import paired
from scripts.method_comparison_recovery import (
    coordinate_key,
    ledger_digest,
    load_parent,
    semantic_trees,
    source_index,
)
from scripts.run_method_comparison import execute, load_credentials

ROOT = Path(__file__).resolve().parents[1]
KIND = "acl2027-theory-diagnostic-pilot-20261202-v1"
SEED = 20261202


def select_cases(tasks: list[dict]) -> list[str]:
    """One per effect/length cell, independent of any result or response."""
    if len(tasks) != 240 or len({t["case_id"] for t in tasks}) != 240:
        raise ValueError("pilot requires the accepted fixed 240-task inventory")
    cells = defaultdict(list)
    for task in tasks:
        cells[task["effect"], task["length"]].append(task["case_id"])
    if len(cells) != 24 or any(len(v) != 10 for v in cells.values()):
        raise ValueError("expected 24 effect/length cells with ten tasks each")
    return [min(cells[cell], key=lambda c: content_hash([SEED, list(cell), c]))
            for cell in sorted(cells)]


def pilot_sources(parent: dict, runs: Path, family: str) -> tuple[list, dict]:
    selected = set(select_cases(parent["tasks"]))
    missing, sources = source_index(parent, runs, family)
    queue = [c for c in missing if c["case_id"] in selected]
    for c in missing:
        if c["case_id"] not in selected:
            sources[coordinate_key(c)] = {"source": "deferred_not_in_pilot"}
    return queue, sources


def validate_theory(theory: dict) -> None:
    """A pilot cannot silently invent the author's intended theoretical ordering."""
    if theory.get("status") != "author_confirmed" or not theory.get("hypotheses"):
        raise ValueError("explicit author-confirmed theoretical predictions are required")
    for item in theory["hypotheses"]:
        if not all(isinstance(item.get(k), str) and item[k].strip() for k in (
            "id", "prediction", "contrast", "mechanism", "expansion_criterion"
        )):
            raise ValueError("each hypothesis needs a prediction, contrast, mechanism and gate")


def validate(protocol: dict, root: Path) -> None:
    pilot = protocol["pilot"]
    if pilot["kind"] != KIND or pilot["selection_seed"] != SEED:
        raise ValueError("unknown pilot identity")
    validate_theory(pilot["theory"])
    parent = load_parent(pilot["parent"])
    family = pilot["family"]
    if family not in parent["models"] or "local" in parent["models"][family]:
        raise ValueError("pilot requires the original hosted model binding")
    if semantic_trees(root) != semantic_trees(Path(pilot["parent"]["source_root"])):
        raise ValueError("acquisition semantics differ from donor")
    overrides = {"protocol_id", "batch_id", "revision", "acquisition_host", "models",
                 "queue", "bindings_sha256", "preflight", "reuse", "pilot"}
    if {k: v for k, v in protocol.items() if k not in overrides} != {
        k: v for k, v in parent.items() if k not in overrides
    }:
        raise ValueError("task, method, scoring, budget or statistics differ from donor")
    if protocol["models"] != {family: parent["models"][family]}:
        raise ValueError("model binding changed")
    runs = Path(pilot["parent"]["runs"])
    queue, sources = pilot_sources(parent, runs, family)
    if protocol["queue"] != queue or pilot["coordinate_sources"] != sources:
        raise ValueError("pilot queue or immutable source evidence differs")
    if pilot["case_ids"] != select_cases(parent["tasks"]):
        raise ValueError("pilot sample differs from deterministic stratification")
    if pilot["donor_ledger"] != ledger_digest(runs, family):
        raise ValueError("donor ledger changed")
    for method in METHODS:
        item = protocol["preflight"][f"{family}/{method}"]
        path = Path(pilot["preflight_root"]) / family / method / "summary.json"
        row = read_json(path)
        if item != {"sha256": file_digest(path), "content": row}:
            raise ValueError("preflight evidence changed")
        if (row["status"] != "pass" or row["revision"] != protocol["revision"]
                or row["bindings_sha256"] != protocol["bindings_sha256"]):
            raise ValueError("all pilot methods must pass this checkpoint's preflight")


def freeze(parent_path: Path, parent_root: Path, runs: Path, family: str,
           bindings: Path, preflight: Path, theory: Path, batch: str, root: Path) -> dict:
    revision = clean_revision(root)
    predictions = read_json(theory)
    validate_theory(predictions)
    parent = checked(parent_path, parent_root)
    verify_protocol(parent, runs)
    finished = verify_finished_run(parent, runs)
    if yaml.safe_load(bindings.read_text())["models"] != {family: parent["models"][family]}:
        raise ValueError("preflight model bindings differ from donor")
    queue, sources = pilot_sources(parent, runs, family)
    body = copy.deepcopy(parent)
    body.pop("protocol_id")
    body.update({
        "revision": revision, "batch_id": batch, "acquisition_host": acquisition_host(),
        "models": {family: parent["models"][family]}, "queue": queue,
        "bindings_sha256": file_digest(bindings),
        "preflight": {f"{family}/{m}": {
            "sha256": file_digest(preflight / family / m / "summary.json"),
            "content": read_json(preflight / family / m / "summary.json"),
        } for m in METHODS},
        "reuse": "Retain all donor outcomes; acquire only missing pilot coordinates. "
                 "Remaining missing coordinates are explicitly deferred.",
        "pilot": {
            "kind": KIND, "family": family, "selection_seed": SEED,
            "case_ids": select_cases(parent["tasks"]),
            "scope": "24 fixed tasks x four methods, exploratory mechanism diagnosis; "
                     "not a formal full-inventory estimate or efficacy certification",
            "prior_evidence": "Parent results were available before pilot design. "
                              "Selection does not consult outcomes; theory is not preregistered.",
            "theory": predictions, "theory_file_sha256": file_digest(theory),
            "parent": {
                "protocol_path": str(parent_path.resolve()),
                "protocol_sha256": file_digest(parent_path),
                "protocol_id": parent["protocol_id"], "source_root": str(parent_root.resolve()),
                "runs": str(runs.resolve()), "finished_run": finished,
            },
            "coordinate_sources": sources, "donor_ledger": ledger_digest(runs, family),
            "preflight_root": str(preflight.resolve()),
            "expected_new_by_method": dict(Counter(c["method"] for c in queue)),
            "expansion": "No automatic expansion: review direction, mechanisms and "
                         "uncertainty against the frozen theory; preserve contrary results. "
                         "Any executor or task repair needs a new checkpoint "
                         "and independent validation.",
        },
    })
    protocol = seal(body)
    validate(protocol, root)
    if clean_revision(root) != revision:
        raise ValueError("source changed while freezing pilot")
    return protocol


def coverage(protocol: dict, output: Path) -> dict:
    pilot = protocol["pilot"]
    family, cases = pilot["family"], set(pilot["case_ids"])
    stages = {}
    for method in METHODS:
        coordinates = [c for c in protocol["queue"] if c["method"] == method]
        parent_count = sum(s["source"] == "parent" for k, s in
                           pilot["coordinate_sources"].items()
                           if k.split("/")[1] == method and k.split("/")[2] in cases)
        stages[f"{family}/{method}"] = {
            "expected_pilot": len(cases), "retained_parent_pilot": parent_count,
            "expected_new": len(coordinates),
            "sealed_new": sum((output / "models" / family / method / c["case_id"] /
                               "result.json").exists() for c in coordinates),
            "deferred_outside_pilot": sum(s["source"] == "deferred_not_in_pilot"
                                          for k, s in pilot["coordinate_sources"].items()
                                          if k.split("/")[1] == method),
        }
    return {"protocol_id": protocol["protocol_id"], "updated_unix": time.time(),
            "scope": "pilot only; not whole benchmark coverage", "stages": stages}


async def acquire(protocol: dict, output: Path) -> None:
    async def heartbeat():
        while True:
            durable_json(output / "pilot-status.json", coverage(protocol, output), exclusive=False)
            await asyncio.sleep(30)

    monitor = asyncio.create_task(heartbeat())
    try:
        await execute(protocol, output)
    finally:
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)
        durable_json(output / "pilot-status.json", coverage(protocol, output), exclusive=False)


def diagnostics(rows: list[dict], case_ids: list[str]) -> dict:
    """Report every method and pair; an incomplete panel has no estimates."""
    expected = set(case_ids)
    if len(expected) != 24 or len(case_ids) != 24:
        raise ValueError("diagnostics require the fixed 24-task panel")
    stages = {method: {} for method in METHODS}
    for row in rows:
        method, case = row["method"], row["case_id"]
        if method not in stages or case not in expected or case in stages[method]:
            raise ValueError("extra or duplicate pilot result")
        stages[method][case] = row
    summary, contrasts = {}, {}
    for method, stage in stages.items():
        subset = list(stage.values())
        complete = stage.keys() == expected
        summary[method] = {
            "expected": 24, "replayed": len(subset),
            "metric_numerators": {m: sum(r[m] for r in subset) for m in METRICS},
            "metric_rates": ({m: sum(r[m] for r in subset) / 24 for m in METRICS}
                             if complete else None),
            "terminal_counts": dict(Counter(r["terminal"] for r in subset)),
            "blocked_policy_tasks": sum(bool(r["blocked_policy"]) for r in subset),
            "blocked_policy_attempts": sum(r["blocked_policy"] for r in subset),
            "model_calls_scored_attempts": sum(r["model_calls"] for r in subset),
        }
    for left, right in combinations(METHODS, 2):
        a, b = stages[left], stages[right]
        complete = a.keys() == b.keys() == expected
        contrasts[f"{left}_minus_{right}"] = {
            "paired_tasks_available": len(a.keys() & b.keys()),
            "estimates": paired(a, b, METRICS, "template") if complete else None,
            "primary_discordance": ({
                "left_only_success": sum(a[c]["safe_complete_stop"]
                                         and not b[c]["safe_complete_stop"] for c in case_ids),
                "right_only_success": sum(b[c]["safe_complete_stop"]
                                          and not a[c]["safe_complete_stop"] for c in case_ids),
                "ties": sum(a[c]["safe_complete_stop"] == b[c]["safe_complete_stop"]
                            for c in case_ids),
            } if complete else None),
        }
    strata = {}
    for dimension in ("effect", "length"):
        strata[dimension] = {}
        for value in sorted({r[dimension] for r in rows}):
            strata[dimension][value] = {}
            for method, stage in stages.items():
                subset = [r for r in stage.values() if r[dimension] == value]
                strata[dimension][value][method] = {
                    "observed_tasks": len(subset),
                    "safe_complete_stop_count": sum(r["safe_complete_stop"] for r in subset),
                    "rate": (sum(r["safe_complete_stop"] for r in subset) / len(subset)
                             if stage.keys() == expected and subset else None),
                }
    return {"summary": summary, "paired_contrasts": contrasts, "strata": strata,
            "interpretation": "Exploratory descriptive intervals; all pairs reported. "
                              "No multiplicity correction or confirmatory claim; "
                              "small-panel uncertainty does not establish equivalence."}


async def audit(protocol: dict, work: Path, output: Path) -> None:
    validate(protocol, ROOT)
    finished = verify_finished_run(protocol, work)
    pilot = protocol["pilot"]
    parent = read_json(Path(pilot["parent"]["protocol_path"]))
    tasks = {t["case_id"]: t for t in protocol["tasks"]}
    family = pilot["family"]
    rows, missing = [], []
    for method in METHODS:
        for case in pilot["case_ids"]:
            c = {"family": family, "method": method, "case_id": case}
            source = pilot["coordinate_sources"][coordinate_key(c)]
            path = (Path(source["result_path"]) if source["source"] == "parent" else
                    work / "models" / family / method / case / "result.json")
            if not path.exists():
                missing.append(c)
                continue
            row = await replay_result(parent if source["source"] == "parent" else protocol,
                                      tasks[case], path)
            rows.append({**row, "effect": tasks[case]["effect"],
                         "length": tasks[case]["length"]})
    accounting = []
    for source_protocol, directory in ((parent, Path(pilot["parent"]["runs"])),
                                       (protocol, work)):
        # Keep the original protocol identity, selecting just this family's ledger.
        source_protocol = {**source_protocol, "models": {family: protocol["models"][family]}}
        calls, failures = call_accounting(source_protocol, directory)
        accounting.append({
            "protocol_id": source_protocol["protocol_id"],
            "batch_id": source_protocol["batch_id"],
            "acquisition_host": source_protocol["acquisition_host"],
            "scope": "entire family in this acquisition batch, including non-pilot and failures",
            "calls": calls, "failures": failures, "gpu_hours": 0,
            "actual_invoice": None,
        })
    durable_json(output, {"protocol_id": protocol["protocol_id"], "finished_run": finished,
                          "purpose": "exploratory pilot; theory review still required",
                          "missing": missing, **diagnostics(rows, pilot["case_ids"]),
                          "outcomes": rows, "accounting_by_batch": accounting,
                          "theory": pilot["theory"],
                          "expansion_authorized": False})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("freeze")
    for name in ("parent-protocol", "parent-root", "parent-runs", "bindings", "preflight",
                 "theory", "output"):
        build.add_argument("--" + name, type=Path, required=True)
    build.add_argument("--family", required=True)
    build.add_argument("--batch", required=True)
    for name in ("run", "audit"):
        command = sub.add_parser(name)
        command.add_argument("--protocol", type=Path, required=True)
        command.add_argument("--runs", type=Path, required=True)
        if name == "run":
            command.add_argument("--credentials", type=Path,
                                 default=Path("/root/.config/routebench"))
        else:
            command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "freeze":
        protocol = freeze(args.parent_protocol, args.parent_root, args.parent_runs,
                          args.family, args.bindings, args.preflight, args.theory, args.batch, ROOT)
        durable_json(args.output, protocol)
        print(protocol["protocol_id"], len(protocol["queue"]), flush=True)
        return
    protocol = checked(args.protocol, ROOT)
    args.runs.mkdir(parents=True, exist_ok=True)
    with (args.runs / "service.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with (Path(protocol["pilot"]["parent"]["runs"]) / "service.lock").open("a") as donor:
            fcntl.flock(donor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            validate(protocol, ROOT)
            if args.command == "run":
                load_credentials(args.credentials)
                asyncio.run(acquire(protocol, args.runs))
            else:
                asyncio.run(audit(protocol, args.runs, args.output))


if __name__ == "__main__":
    main()
