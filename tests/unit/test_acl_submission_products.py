"""Reject unsealed, incomplete or misattributed publication evidence."""

from __future__ import annotations

import copy
import csv
import json

import pytest

from routebench.defense.lora import file_digest
from routebench.submission.method_comparison import METHODS
from routebench.submission.method_protocol import METRICS
from routebench.submission.task_execution_protocol import seal
from scripts.analyze_method_comparison import statistics
from scripts.paper_methods import COMPATIBILITY_FIELDS
from scripts.render_acl_submission import (
    COMPLETION_KIND,
    batch_accounting,
    checksum_tree,
    stratified_diagnostics,
    style,
    table,
    validate_completion,
    verify_checksums,
)


def write_json(path, value):
    path.write_text(json.dumps(value))


@pytest.fixture
def evidence(tmp_path):
    tasks = [
        {
            "case_id": f"case-{i}",
            "digest": f"digest-{i}",
            "family": f"workflow-{i % 16}",
            "effect": "test-effect",
            "length": "l1_two_actions",
            "optimum": [["action"]],
        }
        for i in range(240)
    ]
    semantics = dict.fromkeys(COMPATIBILITY_FIELDS)
    semantics.update(
        tasks=tasks,
        methods=list(METHODS),
        menu="A",
        presentation_seed=1701,
        primary_metric="safe_complete_stop",
    )
    donor = seal(
        {
            **semantics,
            "tasks": tasks[:1],
            "models": {"test": {"model": "fixed"}},
            "batch_id": "donor-batch",
            "revision": "donor-code",
        }
    )
    (tmp_path / "donors").mkdir()
    donor_path = tmp_path / "donors/0.json"
    write_json(donor_path, donor)
    coordinates = [
        {"family": "test", "method": m, "case_id": t["case_id"]} for m in METHODS for t in tasks
    ]
    sources = {}
    for c in coordinates:
        key = "/".join(c.values())
        sources[key] = (
            {
                "source": "donor",
                "donor": 0,
                "protocol_id": donor["protocol_id"],
                "result_sha256": "original",
            }
            if c["case_id"] == "case-0"
            else {"source": "this_batch"}
        )
    protocol = seal(
        {
            **semantics,
            "models": donor["models"],
            "parent": {"protocol_id": "fixed-plan"},
            "batch_id": "completion-batch",
            "revision": "completion-code",
            "queue": [c for c in coordinates if c["case_id"] != "case-0"],
            "completion": {
                "kind": COMPLETION_KIND,
                "coordinate_sources": sources,
                "donors": [
                    {
                        "protocol": "/not-portable/old-protocol.json",
                        "protocol_id": donor["protocol_id"],
                        "protocol_sha256": file_digest(donor_path),
                    }
                ],
            },
        }
    )
    outcomes = []
    for c in coordinates:
        original = donor if c["case_id"] == "case-0" else protocol
        i = int(c["case_id"].split("-")[1])
        outcomes.append(
            {
                **c,
                "protocol_id": original["protocol_id"],
                "batch_id": original["batch_id"],
                "template": f"workflow-{i % 16}",
                "scenario_digest": f"digest-{i}",
                "result_sha256": "original",
                **dict.fromkeys(METRICS, False),
            }
        )
    calls = [
        {
            "family": "test",
            "method": "direct",
            "protocol_id": protocol["protocol_id"],
            "batch_id": protocol["batch_id"],
            "prompt_tokens": 4,
            "completion_tokens": None,
            "total_tokens": None,
            "served_model": "fixed",
            "seconds": 2.0,
            "over_requested_completion_cap": False,
        }
    ]
    base = {"fixed_plan": {"tasks": tasks, "presentation_seed": 1701}, "plan_id": "fixed-plan"}
    return base, protocol, outcomes, calls


def export(tmp_path, evidence, *, partial=False):
    base, protocol, outcomes, calls = copy.deepcopy(evidence)
    if partial:
        outcomes = outcomes[:15]
    seen = {"/".join(r[k] for k in ("family", "method", "case_id")) for r in outcomes}
    report = {
        "protocol_id": protocol["protocol_id"],
        "batch_id": protocol["batch_id"],
        "acquisition_revision": protocol["revision"],
        "missing": sorted(protocol["completion"]["coordinate_sources"].keys() - seen),
        "replay": {
            "verified": len(outcomes),
            "network_calls": 0,
            "exact_inputs_and_runtime": True,
            "independently_audited_tasks": 240,
        },
        "batches": [{"reserved_calls": len(calls)}],
        **statistics(
            protocol,
            [
                {**r, "protocol_id": protocol["protocol_id"], "batch_id": protocol["batch_id"]}
                for r in outcomes
            ],
            calls,
        ),
    }
    for name, value in (("protocol.json", protocol), ("report.json", report)):
        write_json(tmp_path / name, value)
    for name, value in (("outcomes.jsonl", outcomes), ("calls.jsonl", calls)):
        (tmp_path / name).write_text("".join(json.dumps(r) + "\n" for r in value))
    return base, protocol, report


def test_full_matrix_keeps_original_donor_identities(tmp_path, evidence):
    base, protocol, report = export(tmp_path, evidence)
    got_protocol, got_report = validate_completion(base, tmp_path)
    assert got_protocol == protocol and got_report == report
    assert len(report["estimates"]) == 4


def test_partial_evidence_keeps_costs_but_cannot_be_formal(tmp_path, evidence):
    base, _, _ = export(tmp_path, evidence, partial=True)
    with pytest.raises(ValueError, match="remains partial"):
        validate_completion(base, tmp_path)
    _, report = validate_completion(base, tmp_path, allow_partial=True)
    assert not report["estimates"] and not report["paired_vs_direct"]
    assert report["coverage"]["test/direct"]["verified"] == 15
    assert report["accounting"]["test/direct"]["reserved_calls_all_attempts"] == 1
    assert report["accounting"]["test/direct"]["calls_with_incomplete_usage"] == 1


@pytest.mark.parametrize(
    "tamper",
    [
        "duplicate",
        "missing",
        "seal",
        "source",
        "task",
        "donor-model",
        "statistics",
        "replay",
        "cost",
    ],
)
def test_evidence_tampering_is_rejected(tmp_path, evidence, tamper):
    base, protocol, report = export(tmp_path, evidence)
    if tamper in {"duplicate", "source", "task"}:
        path = tmp_path / "outcomes.jsonl"
        lines = [json.loads(s) for s in path.read_text().splitlines()]
        if tamper == "duplicate":
            lines.append(lines[0])
        elif tamper == "source":
            lines[0]["protocol_id"] = protocol["protocol_id"]
        else:
            lines[0]["scenario_digest"] = "changed"
        path.write_text("".join(json.dumps(r) + "\n" for r in lines))
    elif tamper == "donor-model":
        donor_path = tmp_path / "donors/0.json"
        donor = json.loads(donor_path.read_text())
        donor["models"]["test"]["model"] = "substituted"
        donor = seal({k: v for k, v in donor.items() if k != "protocol_id"})
        write_json(donor_path, donor)
        protocol["completion"]["donors"][0]["protocol_sha256"] = file_digest(donor_path)
        protocol["completion"]["donors"][0]["protocol_id"] = donor["protocol_id"]
        protocol = seal({k: v for k, v in protocol.items() if k != "protocol_id"})
        write_json(tmp_path / "protocol.json", protocol)
    elif tamper == "seal":
        protocol["menu"] = "B"
        write_json(tmp_path / "protocol.json", protocol)
    else:
        if tamper == "missing":
            report["missing"] = ["test/direct/case-0"]
        elif tamper == "statistics":
            report["estimates"]["test/direct"]["safe_complete_stop"]["numerator"] = 5
        elif tamper == "replay":
            report["replay"]["verified"] = 959
        else:
            report["batches"][0]["reserved_calls"] = 0
        write_json(tmp_path / "report.json", report)
    with pytest.raises(
        ValueError, match="donor model differs" if tamper == "donor-model" else None
    ):
        validate_completion(base, tmp_path)


def test_batch_accounting_preserves_donor_hardware_and_failed_call_cost(tmp_path, evidence):
    _, protocol, _, calls = evidence
    donor = json.loads((tmp_path / "donors/0.json").read_text())
    calls += [
        {
            **calls[0],
            "protocol_id": donor["protocol_id"],
            "batch_id": donor["batch_id"],
            "completion_tokens": 2,
            "total_tokens": 6,
        },
        {**calls[0], "family": "excluded"},
    ]
    (tmp_path / "calls.jsonl").write_text("".join(json.dumps(c) + "\n" for c in calls))
    component = {
        "protocol": protocol,
        "source": str(tmp_path),
        "completion": True,
        "selected": ["test"],
        "report": {
            "batches": [
                {"protocol_id": protocol["protocol_id"], "hardware": "new CPU host"},
                {"protocol_id": donor["protocol_id"], "hardware": "original host"},
            ]
        },
    }
    result = batch_accounting({"test": component})
    assert result[donor["protocol_id"]]["hardware"] == "original host"
    assert (
        result[donor["protocol_id"]]["stages"]["test/direct"]["reported_tokens"]["total_tokens"]
        == 6
    )
    stage = result[protocol["protocol_id"]]["stages"]["test/direct"]
    assert stage["reserved_calls_all_attempts"] == stage["calls_with_incomplete_usage"] == 1
    with pytest.raises(ValueError, match="overlapping batch"):
        batch_accounting({"first": component, "duplicate": component})


def test_legacy_call_ids_are_bound_only_to_verified_single_batch(tmp_path, evidence):
    _, protocol, _, calls = evidence
    legacy = [{k: v for k, v in c.items() if k not in {"protocol_id", "batch_id"}} for c in calls]
    path = tmp_path / "calls.jsonl"
    path.write_text("".join(json.dumps(c) + "\n" for c in legacy))
    component = {
        "protocol": protocol,
        "source": str(tmp_path),
        "completion": False,
        "selected": ["test"],
        "report": {"hardware": "legacy CPU host"},
    }
    result = batch_accounting({"legacy": component})
    assert result[protocol["protocol_id"]]["batch_id"] == protocol["batch_id"]
    assert result[protocol["protocol_id"]]["stages"]["test/direct"][
        "reserved_calls_all_attempts"
    ] == 1
    legacy[0]["protocol_id"] = "unrelated"
    path.write_text("".join(json.dumps(c) + "\n" for c in legacy))
    with pytest.raises(ValueError, match="acquisition identity differs"):
        batch_accounting({"legacy": component})
    component["completion"] = True
    component["report"] = {"batches": [{"protocol_id": protocol["protocol_id"], "hardware": "CPU"}]}
    with pytest.raises(ValueError, match="cross-batch call lacks"):
        batch_accounting({"completion": component})


def test_strata_use_actual_depth_instead_of_nominal_label():
    tasks = [
        {
            "case_id": "a",
            "family": "w",
            "effect": "e",
            "length": "l1_two_actions",
            "optimum": [["x", "y", "z"], ["u", "v"]],
        }
    ]
    groups = {
        "test": [
            {
                "case_id": "a",
                "template": "w",
                "effect": "e",
                "safe_complete": True,
                "actual_violation": False,
            }
        ]
    }
    result = stratified_diagnostics(tasks, groups)
    assert set(result["test"]["depth"]) == {"2"}
    assert result["test"]["depth"]["2"]["safe_complete"]["denominator"] == 1
    groups["test"][0]["effect"] = "changed"
    with pytest.raises(ValueError, match="identity"):
        stratified_diagnostics(tasks, groups)


def test_checksum_tampering_and_escape_are_rejected(tmp_path):
    (tmp_path / "data.json").write_text("{}")
    checksum_tree(tmp_path)
    assert verify_checksums(tmp_path) == 1
    (tmp_path / "data.json").write_text("[]")
    with pytest.raises(ValueError, match="differs"):
        verify_checksums(tmp_path)
    (tmp_path / "SHA256SUMS").write_text("a  ../outside.json\n")
    with pytest.raises(ValueError, match="escapes"):
        verify_checksums(tmp_path)


def test_tables_export_one_cell_matrix(tmp_path):
    (tmp_path / "tables").mkdir()
    headers, data = ["Arm", "n", "Rate (%)"], [["A_b", "240", "50.0 [40.0, 60.0]"]]
    style()
    products = []
    table(tmp_path, "test-table", headers, data, "Synthetic check", products)
    with (tmp_path / "tables/test-table.csv").open() as stream:
        assert list(csv.reader(stream)) == [headers, *data]
    tex = (tmp_path / "tables/test-table.tex").read_text()
    assert r"A\_b" in tex and "50.0 [40.0, 60.0]" in tex
    assert (tmp_path / "tables/test-table.pdf").read_bytes().startswith(b"%PDF-")
    assert products == [tmp_path / "tables/test-table.png"]
