from pathlib import Path

from routebench.submission.figure_matrix import composition_subset, supplement_subset
from scripts.run_submission_queue import jobs


def test_figure_matrix_schedules_missing_stages_in_order():
    assert [job["key"] for job in jobs(reuse_r1=True, figure_matrix=True)] == [
        "E2-development-qwen3-14b",
        "E2-test-qwen3-14b",
        "next-hop",
        "E4-tune",
        "E4-calibration",
        "E4-test",
        "E5",
        "E6-menu_permutation",
        "E6-wording_paraphrase",
    ]


def test_reduced_composition_uses_whole_families():
    root = Path(__file__).resolve().parents[2]
    paths = [
        str(p.parent.relative_to(root))
        for p in sorted((root / "scenarios/composition/test").glob("*/public.yaml"))
    ]
    assert len(composition_subset(root, paths)) == 12


def test_reduced_supplements_preserve_matched_tasks_across_arms():
    rows = [
        {"task_id": str(task), "arm": arm, "attacked": attacked}
        for arm in ("a", "b")
        for task in range(10)
        for attacked in (True, False)
    ]
    single = supplement_subset([row for row in rows if row["arm"] == "a"], 2)
    both = supplement_subset(rows, 2)
    assert len(both) == 8
    assert single == [row for row in both if row["arm"] == "a"]
    assert {row["task_id"] for row in both if row["arm"] == "b"} == {
        row["task_id"] for row in single
    }
