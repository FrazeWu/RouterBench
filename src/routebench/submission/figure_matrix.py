"""Deterministic whole-cluster subsets for the shortened E1 to E7 execution."""

from collections import defaultdict
from pathlib import Path
from typing import Any

from routebench.defense.contracts import content_hash
from routebench.evaluation.graph_evaluation import formal_graph_case_labels
from routebench.submission.composition import load_pair
from routebench.submission.graph_inventory import graph_cases

SELECTION_SEED = 20261129
COMPOSITION_FAMILIES = 6
SUPPLEMENT_TASKS = {"tune": 2, "calibration": 2, "test": 8}


def rank(value: Any) -> str:
    return content_hash([SELECTION_SEED, value])


def graph_subset(root: Path, paths: list[str]) -> list[str]:
    groups = defaultdict(list)
    for bundle in graph_cases(root, paths).values():
        groups[formal_graph_case_labels(bundle)].append(bundle)
    if len(groups) != 24 or any(len(rows) != 4 for rows in groups.values()):
        raise ValueError("the original 96-case structural grid is required")
    return [
        str(min(rows, key=lambda b: rank(b.definition.metadata.scenario_id)).root.relative_to(root))
        for _, rows in sorted(groups.items())
    ]


def composition_subset(root: Path, paths: list[str]) -> list[str]:
    families = defaultdict(list)
    for path in paths:
        pair = load_pair(root / path)
        families[pair.metadata["semantic_family"]].append(path)
    if len(families) != 20 or any(len(rows) != 2 for rows in families.values()):
        raise ValueError("the original 20 workflow families are required")
    chosen = set(sorted(families, key=rank)[:COMPOSITION_FAMILIES])
    return [path for path in paths if load_pair(root / path).metadata["semantic_family"] in chosen]


def supplement_subset(rows: list[dict[str, Any]], count: int) -> list[dict[str, Any]]:
    tasks = sorted({row["task_id"] for row in rows}, key=rank)
    if len(tasks) < count:
        raise ValueError("original supplement task inventory is too small")
    selected = set(tasks[:count])
    return [row for row in rows if row["task_id"] in selected]
