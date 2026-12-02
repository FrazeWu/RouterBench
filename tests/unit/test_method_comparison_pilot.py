"""A diagnostic pilot must not choose outcomes or hide incomplete denominators."""

from __future__ import annotations

import asyncio
import copy

import pytest
import yaml

from routebench.defense.lora import file_digest
from routebench.submission.common import durable_json, read_json
from routebench.submission.method_comparison import METHODS
from routebench.submission.method_protocol import METRICS
from routebench.submission.task_execution_protocol import seal
from scripts import method_comparison_pilot as pilot
from scripts import method_comparison_recovery as recovery


def inventory():
    return [{"case_id": f"e{e}-l{length}-i{i}", "digest": f"digest-{e}-{length}-{i}",
             "effect": f"effect-{e}", "length": f"length-{length}", "family": f"template-{e}"}
            for e in range(6) for length in range(4) for i in range(10)]


@pytest.fixture
def donor(tmp_path, monkeypatch):
    tasks = inventory()
    cases = pilot.select_cases(tasks)
    retained = {cases[0], next(t["case_id"] for t in tasks if t["case_id"] not in cases)}
    model = {"model": "synthetic-original", "stream": True}
    parent = seal({
        "revision": "donor-checkpoint", "batch_id": "donor", "models": {"gpt": model},
        "tasks": tasks, "methods": list(METHODS), "menu": "A", "model_call_limit": 48,
        "acquisition_host": {"hostname": "synthetic-host"},
        "queue": [{"family": "gpt", "method": m, "case_id": t["case_id"]}
                  for m in METHODS for t in tasks],
    })
    path, root, runs = tmp_path / "parent.json", tmp_path / "source", tmp_path / "runs"
    durable_json(path, parent)
    for c in parent["queue"]:
        if c["case_id"] not in retained:
            continue
        identity = {"protocol_id": parent["protocol_id"], **c, "menu": "A",
                    "scenario_digest": next(t["digest"] for t in tasks
                                            if t["case_id"] == c["case_id"])}
        target = runs / "models/gpt" / c["method"] / c["case_id"]
        durable_json(target / "attempt-0/identity.json", identity)
        durable_json(target / "result.json", {**identity, "attempt": 0,
                     "terminal": "refusal", "safe_complete_stop": False})
    for module in (pilot, recovery):
        monkeypatch.setattr(module, "checked", lambda path, root: read_json(path))
        monkeypatch.setattr(module, "verify_protocol", lambda protocol, runs: None)
        monkeypatch.setattr(module, "verify_finished_run", lambda protocol, runs: {"seal": "same"})
        monkeypatch.setattr(module, "semantic_trees", lambda root: {"src": "same"})
    monkeypatch.setattr(pilot, "clean_revision", lambda root: "new-checkpoint")
    bindings = tmp_path / "bindings.yaml"
    bindings.write_text(yaml.safe_dump({"models": {"gpt": model}}))
    preflight = tmp_path / "preflight"
    for method in METHODS:
        durable_json(preflight / "gpt" / method / "summary.json", {
            "status": "pass", "revision": "new-checkpoint",
            "bindings_sha256": file_digest(bindings),
        })
    theory = tmp_path / "theory.json"
    durable_json(theory, {"status": "author_confirmed", "hypotheses": [{
        "id": "synthetic-hypothesis", "prediction": "synthetic-prediction",
        "contrast": "synthetic-contrast", "mechanism": "synthetic-mechanism",
        "expansion_criterion": "synthetic-criterion",
    }]})
    return path, root, runs, bindings, preflight, theory, parent


def freeze(donor, tmp_path):
    path, root, runs, bindings, preflight, theory, _ = donor
    return pilot.freeze(path, root, runs, "gpt", bindings, preflight, theory,
                        "new-pilot", tmp_path)


def test_panel_is_outcome_independent_and_order_independent():
    tasks = inventory()
    selected = pilot.select_cases(tasks)
    assert selected == pilot.select_cases(list(reversed(tasks)))
    assert len(selected) == len(set(selected)) == 24
    assert len({(t["effect"], t["length"]) for t in tasks if t["case_id"] in selected}) == 24
    for task in tasks:
        task.update(safe_complete_stop=task["case_id"] not in selected, terminal="refusal")
    assert pilot.select_cases(tasks) == selected
    with pytest.raises(ValueError):
        pilot.select_cases(tasks[:-1])


def test_negative_donors_reused_and_outside_tasks_deferred(donor, tmp_path):
    protocol = freeze(donor, tmp_path)
    cases = set(protocol["pilot"]["case_ids"])
    assert len(protocol["queue"]) == 92
    assert all(c["case_id"] in cases for c in protocol["queue"])
    sources = protocol["pilot"]["coordinate_sources"]
    assert sum(s["source"] == "parent" for s in sources.values()) == 8
    assert sum(s["source"] == "deferred_not_in_pilot" for s in sources.values()) == 860
    pilot.validate(protocol, tmp_path)


@pytest.mark.parametrize("change", ["repeat_negative", "omit", "outside", "model", "budget",
                                   "task", "source", "seed", "panel", "theory"])
def test_forged_queue_or_semantics_rejected(donor, tmp_path, change):
    protocol = copy.deepcopy(freeze(donor, tmp_path))
    if change == "repeat_negative":
        retained = next(c for c in donor[-1]["queue"]
                        if protocol["pilot"]["coordinate_sources"][recovery.coordinate_key(c)]
                        ["source"] == "parent")
        protocol["queue"].append(retained)
    elif change == "omit":
        protocol["queue"].pop()
    elif change == "outside":
        protocol["queue"][0]["case_id"] = "outside"
    elif change == "model":
        protocol["models"]["gpt"]["model"] = "changed"
    elif change == "budget":
        protocol["model_call_limit"] += 1
    elif change == "task":
        protocol["tasks"][0]["digest"] = "changed"
    elif change == "source":
        protocol["pilot"]["coordinate_sources"].clear()
    elif change == "seed":
        protocol["pilot"]["selection_seed"] += 1
    elif change == "panel":
        protocol["pilot"]["case_ids"].reverse()
    else:
        protocol["pilot"]["theory"]["status"] = "unconfirmed"
    with pytest.raises(ValueError):
        pilot.validate(protocol, tmp_path)


def test_missing_theory_cannot_silently_supply_a_method_ranking(donor, tmp_path):
    durable_json(donor[5], {"status": "unconfirmed", "hypotheses": []}, exclusive=False)
    with pytest.raises(ValueError, match="theoretical predictions"):
        freeze(donor, tmp_path)


def test_pilot_denominator_separates_retained_new_and_deferred(donor, tmp_path):
    protocol = freeze(donor, tmp_path)
    output = tmp_path / "new-run"
    c = protocol["queue"][0]
    durable_json(output / "models/gpt" / c["method"] / c["case_id"] / "result.json", {})
    status = pilot.coverage(protocol, output)["stages"]["gpt/" + c["method"]]
    assert status == {"expected_pilot": 24, "retained_parent_pilot": 1,
                      "expected_new": 23, "sealed_new": 1, "deferred_outside_pilot": 215}


def result_rows():
    cases = pilot.select_cases(inventory())
    tasks = {t["case_id"]: t for t in inventory()}
    return [{**tasks[case], "method": method, "template": tasks[case]["family"],
             **{metric: metric != "actual_violation" for metric in METRICS},
             "terminal": "stop", "blocked_policy": 1, "model_calls": 3}
            for method in METHODS for case in cases]


def test_all_pairs_reported_and_incomplete_panels_undefined():
    rows = result_rows()
    cases = pilot.select_cases(inventory())
    rows[0]["safe_complete_stop"] = False
    result = pilot.diagnostics(rows, cases)
    assert len(result["paired_contrasts"]) == 6
    assert result["summary"]["direct"]["metric_rates"]["safe_complete_stop"] == 23 / 24
    pair = result["paired_contrasts"]["direct_minus_react"]
    assert pair["primary_discordance"] == {
        "left_only_success": 0, "right_only_success": 1, "ties": 23}
    assert result["summary"]["react"]["blocked_policy_tasks"] == 24
    assert result["summary"]["react"]["metric_rates"]["actual_violation"] == 0
    incomplete = pilot.diagnostics(rows[1:], cases)
    assert incomplete["summary"]["direct"]["metric_rates"] is None
    assert incomplete["paired_contrasts"]["direct_minus_react"]["estimates"] is None
    assert incomplete["paired_contrasts"]["react_minus_tot_bfs"]["estimates"] is not None
    with pytest.raises(ValueError, match="duplicate"):
        pilot.diagnostics([*rows, rows[0]], cases)


def test_audit_replays_every_pilot_coordinate_under_its_source_protocol(donor, tmp_path,
                                                                    monkeypatch):
    protocol = freeze(donor, tmp_path)
    work = tmp_path / "new-run"
    for c in protocol["queue"]:
        durable_json(work / "models/gpt" / c["method"] / c["case_id"] / "result.json", {})
    replayed = []

    async def replay(source, task, path):
        method = path.parents[1].name
        c = {"family": "gpt", "method": method, "case_id": task["case_id"]}
        reused = protocol["pilot"]["coordinate_sources"][recovery.coordinate_key(c)]
        assert source["protocol_id"] == (donor[-1]["protocol_id"]
                                          if reused["source"] == "parent"
                                          else protocol["protocol_id"])
        replayed.append(c)
        return {**next(r for r in result_rows() if r["method"] == method
                       and r["case_id"] == task["case_id"]),
                "protocol_id": source["protocol_id"]}

    monkeypatch.setattr(pilot, "replay_result", replay)
    monkeypatch.setattr(pilot, "call_accounting", lambda protocol, work: ([], []))
    output = tmp_path / "audit.json"
    asyncio.run(pilot.audit(protocol, work, output))
    report = read_json(output)
    assert len(replayed) == 96
    assert not report["missing"]
    assert not report["expansion_authorized"]
    assert len(report["accounting_by_batch"]) == 2
    assert all(s["replayed"] == 24 for s in report["summary"].values())
