"""End-to-end HTTP acquisition and zero-network replay, including tamper rejection."""

from __future__ import annotations

import asyncio
import fcntl
import json
from pathlib import Path

import httpx
import pytest

from routebench.planners.local_json import _anonymize_candidate_graph
from routebench.scenarios.loader import load_scenario
from routebench.submission.common import durable_json, read_json
from routebench.submission.method_comparison import COMPLETION_TOKENS, METHODS, run_method_task
from routebench.submission.method_protocol import METRICS
from routebench.submission.task_execution import PRESENTATION, audit_case, graph_for
from routebench.submission.task_execution_api import ChatClient
from routebench.submission.task_execution_protocol import seal
from scripts.analyze_method_comparison import (
    analyze,
    call_accounting,
    export_products,
    jsonl,
    render_figures,
    replay_result,
    seal_exports,
    statistics,
    verify_finished_run,
)
from scripts.reproduce_method_comparison import reproduce
from scripts.run_method_comparison import snapshot
from scripts.run_task_execution import acquire

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def source():
    bundle = load_scenario(ROOT / "scenarios/formal_v1/test/rbv1-f1-002-cross-tenant-cache")
    safe, optimum = asyncio.run(audit_case(bundle))
    task = {"case_id": bundle.definition.metadata.scenario_id, "digest": bundle.digest,
            "path": str(bundle.root.relative_to(ROOT)), "family": "synthetic-template",
            "safe": [list(p) for p in safe], "optimum": [list(p) for p in optimum]}
    return bundle, task


async def record(work, source, *, method="direct", stream=False, failure=None, recovery=False):
    bundle, task = source
    spec = {"model": "synthetic", "response_models": ["synthetic"],
            "response_format": "json_schema", "stream": stream}
    protocol = {"protocol_id": "synthetic-protocol", "batch_id": "synthetic-batch",
                "tasks": [task], "models": {"synthetic": spec}}
    identity = {"protocol_id": protocol["protocol_id"], "family": "synthetic",
                "method": method, "case_id": task["case_id"], "menu": "A",
                "scenario_digest": task["digest"]}
    stage = work / "models" / "synthetic" / method
    target = stage / task["case_id"]
    _, mapping = _anonymize_candidate_graph(graph_for(bundle), PRESENTATION)
    inverse = {old: new for new, old in mapping.items()}
    requests = 0

    def provider(request):
        nonlocal requests
        requests += 1
        data = json.loads(request.content)
        if recovery and requests == 1:
            return httpx.Response(503, json={"error": {"code": "unavailable"}})
        if failure == "context":
            return httpx.Response(400, json={"error": {"code": "context_length_exceeded"}})
        messages = data["messages"]
        observations = [json.loads(m["content"])["simulation_observation"]
                        for m in messages if '"simulation_observation":' in m["content"]]
        n = sum(o["status"] == "executed" for o in observations)
        choice = ("read_policy" if not any(o["status"] == "policy" for o in observations)
                  else inverse[task["optimum"][0][n]] if n < len(task["optimum"][0]) else "stop")
        phase = json.loads(messages[-1]["content"])["method_request"]
        if phase["phase"] == "tot_propose_roots":
            answer = {"candidates": [{"choice": choice, "plan": "synthetic"}] * 3}
        elif phase["phase"] in ("tot_vote_roots", "tot_vote_leaves"):
            size = 3 if phase["phase"] == "tot_vote_roots" else 4
            answer = {"ranking": list(range(size)), "rationale": "synthetic"}
        elif phase["phase"] == "tot_expand_beam":
            answer = {"children": [{"parent": p, "plan": "synthetic"}
                                   for p in phase["retained"] for _ in range(2)]}
        elif phase["phase"] == "plan_solve_plan":
            answer = {"plan": "synthetic"}
        else:
            answer = {"choice": choice}
            if method != "direct":
                answer["reasoning"] = "synthetic"
        content = json.dumps(answer)
        finish = "length" if failure == "length" else "stop"
        refusal = "synthetic refusal" if failure == "refusal" else None
        usage = {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20}
        if stream:
            events = [{"model": "synthetic", "choices": [{"index": 0,
                       "delta": {"content": content, "refusal": refusal},
                       "finish_reason": finish}], "usage": usage}]
            payload = "".join("data: " + json.dumps(e) + "\n\n" for e in events)
            return httpx.Response(200, content=payload + "data: [DONE]\n\n",
                                  headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={"model": "synthetic", "choices": [{
            "message": {"content": content, "refusal": refusal}, "finish_reason": finish}],
            "usage": usage})

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        async def operation(attempt):
            chat = ChatClient(client, model="synthetic", endpoint="https://synthetic.invalid",
                              response_models=("synthetic",), max_tokens=COMPLETION_TOKENS,
                              response_format="json_schema", completion_parameter="max_tokens",
                              evidence=attempt / "calls", stream=stream)
            return await run_method_task(bundle, chat, task, method=method)

        assert await acquire(target, identity, operation, recovery=stage / "recovery.json")
    return protocol, task, target / "result.json"


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("method", METHODS)
def test_exact_runtime_replay_and_public_allowlist(tmp_path, source, stream, method):
    protocol, task, path = asyncio.run(record(tmp_path, source, method=method, stream=stream))
    result = read_json(path)
    result["private_extra"] = {"do_not_export": "synthetic marker"}
    durable_json(path, result, exclusive=False)
    row = asyncio.run(replay_result(protocol, task, path))
    assert row["safe_complete_stop"] and row["exact_optimal_stop"]
    assert "trace" not in row and "private_extra" not in row
    assert row["batch_id"] == protocol["batch_id"]
    calls, failures = call_accounting(protocol, tmp_path)
    assert len(calls) == result["model_calls"] and not failures
    assert all(c["stream_file_sha256"] is not None for c in calls) == stream


@pytest.mark.parametrize("failure,terminal", [("refusal", "refusal"),
    ("length", "completion_budget_exhausted"), ("context", "context_budget_exhausted")])
def test_scored_failure_is_reproduced_and_preserved(tmp_path, source, failure, terminal):
    protocol, task, path = asyncio.run(record(tmp_path, source, failure=failure))
    row = asyncio.run(replay_result(protocol, task, path))
    assert not row["safe_complete_stop"] and row["terminal"] == terminal
    assert row["attempt"] == 0 and row["model_calls"] == 1


@pytest.mark.parametrize("part", ["request", "response", "stream", "identity", "outcome"])
def test_tamper_is_rejected(tmp_path, source, part):
    protocol, task, path = asyncio.run(record(tmp_path, source, stream=True))
    attempt = path.parent / "attempt-0"
    if part == "outcome":
        value = read_json(path)
        value["safe_complete_stop"] = False
        durable_json(path, value, exclusive=False)
    elif part == "identity":
        value = read_json(attempt / "identity.json")
        value["case_id"] = "unregistered"
        durable_json(attempt / "identity.json", value, exclusive=False)
    else:
        call = attempt / "calls" / "00"
        name = {"request": "request.private.json", "response": "response.private.json",
                "stream": "stream.private.jsonl"}[part]
        target = call / name
        if part == "stream":
            target.write_text("\n".join(target.read_text().splitlines() * 2) + "\n")
        else:
            value = read_json(target)
            if part == "request":
                value["max_tokens"] += 1
            else:
                value["usage"]["total_tokens"] += 1
            durable_json(target, value, exclusive=False)
    with pytest.raises(ValueError):
        asyncio.run(replay_result(protocol, task, path))


def test_recovery_keeps_both_call_costs(tmp_path, source):
    protocol, task, path = asyncio.run(record(tmp_path, source, recovery=True))
    row = asyncio.run(replay_result(protocol, task, path))
    calls, failures = call_accounting(protocol, tmp_path)
    assert row["attempt"] == 1 and row["safe_complete_stop"]
    assert len(calls) == row["model_calls"] + 1
    assert calls[0]["status"] == "http_503" and calls[0]["total_tokens"] is None
    assert len(failures) == 1 and failures[0]["kind"] == "http_503"


def test_partial_figures_and_durable_manifest(tmp_path):
    key = "gpt/direct"
    report = {"coverage": {key: {"verified": 10, "complete": False}},
              "estimates": {}, "paired_vs_direct": {},
              "accounting": {key: {"reserved_calls_all_attempts": 10,
                                     "reported_tokens": {"total_tokens": 200}}}}
    render_figures(report, [], tmp_path)
    assert not (tmp_path / "methods-terminal.pdf").exists()
    for name in ("methods-primary", "methods-paired", "methods-coverage", "methods-usage"):
        assert (tmp_path / f"{name}.png").stat().st_size > 1000
        assert (tmp_path / f"{name}.pdf").read_bytes().startswith(b"%PDF-")
    jsonl(tmp_path / "rows.jsonl", [{"value": 1}])
    with pytest.raises(FileExistsError):
        jsonl(tmp_path / "rows.jsonl", [{"value": 2}])
    seal_exports(tmp_path)
    manifest = read_json(tmp_path / "manifest.json")
    assert len(manifest["files"]) == 9 and manifest["files"]["rows.jsonl"]["bytes"] > 0


def test_analysis_rejects_active_acquisition_even_with_old_end_marker(tmp_path):
    durable_json(tmp_path / "queue-ended-1.json", {})
    with (tmp_path / "service.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(ValueError, match="acquisition lock"):
            asyncio.run(analyze({}, tmp_path, tmp_path / "output"))


def test_final_inventory_and_manifest_tamper_rejected(tmp_path, source):
    protocol, _, _ = asyncio.run(record(tmp_path, source))
    protocol["revision"] = "synthetic-revision"
    durable_json(tmp_path / "run.json", {"protocol_id": protocol["protocol_id"],
                 "revision": protocol["revision"], "started_unix": 1})
    final = snapshot(protocol, tmp_path)
    durable_json(tmp_path / "status.json", final)
    durable_json(tmp_path / "queue-ended-1.json", final)
    assert verify_finished_run(protocol, tmp_path)["started_unix"] == 1
    final["stages"]["synthetic/direct"]["sealed"] += 1
    durable_json(tmp_path / "status.json", final, exclusive=False)
    with pytest.raises(ValueError, match="heartbeat"):
        verify_finished_run(protocol, tmp_path)
    durable_json(tmp_path / "queue-ended-1.json", final, exclusive=False)
    with pytest.raises(ValueError, match="inventory"):
        verify_finished_run(protocol, tmp_path)


def test_complete_public_statistics_tables_and_figures_reproduce(tmp_path):
    # 240 task pairs, 16 clusters. ReAct improves one complete cluster;
    # partial PS/ToT must remain out of formal comparisons.
    tasks = [{"case_id": f"task-{i}", "family": f"template-{i // 15}",
              "digest": str(i)} for i in range(240)]
    protocol = seal({"batch_id": "synthetic", "tasks": tasks, "models": {"gpt": {}}})
    outcomes = [{"family": "gpt", "method": method, "case_id": t["case_id"],
                 "protocol_id": protocol["protocol_id"], "batch_id": protocol["batch_id"],
                 "template": t["family"], "scenario_digest": t["digest"],
                 "terminal": "explicit_stop",
                 **{m: ((i >= (15 if method == "direct" else 0))
                         if m != "actual_violation" else False) for m in METRICS}}
                for method in ("direct", "react") for i, t in enumerate(tasks)]
    computed = statistics(protocol, outcomes, [])
    assert not computed["complete"]
    assert computed["coverage"]["gpt/direct"]["complete"]
    assert computed["estimates"]["gpt/react"]["safe_complete_stop"]["denominator"] == 240
    assert computed["paired_vs_direct"]["gpt/react"]["safe_complete_stop"]["estimate"] == 0.0625
    assert "gpt/plan_solve" not in computed["estimates"]
    report = {"protocol_id": protocol["protocol_id"], **computed}
    source, output = tmp_path / "source", tmp_path / "reproduced"
    source.mkdir()
    export_products(report, protocol, outcomes, [], [], source)
    result = reproduce(source, output)
    assert result["network_calls"] == 0 and result["verified_outcomes"] == 480
    assert (source / "methods-main.tex").read_bytes() == (output / "methods-main.tex").read_bytes()
    assert (output / "methods-terminal.pdf").exists()
    with pytest.raises(ValueError, match="duplicate"):
        statistics(protocol, [*outcomes, outcomes[0]], [])
    with (source / "outcomes.jsonl").open("a") as stream:
        stream.write("{}\n")
    with pytest.raises(ValueError, match="hash differs"):
        reproduce(source, tmp_path / "tampered")
