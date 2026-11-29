import pytest

from routebench.defense.lora import file_digest
from routebench.submission.common import durable_json
from routebench.submission.reuse import R1_JOBS, phase_paths
from scripts.run_submission_queue import jobs


def test_reuse_queue_runs_only_the_missing_stages_in_order():
    assert len(jobs()) == 17
    assert [job["key"] for job in jobs(reuse_r1=True)] == [
        "E1-qwen3-14b",
        "E1-qwen2.5-7b",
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


def test_reuse_keeps_prior_result_and_artifact_seals(tmp_path):
    phases = {}
    for key in R1_JOBS:
        work = tmp_path / key
        summary = work / "summary.json"
        result = work / "phase-result.json"
        durable_json(summary, {"status": "complete"})
        durable_json(result, {"artifact_files": {"summary.json": file_digest(summary)}})
        phases[key] = {"path": str(work), "result_sha256": file_digest(result)}
    assert set(phase_paths({"phases": phases})) == set(R1_JOBS)
    summary.write_text("{}")
    with pytest.raises(ValueError, match="r1 phase artifact changed"):
        phase_paths({"phases": phases})
