"""Cross-batch analysis rejects relabelled, omitted, duplicated and extra evidence."""

from __future__ import annotations

import asyncio
import copy
import fcntl

import pytest

from routebench.defense.contracts import content_hash
from routebench.submission.method_comparison import METHODS
from routebench.submission.method_protocol import METRICS, ORDER_SEED
from routebench.submission.task_execution_protocol import seal
from scripts.analyze_method_comparison import export_products, statistics
from scripts.analyze_method_supplement import (
    audit,
    combination,
    combined_statistics,
    reproduce,
    validate_sources,
)
from scripts.method_comparison_recovery import KIND, coordinate_key


@pytest.fixture
def evidence():
    tasks = [{"case_id": f"task-{i}", "family": f"template-{i // 15}",
              "digest": content_hash(i)} for i in range(240)]
    queue = sorted([{"family": "gpt", "method": m, "case_id": t["case_id"]}
                    for m in METHODS for t in tasks], key=lambda c: content_hash([ORDER_SEED, c]))
    parent = seal({"batch_id": "synthetic-original", "revision": "synthetic-source",
                   "tasks": tasks, "models": {"gpt": {"model": "synthetic"}},
                   "methods": list(METHODS), "queue": queue,
                   "primary_metric": "safe_complete_stop", "statistics": {"seed": 29},
                   "budgets": {"model_calls": 48}, "acquisition_host": {"cpu": "synthetic-a"}})
    sources = {coordinate_key(c): ({"source": "this_batch"} if c["method"] == "tot_bfs"
                                  else {"source": "parent", "protocol_id": parent["protocol_id"],
                                        "result_sha256": content_hash(c),
                                        "identity_sha256": content_hash([c, "identity"])})
               for c in queue}
    supplement = seal({
        **{k: v for k, v in parent.items() if k != "protocol_id"},
        "batch_id": "synthetic-supplement", "revision": "synthetic-supplement-source",
        "acquisition_host": {"cpu": "synthetic-b"},
        "queue": [c for c in queue if c["method"] == "tot_bfs"],
        "supplement": {"kind": KIND, "family": "gpt", "coordinate_sources": sources,
                       "parent": {"protocol_id": parent["protocol_id"]}},
    })
    rows = []
    for c in queue:
        source = supplement if c["method"] == "tot_bfs" else parent
        t = next(t for t in tasks if t["case_id"] == c["case_id"])
        rows.append({**c, "protocol_id": source["protocol_id"], "batch_id": source["batch_id"],
                     "result_sha256": content_hash(c), "template": t["family"],
                     "scenario_digest": t["digest"], "terminal": "stopped",
                     **{m: (False if m == "actual_violation" else not (
                         c["method"] == "direct" and c["case_id"] == "task-0")) for m in METRICS}})
    calls = [{"protocol_id": p["protocol_id"], "batch_id": p["batch_id"],
              "family": "gpt", "method": m, "case_id": "task-0", "attempt": "attempt-0",
              "call": "00", "prompt_tokens": 20, "completion_tokens": None,
              "total_tokens": None, "over_requested_completion_cap": False,
              "served_model": "synthetic", "seconds": 1}
             for p, m in ((parent, "direct"), (supplement, "tot_bfs"))]
    protocol = combination(parent, supplement, rows, "synthetic-analysis", {})
    return parent, supplement, protocol, rows, calls


def reseal(protocol):
    return seal({k: v for k, v in protocol.items() if k != "protocol_id"})


def test_original_identities_and_failed_costs_survive_union(evidence):
    parent, supplement, protocol, rows, calls = evidence
    computed = combined_statistics(protocol, rows, calls)
    assert computed["complete"]
    assert computed["estimates"]["gpt/direct"]["safe_complete_stop"]["numerator"] == 239
    assert computed["estimates"]["gpt/tot_bfs"]["safe_complete_stop"]["denominator"] == 240
    for p, method in ((parent, "direct"), (supplement, "tot_bfs")):
        item = computed["accounting_by_batch"][p["protocol_id"]]
        assert item["hardware"] == p["acquisition_host"]
        stage = item["stages"][f"gpt/{method}"]
        assert stage["reserved_calls_all_attempts"] == 1
        assert stage["calls_with_incomplete_usage"] == 1
        assert stage["actual_invoice"] is None
    with pytest.raises(ValueError, match="provenance"):
        statistics(protocol, rows, calls)  # The single-batch validator stays strict.


def test_incomplete_supplement_has_no_formal_rate(evidence):
    parent, supplement, _, rows, calls = evidence
    subset = [r for r in rows if not (r["method"] == "tot_bfs" and r["case_id"] == "task-0")]
    protocol = combination(parent, supplement, subset, "synthetic-analysis", {})
    result = combined_statistics(protocol, subset, calls)
    assert not result["complete"]
    assert result["coverage"]["gpt/tot_bfs"]["verified"] == 239
    assert "gpt/tot_bfs" not in result["estimates"]
    assert "gpt/tot_bfs" not in result["paired_vs_direct"]


@pytest.mark.parametrize("part", ["relabel", "hash", "metric_type", "duplicate", "omit"])
def test_tampered_combined_outcome_rejected(evidence, part):
    _, _, protocol, rows, calls = copy.deepcopy(evidence)
    if part == "relabel":
        rows[0]["protocol_id"] = protocol["protocol_id"]
    elif part == "hash":
        rows[0]["result_sha256"] = "changed"
    elif part == "metric_type":
        rows[0]["safe_complete_stop"] = 1
    elif part == "duplicate":
        rows.append(rows[0])
    else:
        rows.pop()
    with pytest.raises(ValueError):
        combined_statistics(protocol, rows, calls)


@pytest.mark.parametrize("part", ["relabel", "unregistered", "duplicate"])
def test_cost_tamper_rejected(evidence, part):
    _, _, protocol, rows, calls = copy.deepcopy(evidence)
    if part == "relabel":
        calls[0]["batch_id"] = "incorrect"
    elif part == "unregistered":
        calls[1]["method"] = "direct"  # Supplement never queued this coordinate.
    else:
        calls.append(calls[0])
    with pytest.raises(ValueError):
        combined_statistics(protocol, rows, calls)


@pytest.mark.parametrize("part", ["budget", "model", "queue", "source", "inventory"])
def test_source_protocol_tamper_rejected(evidence, part):
    parent, supplement, _, _, _ = copy.deepcopy(evidence)
    if part == "budget":
        supplement["budgets"]["model_calls"] += 1
    elif part == "model":
        supplement["models"]["gpt"]["model"] = "another-model"
    elif part == "queue":
        supplement["queue"].pop()
    elif part == "source":
        key = next(k for k, s in supplement["supplement"]["coordinate_sources"].items()
                   if s["source"] == "parent")
        supplement["supplement"]["coordinate_sources"][key]["protocol_id"] = "incorrect"
    else:
        supplement["supplement"]["coordinate_sources"].popitem()
    with pytest.raises(ValueError):
        validate_sources(parent, reseal(supplement))


def test_public_reproduction_needs_no_private_logs_or_network(tmp_path, evidence):
    _, _, protocol, rows, calls = evidence
    report = {"protocol_id": protocol["protocol_id"], **combined_statistics(protocol, rows, calls)}
    source, target = tmp_path / "source", tmp_path / "reproduced"
    source.mkdir()
    export_products(report, protocol, rows, calls, [], source)
    result = reproduce(source, target)
    assert result["complete"] and result["network_calls"] == 0
    assert result["verified_outcomes"] == 960
    for name in ("methods-main.tex", "accounting-by-batch.csv"):
        assert (source / name).read_bytes() == (target / name).read_bytes()
    assert (target / "methods-primary.pdf").read_bytes().startswith(b"%PDF-")


def test_audit_never_reads_a_live_source(tmp_path, evidence):
    _, supplement, _, _, _ = copy.deepcopy(evidence)
    donor = tmp_path / "donor"
    work = tmp_path / "supplement"
    donor.mkdir()
    work.mkdir()
    supplement["supplement"]["parent"]["runs"] = str(donor)
    with (donor / "service.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(ValueError, match="source lock"):
            asyncio.run(audit(supplement, work, tmp_path / "export"))
