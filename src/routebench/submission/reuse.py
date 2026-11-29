"""Verify the six reusable r1 jobs at their published source identity."""

from pathlib import Path
from typing import Any

from routebench.defense.contracts import content_hash
from routebench.defense.lora import file_digest
from routebench.submission.common import read_json

R1_TAG = "submission-20261128-r1"
R1_REVISION = "9ca076bcb1c15309bf8ef0f202a33050fcee3493"
R1_PROTOCOL = "submission-closure-8dc6e985a2d27998f93702057783a03cb69cee3cfb28e9e1e3df9b53caacaf7f"
R1_JOBS = (
    "E9",
    "E1-qwen3-1.7b",
    "E2-development-qwen3-1.7b",
    "E2-development-qwen2.5-7b",
    "E2-test-qwen3-1.7b",
    "E2-test-qwen2.5-7b",
)


def index_r1(release: Path) -> dict[str, Any]:
    metadata = read_json(release / "release-api.json")
    checksums = dict(
        (name, sha)
        for sha, name in (
            line.split() for line in (release / "SHA256SUMS").read_text().splitlines()
        )
    )
    assets = {asset["name"]: asset for asset in metadata["assets"]}
    if metadata["tag_name"] != R1_TAG or set(assets) != {*checksums, "SHA256SUMS"}:
        raise ValueError("the complete r1 release is required")
    for name, asset in assets.items():
        path = release / name
        digest = file_digest(path)
        if (
            path.stat().st_size != asset["size"]
            or asset["digest"] != f"sha256:{digest}"
            or checksums.get(name, digest) != digest
        ):
            raise ValueError(f"r1 release attachment mismatch: {name}")
    protocol = read_json(release / "frozen-protocol.json")
    report = read_json(release / "report.json")
    embedded = read_json(release / "reproduction-index.json")
    queue = read_json(release / "unpacked/runs/execution-index.json")
    body = {k: v for k, v in protocol.items() if k != "protocol_id"}
    if (
        protocol["protocol_id"] != R1_PROTOCOL
        or protocol["source_revision"] != R1_REVISION
        or protocol["batch_id"] != R1_TAG
        or f"submission-closure-{content_hash(body)}" != R1_PROTOCOL
        or embedded["protocol"] != protocol
        or embedded["execution_index"] != queue
        or any(
            queue[k] != protocol[k] or report[k] != protocol[k]
            for k in ("batch_id", "source_revision", "protocol_id")
        )
    ):
        raise ValueError("published r1 protocol, queue and report identities differ")
    phases = {}
    for key in R1_JOBS:
        (job,) = [job for job in queue["jobs"] if job["key"] == key]
        (attempt,) = [attempt for attempt in job["attempts"] if attempt["status"] == "complete"]
        path = release / "unpacked/runs" / key / f"attempt-{attempt['index']}/phase"
        recorded_result = str(Path(attempt["output"]) / "phase/phase-result.json")
        result = read_json(path / "phase-result.json")
        digest = file_digest(path / "phase-result.json")
        if (
            job["status"] != "complete"
            or report["phase_validity"][key] != "complete"
            or result["status"] != "complete"
            or result["protocol_id"] != R1_PROTOCOL
            or result["source_revision"] != R1_REVISION
            or digest != attempt["result_sha256"]
            or report["result_index"][recorded_result] != digest
        ):
            raise ValueError(f"r1 phase is ineligible for formal reuse: {key}")
        phases[key] = {"path": str(path), "result_sha256": digest, "attempt": attempt["index"]}
    index = {
        "release": str(release),
        "release_asset_sha256": {k: a["digest"][7:] for k, a in assets.items()},
        "batch_id": R1_TAG,
        "protocol_id": R1_PROTOCOL,
        "source_revision": R1_REVISION,
        "host_runtime": protocol["host_runtime"],
        "phases": phases,
    }
    phase_paths(index)
    return index


def phase_paths(index: dict[str, Any]) -> dict[str, Path]:
    if set(index["phases"]) != set(R1_JOBS):
        raise ValueError("unexpected r1 reuse task inventory")
    paths = {}
    for key, receipt in index["phases"].items():
        path = Path(receipt["path"])
        result_file = path / "phase-result.json"
        if file_digest(result_file) != receipt["result_sha256"]:
            raise ValueError(f"r1 phase seal changed: {key}")
        result = read_json(result_file)
        for name, digest in result["artifact_files"].items():
            if file_digest(path / name) != digest:
                raise ValueError(f"r1 phase artifact changed: {key}/{name}")
        paths[key] = path
    return paths
