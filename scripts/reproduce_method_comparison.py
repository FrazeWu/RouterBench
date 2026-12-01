"""Reproduce method statistics, LaTeX tables and PNG/PDF from public audited data.

No credentials, API access, GPU or private model transcripts are needed. This is
a statistical reproduction; exact runtime replay is a separate private audit.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from routebench.defense.contracts import content_hash
from routebench.defense.lora import file_digest
from routebench.submission.common import read_json
from routebench.submission.method_protocol import verified_seal
from scripts.analyze_method_comparison import export_products, statistics


def verify_export(source: Path) -> None:
    manifest = read_json(source / "manifest.json")
    if content_hash(manifest["files"]) != manifest["seal"]:
        raise ValueError("public manifest seal differs")
    for name, spec in manifest["files"].items():
        if Path(name).name != name:
            raise ValueError("manifest contains an unsafe path")
        path = source / name
        if path.stat().st_size != spec["bytes"] or file_digest(path) != spec["sha256"]:
            raise ValueError(f"public export hash differs: {name}")


def reproduce(source: Path, output: Path) -> dict:
    verify_export(source)
    protocol, report = read_json(source / "protocol.json"), read_json(source / "report.json")
    verified_seal(protocol)

    def rows(name):
        return [json.loads(line) for line in (source / name).read_text().splitlines()]

    outcomes, calls, failures = (rows(n) for n in (
        "outcomes.jsonl", "calls.jsonl", "failure-index.jsonl"
    ))
    computed = statistics(protocol, outcomes, calls)
    if any(report[k] != v for k, v in computed.items()):
        raise ValueError("public statistics differ from audited report")
    if report["protocol_id"] != protocol["protocol_id"]:
        raise ValueError("report protocol identity differs")
    if output.exists():
        raise ValueError("preserve existing products; choose a new output directory")
    output.mkdir(parents=True)
    export_products(report, protocol, outcomes, calls, failures, output)
    # CSV and TeX are deterministic; PDFs may contain creation-time metadata.
    for path in source.iterdir():
        if (path.suffix in (".csv", ".tex")
                and path.read_bytes() != (output / path.name).read_bytes()):
            raise ValueError(f"reproduced table differs: {path.name}")
    return {"complete": computed["complete"], "verified_outcomes": len(outcomes),
            "network_calls": 0, "output": str(output)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(reproduce(args.source, args.output)), flush=True)


if __name__ == "__main__":
    main()
