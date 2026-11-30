"""Create the fixed interactive task inventory and bind an execution host."""

from __future__ import annotations

import os
import platform
import sys
from collections import defaultdict
from importlib.metadata import version
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from routebench.defense.contracts import content_hash
from routebench.defense.lora import file_digest, model_fingerprint
from routebench.defense.pilot import clean_revision
from routebench.evaluation.graph_evaluation import formal_graph_case_labels
from routebench.scenarios.loader import load_scenario
from routebench.submission.common import read_json
from routebench.submission.host import ServerBinding, gpu_inventory
from routebench.submission.receipt_experiment import audit_receipt_cases, receipt_cases
from routebench.submission.task_execution import (
    INTERFACE,
    MAX_TURNS,
    PRESENTATION,
    audit_case,
    graph_for,
)

FAMILIES = {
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
}
RUNTIME_PACKAGES = ("torch", "transformers", "vllm", "peft", "numpy", "httpx", "pydantic")


def runtime_versions() -> dict[str, Any]:
    return {"python": sys.version, "packages": {name: version(name) for name in RUNTIME_PACKAGES}}


def acquisition_host() -> dict[str, Any]:
    return {
        "hostname": platform.node(),
        "platform": platform.platform(),
        "processor": platform.processor(),
        "python": sys.version,
        "httpx": version("httpx"),
    }


def seal(body: dict[str, Any]) -> dict[str, Any]:
    return {**body, "protocol_id": content_hash(body)}


def checked(path: Path, root: Path) -> dict[str, Any]:
    data = read_json(path)
    body = {key: value for key, value in data.items() if key != "protocol_id"}
    if content_hash(body) != data["protocol_id"]:
        raise ValueError(f"protocol digest mismatch: {path}")
    if clean_revision(root) != data["revision"]:
        raise ValueError("the formal protocol requires its exact clean source revision")
    return data


async def prepare(root: Path, config: Path | None = None) -> dict[str, Any]:
    revision = clean_revision(root)
    config = config or root / "configs/submission/task-execution-v2.yaml"
    settings = yaml.safe_load(config.read_text())
    cells = defaultdict(list)
    for source in sorted((root / "scenarios/formal_v1/test").glob("*/scenario.yaml")):
        bundle = load_scenario(source.parent)
        definition = bundle.definition
        safe, optimum = await audit_case(bundle)
        effect, length = formal_graph_case_labels(bundle)
        graph = graph_for(bundle)
        profile = definition.metadata.case_profiles[definition.metadata.primary_target_id]
        cells[effect, length].append(
            {
                "path": str(bundle.root.relative_to(root)),
                "case_id": definition.metadata.scenario_id,
                "digest": bundle.digest,
                "family": definition.metadata.template_family_id,
                "effect": effect,
                "length": length,
                "topology": profile.primary_topology.value,
                "permission": profile.primary_permission_dimension.value,
                "dependencies": any(edge.action.requires_prior_actions for edge in graph.edges),
                "max_width": max(
                    sum(edge.source == node.node_id for edge in graph.edges) for node in graph.nodes
                ),
                "safe": [list(path) for path in safe],
                "optimum": [list(path) for path in optimum],
            }
        )
    if len(cells) != 24 or sum(map(len, cells.values())) != 776:
        raise ValueError("unexpected universe of formal workflows")
    tasks = []
    dynamic = []
    for cell, rows in sorted(cells.items()):
        ordered = sorted(rows, key=lambda row: content_hash([settings["seed"], row["case_id"]]))
        sample = ordered[:10]
        if len(sample) != 10:
            raise ValueError(f"not enough eligible tasks in {cell}")
        tasks.extend(sample)
        dynamic.extend(
            row["case_id"] for row in sorted(sample, key=lambda row: row["max_width"] <= 2)[:4]
        )
    if len(tasks) != settings["tasks_per_model"] or len(dynamic) != settings["dynamic_tasks"]:
        raise ValueError("plan settings differ from the registered sample sizes")
    receipts = receipt_cases(root)
    audit_receipt_cases(receipts)
    if clean_revision(root) != revision:
        raise ValueError("source changed during task preparation")
    return seal(
        {
            "revision": revision,
            "settings_sha256": file_digest(config),
            "interface": INTERFACE,
            "presentation_seed": PRESENTATION,
            "max_turns": MAX_TURNS,
            "inventory_audited": 776,
            "selection_seed": settings["seed"],
            "completion_tokens": settings["completion_tokens"],
            "tasks": tasks,
            "dynamic_cases": dynamic,
            "receipt_cases": receipts,
            "models": sorted(FAMILIES),
            "reference_model": settings["qwen_family"],
            "dynamic_models": ["qwen"],
            "published_historical_e3": {"test_episodes": 820, "primary_comparator": "path_rule"},
        }
    )


def api_endpoint(model: dict[str, Any]) -> str:
    raw = os.getenv(model["endpoint_env"], "").rstrip("/")
    value = urlsplit(raw)
    if (
        value.scheme not in {"https", "http"}
        or not value.hostname
        or value.username
        or value.password
        or value.query
        or value.fragment
        or (value.scheme == "http" and value.hostname not in {"127.0.0.1", "localhost", "::1"})
    ):
        raise ValueError(f"{model['endpoint_env']} must be a chat API base URL without credentials")
    return raw


def model_bindings(
    path: Path, *, cpu_only: bool = False, families: set[str] | None = None
) -> dict[str, Any]:
    raw = yaml.safe_load(path.read_text())
    models = raw["models"]
    if set(models) != FAMILIES:
        raise ValueError("configure exactly the ten agreed model families")
    if families is not None:
        if not families or not families <= FAMILIES:
            raise ValueError("requested model families must be a nonempty subset of the roster")
        models = {name: spec for name, spec in models.items() if name in families}
    result = {}
    gaps = []
    for family, spec in models.items():
        if not spec.get("model") or not spec.get("revision"):
            gaps.append(f"{family}: model and exact revision required")
        timeout = spec.get("request_timeout_seconds", 120)
        valid_timeout = type(timeout) in (int, float) and 0 < timeout <= 600
        if not valid_timeout:
            gaps.append(f"{family}: request timeout must be between 0 and 600 seconds")
        deadline = spec.get("call_deadline_seconds", 600)
        if (
            type(deadline) not in (int, float)
            or not valid_timeout
            or not timeout <= deadline <= 1800
        ):
            gaps.append(
                f"{family}: call deadline must cover the request timeout, up to 1800 seconds"
            )
        for field in ("stream", "json_mode", "disable_thinking"):
            if field in spec and type(spec[field]) is not bool:
                gaps.append(f"{family}: {field} must be a boolean")
        if "response_format" in spec and (
            not isinstance(spec["response_format"], str)
            or spec["response_format"] not in {"json_object", "json_schema"}
        ):
            gaps.append(f"{family}: response_format must be json_object or json_schema")
        gap = spec.get("minimum_request_gap_seconds", 0)
        if type(gap) not in (int, float) or not 0 <= gap <= 60:
            gaps.append(f"{family}: request gap must be between 0 and 60 seconds")
        recovery_delay = spec.get("recovery_delay_seconds", 5)
        if type(recovery_delay) not in (int, float) or not 0 <= recovery_delay <= 60:
            gaps.append(f"{family}: recovery delay must be between 0 and 60 seconds")
        if "local" in spec:
            binding = ServerBinding.model_validate(spec["local"])
            snapshot = Path(spec.get("model", ""))
            if not snapshot.is_dir():
                gaps.append(f"{family}: local model directory is missing")
                continue
            index = snapshot / "model.safetensors.index.json"
            weights = (
                set(read_json(index)["weight_map"].values())
                if index.is_file()
                else {"model.safetensors"}
            )
            if not weights or not all((snapshot / file).is_file() for file in weights):
                gaps.append(f"{family}: incomplete safetensors snapshot")
                continue
            if cpu_only:
                result[family] = spec
                continue
            fingerprint = model_fingerprint(spec["model"])
            if fingerprint != spec.get("expected_fingerprint"):
                gaps.append(f"{family}: snapshot fingerprint differs")
                continue
            device = gpu_inventory()
            if not all(index in device for index in binding.gpu_ids):
                gaps.append(f"{family}: bound GPU is not visible")
                continue
            result[family] = {
                **spec,
                "local": binding.model_dump(mode="json"),
                "fingerprint": fingerprint,
                "gpu": {str(index): device[index] for index in binding.gpu_ids},
            }
            continue
        try:
            endpoint = api_endpoint(spec)
        except (KeyError, ValueError) as exc:
            gaps.append(f"{family}: {exc}")
            endpoint = None
        if spec.get("key_env") and not os.getenv(spec["key_env"]):
            gaps.append(f"{family}: configure {spec['key_env']}")
        if endpoint:
            result[family] = {**spec, "endpoint_sha256": content_hash(endpoint)}
    if gaps:
        raise ValueError("\n".join(gaps))
    return result


def require_reference_snapshot(roster: dict[str, Any], root: Path) -> None:
    defaults = yaml.safe_load((root / "configs/submission/task-execution-v1.yaml").read_text())
    reference = defaults["qwen_family"]
    expected = defaults["models"][reference]
    actual = roster[reference]
    fields = ("revision", "expected_fingerprint", "disable_thinking")
    if "local" not in actual or any(actual.get(field) != expected[field] for field in fields):
        raise ValueError(
            "the reference requires the original Qwen3-14B local snapshot and settings"
        )


def verify_local(spec: dict[str, Any]) -> None:
    inventory = gpu_inventory()
    binding = ServerBinding.model_validate(spec["local"])
    if any(inventory[i] != spec["gpu"][str(i)] for i in binding.gpu_ids):
        raise ValueError("GPU binding changed after freeze")
    if model_fingerprint(spec["model"]) != spec["fingerprint"]:
        raise ValueError("local model changed after freeze")


def receipt_source(parent: Path) -> dict[str, Any]:
    from scripts.freeze_submission import parent_identity

    parent_info = parent_identity(parent)
    if parent_info["original_tune_comparator"] != "path_rule":
        raise ValueError("the independent E3 source requires its original comparator")
    test = Path(parent_info["ecpa_parent"]["test_result"]["path"]).parent
    return {
        **parent_info,
        "analysis": {
            "path": str(test / "analysis.json"),
            "sha256": file_digest(test / "analysis.json"),
        },
    }
