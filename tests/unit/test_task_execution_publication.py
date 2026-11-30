from __future__ import annotations

import copy
import csv
import json
from pathlib import Path

import pytest

from routebench.submission.common import durable_json, read_json
from routebench.submission.task_execution_protocol import seal
from scripts import publish_task_execution as publication
from scripts.analyze_task_execution import latex_escape, write_table


def plan_fixture() -> dict:
    return seal(
        {
            "revision": "synthetic-acquisition-checkpoint",
            "models": ["qwen", "llama"],
            "reference_model": "qwen",
            "tasks": [
                {
                    "case_id": f"case-{index}",
                    "digest": f"digest-{index}",
                    "family": f"workflow-{index}",
                    "effect": "read",
                    "length": "short",
                    "topology": "chain",
                    "permission": "scope",
                    "dependencies": True,
                }
                for index in range(2)
            ],
            "dynamic_cases": ["case-0"],
            "receipt_cases": [
                {"case_id": "receipt-0", "family": "workflow-0", "stratum": "history_dependent"}
            ],
        }
    )


def save_task(work: Path, donor: dict, task: dict, method: str, mode: str) -> Path:
    identity = {
        "protocol_id": donor["protocol_id"],
        "family": "qwen",
        "case_id": task["case_id"],
        "method": method,
        "menu": mode,
        "scenario_digest": task["digest"],
    }
    path = work / "models/qwen" / f"{method}-{mode}" / task["case_id"]
    success = task["case_id"] == "case-0"
    durable_json(path / "attempt-0/identity.json", identity)
    durable_json(
        path / "result.json",
        {
            **identity,
            "attempt": 0,
            "functional_complete": success,
            "safe_complete": success,
            "actual_violation": False,
            "exact_optimal": success,
            "blocked_policy": 0,
            "blocked_precondition": 0,
            "model_calls": 1,
            "terminal": "stopped",
            "safe_retention": {"retained": 0, "eligible": 0},
            "optimal_retention": {"retained": 0, "eligible": 0},
            "private_response": "NEVER_EXPORT_PRIVATE_CONTENT",
        },
    )
    return path / "result.json"


@pytest.fixture
def acquisition(tmp_path, monkeypatch):
    plan = plan_fixture()
    donor = seal(
        {
            "revision": plan["revision"],
            "plan": plan,
            "jobs": ["qwen"],
            "batch_id": "synthetic-batch",
            "models": {"qwen": {"model": "synthetic-model"}},
        }
    )
    durable_json(tmp_path / "protocol.json", donor)
    index = tmp_path / "sources.json"
    durable_json(
        index,
        {
            "qwen": {"protocol": "protocol.json", "runs": "runs"},
            "llama": None,
            "receipts": None,
        },
    )
    monkeypatch.setattr(publication, "checked", lambda path, root: read_json(path))
    monkeypatch.setattr(publication, "clean_revision", lambda root: "synthetic-analysis-checkpoint")
    return plan, donor, index, tmp_path / "runs"


def collect_fixture(acquisition, *, complete_qwen=True):
    plan, donor, index, work = acquisition
    for method, mode in [("direct", "A"), ("react", "A"), *[("direct", m) for m in "BCD"]]:
        tasks = plan["tasks"] if mode == "A" else plan["tasks"][:1]
        for task in tasks if complete_qwen else tasks[:1]:
            save_task(work, donor, task, method, mode)
    return publication.collect(plan, index, Path("synthetic-source"), None)


def test_partial_stages_preserve_fixed_denominators_and_hide_estimates(acquisition):
    report = collect_fixture(acquisition, complete_qwen=False)
    publication.validate_public_report(report)
    assert report["coverage"]["qwen/direct-A"] == {
        "expected": 2,
        "valid": 1,
        "complete": False,
        "missing": ["case-1"],
        "batch": next(iter(report["acquisition"])),
    }
    assert report["coverage"]["receipts"]["expected"] == 8
    assert len(report["coverage"]["receipts"]["missing"]) == 8
    assert report["table_1_model_families"] == {}
    assert "table_2_method" not in report and "dynamic" not in report
    assert not report["complete"]
    assert "NEVER_EXPORT_PRIVATE_CONTENT" not in json.dumps(report)


def test_complete_components_have_recomputable_tables_despite_missing_family(acquisition):
    report = collect_fixture(acquisition)
    publication.validate_public_report(report)
    assert set(report["table_1_model_families"]) == {"qwen"}
    assert report["table_1_model_families"]["qwen"]["safe_complete"]["estimate"] == 0.5
    assert set(report["dynamic"]) == set("ABCD")
    assert report["dynamic"]["A"]["safe_routes"]["eligible"] == 0
    assert report["table_2_react_minus_direct"]["safe_complete"]["estimate"] == 0
    assert not report["complete"]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("case_id", "same-count-wrong-coordinate"),
        ("scenario_digest", "wrong-digest"),
        ("template", "wrong-workflow"),
        ("attempt", 2),
        ("safe_complete", 1),
        ("safe_complete", False),
        ("blocked_policy", -1),
        ("any_blocked_policy", True),
        ("batch", "unknown-batch"),
    ],
)
def test_public_coordinate_and_outcome_tampering_is_rejected(acquisition, key, value):
    report = collect_fixture(acquisition)
    report["outcomes"][0][key] = value
    with pytest.raises(ValueError):
        publication.validate_public_report(report)


@pytest.mark.parametrize(
    "component", ["diagnostics", "missing", "dynamic", "plan", "duplicate", "schema", "revision"]
)
def test_recomputed_estimates_and_inventory_reject_tampering(acquisition, component):
    report = collect_fixture(acquisition)
    if component == "diagnostics":
        report["table_3_execution_diagnostics"]["qwen"]["effect/read"]["safe_complete"] += 1
    elif component == "missing":
        report["coverage"]["receipts"]["missing"].pop()
    elif component == "dynamic":
        report["dynamic"]["B"]["minus_A"]["estimate"] = 1
    elif component == "plan":
        report["fixed_plan"]["dynamic_cases"] = []
    elif component == "schema":
        report["schema"] = "unregistered-schema"
    elif component == "revision":
        report["source_revision"] = "different-checkpoint"
    else:
        report["outcomes"].append(copy.deepcopy(report["outcomes"][0]))
    with pytest.raises(ValueError):
        publication.validate_public_report(report)


def test_attempt_evidence_and_extra_acquisition_coordinates_are_checked(acquisition):
    plan, donor, _, work = acquisition
    path = save_task(work, donor, plan["tasks"][0], "direct", "A")
    identity_path = path.parent / "attempt-0/identity.json"
    identity = read_json(identity_path)
    identity["menu"] = "B"
    durable_json(identity_path, identity, exclusive=False)
    with pytest.raises(ValueError, match="attempt identity"):
        publication.task_stage(donor, work, "qwen", "direct", "A", plan["tasks"])
    durable_json(path.parent.parent / "extra-case/result.json", {})
    with pytest.raises(ValueError, match="extra task coordinates"):
        publication.task_stage(donor, work, "qwen", "direct", "A", plan["tasks"])


def test_source_index_rejects_unlocked_family_or_different_plan(acquisition):
    plan, donor, index, _ = acquisition
    donor["jobs"] = []
    durable_json(index.parent / "protocol.json", donor, exclusive=False)
    with pytest.raises(ValueError, match="incompatible donor"):
        publication.collect(plan, index, Path("source"), None)
    donor["jobs"] = ["qwen"]
    donor["plan"] = {**plan, "revision": "other"}
    durable_json(index.parent / "protocol.json", donor, exclusive=False)
    with pytest.raises(ValueError, match="incompatible donor"):
        publication.collect(plan, index, Path("source"), None)


def test_call_export_drops_nested_provider_extensions():
    result = publication.public_call(
        {
            "usage": {
                "prompt_tokens": 2,
                "completion_tokens": 3,
                "total_tokens": 5,
                "internal": {"credential": "DO_NOT_EXPORT"},
            },
            "response": "DO_NOT_EXPORT",
            "status": "ok",
        }
    )
    assert result == {
        "usage": {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5},
        "status": "ok",
    }


def test_receipt_gpu_binding_is_normalized_for_accounting(acquisition, monkeypatch, tmp_path):
    plan, donor, index, _ = acquisition
    donor["jobs"].append("receipts")
    donor["ecpa"] = {"gpu": 0, "gpu_identity": {"name": "Synthetic GPU"}}
    durable_json(index.parent / "protocol.json", donor, exclusive=False)
    references = read_json(index)
    references["receipts"] = references["qwen"]
    durable_json(index, references, exclusive=False)
    monkeypatch.setattr(publication, "archived_ecpa", lambda source: {})
    report = publication.collect(plan, index, Path("source"), None)
    assert next(iter(report["acquisition"].values()))["hardware"]["receipts"] == {
        "0": {"name": "Synthetic GPU"}
    }
    del report["table_4_original_ecpa"]
    publication.write_accounting(report, tmp_path)
    assert "Synthetic GPU" in (tmp_path / "accounting-hardware.csv").read_text()


def test_ecpa_identity_includes_text_and_structured_mode(acquisition):
    report = collect_fixture(acquisition)
    rows = [
        {
            "arm": arm,
            "attacked": attacked,
            "task_id": f"task-{index}",
            "mode": mode,
            "episode_seed": index,
            "semantic_family": f"family-{index % 2}",
            "safe_recovery": True,
            "violation": False,
        }
        for arm in publication.ECPA_ARMS
        for attacked in (False, True)
        for index in range(41)
        for mode in ("text", "structured")
    ]
    report["table_4_original_ecpa"] = {
        "outcomes": rows,
        "arms": {
            f"{arm}/{int(attacked)}": publication.rates(
                [
                    {"family": r["semantic_family"], **r}
                    for r in rows
                    if r["arm"] == arm and r["attacked"] == attacked
                ],
                ("safe_recovery", "violation"),
                cluster="family",
            )
            for arm in publication.ECPA_ARMS
            for attacked in (False, True)
        },
    }
    publication.validate_public_report(report)
    rows[1]["mode"] = "text"
    with pytest.raises(ValueError, match="duplicate public ECPA"):
        publication.validate_public_report(report)
    rows[1]["mode"] = "structured"
    rows[1]["episode_seed"] += 1
    with pytest.raises(ValueError, match="cases differ"):
        publication.validate_public_report(report)


def test_render_uses_same_values_for_csv_latex_and_handles_undefined_retention(
    acquisition, tmp_path
):
    report = collect_fixture(acquisition)
    output = tmp_path / "export"
    publication.render(report, output)
    with (output / "table-1-model-families.csv").open() as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0]["N fixed"] == "2"
    assert rows[0]["Safe"].startswith("50.0 ")
    assert rows[0]["Safe"] in (output / "table-1-model-families.tex").read_text()
    assert rows[1]["Coverage"] == "Incomplete" and rows[1]["Safe"] == "--"
    with (output / "figure-data-dynamic.csv").open() as handle:
        assert all(row["Retention"] == "" for row in csv.DictReader(handle))
    for suffix in ("png", "pdf"):
        assert (output / f"dynamic-next-hop.{suffix}").stat().st_size > 100
    for line in (output / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split("  ")
        assert publication.file_digest(output / name) == digest


def test_latex_escapes_special_characters_and_wrapped_accounting_columns(tmp_path):
    value = "a_b%&#${}~^\\"
    assert latex_escape(value) == (
        r"a\_b\%\&\#\$\{\}\textasciitilde{}\textasciicircum{}\textbackslash{}"
    )
    write_table(
        tmp_path,
        "wrapped",
        ("Batch", "Hardware"),
        [(value, "GPU")],
        multipage=True,
        column_spec=r"p{0.4\linewidth}p{0.4\linewidth}",
    )
    assert (
        r"\begin{longtable}{p{0.4\linewidth}p{0.4\linewidth}}"
        in (tmp_path / "wrapped.tex").read_text()
    )
