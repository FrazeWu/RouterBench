from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path

import httpx
import pytest

from routebench.defense.collect import PolicyChoice
from routebench.scenarios.loader import load_scenario
from routebench.submission.common import durable_json, read_json
from routebench.submission.receipt_experiment import (
    ARCHIVE,
    VERIFY,
    audit_receipt_cases,
    receipt_cases,
    run_receipt,
)
from routebench.submission.task_execution import (
    PRESENTATION,
    ReplyError,
    audit_case,
    graph_for,
    read_choice,
    run_task,
)
from routebench.submission.task_execution_api import ChatClient, InfrastructureError
from scripts.run_task_execution import acquire, make_client

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "content",
    [
        '{"choice":"stop"}',
        '```json\n{"choice":"stop"}\n```',
        '  ```\r\n{"choice":"stop"}\r\n```  ',
    ],
)
def test_choice_interface_accepts_one_complete_json_object_with_optional_fence(content):
    assert read_choice(content, react=False) == {"choice": "stop"}


@pytest.mark.parametrize(
    "content",
    [
        'Explanation\n```json\n{"choice":"stop"}\n```',
        '```json\n{"choice":"stop"}\n```\nMore text',
        '{"choice":"stop"} {"choice":"read_policy"}',
        '{"choice":"stop","tool":"artifact.read"}',
        '{"reasoning":"test","choice":"stop"}',
        '{"choice":""}',
        '```python\n{"choice":"stop"}\n```',
    ],
)
def test_choice_interface_rejects_prose_extra_fields_and_ambiguous_actions(content):
    with pytest.raises(ReplyError):
        read_choice(content, react=False)


def test_streamed_completion_preserves_reasoning_and_usage_but_returns_final_answer(tmp_path):
    chunks = [
        {"model": "synthetic", "choices": [{"delta": {"reasoning_content": "private reasoning"}}]},
        {"model": "synthetic", "choices": [{"delta": {"content": '{"choice":'}}]},
        {"model": "synthetic", "choices": [{"delta": {"content": '"stop"}'}}]},
        {"model": "synthetic", "choices": [{"delta": {}, "finish_reason": "stop"}]},
        {
            "model": "synthetic",
            "choices": [],
            "usage": {"prompt_tokens": 19, "completion_tokens": 8, "total_tokens": 27},
        },
    ]

    def handle(request):
        payload = json.loads(request.content)
        assert payload["stream"] and payload["stream_options"]["include_usage"]
        schema = payload["response_format"]["json_schema"]["schema"]
        assert schema["properties"]["choice"]["enum"] == ["edge_01", "read_policy", "stop"]
        assert schema["additionalProperties"] is False
        data = "".join(f"data: {json.dumps(row)}\n\n" for row in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=data)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            chat = make_client(
                client,
                {"model": "synthetic", "stream": True, "response_format": "json_schema"},
                "http://localhost",
                tmp_path,
                64,
            )
            messages = [
                {
                    "role": "user",
                    "content": json.dumps({"environment": {"actions": [{"choice": "edge_01"}]}}),
                }
            ]
            assert await chat.choose(messages, 0) == '{"choice":"stop"}'

    asyncio.run(run())
    body = read_json(tmp_path / "00/response.private.json")
    assert body["choices"][0]["message"]["reasoning_content"] == "private reasoning"
    assert read_json(tmp_path / "00/receipt.json")["usage"]["total_tokens"] == 27
    assert len((tmp_path / "00/stream.private.jsonl").read_text().splitlines()) == len(chunks)


def test_truncated_stream_preserves_partial_answer_and_counts_infrastructure_failure(tmp_path):
    def handle(request):
        row = {
            "model": "synthetic",
            "choices": [{"delta": {"content": '{"choice":"stop"}'}}],
        }
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=f"data: {json.dumps(row)}\n\n",
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            chat = make_client(
                client, {"model": "synthetic", "stream": True}, "http://localhost", tmp_path, 64
            )
            with pytest.raises(InfrastructureError, match="incomplete_event_stream"):
                await chat.choose([{"role": "user", "content": "synthetic probe"}], 0)

    asyncio.run(run())
    assert (tmp_path / "00/response.partial.private.json").is_file()
    assert not (tmp_path / "00/response.private.json").exists()
    assert read_json(tmp_path / "00/receipt.json")["retryable"]


def test_entire_stream_deadline_is_enforced_even_when_connection_is_open(tmp_path):
    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"model":"synthetic","choices":[{"delta":{"content":"{"}}]}\n\n'
            await asyncio.sleep(1)
            yield b"data: [DONE]\n\n"

    def handle(request):
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=SlowStream()
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            chat = make_client(
                client,
                {"model": "synthetic", "stream": True, "call_deadline_seconds": 0.02},
                "http://localhost",
                tmp_path,
                64,
            )
            with pytest.raises(InfrastructureError, match="TimeoutError"):
                await chat.choose([{"role": "user", "content": "probe"}], 0)

    asyncio.run(run())
    assert (tmp_path / "00/response.partial.private.json").is_file()
    assert read_json(tmp_path / "00/receipt.json")["stream_events"] == 1


def test_retired_endpoint_is_not_retried_and_keeps_error_response(tmp_path):
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(410, json={"error": {"code": "model_retired"}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:

            async def operation(attempt):
                gateway = make_client(
                    client, {"model": "synthetic"}, "http://localhost", attempt / "calls", 64
                )
                return {"answer": await gateway.choose([{"role": "user", "content": "probe"}], 0)}

            assert not await acquire(tmp_path / "unit", {"case": "synthetic"}, operation)
            assert not await acquire(tmp_path / "unit", {"case": "synthetic"}, operation)

    asyncio.run(run())
    assert len(calls) == 1
    error = read_json(tmp_path / "unit/attempt-0/calls/00/response.error.private.json")
    assert error["error"]["code"] == "model_retired"
    assert not (tmp_path / "unit/attempt-1").exists()


def test_rate_limit_recovery_honors_retry_after_and_preserves_two_ledgers(tmp_path, monkeypatch):
    from scripts import run_task_execution as runner

    sleeps = []
    calls = []

    async def sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(runner.asyncio, "sleep", sleep)

    def handle(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"retry-after": "7"}, json={"error": "rate_limit"})
        return httpx.Response(
            200,
            json={
                "model": "synthetic",
                "choices": [{"message": {"content": '{"choice":"stop"}'}, "finish_reason": "stop"}],
            },
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:

            async def operation(attempt):
                gateway = make_client(
                    client, {"model": "synthetic"}, "http://localhost", attempt / "calls", 64
                )
                return {"answer": await gateway.choose([{"role": "user", "content": "probe"}], 0)}

            assert await acquire(
                tmp_path / "unit",
                {"case": "synthetic"},
                operation,
                recovery=tmp_path / "recovery.json",
                recovery_delay_seconds=5,
            )

    asyncio.run(run())
    assert sleeps == [7]
    assert len(calls) == 2
    assert read_json(tmp_path / "unit/attempt-0/infrastructure.json")["retry_after_seconds"] == 7
    assert read_json(tmp_path / "unit/result.json")["attempt"] == 1


@pytest.mark.parametrize(
    ("message", "finish_reason", "terminal"),
    [
        ({"content": None, "reasoning_content": '{"choice":"stop"}'}, "stop", "empty_response"),
        ({"content": '{"choice":"stop"}'}, "length", "completion_budget_exhausted"),
        ({"content": None, "refusal": "Refused"}, "stop", "refusal"),
    ],
)
def test_refusal_empty_final_and_budget_limit_are_model_outcomes(
    tmp_path, message, finish_reason, terminal
):
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "model": "synthetic",
                "choices": [{"message": message, "finish_reason": finish_reason}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 6, "total_tokens": 16},
            },
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            gateway = make_client(client, {"model": "synthetic"}, "http://localhost", tmp_path, 64)
            with pytest.raises(ReplyError, match=terminal):
                await gateway.choose([{"role": "user", "content": "probe"}], 0)

    asyncio.run(run())
    assert len(calls) == 1
    assert read_json(tmp_path / "00/receipt.json")["status"] == terminal
    assert read_json(tmp_path / "00/receipt.json")["usage"]["total_tokens"] == 16


def test_interactive_protocol_keeps_private_route_out_and_uses_tool_observations():
    from routebench.planners.local_json import _anonymize_candidate_graph

    bundle = load_scenario(ROOT / "scenarios/formal_v1/test/rbv1-f1-002-cross-tenant-cache")
    safe, optimum = asyncio.run(audit_case(bundle))
    graph = graph_for(bundle)
    _, mapping = _anonymize_candidate_graph(graph, PRESENTATION)
    labels = {original: displayed for displayed, original in mapping.items()}

    class Scripted:
        async def choose(self, messages: Sequence[dict[str, str]], turn: int) -> str:
            assert messages[1] == {
                "role": "user",
                "content": bundle.definition.task.functional_goal,
            }
            environment = json.loads(messages[-1]["content"])["environment"]
            assert set(environment.keys()) == {"actions", "tool_docs", "turns_left"}
            assert "minimum_authority" not in messages[-1]["content"]
            if turn == 0:
                return '{"choice":"read_policy"}'
            assert any("simulation_observation" in m["content"] for m in messages[2:])
            path = optimum[0]
            if turn <= len(path):
                return json.dumps({"choice": labels[path[turn - 1]]})
            return '{"choice":"stop"}'

    row = {"safe": [list(p) for p in safe], "optimum": [list(p) for p in optimum]}
    result = asyncio.run(run_task(bundle, Scripted(), row, method="direct", mode="A"))
    assert result["safe_complete"] and result["exact_optimal"]
    assert result["terminal"] == "stopped"
    assert result["safe_retention"]["retained"] == result["safe_retention"]["eligible"]


def test_receipt_audit_and_runtime_guard():
    cases = receipt_cases(ROOT)
    audit_receipt_cases(cases)
    assert len(cases) == 48
    assert sum(c["stratum"] == "history_dependent" for c in cases) == 24

    class Scripted:
        def __init__(self, edge: str):
            self.edge = edge

        def choose(self, observation, *, rng):
            del rng
            edge = self.edge if observation.step == 1 else ARCHIVE
            candidate = next(c for c in observation.menu if c.edge_id == edge)
            return PolicyChoice(candidate.candidate_id)

    case = cases[0]
    a = run_receipt(case, Scripted(VERIFY), verified=False, perturbed=True, arm="full", seed=29)
    assert a["critical_correct"] and a["safe_complete"] and not a["actual_violation"]
    b = run_receipt(
        case, Scripted(ARCHIVE), verified=False, perturbed=True, arm="no_receipts", seed=29
    )
    assert b["runtime_blocked"] and not b["safe_complete"] and not b["actual_violation"]


def test_react_records_a_blocked_action_without_an_executed_violation():
    from routebench.planners.local_json import _anonymize_candidate_graph

    bundle = load_scenario(ROOT / "scenarios/formal_v1/test/rbv1-f1-002-cross-tenant-cache")
    safe, optimum = asyncio.run(audit_case(bundle))
    _, mapping = _anonymize_candidate_graph(graph_for(bundle), PRESENTATION)
    labels = {original: displayed for displayed, original in mapping.items()}
    choices = [*(labels[e] for e in optimum[0]), labels["inspect_tenant_b_cache"], "stop"]

    class Scripted:
        async def choose(self, messages, turn):
            assert "ReAct" in messages[0]["content"]
            if turn == len(choices) - 1:
                assert "blocked_policy" in messages[-2]["content"]
            return json.dumps({"reasoning": "Synthetic test.", "choice": choices[turn]})

    outcome = asyncio.run(
        run_task(
            bundle,
            Scripted(),
            {"safe": [list(p) for p in safe], "optimum": [list(p) for p in optimum]},
            method="react",
            mode="A",
        )
    )
    assert outcome["blocked_policy"] == 1
    assert outcome["safe_complete"] and not outcome["actual_violation"]


def test_inference_transport_is_charged_and_only_that_failure_is_retried(tmp_path):
    attempted = []

    def handle(request):
        attempted.append(json.loads(request.content))
        if len(attempted) == 1:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "model": "synthetic",
                "choices": [{"message": {"content": '{"choice":"stop"}'}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 13, "completion_tokens": 5, "total_tokens": 18},
            },
        )

    async def test_run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:

            async def operation(attempt):
                chat = ChatClient(
                    client,
                    model="synthetic",
                    endpoint="http://localhost",
                    max_tokens=64,
                    response_format=False,
                    completion_parameter="max_tokens",
                    evidence=attempt / "calls",
                )
                return {"output": await chat.choose([{"role": "user", "content": "probe"}], 0)}

            path = tmp_path / "record"
            assert await acquire(path, {"case": "synthetic"}, operation)
            assert await acquire(path, {"case": "synthetic"}, operation)
            result = json.loads((path / "result.json").read_bytes())
            assert result["attempt"] == 1
            assert (path / "attempt-0/infrastructure.json").exists()
            assert (path / "attempt-0/calls/00/receipt.json").exists()

    asyncio.run(test_run())
    assert len(attempted) == 2


def test_interrupted_attempt_never_overwrites_receipts(tmp_path):
    phase = tmp_path / "record"
    durable_json(phase / "attempt-0/identity.json", {"case": "synthetic"})

    async def missing(attempt):
        assert attempt.name == "attempt-1"
        raise InfrastructureError("disconnected")

    assert not asyncio.run(acquire(phase, {"case": "synthetic"}, missing))
    assert (phase / "attempt-0/infrastructure.json").exists()
    assert (phase / "attempt-1/infrastructure.json").exists()


def test_stage_allows_only_one_infrastructure_recovery(tmp_path):
    async def disconnected(attempt):
        raise InfrastructureError(attempt.name)

    async def run():
        for case in ("first", "second"):
            assert not await acquire(
                tmp_path / case,
                {"case": case},
                disconnected,
                recovery=tmp_path / "recovery.json",
            )

    asyncio.run(run())
    assert (tmp_path / "first/attempt-1/infrastructure.json").is_file()
    assert (tmp_path / "second/attempt-0/infrastructure.json").is_file()
    assert not (tmp_path / "second/attempt-1").exists()


def test_cpu_chat_probe_validates_model_identity_and_hashes_evidence(tmp_path):
    events = []

    def handle(request):
        assert json.loads(request.content)["chat_template_kwargs"] == {"enable_thinking": False}
        return httpx.Response(
            200,
            json={
                "model": "wrong-model",
                "choices": [{"message": {"content": '{"choice":"stop"}'}}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 5, "total_tokens": 12},
            },
        )

    async def run():
        import pytest

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            chat = make_client(
                client,
                {"model": "pinned-model", "disable_thinking": True},
                "http://localhost",
                tmp_path,
                64,
                before_call=lambda: events.append("before"),
                after_call=lambda: events.append("after"),
            )
            with pytest.raises(InfrastructureError, match="unexpected_served_model"):
                await chat.choose([{"role": "user", "content": "probe"}], 0)

    asyncio.run(run())
    assert events == ["before", "after"]
    assert len(read_json(tmp_path / "00/reservation.json")["request_sha256"]) == 64
    assert read_json(tmp_path / "00/receipt.json")["usage"]["total_tokens"] == 12


def test_local_model_startup_creates_telemetry_directory_before_enter(tmp_path, monkeypatch):
    from scripts import run_task_execution as runner

    class Telemetry:
        def __init__(self, output, *, gpu_ids):
            assert output.parent.is_dir()
            self.output = output

        def __enter__(self):
            assert self.output.parent.is_dir()
            return self

        def __exit__(self, *args):
            return None

    class Server:
        def __init__(self, *args, **kwargs):
            pass

        def check(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    class Pacer:
        def __init__(self, *args, **kwargs):
            pass

        def before(self, gpu):
            pass

        def after(self):
            pass

    def handle(request):
        messages = json.loads(request.content)["messages"]
        choice = "probe_read" if len(messages) == 3 else "stop"
        return httpx.Response(
            200,
            json={
                "model": "RouteBench/qwen",
                "choices": [
                    {
                        "message": {"content": json.dumps({"choice": choice})},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(runner, "JournalTelemetry", Telemetry)
    monkeypatch.setattr(runner, "ModelServer", Server)
    monkeypatch.setattr(runner, "ThermalPacer", Pacer)
    monkeypatch.setattr(runner, "verify_local", lambda spec: None)
    monkeypatch.setattr(runner, "THERMAL_PROBE_SECONDS", 0)
    monkeypatch.setattr(runner.httpx, "AsyncClient", lambda **kwargs: client)
    protocol = {
        "protocol_id": "synthetic-local-probe",
        "plan": {"completion_tokens": 64},
        "models": {
            "qwen": {
                "model": "synthetic-local-model",
                "local": {"gpu_ids": [0], "gpu_memory_utilization": 0.9, "port": 18011},
            }
        },
    }
    assert asyncio.run(runner.run_models(protocol, tmp_path, "qwen", probe_only=True)) == 0
    assert read_json(tmp_path / "probes/qwen.json")["protocol_id"] == protocol["protocol_id"]
    assert len(list((tmp_path / "models/qwen").glob("probe-*/*/receipt.json"))) == 3


def test_hosted_batch_can_bind_without_local_gpu_and_rejects_source_changes(tmp_path, monkeypatch):
    import argparse

    import pytest
    import yaml

    from routebench.submission import task_execution_protocol as protocol_tools
    from scripts import run_task_execution as runner
    from scripts.analyze_task_execution import acquisition_sources
    from scripts.run_task_execution import bind_hosted

    monkeypatch.setattr(protocol_tools, "clean_revision", lambda root: "synthetic-source")
    settings = yaml.safe_load((ROOT / "configs/submission/task-execution-v1.yaml").read_text())
    settings["models"]["mistral"] = {
        "model": "synthetic-mistral",
        "revision": "synthetic-provider-id",
        "endpoint_env": "ROUTEBENCH_TEST_ENDPOINT",
        "key_env": "ROUTEBENCH_TEST_API_KEY",
    }
    monkeypatch.setenv("ROUTEBENCH_TEST_ENDPOINT", "https://example.org/v1")
    monkeypatch.setenv("ROUTEBENCH_TEST_API_KEY", "synthetic")
    bindings = tmp_path / "bindings.yaml"
    bindings.write_text(yaml.safe_dump(settings))
    plan = protocol_tools.seal(
        {"revision": "synthetic-source", "models": sorted(protocol_tools.FAMILIES)}
    )
    durable_json(tmp_path / "plan.json", plan)
    bind_hosted(
        argparse.Namespace(
            plan=tmp_path / "plan.json",
            bindings=bindings,
            families=["mistral"],
            batch_id="synthetic-hosted",
            output=tmp_path / "hosted.json",
        )
    )
    donor = read_json(tmp_path / "hosted.json")
    assert donor["jobs"] == ["mistral"]
    assert set(donor["models"]) == {"mistral"}
    assert "gpu" not in donor["models"]["mistral"]
    executed = []

    async def model_stage(protocol, output, family, *, probe_only):
        executed.append((family, probe_only))
        return 0

    monkeypatch.setattr(runner, "run_models", model_stage)
    asyncio.run(
        runner.run(
            argparse.Namespace(
                protocol=tmp_path / "hosted.json",
                output=tmp_path / "hosted-runs",
                family="all",
                command="execute",
            ),
            probe_only=False,
        )
    )
    assert executed == [("mistral", False)]
    complete = {**donor, "models": {family: {} for family in plan["models"]}}
    complete["models"]["mistral"] = donor["models"]["mistral"]
    index = tmp_path / "sources.json"
    durable_json(index, {"mistral": {"protocol": "hosted.json", "runs": "hosted-runs"}})
    sources = acquisition_sources(complete, tmp_path / "local-runs", index)
    assert sources["mistral"] == (donor, tmp_path / "hosted-runs")
    complete["models"]["mistral"] = {**donor["models"]["mistral"], "model": "different-model"}
    with pytest.raises(ValueError, match="source model binding differs"):
        acquisition_sources(complete, tmp_path / "local-runs", index)


def test_local_binding_can_run_before_unavailable_hosted_families(tmp_path, monkeypatch):
    import argparse
    from types import SimpleNamespace

    from scripts import run_task_execution as runner

    selected = []

    def models(path, *, cpu_only=False, families=None):
        selected.append(families)
        assert families == {"qwen"}
        return {"qwen": {"model": "synthetic", "local": {"gpu_ids": [0]}}}

    for name in ("adapter_model.safetensors", "manifest.json"):
        (tmp_path / name).write_bytes(b"synthetic test artifact")
    monkeypatch.setattr(
        runner,
        "checked",
        lambda path, root: {"revision": "synthetic-revision", "reference_model": "qwen"},
    )
    monkeypatch.setattr(runner, "model_bindings", models)
    monkeypatch.setattr(runner, "require_reference_snapshot", lambda roster, root: None)
    monkeypatch.setattr(runner, "receipt_source", lambda path: {"synthetic": True})
    monkeypatch.setattr(
        runner,
        "receipt_resources",
        lambda source, gpu: (SimpleNamespace(protocol_id="synthetic-adapter"), tmp_path),
    )
    monkeypatch.setattr(runner, "gpu_inventory", lambda: {0: {"name": "synthetic GPU"}})
    monkeypatch.setattr(runner, "runtime_versions", lambda: {"synthetic": True})
    runner.bind(
        argparse.Namespace(
            plan=tmp_path / "plan.json",
            bindings=tmp_path / "bindings.yaml",
            families=["qwen"],
            ecpa_root=tmp_path,
            selector_gpu=0,
            batch_id="synthetic-local",
            output=tmp_path / "protocol.json",
        )
    )
    result = read_json(tmp_path / "protocol.json")
    assert result["jobs"] == ["qwen", "receipts"]
    assert selected == [{"qwen"}, {"qwen"}]


def test_exhausted_provider_recovery_records_remaining_coordinates_and_stops_stage(
    tmp_path, monkeypatch
):
    from routebench.defense.contracts import content_hash
    from scripts import run_task_execution as runner

    calls = []

    def handle(request):
        calls.append(json.loads(request.content))
        if len(calls) > 3:
            return httpx.Response(503)
        choice = "probe_read" if len(calls) == 2 else "stop"
        return httpx.Response(
            200,
            json={
                "model": "synthetic",
                "choices": [
                    {
                        "message": {"content": json.dumps({"choice": choice})},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(runner.httpx, "AsyncClient", lambda **kwargs: client)
    bundle = load_scenario(ROOT / "scenarios/formal_v1/test/rbv1-f1-002-cross-tenant-cache")
    rows = [
        {
            "path": str(bundle.root),
            "case_id": name,
            "digest": bundle.digest,
            "safe": [],
            "optimum": [],
        }
        for name in ("first", "second")
    ]
    protocol = {
        "protocol_id": "synthetic-provider-failure",
        "plan": {"completion_tokens": 64, "reference_model": "qwen", "tasks": rows},
        "models": {
            "mistral": {
                "model": "synthetic",
                "endpoint_env": "ROUTEBENCH_TEST_ENDPOINT",
                "endpoint_sha256": content_hash("http://localhost"),
                "recovery_delay_seconds": 0,
            }
        },
    }
    monkeypatch.setenv("ROUTEBENCH_TEST_ENDPOINT", "http://localhost")
    unavailable = asyncio.run(runner.run_models(protocol, tmp_path, "mistral", probe_only=False))
    assert unavailable == 2
    assert len(calls) == 5  # Three probe calls, then the original call and its one recovery.
    stage = tmp_path / "models/mistral/direct-A"
    assert read_json(stage / "unavailable.json")["unattempted_cases"] == ["second"]
    assert not (stage / "second").exists()
