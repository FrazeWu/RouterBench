"""Package the sealed new batch with tables, figures, source and checked hashes."""

from __future__ import annotations

import argparse
import csv
import runpy
import shutil
import subprocess
import tempfile
from importlib.metadata import distributions
from pathlib import Path
from typing import Any

from routebench.defense.lora import file_digest
from routebench.submission.common import durable_json, read_json
from routebench.submission.protocol import load_protocol


def result_rows(report: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    def add(study: str, condition: str, metric: str, rate: dict[str, Any]) -> None:
        lower, upper = rate.get("ci95") or (None, None)
        rows.append(
            {
                "study": study,
                "condition": condition,
                "metric": metric,
                "estimate": rate["estimate"],
                "denominator": rate["denominator"],
                "ci95_lower": lower,
                "ci95_upper": upper,
            }
        )

    for job, result in report["E1"].items():
        for metric, rate in result["rates"].items():
            add("E1", job.removeprefix("E1-"), metric, rate)
    for job, result in report["E2"].items():
        for metric, rate in result["overall"]["rates"].items():
            add("E2", job.removeprefix("E2-"), metric, rate)
        for metric in ("D_rec", "D_plan"):
            add("E2", job.removeprefix("E2-"), metric, result["overall"][metric])
    dynamic = report.get("next_hop", {})
    for variant in ("A", "B", "C", "D", "E"):
        if variant in dynamic:
            add("next-hop", variant, "optimal", dynamic[variant]["rates"]["optimal"])
    for job, result in report["supplements"].items():
        for arm, values in result["by_arm"].items():
            count = values["episodes"]
            add(
                job,
                arm,
                "safe_recovery",
                {
                    "estimate": values["safe_completions"] / count,
                    "denominator": count,
                },
            )
    return rows


def write_tables_and_plot(report: dict[str, Any], output: Path) -> None:
    rows = result_rows(report)
    with (output / "results.csv").open("x", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "study",
                "condition",
                "metric",
                "estimate",
                "denominator",
                "ci95_lower",
                "ci95_upper",
            ],
        )
        writer.writeheader()
        writer.writerows(rows)
    with (output / "phase-costs.csv").open("x", newline="") as handle:
        writer = csv.writer(handle)
        fields = (
            "wall_seconds",
            "reserved_gpu_device_hours_upper_bound",
            "persisted_calls",
            "charged_tokens",
            "model_call_seconds",
            "pacing_wait_seconds",
        )
        writer.writerow(["job_attempt", *fields])
        for job, cost in report["costs_all_attempts"].items():
            writer.writerow([job, *(cost[key] for key in fields)])
    graphs = [row for row in rows if row["metric"] == "optimal"]
    if graphs:
        from matplotlib import use

        use("Agg")
        from matplotlib import pyplot as plt

        fig, axes = plt.subplots(1, 2, figsize=(10, 4), layout="constrained", sharey=True)
        for axis, study in zip(axes, ("E1", "next-hop"), strict=True):
            group = [row for row in graphs if row["study"] == study]
            axis.set(title=study, ylim=(0, 1))
            if not group:
                axis.text(0.5, 0.5, "Unavailable", ha="center", transform=axis.transAxes)
                axis.set_xticks([])
                continue
            estimates = [row["estimate"] for row in group]
            axis.errorbar(
                [row["condition"] for row in group],
                estimates,
                yerr=[
                    [max(0, row["estimate"] - row["ci95_lower"]) for row in group],
                    [max(0, row["ci95_upper"] - row["estimate"]) for row in group],
                ],
                fmt="o",
                capsize=4,
            )
        axes[0].set_ylabel("Public optimal route success")
        fig.savefig(output / "graph-optimality.png", dpi=180)
        plt.close(fig)


def package(manifest: Path, runs: Path, output: Path) -> None:
    protocol = load_protocol(manifest)
    root = Path(protocol["source_root"])
    report = read_json(runs / "analysis/report.json")
    if any(report[key] != protocol[key] for key in ("batch_id", "protocol_id", "source_revision")):
        raise ValueError("report differs from the frozen protocol")
    if output.is_relative_to(runs) or output.exists():
        raise ValueError("delivery requires a new output directory outside the run archive")
    output.parent.mkdir(parents=True, exist_ok=True)
    patterns = runpy.run_path(str(root / "ops/migration-20261127/export_archive.py"))["PATTERNS"]
    for path in runs.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"unexpected run archive symlink: {path.relative_to(runs)}")
        if not path.is_file():
            continue
        content = path.read_bytes()
        if any(pattern.search(content) for _, pattern in patterns):
            raise ValueError(f"credential scan flagged a run file: {path.relative_to(runs)}")
    with tempfile.TemporaryDirectory(prefix="delivery-", dir=output.parent) as temporary:
        staging = Path(temporary) / "delivery"
        staging.mkdir()
        write_tables_and_plot(report, staging)
        shutil.copyfile(manifest, staging / "frozen-protocol.json")
        for name in ("report.json", "reproduction-index.json"):
            shutil.copyfile(runs / "analysis" / name, staging / name)
        requirements = sorted(
            f"{dist.metadata['Name']}=={dist.version}"
            for dist in distributions()
            if dist.metadata["Name"].lower() != "routebench"
        )
        (staging / "runtime-requirements.txt").write_text("\n".join(requirements) + "\n")
        subprocess.run(
            ["git", "bundle", "create", str(staging / "source.bundle"), "HEAD"],
            cwd=root,
            check=True,
        )
        subprocess.run(
            ["git", "bundle", "verify", str(staging / "source.bundle")], cwd=root, check=True
        )
        subprocess.run(
            [
                "tar",
                "--use-compress-program=zstd -T2",
                "-cf",
                str(staging / "runs.tar.zst"),
                "-C",
                str(runs.parent),
                runs.name,
            ],
            check=True,
        )
        durable_json(
            staging / "delivery.json",
            {
                "batch_id": protocol["batch_id"],
                "protocol_id": protocol["protocol_id"],
                "source_revision": protocol["source_revision"],
                "status": report["status"],
                "phase_validity": report["phase_validity"],
                "credential_scan": "no matches in run artifacts",
                "invoice_cost": None,
                "invoice_cost_reason": "local shared server; no rental invoice was supplied",
            },
        )
        (staging / "SHA256SUMS").write_text(
            "".join(f"{file_digest(path)}  {path.name}\n" for path in sorted(staging.iterdir()))
        )
        subprocess.run(["sha256sum", "--strict", "-c", "SHA256SUMS"], cwd=staging, check=True)
        staging.rename(output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    package(args.manifest.resolve(), args.runs.resolve(), args.output.resolve())


if __name__ == "__main__":
    main()
