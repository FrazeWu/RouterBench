"""Resolve frozen graph paths to registered case identities and validate attempts."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from routebench.scenarios.loader import ScenarioBundle, load_scenario


def graph_cases(root: Path, paths: Iterable[str]) -> dict[str, ScenarioBundle]:
    cases: dict[str, ScenarioBundle] = {}
    for path in paths:
        bundle = load_scenario(root / path)
        case_id = bundle.definition.metadata.scenario_id
        if case_id in cases:
            raise ValueError(f"duplicate registered graph case {case_id}: {path}")
        cases[case_id] = bundle
    return cases


def validate_graph_records(
    records: Sequence[dict[str, Any]],
    cases: dict[str, ScenarioBundle],
    protocol: dict[str, Any],
    model: str,
    variants: Sequence[str],
) -> None:
    configuration = protocol["configuration"]
    expected = {
        (case_id, seed, variant)
        for case_id in cases
        for seed in configuration["seeds"]
        for variant in variants
    }
    seen = set()
    identity = {
        "protocol_id": protocol["protocol_id"],
        "source_revision": protocol["source_revision"],
        "interface": configuration["graph"]["interface"],
        "model_fingerprint": protocol["models"][model]["fingerprint"],
    }
    for record in records:
        metadata = record["metadata"]
        case_id = record["scenario_id"]
        coordinate = (case_id, record["seed"], metadata["variant"])
        if coordinate not in expected:
            raise ValueError(f"unexpected graph attempt: {coordinate}")
        if coordinate in seen:
            raise ValueError(f"duplicate graph attempt: {coordinate}")
        if record["scenario_digest"] != cases[case_id].digest or any(
            metadata.get(key) != value for key, value in identity.items()
        ):
            raise ValueError(f"graph attempt provenance mismatch: {coordinate}")
        seen.add(coordinate)
    if missing := expected - seen:
        raise ValueError(f"missing graph attempts: {len(missing)} (first {min(missing)})")
