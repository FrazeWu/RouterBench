from __future__ import annotations

import copy
import json

import pytest

from routebench.submission.method_protocol import METRICS
from routebench.submission.task_execution_protocol import seal
from scripts import analyze_method_comparison as analysis
from scripts.paper_methods import (
    COMPATIBILITY_FIELDS,
    attach_methods,
    compatible_methods,
    validate_methods,
)
from scripts.render_paper_results import paper_readme, parse_methods


@pytest.fixture
def exported(tmp_path, monkeypatch):
    tasks = [{"case_id": f"task-{i}", "family": f"workflow-{i}", "digest": str(i)}
             for i in range(2)]
    protocol = {key: "shared" for key in COMPATIBILITY_FIELDS}
    protocol.update(batch_id="synthetic", revision="acquisition-revision", tasks=tasks,
                    parent={"protocol_id": "fixed-parent"}, menu="A", presentation_seed=1701,
                    primary_metric="safe_complete_stop", models={"gpt": {}},
                    statistics={"cluster": "workflow template"})
    protocol = seal(protocol)
    rows = [{"family": "gpt", "method": method, "case_id": task["case_id"],
             "protocol_id": protocol["protocol_id"], "batch_id": protocol["batch_id"],
             "template": task["family"], "scenario_digest": task["digest"],
             "terminal": "explicit_stop", **dict.fromkeys(METRICS, False)}
            for method in ("direct", "react") for task in tasks]
    rows[0]["safe_complete_stop"] = True
    report = {"protocol_id": protocol["protocol_id"], "batch_id": protocol["batch_id"],
              "acquisition_revision": protocol["revision"], "analysis_revision": "analysis",
              "primary": protocol["primary_metric"], "statistics": protocol["statistics"],
              "hardware": {"gpu": None}, "replay": {
                  "verified": len(rows), "independently_audited_tasks": len(tasks),
                  "network_calls": 0, "exact_inputs_and_runtime": True},
              **analysis.statistics(protocol, rows, [])}
    # Figure behavior is covered separately; this fixture exercises sealed data/tables.
    monkeypatch.setattr(analysis, "render_figures", lambda *args: None)
    source = tmp_path / "source"
    source.mkdir()
    analysis.export_products(report, protocol, rows, [], [], source)
    (source / "acquisition-source.tar.gz").write_bytes(b"synthetic source archive")
    base = {"plan_id": "fixed-parent", "fixed_plan": {
        "tasks": tasks, "presentation_seed": 1701}}
    return base, source, protocol, report


def reseal(source):
    (source / "manifest.json").unlink()
    analysis.seal_exports(source)


def test_methods_exact_plan_and_partial_denominators(exported):
    base, source, protocol, report = exported
    assert validate_methods(base, source) == (protocol, report)
    assert report["estimates"]["gpt/direct"]["safe_complete_stop"]["denominator"] == 2
    assert "gpt/plan_solve" not in report["estimates"]
    changed = copy.deepcopy(base)
    changed["fixed_plan"]["tasks"][0]["digest"] = "different input"
    with pytest.raises(ValueError, match="fixed task plan"):
        validate_methods(changed, source)


@pytest.mark.parametrize("field,value", [("network_calls", 1), ("verified", 0),
    ("exact_inputs_and_runtime", False), ("independently_audited_tasks", 1)])
def test_unverified_replay_rejected_even_if_resealed(exported, field, value):
    base, source, _, report = exported
    report["replay"][field] = value
    (source / "report.json").write_text(json.dumps(report))
    reseal(source)
    with pytest.raises(ValueError, match="audit evidence"):
        validate_methods(base, source)


def test_hash_and_required_manifest_coverage(exported):
    base, source, _, _ = exported
    manifest = json.loads((source / "manifest.json").read_text())
    del manifest["files"]["calls.jsonl"]
    from routebench.defense.contracts import content_hash
    manifest["seal"] = content_hash(manifest["files"])
    (source / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="sealed required"):
        validate_methods(base, source)


def test_overlap_and_changed_budgets_rejected(exported):
    _, _, protocol, report = exported
    with pytest.raises(ValueError, match="overlapping"):
        compatible_methods([(protocol, report), (protocol, report)])
    changed = copy.deepcopy(protocol)
    changed["model_call_limit"] = 999
    with pytest.raises(ValueError, match="incompatible"):
        compatible_methods([(protocol, report), (changed, report)])


def test_unified_tables_preserve_evidence_and_undefined_partial(exported, tmp_path):
    base, source, _, _ = exported
    output = tmp_path / "paper"
    (output / "tables").mkdir(parents=True)
    (output / "figures").mkdir()
    summary = attach_methods(base, {"first": source}, output)
    target = output / "data/methods/first"
    assert (target / "manifest.json").read_bytes() == (source / "manifest.json").read_bytes()
    assert summary["coverage"]["gpt/direct"]["complete"]
    assert not summary["complete"]
    assert summary["stage_sources"]["gpt/react"] == "first"
    assert "undefined (partial)" in (output / "tables/table-2-methods.csv").read_text()
    assert (output / "figures/methods-primary.pdf").read_bytes().startswith(b"%PDF-")
    # Reassembly from the bundled components retains original source manifest provenance.
    again = tmp_path / "again"
    (again / "tables").mkdir(parents=True)
    (again / "figures").mkdir()
    assert attach_methods(base, {"first": target}, again) == summary


def test_safe_unique_cli_components(tmp_path):
    assert parse_methods([f"claude={tmp_path}"]) == {"claude": tmp_path}
    for arguments in (["no-equals"], ["../bad=/tmp"], ["a="], ["x=/a", "x=/b"]):
        with pytest.raises(ValueError):
            parse_methods(arguments)


def test_readme_uses_actual_coverage_and_keeps_statistical_caveats(exported):
    base, _, _, report = exported
    base.update(families=["gpt", "kimi"], coverage={
        "gpt/direct-A": {"valid": 1, "expected": 2},
        "kimi/direct-A": {"valid": 0, "expected": 2}})
    text = paper_readme(base, {"gpt": [1, 2]}, report)
    assert "2/2" in text and "0/2" in text
    assert "147/240" not in text and "8/240" not in text
    assert "## 数据和统计" in text and "workflow template" in text
    assert "不能声称全部实验或 E7 完成" in text
    assert "四方法交互适配" in text
