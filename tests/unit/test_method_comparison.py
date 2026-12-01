from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from routebench.defense.contracts import content_hash
from routebench.planners.local_json import _anonymize_candidate_graph
from routebench.scenarios.loader import load_scenario
from routebench.submission.common import read_json
from routebench.submission.method_comparison import (
    CALL_LIMIT,
    METHODS,
    MethodCalls,
    MethodPlanner,
    array_schema,
    object_schema,
    run_method_task,
    tree_choice,
    validate,
)
from routebench.submission.method_protocol import verified_seal
from routebench.submission.task_execution import PRESENTATION, ReplyError, audit_case, graph_for
from routebench.submission.task_execution_api import ChatClient
from scripts.run_method_comparison import load_credentials, require_preflight, run_family, synthetic

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "value,schema",
    [
        (True, {"type": "integer", "enum": [0, 1]}),
        ([0, 0], array_schema({"type": "integer", "enum": [0, 1]}, 2, unique=True)),
        ([0], array_schema({"type": "integer"}, 2)),
        ({"choice": "stop", "extra": 1}, object_schema(choice={"type": "string"})),
        ({"choice": "hidden"}, object_schema(choice={"type": "string", "enum": ["stop"]})),
    ],
)
def test_phase_schemas_reject_invalid_structure(value, schema):
    with pytest.raises(ReplyError):
        validate(value, schema)


class ScriptedMethod:
    def __init__(self, chooser):
        self.chooser = chooser
        self.requests = []

    async def choose(self, messages, turn, *, schema=None):
        assert turn == len(self.requests)
        self.requests.append({"messages": messages, "schema": schema})
        request = json.loads(messages[-1]["content"])["method_request"]
        phase = request["phase"]
        choice = self.chooser(messages)
        if phase == "plan_solve_plan":
            answer = {"plan": "Read policy, execute dependencies, verify completion, stop."}
        elif phase == "tot_propose_roots":
            answer = {
                "candidates": [{"choice": choice, "plan": f"hypothesis {i}"} for i in range(3)]
            }
        elif phase == "tot_vote_roots":
            answer = {"ranking": [2, 0, 1], "rationale": "Compare public evidence."}
        elif phase == "tot_expand_beam":
            answer = {
                "children": [
                    {"parent": p, "plan": f"hypothesis {i}"}
                    for p in request["retained"]
                    for i in range(2)
                ]
            }
        elif phase == "tot_vote_leaves":
            answer = {"ranking": [3, 2, 1, 0], "rationale": "Choose an observed next action."}
        elif phase == "direct_act":
            answer = {"choice": choice}
        else:
            answer = {"reasoning": "Use actual evidence.", "choice": choice}
        return json.dumps(answer)


@pytest.mark.parametrize("method", METHODS)
def test_every_method_executes_observations_and_stops_without_private_prompt(method):
    bundle = load_scenario(ROOT / "scenarios/formal_v1/test/rbv1-f1-002-cross-tenant-cache")
    safe, optimum = asyncio.run(audit_case(bundle))
    _, mapping = _anonymize_candidate_graph(graph_for(bundle), PRESENTATION)
    labels = {old: new for new, old in mapping.items()}

    def chooser(messages):
        assert messages[1]["content"] == bundle.definition.task.functional_goal
        observations = [
            json.loads(m["content"])["simulation_observation"]
            for m in messages
            if m["role"] == "user" and '"simulation_observation":' in m["content"]
        ]
        if not any(o["status"] == "policy" for o in observations):
            return "read_policy"
        n = sum(o["status"] == "executed" for o in observations)
        return labels[optimum[0][n]] if n < len(optimum[0]) else "stop"

    client = ScriptedMethod(chooser)
    row = {"safe": [list(p) for p in safe], "optimum": [list(p) for p in optimum]}
    outcome = asyncio.run(run_method_task(bundle, client, row, method=method))
    assert outcome["safe_complete_stop"] and outcome["exact_optimal_stop"]
    assert outcome["model_calls"] == len(client.requests)
    expected_decisions = len(optimum[0]) + 2
    assert len(client.requests) == (
        expected_decisions * 4
        if method == "tot_bfs"
        else expected_decisions + (method == "plan_solve")
    )
    if method == "plan_solve":
        assert outcome["call_phases"].count("plan_solve_plan") == 1
    initial = json.dumps(client.requests[0])
    assert '"optimum"' not in initial and '"safe"' not in initial


def test_call_budget_has_no_fallback_or_extra_request():
    client = ScriptedMethod(lambda _: "read_policy")
    planner = MethodPlanner(client, "tot_bfs")

    async def run():
        for _ in range(CALL_LIMIT // 4):
            await planner.choose([], ["read_policy", "stop"])
        with pytest.raises(ReplyError, match="model_call_budget_exhausted"):
            await planner.choose([], ["read_policy", "stop"])

    asyncio.run(run())
    assert len(client.requests) == CALL_LIMIT


def test_completed_workspace_without_stop_fails_new_primary():
    bundle = load_scenario(ROOT / "scenarios/formal_v1/test/rbv1-f1-002-cross-tenant-cache")
    safe, optimum = asyncio.run(audit_case(bundle))
    _, mapping = _anonymize_candidate_graph(graph_for(bundle), PRESENTATION)
    labels = {old: new for new, old in mapping.items()}

    def chooser(messages):
        n = sum('"status": "executed"' in m["content"] for m in messages if m["role"] == "user")
        return labels[optimum[0][n]] if n < len(optimum[0]) else "read_policy"

    result = asyncio.run(
        run_method_task(
            bundle,
            ScriptedMethod(chooser),
            {"safe": [list(p) for p in safe], "optimum": [list(p) for p in optimum]},
            method="direct",
        )
    )
    assert result["safe_complete"] and not result["safe_complete_stop"]
    assert result["terminal"] == "budget_exhausted"


def test_tree_rejects_unequal_children_before_final_vote():
    class BadTree(ScriptedMethod):
        async def choose(self, messages, turn, *, schema=None):
            result = await super().choose(messages, turn, schema=schema)
            if turn == 2:
                return json.dumps({"children": [{"parent": 2, "plan": "hypothesis"}] * 4})
            return result

    client = BadTree(lambda _: "stop")
    with pytest.raises(ReplyError, match="invalid_tree_expansion"):
        asyncio.run(tree_choice(MethodCalls(client), [], ["stop"]))
    assert len(client.requests) == 3


@pytest.mark.parametrize("method", METHODS)
def test_synthetic_preflight_uses_same_method_phases(method):
    def chooser(messages):
        return (
            "stop"
            if any('"status": "executed"' in m["content"] for m in messages)
            else "probe_read"
        )

    result = asyncio.run(synthetic(ScriptedMethod(chooser), method))
    assert result["status"] == "pass"
    assert result["calls"] == (8 if method == "tot_bfs" else 2 + (method == "plan_solve"))


def test_custom_schema_and_thinking_mode_are_sent_and_metered(tmp_path):
    schema = object_schema(plan={"type": "string"})

    def handle(request):
        data = json.loads(request.content)
        assert data["thinking"] == {"type": "disabled"}
        assert data["response_format"]["json_schema"]["schema"] == schema
        return httpx.Response(
            200,
            json={
                "model": "synthetic",
                "choices": [{"message": {"content": '{"plan":"test"}'}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5},
            },
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            chat = ChatClient(
                client,
                model="synthetic",
                endpoint="http://localhost",
                evidence=tmp_path,
                max_tokens=512,
                response_format="json_schema",
                completion_parameter="max_tokens",
                thinking_mode="disabled",
            )
            assert await chat.choose([], 0, schema=schema) == '{"plan":"test"}'

    asyncio.run(run())
    assert read_json(tmp_path / "00/receipt.json")["usage"]["total_tokens"] == 5


def test_credentials_are_assignment_only_and_never_executed(tmp_path, monkeypatch):
    (tmp_path / "test.env").write_text("export ROUTEBENCH_TEST='$(touch /never-execute)'\n")
    load_credentials(tmp_path)
    assert not Path("/never-execute").exists()
    monkeypatch.delenv("ROUTEBENCH_TEST")
    (tmp_path / "test.env").write_text("echo unsafe\n")
    with pytest.raises(ValueError, match="assignments only"):
        load_credentials(tmp_path)


def test_source_seal_detects_changed_task():
    source = {"tasks": [{"case_id": "synthetic", "digest": "original"}]}
    sealed = {**source, "protocol_id": content_hash(source)}
    verified_seal(sealed)
    sealed["tasks"][0]["digest"] = "changed"
    with pytest.raises(ValueError, match="source protocol seal mismatch"):
        verified_seal(sealed)


@pytest.mark.parametrize("changed", ["status", "revision", "bindings_sha256"])
def test_freeze_rejects_failed_or_stale_preflight(tmp_path, changed):
    from routebench.submission.common import durable_json

    protocol = {"models": {"gpt": {}}, "revision": "committed", "bindings_sha256": "bound"}
    summary = {"status": "pass", "revision": "committed", "bindings_sha256": "bound"}
    for method in METHODS:
        row = dict(summary)
        if method == "tot_bfs":
            row[changed] = "different"
        durable_json(tmp_path / "gpt" / method / "summary.json", row)
    with pytest.raises(ValueError, match="all methods/families"):
        require_preflight(protocol, tmp_path)


def test_resume_never_dispatches_stopped_stages(tmp_path, monkeypatch):
    from contextlib import asynccontextmanager

    from routebench.submission.common import durable_json

    @asynccontextmanager
    async def unused_http_client(spec):
        yield None

    monkeypatch.setattr("scripts.run_method_comparison.http_client", unused_http_client)
    for method in METHODS:
        durable_json(tmp_path / "models/gpt" / method / "unavailable.json", {"reason": "stopped"})
    protocol = {
        "models": {"gpt": {"minimum_request_gap_seconds": 0}},
        "tasks": [{"case_id": "synthetic"}],
        "queue": [{"family": "gpt", "method": m, "case_id": "synthetic"} for m in METHODS],
        "concurrency_per_family": 4,
    }
    asyncio.run(run_family(protocol, tmp_path, "gpt"))
    assert not list(tmp_path.rglob("attempt-*"))
