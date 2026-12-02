from __future__ import annotations

import copy
import json

import pytest

from routebench.defense.contracts import content_hash
from routebench.submission.method_comparison import METHODS
from routebench.submission.method_protocol import METRICS
from routebench.submission.task_execution_protocol import seal
from scripts import analyze_method_comparison as analysis
from scripts.analyze_method_supplement import combination, combined_statistics
from scripts.method_comparison_recovery import KIND, coordinate_key
from scripts.paper_methods import (
    COMPATIBILITY_FIELDS,
    attach_methods,
    compatible_methods,
    select_families,
    validate_methods,
)
from scripts.render_paper_results import (
    assemble,
    paper_readme,
    parse_method_families,
    parse_methods,
)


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


def test_explicit_family_cli_is_safe_and_preserves_order(tmp_path):
    assert parse_method_families(["donor=flash,gemini", "union=gpt"]) == {
        "donor": ["flash", "gemini"], "union": ["gpt"]}
    for arguments in (["donor"], ["donor="], ["=gpt"], ["../donor=gpt"],
                      ["donor=gpt,gpt"], ["donor=gpt", "donor=flash"], ["donor=gpt/x"]):
        with pytest.raises(ValueError):
            parse_method_families(arguments)
    with pytest.raises(ValueError, match="unknown component"):
        assemble(tmp_path / "base", {}, tmp_path / "output", method_families={"absent": ["gpt"]})


@pytest.fixture
def multi_family(exported):
    base, source, protocol, report = exported
    protocol = seal({**{k: v for k, v in protocol.items() if k != "protocol_id"},
                     "models": {"gpt": {}, "flash": {}}})
    original = [json.loads(line) for line in (source / "outcomes.jsonl").read_text().splitlines()]
    rows = [{**row, "family": family, "protocol_id": protocol["protocol_id"]}
            for family in protocol["models"] for row in original]
    calls = [{"family": family, "method": "direct", "prompt_tokens": 20,
              "completion_tokens": 10, "total_tokens": 30,
              "over_requested_completion_cap": False, "served_model": "synthetic",
              "seconds": 1} for family in ("gpt", "flash", "flash")]
    report = {**report, "protocol_id": protocol["protocol_id"],
              "replay": {**report["replay"], "verified": len(rows)},
              **analysis.statistics(protocol, rows, calls)}
    archive = (source / "acquisition-source.tar.gz").read_bytes()
    source = source.parent / "multi-family"
    source.mkdir()
    analysis.export_products(report, protocol, rows, calls, [], source)
    (source / "acquisition-source.tar.gz").write_bytes(archive)
    return base, source, protocol, report


def test_family_selection_is_explicit_and_keeps_full_sealed_evidence(multi_family, tmp_path):
    base, source, _, _ = multi_family
    output = tmp_path / "paper-selected"
    (output / "tables").mkdir(parents=True)
    (output / "figures").mkdir()
    selected = {"old": ["flash"], "other": ["gpt"]}
    summary = attach_methods(base, {"old": source, "other": source}, output, selected)
    assert len(summary["coverage"]) == 8
    assert summary["components"]["old"]["included_families"] == ["flash"]
    assert summary["stage_sources"]["gpt/direct"] == "other"
    assert summary["stage_sources"]["flash/direct"] == "old"
    assert sum(c["reserved_calls_all_attempts"] for c in summary["accounting"].values()) == 3
    for name in selected:
        target = output / "data/methods" / name
        for filename in ("manifest.json", "outcomes.jsonl", "calls.jsonl"):
            assert (target / filename).read_bytes() == (source / filename).read_bytes()
    again = tmp_path / "selected-again"
    (again / "tables").mkdir(parents=True)
    (again / "figures").mkdir()
    assert attach_methods(base, {n: output / "data/methods" / n for n in selected},
                          again, selected) == summary


def test_selection_never_bypasses_excluded_family_validation(multi_family, tmp_path):
    base, source, _, _ = multi_family
    rows = [json.loads(line) for line in (source / "outcomes.jsonl").read_text().splitlines()]
    next(r for r in rows if r["family"] == "flash")["scenario_digest"] = "tampered"
    (source / "outcomes.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    reseal(source)
    with pytest.raises(ValueError, match="provenance"):
        attach_methods(base, {"source": source}, tmp_path / "out", {"source": ["gpt"]})
    with pytest.raises(ValueError, match="unknown component"):
        attach_methods(base, {"source": source}, tmp_path / "out", {"absent": ["gpt"]})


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


@pytest.fixture
def cross_batch(exported, tmp_path):
    base, _, original, _ = exported
    tasks = [{"case_id": f"case-{i}", "family": f"workflow-{i // 15}",
              "digest": str(i)} for i in range(240)]
    queue = [{"family": "gpt", "method": m, "case_id": t["case_id"]}
             for m in METHODS for t in tasks]
    donor = seal({**{k: v for k, v in original.items() if k != "protocol_id"},
                  "tasks": tasks, "queue": queue, "methods": list(METHODS),
                  "acquisition_host": {"cpu": "donor-host"}})
    sources = {coordinate_key(c): (
        {"source": "this_batch"} if c["method"] == "tot_bfs" else {
            "source": "parent", "protocol_id": donor["protocol_id"],
            "result_sha256": content_hash(c), "identity_sha256": content_hash([c, "identity"])
        }) for c in queue}
    supplement = seal({
        **{k: v for k, v in donor.items() if k != "protocol_id"},
        "batch_id": "synthetic-supplement", "revision": "supplement-revision",
        "acquisition_host": {"cpu": "supplement-host"},
        "queue": [c for c in queue if c["method"] == "tot_bfs"],
        "supplement": {"kind": KIND, "family": "gpt", "coordinate_sources": sources,
                       "parent": {"protocol_id": donor["protocol_id"]}},
    })
    rows = []
    for c in queue:
        source = supplement if c["method"] == "tot_bfs" else donor
        task = next(t for t in tasks if t["case_id"] == c["case_id"])
        rows.append({**c, "protocol_id": source["protocol_id"], "batch_id": source["batch_id"],
                     "result_sha256": content_hash(c), "template": task["family"],
                     "scenario_digest": task["digest"], "terminal": "stopped",
                     **dict.fromkeys(METRICS, False)})
    calls = [{"protocol_id": p["protocol_id"], "batch_id": p["batch_id"],
              "family": "gpt", "method": m, "case_id": "case-0", "attempt": "attempt-0",
              "call": "00", "prompt_tokens": 20, "completion_tokens": 10,
              "total_tokens": 30, "over_requested_completion_cap": False,
              "served_model": "synthetic", "seconds": 1}
             for p, m in ((donor, "direct"), (supplement, "tot_bfs"))]
    protocol = combination(donor, supplement, rows, "union-analysis", {})
    report = {"protocol_id": protocol["protocol_id"], "batch_id": protocol["batch_id"],
              "analysis_revision": protocol["revision"],
              "replay": {"verified": len(rows), "independently_audited_tasks": 240,
                         "network_calls": 0, "exact_inputs_and_runtime": True},
              **combined_statistics(protocol, rows, calls)}
    source = tmp_path / "union"
    source.mkdir()
    analysis.export_products(report, protocol, rows, calls, [], source)
    for p in (donor, supplement):
        (source / f"acquisition-source-{p['protocol_id']}.tar.gz").write_bytes(
            p["revision"].encode())
    base["fixed_plan"]["tasks"] = tasks
    return base, source, protocol, report


def test_cross_batch_paper_preserves_both_sources_and_costs(cross_batch, tmp_path):
    base, source, protocol, report = cross_batch
    assert validate_methods(base, source) == (protocol, report)
    output = tmp_path / "paper-union"
    (output / "tables").mkdir(parents=True)
    (output / "figures").mkdir()
    summary = attach_methods(base, {"gpt-union": source}, output)
    assert summary["complete"]
    evidence = summary["components"]["gpt-union"]
    assert evidence["acquisition_revision"] is None
    assert [s["revision"] for s in evidence["acquisition_sources"]] == [
        p["revision"] for p in protocol["source_protocols"]]
    for p in protocol["source_protocols"]:
        batch = summary["accounting_by_batch"]["gpt-union"][p["protocol_id"]]
        assert batch["hardware"] == p["acquisition_host"]
        assert sum(c["reserved_calls_all_attempts"] for c in batch["stages"].values()) == 1
        costs = (output / "tables/appendix-methods-batch-accounting.csv").read_text()
        assert p["batch_id"] in costs
    assert len(list((output / "data/methods/gpt-union").glob("acquisition-source-*"))) == 2
    # Rebuilding from just the bundled public component preserves both acquisitions.
    again = tmp_path / "paper-union-again"
    (again / "tables").mkdir(parents=True)
    (again / "figures").mkdir()
    assert attach_methods(base, {"gpt-union": output / "data/methods/gpt-union"}, again) == summary


def test_cross_batch_cannot_be_attached_with_overlapping_donor(cross_batch):
    _, _, protocol, report = cross_batch
    with pytest.raises(ValueError, match="overlapping"):
        compatible_methods([(protocol, report), (protocol["source_protocols"][0], report)])


def test_family_projection_preserves_union_cost_sources_without_mutation(cross_batch):
    _, _, protocol, report = cross_batch
    before = copy.deepcopy(report)
    assert select_families(protocol, report, ["gpt"]) == report
    assert report == before
    for invalid in ([], ["gpt", "gpt"], ["unknown"]):
        with pytest.raises(ValueError, match="family selection"):
            select_families(protocol, report, invalid)


def test_cross_batch_relabelled_analysis_and_missing_cost_tables_rejected(cross_batch):
    base, source, _, report = cross_batch
    report["analysis_revision"] = "wrong-revision"
    (source / "report.json").write_text(json.dumps(report))
    reseal(source)
    with pytest.raises(ValueError, match="audit evidence"):
        validate_methods(base, source)
    (source / "accounting-by-batch.csv").unlink()
    reseal(source)
    with pytest.raises(ValueError, match="sealed required"):
        validate_methods(base, source)
