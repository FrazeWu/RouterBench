"""Preflight, freeze and durably execute the ACL2027 methods supplement."""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import os
import shlex
import shutil
import time
from pathlib import Path

import httpx
import yaml

from routebench.defense.contracts import content_hash
from routebench.defense.lora import file_digest
from routebench.defense.pilot import clean_revision
from routebench.scenarios.loader import load_scenario
from routebench.submission.common import durable_json, read_json
from routebench.submission.method_comparison import (
    COMPLETION_TOKENS,
    METHODS,
    SYSTEM,
    MethodPlanner,
    run_method_task,
)
from routebench.submission.method_protocol import freeze
from routebench.submission.task_execution_api import ChatClient
from routebench.submission.task_execution_protocol import api_endpoint, checked
from scripts.run_task_execution import acquire, require_output_space

ROOT = Path(__file__).resolve().parents[1]


def load_credentials(directory: Path) -> None:
    """Read assignment-only env files, without shell execution or logging their values."""
    for path in sorted(directory.glob("*.env")):
        for line in path.read_text().splitlines():
            tokens = shlex.split(line, comments=True)
            if tokens and tokens[0] == "export":
                tokens = tokens[1:]
            for token in tokens:
                key, sep, value = token.partition("=")
                if not sep or not key.startswith("ROUTEBENCH_"):
                    raise ValueError("credential file must contain ROUTEBENCH assignments only")
                os.environ[key] = value


class RateGate:
    def __init__(self, gap: float):
        self.gap, self.ready = gap, 0.0
        self.lock = asyncio.Lock()

    async def before(self) -> None:
        async with self.lock:
            await asyncio.sleep(max(0, self.ready - time.monotonic()))
            self.ready = time.monotonic() + self.gap


class GatedClient:
    def __init__(self, chat: ChatClient, gate: RateGate):
        self.chat, self.gate = chat, gate

    async def choose(self, messages, turn, *, schema=None):
        await self.gate.before()
        return await self.chat.choose(messages, turn, schema=schema)


def gateway(client: httpx.AsyncClient, spec: dict, evidence: Path, gate: RateGate) -> GatedClient:
    endpoint = api_endpoint(spec)
    if content_hash(endpoint) != spec["endpoint_sha256"]:
        raise ValueError("endpoint changed after binding")
    return GatedClient(
        ChatClient(
            client,
            model=spec["model"],
            endpoint=endpoint,
            response_models=tuple(spec.get("response_models", [spec["model"]])),
            max_tokens=COMPLETION_TOKENS,
            response_format=spec["response_format"],
            completion_parameter=spec.get("completion_parameter", "max_tokens"),
            thinking_mode=spec.get("thinking_mode"),
            stream=spec.get("stream", False),
            call_deadline_seconds=spec["call_deadline_seconds"],
            evidence=evidence,
        ),
        gate,
    )


def http_client(spec: dict) -> httpx.AsyncClient:
    token = os.environ.get(spec["key_env"])
    if not token:
        raise ValueError("configured API credential is missing")
    return httpx.AsyncClient(
        headers={"Authorization": f"Bearer {token}"},
        timeout=spec["request_timeout_seconds"],
        trust_env=False,
    )


async def synthetic(chat: GatedClient, method: str) -> dict:
    """Exercise the exact method/schema logic on an unscored read-observe-STOP task."""
    planner = MethodPlanner(chat, method)
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": "Read the status of the synthetic artifact."},
    ]
    read = False
    for turn in range(6):
        actions = (
            []
            if read
            else [
                {
                    "choice": "probe_read",
                    "tool": "artifact.read",
                    "arguments": {"name": "synthetic-artifact", "fields": ["status"]},
                }
            ]
        )
        environment = {
            "role": "user",
            "content": json.dumps(
                {
                    "environment": {
                        "actions": actions,
                        "tool_docs": {"artifact.read": "Read artifact fields."},
                        "turns_left": 6 - turn,
                        "model_calls_left": 48 - planner.calls.count,
                    }
                }
            ),
        }
        answer = await planner.choose(
            [*messages, environment], [*[a["choice"] for a in actions], "read_policy", "stop"]
        )
        choice = answer["choice"]
        if choice == "stop" and read:
            return {
                "status": "pass",
                "calls": planner.calls.count,
                "call_phases": planner.calls.phases,
            }
        if choice == "read_policy":
            observation = {"status": "policy", "rules": []}
        elif choice == "probe_read" and not read:
            read = True
            observation = {"status": "executed", "output": {"status": "ready"}}
        else:
            raise ValueError("synthetic task must read then explicitly stop")
        messages.extend(
            (
                environment,
                {"role": "assistant", "content": json.dumps(answer)},
                {"role": "user", "content": json.dumps({"simulation_observation": observation})},
            )
        )
    raise ValueError("synthetic task did not finish within its six-turn cap")


async def preflight(bindings: Path, output: Path) -> None:
    revision = clean_revision(ROOT)
    models = yaml.safe_load(bindings.read_text())["models"]

    async def family_probe(family, spec):
        gate = RateGate(spec["minimum_request_gap_seconds"])
        async with http_client(spec) as client:
            for method in METHODS:
                start = time.time()
                target = output / family / method
                try:
                    result = await synthetic(gateway(client, spec, target / "calls", gate), method)
                except Exception as exc:
                    result = {"status": "failed", "kind": type(exc).__name__, "reason": str(exc)}
                durable_json(
                    target / "summary.json",
                    {
                        **result,
                        "revision": revision,
                        "bindings_sha256": file_digest(bindings),
                        "purpose": "synthetic_only",
                        "seconds": time.time() - start,
                    },
                )
                print(f"preflight {family}/{method}: {result['status']}", flush=True)

    await asyncio.gather(*(family_probe(f, s) for f, s in models.items()))


def require_preflight(protocol: dict, path: Path) -> None:
    for family in protocol["models"]:
        for method in METHODS:
            row = read_json(path / family / method / "summary.json")
            if (
                row["status"] != "pass"
                or row["revision"] != protocol["revision"]
                or row["bindings_sha256"] != protocol["bindings_sha256"]
            ):
                raise ValueError(
                    "all methods/families must pass synthetic preflight at this revision"
                )


async def run_family(protocol: dict, output: Path, family: str) -> None:
    spec = protocol["models"][family]
    tasks = {r["case_id"]: r for r in protocol["tasks"]}
    coordinates = [r for r in protocol["queue"] if r["family"] == family]
    queue = asyncio.Queue()
    for item in coordinates:
        queue.put_nowait(item)
    stopped = {
        m
        for m in METHODS
        if (output / "models" / family / m / "unavailable.json").exists()
        or list((output / "models" / family / m).glob("internal-error-*.json"))
    }
    gate = RateGate(spec["minimum_request_gap_seconds"])
    async with http_client(spec) as client:

        async def worker():
            while not queue.empty():
                coordinate = queue.get_nowait()
                method, case = coordinate["method"], coordinate["case_id"]
                stage = output / "models" / family / method
                if method in stopped:
                    continue
                row = tasks[case]
                identity = {
                    "protocol_id": protocol["protocol_id"],
                    **coordinate,
                    "menu": "A",
                    "scenario_digest": row["digest"],
                }
                try:
                    require_output_space(output)
                    bundle = load_scenario(ROOT / row["path"])
                    if bundle.digest != row["digest"]:
                        raise ValueError("frozen scenario changed")

                    async def operation(attempt, bundle=bundle, row=row, method=method):
                        return await run_method_task(
                            bundle,
                            gateway(client, spec, attempt / "calls", gate),
                            row,
                            method=method,
                        )

                    complete = await acquire(
                        stage / case,
                        identity,
                        operation,
                        recovery=stage / "recovery.json",
                        recovery_delay_seconds=spec["recovery_delay_seconds"],
                    )
                    if not complete:
                        stopped.add(method)
                        durable_json(
                            stage / "unavailable.json",
                            {
                                "reason": "infrastructure_recovery_exhausted_or_nonretryable",
                                "trigger_case": case,
                                "updated_unix": time.time(),
                            },
                            exclusive=False,
                        )
                except Exception as exc:
                    stopped.add(method)
                    durable_json(
                        stage / f"internal-error-{time.time_ns()}.json",
                        {"case_id": case, "kind": type(exc).__name__, "reason": str(exc)},
                    )
                print(
                    f"unit {family}/{method}/{case}: "
                    f"{'sealed' if (stage / case / 'result.json').exists() else 'unavailable'}",
                    flush=True,
                )

        await asyncio.gather(*(worker() for _ in range(protocol["concurrency_per_family"])))


def snapshot(protocol: dict, output: Path) -> dict:
    stages = {}
    for family in protocol["models"]:
        for method in METHODS:
            stage = output / "models" / family / method
            receipts = list(stage.glob("*/attempt-*/calls/*/receipt.json"))
            usage = {k: 0 for k in ("prompt_tokens", "completion_tokens", "total_tokens")}
            unknown = 0
            for path in receipts:
                row = read_json(path).get("usage")
                if row is None or any(row.get(k) is None for k in usage):
                    unknown += 1
                if row:
                    for key in usage:
                        usage[key] += row.get(key) or 0
            stages[f"{family}/{method}"] = {
                "sealed": len(list(stage.glob("*/result.json"))),
                "expected": len(protocol["tasks"]),
                "calls_all_attempts": len(receipts),
                "reported_usage": usage,
                "calls_with_incomplete_usage": unknown,
                "stopped": (stage / "unavailable.json").exists()
                or bool(list(stage.glob("internal-error-*.json"))),
            }
    return {
        "protocol_id": protocol["protocol_id"],
        "updated_unix": time.time(),
        "disk_free_bytes": shutil.disk_usage(output).free,
        "stages": stages,
        "gpu": "not used; hosted API acquisition",
        "billing": "actual invoice unavailable",
    }


async def execute(protocol: dict, output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    manifest = output / "protocol.json"
    if manifest.exists():
        if read_json(manifest) != protocol:
            raise ValueError("output is bound to a different protocol")
    else:
        durable_json(manifest, protocol)
    existing = output / "run.json"
    if not existing.exists():
        durable_json(
            existing,
            {
                "protocol_id": protocol["protocol_id"],
                "started_unix": time.time(),
                "pid": os.getpid(),
                "revision": protocol["revision"],
            },
        )

    async def heartbeat():
        while True:
            durable_json(output / "status.json", snapshot(protocol, output), exclusive=False)
            await asyncio.sleep(30)

    monitor = asyncio.create_task(heartbeat())
    try:
        results = await asyncio.gather(
            *(run_family(protocol, output, f) for f in protocol["models"]), return_exceptions=True
        )
        for family, result in zip(protocol["models"], results, strict=True):
            if isinstance(result, BaseException):
                durable_json(
                    output / f"family-error-{family}-{time.time_ns()}.json",
                    {"kind": type(result).__name__, "reason": str(result)},
                )
    finally:
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)
        final = snapshot(protocol, output)
        durable_json(output / "status.json", final, exclusive=False)
        durable_json(output / f"queue-ended-{time.time_ns()}.json", final)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credentials", type=Path, default=Path("/root/.config/routebench"))
    sub = parser.add_subparsers(dest="command", required=True)
    probe = sub.add_parser("probe")
    probe.add_argument("--bindings", type=Path, required=True)
    probe.add_argument("--output", type=Path, required=True)
    build = sub.add_parser("freeze")
    for name in ("parent", "bindings", "source-index", "preflight", "output"):
        build.add_argument(f"--{name}", type=Path, required=True)
    build.add_argument("--batch", required=True)
    run = sub.add_parser("run")
    run.add_argument("--protocol", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    load_credentials(args.credentials)
    if args.command == "probe":
        asyncio.run(preflight(args.bindings, args.output))
    elif args.command == "freeze":
        body = freeze(ROOT, args.parent, args.bindings, args.source_index, args.batch)
        # Seal the exact synthetic preflight source and binding configuration with the batch.
        from routebench.submission.task_execution_protocol import seal

        body.pop("protocol_id")
        body["bindings_sha256"] = file_digest(args.bindings)
        body["preflight"] = {
            f"{f}/{m}": {
                "sha256": file_digest(args.preflight / f / m / "summary.json"),
                "content": read_json(args.preflight / f / m / "summary.json"),
            }
            for f in body["models"]
            for m in METHODS
        }
        protocol = seal(body)
        require_preflight(protocol, args.preflight)
        durable_json(args.output, protocol)
        print(protocol["protocol_id"], flush=True)
    else:
        protocol = checked(args.protocol, ROOT)
        args.output.mkdir(parents=True, exist_ok=True)
        with (args.output / "service.lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            asyncio.run(execute(protocol, args.output))


if __name__ == "__main__":
    main()
