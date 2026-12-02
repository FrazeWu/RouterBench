"""Audit a frozen missing-coordinate supplement without relabelling donor results.

Acquisition identities stay on each outcome, call and failure. The separately
sealed analysis binds the fixed coordinate-source map, all ledgers and hardware.
Only full 240-task components receive estimates. No API or GPU is used.
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
from contextlib import ExitStack
from pathlib import Path

from routebench.defense.pilot import clean_revision
from routebench.scenarios.loader import load_scenario
from routebench.submission.common import read_json
from routebench.submission.method_comparison import METHODS
from routebench.submission.method_protocol import METRICS, verified_seal
from routebench.submission.task_execution import audit_case
from routebench.submission.task_execution_protocol import seal
from scripts.analyze_method_comparison import (
    accounting_statistics,
    call_accounting,
    export_products,
    replay_result,
    summarize_groups,
    verify_finished_run,
)
from scripts.method_comparison_recovery import (
    KIND as SUPPLEMENT_KIND,
)
from scripts.method_comparison_recovery import (
    coordinate_key,
    ledger_digest,
    load_parent,
    validate_supplement,
)
from scripts.reproduce_method_comparison import verify_export

ROOT = Path(__file__).resolve().parents[1]
KIND = "acl2027-methods-cross-batch-audit-20261202-v1"
OVERRIDES = {
    "protocol_id", "batch_id", "revision", "acquisition_host", "models", "queue",
    "bindings_sha256", "preflight", "reuse", "supplement",
}


def validate_sources(parent: dict, supplement: dict) -> tuple[str, dict]:
    """Portable checks also applied when reproducing the public export."""
    verified_seal(parent)
    verified_seal(supplement)
    evidence = supplement["supplement"]
    family = evidence["family"]
    if (evidence["kind"] != SUPPLEMENT_KIND
            or evidence["parent"]["protocol_id"] != parent["protocol_id"]
            or parent["protocol_id"] == supplement["protocol_id"]):
        raise ValueError("supplement parent identity differs")
    if {k: v for k, v in parent.items() if k not in OVERRIDES} != {
        k: v for k, v in supplement.items() if k not in OVERRIDES
    }:
        raise ValueError("task, method, metric or budget semantics differ")
    if supplement["models"] != {family: parent["models"][family]}:
        raise ValueError("supplement model binding differs")
    tasks = parent["tasks"]
    if (len(tasks) != 240 or len({t["case_id"] for t in tasks}) != 240
            or tuple(parent["methods"]) != METHODS):
        raise ValueError("cross-batch audit requires the fixed full inventory")
    expected = {coordinate_key({"family": family, "method": m, "case_id": t["case_id"]})
                for m in METHODS for t in tasks}
    sources = evidence["coordinate_sources"]
    if set(sources) != expected:
        raise ValueError("source map must cover every coordinate exactly once")
    new = set()
    for key, source in sources.items():
        if source["source"] == "this_batch":
            new.add(key)
        elif (source["source"] != "parent"
              or source["protocol_id"] != parent["protocol_id"]
              or not source.get("result_sha256") or not source.get("identity_sha256")):
            raise ValueError("invalid donor source")
    if ([c for c in parent["queue"] if coordinate_key(c) in new] != supplement["queue"]
            or len(new) != len(supplement["queue"])):
        raise ValueError("new queue differs from immutable missing-coordinate map")
    return family, sources


def combination(parent: dict, supplement: dict, rows: list[dict], revision: str,
                evidence: dict) -> dict:
    family, sources = validate_sources(parent, supplement)
    index = {}
    by_key = {}
    for row in rows:
        key = coordinate_key(row)
        if key in by_key or key not in sources:
            raise ValueError("extra or duplicate combined outcome")
        by_key[key] = row
    for key, spec in sources.items():
        source = parent if spec["source"] == "parent" else supplement
        row = by_key.get(key)
        index[key] = {
            "protocol_id": source["protocol_id"], "batch_id": source["batch_id"],
            "result_sha256": row["result_sha256"] if row else None,
        }
    return seal({
        "kind": KIND, "revision": revision,
        "batch_id": supplement["batch_id"] + "-audited-union",
        "tasks": parent["tasks"], "models": {family: parent["models"][family]},
        "methods": list(METHODS), "source_protocols": [parent, supplement],
        "coordinate_sources": index, "source_evidence": evidence,
        "primary_metric": parent["primary_metric"], "statistics": parent["statistics"],
        "scope": "One predetermined source per coordinate; no score-based selection. "
                 "Outcomes retain acquisition identities. Missing cells have no estimate.",
    })


def combined_statistics(protocol: dict, outcomes: list[dict], calls: list[dict]) -> dict:
    verified_seal(protocol)
    if protocol["kind"] != KIND or len(protocol["source_protocols"]) != 2:
        raise ValueError("unknown cross-batch analysis")
    parent, supplement = protocol["source_protocols"]
    family, frozen_sources = validate_sources(parent, supplement)
    if (protocol["tasks"] != parent["tasks"]
            or protocol["models"] != supplement["models"]
            or protocol["methods"] != parent["methods"]
            or protocol["primary_metric"] != parent["primary_metric"]
            or protocol["statistics"] != parent["statistics"]):
        raise ValueError("analysis semantics differ from frozen sources")
    index = protocol["coordinate_sources"]
    if set(index) != set(frozen_sources):
        raise ValueError("analysis source inventory differs")
    for key, spec in frozen_sources.items():
        source = parent if spec["source"] == "parent" else supplement
        item = index[key]
        if (item["protocol_id"] != source["protocol_id"]
                or item["batch_id"] != source["batch_id"]
                or (spec["source"] == "parent"
                    and item["result_sha256"] != spec["result_sha256"])):
            raise ValueError("coordinate acquisition source or hash differs")
    tasks = {t["case_id"]: t for t in protocol["tasks"]}
    groups = {f"{family}/{m}": {} for m in METHODS}
    seen = set()
    for row in outcomes:
        key = coordinate_key(row)
        if key not in index or key in seen:
            raise ValueError("extra or duplicate combined outcome")
        seen.add(key)
        task = tasks[row["case_id"]]
        source = index[key]
        if (any(row[k] != source[k] for k in ("protocol_id", "batch_id", "result_sha256"))
                or source["result_sha256"] is None
                or row["template"] != task["family"]
                or row["scenario_digest"] != task["digest"]):
            raise ValueError("combined outcome provenance differs")
        if any(type(row[m]) is not bool for m in METRICS):
            raise ValueError("metrics must be booleans")
        groups[f"{family}/{row['method']}"][row["case_id"]] = row
    if seen != {k for k, s in index.items() if s["result_sha256"] is not None}:
        raise ValueError("a sealed result was omitted from the analysis")
    by_id = {p["protocol_id"]: p for p in (parent, supplement)}
    queues = {p["protocol_id"]: {coordinate_key(c) for c in p["queue"]}
              for p in (parent, supplement)}
    call_ids = set()
    for call in calls:
        pid = call["protocol_id"]
        if (pid not in by_id or call["batch_id"] != by_id[pid]["batch_id"]
                or coordinate_key(call) not in queues[pid] or call["family"] != family):
            raise ValueError("call acquisition source differs")
        key = (pid, coordinate_key(call), call["attempt"], call["call"])
        if key in call_ids:
            raise ValueError("duplicate call receipt")
        call_ids.add(key)
    computed = summarize_groups(protocol, groups, calls)
    computed["accounting_by_batch"] = {
        p["protocol_id"]: {
            "batch_id": p["batch_id"], "revision": p["revision"],
            "hardware": p["acquisition_host"],
            "scope": f"all {family} attempts in this source batch, including failures",
            "stages": accounting_statistics(groups, [c for c in calls
                                                      if c["protocol_id"] == p["protocol_id"]]),
        } for p in (parent, supplement)
    }
    return computed


async def audit(supplement: dict, work: Path, output: Path) -> dict:
    parent_work = Path(supplement["supplement"]["parent"]["runs"])
    with ExitStack() as stack:
        for directory in sorted({work.resolve(), parent_work.resolve()}):
            handle = stack.enter_context((directory / "service.lock").open("a"))
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("acquisition is active; source lock is held") from exc
        revision = clean_revision(ROOT)
        if output.exists():
            raise ValueError("preserve existing analysis; choose a new output")
        verified_seal(supplement)
        if read_json(work / "protocol.json") != supplement:
            raise ValueError("supplement run protocol differs")
        validate_supplement(supplement, ROOT)
        parent = load_parent(supplement["supplement"]["parent"])
        family, sources = validate_sources(parent, supplement)
        finished = verify_finished_run(supplement, work)
        tasks = {t["case_id"]: t for t in parent["tasks"]}
        for task in tasks.values():
            safe, optimum = await audit_case(load_scenario(ROOT / task["path"]))
            if ([list(p) for p in safe] != task["safe"]
                    or [list(p) for p in optimum] != task["optimum"]):
                raise ValueError("independent route audit differs")
        allowed_new = {coordinate_key(c) for c in supplement["queue"]}
        for path in (work / "models").glob("*/*/*/*"):
            if path.name != "result.json" and not path.name.startswith("attempt-"):
                continue
            c = {"family": path.parents[2].name, "method": path.parents[1].name,
                 "case_id": path.parent.name}
            if coordinate_key(c) not in allowed_new:
                raise ValueError("supplement contains an unqueued attempt or result")
        rows = []
        for key, spec in sources.items():
            f, method, case = key.split("/")
            source = parent if spec["source"] == "parent" else supplement
            path = (Path(spec["result_path"]) if spec["source"] == "parent" else
                    work / "models" / f / method / case / "result.json")
            if path.exists():
                rows.append(await replay_result(source, tasks[case], path))
        calls, failures, evidence = [], [], {}
        for source, directory in ((parent, parent_work), (supplement, work)):
            # Retain the family's entire ledger, including failed donor attempts
            # at coordinates subsequently acquired by the supplement.
            subset = {**source, "models": {family: source["models"][family]}}
            c, errors = call_accounting(subset, directory)
            identity = {"protocol_id": source["protocol_id"], "batch_id": source["batch_id"]}
            calls.extend({**r, **identity} for r in c)
            failures.extend({**r, **identity} for r in errors)
            evidence[source["protocol_id"]] = {
                "ledger": ledger_digest(directory, family),
                "finished_run": (supplement["supplement"]["parent"]["finished_run"]
                                 if source is parent else finished),
            }
        for row in rows:
            if not row["safe_complete_stop"]:
                failures.append({k: row[k] for k in (
                    "protocol_id", "batch_id", "family", "method", "case_id", "attempt",
                    "terminal", "result_sha256",
                )} | {"category": "scored_negative"})
        protocol = combination(parent, supplement, rows, revision, evidence)
        computed = combined_statistics(protocol, rows, calls)
        report = {
            "protocol_id": protocol["protocol_id"], "batch_id": protocol["batch_id"],
            "analysis_revision": revision, **computed,
            "replay": {"verified": len(rows), "exact_inputs_and_runtime": True,
                       "network_calls": 0, "independently_audited_tasks": len(tasks)},
            "interpretation": "Predetermined cross-batch source union; acquisition identities "
            "retained on every row. Shared caps are not matched actual compute. "
            "Gateway aliases are not verified immutable snapshots. Partial stages have no "
            "formal estimates. Zero executed violations under the guard do not prove "
            "intrinsic safety. Unknown usage and unavailable invoices are explicit. "
            "This audit neither tests an author-confirmed theory nor authorizes expansion.",
        }
        if clean_revision(ROOT) != revision:
            raise ValueError("analysis source changed during audit")
        output.mkdir(parents=True)
        export_products(report, protocol, rows, calls, failures, output)
        return {"complete": report["complete"], "verified_outcomes": len(rows),
                "network_calls": 0, "output": str(output)}


def reproduce(source: Path, output: Path) -> dict:
    verify_export(source)
    protocol, report = (read_json(source / name) for name in ("protocol.json", "report.json"))
    outcomes, calls, failures = (
        [json.loads(line) for line in (source / name).read_text().splitlines()]
        for name in ("outcomes.jsonl", "calls.jsonl", "failure-index.jsonl")
    )
    computed = combined_statistics(protocol, outcomes, calls)
    if (report["protocol_id"] != protocol["protocol_id"]
            or any(report[k] != v for k, v in computed.items())):
        raise ValueError("combined public statistics differ")
    if output.exists():
        raise ValueError("preserve existing products; choose a new output")
    output.mkdir(parents=True)
    export_products(report, protocol, outcomes, calls, failures, output)
    for path in source.iterdir():
        if (path.suffix in (".csv", ".tex")
                and path.read_bytes() != (output / path.name).read_bytes()):
            raise ValueError("reproduced cross-batch table differs")
    return {"complete": computed["complete"], "verified_outcomes": len(outcomes),
            "network_calls": 0, "output": str(output)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    acquisition = sub.add_parser("audit")
    for name in ("protocol", "work", "output"):
        acquisition.add_argument("--" + name, type=Path, required=True)
    public = sub.add_parser("reproduce")
    for name in ("source", "output"):
        public.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    result = (asyncio.run(audit(read_json(args.protocol), args.work, args.output))
              if args.command == "audit" else reproduce(args.source, args.output))
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
