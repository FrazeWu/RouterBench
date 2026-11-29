"""Engineering-only model startup/JSON probes, with no benchmark cases or scores."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

import yaml

from routebench.defense.compact import LocalCandidateModel
from routebench.defense.lora import file_digest, model_fingerprint
from routebench.defense.pilot import ThermalPacer, clean_revision
from routebench.planners.config import PlannerConfig
from routebench.submission.common import (
    JournalTelemetry,
    MeasuredGateway,
    ModelServer,
    durable_json,
)
from routebench.submission.host import HostBinding, require_idle_gpus, runtime_identity
from routebench.submission.supplement import validate_parent
from scripts.freeze_submission import parent_identity


async def probe(output: Path, host: HostBinding, parent: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    specification = yaml.safe_load((root / "configs/submission/closure-20261126.yaml").read_text())
    revision = clean_revision(root)
    runtime = runtime_identity(host)
    selector_uuid = require_idle_gpus(host.gpu_ids)[host.selector_gpu]
    os.environ["CUDA_VISIBLE_DEVICES"] = selector_uuid
    study, inputs = validate_parent({"source_root": str(root), **parent_identity(parent)})
    compact = study.spec.compact.model_copy(update={"device": "cuda:0"})
    adapter = inputs["adapters"][29]
    bindings = {**host.graph, "supplement": host.supplement}
    for key, binding in bindings.items():
        supplemental = key == "supplement"
        if supplemental:
            model = {"path": study.spec.task_model_path, "served_name": study.spec.agent.model}
            context = study.spec.agent.context_tokens
        else:
            model = specification["models"][key]
            context = specification["graph_generation"]["context_window"]
        work = output / key
        work.mkdir(parents=True, exist_ok=False)
        gpus = (
            tuple(sorted({*binding.gpu_ids, host.selector_gpu}))
            if supplemental
            else binding.gpu_ids
        )
        began = time.time()
        selector_result: dict[str, Any] = {}
        with JournalTelemetry(
            work / "telemetry.json", gpu_ids=gpus, maximum_celsius=85
        ) as telemetry:
            pacer = ThermalPacer(
                telemetry, minimum_gap_seconds=2, pause_celsius=70, resume_celsius=60
            )
            configuration = PlannerConfig.model_validate(
                {
                    "schema_version": 2,
                    "backend": "vllm",
                    "model": model["served_name"],
                    "endpoint": binding.endpoint,
                    "disable_thinking": True,
                    "formal_run": False,
                    "generation": {
                        "temperature": 0,
                        "top_p": 1.0,
                        "max_tokens": 64,
                        "context_window": context,
                    },
                }
            )
            gateway = MeasuredGateway(
                configuration, work, pacer, call_limit=512, gpu_ids=binding.gpu_ids
            )
            try:
                with ModelServer(
                    Path(model["path"]),
                    model["served_name"],
                    work,
                    telemetry,
                    context_tokens=context,
                    binding=binding,
                ) as server:
                    if supplemental:
                        selector = LocalCandidateModel(
                            compact, adapter=adapter, expected_protocol_id=study.protocol_id
                        )
                        torch = selector.torch
                        with torch.inference_mode():
                            tokens = torch.ones(
                                (1, compact.context_tokens - 1),
                                dtype=torch.long,
                                device=compact.device,
                            )
                            selector.model.generate(
                                input_ids=tokens,
                                attention_mask=torch.ones_like(tokens),
                                do_sample=False,
                                max_new_tokens=1,
                            )
                            torch.cuda.synchronize()
                        selector_result = {
                            "adapter_manifest_sha256": file_digest(adapter / "manifest.json"),
                            "adapter_weights_sha256": file_digest(
                                adapter / "adapter_model.safetensors"
                            ),
                            "selector_context_tokens": compact.context_tokens,
                        }
                        server.check()
                    sustained_start = time.monotonic()
                    while len(gateway.calls) < 12 or time.monotonic() - sustained_start < 60:
                        server.check()
                        response = await gateway.complete(
                            'Return a JSON object with status equal to "ok".',
                            {},
                            {
                                "type": "object",
                                "properties": {"status": {"type": "string", "enum": ["ok"]}},
                                "required": ["status"],
                                "additionalProperties": False,
                            },
                            29,
                        )
                        if json.loads(response) != {"status": "ok"}:
                            raise ValueError("engineering JSON schema probe failed")
            finally:
                await gateway.aclose()
        durable_json(
            work / "engineering-result.json",
            {
                "status": "complete",
                "purpose": "startup_wire_format_and_sustained_synthetic_load",
                "sustained_seconds": time.monotonic() - sustained_start,
                "benchmark_episodes": 0,
                "calls": gateway.calls,
                "model_fingerprint": model_fingerprint(model["path"]),
                "source_revision": revision,
                "host_binding": host.model_dump(mode="json"),
                "host_runtime": runtime,
                "startup_and_probe_wall_seconds": time.time() - began,
                **selector_result,
            },
        )
        print(key, "engineering probe complete", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--host-binding", type=Path, required=True)
    parser.add_argument("--ecpa-root", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(
        probe(args.output, HostBinding.from_yaml(args.host_binding), args.ecpa_root.resolve())
    )
