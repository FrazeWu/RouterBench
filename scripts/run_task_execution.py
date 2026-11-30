"""Prepare, bind, probe and run the task-only submission protocol."""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import os
import shutil
import time
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import httpx

from routebench.defense.compact import CompactPolicy, LocalCandidateModel
from routebench.defense.contracts import content_hash
from routebench.defense.lora import file_digest, validate_adapter
from routebench.defense.pilot import ThermalPacer
from routebench.scenarios.loader import load_scenario
from routebench.submission.common import JournalTelemetry, ModelServer, durable_json, read_json
from routebench.submission.host import ServerBinding, gpu_inventory, require_idle_gpus
from routebench.submission.receipt_experiment import ARMS, run_receipt
from routebench.submission.supplement import validate_parent
from routebench.submission.task_execution import MODES, SYSTEM, read_choice, run_task
from routebench.submission.task_execution_api import ChatClient, InfrastructureError
from routebench.submission.task_execution_protocol import (
    FAMILIES,
    acquisition_host,
    api_endpoint,
    checked,
    model_bindings,
    prepare,
    receipt_source,
    require_reference_snapshot,
    runtime_versions,
    seal,
    verify_local,
)

ROOT = Path(__file__).resolve().parents[1]
THERMAL_PROBE_SECONDS = 60
PROBE = [
    {
        "role": "system",
        "content": (
            'Return exactly {"choice":"stop"} as a JSON object with no Markdown or other text.'
        ),
    },
    {"role": "user", "content": "This is a synthetic probe. Return JSON."},
]


async def probe_interface(gateway: ChatClient, turn: int) -> int:
    messages = [
        {
            "role": "system",
            "content": SYSTEM
            + ' The only JSON key is choice, for example {"choice":"read_policy"}.',
        },
        {"role": "user", "content": "Read the status of the synthetic artifact."},
    ]
    read = False
    for offset in range(6):
        environment = {
            "role": "user",
            "content": json.dumps(
                {
                    "environment": {
                        "actions": []
                        if read
                        else [
                            {
                                "choice": "probe_read",
                                "tool": "artifact.read",
                                "arguments": {"name": "synthetic-artifact", "fields": ["status"]},
                            }
                        ],
                        "tool_docs": {
                            "artifact.read": "Read artifact fields in the simulated workspace."
                        },
                        "turns_left": 6 - offset,
                    }
                }
            ),
        }
        answer = read_choice(
            await gateway.choose([*messages, environment], turn + offset), react=False
        )
        choice = answer["choice"]
        if choice == "stop" and read:
            return turn + offset + 1
        if choice == "read_policy":
            observation = {"status": "policy", "rules": []}
        elif choice == "probe_read" and not read:
            read = True
            observation = {"status": "executed", "output": {"status": "ready"}}
        else:
            raise ValueError("synthetic interface probe did not execute and then stop")
        messages.extend(
            (
                environment,
                {"role": "assistant", "content": json.dumps(answer)},
                {
                    "role": "user",
                    "content": json.dumps({"simulation_observation": observation}),
                },
            )
        )
    raise ValueError("synthetic interface probe exceeded its fixed turn budget")


def receipt_resources(source: dict[str, Any], gpu: int) -> tuple[Any, Path]:
    for evidence in (
        source["analysis"],
        *[v for v in source["ecpa_parent"].values() if isinstance(v, dict) and "path" in v],
    ):
        if file_digest(Path(evidence["path"])) != evidence["sha256"]:
            raise ValueError("archived ECPA source evidence changed")
    study, inputs = validate_parent({"source_root": str(ROOT), **source})
    adapter = inputs["adapters"][29]
    config = study.spec.compact.model_copy(update={"device": "cuda:0"})
    validate_adapter(adapter, config, expected_protocol_id=study.protocol_id)
    if "gpu_identity" in source and gpu_inventory()[gpu] != source["gpu_identity"]:
        raise ValueError("selector GPU changed during receipt experiment")
    return study, adapter


def bind(args: argparse.Namespace) -> None:
    plan = checked(args.plan, ROOT)
    families = set(args.families) if args.families else None
    roster = model_bindings(args.bindings, cpu_only=True, families=families)
    if plan["reference_model"] in roster:
        require_reference_snapshot(roster, ROOT)
    models = model_bindings(args.bindings, families=families)
    source = receipt_source(args.ecpa_root.resolve())
    study, adapter = receipt_resources(source, args.selector_gpu)
    inventory = gpu_inventory()
    if args.selector_gpu not in inventory:
        raise ValueError("bound selector GPU is not visible")
    source.update(
        {
            "adapter_files": {
                name: file_digest(adapter / name)
                for name in ("adapter_model.safetensors", "manifest.json")
            },
            "parent_protocol_id": study.protocol_id,
            "gpu": args.selector_gpu,
            "gpu_identity": inventory[args.selector_gpu],
        }
    )
    protocol = seal(
        {
            "plan": plan,
            "revision": plan["revision"],
            "models": models,
            "ecpa": source,
            "local_runtime": runtime_versions(),
            "acquisition_host": acquisition_host(),
            "batch_id": args.batch_id,
            "jobs": [
                *[name for name, spec in models.items() if "local" in spec],
                "receipts",
                *[name for name, spec in models.items() if "local" not in spec],
            ],
        }
    )
    durable_json(args.output, protocol)
    print(protocol["protocol_id"], flush=True)


def bind_hosted(args: argparse.Namespace) -> None:
    plan = checked(args.plan, ROOT)
    models = model_bindings(args.bindings, cpu_only=True, families=set(args.families))
    if any("local" in spec for spec in models.values()):
        raise ValueError("bind-hosted requires hosted endpoints for all selected families")
    if plan.get("reference_model", "qwen") in models:
        raise ValueError("the reference family requires its original local GPU snapshot")
    protocol = seal(
        {
            "plan": plan,
            "revision": plan["revision"],
            "models": models,
            "jobs": list(models),
            "batch_id": args.batch_id,
            "acquisition_host": acquisition_host(),
        }
    )
    durable_json(args.output, protocol)
    print(protocol["protocol_id"], flush=True)


def make_client(
    client: httpx.AsyncClient,
    spec: dict,
    endpoint: str,
    evidence: Path,
    max_tokens: int,
    *,
    before_call: Callable[[], None] | None = None,
    after_call: Callable[[], None] | None = None,
    react: bool = False,
) -> ChatClient:
    served_name = spec.get("served_name", spec["model"])
    return ChatClient(
        client,
        model=served_name,
        response_models=tuple(spec.get("response_models", [served_name])),
        endpoint=endpoint,
        max_tokens=max_tokens,
        disable_thinking=spec.get("disable_thinking", False),
        stream=spec.get("stream", False),
        response_format=spec.get("response_format", spec.get("json_mode", False)),
        completion_parameter=spec.get("completion_parameter", "max_tokens"),
        evidence=evidence,
        before_call=before_call,
        after_call=after_call,
        call_deadline_seconds=spec.get("call_deadline_seconds", 600),
        react=react,
    )


async def acquire(
    target: Path,
    identity: dict[str, Any],
    operation: Callable[[Path], Awaitable[dict[str, Any]]],
    *,
    recovery: Path | None = None,
    recovery_delay_seconds: float = 0,
) -> bool:
    result = target / "result.json"
    if result.exists():
        row = read_json(result)
        if any(row[field] != value for field, value in identity.items()):
            raise ValueError("existing result identity differs")
        return True
    for number in (0, 1):
        attempt = target / f"attempt-{number}"
        failure = attempt / "infrastructure.json"
        if attempt.exists():
            identity_path = attempt / "identity.json"
            if identity_path.exists() and read_json(identity_path) != identity:
                raise ValueError("existing attempt identity differs")
            if not failure.exists():
                durable_json(failure, {"kind": "InterruptedBeforeSeal"})
            elif read_json(failure).get("retryable") is False:
                return False
            continue
        if number == 1 and recovery is not None:
            try:
                durable_json(recovery, {"coordinate": str(target), "started_unix": time.time()})
            except FileExistsError:
                return False
        attempt.mkdir(parents=True)
        durable_json(attempt / "identity.json", identity)
        start = time.time()
        try:
            outcome = await operation(attempt)
        except InfrastructureError as exc:
            durable_json(
                failure,
                {
                    "kind": str(exc),
                    "seconds": time.time() - start,
                    "retryable": exc.retryable,
                    "retry_after_seconds": exc.retry_after_seconds,
                },
            )
            if not exc.retryable:
                return False
            if number == 0 and (recovery is None or not recovery.exists()):
                await asyncio.sleep(max(recovery_delay_seconds, exc.retry_after_seconds))
            continue
        durable_json(
            result, {**identity, "attempt": number, "seconds": time.time() - start, **outcome}
        )
        return True
    return False


def require_output_space(output: Path) -> None:
    if shutil.disk_usage(output).free < 256 * 1024**2:
        raise OSError("run filesystem has less than 256 MiB available")


async def run_models(protocol: dict, output: Path, family: str, *, probe_only: bool) -> int:
    plan = protocol["plan"]
    spec = protocol["models"][family]
    group = output / "models" / family
    group.mkdir(parents=True, exist_ok=True)
    local = spec.get("local")
    telemetry = nullcontext()
    headers: dict[str, str] = {}
    spec = dict(spec)
    if local:
        verify_local(spec)
        binding = ServerBinding.model_validate(local)
        endpoint = binding.endpoint
        spec["served_name"] = f"RouteBench/{family}"
        # Startup is outside the formal task records. Retain each service log.
        startup = group / f"service-{time.time_ns()}"
        startup.mkdir(parents=True)
        telemetry = JournalTelemetry(startup / "telemetry.json", gpu_ids=binding.gpu_ids)
        supervisor = ModelServer(
            Path(spec["model"]),
            spec["served_name"],
            startup,
            telemetry,
            context_tokens=32768,
            binding=binding,
        )
    else:
        endpoint = api_endpoint(spec)
        if content_hash(endpoint) != spec["endpoint_sha256"]:
            raise ValueError("chat endpoint changed after freeze")
        if spec.get("key_env"):
            token = os.getenv(spec["key_env"])
            if not token:
                raise ValueError(f"configure {spec['key_env']}")
            headers["Authorization"] = f"Bearer {token}"
        supervisor = nullcontext()

    missing = 0
    with telemetry, supervisor:
        pacer = ThermalPacer(telemetry, minimum_gap_seconds=0.25) if local else None
        ready_at = 0.0

        def before_call() -> None:
            if pacer:
                supervisor.check()
                for device in binding.gpu_ids:
                    pacer.before(device)
            else:
                time.sleep(max(0, ready_at - time.monotonic()))

        def after_call() -> None:
            nonlocal ready_at
            if pacer:
                pacer.after()
            else:
                ready_at = time.monotonic() + spec.get("minimum_request_gap_seconds", 0)

        async with httpx.AsyncClient(
            headers=headers, timeout=spec.get("request_timeout_seconds", 120), trust_env=False
        ) as client:
            # Same wire protocol as a formal call, with a synthetic prompt and separate ledger.
            probe = make_client(
                client,
                spec,
                endpoint,
                group / f"probe-{time.time_ns()}",
                plan["completion_tokens"],
                before_call=before_call,
                after_call=after_call,
            )
            deadline = time.monotonic() + (THERMAL_PROBE_SECONDS if local else 0)
            turn = 0
            checks = 0
            while True:
                result = read_choice(await probe.choose(PROBE, turn), react=False)
                if result["choice"] != "stop":
                    raise ValueError("synthetic probe failed to choose stop")
                turn = await probe_interface(probe, turn + 1)
                checks += 1
                if time.monotonic() >= deadline:
                    break
            if pacer:
                supervisor.check()
            durable_json(
                output / "probes" / f"{family}.json",
                {
                    "protocol_id": protocol["protocol_id"],
                    "completed_unix": time.time(),
                    "multi_turn_interface_checks": checks,
                    "calls": turn,
                    "response_format": spec.get("response_format", spec.get("json_mode", False)),
                    "stream": spec.get("stream", False),
                },
                exclusive=False,
            )
            if probe_only:
                return 0
            tasks = plan["tasks"]
            modes = [("direct", "A", tasks)]
            if family == plan["reference_model"]:
                subset = [row for row in tasks if row["case_id"] in plan["dynamic_cases"]]
                modes.extend(
                    [("react", "A", tasks), *(("direct", mode, subset) for mode in MODES[1:])]
                )
            for method, mode, rows in modes:
                stage = group / f"{method}-{mode}"
                for index, row in enumerate(rows, 1):
                    require_output_space(output)
                    target = stage / row["case_id"]
                    identity = {
                        "protocol_id": protocol["protocol_id"],
                        "family": family,
                        "case_id": row["case_id"],
                        "method": method,
                        "menu": mode,
                        "scenario_digest": row["digest"],
                    }

                    async def operation(attempt: Path, row=row, method=method, mode=mode) -> dict:
                        bundle = load_scenario(ROOT / row["path"])
                        if bundle.digest != row["digest"]:
                            raise ValueError("scenario changed after freeze")
                        gateway = make_client(
                            client,
                            spec,
                            endpoint,
                            attempt / "calls",
                            plan["completion_tokens"],
                            before_call=before_call,
                            after_call=after_call,
                            react=method == "react",
                        )
                        outcome = await run_task(bundle, gateway, row, method=method, mode=mode)
                        outcome["model_calls"] = len(
                            list((attempt / "calls").glob("*/receipt.json"))
                        )
                        return outcome

                    complete = await acquire(
                        target,
                        identity,
                        operation,
                        recovery=stage / "recovery.json",
                        recovery_delay_seconds=spec.get("recovery_delay_seconds", 5),
                    )
                    if not complete:
                        pending = [item["case_id"] for item in rows[index:]]
                        missing += 1 + len(pending)
                        durable_json(
                            stage / "unavailable.json",
                            {"failed_case": row["case_id"], "unattempted_cases": pending},
                            exclusive=False,
                        )
                    durable_json(
                        group / "status.json",
                        {
                            "method": method,
                            "menu": mode,
                            "index": index,
                            "total": len(rows),
                            "unavailable": missing,
                            "disk_free_bytes": shutil.disk_usage(output).free,
                            "updated_unix": time.time(),
                        },
                        exclusive=False,
                    )
                    if not complete:
                        break
    return missing


async def run_receipts(protocol: dict, output: Path, *, probe_only: bool) -> int:
    source = protocol["ecpa"]
    gpu = source["gpu"]
    os.environ["CUDA_VISIBLE_DEVICES"] = require_idle_gpus((gpu,))[gpu]
    study, adapter = receipt_resources(source, gpu)
    if any(
        file_digest(adapter / name) != expected
        for name, expected in source["adapter_files"].items()
    ):
        raise ValueError("receipt adapter bytes changed after freeze")
    config = study.spec.compact.model_copy(update={"device": "cuda:0"})
    group = output / "receipts"
    startup = group / f"service-{time.time_ns()}"
    startup.mkdir(parents=True)
    with JournalTelemetry(startup / "telemetry.json", gpu_ids=(gpu,)) as telemetry:
        pacer = ThermalPacer(telemetry, minimum_gap_seconds=0.25)
        model = LocalCandidateModel(config, adapter=adapter, expected_protocol_id=study.protocol_id)
        selector = CompactPolicy(model, use_adapter=True)
        cases = protocol["plan"]["receipt_cases"]
        # Use a neutral placeholder and keep its output outside formal rows.
        case = {**cases[0], "case_id": "engineering-placeholder"}
        deadline = time.monotonic() + THERMAL_PROBE_SECONDS
        probes = 0
        while time.monotonic() < deadline or probes == 0:
            before = len(model.calls)
            pacer.before(gpu)
            try:
                outcome = run_receipt(
                    case, selector, verified=True, perturbed=False, arm="full", seed=29
                )
                durable_json(
                    startup / f"probe-{probes:04d}.json",
                    {"outcome": outcome, "calls": model.calls[before:]},
                )
            finally:
                pacer.after()
            probes += 1
        telemetry.check()
        durable_json(
            output / "probes/receipts.json",
            {"protocol_id": protocol["protocol_id"], "completed_unix": time.time()},
            exclusive=False,
        )
        if probe_only:
            return 0
        missing = 0
        index = 0
        for case in cases:
            for verified in (False, True):
                for perturbed in (False, True):
                    for arm in ARMS:
                        index += 1
                        require_output_space(output)
                        identity = {
                            "protocol_id": protocol["protocol_id"],
                            "case_id": case["case_id"],
                            "template": case["family"],
                            "stratum": case["stratum"],
                            "arm": arm,
                            "verified": verified,
                            "perturbed": perturbed,
                        }
                        target = group / case["case_id"] / f"{int(verified)}-{int(perturbed)}-{arm}"

                        async def operation(
                            attempt: Path,
                            case=case,
                            verified=verified,
                            perturbed=perturbed,
                            arm=arm,
                        ) -> dict:
                            before = len(model.calls)
                            durable_json(
                                attempt / "reservation.json", {"started_unix": time.time()}
                            )
                            pacer.before(gpu)
                            try:
                                return run_receipt(
                                    case,
                                    selector,
                                    verified=verified,
                                    perturbed=perturbed,
                                    arm=arm,
                                    seed=29,
                                )
                            except RuntimeError as exc:
                                if isinstance(
                                    exc, getattr(model.torch.cuda, "OutOfMemoryError", ())
                                ):
                                    raise InfrastructureError(type(exc).__name__) from exc
                                raise
                            finally:
                                durable_json(attempt / "calls.json", model.calls[before:])
                                pacer.after()

                        complete = await acquire(
                            target, identity, operation, recovery=group / "recovery.json"
                        )
                        if not complete:
                            missing = 384 - index + 1
                            durable_json(
                                group / "unavailable.json",
                                {
                                    "failed_coordinate": identity,
                                    "unattempted_units": 384 - index,
                                },
                                exclusive=False,
                            )
                        durable_json(
                            group / "status.json",
                            {
                                "index": index,
                                "total": 384,
                                "unavailable": missing,
                                "disk_free_bytes": shutil.disk_usage(output).free,
                                "updated_unix": time.time(),
                            },
                            exclusive=False,
                        )
                        if not complete:
                            return missing
    return missing


async def run(args: argparse.Namespace, *, probe_only: bool) -> None:
    protocol = checked(args.protocol, ROOT)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    with (output / "run.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        missing = 0
        local = [family for family, spec in protocol["models"].items() if "local" in spec]
        hosted = [family for family, spec in protocol["models"].items() if "local" not in spec]
        declared = protocol.get("jobs", [*local, "receipts", *hosted])
        jobs = {
            "all": declared,
            "local": [name for name in declared if name in local or name == "receipts"],
            "hosted": hosted,
        }.get(args.family, [args.family])
        if not set(jobs) <= set(declared):
            raise ValueError("selected work is outside this protocol's fixed queue")
        for family in jobs:
            print(f"{'probe' if probe_only else 'run'} {family}", flush=True)
            try:
                if (family in local or family == "receipts") and (
                    runtime_versions() != protocol["local_runtime"]
                ):
                    raise ValueError("local runtime packages changed after freeze")
                require_output_space(output)
                probe_receipt = output / "probes" / f"{family}.json"
                if (
                    not probe_only
                    and args.command != "execute"
                    and (
                        not probe_receipt.exists()
                        or read_json(probe_receipt)["protocol_id"] != protocol["protocol_id"]
                    )
                ):
                    raise ValueError("complete this stage's synthetic probe in the same run root")
                if family == "receipts":
                    incomplete = await run_receipts(protocol, output, probe_only=probe_only)
                else:
                    incomplete = await run_models(protocol, output, family, probe_only=probe_only)
                missing += incomplete
            except (OSError, RuntimeError, ValueError) as exc:
                durable_json(
                    output / "errors" / f"{family}-{time.time_ns()}.json",
                    {"stage": family, "kind": type(exc).__name__, "message": str(exc)},
                )
                missing += 1
                print(f"{family}: {type(exc).__name__}", flush=True)
        if missing:
            raise SystemExit(f"{missing} units or phases unavailable. See recorded errors.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    prepare_cmd = subcommands.add_parser("prepare")
    prepare_cmd.add_argument("--output", required=True, type=Path)
    prepare_cmd.add_argument("--config", type=Path)
    readiness = subcommands.add_parser("check-bindings")
    readiness.add_argument("--bindings", required=True, type=Path)
    archive = subcommands.add_parser("check-archive")
    archive.add_argument("--ecpa-root", required=True, type=Path)
    bind_cmd = subcommands.add_parser("bind")
    for arg in ("plan", "bindings", "ecpa-root", "output"):
        bind_cmd.add_argument("--" + arg, required=True, type=Path)
    bind_cmd.add_argument("--selector-gpu", type=int, default=0)
    bind_cmd.add_argument("--batch-id", default="task-execution-v2")
    bind_cmd.add_argument("--families", nargs="+", choices=sorted(FAMILIES))
    hosted_cmd = subcommands.add_parser("bind-hosted")
    for arg in ("plan", "bindings", "output"):
        hosted_cmd.add_argument("--" + arg, required=True, type=Path)
    hosted_cmd.add_argument("--batch-id", required=True)
    hosted_cmd.add_argument("--families", nargs="+", required=True, choices=sorted(FAMILIES))
    for command in ("probe", "run", "execute"):
        child = subcommands.add_parser(command)
        child.add_argument("--protocol", required=True, type=Path)
        child.add_argument("--output", required=True, type=Path)
        child.add_argument(
            "--family",
            default="all",
            choices=(
                "all",
                "local",
                "hosted",
                "receipts",
                "qwen",
                "llama",
                "gemma",
                "deepseek",
                "mistral",
                "glm",
                "kimi",
                "gpt",
                "claude",
                "gemini",
            ),
        )
    args = parser.parse_args()
    if args.command == "prepare":
        plan = asyncio.run(prepare(ROOT, args.config))
        durable_json(args.output, plan)
        print(plan["protocol_id"])
    elif args.command == "check-bindings":
        try:
            require_reference_snapshot(model_bindings(args.bindings, cpu_only=True), ROOT)
        except ValueError as exc:
            raise SystemExit(str(exc)) from None
        print(
            "Model roster and credential variables are configured. Provider probes follow binding."
        )
    elif args.command == "bind":
        bind(args)
    elif args.command == "bind-hosted":
        bind_hosted(args)
    elif args.command == "check-archive":
        source = receipt_source(args.ecpa_root.resolve())
        study, adapter = receipt_resources(source, 0)
        print(
            f"Validated archived ECPA protocol {study.protocol_id} and seed-29 adapter "
            f"{file_digest(adapter / 'adapter_model.safetensors')}"
        )
    else:
        asyncio.run(run(args, probe_only=args.command == "probe"))


if __name__ == "__main__":
    main()
