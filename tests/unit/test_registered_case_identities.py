from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from routebench.evaluation.graph_evaluation import registered_case_identities
from routebench.scenarios import load_scenario

PROJECT_ROOT = Path(__file__).parents[2]
GRAPH_SCENARIO = PROJECT_ROOT / "scenarios/formal_v1/test/rbv1_f1_001_multi_source_reconciliation"


def test_directory_alias_resolves_to_registered_scenario_id(tmp_path: Path) -> None:
    registered = load_scenario(GRAPH_SCENARIO).definition.metadata.scenario_id
    shutil.copytree(GRAPH_SCENARIO, tmp_path / "cases" / "alias-dir")
    (identity,) = registered_case_identities(tmp_path, ["cases/alias-dir"])
    assert identity.scenario_id == registered
    assert identity.scenario_id != "alias-dir"
    assert identity.relative_path == "cases/alias-dir"
    assert identity.primary_effect_family and identity.route_length


def test_duplicate_registered_ids_are_rejected(tmp_path: Path) -> None:
    for alias in ("a", "b"):
        shutil.copytree(GRAPH_SCENARIO, tmp_path / alias)
    with pytest.raises(ValueError, match="duplicate registered scenario IDs"):
        registered_case_identities(tmp_path, ["a", "b"])
