"""Host-specific inference placement frozen independently of the experiment matrix."""

from __future__ import annotations

import csv
import subprocess
import sys
from importlib.metadata import version
from itertools import chain
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class ServerBinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    gpu_ids: tuple[int, ...] = Field(min_length=1)
    gpu_memory_utilization: float = Field(gt=0, lt=1)
    port: int = Field(ge=1024, le=65535)

    @model_validator(mode="after")
    def distinct_devices(self) -> ServerBinding:
        if min(self.gpu_ids) < 0 or len(set(self.gpu_ids)) != len(self.gpu_ids):
            raise ValueError("server GPU IDs must be distinct physical indices")
        return self

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"


class HostBinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    batch_id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9-]+$")
    graph: dict[str, ServerBinding]
    supplement: ServerBinding
    selector_gpu: int = Field(ge=0)
    e9_workers: int = Field(ge=1)

    @classmethod
    def from_yaml(cls, path: Path) -> HostBinding:
        return cls.model_validate(yaml.safe_load(path.read_text()))

    @property
    def gpu_ids(self) -> tuple[int, ...]:
        return tuple(
            sorted(
                {
                    self.selector_gpu,
                    *chain.from_iterable(
                        item.gpu_ids for item in (*self.graph.values(), self.supplement)
                    ),
                }
            )
        )


def gpu_inventory() -> dict[int, dict[str, str]]:
    fields = ("index", "uuid", "name", "pci.bus_id", "memory.total", "driver_version")
    output = subprocess.check_output(
        ["nvidia-smi", f"--query-gpu={','.join(fields)}", "--format=csv,noheader,nounits"],
        text=True,
        timeout=10,
    )
    return {
        int(row[0]): dict(zip(fields[1:], row[1:], strict=True))
        for row in csv.reader(output.splitlines(), skipinitialspace=True)
    }


def runtime_identity(binding: HostBinding) -> dict[str, object]:
    inventory = gpu_inventory()
    return {
        "python": sys.version,
        "libraries": {
            name: version(name)
            for name in (
                "torch",
                "transformers",
                "vllm",
                "peft",
                "numpy",
                "z3-solver",
                "httpx",
                "pydantic",
            )
        },
        "gpus": {str(index): inventory[index] for index in binding.gpu_ids},
    }


def require_idle_gpus(gpu_ids: tuple[int, ...]) -> dict[int, str]:
    inventory = gpu_inventory()
    uuids = {index: inventory[index]["uuid"] for index in gpu_ids}
    output = subprocess.check_output(
        ["nvidia-smi", "--query-compute-apps=gpu_uuid", "--format=csv,noheader,nounits"],
        text=True,
        timeout=10,
    )
    if set(uuids.values()).intersection(output.splitlines()):
        raise RuntimeError("a bound GPU already has an active compute process")
    return uuids
